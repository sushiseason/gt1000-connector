#!/usr/bin/env python3
"""Regenerate specs/*.tbl straight from BOSS's own PDF text.

The PDF (GT-1000 / GT-1000CORE MIDI Implementation) is BOSS's and is not
included in this project. To regenerate the tables from a copy of it:

  W=297; H=841     # half the page width, full height, in points (A4)
  for p in $(seq 1 42); do
    pdftotext -layout -f $p -l $p -x 0  -y 0 -W $W -H $H in.pdf - >> cols.txt
    pdftotext -layout -f $p -l $p -x $W -y 0 -W $W -H $H in.pdf - >> cols.txt
  done
  python3 tools/pdf_to_tbl.py cols.txt

Each table's rows are copied as printed, and its printed "Total Size" is kept
so the build can check the rows add up to it.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "specs")
HEADER = re.compile(r"^\* \[([^\]]+)\]\s*$")
ROW = re.compile(r"^\|(#?)\s*([0-9A-F]{2} [0-9A-F]{2})\s*\|\s*([01a-h]{4} [01a-h]{4})\s*\|(.*)\|\s*$")
CONT = re.compile(r"^\|\s*\|\s*\|(.*)\|\s*$")
TOTAL = re.compile(r"^\|\s*(00 00 [0-9A-F]{2} [0-9A-F]{2})\s*\|\s*Total Size\s*\|\s*$")
TARGET = re.compile(r"^\|\s*(\d{1,4})\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*(\(\*+\))?\s*$")
ELIDE = re.compile(r"^\|\s*:\s*\|")
NUMBERED = re.compile(r"^\| ([0-9A-F]{2}) ([0-9A-F]{2}) \| (\S+ \S+) \| (.*?)(\d+) (\(.*\)) \|$")
WANT = {"PatchEfct2", "PatchMstDelay2", "PatchCommon", "PatchEfct", "PatchComp", "PatchDist", "PatchPreamp", "PatchNs", "PatchEq", "PatchDelay",
        "PatchMstDelay", "PatchChorus", "PatchReverb", "PatchPedalFx", "PatchFx", "Assign",
        "PatchStompBox", "PatchLed",
        "SystemCommon", "SystemControl", "SystemControl2", "SystemMidi", "SystemInOut", "SystemEfct",
        "SystemPitch", "SystemInputSetting"}
ALIAS = {"PatchDist1": "PatchDist", "PatchPreampA": "PatchPreamp", "PatchNs1": "PatchNs", "PatchEq1": "PatchEq",
         "PatchDelay1": "PatchDelay", "PatchFx1": "PatchFx"}


def table_name(header):
    first = header.split(",")[0].strip().replace("(*)", "")
    if first in ALIAS:
        return ALIAS[first]
    m = re.match(r"^PatchFx1([A-Z].*)$", first)
    if m:
        return "PatchFx" + m.group(1)
    return first


def fill_elided(name, rows):
    """Expand 'ELEMENT2, :, ELEMENT49' into every row in between."""
    out = []
    i = 0
    while i < len(rows):
        if rows[i] != ":":
            out.append(rows[i])
            i += 1
            continue
        # find the numbered row before (skipping its notes) and the one after
        k = len(out) - 1
        while k >= 0 and out[k].startswith("| | |"):
            k -= 1
        j = i + 1
        while j < len(rows) and rows[j] == ":":
            j += 1
        a = NUMBERED.match(out[k]) if k >= 0 else None
        b = NUMBERED.match(rows[j]) if j < len(rows) else None
        if not a or not b or a.group(4) != b.group(4) or a.group(3) != b.group(3) or a.group(6) != b.group(6):
            if name in WANT or name.startswith("PatchFx"):
                sys.exit("can't expand abbreviated rows in " + name)
            return [r for r in rows if r != ":"]
        o1 = int(a.group(1), 16) * 128 + int(a.group(2), 16)
        o2 = int(b.group(1), 16) * 128 + int(b.group(2), 16)
        n1, n2 = int(a.group(5)), int(b.group(5))
        if o2 - o1 != n2 - n1 or n2 <= n1:
            sys.exit("abbreviated rows in %s don't add up" % name)
        notes = out[k + 1:]
        for step in range(1, n2 - n1):
            o = o1 + step
            out.append("| %02X %02X | %s | %s%d %s |" % (o // 128, o % 128, a.group(3), a.group(4), n1 + step, a.group(6)))
            out.extend(n for n in notes if "group param" not in n and len(n) < 20)
        i = j
    return out


def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        raw = [l.replace("\f", "").rstrip() for l in f.read().split("\n")]
    # a table header can wrap onto a second line; join it back
    lines = []
    k = 0
    while k < len(raw):
        s = raw[k]
        if s.strip().startswith("* [") and "]" not in s:
            while "]" not in s and k + 1 < len(raw):
                k += 1
                s = s.rstrip() + " " + raw[k].strip()
        lines.append(s)
        k += 1
    if True:
        pass
    tables = {}
    i = 0
    while i < len(lines):
        m = HEADER.match(lines[i].strip())
        if not m:
            i += 1
            continue
        name = table_name(m.group(1))
        rows, total = [], None
        j = i + 1
        while j < len(lines):
            s = lines[j].strip()
            if HEADER.match(s):
                break
            t = TOTAL.match(s)
            if t:
                total = t.group(1)
                break
            r = ROW.match(s)
            c = CONT.match(s)
            if ELIDE.match(s):
                rows.append(":")          # BOSS abbreviates a run of numbered rows with ":"
            elif r:
                rows.append("|%s %s | %s | %s |" % (r.group(1), r.group(2), r.group(3), re.sub(r"\s+", " ", r.group(4)).strip()))
            elif c:
                text = re.sub(r"\s+", " ", c.group(1)).strip()
                if text:
                    rows.append("| | | %s |" % text)
            j += 1
        rows = fill_elided(name, rows)
        if name.startswith("PatchFx") or name in WANT:
            if total is None or not rows:
                sys.exit("table %s is incomplete in the PDF text" % name)
            if name in tables:
                sys.exit("table %s appears twice" % name)
            tables[name] = (rows, total)
        i = j + 1
    for name, (rows, total) in sorted(tables.items()):
        with open(os.path.join(OUT, name + ".tbl"), "w", encoding="utf-8") as f:
            f.write("=== %s\n%s\n| %s |Total Size |\n" % (name, "\n".join(r.replace("| ", "| ", 1) if not r.startswith("|#") else r for r in rows), total))
    # assign targets
    targets = {}
    seen_start = False
    for s in lines:
        if "ASSIGN TARGET TABLE" in s:
            seen_start = True
        if not seen_start:
            continue
        m = TARGET.match(s.strip())
        if m:
            n = int(m.group(1))
            entry = (m.group(2).strip(), re.sub(r"\s+", " ", m.group(3)).strip(), bool(m.group(4)))
            if n in targets and targets[n] != entry:
                sys.exit("target %d listed twice with different text" % n)
            targets[n] = entry
    with open(os.path.join(OUT, "AssignTargets.txt"), "w", encoding="utf-8") as f:
        for n in sorted(targets):
            g, p, star = targets[n]
            f.write("%d | %s | %s |%s\n" % (n, g, p, " (*)" if star else ""))
    print("tables written:", len(tables), " assign targets:", len(targets), "highest:", max(targets))


if __name__ == "__main__":
    main()
