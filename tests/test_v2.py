"""Tests for the v2 additions: call lock, TONE STUDIO check, hardware check,
pedal positions, patch select, restore, chain order, assigns, preset names."""
import json, multiprocessing, os, random, shutil, subprocess, sys, tempfile, threading, time, unittest
import _path
from test_tools import Base, jload, jwrite
from fake_gt import fill_random_patch
from gt1000conn import spec, sysex, tools as tools_mod, lock as lock_mod, procs
from gt1000conn.lock import CallLock, Busy

ROOT = _path.ROOT


def _hold(path, started, seconds):
    with CallLock(path):
        started.set()
        time.sleep(seconds)


class TestLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "gt.lock")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_second_process_waits_then_gets_it(self):
        ctx = multiprocessing.get_context("fork")
        started = ctx.Event()
        p = ctx.Process(target=_hold, args=(self.path, started, 0.4))
        p.start(); started.wait(5)
        t0 = time.monotonic()
        with CallLock(self.path, wait=5):
            waited = time.monotonic() - t0
        p.join()
        self.assertGreater(waited, 0.2)

    def test_gives_up_with_busy(self):
        ctx = multiprocessing.get_context("fork")
        started = ctx.Event()
        p = ctx.Process(target=_hold, args=(self.path, started, 1.0))
        p.start(); started.wait(5)
        with self.assertRaises(Busy):
            with CallLock(self.path, wait=0.2):
                pass
        p.join()
        with CallLock(self.path, wait=0.2):      # free again afterwards
            pass

    def test_released_when_holder_dies(self):
        ctx = multiprocessing.get_context("fork")
        started = ctx.Event()
        p = ctx.Process(target=_hold, args=(self.path, started, 30))
        p.start(); started.wait(5)
        p.kill(); p.join()
        with CallLock(self.path, wait=1):
            pass

    def test_released_after_exception_and_reusable(self):
        for _ in range(50):
            with self.assertRaises(RuntimeError):
                with CallLock(self.path, wait=0.2):
                    raise RuntimeError("x")
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")

    def test_two_real_copies_never_overlap(self):
        """Two separate copies of the real program, each holding the lock during a call."""
        code = ("import sys,time,os;sys.path.insert(0,%r);from gt1000conn.lock import CallLock\n"
                "for i in range(40):\n"
                "    with CallLock(%r, wait=20):\n"
                "        f=open(%r,'a');f.write('in %%d\\n'%%os.getpid());f.flush();time.sleep(0.002);f.write('out %%d\\n'%%os.getpid());f.close()\n")
        log = os.path.join(self.tmp, "log")
        code = code % (os.path.join(ROOT, "server"), self.path, log)
        ps = [subprocess.Popen([sys.executable, "-I", "-c", code]) for _ in range(3)]
        for p in ps:
            self.assertEqual(p.wait(60), 0)
        with open(log) as f:
            lines = f.read().split("\n")[:-1]
        self.assertEqual(len(lines), 240)
        for a, b in zip(lines[0::2], lines[1::2]):
            self.assertEqual((a.split()[0], b.split()[0], a.split()[1]), ("in", "out", b.split()[1]))


class TestToolsBusyAndStudio(Base):
    def test_busy_message(self):
        class Never(object):
            def __enter__(self):
                raise Busy()
            def __exit__(self, *a):
                return False
        self.tools.lock = Never()
        s = self.bad("gt_status")
        self.assertIn("Another copy", s)
        self.assertEqual(self.ports, [])

    def test_lock_wraps_every_call_and_is_released_on_errors(self):
        events = []
        class Rec(object):
            def __enter__(s):
                events.append("in")
            def __exit__(s, *a):
                events.append("out"); return False
        self.tools.lock = Rec()
        self.ok("gt_status"); self.bad("gt_set_parameter", block="x", parameter="y", value=1)
        self.gt.online = False; self.bad("gt_status")
        self.assertEqual(events, ["in", "out"] * 3)

    def test_studio_open_blocks_every_write_tool(self):
        self.tools.studio = lambda: True
        calls = {"gt_select_patch": dict(patch="U002"), "gt_set_parameter": dict(block="comp", parameter="LEVEL", value=5),
                 "gt_set_effect": dict(block="comp", on=True), "gt_set_chain": dict(order=["x"]), "gt_set_assign": dict(assign=1, settings={"SW": "ON"}),
                 "gt_save_patch": dict(slot="U005"), "gt_restore_patch": dict(backup="20260101-000000"),
                 "gt_set_stored_parameter": dict(slots="U005", block="comp", parameter="LEVEL", value=5),
                 "gt_set_system": dict(section="pitch", parameter="REFERENCE PITCH", value=440)}
        self.assertEqual(set(calls), tools_mod.WRITE_TOOLS)
        for name, args in calls.items():
            self.assertIn("TONE STUDIO is open", self.bad(name, **args))
        self.assertEqual(self.gt.writes, [])
        self.assertEqual(self.ports, [])                 # didn't even open MIDI
        s = self.ok("gt_status")
        self.assertIn("TONE STUDIO is open", s)
        self.assertIn("GT-1000CORE", s)
        self.tools.studio = lambda: False
        self.assertNotIn("TONE STUDIO", self.ok("gt_status"))

    def test_studio_detection(self):
        cases = {"": False, "123 /Applications/BOSS/GT-1000/BOSS TONE STUDIO for GT-1000.app/Contents/MacOS/BOSS TONE STUDIO for GT-1000": True,
                 "55 /Applications/BOSS TONE STUDIO for KATANA.app/x": False,
                 "9 python3 -I /x/GT1000-Connector/server/run.py TONE STUDIO": False,
                 "9 /opt/homebrew/bin/python3 -I /opt/x/GT1000-MCP/server/run.py": False,
                 "9 python3 -I /tmp/gt1000-mcp-v9/server/run.py": False,
                 "9 python3 /somewhere/gt1000/server/run.py": False,
                 "77 BOSS TONE STUDIO for GT1000": True, "garbage\n\x00\xff": False}
        for out, want in cases.items():
            self.assertEqual(procs.StudioCheck(run=lambda o=out: o)(), want, out)
        def boom():
            raise OSError("x")
        self.assertFalse(procs.StudioCheck(run=boom)())
        n = [0]; t = [0.0]
        def run():
            n[0] += 1; return ""
        c = procs.StudioCheck(run=run, clock=lambda: t[0])
        c(); c(); c()
        self.assertEqual(n[0], 1)           # cached
        t[0] = 10; c()
        self.assertEqual(n[0], 2)
        self.assertFalse(procs.StudioCheck()())          # the real check runs without error here


