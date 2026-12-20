"""MCP (Model Context Protocol) over stdin/stdout: how Claude Desktop talks
to this program. One JSON-RPC 2.0 message per line.

stdout carries protocol messages only. Nothing else is ever printed there.
"""
import json
import sys
import threading

from . import tools as tools_mod

SERVER_NAME = "gt1000-connector"
SERVER_VERSION = "7.0.0"
PROTOCOL_VERSIONS = ["2025-06-18", "2025-11-25", "2025-03-26", "2024-11-05"]
MAX_LINE = 1024 * 1024          # 1 MB per message
MAX_DEPTH = 20

INSTRUCTIONS = (
    "Tools for a BOSS GT-1000/GT-1000CORE connected to this Mac by USB. Edits with gt_set_parameter "
    "gt_set_effect and gt_set_chain change the selected patch live but are not saved; gt_save_patch "
    "saves them into a user slot and gt_restore_patch writes a backup into a user slot, each in two "
    "steps, and step 2 needs the user's clear yes. Read a block with gt_read_current_patch before "
    "changing it to get exact setting names. Run gt_hardware_check once on a newly connected GT."
)


class ProtocolError(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


def _no_constants(name):
    raise ValueError("NaN/Infinity not allowed")


def _depth(obj, d=0):
    if d > MAX_DEPTH:
        raise ValueError("too deeply nested")
    if isinstance(obj, dict):
        for v in obj.values():
            _depth(v, d + 1)
    elif isinstance(obj, list):
        for v in obj:
            _depth(v, d + 1)


def parse_message(line):
    if len(line) > MAX_LINE:
        raise ProtocolError(-32600, "Message too large")
    try:
        text = line.decode("utf-8") if isinstance(line, (bytes, bytearray)) else line
        obj = json.loads(text, parse_constant=_no_constants)
        _depth(obj)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ProtocolError(-32700, "Parse error")
    return obj


class Server(object):
    def __init__(self, tools, out=None, log=None):
        self.tools = tools
        self.out = out or sys.stdout.buffer
        self.log = log or (lambda *a: None)
        self._wlock = threading.Lock()
        self.initialized = False

    def send(self, obj):
        data = json.dumps(obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"
        with self._wlock:
            self.out.write(data)
            self.out.flush()

    def error(self, mid, code, message):
        self.send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})

    def handle_line(self, line):
        line = line.strip()
        if not line:
            return
        try:
            msg = parse_message(line)
        except ProtocolError as e:
            self.error(None, e.code, e.message)
            return
        if isinstance(msg, list):
            self.error(None, -32600, "Batches are not supported")
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            self.error(None, -32600, "Invalid request")
            return
        method = msg.get("method")
        mid = msg.get("id")
        has_id = "id" in msg
        if has_id and not (mid is None or isinstance(mid, str) or (isinstance(mid, int) and not isinstance(mid, bool))):
            self.error(None, -32600, "Invalid id")
            return
        if isinstance(mid, str) and len(mid) > 200:
            self.error(None, -32600, "Invalid id")
            return
        if not isinstance(method, str):
            if has_id and ("result" in msg or "error" in msg):
                return  # a response to something we never asked; ignore
            self.error(mid if has_id else None, -32600, "Invalid request")
            return
        params = msg.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if has_id:
                self.error(mid, -32602, "Invalid params")
            return
        if not has_id:
            # notification: never answered
            if method == "notifications/initialized":
                self.initialized = True
            return
        try:
            result = self.dispatch(method, params)
        except ProtocolError as e:
            self.error(mid, e.code, e.message)
            return
        except Exception:
            self.log("dispatch failure")
            self.error(mid, -32603, "Internal error")
            return
        self.send({"jsonrpc": "2.0", "id": mid, "result": result})

    def dispatch(self, method, params):
        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return {"protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": INSTRUCTIONS}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": tools_mod.TOOLS}
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or name not in tools_mod.TOOL_NAMES:
                raise ProtocolError(-32602, "Unknown tool")
            text, is_error = self.tools.call(name, args)
            return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}
        if method == "resources/list":
            return {"resources": []}
        if method == "prompts/list":
            return {"prompts": []}
        raise ProtocolError(-32601, "Method not found")

    def serve(self, inp=None):
        inp = inp or sys.stdin.buffer
        while True:
            line = inp.readline(MAX_LINE + 2)
            if not line:
                return
            if len(line) > MAX_LINE:
                # swallow the rest of an oversized line
                while line and not line.endswith(b"\n"):
                    line = inp.readline(MAX_LINE + 2)
                self.error(None, -32600, "Message too large")
                continue
            self.handle_line(line)
