#!/usr/bin/env python3
"""Installs the GT-1000 MCP for Claude Desktop on this Mac.

What it does, in order:
 1. Copies the program into a folder called GT1000-MCP in your home folder
    (your backups in its data folder are never touched).
 2. Adds one entry named "gt1000" to Claude Desktop's settings file, after
    saving a copy of that file next to it.
 3. Starts the program once to check it runs and looks for the GT over USB.

Run it by double-clicking Install.command.
"""
import json
import os
import shutil
import stat
import subprocess
import sys

ENTRY_NAME = "gt1000"
DEST_NAME = "GT1000-MCP"
OLD_DEST_NAME = "GT1000-Connector"   # name used up to v8
COPY_ITEMS = ["server", "tools", "specs", "LICENSES", "LICENSE", "README.md", "Install.command"]
MAX_CONFIG_BYTES = 5 * 1024 * 1024


class InstallError(Exception):
    pass


def say(msg=""):
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def copy_program(src_root, dest):
    if os.path.islink(dest):
        raise InstallError("%s is a link, not a real folder. Remove it and run Install again." % dest)
    if os.path.exists(dest) and not os.path.isdir(dest):
        raise InstallError("%s exists but isn't a folder. Move it and run Install again." % dest)
    os.makedirs(dest, exist_ok=True)
    if os.path.realpath(src_root) != os.path.realpath(dest):
        for item in COPY_ITEMS:
            s = os.path.join(src_root, item)
            d = os.path.join(dest, item)
            if not os.path.exists(s):
                raise InstallError("The download is missing '%s'. Unzip it again and retry." % item)
            if os.path.isdir(s):
                if os.path.islink(d):
                    raise InstallError("%s is a link. Remove it and run Install again." % d)
                shutil.copytree(s, d, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
            else:
                shutil.copy2(s, d)
    data = os.path.join(dest, "data")
    os.makedirs(data, exist_ok=True)
    os.chmod(data, 0o700)
    cmd = os.path.join(dest, "Install.command")
    if os.path.exists(cmd):
        os.chmod(cmd, os.stat(cmd).st_mode | stat.S_IXUSR)


def move_old_install(home, dest):
    """Up to v8 the program lived in GT1000-Connector. Move that folder, backups and all, to the
    new name so nothing is left behind. Never merges two folders."""
    old = os.path.join(home, OLD_DEST_NAME)
    if not os.path.lexists(old):
        return ""
    if os.path.islink(old) or not os.path.isdir(old):
        raise InstallError("%s exists but isn't a normal folder. Move it and run Install again." % old)
    if os.path.lexists(dest):
        return ("Note: both %s and %s are in your home folder. The older %s was left as it is; "
                "any backups in it are in its data folder." % (OLD_DEST_NAME, DEST_NAME, OLD_DEST_NAME))
    os.rename(old, dest)
    return "Moved your existing %s folder (with its backups) to the new name %s." % (OLD_DEST_NAME, DEST_NAME)


def load_config(path):
    if not os.path.exists(path):
        return {}
    if os.path.getsize(path) > MAX_CONFIG_BYTES:
        raise InstallError("Claude Desktop's settings file is unexpectedly large. Nothing was changed.")
    if not os.path.isfile(path):
        raise InstallError("Claude Desktop's settings file isn't a normal file, so it was left alone.")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except ValueError:
        raise InstallError("Claude Desktop's settings file isn't readable text, so it was left alone. "
                           "Nothing was changed in it.")
    if not text.strip():
        return {}
    try:
        cfg = json.loads(text)
    except (ValueError, RecursionError):
        raise InstallError("Claude Desktop's settings file isn't valid JSON, so it was left alone. "
                           "Open Claude Desktop > Settings > Developer > Edit Config, fix or empty "
                           "the file, then run Install again.")
    if not isinstance(cfg, dict):
        raise InstallError("Claude Desktop's settings file has an unexpected shape. Nothing was changed.")
    try:
        json.dumps(cfg, allow_nan=False)
    except (ValueError, RecursionError):
        raise InstallError("Claude Desktop's settings file holds a number that can't be written back "
                           "correctly, so it was left alone. Nothing was changed.")
    servers = cfg.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise InstallError("The mcpServers part of Claude Desktop's settings has an unexpected shape. "
                           "Nothing was changed.")
    return cfg


def write_config(path, cfg):
    text = json.dumps(cfg, indent=2, allow_nan=False)      # load_config already refused NaN/Infinity
    if os.path.exists(path):
        before = path + ".before-gt1000"
        if os.path.islink(before):
            os.unlink(before)
        shutil.copy2(path, before)
    # If the settings file is a link to a file kept somewhere else, update that file and keep the link.
    path = os.path.realpath(path)
    tmp = path + ".gt1000-tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text + "\n")
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def register(config_path, python, run_py):
    cfg = load_config(config_path)
    servers = cfg.setdefault("mcpServers", {})
    entry = {"command": python, "args": ["-I", run_py]}
    changed = servers.get(ENTRY_NAME) != entry
    if changed:
        servers[ENTRY_NAME] = entry
        write_config(config_path, cfg)
    return changed


def self_test(python, run_py):
    """Start the program the way Claude Desktop will and check it answers."""
    req = (
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}\n'
        '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
        '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"gt_status","arguments":{}}}\n'
    )
    try:
        p = subprocess.run([python, "-I", run_py], input=req.encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise InstallError("The program didn't start. Nothing else was changed.")
    lines = [l for l in p.stdout.decode("utf-8", "replace").splitlines() if l.strip()]
    try:
        replies = dict((r["id"], r) for r in (json.loads(l) for l in lines))
        tools = replies[2]["result"]["tools"]
        status = replies[3]["result"]
    except (ValueError, KeyError, TypeError):
        raise InstallError("The program started but didn't answer correctly.")
    if len(tools) != 16:
        raise InstallError("The program answered with the wrong number of tools.")
    text = status["content"][0]["text"]
    text = "".join(ch if (32 <= ord(ch) < 127 or ch == "\n") else "?" for ch in text)[:600]
    return (not status.get("isError")), text


def main(home=None, src_root=None, python=None, out=say):
    home = home or os.path.expanduser("~")
    src_root = src_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # Use the stable path the launcher found (for example /opt/homebrew/bin/python3), not the
    # versioned folder it points into: that folder disappears when Python is updated.
    python = python or os.environ.get("GT_PYTHON") or os.path.abspath(sys.executable)
    if not os.path.isabs(python) or not os.access(python, os.X_OK):
        raise InstallError("Python wasn't found where the launcher said it was.")
    if sys.version_info < (3, 8):
        raise InstallError("Python 3.8 or newer is needed.")
    claude_dir = os.path.join(home, "Library", "Application Support", "Claude")
    if not os.path.isdir(claude_dir):
        raise InstallError("Claude Desktop doesn't look installed on this Mac (its settings folder "
                           "is missing). Install and open Claude Desktop once, then run Install again.")
    config_path = os.path.join(claude_dir, "claude_desktop_config.json")
    load_config(config_path)         # settings that can't be read stop the install before anything is moved
    dest = os.path.join(home, DEST_NAME)
    if os.path.lexists(os.path.join(home, OLD_DEST_NAME)) and not os.path.lexists(dest):
        # Check the new program starts before moving the old install, so a broken download
        # never leaves Claude Desktop pointing at a folder that has moved.
        self_test(python, os.path.join(src_root, "server", "run.py"))
    note = move_old_install(home, dest)
    if note:
        out(note)
    out("Step 1 of 3: copying the program into the %s folder in your home folder..." % DEST_NAME)
    copy_program(src_root, dest)
    run_py = os.path.join(dest, "server", "run.py")
    out("Step 2 of 3: checking the program starts...")
    found, text = self_test(python, run_py)
    out("Step 3 of 3: adding it to Claude Desktop...")
    changed = register(config_path, python, run_py)
    out("")
    out("Installed." if changed else "Already installed. Settings were already correct.")
    out("")
    out("GT check: " + text)
    out("")
    out("Next: quit Claude Desktop completely (Command-Q) and open it again.")
    out("The program now lives in the %s folder in your home folder." % DEST_NAME)
    out("Your backups will be kept there too: %s > data > backups" % DEST_NAME)
    out("The folder you unzipped is no longer needed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except InstallError as e:
        say("")
        say("Install stopped: " + str(e))
        sys.exit(1)
    except OSError as e:
        say("")
        say("Install stopped: this Mac wouldn't let the installer read or write a file (%s: %s)." % (
            e.strerror or "error", os.path.basename(str(e.filename or "?"))))
        sys.exit(1)
