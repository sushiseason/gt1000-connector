"""The GT-1000 memory map: which block lives where, what each parameter is,
and how to turn what you see on the GT's screen into raw values and back.

Source: BOSS GT-1000/GT-1000CORE MIDI Implementation (GT-1000 ver.4.02 /
GT-1000CORE ver.2.02). specs/*.tbl are generated from the document's text by
tools/pdf_to_tbl.py; spec.json is generated from those by tools/build_spec.py,
which refuses any table whose rows don't add up to BOSS's printed Total Size.
"""
import json
import math
import os
import re

from . import sysex

_HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Address map
# ---------------------------------------------------------------------------

def A(a1, a2, a3, a4):
    return sysex.addr_to_int((a1, a2, a3, a4))


def off(b, c):
    """Offset of a sub-block written as "00 bb cc" in BOSS's tables."""
    return b * 128 + c


SYSTEM_PATCH_NUMBER = A(0x00, 0x00, 0x00, 0x00)   # 4 nibbles, 0-499
# MENU > MIDI > MIDI SETTING > USB IN THRU (BOSS [SystemMidi] offset 00 05):
# 0 OFF, 1 MIDI OUT, 2 USB OUT, 3 USB/MIDI. With 2 or 3 the GT sends back over
# USB everything it receives over USB, so our own write messages return to us
# and could be mistaken for the GT's answer.
SYSTEM_USB_IN_THRU = A(0x00, 0x00, 0x30, 0x05)
USB_THRU_LABELS = ["OFF", "MIDI OUT", "USB OUT", "USB/MIDI"]

# The patch being played (temporary patch) is split over three areas.
TEMP_BASE = {1: A(0x10, 0x00, 0x00, 0x00), 2: A(0x10, 0x01, 0x00, 0x00), 3: A(0x10, 0x02, 0x00, 0x00)}
# Saved user patches. Patch n (0-249) = base + n * 128 * 128.
USER_BASE = {1: A(0x20, 0x00, 0x00, 0x00), 2: A(0x21, 0x7A, 0x00, 0x00), 3: A(0x23, 0x74, 0x00, 0x00)}
USER_STRIDE = 128 * 128
USER_SLOTS = 250


def user_area_base(area, slot):
    if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0 or slot >= USER_SLOTS:
        raise ValueError("slot out of range")
    return USER_BASE[area] + slot * USER_STRIDE


# FX types, in the order of the FX TYPE parameter (BOSS PatchFx table).
FX_TYPES = [
    "AC GUITAR SIM", "AC RESONANCE", "AUTO WAH", "CHORUS", "CLASSIC-VIBE",
    "COMPRESSOR", "DEFRETTER", "FEEDBACKER", "FLANGER", "HARMONIST",
    "HUMANIZER", "OCTAVE", "OVERTONE", "PAN", "PHASER", "PITCH SHIFTER",
    "RING MOD", "ROTARY", "SITAR SIM", "SLICER", "SLOW GEAR", "SOUND HOLD",
    "S-BEND", "TOUCH WAH", "TREMOLO", "VIBRATO", "CHORUS BASS",
    "DEFRETTER BASS", "FLANGER BASS", "OCTAVE BASS", "SLOW GEAR BASS",
    "TOUCH WAH BASS", "DISTORTION", "MASTERING FX",
]

# The 26 FX type slots that sit right after each FX block in area 1, in order.
# (table name, slot size). Slot size includes a bass version stored in the
# same slot (Defretter 7+5, Octave 6+3, Slow Gear 3+3, Touch Wah 8+8).
FX_SLOTS = [
    ("PatchFxAGSim", 4), ("PatchFxAcReso", 4), ("PatchFxAWah", 8),
    ("PatchFxChorus", 29), ("PatchFxCVibe", 4), ("PatchFxComp", 8),
    ("PatchFxDefretter", 12), ("PatchFxFeedbacker", 9), ("PatchFxFlanger", 16),
    ("PatchFxHarmonist", 39), ("PatchFxHumanizer", 8), ("PatchFxOctave", 9),
    ("PatchFxOvertone", 8), ("PatchFxPan", 5), ("PatchFxPhaser", 18),
    ("PatchFxPitchShift", 19), ("PatchFxRingMod", 6), ("PatchFxRotary", 10),
    ("PatchFxSitarSim", 7), ("PatchFxSlicer", 7), ("PatchFxSlowGear", 6),
    ("PatchFxSoundHold", 3), ("PatchFxSBend", 4), ("PatchFxTremolo", 7),
    ("PatchFxTWah", 16), ("PatchFxVibrato", 7),
]
_SLOT_INDEX = {t: i for i, (t, _) in enumerate(FX_SLOTS)}

