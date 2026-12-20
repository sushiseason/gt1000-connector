import json, os, random, shutil, stat, tempfile, unittest
import _path
from fake_gt import FakeGT, FakePort, fill_random_patch
from gt1000conn import device as device_mod, spec, sysex, tools as tools_mod
from gt1000conn.device import Device
from gt1000conn.storage import Storage
from gt1000conn.tools import Tools

def jload(path):
    with open(path) as f:
        return json.load(f)


def jwrite(path, text):
    with open(path, "w") as f:
        f.write(text)


device_mod.REPLY_TIMEOUT = 0.15
device_mod.CHUNK_TIMEOUT = 0.15
device_mod.IDENTITY_TIMEOUT = 0.15
device_mod.WRITE_GAP = 0


class Base(unittest.TestCase):
    model_byte = 0x02

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.gt = FakeGT(model_byte=self.model_byte)
        self.rng = random.Random(3)
        self.full = self.model_byte != 0x02
        fill_random_patch(self.gt, lambda a: spec.TEMP_BASE[a], self.rng, self.full)
        self.gt.set_name(spec.TEMP_BASE[1], "Premium Drive")
        self.gt.set_name(spec.user_area_base(1, 0), "Premium Drive")
        self.gt.set_name(spec.user_area_base(1, 1), "Ambient Swell")
        self.gt.set_name(spec.user_area_base(1, 129), "Patch130")
        self.ports = []
        self.storage = Storage(os.path.join(self.tmp, "data"))
        self.dev = Device(self.make_port, sleep=lambda s: None, name_hint="")
        self.now = [1000.0]
        self.tools = Tools(self.dev, self.storage, clock=lambda: self.now[0])

    def make_port(self):
        p = FakePort(self.gt)
        self.ports.append(p)
        return p

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ok(self, name, **args):
        text, err = self.tools.call(name, args)
        self.assertFalse(err, text)
        return text

    def bad(self, name, **args):
        text, err = self.tools.call(name, args)
        self.assertTrue(err, text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(self.tmp, text)
        return text

    def t(self, area, block_off, off=0):
        return spec.TEMP_BASE[area] + block_off + off


class TestRead(Base):
    def test_status(self):
        self.gt.put(spec.SYSTEM_PATCH_NUMBER, sysex.nibbles_encode(1, 4))
        s = self.ok("gt_status")
        self.assertIn("GT-1000CORE", s)
        self.assertIn('U002 "Premium Drive"', s)
        self.assertIn("device ID 17", s)
        self.assertEqual(self.ports[0].api.pumped, 1)
        self.assertEqual(len(self.gt.writes), 0)

    def test_summary_never_cuts_a_setting_in_half(self):
        """Found on the real GT: a read that stops inside delay TIME (4 bytes) gets no answer."""
        d = self.t(1, spec.BLOCKS["delay1"][1])
        self.assertEqual(self.gt.handle(sysex.build_rq1(self.gt.dev, d, 2)), [])      # the stand-in refuses it too
        self.gt.put(d, [1])
        s = self.ok("gt_read_current_patch")
        self.assertRegex(s, r"delay1\s+ON")
        self.assertRegex(s, r"delay2\s+OFF")

    def test_master_delay_time_note_values_sit_at_2001_like_the_real_gt(self):
        """Found on the real GT: master delay TIME holds 2009 for a dotted 8th, not 4009."""
        md = self.t(1, spec.BLOCKS["master_delay"][1])
        self.gt.put(md + 2, sysex.nibbles_encode(2009, 4))
        self.assertIn("TIME = Dotted8thNote", self.ok("gt_read_current_patch", block="master_delay"))
        self.ok("gt_set_parameter", block="master_delay", parameter="TIME", value="QuarterNote")
        self.assertEqual(sysex.nibbles_decode(self.gt.get(md + 2, 4)), 2010)
        self.ok("gt_set_parameter", block="master_delay", parameter="TIME", value="350ms")
        self.assertEqual(sysex.nibbles_decode(self.gt.get(md + 2, 4)), 350)
        before = len(self.gt.writes)
        self.bad("gt_set_parameter", block="master_delay", parameter="TIME", value="2500ms")
        self.assertEqual(len(self.gt.writes), before)
        self.gt.put(md + 2, sysex.nibbles_encode(2500, 4))
        self.assertIn("TIME = 2500 (out of range)", self.ok("gt_read_current_patch", block="master_delay"))

    def test_select_waits_for_the_gt_to_load_the_patch(self):
        """Found on the real GT: right after a patch change the playing patch still reads as
        the old one, so the reply named the wrong patch."""
        self.gt.set_name(spec.user_area_base(1, 4), "Fifth One")
        self.gt.select_lag = 4
        s = self.ok("gt_select_patch", patch="U005")
        self.assertIn('U005 "Fifth One"', s)
        self.assertIn('"Fifth One"', self.ok("gt_read_current_patch"))      # the next read sees the new patch

    def test_summary(self):
        self.gt.put(self.t(1, spec.BLOCKS["comp"][1]), [1, 3])
        self.gt.put(self.t(1, spec.BLOCKS["reverb"][1]), [0])
        self.gt.put(self.t(1, spec.BLOCKS["fx1"][1]), [1, 15])
        m = spec.BLOCKS["master"][1]
        self.gt.put(self.t(1, m, 0x5F), [6, 4]); self.gt.put(self.t(1, m, 0x61), sysex.nibbles_encode(925, 4))
        self.gt.put(self.t(1, m, 0x65), [7])
        s = self.ok("gt_read_current_patch")
        self.assertIn("Patch level 100, BPM 92.5, key G(Em)", s)
        self.assertRegex(s, r"comp\s+ON\s+ORANGE")
        self.assertRegex(s, r"reverb\s+OFF")
        self.assertRegex(s, r"fx1\s+ON\s+PITCH SHIFTER")
        self.assertNotIn("fx4", s)
        self.assertIn("Chain: ", s)
        self.assertEqual(len(self.gt.writes), 0)

    def test_read_every_block(self):
        for b in spec.BLOCKS:
            if b == "fx4":
                self.assertIn("full-size", self.bad("gt_read_current_patch", block=b))
                continue
            s = self.ok("gt_read_current_patch", block=b)
            self.assertIn("[%s]" % b, s)
        self.assertIn('NAME = "Premium Drive"', self.ok("gt_read_current_patch", block="common"))
        self.assertEqual(len(self.gt.writes), 0)

    def test_read_fx_every_type(self):
        for fx in ("fx1", "fx2", "fx3"):
            for i, ft in enumerate(spec.FX_TYPES):
                self.gt.put(self.t(1, spec.BLOCKS[fx][1], 1), [i])
                s = self.ok("gt_read_current_patch", block=fx)
                self.assertIn("FX TYPE = %s" % ft, s)
                self.assertIn(ft.title() + " settings", s)

    def test_list(self):
        s = self.ok("gt_list_patches", start="U001", end="U003")
        self.assertEqual(s.splitlines(), ["U001  Premium Drive", "U002  Ambient Swell", "U003  (blank name)"])
        self.assertEqual(len(self.ok("gt_list_patches").splitlines()), 250)
        self.assertIn("U130  Patch130", self.ok("gt_list_patches", start=129, end=131))
        self.bad("gt_list_patches", start="U010", end="U005")
        self.bad("gt_list_patches", start="U251")

    def test_name_with_markup_is_text_only(self):
        self.gt.put(spec.TEMP_BASE[1], [0x3C, 0x62, 0x3E, 0x00, 0x7F, 0x0A] + [0x20] * 10)
        s = self.ok("gt_status")
        self.assertIn('"<b>', s)
        self.assertTrue(all(32 <= ord(c) < 127 or c == "\n" for c in s))


class TestEdit(Base):
    def test_set_parameter(self):
        a = self.t(1, spec.BLOCKS["delay1"][1])
        self.gt.put(a + 1, sysex.nibbles_encode(200, 4))
        s = self.ok("gt_set_parameter", block="delay1", parameter="time", value="350ms")
        self.assertIn("200ms -> 350ms", s)
        self.assertIn("Not saved", s)
        self.assertEqual(self.gt.get(a + 1, 4), bytes(sysex.nibbles_encode(350, 4)))
        self.assertEqual(self.gt.writes, [(a + 1, bytes(sysex.nibbles_encode(350, 4)))])

    def test_set_every_setting_min_and_max(self):
        """Through the tool: every settable setting of every block, lowest and highest value."""
        n = 0
        for b in spec.BLOCKS:
            if b == "fx4":
                continue
            area, o, table, _ = spec.BLOCKS[b]
            combos = [(area, o, table)]
            types = spec.FX_TYPES if table == "PatchFx" else [None]
            for ft in types:
                if ft:
                    self.gt.put(self.t(area, o, 1), [spec.FX_TYPES.index(ft)])
                    combos = [spec.fx_type_location(b, ft)]
                for (a2, o2, t2) in combos:
                    for p in spec.tables()[t2]["params"]:
                        if not p.settable or not p.for_model(False) or p.assign:
                            continue
                        if t2 == "PatchFx" and p.offset == 1:
                            continue
                        for raw in (p.min, p.max):
                            self.gt.writes = []
                            self.ok("gt_set_parameter", block=b, parameter=spec.display_name(t2, p), value=spec.show(p, raw))
                            addr = spec.TEMP_BASE[a2] + o2 + p.offset
                            self.assertEqual(self.gt.writes, [(addr, bytes(spec.encode(p, raw)))], (b, ft, p.name))
                            n += 1
        self.assertGreater(n, 1500)

    def test_set_fx_type_then_its_settings(self):
        self.ok("gt_set_parameter", block="fx1", parameter="fx type", value="pitch shifter")
        self.assertEqual(self.gt.get(self.t(1, spec.BLOCKS["fx1"][1], 1), 1)[0], 15)
        self.ok("gt_set_parameter", block="fx1", parameter="PS1:PITCH", value=12)
        self.assertEqual(self.gt.get(self.t(1, spec.off(0x33, 0), 1), 1)[0], 44)
        s = self.bad("gt_set_parameter", block="fx1", parameter="BODY", value=10)   # belongs to another FX type
        self.assertIn("no setting called", s)

    def test_refusals_send_nothing(self):
        cases = [dict(block="delay1", parameter="TIME", value=2500),
                 dict(block="delay1", parameter="TIME", value="abc"),
                 dict(block="delay1", parameter="NOPE", value=1),
                 dict(block="nope", parameter="TIME", value=1),
                 dict(block="master", parameter="CHAIN ELEMENT1", value="CHORUS"),
                 dict(block="common", parameter="Patch Name1", value="A"),
                 dict(block="fx4", parameter="SW", value="ON"),
                 dict(block="comp", parameter="SUSTAIN", value=float("nan")),
                 dict(block="comp", parameter="SUSTAIN", value=None),
                 dict(block="comp", parameter="SUSTAIN", value=[1]),
                 dict(block="comp", parameter=5, value=1),
                 dict(block=5, parameter="SUSTAIN", value=1),
                 dict(block="comp", parameter="SUSTAIN"),
                 dict(block="comp", parameter="SUSTAIN", value=1, extra=1)]
        for c in cases:
            self.bad("gt_set_parameter", **c)
        self.assertIn("chain", self.bad("gt_set_parameter", block="master", parameter="CHAIN ELEMENT1", value="CHORUS"))
        self.assertEqual(self.gt.writes, [])

    def test_rename(self):
        s = self.ok("gt_set_parameter", block="common", parameter="name", value="INHABIT")
        self.assertIn('"Premium Drive" -> "INHABIT"', s)
        self.assertEqual(self.gt.get(spec.TEMP_BASE[1], 16), b"INHABIT         ")
        for badname in ("x" * 17, "caf\u00e9", "a\nb", "\x00", 5, None, ["a"]):
            self.bad("gt_set_parameter", block="common", parameter="NAME", value=badname)
        self.assertEqual(len(self.gt.writes), 1)

    def test_effect_on_off_every_block(self):
        for b in tools_mod.SUMMARY_BLOCKS:
            if b == "fx4":
                self.bad("gt_set_effect", block=b, on=True)
                continue
            area, o, _, _ = spec.BLOCKS[b]
            for want, arg in ((1, True), (0, False), (1, "on"), (0, "OFF")):
                self.ok("gt_set_effect", block=b, on=arg)
                self.assertEqual(self.gt.get(self.t(area, o), 1)[0], want, b)
        for b in ("common", "master"):
            self.assertIn("on/off", self.bad("gt_set_effect", block=b, on=True))
        for v in ("maybe", 1, 0, None, [], 2.0):
            self.bad("gt_set_effect", block="comp", on=v)

    def test_write_not_kept_is_reported(self):
        self.gt.ignore_writes = True
        s = self.bad("gt_set_parameter", block="comp", parameter="SUSTAIN", value=55 if self.gt.get(self.t(1, spec.BLOCKS["comp"][1], 2), 1)[0] != 55 else 56)
        self.assertIn("didn't keep", s)

    def test_idempotent(self):
        for _ in range(3):
            self.ok("gt_set_parameter", block="comp", parameter="LEVEL", value=40)
        self.assertEqual(self.gt.get(self.t(1, spec.BLOCKS["comp"][1], 4), 1)[0], 40)


class TestFailures(Base):
    def test_not_plugged_in(self):
        self.make_port = lambda: FakePort(self.gt, names=("IAC Driver Bus 1",))
        self.dev._port_factory = self.make_port
        s = self.bad("gt_status")
        self.assertIn("isn't showing up", s)

    def test_listed_but_silent(self):
        self.gt.online = False
        self.assertIn("didn't answer", self.bad("gt_status"))
        self.gt.online = True
        self.ok("gt_status")          # recovers on the next call

    def test_wrong_device_with_similar_name(self):
        self.gt.answer_identity = False
        self.bad("gt_status")
        self.assertEqual(self.gt.writes, [])

    def test_unplugged_mid_session_then_back(self):
        self.ok("gt_status")
        self.gt.online = False
        self.assertIn("stopped answering", self.bad("gt_read_current_patch"))
        self.bad("gt_set_parameter", block="comp", parameter="LEVEL", value=1)
        self.gt.online = True
        self.ok("gt_status")
        self.assertTrue(self.ports[0].closed)
        self.assertEqual(len(self.ports), 3)

    def test_bad_checksums_ignored(self):
        self.ok("gt_status")
        self.gt.corrupt = True
        self.bad("gt_status")
        self.gt.corrupt = False
        self.ok("gt_status")

    def test_impossible_patch_number(self):
        self.gt.put(spec.SYSTEM_PATCH_NUMBER, sysex.nibbles_encode(900, 4))
        self.assertIn("impossible", self.bad("gt_status"))
        self.gt.put(spec.SYSTEM_PATCH_NUMBER, [0x7F, 0x7F, 0x7F, 0x7F])
        self.bad("gt_status")

    def test_garbage_values_from_gt_shown_safely(self):
        m = spec.BLOCKS["master"][1]
        self.gt.put(self.t(1, m, 0x61), [0x7F, 0x7F, 0x7F, 0x7F])
        self.gt.put(self.t(1, spec.BLOCKS["comp"][1], 1), [0x7F])
        self.assertIn("BPM (unreadable)", self.ok("gt_read_current_patch"))
        self.assertIn("127 (out of range)", self.ok("gt_read_current_patch", block="comp"))
        self.ok("gt_set_parameter", block="master", parameter="MASTER:BPM", value=120)

    def test_type_name_clash(self):
        # AC RESONANCE has its own TYPE setting; it must not be confused with the FX block's type
        self.gt.put(self.t(1, spec.BLOCKS["fx1"][1], 1), [1])
        self.ok("gt_set_parameter", block="fx1", parameter="TYPE", value="BRIGHT")
        self.assertEqual(self.gt.get(self.t(1, spec.off(0x25, 0)), 1)[0], 2)
        self.assertEqual(self.gt.get(self.t(1, spec.BLOCKS["fx1"][1], 1), 1)[0], 1)
        s = self.bad("gt_set_parameter", block="fx1", parameter="nope", value=1)
        self.assertIn("FX TYPE", s); self.assertIn("RESONANCE", s)

    def test_unknown_fx_type(self):
        self.gt.put(self.t(1, spec.BLOCKS["fx1"][1], 1), [99])
        self.bad("gt_read_current_patch", block="fx1")
        self.ok("gt_read_current_patch")

    def test_only_answers_first_port_tried_is_other(self):
        self.make_port = lambda: FakePort(self.gt, names=("GT-1000 DAW CTRL", "GT-1000"), gt_dest=201)
        self.dev._port_factory = self.make_port
        self.assertIn('"GT-1000"', self.ok("gt_status"))

    def test_unknown_tool_and_args(self):
        self.assertEqual(self.tools.call("nope", {}), ("Unknown tool.", True))
        self.assertTrue(self.tools.call("gt_status", [])[1])
        self.assertTrue(self.tools.call("gt_status", {"x": 1})[1])
        self.assertFalse(self.tools.call("gt_status", None)[1])


class TestBackupAndSave(Base):
    def test_full_backup_in_rounds_and_contents(self):
        for slot in (0, 1, 129, 249):
            fill_random_patch(self.gt, lambda a, s=slot: spec.user_area_base(a, s), self.rng)
        self.gt.set_name(spec.user_area_base(1, 249), "Last One")
        calls = [0]
        def clock():
            calls[0] += 1
            return calls[0] * 0.4       # each slot "takes" ~1 s, so a round holds about 40-50
        self.tools.clock = clock
        s = self.ok("gt_backup_user_patches")
        self.assertIn("Not finished", s)
        rounds = 1
        while "Not finished" in s:
            bid = s.split('backup_id "')[1].split('"')[0]
            start = s.split('start "')[1].split('"')[0]
            s = self.ok("gt_backup_user_patches", backup_id=bid, start=start)
            rounds += 1
            self.assertLess(rounds, 40)
        self.assertGreater(rounds, 2)
        self.assertIn("all 250", s)
        self.assertEqual(self.gt.writes, [])
        d = os.path.join(self.tmp, "data", "backups", bid)
        files = sorted(f for f in os.listdir(d) if f.startswith("U"))
        self.assertEqual(len(files), 250)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, files[0])).st_mode), 0o600)
        self.assertFalse([f for f in os.listdir(d) if f.endswith(".tmp")])
        for slot in (0, 129, 249):
            j = jload(os.path.join(d, "U%03d.json" % (slot + 1)))
            self.assertEqual(len(j["blocks"]), 135)
            for b in j["blocks"]:
                want = self.gt.get(spec.user_area_base(b["area"], slot) + b["offset"], len(b["data"]) // 2)
                self.assertEqual(bytes.fromhex(b["data"]), want)
        self.assertEqual(jload(os.path.join(d, "U250.json"))["name"], "Last One")
        self.assertEqual(jload(os.path.join(d, "manifest.json"))["done"], list(range(250)))
        # calling again on a finished backup changes nothing and says complete
        self.assertIn("complete", self.ok("gt_backup_user_patches", backup_id=bid))

    def test_backup_bad_arguments(self):
        for bid in ("../../etc", "..", "/tmp", "20260101-000000/../x", "", "a" * 300, 5, None, "20260101-000000"):
            s = self.bad("gt_backup_user_patches", backup_id=bid)
        self.bad("gt_backup_user_patches", start="U005")
        self.assertEqual(os.listdir(os.path.join(self.tmp, "data", "backups")), [])

    def test_backup_damaged_progress_file(self):
        bid = self.storage.new_backup_id()
        d = self.storage.backup_dir(bid)
        for content in ("{", "[]", '{"format":"x"}', '{"format":"gt1000-connector-backup-1","model":"GT-1000CORE","done":"all"}',
                        '{"format":"gt1000-connector-backup-1","model":"GT-1000CORE","done":[999]}',
                        '{"format":"gt1000-connector-backup-1","model":"<script>","done":[]}'):
            jwrite(os.path.join(d, "manifest.json"), content)
            s = self.bad("gt_backup_user_patches", backup_id=bid)
            self.assertNotIn("script", s)

    def test_backup_interrupted_by_unplug_resumes(self):
        n = [0]
        def clock():
            n[0] += 1
            if n[0] == 8:
                self.gt.online = False
            return 0
        self.tools.clock = clock
        s = self.bad("gt_backup_user_patches")
        self.gt.online = True
        self.tools.clock = lambda: 0
        bid = os.listdir(os.path.join(self.tmp, "data", "backups"))[0]
        s = self.ok("gt_backup_user_patches", backup_id=bid)
        self.assertIn("all 250", s)

    def _save_step1(self, slot="U005"):
        s = self.ok("gt_save_patch", slot=slot)
        return s, s.split('confirm "')[1].split('"')[0]

    def test_save_two_steps(self):
        slot = 4
        fill_random_patch(self.gt, lambda a: spec.user_area_base(a, slot), self.rng)
        self.gt.set_name(spec.user_area_base(1, slot), "Old Patch")
        before = dict(self.gt.mem)
        s, token = self._save_step1()
        self.assertIn('"Premium Drive" into U005, replacing "Old Patch"', s)
        self.assertEqual(self.gt.writes, [])                     # step 1 writes nothing
        bfiles = os.listdir(os.path.join(self.tmp, "data", "backups"))
        self.assertEqual(len(bfiles), 1)
        j = jload(os.path.join(self.tmp, "data", "backups", bfiles[0]))
        self.assertEqual(j["name"], "Old Patch")
        for b in j["blocks"]:
            self.assertEqual(bytes.fromhex(b["data"]), bytes(before.get(spec.user_area_base(b["area"], slot) + b["offset"] + i, 0) for i in range(len(b["data"]) // 2)))
        s = self.ok("gt_save_patch", slot="U005", confirm=token)
        self.assertIn('Saved "Premium Drive" into U005', s)
        for area, o, size in spec.patch_layout(False):
            self.assertEqual(self.gt.get(spec.user_area_base(area, slot) + o, size), self.gt.get(spec.TEMP_BASE[area] + o, size))
        # nothing outside U005's blocks changed
        lo = {a: spec.user_area_base(a, slot) for a in (1, 2, 3)}
        for addr, data in self.gt.writes:
            self.assertTrue(any(lo[a] <= addr and addr + len(data) <= lo[a] + spec.USER_STRIDE for a in lo))
            self.assertLessEqual(len(data), sysex.MAX_DT1_DATA)
        for addr, v in before.items():
            if not any(lo[a] <= addr < lo[a] + spec.USER_STRIDE for a in lo):
                self.assertEqual(self.gt.mem[addr], v)
        # the code can't be used twice
        self.assertIn("isn't valid", self.bad("gt_save_patch", slot="U005", confirm=token))

    def test_save_refusals(self):
        s, token = self._save_step1("U005")
        self.assertIn("different", self.bad("gt_save_patch", slot="U006", confirm=token))
        for c in ("", "zzzz", "0" * 8, "x" * 100, 5, None, ["a"], {"a": 1}):
            self.bad("gt_save_patch", slot="U005", confirm=c)
        for slot in ("P001", "U000", "U251", "", None, -1, 1.5, "../x"):
            self.bad("gt_save_patch", slot=slot)
        self.bad("gt_save_patch")
        self.assertEqual(self.gt.writes, [])

    def test_save_code_expires(self):
        s, token = self._save_step1()
        self.now[0] += 601
        self.bad("gt_save_patch", slot="U005", confirm=token)
        self.assertEqual(self.gt.writes, [])

    def test_save_refused_if_current_patch_changed(self):
        s, token = self._save_step1()
        self.gt.put(self.t(1, spec.BLOCKS["comp"][1], 4), [(self.gt.get(self.t(1, spec.BLOCKS["comp"][1], 4), 1)[0] + 1) % 16])
        self.assertIn("changed", self.bad("gt_save_patch", slot="U005", confirm=token))
        self.assertEqual(self.gt.writes, [])
        self.bad("gt_save_patch", slot="U005", confirm=token)

    def test_save_refused_if_target_changed(self):
        s, token = self._save_step1()
        self.gt.set_name(spec.user_area_base(1, 4), "Someone Else")
        self.assertIn("changed", self.bad("gt_save_patch", slot="U005", confirm=token))
        self.assertEqual(self.gt.writes, [])

    def test_save_write_not_kept(self):
        s, token = self._save_step1()
        self.gt.ignore_writes = True
        s = self.bad("gt_save_patch", slot="U005", confirm=token)
        self.assertIn("may now hold a mix", s)
        self.assertIn("before-save-U005-", s)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "data", "backups", s.split("backups > ")[1].split(")")[0])))

    def test_save_unplugged_midway(self):
        s, token = self._save_step1()
        orig = self.gt.handle
        count = [0]
        def handle(msg):
            if len(msg) > 7 and msg[7] == sysex.DT1:
                count[0] += 1
                if count[0] == 20:
                    self.gt.online = False
            return orig(msg)
        self.gt.handle = handle
        s = self.bad("gt_save_patch", slot="U005", confirm=token)
        self.assertIn("may now hold a mix", s)
        self.gt.handle = orig; self.gt.online = True
        s2, token2 = self._save_step1()          # recovers: a fresh step 1 and 2 complete the save
        self.ok("gt_save_patch", slot="U005", confirm=token2)
        self.assertEqual(len([f for f in os.listdir(os.path.join(self.tmp, "data", "backups"))]), 2)

    def test_edit_then_save_then_list(self):
        self.ok("gt_set_parameter", block="common", parameter="NAME", value="TAKEOVER")
        self.ok("gt_set_effect", block="reverb", on=True)
        self.ok("gt_set_parameter", block="reverb", parameter="E.LEVEL" if spec.find_param("PatchReverb", "E.LEVEL") else spec.tables()["PatchReverb"]["params"][2].name, value=spec.show(spec.tables()["PatchReverb"]["params"][2], spec.tables()["PatchReverb"]["params"][2].min) if not spec.find_param("PatchReverb", "E.LEVEL") else 30)
        s, token = self._save_step1("U009")
        self.ok("gt_save_patch", slot="U009", confirm=token)
        self.assertIn("U009  TAKEOVER", self.ok("gt_list_patches", start="U009", end="U009"))


class TestFullSize(Base):
    model_byte = 0x00

    def test_fx4_and_labels(self):
        s = self.ok("gt_status")
        self.assertIn("GT-1000 ", s + " ")
        self.assertIn("U01-1", s)
        self.ok("gt_read_current_patch", block="fx4")
        self.ok("gt_set_effect", block="fx4", on=True)
        self.assertEqual(self.gt.get(spec.TEMP_BASE[3] + spec.off(1, 0), 1)[0], 1)
        self.gt.put(spec.TEMP_BASE[3] + spec.off(1, 0) + 1, [spec.FX_TYPES.index("TREMOLO")])
        self.ok("gt_set_parameter", block="fx4", parameter="DEPTH", value=77)
        self.assertEqual(self.gt.get(spec.TEMP_BASE[3] + spec.off(0x19, 0) + 1, 1)[0], 77)
        self.assertRegex(self.ok("gt_read_current_patch"), r"fx4\s+ON")
        s = self.ok("gt_save_patch", slot="U01-2")
        self.assertIn("U01-2", s)


if __name__ == "__main__":
    unittest.main()
