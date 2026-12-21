#!/usr/bin/env python3
"""Turn BOSS's GT-1000 parameter tables (specs/*.tbl) into server/gt1000conn/spec.json.

The .tbl files are BOSS's MIDI Implementation tables, generated from the
document's text by tools/pdf_to_tbl.py. Each row looks like:

    | 00 05 | 0aaa aaaa | TONE (14 - 114) |
    | | | -50 - 50 |                         <- what the raw values mean on screen
    |# 00 01 | 0000 aaaa | |                  <- first byte of a 4-byte value
    | 00 04 | 0000 dddd | TIME (1 - 2018) |

Run:  python3 tools/build_spec.py
It refuses to write the JSON if any table can't be read cleanly.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SPEC_DIR = os.path.join(ROOT, "specs")
OUT = os.path.join(ROOT, "server", "gt1000conn", "spec.json")

ROW = re.compile(r"^\|(#?)\s*([0-9A-F]{2}) ([0-9A-F]{2})\s*\|\s*([01a-h ]{9})\s*\|(.*)\|\s*$")
CONT = re.compile(r"^\|\s*\|\s*\|(.*)\|\s*$")
NAME_RANGE = re.compile(r"^(.*?)\s*\((-?\d+)\s*-\s*(-?\d+)\)\s*$")
NAME_FIXED = re.compile(r"^(.*?)\s*\((-?\d+)\)\s*$")
NUM = re.compile(r"^([^0-9+\-]*?)([+\-]?\d+(?:\.\d+)?)([^0-9]*)$")


def lin(hi, lo):
    """Two 7-bit address bytes -> one number."""
    return hi * 128 + lo


def parse_table(path):
    name = None
    total = None
    params = []
    pending = None  # multi-byte group being collected
    last = None
    with open(path, encoding="utf-8") as f:
        lines = [ln.rstrip("\n") for ln in f]
    if not lines or not lines[0].startswith("=== "):
        raise ValueError("%s: missing header" % path)
    name = lines[0][4:].strip()
    for n, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        m = ROW.match(line)
        if m:
            hash_, b1, b2, bits, rest = m.groups()
            off = lin(int(b1, 16), int(b2, 16))
            label = rest.strip()
            if hash_:
                if pending is not None:
                    raise ValueError("%s:%d nested multi-byte group" % (path, n))
                pending = {"offset": off, "count": 1, "bits": [bits.strip()]}
                if label:
                    raise ValueError("%s:%d named first nibble" % (path, n))
                continue
            if pending is not None:
                if off != pending["offset"] + pending["count"]:
                    raise ValueError("%s:%d gap inside multi-byte group" % (path, n))
                pending["count"] += 1
                pending["bits"].append(bits.strip())
                if not label:
                    continue
                start, nbytes = pending["offset"], pending["count"]
                for b in pending["bits"]:
                    if not re.match(r"^0000 [a-h]{4}$", b):
                        raise ValueError("%s:%d unexpected nibble layout %r" % (path, n, b))
                pending = None
            else:
                start, nbytes = off, 1
                if not label:
                    raise ValueError("%s:%d unnamed single byte" % (path, n))
            mr = NAME_RANGE.match(label)
            mf = NAME_FIXED.match(label)
            mset = re.match(r"^(.*?)\s*\((-?\d+(?:,\s*-?\d+)+)\)\s*$", label)
            listed = False
            if mset:
                # a list of allowed raw values, not a range (e.g. Tuner Type (1, 3)): shown, never written
                vals = [int(v) for v in mset.group(2).split(",")]
                pname, lo, hi = mset.group(1).strip(), min(vals), max(vals)
                listed = True
            elif mr:
                pname, lo, hi = mr.group(1).strip(), int(mr.group(2)), int(mr.group(3))
            elif mf:
                pname, lo, hi = mf.group(1).strip(), int(mf.group(2)), int(mf.group(2))
            else:
                raise ValueError("%s:%d can't read name/range from %r" % (path, n, label))
            if lo > hi:
                raise ValueError("%s:%d range backwards" % (path, n))
            if nbytes == 1 and hi > 127:
                raise ValueError("%s:%d single byte value over 127" % (path, n))
            if nbytes == 4 and hi > 0xFFFF:
                raise ValueError("%s:%d 4-nibble value over 65535" % (path, n))
            if nbytes not in (1, 2, 4, 8):
                raise ValueError("%s:%d unexpected value size %d" % (path, n, nbytes))
            if nbytes == 8 and hi > 0x7FFFFFFF:
                raise ValueError("%s:%d 8-nibble value too large" % (path, n))
            only = None
            if "(**)" in pname:
                only = "core"            # BOSS: (**) = GT-1000CORE only
            elif "(*)" in pname:
                only = "full"            # BOSS: (*) = GT-1000 only
            pname = pname.replace("(**)", "").replace("(*)", "").strip()
            extra = None
            ms = re.match(r"^STOMPBOX \((\w+)\),?$", pname)
            if ms:
                pname = "STOMPBOX " + ms.group(1)     # one per effect; the name in brackets tells them apart
            mx = re.match(r"^(.*?)\s*\((.*)\)$", pname)
            if mx and not pname.upper().startswith("N/A"):
                pname, extra = mx.group(1).strip(), mx.group(2).strip().replace("GT-10000", "GT-1000")
            last = {"name": pname, "offset": start, "bytes": nbytes, "min": lo, "max": hi,
                    "desc": [], "fixed": pname.upper().startswith("N/A") or nbytes == 8 or listed,
                    "only": only, "extra": extra}
            # an 8-nibble value (the LED "ON OFF STATE") is kept by the GT itself: shown, never written
            params.append(last)
            continue
        m = CONT.match(line)
        if m:
            if last is None:
                raise ValueError("%s:%d note before any parameter" % (path, n))
            last["desc"].append(m.group(1).strip())
            continue
        mt = re.match(r"^\|\s*00 00 ([0-9A-F]{2}) ([0-9A-F]{2})\s*\|\s*Total Size", line)
        if mt:
            total = lin(int(mt.group(1), 16), int(mt.group(2), 16))
            continue
        if line.startswith("|---") or line.startswith("+---"):
            continue
        raise ValueError("%s:%d unrecognised line %r" % (path, n, line))
    if pending is not None:
        raise ValueError("%s: unfinished multi-byte group" % path)
    # offsets must be strictly increasing and must not overlap
    end = None
    for p in params:
        if end is not None and p["offset"] < end:
            raise ValueError("%s: %s overlaps previous parameter" % (path, p["name"]))
        end = p["offset"] + p["bytes"]
    if total is None:
        raise ValueError("%s: no Total Size line" % path)
    first = params[0]["offset"]
    if end - first != total:
        raise ValueError("%s: rows add up to %d bytes but BOSS prints Total Size %d" % (path, end - first, total))
    return name, params


def split_tokens(text):
    # Join wrapped lines, drop footnote markers like "*4" and "*1"
    text = re.sub(r"\*\d+", "", text)
    toks = [t.strip() for t in text.split(",")]
    return [t for t in toks if t]


def decimals(s):
    return len(s.split(".")[1]) if "." in s else 0


def range_token(tok):
    """'0 - 100', '1ms - 2000ms', '-50 - -1', 'TAP:40 - 250', 'P1 - P20' ->
    (prefix, start, end, suffix, places) or None."""
    unit = ""
    mu = re.match(r"^(.*?)\s*\[(.+)\]$", tok)
    if mu:
        tok, unit = mu.group(1).strip(), mu.group(2).strip()
    parts = re.split(r"\s+-\s+", tok)
    if len(parts) < 2:
        return None
    first, lastp = parts[0], parts[-1]
    a, b = NUM.match(first), NUM.match(lastp)
    if not a or not b:
        return None
    pre_a, num_a, suf_a = a.groups()
    pre_b, num_b, suf_b = b.groups()
    if suf_a.strip() != suf_b.strip():
        if suf_a.strip() and not suf_b.strip():
            pass
        elif suf_b.strip() and not suf_a.strip():
            suf_a = suf_b
        else:
            return None
    prefix = pre_a if pre_a else pre_b
    if pre_a and pre_b and pre_a.strip() != pre_b.strip():
        return None
    # every middle point must also be numeric
    for mid in parts[1:-1]:
        if not NUM.match(mid):
            return None
    suffix = (suf_a or suf_b).strip()
    if unit:
        suffix = (suffix + " " + unit).strip()
    places = max(decimals(num_a), decimals(num_b))
    plus = num_b.startswith("+") or num_a.startswith("+")
    return {"prefix": prefix.strip(), "start": float(num_a), "end": float(num_b),
            "suffix": suffix, "places": places, "plus": plus}


def fmt_num(v, places, plus, prefix, suffix):
    s = ("%." + str(places) + "f") % v if places else str(int(round(v)))
    if s in ("-0", "-0.0", "-0.00"):
        s = s[1:]
    if plus and v > 0:
        s = "+" + s
    p = prefix.strip()
    if p.isalpha() and len(p) > 1:
        p += " "            # "USER 5"
    out = p + s            # "P1", "TAP:40"
    if suffix:
        if suffix.startswith(("ms", "Hz", "kHz", "%")):
            out += suffix     # "350ms"
        else:
            out += " " + suffix  # "-20 dB"
    return out


def expand(p):
    """Build the on-screen label for every raw value, or None if the notes
    can't be expanded with certainty."""
    count = p["max"] - p["min"] + 1
    if not p["desc"] or p["fixed"]:
        return None
    toks = split_tokens(" ".join(p["desc"]))
    if not toks:
        return None
    pieces = []
    for t in toks:
        r = range_token(t)
        pieces.append(("range", r) if r else ("one", t))
    ranges = [x for x in pieces if x[0] == "range"]
    singles = len(pieces) - len(ranges)
    natural = []
    for _, r in ranges:
        step = 10 ** (-r["places"])
        natural.append(int(round(abs(r["end"] - r["start"]) / step)) + 1)
    counts = None
    if ranges and sum(natural) + singles == count:
        counts = natural
    elif len(ranges) == 1 and count - singles >= 2:
        counts = [count - singles]
    elif not ranges and singles == count:
        counts = []
    if counts is None:
        return None
    labels = []
    ri = 0
    for kind, val in pieces:
        if kind == "one":
            labels.append(val)
            continue
        c = counts[ri]
        ri += 1
        if c < 2:
            return None
        step = (val["end"] - val["start"]) / (c - 1)
        places = val["places"]
        # make sure the step is shown exactly with the places we have
        if abs(step * (10 ** places) - round(step * (10 ** places))) > 1e-6:
            places = max(places, 1)
            if abs(step * (10 ** places) - round(step * (10 ** places))) > 1e-6:
                return None
        for i in range(c):
            v = val["start"] + step * i
            labels.append(fmt_num(v, places, val["plus"], val["prefix"], val["suffix"]))
    if len(labels) != count:
        return None
    return labels