# Which table holds each FX type's settings, and in which slot it lives.
FX_TYPE_TABLE = {
    "AC GUITAR SIM": ("PatchFxAGSim", "PatchFxAGSim"),
    "AC RESONANCE": ("PatchFxAcReso", "PatchFxAcReso"),
    "AUTO WAH": ("PatchFxAWah", "PatchFxAWah"),
    "CHORUS": ("PatchFxChorus", "PatchFxChorus"),
    "CLASSIC-VIBE": ("PatchFxCVibe", "PatchFxCVibe"),
    "COMPRESSOR": ("PatchFxComp", "PatchFxComp"),
    "DEFRETTER": ("PatchFxDefretter", "PatchFxDefretter"),
    "FEEDBACKER": ("PatchFxFeedbacker", "PatchFxFeedbacker"),
    "FLANGER": ("PatchFxFlanger", "PatchFxFlanger"),
    "HARMONIST": ("PatchFxHarmonist", "PatchFxHarmonist"),
    "HUMANIZER": ("PatchFxHumanizer", "PatchFxHumanizer"),
    "OCTAVE": ("PatchFxOctave", "PatchFxOctave"),
    "OVERTONE": ("PatchFxOvertone", "PatchFxOvertone"),
    "PAN": ("PatchFxPan", "PatchFxPan"),
    "PHASER": ("PatchFxPhaser", "PatchFxPhaser"),
    "PITCH SHIFTER": ("PatchFxPitchShift", "PatchFxPitchShift"),
    "RING MOD": ("PatchFxRingMod", "PatchFxRingMod"),
    "ROTARY": ("PatchFxRotary", "PatchFxRotary"),
    "SITAR SIM": ("PatchFxSitarSim", "PatchFxSitarSim"),
    "SLICER": ("PatchFxSlicer", "PatchFxSlicer"),
    "SLOW GEAR": ("PatchFxSlowGear", "PatchFxSlowGear"),
    "SOUND HOLD": ("PatchFxSoundHold", "PatchFxSoundHold"),
    "S-BEND": ("PatchFxSBend", "PatchFxSBend"),
    "TOUCH WAH": ("PatchFxTWah", "PatchFxTWah"),
    "TREMOLO": ("PatchFxTremolo", "PatchFxTremolo"),
    "VIBRATO": ("PatchFxVibrato", "PatchFxVibrato"),
    "DEFRETTER BASS": ("PatchFxDefretterBass", "PatchFxDefretter"),
    "OCTAVE BASS": ("PatchFxOctaveBass", "PatchFxOctave"),
    "SLOW GEAR BASS": ("PatchFxSlowGearBass", "PatchFxSlowGear"),
    "TOUCH WAH BASS": ("PatchFxTWahBass", "PatchFxTWah"),
    # These three live in other areas (see fx_type_location)
    "CHORUS BASS": ("PatchFxChorusBass", None),
    "FLANGER BASS": ("PatchFxFlangerBass", None),
    "DISTORTION": ("PatchFxDist", None),
    "MASTERING FX": ("PatchFxMasteringFx", None),
}