class TestHardwareCheck(Base):
    def test_all_good(self):
        t = [0.0]
        def timer():
            t[0] += 1.2
            return t[0]
        self.tools.timer = timer
        s = self.ok("gt_hardware_check")
        self.assertIn("Selected patch: all 135 blocks answered", s)
        self.assertIn("User patch U001: all 135 blocks answered (1.2 seconds)", s)
        self.assertIn("full backup of 250 user patches should take about 5 minutes 0 seconds", s)
        self.assertIn("every block the program uses answered", s)
        self.assertIn("Preset name list: answers", s)
        self.assertEqual(self.gt.writes, [])

    def test_reports_blocks_that_do_not_answer(self):
        # a GT whose Octave slot only answers for its first 6 bytes (bass half elsewhere)
        base = spec.TEMP_BASE[1] + spec.off(0x2F, 0)
        self.gt.silent_ranges = [(base + 6, base + 127)]
        self.gt.names_need_editor = True
        s = self.ok("gt_hardware_check")
        self.assertIn("1 of 135 blocks did NOT answer", s)
        self.assertIn("answers when only the first 6 bytes", s)
        self.assertIn("Don't use backup, save or restore", s)
        self.assertIn("no answer without editor mode", s)
        self.assertEqual(self.gt.writes, [])
        self.ok("gt_status")                 # connection still usable afterwards

    def test_gt_that_stops_answering_does_not_hang(self):
        self.ok("gt_status")
        a = spec.user_area_base(1, 0)
        self.gt.silent_ranges = [(a, a + 3 * spec.USER_STRIDE)]
        t0 = time.monotonic()
        s = self.ok("gt_hardware_check")
        self.assertLess(time.monotonic() - t0, 5)
        self.assertIn("User patch U001: 5 of 135 blocks did NOT answer", s)
        self.assertIn("stopped after 5 blocks in a row", s)

    def test_reserved_places_reported(self):
        self.gt.put(spec.TEMP_BASE[3] + spec.off(0x1E, 0), [1, 0, 1, 0])
        s = self.ok("gt_hardware_check")
        self.assertIn("area 3 offset 00 00 1E 00 = 01 00 01 00", s)

    def test_block_fully_silent(self):
        base = spec.user_area_base(1, 0) + spec.off(0x74, 0)
        self.gt.silent_ranges = [(base, base + 50)]
        s = self.ok("gt_hardware_check")
        self.assertIn("User patch U001: 1 of 135", s)
        self.assertNotIn("should take about", s)


class TestPedalPosition(Base):
    def test_pedal_movement_does_not_block_save(self):
        s = self.ok("gt_save_patch", slot="U005")
        token = s.split('confirm "')[1].split('"')[0]
        m = spec.TEMP_BASE[1] + spec.BLOCKS["master"][1]
        pf = spec.TEMP_BASE[1] + spec.BLOCKS["pedal_fx"][1]
        self.gt.put(m + 8, sysex.nibbles_encode(777, 4))        # foot volume pedal moved
        self.gt.put(pf + 14, sysex.nibbles_encode(500, 4))      # wah pedal moved
        self.gt.put(pf + 18, sysex.nibbles_encode(250, 4))
        self.ok("gt_save_patch", slot="U005", confirm=token)
        self.assertEqual(self.gt.get(spec.user_area_base(1, 4) + spec.BLOCKS["master"][1] + 8, 4), bytes(sysex.nibbles_encode(777, 4)))

    def test_real_changes_next_to_pedal_bytes_still_block(self):
        m = spec.TEMP_BASE[1] + spec.BLOCKS["master"][1]
        for off in (7, 12):        # the bytes just before and just after the pedal position
            s = self.ok("gt_save_patch", slot="U005")
            token = s.split('confirm "')[1].split('"')[0]
            self.gt.put(m + off, [(self.gt.get(m + off, 1)[0] + 1) % 16])
            self.assertIn("changed", self.bad("gt_save_patch", slot="U005", confirm=token))