CHAIN_ELEMENTS = [
    "COMPRESSOR", "DISTORTION 1", "DISTORTION 2", "AIRD PREAMP 1", "AIRD PREAMP 2",
    "NOISE SUPPRESSOR 1", "NOISE SUPPRESSOR 2", "FX 1", "FX 2", "FX 3",
    "EQUALIZER 1", "EQUALIZER 2", "EQUALIZER 3", "EQUALIZER 4", "CHORUS",
    "DELAY 1", "DELAY 2", "DELAY 3", "DELAY 4", "MASTER DELAY", "FX4", "REVERB",
    "FOOT VOLUME", "PEDAL FX", "SEND/RETURN 1", "SEND/RETURN 2", "LOOPER",
    "SUB SP.SIMULATOR L", "SUB SP.SIMULATOR R", "MAIN SP.SIMULATOR L",
    "MAIN SP.SIMULATOR R", "BYPASS SUB L", "BYPASS SUB R", "BYPASS MAIN L",
    "BYPASS MAIN R", "DIVIDER 1", "BRANCH SPLIT1", "MIXER 1", "DIVIDER 2",
    "BRANCH SPLIT2", "MIXER 2", "DIVIDER 3", "BRANCH SPLIT3", "MIXER 3",
    "(RESERVED)", "SUB OUT L", "SUB OUT R", "MAIN OUT L", "MAIN OUT R",
]


