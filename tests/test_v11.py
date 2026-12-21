"""Tests for the v11 security audit: each one fails on v10."""
import io, json, os, queue, random, shutil, sys, tempfile, threading, time, unittest
import unittest.mock as mock
import _path
import install
from test_tools import Base
from gt1000conn import coremidi, device as device_mod, mcp, spec, storage as storage_mod, sysex, tools as tools_mod
from gt1000conn.lock import CallLock

ROOT = _path.ROOT


def printable(s):
    return all(32 <= ord(c) < 127 or c == "\n" for c in s)


class TestNumbers(Base):
    def test_huge_numbers_get_a_short_plain_answer(self):
        inout = spec.tables()["SystemInOut"]["params"][0].name
        for v in (10 ** 400, -10 ** 400, 1e308, -1e308, "9" * 60, "-" + "9" * 60, 10 ** 9 + 1):
            for name, args in (("gt_set_parameter", dict(block="comp", parameter="LEVEL", value=v)),
                               ("gt_set_stored_parameter", dict(slots="U001", block="comp", parameter="LEVEL", value=v)),
                               ("gt_set_system", dict(section="inout", parameter=inout, value=v)),
                               ("gt_set_assign", dict(assign=1, settings={"TARGET": v})),
                               ("gt_set_assign", dict(assign=1, settings={"TARGET MIN": v}))):
                self.gt.writes = []
                s = self.bad(name, **args)
                self.assertLess(len(s), 400, s)
                self.assertNotIn("Something went wrong", s)
                self.assertEqual(self.gt.writes, [])

    def test_only_plain_digits_count_as_numbers(self):
        for v in ("\u0663", "U\u0660\u0660\u0665", "\u00b2", "\uff15", "5\n", "U005\n"):
            self.bad("gt_select_patch", patch=v) if v not in ("5\n", "U005\n") else None
            self.bad("gt_set_assign", assign=v, settings={"SW": "ON"}) if v not in ("5\n",) else None
            self.bad("gt_set_parameter", block="comp", parameter="LEVEL", value=v) if v not in ("5\n", "U005\n") else self.bad(
                "gt_set_parameter", block="comp", parameter="LEVEL", value="U005\n")
        s = self.bad("gt_set_assign", assign="\u00b2", settings={"SW": "ON"})
        self.assertIn("1 to 16", s)
        self.bad("gt_list_patches", bank="preset", start="\u00b2")
        self.bad("gt_backup_user_patches", backup_id="20260101-000000\n")
        self.assertFalse(storage_mod.BACKUP_ID.match("20260101-000000\n"))
        self.assertFalse(storage_mod.SAVE_FILE.match("before-save-U005-20260101-000000.json\n"))


class TestReadCannotHang(unittest.TestCase):
    def test_steady_unrelated_data_does_not_keep_a_read_waiting(self):
        other = sysex.build_dt1(0x10, sysex.addr_to_int((0x10, 0, 0, 0)), [1])

        class Endless(object):
            def get(self, timeout=None):
                time.sleep(0.01)
                return other

        class Port(object):
            received = Endless()
            def drain(self): return 0
            def send(self, m, dest=None): pass

        d = device_mod.Device(lambda: None, name_hint="")
        d.port, d.model, d.dev = Port(), "GT-1000CORE", 0x10
        result = []

        def go():
            try:
                d.read(sysex.addr_to_int((0x20, 0, 0, 0)), 4)
                result.append("answered")
            except device_mod.NoReply:
                result.append("noreply")
        t = threading.Thread(target=go, daemon=True)
        t0 = time.time()
        t.start(); t.join(5)
        self.assertEqual(result, ["noreply"])
        self.assertLess(time.time() - t0, 3)

    def test_pieces_of_the_answer_still_extend_the_wait(self):
        addr = sysex.addr_to_int((0x20, 0, 0, 0))
        msgs = [sysex.build_dt1(0x10, addr + i, [i]) for i in range(4)]

        class Slow(object):
            def get(self, timeout=None):
                if not msgs:
                    raise queue.Empty
                time.sleep(device_mod.CHUNK_TIMEOUT * 0.6)
                return msgs.pop(0)

        class Port(object):
            received = Slow()
            def drain(self): return 0
            def send(self, m, dest=None): pass

        d = device_mod.Device(lambda: None, name_hint="")
        d.port, d.model, d.dev = Port(), "GT-1000CORE", 0x10
        self.assertEqual(d.read(addr, 4), bytes([0, 1, 2, 3]))

    def test_drain_stops_during_a_flood(self):
        class Api(object):
            class cm(object):
                MIDIClientCreate = staticmethod(lambda n, a, b, r: 0)
                MIDIInputPortCreate = staticmethod(lambda *a: 0)
                MIDIOutputPortCreate = staticmethod(lambda *a: 0)
            class cf(object):
                CFRelease = staticmethod(lambda x: None)
            ReadProc = staticmethod(lambda f: f)
            def cfstr(self, s): return 1
        p = coremidi.MidiPort(api=Api(), arm=True)

        class Never(object):
            maxsize = 8
            n = 0
            def get_nowait(self):
                Never.n += 1
                return b"x"
        p.received = Never()
        self.assertEqual(p.drain(), 16)