# FX blocks: where the 2-byte FX block (SW + TYPE) sits in area 1, and where
# its extra types live in areas 2 and 3. fx4 exists only on the full-size GT-1000.
FX_BLOCKS = {
    "fx1": {"area1": off(0x23, 0), "chorus_bass": (2, off(0x01, 0)), "flanger_bass": (2, off(0x02, 0)),
            "dist": (3, off(0x1F, 0x00)), "master": (3, off(0x1F, 0x40))},
    "fx2": {"area1": off(0x3E, 0), "chorus_bass": (2, off(0x03, 0)), "flanger_bass": (2, off(0x04, 0)),
            "dist": (3, off(0x20, 0x00)), "master": (3, off(0x20, 0x40))},
    "fx3": {"area1": off(0x59, 0), "chorus_bass": (2, off(0x05, 0)), "flanger_bass": (2, off(0x06, 0)),
            "dist": (3, off(0x21, 0x00)), "master": (3, off(0x21, 0x40))},
}
# fx4 (GT-1000 only) keeps everything in area 3
FX4 = {"block": (3, off(0x01, 0)), "first_slot": (3, off(0x02, 0)),
       "chorus_bass": (3, off(0x1C, 0)), "flanger_bass": (3, off(0x1D, 0)),
       "dist": (3, off(0x22, 0x00)), "master": (3, off(0x22, 0x40))}


def fx_type_location(fx, fx_type, full_size=False):
    """(area, offset, table) for an FX block's type settings."""
    if fx_type not in FX_TYPE_TABLE:
        raise KeyError(fx_type)
    table, slot_table = FX_TYPE_TABLE[fx_type]
    if fx == "fx4":
        if not full_size:
            raise KeyError("fx4")
        info = FX4
        if slot_table is not None:
            area, base = info["first_slot"]
            return area, base + _SLOT_INDEX[slot_table] * 128, table
    else:
        info = FX_BLOCKS[fx]
        if slot_table is not None:
            return 1, info["area1"] + 128 * (1 + _SLOT_INDEX[slot_table]), table
    key = {"CHORUS BASS": "chorus_bass", "FLANGER BASS": "flanger_bass",
           "DISTORTION": "dist", "MASTERING FX": "master"}[fx_type]
    area, offset = info[key]
    return area, offset, table


# Blocks someone can read and edit: name -> (area, offset, table, label)
BLOCKS = {
    "common":       (1, off(0x00, 0), "PatchCommon", "Patch name and switch/pedal functions"),
    "master":       (1, off(0x10, 0), "PatchEfct", "Patch level, BPM, key, foot volume, dividers, send/returns, speaker sims, chain"),
    "comp":         (1, off(0x12, 0), "PatchComp", "Compressor"),
    "dist1":        (1, off(0x13, 0), "PatchDist", "Distortion 1"),
    "dist2":        (1, off(0x14, 0), "PatchDist", "Distortion 2"),
    "preamp1":      (1, off(0x15, 0), "PatchPreamp", "AIRD Preamp 1"),
    "preamp2":      (1, off(0x16, 0), "PatchPreamp", "AIRD Preamp 2"),
    "ns1":          (1, off(0x17, 0), "PatchNs", "Noise Suppressor 1"),
    "ns2":          (1, off(0x18, 0), "PatchNs", "Noise Suppressor 2"),
    "eq1":          (1, off(0x19, 0), "PatchEq", "Equalizer 1"),
    "eq2":          (1, off(0x1A, 0), "PatchEq", "Equalizer 2"),
    "eq3":          (1, off(0x1B, 0), "PatchEq", "Equalizer 3"),
    "eq4":          (1, off(0x1C, 0), "PatchEq", "Equalizer 4"),
    "delay1":       (1, off(0x1D, 0), "PatchDelay", "Delay 1"),
    "delay2":       (1, off(0x1E, 0), "PatchDelay", "Delay 2"),
    "delay3":       (1, off(0x1F, 0), "PatchDelay", "Delay 3"),
    "delay4":       (1, off(0x20, 0), "PatchDelay", "Delay 4"),
    "master_delay": (1, off(0x21, 0), "PatchMstDelay", "Master Delay"),
    "chorus":       (1, off(0x22, 0), "PatchChorus", "Chorus"),
    "fx1":          (1, off(0x23, 0), "PatchFx", "FX 1"),
    "fx2":          (1, off(0x3E, 0), "PatchFx", "FX 2"),
    "fx3":          (1, off(0x59, 0), "PatchFx", "FX 3"),
    "fx4":          (3, off(0x01, 0), "PatchFx", "FX 4 (full-size GT-1000 only)"),
    "reverb":       (1, off(0x74, 0), "PatchReverb", "Reverb"),
    "pedal_fx":     (1, off(0x75, 0), "PatchPedalFx", "Pedal FX"),
    "mix_levels":   (2, off(0x0A, 0), "PatchEfct2", "Mixer A/B levels"),
    "stompbox":     (1, off(0x01, 0), "PatchStompBox", "Stompbox links (which saved stompbox setting each effect uses)"),
    "led":          (1, off(0x02, 0), "PatchLed", "Switch LED colours (NUM1 = DOWN and NUM2 = UP on the GT-1000CORE)"),
}
for _i in range(16):
    BLOCKS["assign%d" % (_i + 1)] = (1, off(0x03, 0) + _i * 0x40, "Assign", "Assign %d" % (_i + 1))