def apply_overrides(table, entry):
    """Facts from BOSS's tables that the notes don't spell out."""
    name = entry["name"]
    if table == "PatchEfct" and name == "MASTER:BPM":
        # BOSS: 400-2500 = 40.0-250.0 BPM (one decimal place)
        entry["labels"] = ["%.1f" % (v / 10.0) for v in range(entry["min"], entry["max"] + 1)]
        entry.pop("note", None)
    if table == "PatchEfct" and name.startswith("CHAIN ELEMENT"):
        if entry["min"] != 0 or entry["max"] != len(CHAIN_ELEMENTS) - 1:
            raise SystemExit("chain element range changed")
        entry["labels"] = list(CHAIN_ELEMENTS)
        entry["group"] = True   # BOSS: must be sent as one group, never one at a time
        entry.pop("note", None)
    if table == "PatchStompBox" and re.match(r"^---, [A-Z]+-1 - 10$", entry.get("note") or ""):
        prefix = entry["note"].split(", ")[1].split("-1")[0]
        if entry["min"] != 0 or entry["max"] != 10:
            raise SystemExit("stompbox range changed")
        entry["labels"] = ["---"] + ["%s-%d" % (prefix, i) for i in range(1, 11)]
        entry.pop("note", None)
    if table == "SystemInputSetting" and name == "NAME":
        # 16 one-letter rows, like the patch name: read-only here
        entry["name"] = "NAME%d" % (entry["offset"] + 1)
        entry["fixed"] = True
    if table == "SystemCommon" and name == "Patch Number":
        entry["fixed"] = True           # changed with gt_select_patch, never written as a setting
    if table == "PatchEq" and name == "LEVEL" and entry["offset"] == 0x0D:
        # PatchEq has two LEVELs: 00 04 (parametric) and 00 0D (graphic)
        entry["name"] = "GRAPHIC LEVEL"
    if table == "Assign" and name == "SOURCE":
        # BOSS's SOURCE list, in order (85 entries = range 0-84)
        labels = (["NUM1", "NUM2", "NUM3", "NUM4", "NUM5", "CUR NUM", "BANKDOWN", "BANKUP"]
                  + ["CTL%d" % i for i in range(1, 8)] + ["EXP1 SW", "EXP1", "EXP2", "EXP3", "INT PEDAL", "WAVE PEDAL", "INPUT"]
                  + ["CC#%d" % i for i in range(1, 32)] + ["CC#%d" % i for i in range(64, 96)])
        if len(labels) != 85:
            raise SystemExit("assign source list wrong length")
        entry["labels"] = labels
    if table == "Assign":
        entry["assign"] = True          # BOSS: an assign's settings must be sent together
    if table == "Assign" and name in ("MIDI BANK MSB", "MIDI BANK LSB"):
        entry["labels"] = ["OFF"] + [str(i) for i in range(128)]
        entry.pop("note", None)
    if table == "Assign" and name == "TARGET":
        names = [None] * (entry["max"] + 1)
        with open(os.path.join(SPEC_DIR, "AssignTargets.txt"), encoding="utf-8") as f:
            for line in f:
                num, group, param = [x.strip() for x in line.split("|")[:3]]
                names[int(num)] = "%s: %s" % (group, param)
        real = [n for n in names if n]
        if len(real) < 1400 or len(set(x.lower().replace(" ", "") for x in real)) != len(real):
            raise SystemExit("assign target list is too short or has repeated names")
        entry["names"] = names
        entry.pop("note", None)
        entry.pop("labels", None)
    if table == "Assign" and name in ("TARGET MIN", "TARGET MAX"):
        entry["bias"] = 32768           # BOSS: add 32768 to the value
        entry.pop("note", None)
        entry.pop("labels", None)
    if table == "PatchMstDelay" and name == "TIME":
        # BOSS's document gives 1-4018 ("1ms - 4000ms", then 18 note values), which would put
        # the note values at 4001-4018. A real GT-1000CORE stores them at 2001-2018, the same
        # as the other delays: third-party patches, factory user patches and a built-in preset
        # all hold 2009 / 2010 / 2012 here (dotted 8th / quarter / dotted quarter), and BOSS's
        # parameter guide gives this setting as "1ms-2000ms, BPM". So: 1-2000 = ms, 2001-2018 =
        # note values. What 2019-4018 mean on the unit is not confirmed, so they are not offered.
        if entry["min"] != 1 or entry["max"] != 4018 or len(entry["labels"]) != 4018:
            raise SystemExit("master delay TIME table changed")
        notes = entry["labels"][4000:]
        if notes[8] != "Dotted8thNote" or notes[9] != "QuarterNote":
            raise SystemExit("master delay note list changed")
        entry["labels"] = entry["labels"][:2000] + notes
        entry["max"] = 2018
    if table == "PatchCommon" and name.startswith("Patch Name"):
        entry["namechar"] = True