class TestStorageLinks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.s = storage_mod.Storage(os.path.join(self.tmp, "data"))
        self.victim = os.path.join(self.tmp, "victim")
        with open(self.victim, "w") as f:
            f.write("precious")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def victim_text(self):
        with open(self.victim) as f:
            return f.read()

    def test_link_at_the_temporary_name_is_not_written_through(self):
        target = os.path.join(self.s.backups, "x.json")
        os.symlink(self.victim, target + ".tmp")
        self.s.write_json(target, {"a": 1})
        self.assertEqual(self.victim_text(), "precious")
        self.assertFalse(os.path.islink(target))
        with open(target) as f:
            self.assertEqual(json.load(f), {"a": 1})

    def test_link_at_the_final_name_is_replaced_not_followed(self):
        target = os.path.join(self.s.backups, "y.json")
        os.symlink(self.victim, target)
        self.s.write_json(target, {"b": 2})
        self.assertEqual(self.victim_text(), "precious")
        self.assertFalse(os.path.islink(target))

    def test_log_link_is_not_written_through(self):
        os.symlink(self.victim, os.path.join(self.s.logs, "gt1000-mcp.log"))
        self.s.log("hello")
        self.assertEqual(self.victim_text(), "precious")

    def test_linked_folders_are_refused(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        shutil.rmtree(self.s.backups)
        os.symlink(outside, self.s.backups)
        shutil.rmtree(self.s.logs)
        os.symlink(outside, self.s.logs)
        s = storage_mod.Storage(os.path.join(self.tmp, "data"))
        with self.assertRaises(ValueError):
            s.write_json(os.path.join(s.backups, "q.json"), {})
        s.log("hello")
        self.assertEqual(os.listdir(outside), [])

    def test_files_are_private(self):
        target = os.path.join(self.s.backups, "z.json")
        old = os.umask(0)
        try:
            self.s.write_json(target, {})
            self.s.log("x")
        finally:
            os.umask(old)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.join(self.s.logs, "gt1000-mcp.log")).st_mode & 0o777, 0o600)


class TestFailuresAreReportedTruthfully(Base):
    def test_disk_full_is_named_and_the_gt_connection_is_kept(self):
        self.ok("gt_status")
        port = self.dev.port
        with mock.patch.object(self.storage, "write_json", side_effect=OSError(28, "No space left on device")):
            self.gt.writes = []
            for name, args in (("gt_save_patch", dict(slot="U005")),
                               ("gt_set_stored_parameter", dict(slots="U001", block="comp", parameter="LEVEL", value=5)),
                               ("gt_backup_user_patches", {})):
                s = self.bad(name, **args)
                self.assertIn("data folder", s)
                self.assertIn("No saved patch was changed", s)
            self.assertEqual(self.gt.writes, [])
        self.assertIs(self.dev.port, port)

    def test_lock_file_that_cannot_be_opened(self):
        self.tools.lock = CallLock(os.path.join(self.tmp, "missing", "gt.lock"))
        s = self.bad("gt_status")
        self.assertIn("data folder", s)

    def test_unexpected_failure_during_a_save_says_the_slot_may_be_mixed(self):
        s = self.ok("gt_save_patch", slot="U005")
        token = s.split('confirm "')[1].split('"')[0]
        with mock.patch.object(self.dev, "write_layout", side_effect=RuntimeError("boom")):
            s = self.bad("gt_save_patch", slot="U005", confirm=token)
        self.assertIn("may now hold a mix", s)
        self.assertIn("before-save-U005", s)
        self.assertNotIn("boom", s)

    def test_unexpected_failure_while_editing_saved_patches_says_how_far_it_got(self):
        s = self.ok("gt_set_stored_parameter", slots="U001-U004", block="comp", parameter="LEVEL", value=7)
        token = s.split('confirm "')[1].split('"')[0]
        real = self.dev.write
        calls = []

        def flaky(addr, data, **kw):
            calls.append(addr)
            if len(calls) == 3:
                raise RuntimeError("boom")
            return real(addr, data, **kw)
        with mock.patch.object(self.dev, "write", side_effect=flaky):
            s = self.bad("gt_set_stored_parameter", slots="U001-U004", block="comp", parameter="LEVEL", value=7, confirm=token)
        self.assertIn("Stopped after 2 of 4", s)
        self.assertIn("before-edit-", s)
        self.assertNotIn("boom", s)

    def test_internal_error_message_does_not_claim_nothing_changed(self):
        with mock.patch.object(self.tools, "_gt_set_effect", side_effect=RuntimeError("boom")):
            s = self.bad("gt_set_effect", block="comp", on=True)
        self.assertNotIn("Nothing was saved", s)
        self.assertIn("Read the patch again", s)
        self.assertNotIn("boom", s)