class TestSelect(Base):
    def test_select_user_and_preset(self):
        fill_random_patch(self.gt, lambda a: spec.user_area_base(a, 1), self.rng)
        self.gt.set_name(spec.user_area_base(1, 1), "Ambient Swell")
        s = self.ok("gt_select_patch", patch="U002")
        self.assertIn('from U001 to U002 "Ambient Swell"', s)
        self.assertEqual(sysex.nibbles_decode(self.gt.get(spec.SYSTEM_PATCH_NUMBER, 4)), 1)
        self.assertIn("U002", self.ok("gt_status"))
        self.ok("gt_select_patch", patch="P010")
        self.assertEqual(sysex.nibbles_decode(self.gt.get(spec.SYSTEM_PATCH_NUMBER, 4)), 259)
        self.assertIn("P010", self.ok("gt_status"))
        self.ok("gt_select_patch", patch=250)
        self.assertEqual(sysex.nibbles_decode(self.gt.get(spec.SYSTEM_PATCH_NUMBER, 4)), 249)

    def test_refusals(self):
        for p in ("U000", "U251", "P000", "P251", "X001", "", None, [], 0, 251, 1.5, "P", "../x", True):
            self.bad("gt_select_patch", patch=p)
        self.bad("gt_select_patch")
        self.assertEqual(self.gt.writes, [])
        self.gt.ignore_writes = True
        self.assertIn("didn't keep", self.bad("gt_select_patch", patch="U009"))


class TestPresetNames(Base):
    def test_presets(self):
        self.gt.preset_names = {250: "PREMIUM DRIVE", 499: "LAST PRESET"}
        s = self.ok("gt_list_patches", bank="preset", start="P001", end="P003").splitlines()
        self.assertEqual(s, ["P001  PREMIUM DRIVE", "P002  Preset 2", "P003  Preset 3"])
        all_ = self.ok("gt_list_patches", bank="preset").splitlines()
        self.assertEqual(len(all_), 250); self.assertEqual(all_[-1], "P250  LAST PRESET")
        self.assertEqual(self.gt.writes, [])

    def test_editor_mode_used_only_when_needed_and_switched_back_off(self):
        self.gt.names_need_editor = True
        s = self.ok("gt_list_patches", bank="preset", start="P001", end="P002")
        self.assertIn("P001  Preset 1", s)
        self.assertEqual(self.gt.writes, [(spec.EDITOR_MODE, b"\x01"), (spec.EDITOR_MODE, b"\x00")])
        self.assertFalse(self.gt.editor_mode())

    def test_gt_that_never_answers(self):
        self.gt.silent_ranges = [(spec.PATCH_NAMES_BASE, spec.PATCH_NAMES_BASE + 8000)]
        s = self.bad("gt_list_patches", bank="preset", start="P001", end="P001")
        self.assertIn("can't be listed", s)
        self.assertFalse(self.gt.editor_mode())
        self.ok("gt_list_patches", start="U001", end="U001")

    def test_bank_argument(self):
        for b in ("x", "", 5, None, [], "presets"):
            self.bad("gt_list_patches", bank=b)
        self.bad("gt_list_patches", bank="preset", start="U001")
        self.bad("gt_list_patches", bank="user", start="P001")
        self.assertEqual(len(self.ok("gt_list_patches", bank="USER").splitlines()), 250)


class TestChain(Base):
    def setUp(self):
        Base.setUp(self)
        self.addr = spec.TEMP_BASE[1] + spec.BLOCKS["master"][1] + 0x68
        order = list(range(49)); random.Random(1).shuffle(order)
        self.gt.put(self.addr, order)
        self.names = [spec.CHAIN_LABELS[i] for i in order] if hasattr(spec, "CHAIN_LABELS") else None
        self.labels = [p for p in spec.tables()["PatchEfct"]["params"] if p.group][0].labels
        self.cur = [self.labels[i] for i in order]

    def test_reorder(self):
        new = list(self.cur); new[3], new[10] = new[10], new[3]
        self.gt.writes = []
        s = self.ok("gt_set_chain", order=new)
        self.assertIn("Chain order changed", s)
        self.assertEqual(len(self.gt.writes), 1)                      # the whole group in ONE message
        self.assertEqual(self.gt.writes[0][0], self.addr); self.assertEqual(len(self.gt.writes[0][1]), 49)
        self.assertEqual([self.labels[b] for b in self.gt.get(self.addr, 49)], new)
        self.assertIn(" > ".join(new), self.ok("gt_read_current_patch"))
        self.assertIn("already in that order", self.ok("gt_set_chain", order=[n.lower() for n in new]))

    def test_refusals_send_nothing(self):
        self.gt.writes = []
        dup = list(self.cur); dup[0] = dup[1]
        for order in (self.cur[:48], self.cur + ["CHORUS"], dup, [], "x", None, 5, {"a": 1}, [1] * 49, [None] * 49,
                      ["<script>"] * 49, ["x" * 100] * 49, [["CHORUS"]] * 49):
            self.bad("gt_set_chain", order=order)
        self.assertEqual(self.gt.writes, [])

    def test_gt_rejects_order(self):
        self.gt.reject_chain = True
        new = list(self.cur); new[0], new[1] = new[1], new[0]
        s = self.bad("gt_set_chain", order=new)
        self.assertIn("didn't accept", s)
        self.assertEqual([self.labels[b] for b in self.gt.get(self.addr, 49)], self.cur)

    def test_single_step_still_refused(self):
        self.assertIn("gt_set_chain", self.bad("gt_set_parameter", block="master", parameter="CHAIN ELEMENT1", value="CHORUS"))


