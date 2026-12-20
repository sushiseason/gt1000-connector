#!/usr/bin/env python3
"""Starts the GT-1000 Connector. Claude Desktop runs this file.

It speaks MCP on stdin/stdout, so it is not meant to be run by hand.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    if sys.version_info < (3, 8):
        sys.stderr.write("GT-1000 Connector needs Python 3.8 or newer.\n")
        return 1
    out = sys.stdout.buffer
    sys.stdout = sys.stderr          # stray prints can never corrupt the protocol
    from gt1000conn.coremidi import MidiPort
    from gt1000conn.device import Device
    from gt1000conn.mcp import Server
    from gt1000conn.lock import CallLock
    from gt1000conn.procs import StudioCheck
    from gt1000conn.storage import Storage
    from gt1000conn.tools import Tools
    storage = Storage(os.path.join(os.path.dirname(HERE), "data"))
    device = Device(lambda: MidiPort(), log=storage.log)
    tools = Tools(device, storage, lock=CallLock(os.path.join(storage.root, "gt.lock")), studio_check=StudioCheck())
    server = Server(tools, out=out, log=storage.log)
    try:
        server.serve()
    finally:
        device.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