class TestToneStudio(Base):
    def test_preset_list_does_not_switch_editor_mode_while_tone_studio_is_open(self):
        self.gt.names_need_editor = True
        self.tools.studio = lambda: True
        self.ok("gt_status")
        self.gt.writes = []
        s = self.bad("gt_list_patches", bank="preset", start="P001", end="P002")
        self.assertIn("TONE STUDIO", s)
        self.assertEqual(self.gt.writes, [])
        self.tools.studio = lambda: False
        self.assertIn("Preset 1", self.ok("gt_list_patches", bank="preset", start="P001", end="P002"))
        self.assertFalse(self.gt.editor_mode())

    def test_system_changes_are_marked_as_needing_care(self):
        t = next(t for t in tools_mod.TOOLS if t["name"] == "gt_set_system")
        self.assertTrue(t["annotations"]["destructiveHint"])
        self.assertIn("clearly asked", t["description"])
        for t in tools_mod.TOOLS:
            if t["name"] in ("gt_save_patch", "gt_restore_patch", "gt_set_stored_parameter", "gt_set_system"):
                self.assertTrue(t["annotations"]["destructiveHint"], t["name"])


class TestMidiOpenFailure(unittest.TestCase):
    def test_half_open_connection_is_closed(self):
        for failing in ("MIDIInputPortCreate", "MIDIOutputPortCreate"):
            opened, closed = [], []

            class CM(object):
                def MIDIClientCreate(self, n, a, b, r):
                    r._obj.value = 7; opened.append("client"); return 0
                def MIDIInputPortCreate(self, c, n, cb, x, r):
                    if failing == "MIDIInputPortCreate":
                        return -1
                    r._obj.value = 8; opened.append("in"); return 0
                def MIDIOutputPortCreate(self, c, n, r):
                    return -1
                def MIDIPortDispose(self, p):
                    closed.append("in"); return 0
                def MIDIClientDispose(self, c):
                    closed.append("client"); return 0
                def MIDIPortDisconnectSource(self, *a): return 0

            class Api(object):
                cm = CM()
                ReadProc = staticmethod(lambda f: f)
                class cf(object):
                    CFRelease = staticmethod(lambda x: None)
                def cfstr(self, s): return 1
            with self.assertRaises(coremidi.MidiError):
                coremidi.MidiPort(api=Api(), arm=True)
            self.assertEqual(sorted(opened), sorted(closed))

    def test_callbacks_are_kept_alive_after_close(self):
        self.assertGreaterEqual(coremidi.MidiPort._recent_callbacks.maxlen, 8)