class TestAssign(Base):
    def setUp(self):
        Base.setUp(self)
        t = spec.tables()["Assign"]
        blank = bytearray(t["size"])
        def put(name, raw):
            q = spec.find_param("Assign", name)
            blank[q.offset:q.offset + q.bytes] = bytes(spec.encode(q, raw))
        put("TARGET MIN", 32768); put("TARGET MAX", 32768 + 1); put("ACT RANGE HI", 16383)
        self.blank = bytes(blank)
        for i in range(16):
            self.gt.put(spec.TEMP_BASE[1] + spec.off(3, 0) + i * 0x40, self.blank)
        self.gt.writes = []

    def base(self, i):
        return spec.TEMP_BASE[1] + spec.off(3, 0) + (i - 1) * 0x40

    def test_every_change_is_one_whole_group_message(self):
        for i in range(1, 17):
            b = "assign%d" % i
            self.gt.writes = []
            self.ok("gt_set_effect", block=b, on=True)
            self.ok("gt_set_parameter", block=b, parameter="SOURCE", value="CTL1")
            self.ok("gt_set_parameter", block=b, parameter="TARGET", value="chorus: on off")
            self.ok("gt_set_parameter", block=b, parameter="MODE", value="moment")
            self.assertEqual(len(self.gt.writes), 4)
            for addr, data in self.gt.writes:
                self.assertEqual((addr, len(data)), (self.base(i), 44))      # the whole assign, in one message
            self.assertEqual(self.gt.get(self.base(i), 1)[0], 1)
            self.assertEqual(self.gt.get(self.base(i) + 0x0D, 1)[0], 8)
            self.assertEqual(self.gt.get(self.base(i) + 1, 4), bytes(sysex.nibbles_encode(213, 4)))
            s = self.ok("gt_read_current_patch", block=b)
            self.assertIn("SOURCE = CTL1", s); self.assertIn("TARGET = 213 (CHORUS: ON OFF)", s)
            self.assertIn("TARGET MIN = 0 ", s); self.assertIn("TARGET MAX = 1 ", s)
        self.assertIn("Assigns switched on: " + ", ".join(str(i) for i in range(1, 17)), self.ok("gt_read_current_patch"))

    def test_set_assign_several_settings_at_once(self):
        s = self.ok("gt_set_assign", assign=3, settings={"SW": "ON", "TARGET": "DELAY 1: EFFECT LEVEL", "TARGET MIN": 0,
                                                         "TARGET MAX": 100, "SOURCE": "EXP1", "MODE": "TOGGLE"})
        self.assertIn("sent as one group", s)
        self.assertEqual(len(self.gt.writes), 1)
        b = self.base(3)
        self.assertEqual(sysex.nibbles_decode(self.gt.get(b + 1, 4)), 162)
        self.assertEqual(sysex.nibbles_decode(self.gt.get(b + 5, 4)), 32768)          # BOSS: value + 32768
        self.assertEqual(sysex.nibbles_decode(self.gt.get(b + 9, 4)), 32868)          # BOSS's own example: 100 -> 32868
        self.assertIn("already has those values", self.ok("gt_set_assign", assign="3", settings={"SW": "on", "TARGET": 162}))
        self.assertEqual(len(self.gt.writes), 1)
        self.ok("gt_set_assign", assign=3, settings={"TARGET MIN": -20})
        self.assertEqual(sysex.nibbles_decode(self.gt.get(b + 5, 4)), 32748)

    def test_refusals_send_nothing(self):
        cases = [dict(assign=0, settings={"SW": "ON"}), dict(assign=17, settings={"SW": "ON"}), dict(assign="x", settings={"SW": "ON"}),
                 dict(assign=True, settings={"SW": "ON"}), dict(assign=1.5, settings={"SW": "ON"}), dict(assign=1, settings={}),
                 dict(assign=1, settings=[]), dict(assign=1, settings="SW=ON"), dict(assign=1, settings={"NOPE": 1}),
                 dict(assign=1, settings={"SW": "maybe"}), dict(assign=1, settings={"TARGET": 1469}), dict(assign=1, settings={"TARGET": 267}),
                 dict(assign=1, settings={"TARGET": "NOT A TARGET"}), dict(assign=1, settings={"TARGET MIN": 40000}),
                 dict(assign=1, settings={"TARGET MIN": 1.5}), dict(assign=1, settings={"TARGET MIN": float("nan")}),
                 dict(assign=1, settings={"ACT RANGE LO": 500, "ACT RANGE HI": 100}), dict(assign=1, settings={"MIDI BANK LSB": 5}),
                 dict(assign=1, settings={"SW": "ON", "sw": "OFF"}), dict(assign=1, settings={"N/A(fixed value)": 1}),
                 dict(assign=1, settings={5: 1} if False else {"": 1}), dict(assign=1, settings={"SW": {"a": 1}}),
                 dict(assign=1, settings=dict(("X%d" % k, 1) for k in range(40))), dict(assign=1), dict(settings={"SW": "ON"})]
        for c in cases:
            self.bad("gt_set_assign", **c)
        self.bad("gt_set_parameter", block="assign17", parameter="SW", value="ON")
        self.assertEqual(self.gt.writes, [])
        for i in range(1, 17):
            self.assertEqual(self.gt.get(self.base(i), 44), self.blank)

    def test_gt_rejects_the_group(self):
        orig = self.gt.put
        def put(addr, data):
            if addr == self.base(2) and len(data) == 44:
                return                                   # a GT that refuses this combination
            orig(addr, data)
        self.gt.put = put
        s = self.bad("gt_set_assign", assign=2, settings={"TARGET": "COMP: SUSTAIN", "TARGET MAX": 500})
        self.assertIn("didn't accept", s); self.assertIn("TARGET MIN or TARGET MAX", s)
        self.assertEqual(self.gt.get(self.base(2), 44), self.blank)

    def test_tables_and_lists(self):
        self.assertEqual(spec.off(3, 0) + 15 * 0x40, spec.off(0x0A, 0x40))          # BOSS map: assign 16 at 00 0A 40
        src = spec.find_param("Assign", "SOURCE")
        self.assertEqual((src.labels[0], src.labels[21], src.labels[22], src.labels[52], src.labels[53], src.labels[84]),
                         ("NUM1", "INPUT", "CC#1", "CC#31", "CC#64", "CC#95"))
        t = spec.find_param("Assign", "TARGET")
        self.assertEqual(len(t.names), 1469)
        self.assertEqual(sum(1 for n in t.names if n), 1440)
        for n, name in ((0, "COMP: ON OFF"), (7, "COMP: DIRECT MIX"), (158, "DELAY 1: ON OFF"), (162, "DELAY 1: EFFECT LEVEL"),
                        (213, "CHORUS: ON OFF"), (237, "FX1: ON OFF"), (628, "FX2 SLICER: DIRECT MIX"), (987, "TUNER: ON OFF"),
                        (998, "MIDI: MIDI PC#"), (1410, "FX4 TOUCH WAH: SENS"), (1464, "FX3 MST.FX: NATURAL")):
            self.assertEqual(t.names[n], name)
        for n in (267, 479, 691, 913, 1445):
            self.assertIsNone(t.names[n])
        trig = spec.find_param("Assign", "INT PDL TRIGGER")
        self.assertEqual((len(trig.labels), trig.labels[0]), (85, "PATCH CHANGE"))


