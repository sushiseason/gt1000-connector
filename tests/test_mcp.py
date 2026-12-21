import io, json, os, random, subprocess, sys, unittest
import _path
from test_tools import Base
from gt1000conn import mcp, tools as tools_mod

ROOT = _path.ROOT


class TestMcp(Base):
    def setUp(self):
        Base.setUp(self)
        self.out = io.BytesIO()
        self.srv = mcp.Server(self.tools, out=self.out)

    def send(self, obj):
        self.out.seek(0); self.out.truncate()
        self.srv.handle_line(obj if isinstance(obj, bytes) else json.dumps(obj).encode())
        lines = self.out.getvalue().splitlines()
        for l in lines:
            self.assertTrue(all(32 <= b < 127 for b in l))
        return [json.loads(l) for l in lines]

    def test_handshake_and_list(self):
        r = self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}})[0]
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(r["result"]["serverInfo"]["name"], "gt1000-mcp")
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})[0]["result"]["protocolVersion"], mcp.PROTOCOL_VERSIONS[0])
        self.assertEqual(self.send({"jsonrpc": "2.0", "method": "notifications/initialized"}), [])
        self.assertTrue(self.srv.initialized)
        tl = self.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})[0]["result"]["tools"]
        self.assertEqual([t["name"] for t in tl], ["gt_status", "gt_hardware_check", "gt_read_current_patch", "gt_list_patches", "gt_select_patch", "gt_set_parameter", "gt_set_effect", "gt_set_assign", "gt_set_chain", "gt_backup_user_patches", "gt_save_patch", "gt_restore_patch", "gt_compare_patches", "gt_set_stored_parameter", "gt_read_system", "gt_set_system"])
        for t in tl:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertFalse(t["inputSchema"]["additionalProperties"])
            self.assertTrue(t["description"])
        ro = {t["name"]: t["annotations"]["readOnlyHint"] for t in tl}
        self.assertEqual([n for n, v in ro.items() if not v], ["gt_select_patch", "gt_set_parameter", "gt_set_effect", "gt_set_assign", "gt_set_chain", "gt_save_patch", "gt_restore_patch", "gt_set_stored_parameter", "gt_set_system"])
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 4, "method": "ping"})[0]["result"], {})
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": "a", "method": "resources/list"})[0]["result"], {"resources": []})
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 5, "method": "nope"})[0]["error"]["code"], -32601)
        # A 2026-07-28 client probes with server/discover first; "method not found" tells it to
        # fall back to the initialize handshake this program speaks.
        r = self.send({"jsonrpc": "2.0", "id": "discover-1", "method": "server/discover", "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}})[0]
        self.assertEqual(r["error"]["code"], -32601)
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 6, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})[0]["result"]["protocolVersion"], "2025-11-25")

    def test_call(self):
        r = self.send({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "gt_status", "arguments": {}}})[0]
        self.assertFalse(r["result"]["isError"])
        self.assertIn("GT-1000CORE", r["result"]["content"][0]["text"])
        r = self.send({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "gt_status"}})[0]
        self.assertFalse(r["result"]["isError"])
        r = self.send({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "gt_set_parameter", "arguments": {"block": "comp", "parameter": "LEVEL", "value": 999}}})[0]
        self.assertTrue(r["result"]["isError"])
        for name in ("rm", "", None, 5, "__proto__", "gt_status\n", ["gt_status"]):
            r = self.send({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": name}})[0]
            self.assertEqual(r["error"]["code"], -32602)

    def test_hostile_messages(self):
        cases = [b"{", b"nonsense", b"\xff\xfe", b"[]", b"[1,2]", b"5", b'"x"', b"null", b"{}",
                 b'{"jsonrpc":"1.0","id":1,"method":"ping"}',
                 b'{"jsonrpc":"2.0","id":{"a":1},"method":"ping"}', b'{"jsonrpc":"2.0","id":true,"method":"ping"}',
                 b'{"jsonrpc":"2.0","id":1.5,"method":"ping"}',
                 b'{"jsonrpc":"2.0","id":1,"method":5}', b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":[1]}',
                 b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"gt_set_parameter","arguments":{"block":"comp","parameter":"LEVEL","value":NaN}}}',
                 b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"gt_set_parameter","arguments":{"block":"comp","parameter":"LEVEL","value":Infinity}}}',
                 b'{"jsonrpc":"2.0","id":1,"method":"ping","params":' + b"[" * 50 + b"]" * 50 + b"}",
                 b'{"jsonrpc":"2.0","id":1,"method":"ping","params":' + b"[" * 100000 + b"]" * 100000 + b"}",
                 b'{"jsonrpc":"2.0","id":"' + b"x" * 300 + b'","method":"ping"}',
                 b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"gt_status","arguments":"x"}}',
                 b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"gt_status","arguments":{"__proto__":{"a":1}}}}',
                 b"x" * (mcp.MAX_LINE + 10)]
        for c in cases:
            rs = self.send(c)
            self.assertEqual(len(rs), 1, c[:60])
            r = rs[0]
            self.assertTrue("error" in r or r["result"].get("isError") is True, (c[:80], r))
        # notifications and stray responses are never answered
        for c in (b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"gt_save_patch","arguments":{"slot":"U001"}}}',
                  b'{"jsonrpc":"2.0","method":"nope"}', b'{"jsonrpc":"2.0","id":4,"result":{}}', b"", b"   "):
            self.assertEqual(self.send(c), [])
        self.assertEqual(self.gt.writes, [])

    def test_random_json_fuzz(self):
        r = random.Random(4)
        atoms = [None, True, False, 0, -1, 1e308, "", "gt_status", "tools/call", "2.0", "x" * 100, [], {}, "U001", "comp", "\u0000", "\ud83d"]
        def rnd(d=0):
            k = r.random()
            if d > 3 or k < 0.4:
                return r.choice(atoms)
            if k < 0.7:
                return [rnd(d + 1) for _ in range(r.randint(0, 3))]
            return {r.choice(["jsonrpc", "id", "method", "params", "name", "arguments", "slot", "block", "parameter", "value", "on", "confirm", "backup_id", "start", "end"]): rnd(d + 1) for _ in range(r.randint(0, 5))}
        names = sorted(tools_mod.TOOL_NAMES)
        for i in range(3000):
            if i % 2:
                msg = rnd()
            else:
                msg = {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": r.choice(names), "arguments": rnd(1)}}
            try:
                data = json.dumps(msg).encode()
            except (ValueError, UnicodeEncodeError):
                continue
            for o in self.send(data):
                self.assertIn("jsonrpc", o)
                if "result" in o and "content" in o["result"]:
                    self.assertNotIn("Something went wrong inside", o["result"]["content"][0]["text"], msg)
        # random arguments never reached a save or wrote outside the selected patch
        from gt1000conn import spec
        for addr, data in self.gt.writes:
            self.assertTrue(any(spec.TEMP_BASE[a] <= addr < spec.TEMP_BASE[a] + spec.USER_STRIDE for a in (1, 2, 3)))
        log = os.path.join(self.tmp, "data", "logs", "gt1000-mcp.log")
        if os.path.exists(log):
            with open(log) as f:
                self.assertNotIn("internal error", f.read())

    def test_serve_stream(self):
        inp = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n' + b"y" * (mcp.MAX_LINE * 2 + 5) + b"\n" + b'\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n{"jsonrpc":"2.0","id":3,"method":"ping"}')
        self.srv.serve(inp)
        rs = [json.loads(l) for l in self.out.getvalue().splitlines()]
        self.assertEqual([r.get("id") for r in rs], [1, None, 2, 3])


class TestRealProcess(unittest.TestCase):
    def test_runs_isolated_and_stdout_is_clean(self):
        import tempfile, shutil
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(ROOT, "server"), os.path.join(tmp, "server"), ignore=shutil.ignore_patterns("__pycache__"))
            # a planted json.py next to where it's started must not be loaded
            with open(os.path.join(tmp, "json.py"), "w") as f:
                f.write("raise SystemExit('planted module ran')\n")
            req = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"gt_status","arguments":{}}}\n'
            p = subprocess.run([sys.executable, "-I", os.path.join(tmp, "server", "run.py")], input=req, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                               env={"PYTHONPATH": tmp, "PATH": os.environ.get("PATH", "")})
            lines = p.stdout.splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0])["id"], 1)
            r = json.loads(lines[1])["result"]
            text = r["content"][0]["text"]
            if sys.platform == "darwin":
                # On a Mac the real MIDI system loads. With a GT plugged in the status
                # works; without one the reply is the plain "isn't showing up" message.
                if r["isError"]:
                    self.assertIn("GT", text)
                    self.assertNotIn("Traceback", text)
                else:
                    self.assertIn("Connected to the", text)
            else:
                self.assertTrue(r["isError"])
                self.assertIn("CoreMIDI", text)
            self.assertEqual(p.returncode, 0)
            import stat
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(tmp, "data")).st_mode), 0o700)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