class TestInstallerSettingsFile(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.claude = os.path.join(self.home, "Library", "Application Support", "Claude")
        os.makedirs(self.claude)
        self.cfg = os.path.join(self.claude, "claude_desktop_config.json")
        self.old = os.path.join(self.home, "GT1000-Connector")
        os.makedirs(os.path.join(self.old, "data", "backups", "20260101-000000"))

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_install(self):
        return install.main(home=self.home, src_root=ROOT, python=sys.executable, out=lambda *a: None)

    def refused(self, raw):
        with open(self.cfg, "wb") as f:
            f.write(raw)
        with self.assertRaises(install.InstallError):
            self.run_install()
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), raw)
        # nothing was moved or copied before the settings problem was found
        self.assertTrue(os.path.isdir(self.old))
        self.assertFalse(os.path.exists(os.path.join(self.home, "GT1000-MCP")))
        self.assertFalse(os.path.exists(self.cfg + ".before-gt1000"))

    def test_unreadable_settings_stop_the_install_before_anything_moves(self):
        self.refused(b'{"a": "\xff\xfe"}')
        self.refused(b"[" * 100000)
        self.refused(b'{"mcpServers": {}, "n": 1e999}')
        self.refused(b'{"n": NaN}')
        self.refused(b'[1, 2]')
        self.refused(b'{"mcpServers": 5}')

    def test_settings_that_are_a_folder(self):
        os.mkdir(self.cfg)
        with self.assertRaises(install.InstallError):
            self.run_install()
        self.assertTrue(os.path.isdir(self.old))

    def test_linked_settings_file_stays_a_link(self):
        real = os.path.join(self.home, "dotfiles", "claude.json")
        os.makedirs(os.path.dirname(real))
        with open(real, "w") as f:
            json.dump({"keep": 1}, f)
        os.symlink(real, self.cfg)
        self.assertEqual(self.run_install(), 0)
        self.assertTrue(os.path.islink(self.cfg))
        with open(real) as f:
            cfg = json.load(f)
        self.assertEqual(cfg["keep"], 1)
        self.assertIn("gt1000", cfg["mcpServers"])
        with open(self.cfg + ".before-gt1000") as f:
            self.assertEqual(json.load(f), {"keep": 1})

    def test_link_planted_at_the_temporary_name(self):
        victim = os.path.join(self.home, "victim")
        with open(victim, "w") as f:
            f.write("precious")
        os.symlink(victim, self.cfg + ".gt1000-tmp")
        self.assertEqual(self.run_install(), 0)
        with open(victim) as f:
            self.assertEqual(f.read(), "precious")
        with open(self.cfg) as f:
            self.assertIn("gt1000", json.load(f)["mcpServers"])
        self.assertEqual(os.stat(self.cfg).st_mode & 0o777, 0o600)


class TestCompareSize(Base):
    def test_two_unrelated_patches_give_a_reply_of_limited_size(self):
        from fake_gt import fill_random_patch
        fill_random_patch(self.gt, lambda a: spec.user_area_base(a, 5), random.Random(99))
        fill_random_patch(self.gt, lambda a: spec.user_area_base(a, 6), random.Random(98))
        s = self.ok("gt_compare_patches", a="U006", b="U007")
        self.assertLess(len(s), 13000)
        self.assertIn("more settings than fit", s)
        self.assertTrue(printable(s))


class TestBackupResume(Base):
    def test_an_old_unfinished_backup_cannot_be_continued(self):
        times = iter(range(1000, 100000, 30))       # every look at the clock is 30 s later: one patch per round
        self.tools.clock = lambda: next(times)
        s = self.ok("gt_backup_user_patches")
        self.assertIn("Not finished", s)
        bid = s.split("Backup ")[1].split(":")[0]
        start = s.split('start "')[1].split('"')[0]
        self.assertIn("Not finished", self.ok("gt_backup_user_patches", backup_id=bid, start=start))
        d = os.path.join(self.storage.backups, bid)
        before = sorted(os.listdir(d))
        self.tools.clock = lambda: 1000 + 3 * 3600
        s = self.bad("gt_backup_user_patches", backup_id=bid, start=start)
        self.assertIn("too long ago", s)
        self.assertEqual(sorted(os.listdir(d)), before)
        self.tools.clock = lambda: 500                 # a clock that went backwards is refused too
        self.bad("gt_backup_user_patches", backup_id=bid, start=start)


WORDS = ["comp", "master", "fx1", "common", "LEVEL", "SW", "NAME", "TEMPO HOLD", "U001", "U250", "U251", "P001", "current",
         "user", "preset", "ON", "OFF", "inout", "midi", "USB IN THRU", "20260101-000000", "U001-U003", "", " ", "0", "-1",
         "<script>window.__pwned=1</script>", "../../x", "\x00", "A" * 300, "\u0663", "1e999", "$(touch PWNED)"]


def rnd_value(rng, depth=0):
    k = rng.randint(0, 11)
    if k == 0: return None
    if k == 1: return rng.choice([True, False])
    if k == 2: return rng.randint(-5, 300)
    if k == 3: return rng.choice([10 ** 30, -10 ** 30, 10 ** 400, -10 ** 400, 2 ** 63, 1.5, -0.0, 1e308])
    if k == 4 and depth < 2: return [rnd_value(rng, depth + 1) for _ in range(rng.randint(0, 3))]
    if k == 5 and depth < 2: return dict((rng.choice(WORDS), rnd_value(rng, depth + 1)) for _ in range(rng.randint(0, 3)))
    return rng.choice(WORDS)