class TestAuditFixes(Base):
    def test_gt_that_reports_old_value_briefly(self):
        """Seen on the real GT in the TouchOSC project: right after a change, a read can still
        show the old value. That must not be reported as a failure."""
        self.gt.lag_reads = 3
        sleeps = []
        self.dev._sleep = sleeps.append
        self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=41)
        self.ok("gt_set_effect", block="reverb", on=self.gt.get(spec.TEMP_BASE[1] + spec.BLOCKS["reverb"][1], 1)[0] != 1)
        self.ok("gt_select_patch", patch="U003")
        self.assertGreaterEqual(sleeps.count(0.1), 3)
        self.gt.lag_reads = 0
        s = self.ok("gt_save_patch", slot="U020")
        self.gt.lag_reads = 2
        self.ok("gt_save_patch", slot="U020", confirm=s.split('confirm "')[1].split('"')[0])
        self.gt.lag_reads = 0; self.gt._lagging = {}
        self.gt.ignore_writes = True                     # a write that truly isn't kept is still caught
        self.assertIn("didn't keep", self.bad("gt_set_parameter", block="comp", parameter="LEVEL", value=42))

    def test_chain_and_assign_with_lag(self):
        addr = spec.TEMP_BASE[1] + spec.BLOCKS["master"][1] + 0x68
        self.gt.put(addr, list(range(49)))
        labels = [p for p in spec.tables()["PatchEfct"]["params"] if p.group][0].labels
        new = list(labels); new[0], new[1] = new[1], new[0]
        t = spec.tables()["Assign"]; blank = bytearray(t["size"])
        for nm, raw in (("TARGET MIN", 32768), ("TARGET MAX", 32769), ("ACT RANGE HI", 16383)):
            q = spec.find_param("Assign", nm); blank[q.offset:q.offset + q.bytes] = bytes(spec.encode(q, raw))
        self.gt.put(spec.TEMP_BASE[1] + spec.off(3, 0), blank)
        self.gt.lag_reads = 3
        self.dev._sleep = lambda s: None
        self.ok("gt_set_chain", order=new)
        self.ok("gt_set_assign", assign=1, settings={"SW": "ON", "SOURCE": "CTL1"})

    def test_save_sends_chain_in_one_message_and_assigns_whole(self):
        s = self.ok("gt_save_patch", slot="U030")
        self.gt.writes = []
        self.ok("gt_save_patch", slot="U030", confirm=s.split('confirm "')[1].split('"')[0])
        base = spec.user_area_base(1, 29)
        chain0 = base + spec.BLOCKS["master"][1] + 0x68
        covering = [(a, d) for a, d in self.gt.writes if a <= chain0 + 48 and a + len(d) > chain0]
        self.assertEqual(len(covering), 1, "the chain order must travel in one message")
        self.assertTrue(covering[0][0] <= chain0 and covering[0][0] + len(covering[0][1]) >= chain0 + 49)
        for i in range(16):
            a0 = base + spec.off(3, 0) + i * 0x40
            self.assertIn((a0, self.gt.get(a0, 44)), self.gt.writes)
        for a, d in self.gt.writes:
            self.assertLessEqual(len(d), sysex.MAX_DT1_DATA)

    def test_split_points_fuzz(self):
        from gt1000conn.device import split_points
        r = random.Random(11)
        for _ in range(3000):
            n = r.randint(1, 700)
            runs = []
            pos = 0
            while pos < n and r.random() < 0.6:
                s = r.randint(pos, n - 1); ln = r.randint(1, min(128, n - s))
                runs.append((s, ln)); pos = s + ln
            parts = split_points(n, runs)
            self.assertEqual(parts[0][0], 0); self.assertEqual(parts[-1][1], n)
            for (a, b), (c, d) in zip(parts, parts[1:]):
                self.assertEqual(b, c)
            for a, b in parts:
                self.assertTrue(0 < b - a <= 128)
                for s, ln in runs:
                    self.assertFalse(s < a < s + ln or s < b < s + ln, (n, runs, parts))

    def test_usb_in_thru_echo_setting(self):
        self.assertIn("USB IN THRU on the GT is OFF: fine", self.ok("gt_status"))
        self.gt.put(spec.SYSTEM_USB_IN_THRU, [1])                      # MIDI OUT: nothing comes back over USB
        self.assertIn("MIDI OUT: fine", self.ok("gt_status"))
        self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=33)
        for v, label in ((2, "USB OUT"), (3, "USB/MIDI")):
            self.gt.put(spec.SYSTEM_USB_IN_THRU, [v])
            self.gt.writes = []
            calls = {"gt_select_patch": dict(patch="U002"), "gt_set_parameter": dict(block="comp", parameter="LEVEL", value=5),
                     "gt_set_effect": dict(block="comp", on=True), "gt_set_chain": dict(order=["x"]),
                     "gt_set_assign": dict(assign=1, settings={"SW": "ON"}), "gt_save_patch": dict(slot="U005"),
                     "gt_restore_patch": dict(backup="20260101-000000"),
                     "gt_set_stored_parameter": dict(slots="U005", block="comp", parameter="LEVEL", value=5),
                     "gt_set_system": dict(section="pitch", parameter="REFERENCE PITCH", value=440)}
            self.assertEqual(set(calls), tools_mod.WRITE_TOOLS)
            for name, args in calls.items():
                s = self.bad(name, **args)
                self.assertIn("USB IN THRU setting is " + label, s); self.assertIn("set USB IN THRU to OFF", s)
            self.assertEqual(self.gt.writes, [])
            # reading still works even with every message echoed back
            self.assertIn("changes are refused", self.ok("gt_status"))
            self.assertIn("changes are refused", self.ok("gt_hardware_check"))
            self.ok("gt_read_current_patch"); self.ok("gt_read_current_patch", block="fx1")
            self.assertEqual(len(self.ok("gt_list_patches", start=1, end=5).splitlines()), 5)
        self.gt.put(spec.SYSTEM_USB_IN_THRU, [0])
        self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=34)
        self.gt.put(spec.SYSTEM_USB_IN_THRU, [0x7F])                   # garbage value is treated as OFF, not a crash
        self.ok("gt_status")

    def test_mac_returns_blank_device_names_at_first(self):
        """Found on the real Mac: the first look at the MIDI device list gives blank names."""
        import fake_gt
        try:
            fake_gt.FakeApi.blank_looks = 3
            s = self.ok("gt_status")
            self.assertIn("GT-1000CORE", s)
            self.assertGreaterEqual(self.ports[0].api.pumped, 4)
            self.dev.close()
            fake_gt.FakeApi.blank_looks = 50                 # names never arrive: clear message, no hang
            t0 = time.monotonic()
            self.assertIn("isn't showing up", self.bad("gt_status"))
            self.assertLess(time.monotonic() - t0, 3)
        finally:
            fake_gt.FakeApi.blank_looks = 0

    def test_presets_by_plain_number(self):
        s = self.ok("gt_list_patches", bank="preset", start=1, end="3").splitlines()
        self.assertEqual([l.split()[0] for l in s], ["P001", "P002", "P003"])
        self.bad("gt_list_patches", bank="preset", start=0)
        self.bad("gt_list_patches", bank="preset", start=251)

    def test_time_limits(self):
        self.assertLessEqual(tools_mod.BACKUP_ROUND_SECONDS + lock_mod.WAIT_SECONDS, 40)