FULL_SIZE_ONLY = {"fx4"}

# System settings (not part of any patch). BOSS MIDI Implementation, System area.
SYSTEM_SECTIONS = {
    "common":   (A(0x00, 0x00, 0x00, 0x00), "SystemCommon", "Tuner, metronome, auto off, knob lock and other general settings"),
    "control":  (A(0x00, 0x00, 0x10, 0x00), "SystemControl", "What the GT's own switches do when a patch doesn't say"),
    "control2": (A(0x00, 0x00, 0x70, 0x00), "SystemControl2", "Switch functions in MANUAL mode"),
    "midi":     (A(0x00, 0x00, 0x30, 0x00), "SystemMidi", "MIDI channels, clock, thru and CC numbers"),
    "inout":    (A(0x00, 0x00, 0x40, 0x00), "SystemInOut", "Input level, output EQ and levels, USB levels"),
    "efct":     (A(0x00, 0x00, 0x50, 0x00), "SystemEfct", "Looper, metronome level and ground lifts"),
    "pitch":    (A(0x00, 0x00, 0x60, 0x00), "SystemPitch", "Tuner reference pitch and tuner output"),
}
for _i in range(10):
    SYSTEM_SECTIONS["input%d" % (_i + 1)] = (A(0x00, 0x01, _i, 0x00), "SystemInputSetting",
                                            "Input setting %d (name and input level)" % (_i + 1))
# Settings this program will not change, because changing them can cut it off from the GT.
SYSTEM_NO_WRITE = {("SystemMidi", "USB IN THRU"), ("SystemMidi", "RX CHANNEL"), ("SystemMidi", "OMNI MODE")}
# BOSS "pair parameters": the GT only takes them together (full-size GT-1000 only)
SYSTEM_PAIRS = {("SystemCommon", "BANK EXTENT MIN"), ("SystemCommon", "BANK EXTENT MAX")}

# Names of all 500 patches (user then preset), 16 characters each. Used by
# BOSS's editor; address documented in pygt1000 from captured traffic.
PATCH_NAMES_BASE = A(0x52, 0x00, 0x00, 0x00)
EDITOR_MODE = A(0x7F, 0x00, 0x00, 0x01)

# Bytes inside a patch that follow a pedal's physical position. They change
# when a pedal moves, so "did the patch change?" checks ignore them.
def pedal_position_ranges():
    out = []
    for block, table, names in (("master", "PatchEfct", ("FOOT VOLUME:PEDAL POSITION",)),
                                ("pedal_fx", "PatchPedalFx", ("WAH:PEDAL POSITION", "PEDAL BEND:PEDAL POSITION"))):
        area, o, _, _ = BLOCKS[block]
        for n in names:
            p = find_param(table, n)
            out.append((area, o, p.offset, p.bytes))
    return out