class TestFuzz(Base):
    def test_random_calls_never_break_out(self):
        rng = random.Random(int(os.environ.get("GT_FUZZ_SEED", "11")))
        read_only = set(tools_mod.TOOL_NAMES) - set(tools_mod.WRITE_TOOLS)
        schemas = dict((t["name"], list(t["inputSchema"]["properties"])) for t in tools_mod.TOOLS)
        names = sorted(n for n in tools_mod.TOOL_NAMES if n not in ("gt_hardware_check",))
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            for i in range(2500):
                name = rng.choice(names)
                props = schemas[name]
                args = dict((p, rnd_value(rng)) for p in props if rng.random() < 0.8)
                if rng.random() < 0.6:                # mostly valid, with one or two bad parts
                    good = {"block": rng.choice(["comp", "master", "fx1", "common", "assign1", "led"]),
                            "parameter": rng.choice(["LEVEL", "SW", "NAME", "TEMPO HOLD", "TYPE", "TARGET"]),
                            "slots": rng.choice(["U001", "U002-U004", 3]), "slot": "U005", "patch": "U002",
                            "section": rng.choice(["inout", "midi", "common"]), "assign": rng.randint(1, 16),
                            "settings": {rng.choice(["SW", "TARGET", "TARGET MIN", "MODE"]): rnd_value(rng)},
                            "on": rng.choice([True, False, "on"]), "a": "U001", "b": "current", "bank": "user",
                            "start": "U001", "end": "U003",
                            "value": rng.choice([1, 5, 20, "ON", "OFF", "50"])}
                    for p in props:
                        if p in good and rng.random() < 0.85:
                            args[p] = good[p]
                if name == "gt_backup_user_patches":
                    args.setdefault("backup_id", "20260101-000000")     # never start a full 250-patch backup here
                if name == "gt_compare_patches" and rng.random() < 0.9:
                    args["a"] = rng.choice([None, 5.5, "x", [], "U999"])
                before = len(self.gt.writes)
                text, err = self.tools.call(name, args)
                self.assertIsInstance(text, str); self.assertIsInstance(err, bool)
                self.assertTrue(printable(text), (name, args))
                self.assertLess(len(text), 20000)
                self.assertNotIn("Something went wrong", text, (name, args))
                self.assertNotIn(self.tmp, text)
                if name in read_only:
                    self.assertEqual(len(self.gt.writes), before, (name, args))
                if name in ("gt_save_patch", "gt_restore_patch", "gt_set_stored_parameter"):
                    # no confirm code was ever given out for these arguments, so nothing in a user slot may change
                    for addr, _ in self.gt.writes[before:]:
                        self.assertLess(addr, spec.USER_BASE[1], (name, args))
        finally:
            os.chdir(cwd)
        for d, _, fs in os.walk(self.tmp):
            for f in fs:
                self.assertTrue(os.path.realpath(os.path.join(d, f)).startswith(os.path.realpath(self.storage.root)), f)
        self.assertFalse(os.path.exists("/tmp/PWNED"))

    def test_random_protocol_lines(self):
        rng = random.Random(int(os.environ.get("GT_FUZZ_SEED", "12")))
        out = io.BytesIO()
        srv = mcp.Server(self.tools, out=out)
        methods = ["initialize", "ping", "tools/list", "tools/call", "resources/list", "prompts/list", "x", "", None, 5]
        for i in range(1500):
            msg = {"jsonrpc": rng.choice(["2.0", "2.0", "2.0", "1.0", None]), "method": rng.choice(methods)}
            if rng.random() < 0.8:
                msg["id"] = rng.choice([1, "a", None, 1.5, True, [], "x" * 300, -1, 10 ** 30])
            if rng.random() < 0.8:
                msg["params"] = rng.choice([{}, [], None, 5, {"name": rng.choice(sorted(tools_mod.TOOL_NAMES) + ["x", None, 5]),
                                                               "arguments": rnd_value(rng)}])
            line = json.dumps(msg).encode()
            if rng.random() < 0.1:
                line = line[:rng.randint(0, len(line))] + bytes(rng.randint(0, 255) for _ in range(rng.randint(0, 6)))
            if b'"gt_backup_user_patches"' in line or b'"gt_hardware_check"' in line:
                continue
            out.seek(0); out.truncate()
            srv.handle_line(line)
            raw = out.getvalue()
            self.assertLessEqual(raw.count(b"\n"), 1)
            self.assertTrue(all(32 <= b < 127 or b == 10 for b in raw))
            if raw:
                json.loads(raw)
                self.assertNotIn(b"Something went wrong", raw, line)


if __name__ == "__main__":
    unittest.main()