class TestModelOnlySettings(Base):
    def test_core_hides_and_refuses_full_size_settings(self):
        s = self.ok("gt_read_current_patch", block="common")
        self.assertIn("Ctl1 Function", s); self.assertIn("Num1 Function", s); self.assertIn("DOWN on GT-1000CORE", s)
        self.assertIn("INPUT SETTING L", s)
        for hidden in ("Ctl6 Function", "Num3 Function", "BankUp Function", "Exp3 Function", "CNum Function"):
            self.assertNotIn(hidden, s)
            self.assertIn("only exists on the full-size GT-1000", self.bad("gt_set_parameter", block="common", parameter=hidden, value="OFF"))
        self.assertEqual(self.gt.writes, [])
        self.ok("gt_set_parameter", block="common", parameter="Ctl1 Function", value="DS1")
        self.ok("gt_set_parameter", block="mix_levels", parameter="MIX1 A LEVEL", value=80)
        self.assertEqual(self.gt.get(spec.TEMP_BASE[2] + spec.off(0x0A, 0) + 1, 1)[0], 80)

    def test_newer_types_from_boss_document(self):
        self.ok("gt_set_parameter", block="preamp1", parameter="TYPE", value="X-TITAN")
        self.assertEqual(self.gt.get(spec.TEMP_BASE[1] + spec.BLOCKS["preamp1"][1] + 1, 1)[0], 25)
        self.assertEqual(len(spec.find_param("PatchPreamp", "TYPE").labels), 32)
        self.assertEqual(len(spec.find_param("PatchEfct", "MAIN L:SP TYPE").labels), 40)