def group_runs():
    """{(area, block offset): [(start, length), ...]} for settings BOSS says must
    arrive in one message: the chain order, and each whole assign."""
    out = {}
    area, o, _, _ = BLOCKS["master"]
    chain = [p for p in tables()["PatchEfct"]["params"] if p.group]
    out[(area, o)] = [(chain[0].offset, chain[-1].offset + 1 - chain[0].offset)]
    size = tables()["Assign"]["size"]
    for i in range(16):
        a2, o2, _, _ = BLOCKS["assign%d" % (i + 1)]
        out[(a2, o2)] = [(0, size)]
    return out


def parse_patch(value, full_size=False):
    """'U005', 'P010', 5, 'U01-5', 'P50-5' -> patch number 0-499."""
    if isinstance(value, str) and len(value) <= 16 and value.strip()[:1].upper() == "P":
        return 250 + parse_user_slot("U" + value.strip()[1:])
    return parse_user_slot(value)

# Other names people use for the same blocks
ALIASES = {
    "compressor": "comp", "cmp": "comp",
    "distortion1": "dist1", "ds1": "dist1", "drive1": "dist1", "od1": "dist1",
    "distortion2": "dist2", "ds2": "dist2", "drive2": "dist2", "od2": "dist2",
    "amp1": "preamp1", "preampa": "preamp1", "airdpreamp1": "preamp1",
    "amp2": "preamp2", "preampb": "preamp2", "airdpreamp2": "preamp2",
    "noisesuppressor1": "ns1", "noisesuppressor2": "ns2",
    "equalizer1": "eq1", "equalizer2": "eq2", "equalizer3": "eq3", "equalizer4": "eq4",
    "dly1": "delay1", "dly2": "delay2", "dly3": "delay3", "dly4": "delay4",
    "masterdelay": "master_delay", "mstdelay": "master_delay", "mdly": "master_delay",
    "cho": "chorus", "rev": "reverb", "pedalfx": "pedal_fx", "pfx": "pedal_fx",
    "patch": "master", "efct": "master", "routing": "master", "chain": "master",
    "name": "common", "patchcommon": "common",
}

# Every area-1/2/3 block that a full patch copy (backup or save) must include.
# (area, offset, size). Sizes are BOSS's printed "Total Size" values.
def patch_layout(full_size=False):
    out = []
    a = out.append
    a((1, off(0x00, 0), 0x7E))                 # common
    a((1, off(0x01, 0), 0x68))                 # stompbox link
    a((1, off(0x02, 0), 0x20))                 # LEDs
    for i in range(16):                        # assign 1-16
        a((1, off(0x03, 0) + i * 0x40, 0x2C))
    a((1, off(0x10, 0), 128 + 0x21))           # master/chain (161 bytes)
    for name in ("comp", "dist1", "dist2", "preamp1", "preamp2", "ns1", "ns2",
                 "eq1", "eq2", "eq3", "eq4", "delay1", "delay2", "delay3", "delay4",
                 "master_delay", "chorus"):
        area, o, table, _ = BLOCKS[name]
        a((area, o, _BLOCK_SIZES[table]))
    for fx in ("fx1", "fx2", "fx3"):
        base = FX_BLOCKS[fx]["area1"]
        a((1, base, 2))
        for i, (_, size) in enumerate(FX_SLOTS):
            a((1, base + 128 * (1 + i), size))
    a((1, off(0x74, 0), 0x2C))                 # reverb
    a((1, off(0x75, 0), 0x17))                 # pedal fx
    a((2, off(0x00, 0), 0x11))                 # stompbox 2
    for fx in ("fx1", "fx2", "fx3"):
        a((2, FX_BLOCKS[fx]["chorus_bass"][1], 6))
        a((2, FX_BLOCKS[fx]["flanger_bass"][1], 0x10))
    a((2, off(0x0A, 0), 7))                    # master/chain part 2
    a((3, off(0x00, 0), 0x25))                 # stompbox 3
    if full_size:
        a((3, FX4["block"][1], 2))
        for i, (_, size) in enumerate(FX_SLOTS):
            a((3, FX4["first_slot"][1] + 128 * i, size))
        a((3, FX4["chorus_bass"][1], 6))
        a((3, FX4["flanger_bass"][1], 0x10))
    for fx in ("fx1", "fx2", "fx3"):
        a((3, FX_BLOCKS[fx]["dist"][1], 8))
        a((3, FX_BLOCKS[fx]["master"][1], 4))
    if full_size:
        a((3, FX4["dist"][1], 8))
        a((3, FX4["master"][1], 4))
    return out


