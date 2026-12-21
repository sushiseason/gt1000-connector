import io, json, os, shutil, stat, subprocess, sys, tempfile, unittest
import _path
import install

ROOT = _path.ROOT


class TestInstall(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.claude = os.path.join(self.home, "Library", "Application Support", "Claude")
        os.makedirs(self.claude)
        self.cfg = os.path.join(self.claude, "claude_desktop_config.json")
        self.lines = []

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_install(self, src=ROOT):
        return install.main(home=self.home, src_root=src, python=sys.executable, out=self.lines.append)

    def raw(self):
        with open(self.cfg) as f:
            return f.read()

    def read_cfg(self):
        with open(self.cfg) as f:
            return json.load(f)

    def test_fresh_install(self):
        self.assertEqual(self.run_install(), 0)
        dest = os.path.join(self.home, "GT1000-MCP")
        cfg = self.read_cfg()
        e = cfg["mcpServers"]["gt1000"]
        self.assertEqual(e, {"command": sys.executable, "args": ["-I", os.path.join(dest, "server", "run.py")]})
        self.assertTrue(os.path.isfile(os.path.join(dest, "server", "gt1000conn", "spec.json")))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dest, "data")).st_mode), 0o700)
        self.assertTrue(os.stat(os.path.join(dest, "Install.command")).st_mode & stat.S_IXUSR)
        self.assertFalse(os.path.exists(os.path.join(dest, "tests")))
        self.assertFalse(os.path.exists(self.cfg + ".gt1000-tmp"))
        text = "\n".join(self.lines)
        self.assertIn("Installed.", text)
        self.assertIn("GT check:", text)
        self.assertIn("Command-Q", text)
        # the installed copy really starts
        p = subprocess.run([e["command"]] + e["args"], input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(len(json.loads(p.stdout)["result"]["tools"]), 12)

    def test_keeps_other_settings_and_backs_up(self):
        original = {"mcpServers": {"other": {"command": "x", "args": ["y"]}}, "theme": "dark", "nested": {"a": [1, 2]}}
        with open(self.cfg, "w") as f:
            json.dump(original, f)
        self.run_install()
        cfg = self.read_cfg()
        self.assertEqual(cfg["mcpServers"]["other"], original["mcpServers"]["other"])
        self.assertEqual(cfg["theme"], "dark"); self.assertEqual(cfg["nested"], {"a": [1, 2]})
        self.assertIn("gt1000", cfg["mcpServers"])
        with open(self.cfg + ".before-gt1000") as f:
            self.assertEqual(json.load(f), original)

    def test_second_run_changes_nothing_and_keeps_backups(self):
        self.run_install()
        dest = os.path.join(self.home, "GT1000-MCP")
        os.makedirs(os.path.join(dest, "data", "backups", "20260101-000000"))
        with open(os.path.join(dest, "data", "backups", "20260101-000000", "U001.json"), "w") as f:
            f.write("{}")
        before = self.raw()
        mtime = os.stat(self.cfg).st_mtime_ns
        self.lines = []
        self.run_install()
        self.assertEqual(self.raw(), before)
        self.assertEqual(os.stat(self.cfg).st_mtime_ns, mtime)
        self.assertIn("Already installed", "\n".join(self.lines))
        self.assertTrue(os.path.exists(os.path.join(dest, "data", "backups", "20260101-000000", "U001.json")))
        # running the installed copy's own installer (source == destination) also works
        self.run_install(src=dest)

    def test_damaged_settings_left_alone(self):
        for content in ("{not json", "[]", '"x"', '{"mcpServers": []}', '{"mcpServers": "x"}', "5"):
            with open(self.cfg, "w") as f:
                f.write(content)
            with self.assertRaises(install.InstallError):
                self.run_install()
            self.assertEqual(self.raw(), content)
            self.assertFalse(os.path.exists(self.cfg + ".before-gt1000"))

    def test_empty_settings_file(self):
        open(self.cfg, "w").close()
        self.run_install()
        self.assertEqual(list(self.read_cfg()["mcpServers"]), ["gt1000"])

    def test_no_claude_desktop(self):
        shutil.rmtree(self.claude)
        with self.assertRaises(install.InstallError) as cm:
            self.run_install()
        self.assertIn("Claude Desktop", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.home, "GT1000-MCP")))

    def test_destination_is_a_link(self):
        target = tempfile.mkdtemp()
        try:
            os.symlink(target, os.path.join(self.home, "GT1000-MCP"))
            with self.assertRaises(install.InstallError):
                self.run_install()
            self.assertEqual(os.listdir(target), [])
            self.assertFalse(os.path.exists(self.cfg))
        finally:
            shutil.rmtree(target)

    def _old_install(self):
        """An install made by v8 or earlier: GT1000-Connector with backups, registered."""
        old = os.path.join(self.home, "GT1000-Connector")
        for item in install.COPY_ITEMS:
            s = os.path.join(ROOT, item)
            (shutil.copytree if os.path.isdir(s) else shutil.copy2)(s, os.path.join(old, item))
        b = os.path.join(old, "data", "backups", "20261220-154349")
        os.makedirs(b)
        with open(os.path.join(b, "U001.json"), "w") as f:
            f.write('{"name": "Swell"}')
        with open(os.path.join(old, "data", "backups", "before-save-U006-20261220-155354.json"), "w") as f:
            f.write("{}")
        with open(self.cfg, "w") as f:
            json.dump({"mcpServers": {"gt1000": {"command": sys.executable, "args": ["-I", os.path.join(old, "server", "run.py")]}}}, f)
        return old

    def test_moves_old_install_with_backups(self):
        old = self._old_install()
        self.run_install()
        new = os.path.join(self.home, "GT1000-MCP")
        self.assertFalse(os.path.exists(old))
        with open(os.path.join(new, "data", "backups", "20261220-154349", "U001.json")) as f:
            self.assertEqual(f.read(), '{"name": "Swell"}')
        self.assertTrue(os.path.exists(os.path.join(new, "data", "backups", "before-save-U006-20261220-155354.json")))
        self.assertEqual(self.read_cfg()["mcpServers"]["gt1000"]["args"], ["-I", os.path.join(new, "server", "run.py")])
        self.assertIn("Moved your existing GT1000-Connector folder", "\n".join(self.lines))

    def test_both_folders_never_merged(self):
        old = self._old_install()
        self.run_install()                       # moves it
        old = self._old_install()                # an old folder appears again
        self.lines = []
        self.run_install()
        self.assertTrue(os.path.exists(os.path.join(old, "data", "backups", "20261220-154349", "U001.json")))
        self.assertIn("both GT1000-Connector and GT1000-MCP", "\n".join(self.lines))

    def test_old_install_not_moved_if_new_program_is_broken(self):
        old = self._old_install()
        before = self.raw()
        src = tempfile.mkdtemp()
        try:
            for item in install.COPY_ITEMS:
                s = os.path.join(ROOT, item)
                (shutil.copytree if os.path.isdir(s) else shutil.copy2)(s, os.path.join(src, item))
            with open(os.path.join(src, "server", "run.py"), "w") as f:
                f.write("raise SystemExit(3)\n")
            with self.assertRaises(install.InstallError):
                self.run_install(src=src)
            self.assertTrue(os.path.exists(os.path.join(old, "data", "backups", "20261220-154349", "U001.json")))
            self.assertFalse(os.path.exists(os.path.join(self.home, "GT1000-MCP")))
            self.assertEqual(self.raw(), before)
        finally:
            shutil.rmtree(src)

    def test_old_name_that_is_not_a_folder(self):
        for make in (lambda p: open(p, "w").close(), lambda p: os.symlink(tempfile.gettempdir(), p)):
            p = os.path.join(self.home, "GT1000-Connector")
            make(p)
            with self.assertRaises(install.InstallError):
                self.run_install()
            self.assertFalse(os.path.exists(os.path.join(self.home, "GT1000-MCP")))
            os.unlink(p)

    def test_broken_program_is_not_registered(self):
        src = tempfile.mkdtemp()
        try:
            for item in install.COPY_ITEMS:
                s = os.path.join(ROOT, item)
                (shutil.copytree if os.path.isdir(s) else shutil.copy2)(s, os.path.join(src, item))
            with open(os.path.join(src, "server", "run.py"), "w") as f:
                f.write("raise SystemExit(3)\n")
            with self.assertRaises(install.InstallError):
                self.run_install(src=src)
            self.assertFalse(os.path.exists(self.cfg))
        finally:
            shutil.rmtree(src)

    def test_incomplete_download(self):
        src = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(ROOT, "server"), os.path.join(src, "server"))
            with self.assertRaises(install.InstallError):
                self.run_install(src=src)
            self.assertFalse(os.path.exists(self.cfg))
        finally:
            shutil.rmtree(src)

    def test_double_click_launcher(self):
        launcher = os.path.join(ROOT, "Install.command")
        self.assertEqual(subprocess.run(["bash", "-n", launcher]).returncode, 0)
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin"}
        p = subprocess.run(["bash", launcher], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd="/", timeout=60)
        out = p.stdout.decode()
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("Installed.", out)
        self.assertIn("gt1000", self.read_cfg()["mcpServers"])
        shutil.rmtree(self.claude)
        p = subprocess.run(["bash", launcher], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd="/", timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertIn("Install stopped", p.stdout.decode())
        self.assertNotIn("Traceback", p.stdout.decode())

    def test_python_path_is_not_resolved_to_a_versioned_folder(self):
        tmp = tempfile.mkdtemp()
        try:
            link = os.path.join(tmp, "python3")
            os.symlink(os.path.realpath(sys.executable), link)       # like /opt/homebrew/bin/python3 -> Cellar/3.x/...
            install.main(home=self.home, src_root=ROOT, python=link, out=self.lines.append)
            self.assertEqual(self.read_cfg()["mcpServers"]["gt1000"]["command"], link)
            os.environ["GT_PYTHON"] = link
            try:
                install.main(home=self.home, src_root=ROOT, out=self.lines.append)
            finally:
                del os.environ["GT_PYTHON"]
            self.assertEqual(self.read_cfg()["mcpServers"]["gt1000"]["command"], link)
            for bad in ("python3", os.path.join(tmp, "missing")):
                with self.assertRaises(install.InstallError):
                    install.main(home=self.home, src_root=ROOT, python=bad, out=self.lines.append)
        finally:
            shutil.rmtree(tmp)

    def test_home_with_spaces_and_quotes(self):
        home2 = tempfile.mkdtemp(suffix=" it's \"odd\" $HOME `x`")
        try:
            os.makedirs(os.path.join(home2, "Library", "Application Support", "Claude"))
            install.main(home=home2, src_root=ROOT, python=sys.executable, out=self.lines.append)
            with open(os.path.join(home2, "Library", "Application Support", "Claude", "claude_desktop_config.json")) as f:
                e = json.load(f)["mcpServers"]["gt1000"]
            p = subprocess.run([e["command"]] + e["args"], input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n', stdout=subprocess.PIPE, timeout=30)
            self.assertEqual(json.loads(p.stdout)["result"], {})
        finally:
            shutil.rmtree(home2, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