def main():
    tables = {}
    report = []
    for fn in sorted(os.listdir(SPEC_DIR)):
        if not fn.endswith(".tbl"):
            continue
        name, params = parse_table(os.path.join(SPEC_DIR, fn))
        if name in tables:
            raise SystemExit("duplicate table " + name)
        out = []
        for p in params:
            labels = expand(p)
            if p["desc"] and labels is None and not p["fixed"]:
                report.append("%s / %s: notes kept as text (%s)" % (name, p["name"], " ".join(p["desc"])[:70]))
            entry = {"name": p["name"], "offset": p["offset"], "bytes": p["bytes"],
                     "min": p["min"], "max": p["max"]}
            if p.get("only"):
                entry["only"] = p["only"]
            if p.get("extra"):
                entry["extra"] = p["extra"]
            if labels is not None:
                labels = [re.sub(r"\s+", " ", l.replace("(**)", "").replace("(*)", "")).strip() for l in labels]
            if p["fixed"]:
                entry["fixed"] = True
            if labels is not None:
                entry["labels"] = labels
            elif p["desc"]:
                entry["note"] = re.sub(r"\s+", " ", re.sub(r"\*\d+", "", " ".join(p["desc"]))).strip()
                if len(entry["note"]) > 300:
                    entry["note"] = entry["note"][:297].rstrip() + "..."
            apply_overrides(name, entry)
            for text in [entry["name"], entry.get("note") or "", entry.get("extra") or ""] + list(entry.get("labels") or []) + [n for n in (entry.get("names") or []) if n]:
                if not text.isascii() or any(ord(c) < 32 for c in text) or len(text) > 400:
                    raise SystemExit("unexpected characters or length in %s/%s" % (name, entry["name"]))
            if entry.get("labels") is not None and len(entry["labels"]) != entry["max"] - entry["min"] + 1:
                raise SystemExit("label count wrong for %s/%s" % (name, entry["name"]))
            out.append(entry)
        names = [re.sub(r"[\s_\-./:]+", "", e["name"]).lower() for e in out if not e.get("fixed")]
        if len(names) != len(set(names)):
            raise SystemExit("two settings share a name in " + name)
        size = max(p["offset"] + p["bytes"] for p in params)
        tables[name] = {"size": size, "params": out}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"source": "BOSS GT-1000/GT-1000CORE MIDI Implementation (GT-1000 ver.4.02 / GT-1000CORE ver.2.02)",
                   "tables": tables}, f, indent=1, sort_keys=True)
    os.replace(tmp, OUT)
    print("tables:", len(tables), "params:", sum(len(t["params"]) for t in tables.values()))
    for r in report:
        print("  note:", r)


if __name__ == "__main__":
    main()