_BLOCK_SIZES = {
    "PatchComp": 9, "PatchDist": 9, "PatchPreamp": 0x0E, "PatchNs": 4, "PatchEq": 0x18,
    "PatchDelay": 9, "PatchMstDelay": 0x32, "PatchChorus": 0x19,
}

# ---------------------------------------------------------------------------
# Parameter tables
# ---------------------------------------------------------------------------

class Param(object):
    __slots__ = ("name", "offset", "bytes", "min", "max", "labels", "note", "fixed", "group", "namechar",
                 "names", "bias", "only", "extra", "assign")

    def __init__(self, d):
        self.name = d["name"]
        self.offset = d["offset"]
        self.bytes = d["bytes"]
        self.min = d["min"]
        self.max = d["max"]
        self.labels = d.get("labels")
        self.note = d.get("note")
        self.fixed = bool(d.get("fixed"))
        self.group = bool(d.get("group"))
        self.namechar = bool(d.get("namechar"))
        self.names = d.get("names")          # numbered list: shown as "158 (DELAY 1: ON OFF)"
        self.bias = d.get("bias") or 0       # shown value = raw - bias
        self.only = d.get("only")            # "full" = GT-1000 only, "core" = GT-1000CORE only
        self.extra = d.get("extra")
        self.assign = bool(d.get("assign"))

    def for_model(self, full_size):
        return self.only is None or (self.only == "full") == bool(full_size)

    @property
    def settable(self):
        return not (self.fixed or self.group or self.namechar)


_tables = None


def tables():
    global _tables
    if _tables is None:
        with open(os.path.join(_HERE, "spec.json"), encoding="utf-8") as f:
            raw = json.load(f)
        out = {}
        for name, t in raw["tables"].items():
            out[name] = {"size": t["size"], "params": [Param(p) for p in t["params"]]}
        _tables = out
    return _tables


def norm(s):
    """Compare names loosely: case, spaces, dashes, dots and underscores ignored."""
    return re.sub(r"[\s_\-./:]+", "", s).lower()


def resolve_block(name):
    if not isinstance(name, str) or len(name) > 64:
        raise ValueError("Block name must be text.")
    key = norm(name)
    for b in BLOCKS:
        if norm(b) == key:
            return b
    if key in ALIASES:
        return ALIASES[key]
    raise ValueError("Unknown block '%s'. Blocks: %s." % (_safe(name), ", ".join(sorted(BLOCKS))))


def display_name(table, p):
    """Shorter names for the FX block's own two settings."""
    if table == "PatchFx":
        if p.name == "FX SW":
            return "SW"
        if p.name.endswith(" TYPE"):
            return "FX TYPE"
    return p.name


def find_param(table, name):
    if not isinstance(name, str) or len(name) > 64:
        raise ValueError("Parameter name must be text.")
    key = norm(name)
    params = tables()[table]["params"]
    for p in params:
        if norm(display_name(table, p)) == key or norm(p.name) == key:
            return p
    # "TEMPO HOLD" for "CONTROL/ASSIGN:TEMPO HOLD": the part after the colon, if only one setting has it
    tail = [p for p in params if ":" in p.name and norm(p.name.rsplit(":", 1)[1]) == key]
    if len(tail) == 1:
        return tail[0]
    return None


def _safe(s):
    """Text from outside, made safe to echo back in a message."""
    s = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in str(s))
    return s[:64]


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

