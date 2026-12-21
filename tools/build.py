#!/usr/bin/env python3
"""Builds the release zip. Refuses to finish unless every check passes:
tables rebuild cleanly, every Python file compiles and uses only Python 3.8
syntax, the launcher has no syntax error, no private info is in any file,
and the whole test suite passes."""
import ast
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = "11"
NAME = "gt1000-mcp-v" + VERSION
SKIP_DIRS = {"__pycache__", "data", ".git", "dist"}
HARD = [r"/Users/[A-Za-z]", r"/home/[a-z]+/", r"\b192\.168\.\d+\.\d+", r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
        r"\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b", r"\b([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b",
        r"\.ts\.net", r"\.local\b"]


def files():
    for d, dirs, fs in os.walk(ROOT):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(fs):
            if f.endswith((".pyc", ".zip", ".so", ".tmp")) or f == ".DS_Store":
                continue
            yield os.path.join(d, f)


def fail(msg):
    sys.stderr.write("BUILD STOPPED: %s\n" % msg)
    sys.exit(1)


def main():
    if subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build_spec.py")], stdout=subprocess.DEVNULL).returncode:
        fail("parameter tables didn't build")
    private_words = [w for w in os.environ.get("GT_BUILD_PRIVATE_WORDS", "").split(",") if w]
    if not private_words:
        print("Note: GT_BUILD_PRIVATE_WORDS isn't set, so names (first, last, account) weren't searched for.")
    for path in files():
        rel = os.path.relpath(path, ROOT)
        with open(path, "rb") as f:
            raw = f.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            fail("%s isn't a text file; it doesn't belong in the release" % rel)
        if path.endswith(".py"):
            try:
                compile(text, rel, "exec", dont_inherit=True)
                ast.parse(text, filename=rel, feature_version=(3, 8))
            except (SyntaxError, ValueError) as e:
                fail("%s doesn't compile for Python 3.8: %s" % (rel, e))
        if rel != os.path.join("tools", "build.py"):
            for pat in HARD:
                m = re.search(pat, text)
                if m:
                    fail("private-looking text %r in %s" % (m.group(0), rel))
            for w in private_words:
                if w.lower() in text.lower():
                    fail("private word in %s" % rel)
    if subprocess.run(["bash", "-n", os.path.join(ROOT, "Install.command")]).returncode:
        fail("Install.command has a syntax error")
    with open(os.path.join(ROOT, "server", "gt1000conn", "spec.json")) as f:
        import json
        if len(json.load(f)["tables"]) != 60:
            fail("wrong number of tables")
    import shutil
    pythons = [sys.executable] + [p for p in (shutil.which("python3.12"), shutil.which("python3.11"),
                                              shutil.which("python3.10"), shutil.which("python3.9"), shutil.which("python3.8")) if p]
    seen = set()
    for py in pythons:
        ver = subprocess.run([py, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"], stdout=subprocess.PIPE).stdout.decode().strip()
        if ver in seen:
            continue
        seen.add(ver)
        r = subprocess.run([py, "-W", "error::ResourceWarning", "-m", "unittest", "discover", "-s", os.path.join(ROOT, "tests")],
                           cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        tail = r.stdout.decode("utf-8", "replace").strip().splitlines()[-3:]
        print("Python %s: %s" % (ver, " ".join(tail)))
        if r.returncode:
            sys.stderr.write(r.stdout.decode("utf-8", "replace")[-3000:])
            fail("tests failed on Python " + ver)
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    out = os.path.join(ROOT, "dist", NAME + ".zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path in files():
            rel = os.path.relpath(path, ROOT)
            info = zipfile.ZipInfo(NAME + "/" + rel.replace(os.sep, "/"), date_time=(2026, 12, 20, 0, 0, 0))
            mode = 0o755 if rel in ("Install.command",) else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(path, "rb") as f:
                z.writestr(info, f.read())
    print("built", os.path.relpath(out, ROOT), os.path.getsize(out), "bytes")


if __name__ == "__main__":
    main()