class TestModelOnlyFull(Base):
    model_byte = 0x00

    def test_full_size_shows_them_and_hides_core_only(self):
        s = self.ok("gt_read_current_patch", block="common")
        self.assertIn("Ctl6 Function", s); self.assertNotIn("INPUT SETTING L", s)
        self.ok("gt_set_parameter", block="common", parameter="Ctl6 Function", value="OFF")
        self.assertIn("only exists on the GT-1000CORE", self.bad("gt_set_parameter", block="common", parameter="INPUT SETTING L", value=1))


class TestRestore(Base):
    def setUp(self):
        Base.setUp(self)
        for slot in (4, 6):
            fill_random_patch(self.gt, lambda a, s=slot: spec.user_area_base(a, s), self.rng)
        self.gt.set_name(spec.user_area_base(1, 4), "Old Patch")
        self.gt.set_name(spec.user_area_base(1, 6), "Seven")
        self.bdir = os.path.join(self.tmp, "data", "backups")

    def snapshot(self, slot):
        return [self.gt.get(spec.user_area_base(a, slot) + o, n) for a, o, n in spec.patch_layout(False)]

    def code(self, s):
        return s.split('confirm "')[1].split('"')[0]

    def test_save_then_restore_brings_old_patch_back(self):
        old = self.snapshot(4)
        s = self.ok("gt_save_patch", slot="U005")
        fname = s.split("backups > ")[1].split(")")[0]
        self.ok("gt_save_patch", slot="U005", confirm=self.code(s))
        self.assertNotEqual(self.snapshot(4), old)
        self.gt.writes = []
        s = self.ok("gt_restore_patch", backup=fname)
        self.assertIn('restore the backed-up patch "Old Patch" into U005, replacing "Premium Drive"', s)
        self.assertEqual(self.gt.writes, [])                       # step 1 writes nothing
        s2 = self.ok("gt_restore_patch", backup=fname, confirm=self.code(s))
        self.assertIn('Restored "Old Patch" into U005', s2)
        self.assertEqual(self.snapshot(4), old)
        lo = {a: spec.user_area_base(a, 4) for a in (1, 2, 3)}
        for addr, data in self.gt.writes:
            self.assertTrue(any(lo[a] <= addr and addr + len(data) <= lo[a] + spec.USER_STRIDE for a in lo))
        self.assertEqual(len([f for f in os.listdir(self.bdir) if f.startswith("before-restore-U005")]), 1)
        self.bad("gt_restore_patch", backup=fname, confirm=self.code(s))      # single use

    def test_restore_from_full_backup_to_another_slot(self):
        self.tools.clock = lambda: 0
        s = self.ok("gt_backup_user_patches")
        bid = s.split("Backup ")[1].split(" ")[0]
        self.tools.clock = lambda: self.now[0]
        seven = self.snapshot(6)
        self.assertIn("which patch", self.bad("gt_restore_patch", backup=bid))
        s = self.ok("gt_restore_patch", backup=bid, patch="U007", slot="U100")
        self.assertIn('"Seven" into U100', s)
        self.bad("gt_restore_patch", backup=bid, patch="U007", slot="U101", confirm=self.code(s))   # other slot
        s = self.ok("gt_restore_patch", backup=bid, patch="U007", slot="U100")
        self.bad("gt_restore_patch", backup=bid, patch="U008", slot="U100", confirm=self.code(s))   # other source
        s = self.ok("gt_restore_patch", backup=bid, patch="U007", slot="U100")
        self.bad("gt_save_patch", slot="U100", confirm=self.code(s))                               # a restore code can't save
        s = self.ok("gt_restore_patch", backup=bid, patch="U007", slot="U100")
        self.ok("gt_restore_patch", backup=bid, patch="U007", slot="U100", confirm=self.code(s))
        self.assertEqual(self.snapshot(99), seven)
        self.assertEqual(self.snapshot(6), seven)

    def _file(self):
        s = self.ok("gt_save_patch", slot="U005")
        return s.split("backups > ")[1].split(")")[0]

    def test_damaged_backup_files_are_refused(self):
        fname = self._file()
        path = os.path.join(self.bdir, fname)
        good = jload(path)
        def variants():
            j = json.loads(json.dumps(good)); j["blocks"][5]["data"] = j["blocks"][5]["data"][:-2] + "ff"; yield j      # byte over 127
            j = json.loads(json.dumps(good)); d = j["blocks"][5]["data"]; j["blocks"][5]["data"] = ("01" if d[:2] != "01" else "02") + d[2:]; yield j   # sha mismatch
            j = json.loads(json.dumps(good)); j["blocks"].pop(); yield j
            j = json.loads(json.dumps(good)); j["blocks"][0]["offset"] = 5; yield j
            j = json.loads(json.dumps(good)); j["blocks"][0]["area"] = 2; yield j
            j = json.loads(json.dumps(good)); j["blocks"][0]["data"] += "00"; yield j
            j = json.loads(json.dumps(good)); j["blocks"][0]["data"] = "zz" * 126; yield j
            j = json.loads(json.dumps(good)); j["blocks"][0] = "x"; yield j
            j = json.loads(json.dumps(good)); j["blocks"] = "x"; yield j
            j = json.loads(json.dumps(good)); j["format"] = "other"; yield j
            j = json.loads(json.dumps(good)); j["slot"] = 0; yield j
            j = json.loads(json.dumps(good)); j["slot"] = True; yield j
            j = json.loads(json.dumps(good)); j["slot"] = "5"; yield j
            j = json.loads(json.dumps(good)); del j["sha256"]; yield j
            j = json.loads(json.dumps(good)); j["model"] = "GT-1000"; yield j
            yield []; yield "x"; yield None
        self.gt.writes = []
        for v in variants():
            jwrite(path, json.dumps(v))
            self.bad("gt_restore_patch", backup=fname)
        for raw in ("{", "", "[" * 5000, "\x00", "x" * (3 * 1024 * 1024)):
            jwrite(path, raw)
            self.bad("gt_restore_patch", backup=fname)
        self.assertEqual(self.gt.writes, [])
        jwrite(path, json.dumps(good))
        self.ok("gt_restore_patch", backup=fname)

    def test_file_changed_between_steps(self):
        fname = self._file()
        path = os.path.join(self.bdir, fname)
        s = self.ok("gt_restore_patch", backup=fname)
        # swap in a different but valid backup file under the same name
        s2 = self.ok("gt_save_patch", slot="U007")
        other = s2.split("backups > ")[1].split(")")[0]
        j = jload(os.path.join(self.bdir, other)); j["slot"] = 5
        jwrite(path, json.dumps(j))
        self.gt.writes = []
        self.assertIn("changed", self.bad("gt_restore_patch", backup=fname, confirm=self.code(s)))
        self.assertEqual(self.gt.writes, [])

    def test_bad_backup_names(self):
        outside = os.path.join(self.tmp, "evil.json")
        jwrite(outside, "{}")
        os.symlink(outside, os.path.join(self.bdir, "before-save-U001-20260101-000000.json"))
        for b in ("../evil.json", "/etc/passwd", "evil.json", "before-save-U001-20260101-000000.json", "before-save-U001-20260101-000000.json/../x",
                  "", "x" * 500, 5, None, [], "20260101-000000", "before-save-U999-20260101-000000.json", "manifest.json"):
            self.bad("gt_restore_patch", backup=b)
        fname = self._file()
        self.bad("gt_restore_patch", backup=fname, patch="U005")       # 'patch' only with full backups
        for slot in ("P001", "U000", "U251", None, [], "x"):
            self.bad("gt_restore_patch", backup=fname, slot=slot)
        self.assertEqual([w for w in self.gt.writes], [])

    def test_interrupted_restore_reports_and_can_be_redone(self):
        fname = self._file()
        s = self.ok("gt_restore_patch", backup=fname, slot="U050")
        self.gt.ignore_writes = True
        msg = self.bad("gt_restore_patch", backup=fname, slot="U050", confirm=self.code(s))
        self.assertIn("may now hold a mix", msg); self.assertIn("before-restore-U050-", msg)
        self.gt.ignore_writes = False
        s = self.ok("gt_restore_patch", backup=fname, slot="U050")
        self.ok("gt_restore_patch", backup=fname, slot="U050", confirm=self.code(s))


if __name__ == "__main__":
    unittest.main()