def decode(p, data):
    """Raw bytes for one parameter -> raw number."""
    if len(data) != p.bytes:
        raise ValueError("wrong number of bytes")
    if p.bytes == 1:
        return data[0]
    try:
        return sysex.nibbles_decode(data)
    except sysex.SysexError:
        return -1          # the GT sent something that isn't a valid value


def encode(p, raw):
    if p.bytes == 1:
        return [raw]
    return sysex.nibbles_encode(raw, p.bytes)


def show(p, raw):
    """Raw number -> what the GT shows."""
    if raw < 0:
        return "(unreadable)"
    if raw < p.min or raw > p.max:
        return "%d (out of range)" % raw
    if p.names:
        return "%d (%s)" % (raw, p.names[raw] or "reserved")
    if p.bias:
        return str(raw - p.bias)
    if p.labels:
        return p.labels[raw - p.min]
    return str(raw)


MAX_NUMBER = 10 ** 9      # far above any setting; also keeps error messages short
_LABEL_NUM = re.compile(r"^(?:[A-Za-z ]+:)?\s*([+\-]?\d+(?:\.\d+)?)\s*(ms|hz|khz|db|%)?$", re.I)


def _label_number(label):
    m = _LABEL_NUM.match(label.strip())
    if not m:
        return None
    v = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit == "khz":
        v *= 1000.0
    return v, unit


def to_raw(p, value):
    """What someone typed -> raw number. Raises ValueError with a plain message."""
    if isinstance(value, bool):
        if p.labels and len(p.labels) == 2 and [l.upper() for l in p.labels] == ["OFF", "ON"]:
            return p.min + (1 if value else 0)
        raise ValueError("Use a value, not true/false, for %s." % p.name)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("That isn't a number.")
    if isinstance(value, (int, float)) and abs(value) > MAX_NUMBER:
        raise ValueError("That number is too big for %s. %s" % (p.name, describe_range(p)))
    if p.names:
        return _named_to_raw(p, value)
    if isinstance(value, (int, float)):
        return _number_to_raw(p, float(value), None)
    if not isinstance(value, str):
        raise ValueError("Value must be text or a number.")
    if len(value) > 64:
        raise ValueError("Value is too long.")
    text = value.strip()
    if not text:
        raise ValueError("Value is empty.")
    if p.labels:
        key = _vnorm(text)
        for i, lab in enumerate(p.labels):
            if _vnorm(lab) == key:
                return p.min + i
    m = re.match(r"^([+\-]?[0-9]+(?:\.[0-9]+)?)\s*(ms|hz|khz|db|%)?\Z", text, re.I)
    if m:
        v = float(m.group(1))
        unit = (m.group(2) or "").lower()
        if unit == "khz":
            v *= 1000.0
            unit = "hz"
        if abs(v) > MAX_NUMBER:
            raise ValueError("That number is too big for %s. %s" % (p.name, describe_range(p)))
        return _number_to_raw(p, v, unit or None)
    raise ValueError("'%s' isn't a choice for %s. %s" % (_safe(text), p.name, describe_range(p)))


def _named_to_raw(p, value):
    """A numbered list (assign targets): accept the number, the name, or 'number (name)'."""
    n = None
    if isinstance(value, float) and value == int(value) and abs(value) < 1e9:
        value = int(value)
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and len(value) <= 64:
        t = value.strip()
        m = re.match(r"^([0-9]{1,5})(\s*\(.*\))?\Z", t)
        if m:
            n = int(m.group(1))
        else:
            key = _vnorm(t)
            for i, nm in enumerate(p.names):
                if nm and _vnorm(nm) == key:
                    n = i
                    break
            if n is None:
                raise ValueError("'%s' isn't a %s. %s" % (_safe(t), p.name.lower(), describe_range(p)))
    if n is None or n < p.min or n > p.max:
        raise ValueError("%s must be a number or name. %s" % (p.name, describe_range(p)))
    if not p.names[n]:
        raise ValueError("%s %d is reserved by BOSS and can't be used." % (p.name, n))
    return n


def _vnorm(s):
    """Compare values: ignore case and spaces only (keep signs and dots)."""
    return re.sub(r"\s+", "", s).lower()


def _number_to_raw(p, v, unit):
    if math.isnan(v) or math.isinf(v):
        raise ValueError("That isn't a number.")
    if p.bias:
        if v != int(v) or not (p.min - p.bias <= v <= p.max - p.bias):
            raise ValueError("%s can't be set to %s. %s" % (p.name, _fmt(v) if abs(v) < 1e15 else "that", describe_range(p)))
        return int(v) + p.bias
    if p.labels:
        for i, lab in enumerate(p.labels):
            ln = _label_number(lab)
            if ln is None:
                continue
            lv, lunit = ln
            if unit and lunit and unit != lunit and not (unit == "hz" and lunit in ("hz", "khz")):
                continue
            if abs(lv - v) < 1e-9:
                return p.min + i
        raise ValueError("%s can't be set to %s. %s" % (p.name, _fmt(v), describe_range(p)))
    if v != int(v):
        raise ValueError("%s takes whole numbers. %s" % (p.name, describe_range(p)))
    raw = int(v)
    if raw < p.min or raw > p.max:
        raise ValueError("%s can't be set to %d. %s" % (p.name, raw, describe_range(p)))
    return raw


def _fmt(v):
    return str(int(v)) if v == int(v) else str(v)


def describe_range(p):
    """Plain description of allowed values."""
    if p.names:
        return ("Allowed: a target number %d to %d, or its name such as 'DELAY 1: EFFECT LEVEL' (names are "
                "BOSS's ASSIGN TARGET TABLE)." % (p.min, p.max))
    if p.bias:
        return ("Allowed: %d to %d, and inside the range of the setting the assign targets." % (
            p.min - p.bias, p.max - p.bias))
    if p.labels:
        labs = p.labels
        if len(labs) <= 40:
            return "Choices: " + ", ".join(labs) + "."
        # long lists: describe the number run, then any named values
        nums = [l for l in labs if _label_number(l) is not None]
        names = [l for l in labs if _label_number(l) is None]
        parts = []
        if nums:
            parts.append("%s to %s" % (nums[0], nums[-1]))
        if names:
            if len(names) > 24:
                parts.append("or one of %d named values such as %s" % (len(names), ", ".join(names[:6])))
            else:
                parts.append("or " + ", ".join(names))
        return "Allowed: " + " ".join(parts) + "."
    if p.note:
        return "Allowed: %d to %d (%s)." % (p.min, p.max, p.note)
    return "Allowed: %d to %d." % (p.min, p.max)


def patch_label(n, full_size=False):
    """Patch number 0-499 -> name shown on the GT."""
    if n < 0 or n > 499:
        return "?"
    if full_size:
        bank, idx = divmod(n % 250, 5)
        return "%s%02d-%d" % ("U" if n < 250 else "P", bank + 1, idx + 1)
    return ("U%03d" % (n + 1)) if n < 250 else ("P%03d" % (n - 249))


def parse_user_slot(value):
    """'U005', 'u5', '5', 5, 'U01-5' -> slot 0-249."""
    if isinstance(value, bool):
        raise ValueError("Give a user patch like U005.")
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")) or value != int(value):
            raise ValueError("Give a user patch like U005.")
        value = int(value)
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and len(value) <= 16:
        t = value.strip().upper()
        m = re.match(r"^U?0*([0-9]{1,3})\Z", t)
        m2 = re.match(r"^U?0*([0-9]{1,2})-([1-5])\Z", t)
        if m:
            n = int(m.group(1))
        elif m2:
            n = (int(m2.group(1)) - 1) * 5 + int(m2.group(2))
            if int(m2.group(1)) < 1 or int(m2.group(1)) > 50:
                raise ValueError("User patches go from U01-1 to U50-5.")
        else:
            raise ValueError("Give a user patch like U005 (U001 to U250).")
    else:
        raise ValueError("Give a user patch like U005 (U001 to U250).")
    if n < 1 or n > USER_SLOTS:
        raise ValueError("User patches go from U001 to U250.")
    return n - 1
