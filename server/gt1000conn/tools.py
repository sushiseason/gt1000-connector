"""The tools Claude can call, and what each one says back.

Every tool returns plain text. Errors come back as plain text too, with
isError set, so nothing raw (tracebacks, file paths) leaks into the chat.
"""
import json
import os
import re
import secrets
import time
import traceback

from . import spec, sysex
from .coremidi import MidiError
from .device import GTError, NoReply, NotFound, clean_name, layout_digest
from .lock import Busy

LOAD_TRIES = 15               # looks at the playing patch after a patch change
LOAD_GAP = 0.1                # seconds between those looks
TOKEN_LIFETIME = 600          # seconds a confirmation code stays valid
BACKUP_RESUME_SECONDS = 2 * 3600   # an unfinished backup can be continued for this long
BACKUP_ROUND_SECONDS = 25     # one backup call works this long, then reports progress
FORMAT = "gt1000-connector-backup-1"   # kept from the old name so existing backups still load
MAX_BACKUP_FILE = 2 * 1024 * 1024
MAX_COMPARE_CHARS = 12000

SUMMARY_BLOCKS = ["comp", "dist1", "dist2", "preamp1", "preamp2", "ns1", "ns2",
                  "eq1", "eq2", "eq3", "eq4", "delay1", "delay2", "delay3", "delay4",
                  "master_delay", "chorus", "fx1", "fx2", "fx3", "fx4", "reverb", "pedal_fx"]

_SLOT = {"type": ["string", "integer"]}


def _tool(name, title, description, props=None, required=(), read_only=True, destructive=False):
    ann = {"title": title, "readOnlyHint": read_only}
    if not read_only:
        ann["destructiveHint"] = destructive
        ann["idempotentHint"] = not destructive
    schema = {"type": "object", "properties": props or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return {"name": name, "description": description, "inputSchema": schema, "annotations": ann}


TOOLS = [
    _tool("gt_status", "GT-1000: check connection",
          "Check the USB connection to the BOSS GT-1000/GT-1000CORE: finds it, reports the model "
          "and which patch is selected. Changes nothing."),
    _tool("gt_hardware_check", "GT-1000: hardware check (read-only)",
          "Read-only test of this particular GT: asks for every memory block the program uses, in "
          "the selected patch and in user patch U001, and reports any that don't answer. Also times "
          "one full patch read and estimates how long a full backup takes. Run this once after "
          "installing. Changes nothing."),
    _tool("gt_read_current_patch", "GT-1000: read current patch",
          "Read the patch currently selected on the GT. With no block: patch number, name, level, "
          "BPM, key, every effect block's ON/OFF and type, and the effect chain. With a block (for "
          "example 'delay1', 'fx1', 'preamp1', 'master', 'common', 'assign1'): every setting in "
          "that block with its current value and allowed values. For fx1-fx3 it also lists the "
          "settings of the FX type in use. Changes nothing.",
          {"block": {"type": "string", "description": "Optional block name: " + ", ".join(spec.BLOCKS)}}),
    _tool("gt_list_patches", "GT-1000: list patch names",
          "List patch names. bank 'user' (default) lists U001-U250; bank 'preset' lists P001-P250. "
          "Optional start/end like 'U001' and 'U020' (or 'P001' and 'P020'). Changes no patch. (For "
          "presets, if the GT doesn't answer at first, the program switches the GT's editor mode on, "
          "reads the names, and switches it off again.)",
          {"bank": {"type": "string", "description": "'user' (default) or 'preset'"},
           "start": dict(_SLOT, description="First patch"), "end": dict(_SLOT, description="Last patch")}),
    _tool("gt_select_patch", "GT-1000: switch patch",
          "Switch the GT to another patch, like pressing the patch switches. Any unsaved edits to "
          "the patch being left are discarded by the GT.",
          {"patch": dict(_SLOT, description="Patch to select, e.g. U005 or P010")},
          required=["patch"], read_only=False),
    _tool("gt_set_parameter", "GT-1000: change a setting (not saved)",
          "Change one setting in the patch currently selected on the GT. The change is heard right "
          "away and checked by reading it back, but it is NOT saved: switching patches on the GT "
          "discards it unless gt_save_patch is used. Values can be written the way the GT shows "
          "them ('350ms', 'BOSS COMP', '4:1', '-5', 'QuarterNote'). To rename the patch use block "
          "'common', parameter 'NAME'. For fx1-fx3, the settings of the FX type in use can be "
          "changed; set 'FX TYPE' first to switch types. Read the block first to see the exact "
          "setting names.",
          {"block": {"type": "string", "description": "Block name, e.g. delay1, fx1, preamp1, master"},
           "parameter": {"type": "string", "description": "Setting name as listed by gt_read_current_patch"},
           "value": {"type": ["string", "number", "boolean"], "description": "New value"}},
          required=["block", "parameter", "value"], read_only=False),
    _tool("gt_set_effect", "GT-1000: effect on/off (not saved)",
          "Turn one effect block on or off in the patch currently selected on the GT (like pressing "
          "its switch). Checked by reading it back. Not saved until gt_save_patch is used.",
          {"block": {"type": "string", "description": "Block name, e.g. comp, dist1, delay2, reverb, fx1"},
           "on": {"type": ["boolean", "string"], "description": "true/on or false/off"}},
          required=["block", "on"], read_only=False),
    _tool("gt_set_assign", "GT-1000: change an assign (not saved)",
          "Change one or more settings of one assign (1-16) in the selected patch, all in one step. "
          "BOSS requires an assign's settings to be sent together, so use this when changing the "
          "TARGET along with TARGET MIN/MAX. settings is an object of setting name to value, e.g. "
          "{\"SW\": \"ON\", \"TARGET\": \"DELAY 1: EFFECT LEVEL\", \"TARGET MIN\": 0, "
          "\"TARGET MAX\": 100, \"SOURCE\": \"CTL1\", \"MODE\": \"TOGGLE\"}. TARGET MIN/MAX must be "
          "inside the target setting's own range, as raw values (read the target's block to see its "
          "range). Read the assign first with gt_read_current_patch block 'assign1'. Checked by "
          "reading back; the GT rejects combinations it doesn't allow. Not saved until gt_save_patch.",
          {"assign": {"type": ["integer", "string"], "description": "Assign number 1-16"},
           "settings": {"type": "object", "description": "Setting name -> new value"}},
          required=["assign", "settings"], read_only=False),
    _tool("gt_set_chain", "GT-1000: change effect chain order (not saved)",
          "Change the order of the effect chain in the selected patch. Give the complete chain: the "
          "same elements gt_read_current_patch shows after 'Chain:', in the new order, all of them, "
          "each exactly once per time it appears now. The whole chain is sent to the GT as one group "
          "and read back. The GT itself rejects orders it doesn't allow. Not saved until "
          "gt_save_patch is used.",
          {"order": {"type": "array", "items": {"type": "string"}, "description": "All chain elements in the new order"}},
          required=["order"], read_only=False),
    _tool("gt_backup_user_patches", "GT-1000: back up user patches",
          "Copy all 250 user patches from the GT into a backup folder on this Mac. Reads only; "
          "changes nothing on the GT. Works in rounds of about 25 seconds: if it says it isn't "
          "finished, call it again with the backup_id and start it gives you, until it reports all "
          "250 done.",
          {"backup_id": {"type": "string", "description": "Continue this backup (from a previous call)"},
           "start": dict(_SLOT, description="Continue from this patch, e.g. U046")}),
    _tool("gt_save_patch", "GT-1000: save patch to a user slot",
          "Save the patch currently selected on the GT (with any edits) into a user patch slot, "
          "replacing what is there. Two steps. Step 1 (no confirm): backs up the target slot to this "
          "Mac, says what will be replaced, and returns a confirm code. Step 2: call again with the "
          "same slot and confirm code to write it. Only do step 2 after the user has clearly said yes.",
          {"slot": dict(_SLOT, description="Target user patch, e.g. U005"),
           "confirm": {"type": "string", "description": "Code from step 1"}},
          required=["slot"], read_only=False, destructive=True),
    _tool("gt_restore_patch", "GT-1000: restore a patch from a backup",
          "Write one patch from a backup on this Mac back into a user patch slot on the GT, "
          "replacing what is there. 'backup' is either a full backup's name (like 20261220-140500) "
          "together with 'patch' (which patch from it, e.g. U005), or the file name of a "
          "before-save/before-restore backup (like before-save-U005-20261220-140500.json). 'slot' "
          "is where to put it (default: the slot it came from). Two steps like gt_save_patch: step 1 "
          "backs up the target slot and returns a confirm code; step 2 needs that code. Only do step "
          "2 after the user has clearly said yes.",
          {"backup": {"type": "string", "description": "Backup name or before-save file name"},
           "patch": dict(_SLOT, description="Which patch from a full backup, e.g. U005"),
           "slot": dict(_SLOT, description="Target user patch (default: where it came from)"),
           "confirm": {"type": "string", "description": "Code from step 1"}},
          required=["backup"], read_only=False, destructive=True),
    _tool("gt_compare_patches", "GT-1000: compare two patches",
          "List every setting that differs between two patches. Each of 'a' and 'b' is a user patch "
          "(e.g. U003) or 'current' (the patch playing now, with any unsaved edits). Covers the name, "
          "every effect block, the FX type settings in use, assigns, the chain order, stompbox links "
          "and LEDs. Takes about 10 seconds. Changes nothing.",
          {"a": dict(_SLOT, description="First patch: a user patch like U003, or 'current'"),
           "b": dict(_SLOT, description="Second patch: a user patch like U006, or 'current'")},
          required=["a", "b"]),
    _tool("gt_set_stored_parameter", "GT-1000: change a setting in saved patches",
          "Change one setting directly in one or more SAVED user patches, without selecting them and "
          "without changing what is playing. 'slots' is one patch (U056), a range (U056-U250) or a "
          "comma list (U056, U061). Works for the settings a block shows with gt_read_current_patch "
          "(for fx1-fx3 only FX SW and FX TYPE; not the chain order, assigns or the patch name). Two "
          "steps like gt_save_patch: step 1 reads the current value in every slot, saves those values "
          "to a file on this Mac and returns a confirm code; step 2 writes and reads back. Only do "
          "step 2 after the user has clearly said yes. If a slot is the patch selected now, select it "
          "again to hear the change.",
          {"slots": dict(_SLOT, description="U056, U056-U250 or U056, U061"),
           "block": {"type": "string", "description": "Block name, e.g. master, delay1, common"},
           "parameter": {"type": "string", "description": "Setting name as listed by gt_read_current_patch"},
           "value": {"type": ["string", "number", "boolean"], "description": "New value"},
           "confirm": {"type": "string", "description": "Code from step 1"}},
          required=["slots", "block", "parameter", "value"], read_only=False, destructive=True),
    _tool("gt_read_system", "GT-1000: read system settings",
          "Read the GT's system settings (these belong to the GT, not to any patch). Sections: "
          + ", ".join(spec.SYSTEM_SECTIONS) + ". Without a section, lists the sections. Changes nothing.",
          {"section": {"type": "string", "description": "Section name, e.g. inout, midi, common"}}),
    _tool("gt_set_system", "GT-1000: change a system setting",
          "Change one system setting (belongs to the GT, not to a patch; takes effect at once and is "
          "kept). Checked by reading it back. USB IN THRU, RX CHANNEL and OMNI MODE can't be changed "
          "here, because changing them can cut this program off from the GT: change those on the GT "
          "itself. Read the section first with gt_read_system to see the exact names and values. Only "
          "use this after the user has clearly asked for the change.",
          {"section": {"type": "string", "description": "Section name, e.g. inout"},
           "parameter": {"type": "string", "description": "Setting name as listed by gt_read_system"},
           "value": {"type": ["string", "number", "boolean"], "description": "New value"}},
          required=["section", "parameter", "value"], read_only=False, destructive=True),
]
TOOL_NAMES = {t["name"] for t in TOOLS}
WRITE_TOOLS = {t["name"] for t in TOOLS if not t["annotations"]["readOnlyHint"]}

STUDIO_REFUSAL = ("BOSS TONE STUDIO is open. Close it first, then ask again. Two programs editing the "
                  "GT at the same time can mix up each other's messages. Nothing was changed.")
STUDIO_NOTE = ("\n\nNote: BOSS TONE STUDIO is open. Reading still works, but close it before making "
               "any changes.")
THRU_REFUSAL = ("The GT's USB IN THRU setting is %s. With that setting the GT sends back over USB "
                "everything it receives, so a change can't be checked reliably. On the GT go to MENU > "
                "MIDI > MIDI SETTING, set USB IN THRU to OFF, then ask again. Nothing was changed.")
DISK_ERROR = ("Couldn't write to the program's data folder on this Mac (GT1000-MCP > data). Check that the "
              "disk isn't full and that the folder can be opened. No saved patch was changed.")
BUSY = ("Another copy of the GT-1000 MCP is using the GT right now. Wait a few seconds and "
        "ask again.")


class ToolError(Exception):
    pass


class _NullLock(object):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Tools(object):
    def __init__(self, device, storage, clock=time.time, lock=None, studio_check=None, timer=time.monotonic):
        self.d = device
        self.s = storage
        self.clock = clock
        self.timer = timer
        self.lock = lock or _NullLock()
        self.studio = studio_check or (lambda: False)
        self._tokens = {}
        self._watch = None          # patch number the last read/select saw (edit guard)

    # ---------------------------------------------------------------- entry
    def call(self, name, args):
        """Returns (text, is_error)."""
        if not isinstance(name, str) or name not in TOOL_NAMES:
            return "Unknown tool.", True
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return "Arguments must be an object.", True
        schema = next(t for t in TOOLS if t["name"] == name)["inputSchema"]
        allowed = set(schema.get("properties", {}))
        extra = [k for k in args if k not in allowed]
        if extra:
            return "Unknown argument: %s." % spec._safe(extra[0]), True
        for req in schema.get("required", []):
            if req not in args:
                return "Missing argument: %s." % req, True
        try:
            with self.lock:
                return self._locked_call(name, args)
        except Busy:
            return BUSY, True
        except OSError:
            return DISK_ERROR, True      # the lock file couldn't be opened

    def _locked_call(self, name, args):
        try:
            studio = bool(self.studio())
            if studio and name in WRITE_TOOLS:
                return STUDIO_REFUSAL, True
            self.d.connect()
            if name in WRITE_TOOLS:
                thru = self._usb_thru()
                if thru in (2, 3):
                    return THRU_REFUSAL % spec.USB_THRU_LABELS[thru], True
            text = getattr(self, "_" + name)(args)
            return text + (STUDIO_NOTE if studio else ""), False
        except (ToolError, ValueError) as e:
            return str(e), True
        except NoReply as e:
            self.d.drop()
            return str(e), True
        except NotFound as e:
            return str(e), True
        except GTError as e:
            return str(e), True
        except MidiError as e:
            self.d.drop()
            return str(e), True
        except OSError:
            self.s.log("file error in", name, traceback.format_exc().replace("\n", " | "))
            return DISK_ERROR, True
        except Exception:
            self.s.log("internal error in", name, traceback.format_exc().replace("\n", " | "))
            self.d.drop()
            return ("Something went wrong inside the program and it stopped. Details were written to its "
                    "log file (data/logs). Read the patch again before changing anything else."), True

    # -------------------------------------------------------------- helpers
    def _usb_thru(self):
        v = self.d.read(spec.SYSTEM_USB_IN_THRU, 1)[0]
        return v if v < len(spec.USB_THRU_LABELS) else 0

    def _thru_line(self):
        thru = self._usb_thru()
        if thru in (2, 3):
            return ("USB IN THRU on the GT is %s: changes are refused until it is set to OFF "
                    "(MENU > MIDI > MIDI SETTING)." % spec.USB_THRU_LABELS[thru])
        return "USB IN THRU on the GT is %s: fine." % spec.USB_THRU_LABELS[thru]

    def _label(self, n):
        return spec.patch_label(n, self.d.full_size)

    def _seen(self, n=None):
        """Remember which patch is selected: edits are only made while it's still that one."""
        self._watch = self.d.current_patch_number() if n is None else n
        return self._watch

    def _guard(self):
        """Refuse to edit or save if the patch was changed on the GT itself (by foot) since the
        program last looked: the edit would land on a different patch. (Seen on a real GT.)"""
        n = self.d.current_patch_number()
        if self._watch is None:
            self._watch = n
            return n
        if self._watch == -1 or n != self._watch:
            before = self._watch
            self._watch = -1
            where = "" if before in (None, -1) else ", not %s as before" % self._label(before)
            raise ToolError("The patch was changed on the GT itself (it is on %s now%s). Nothing was "
                            "changed. Read the patch with gt_read_current_patch (or select the one to "
                            "edit with gt_select_patch) first, then ask again." % (self._label(n), where))
        return n

    def _check_block(self, name):
        b = spec.resolve_block(name)
        if b in spec.FULL_SIZE_ONLY and not self.d.full_size:
            raise ToolError("%s only exists on the full-size GT-1000, not on the %s." % (b, self.d.model))
        return b

    def _read_table(self, area, offset, table):
        t = spec.tables()[table]
        start = min(p.offset for p in t["params"])
        data = self.d.read(self.d.temp_addr(area, offset) + start, t["size"] - start)
        vals = []
        for p in t["params"]:
            raw = spec.decode(p, data[p.offset - start:p.offset - start + p.bytes])
            vals.append((p, raw))
        return vals

    def _block_tables(self, block):
        """[(heading, area, offset, table)] for a block, including its FX type."""
        area, o, table, label = spec.BLOCKS[block]
        out = [(label, area, o, table)]
        if table == "PatchFx":
            ftype = self.d.fx_type(block)
            a2, o2, t2 = spec.fx_type_location(block, ftype, self.d.full_size)
            out.append(("%s settings (%s)" % (ftype.title(), label), a2, o2, t2))
        return out

    def _chain_params(self):
        return [p for p in spec.tables()["PatchEfct"]["params"] if p.group]

    def _current_name(self):
        return self.d.read_name(self.d.temp_addr(1, 0))

    def _change_digest(self, blocks):
        """Like layout_digest, but ignoring bytes that only follow a pedal's position."""
        ranges = spec.pedal_position_ranges()
        masked = []
        for area, o, data in blocks:
            b = bytearray(data)
            for ra, ro, start, n in ranges:
                if ra == area and ro == o:
                    b[start:start + n] = bytes(n)
            masked.append((area, o, bytes(b)))
        return layout_digest(masked)

    # ---------------------------------------------------------------- tools
    def _gt_status(self, args):
        n = self._seen()
        name = self._current_name()
        return ("Connected to the %s over USB (device ID %d, MIDI port \"%s\").\n"
                "Selected patch: %s \"%s\".\n%s" % (
                    self.d.model, self.d.dev + 1, spec._safe(self.d.port_name or ""),
                    self._label(n), name, self._thru_line()))

    def _gt_hardware_check(self, args):
        lines = ["Hardware check on the %s (read-only):" % self.d.model]
        n = self.d.current_patch_number()
        lines.append("- Identity and patch number: OK (selected: %s \"%s\")" % (self._label(n), self._current_name()))
        lines.append("- " + self._thru_line())
        layout = spec.patch_layout(self.d.full_size)
        tables = spec.tables()
        base_sizes = {}
        for i, (tname, size) in enumerate(spec.FX_SLOTS):
            own = tables[tname]["size"]
            if own != size:
                base_sizes[128 * (1 + i)] = own
        problems = 0
        for title, base_of in (("Selected patch", lambda a: spec.TEMP_BASE[a]),
                               ("User patch U001", lambda a: spec.user_area_base(a, 0))):
            failed = []
            in_a_row = 0
            stopped = False
            t0 = self.timer()
            for area, o, size in layout:
                if in_a_row >= 5:
                    stopped = True      # nothing is answering; don't wait out every block
                    break
                try:
                    self.d.read(base_of(area) + o, size)
                    in_a_row = 0
                except NoReply:
                    in_a_row += 1
                    detail = "area %d offset %s (%d bytes)" % (area, sysex.addr_hex(o), size)
                    rel = None
                    for fx in spec.FX_BLOCKS.values():
                        if area == 1 and (o - fx["area1"]) in base_sizes:
                            rel = base_sizes[o - fx["area1"]]
                    if rel:
                        try:
                            self.d.read(base_of(area) + o, rel)
                            detail += ": answers when only the first %d bytes are asked for" % rel
                        except NoReply:
                            detail += ": no answer to the shorter request either"
                    failed.append(detail)
            took = self.timer() - t0
            if failed:
                problems += len(failed)
                lines.append("- %s: %d of %d blocks did NOT answer:" % (title, len(failed), len(layout)))
                lines += ["    " + f for f in failed[:40]]
                if stopped:
                    lines.append("    (stopped after 5 blocks in a row didn't answer; the rest weren't tried)")
            else:
                lines.append("- %s: all %d blocks answered (%.1f seconds)" % (title, len(layout), took))
                if title.startswith("User"):
                    total = took * spec.USER_SLOTS
                    lines.append("- A full backup of 250 user patches should take about %d minute%s %d seconds." % (
                        int(total // 60), "" if int(total // 60) == 1 else "s", int(total % 60)))
        # BOSS's document lists a table "PatchMstDelay2" (master delay FILTER, TIMEx2, DELAY
        # PHASE, FBK PHASE) without saying where it lives. Ask the places marked "(Reserved)"
        # in the patch maps, to find out which of them this GT answers for.
        answered = []
        for area, o in ((2, spec.off(7, 0)), (2, spec.off(8, 0)), (2, spec.off(9, 0)), (2, spec.off(0x0B, 0)),
                        (3, spec.off(0x1E, 0))):
            try:
                data = self.d.read(spec.TEMP_BASE[area] + o, 4)
                answered.append("area %d offset %s = %s" % (area, sysex.addr_hex(o), " ".join("%02X" % b for b in data)))
            except NoReply:
                pass
        lines.append("- Reserved places that answer (for locating master delay FILTER/TIMEx2/PHASE): " +
                     ("; ".join(answered) if answered else "none"))
        silent = []
        for sec, (base, table, _) in spec.SYSTEM_SECTIONS.items():
            try:
                self.d.read(base, spec.tables()[table]["size"])
            except NoReply:
                silent.append(sec)
        if silent:
            lines.append("- System settings: %d of %d sections did NOT answer (%s); gt_read_system and "
                         "gt_set_system won't work for them" % (len(silent), len(spec.SYSTEM_SECTIONS), ", ".join(silent)))
        else:
            lines.append("- System settings: all %d sections answered" % len(spec.SYSTEM_SECTIONS))
        try:
            self.d.read(spec.PATCH_NAMES_BASE, 16)
            lines.append("- Preset name list: answers")
        except NoReply:
            lines.append("- Preset name list: no answer without editor mode (gt_list_patches will "
                         "switch editor mode on briefly when listing presets)")
        if problems:
            lines.append("")
            lines.append("Result: %d block(s) didn't answer. Don't use backup, save or restore until "
                         "this is fixed. Reading and editing single settings in blocks that answered "
                         "is unaffected." % problems)
        else:
            lines.append("")
            lines.append("Result: every block the program uses answered. Nothing was changed.")
        return "\n".join(lines)

    def _gt_read_current_patch(self, args):
        if "block" in args:
            block = self._check_block(args["block"])
            self._seen()
            return self._read_block(block)
        n = self._seen()
        name = self._current_name()
        master = dict((p.name, (p, raw)) for p, raw in self._read_table(1, spec.BLOCKS["master"][1], "PatchEfct"))
        lines = ["Selected patch: %s \"%s\"" % (self._label(n), name)]
        lv = master.get("MASTER:PATCH LEVEL")
        bpm = master.get("MASTER:BPM")
        key = master.get("MASTER:KEY")
        lines.append("Patch level %s, BPM %s, key %s" % (
            spec.show(*lv) if lv else "?", spec.show(*bpm) if bpm else "?", spec.show(*key) if key else "?"))
        lines.append("")
        lines.append("Effect blocks:")
        for b in SUMMARY_BLOCKS:
            if b in spec.FULL_SIZE_ONLY and not self.d.full_size:
                continue
            area, o, table, label = spec.BLOCKS[b]
            params = spec.tables()[table]["params"]
            # A read must never stop in the middle of a setting that is several bytes
            # long: the real GT does not answer such a request at all. (Delay's second
            # setting, TIME, is 4 bytes long, so only its switch is read here.)
            second = next((p for p in params if p.offset == 1 and p.bytes == 1), None)
            data = self.d.read(self.d.temp_addr(area, o), 2 if second is not None else 1)
            sw = "ON " if data[0] == 1 else "OFF"
            extra = ""
            if second is not None and ("TYPE" in second.name or "MODE" in second.name) and second.labels:
                extra = spec.show(second, data[1])
            lines.append("  %-13s %s  %s" % (b, sw, extra))
        on = []
        for i in range(16):
            area, o, _, _ = spec.BLOCKS["assign%d" % (i + 1)]
            if self.d.read(self.d.temp_addr(area, o), 1)[0] == 1:
                on.append(str(i + 1))
        lines.append("")
        lines.append("Assigns switched on: " + (", ".join(on) if on else "none"))
        chain = [spec.show(p, raw) for p, raw in sorted(master.values(), key=lambda v: v[0].offset) if p.group]
        if chain:
            lines.append("")
            lines.append("Chain: " + " > ".join(chain))
        lines.append("")
        lines.append("Edits are live on the GT but aren't saved until gt_save_patch is used.")
        return "\n".join(lines)

    def _read_block(self, block):
        lines = []
        for heading, area, o, table in self._block_tables(block):
            lines.append("%s [%s]:" % (heading, block))
            vals = self._read_table(area, o, table)
            if table == "PatchCommon":
                name = clean_name(bytes(min(raw, 127) for p, raw in vals if p.namechar))
                lines.append("  NAME = \"%s\"  (up to 16 characters)" % name)
            for p, raw in vals:
                if p.fixed or p.namechar or not p.for_model(self.d.full_size):
                    continue
                shown = spec.show(p, raw)
                if p.group:
                    lines.append("  %s = %s  (change the order with gt_set_chain)" % (spec.display_name(table, p), shown))
                else:
                    lines.append("  %s = %s   [%s]%s" % (spec.display_name(table, p), shown, spec.describe_range(p),
                                                       ("  (%s)" % p.extra) if p.extra else ""))
            if table == "Assign":
                lines.append("  (An assign's settings are sent to the GT together. To change the TARGET and its "
                             "MIN/MAX in one go, use gt_set_assign.)")
            lines.append("")
        return "\n".join(lines).rstrip()

    def _gt_list_patches(self, args):
        bank = args.get("bank", "user")
        if not isinstance(bank, str) or bank.strip().lower() not in ("user", "preset"):
            raise ToolError("bank must be 'user' or 'preset'.")
        preset = bank.strip().lower() == "preset"
        first, last = (250, 499) if preset else (0, 249)

        def one(key, default):
            if key not in args:
                return default
            v = args[key]
            if preset and ((isinstance(v, int) and not isinstance(v, bool)) or
                           (isinstance(v, str) and re.match(r"^\s*[0-9]{1,8}\s*\Z", v))):
                v = "P%s" % str(v).strip()        # a plain number means that preset
            n = self._parse_patch(v)
            if not first <= n <= last:
                raise ToolError("%s isn't a %s patch." % (self._label(n), "preset" if preset else "user"))
            return n
        start, end = one("start", first), one("end", last)
        if end < start:
            raise ToolError("The end patch comes before the start patch.")
        if preset:
            names = self._preset_names(start, end)
        else:
            names = [self.d.read_name(spec.user_area_base(1, n)) for n in range(start, end + 1)]
        return "\n".join("%s  %s" % (self._label(start + i), nm if nm else "(blank name)")
                         for i, nm in enumerate(names))

    def _parse_patch(self, value):
        try:
            return spec.parse_patch(value, self.d.full_size)
        except ValueError:
            raise ToolError("Give a patch like U005 or P010 (U001-U250, P001-P250).")

    def _preset_names(self, start, end):
        def read_all():
            return [clean_name(self.d.read(spec.PATCH_NAMES_BASE + n * 16, 16)) for n in range(start, end + 1)]
        try:
            return read_all()
        except NoReply:
            pass
        # BOSS's editor switches the GT into "editor mode" before asking for the
        # name list. Do the same, then switch it back off whatever happens.
        if self.studio():
            raise ToolError("Preset names can't be listed while BOSS TONE STUDIO is open. Close it, then ask again.")
        try:
            self.d.write(spec.EDITOR_MODE, [1], verify=False)
            try:
                return read_all()
            finally:
                self.d.write(spec.EDITOR_MODE, [0], verify=False)
        except NoReply:
            raise ToolError("This GT didn't answer the request for preset names, so they can't be "
                            "listed over USB. User patch names still work.")

    def _gt_select_patch(self, args):
        n = self._parse_patch(args["patch"])
        old = self.d.current_patch_number()
        self.d.write(spec.SYSTEM_PATCH_NUMBER, sysex.nibbles_encode(n, 4), verify=True)
        name = self._wait_loaded(n)
        self._seen(n)
        return ("Switched from %s to %s \"%s\" (checked on the GT)." % (
            self._label(old), self._label(n), name))

    def _wait_loaded(self, n):
        """After a patch change the GT needs a moment to load the patch: for a short while
        the playing patch still reads as the previous one (seen on a real GT: the old name
        came back). Look up the new patch's name where it is stored, then wait until the
        playing patch shows that name, so the next read or edit acts on the right patch."""
        try:
            if n < spec.USER_SLOTS:
                want = self.d.read_name(spec.user_area_base(1, n))
            else:
                want = clean_name(self.d.read(spec.PATCH_NAMES_BASE + n * 16, 16))
        except NoReply:
            want = None
        name = self._current_name()
        tries = 0
        while tries < LOAD_TRIES and (want is None or name != want):
            self.d._sleep(LOAD_GAP)
            name = self._current_name()
            tries += 1
            if want is None and tries >= 3:
                break
        return name

    def _gt_set_parameter(self, args):
        block = self._check_block(args["block"])
        pname = args["parameter"]
        value = args["value"]
        if not isinstance(pname, str) or len(pname) > 64:
            raise ToolError("Parameter name must be text.")
        if block == "common" and spec.norm(pname) in ("name", "patchname"):
            return self._set_name(value)
        target = None
        tables = self._block_tables(block)
        for heading, area, o, table in tables:
            p = spec.find_param(table, pname)
            if p is not None:
                target = (heading, area, o, table, p)
                break
        if target is None:
            names = []
            for heading, area, o, table in tables:
                names += [spec.display_name(table, q) for q in spec.tables()[table]["params"]
                          if q.settable and q.for_model(self.d.full_size)]
            if block == "common":
                names.insert(0, "NAME")
            raise ToolError("%s has no setting called '%s'. Its settings: %s." % (
                block, spec._safe(pname), ", ".join(names)))
        heading, area, o, table, p = target
        self._guard()
        if p.group:
            raise ToolError("The chain order is changed as a whole with gt_set_chain, not one step at a time.")
        if p.fixed:
            raise ToolError("%s is a fixed value and can't be changed." % p.name)
        if p.namechar:
            raise ToolError("Change the patch name with block 'common', parameter 'NAME'.")
        if not p.for_model(self.d.full_size):
            raise ToolError("%s only exists on the %s, not on the %s." % (
                p.name, "full-size GT-1000" if p.only == "full" else "GT-1000CORE", self.d.model))
        if table == "Assign":
            return self._write_assign(block, {p.name: value})
        raw = spec.to_raw(p, value)
        addr = self.d.temp_addr(area, o) + p.offset
        old = spec.decode(p, self.d.read(addr, p.bytes))
        self.d.write(addr, spec.encode(p, raw), verify=True)
        return ("%s %s: %s -> %s (checked on the GT).\nNot saved yet: switching patches on the GT "
                "discards it unless it's saved with gt_save_patch." % (
                    heading, spec.display_name(table, p), spec.show(p, old), spec.show(p, raw)))

    def _set_name(self, value):
        if not isinstance(value, str):
            raise ToolError("The patch name must be text.")
        self._guard()
        if len(value) > 16:
            raise ToolError("Patch names can be at most 16 characters.")
        for ch in value:
            if not (32 <= ord(ch) <= 126):
                raise ToolError("The GT can only show plain letters, numbers, spaces and basic "
                                "punctuation in a patch name.")
        new = value.ljust(16).encode("ascii")
        addr = self.d.temp_addr(1, 0)
        old = clean_name(self.d.read(addr, 16))
        self.d.write(addr, new, verify=True)
        return ("Patch name: \"%s\" -> \"%s\" (checked on the GT).\nNot saved yet: use gt_save_patch "
                "to keep it." % (old, value.rstrip()))

    def _gt_set_effect(self, args):
        block = self._check_block(args["block"])
        on = args["on"]
        if isinstance(on, str):
            k = on.strip().lower()
            if k in ("on", "true", "yes", "1"):
                on = True
            elif k in ("off", "false", "no", "0"):
                on = False
            else:
                raise ToolError("Use on or off.")
        if not isinstance(on, bool):
            raise ToolError("Use on or off.")
        self._guard()
        area, o, table, label = spec.BLOCKS[block]
        if table == "Assign":
            return self._write_assign(block, {"SW": on})
        first = spec.tables()[table]["params"][0]
        if first.offset != 0 or not first.labels or [l.upper() for l in first.labels] != ["OFF", "ON"]:
            raise ToolError("%s doesn't have an on/off switch." % label)
        addr = self.d.temp_addr(area, o)
        old = self.d.read(addr, 1)[0]
        self.d.write(addr, [1 if on else 0], verify=True)
        return ("%s: %s -> %s (checked on the GT). Not saved yet." % (
            label, "ON" if old == 1 else "OFF", "ON" if on else "OFF"))

    def _gt_set_assign(self, args):
        n = args["assign"]
        if isinstance(n, str) and re.match(r"^\s*[0-9]{1,2}\s*\Z", n):
            n = int(n.strip())
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 16:
            raise ToolError("Assign number must be 1 to 16.")
        settings = args["settings"]
        if not isinstance(settings, dict) or not settings or len(settings) > 30:
            raise ToolError("settings must be an object of setting name to value, with at least one setting.")
        return self._write_assign("assign%d" % n, settings)

    def _write_assign(self, block, changes):
        """Read the whole assign, apply the changes, send it back as ONE message
        (BOSS: an assign's settings are group parameters), then read back."""
        area, o, table, label = spec.BLOCKS[block]
        t = spec.tables()[table]
        self._guard()
        addr = self.d.temp_addr(area, o)
        old = self.d.read(addr, t["size"])
        new = bytearray(old)
        notes = []
        seen = set()
        for name, value in changes.items():
            if not isinstance(name, str) or len(name) > 64:
                raise ToolError("Setting names must be text.")
            p = spec.find_param(table, name)
            if p is None or p.fixed:
                raise ToolError("An assign has no setting called '%s'. Its settings: %s." % (
                    spec._safe(name), ", ".join(q.name for q in t["params"] if not q.fixed)))
            if p.name in seen:
                raise ToolError("%s is given twice." % p.name)
            seen.add(p.name)
            raw = spec.to_raw(p, value)
            before = spec.decode(p, bytes(old[p.offset:p.offset + p.bytes]))
            new[p.offset:p.offset + p.bytes] = bytes(spec.encode(p, raw))
            notes.append("%s: %s -> %s" % (p.name, spec.show(p, before), spec.show(p, raw)))
        val = dict((q.name, spec.decode(q, bytes(new[q.offset:q.offset + q.bytes]))) for q in t["params"])
        if val["ACT RANGE HI"] < val["ACT RANGE LO"]:
            raise ToolError("ACT RANGE HI must be the same as or higher than ACT RANGE LO. Nothing was sent.")
        if val["MIDI BANK MSB"] == 0 and val["MIDI BANK LSB"] != 0:
            raise ToolError("MIDI BANK LSB must be OFF when MIDI BANK MSB is OFF. Nothing was sent.")
        if bytes(new) == bytes(old):
            return "%s already has those values. Nothing was sent." % label
        self.d.write(addr, bytes(new), verify=False)
        back = self.d.read_settled(addr, bytes(new))
        if back != bytes(new):
            if back == old:
                raise ToolError("The GT didn't accept those %s settings and kept the old ones. The usual "
                                "cause: TARGET MIN or TARGET MAX is outside the range of the setting the "
                                "assign targets. Set TARGET, TARGET MIN and TARGET MAX together with "
                                "gt_set_assign, using values inside the target's own range." % label)
            raise GTError("%s on the GT doesn't match either the old or the new settings. Read it "
                          "again before doing anything else." % label)
        return ("%s changed (sent as one group, checked on the GT):\n  %s\nNot saved yet: use "
                "gt_save_patch to keep it." % (label, "\n  ".join(notes)))

    def _gt_set_chain(self, args):
        self._guard()
        order = args["order"]
        params = self._chain_params()
        if not isinstance(order, list) or len(order) != len(params):
            raise ToolError("Give the complete chain: exactly %d elements, the same ones "
                            "gt_read_current_patch shows after 'Chain:'." % len(params))
        labels = params[0].labels
        lookup = dict((spec._vnorm(l), i) for i, l in enumerate(labels))
        new = []
        for item in order:
            if not isinstance(item, str) or len(item) > 40 or spec._vnorm(item) not in lookup:
                raise ToolError("'%s' isn't a chain element. Elements: %s." % (
                    spec._safe(item) if isinstance(item, str) else "?", ", ".join(labels)))
            new.append(lookup[spec._vnorm(item)])
        first = params[0].offset
        if [p.offset for p in params] != list(range(first, first + len(params))):
            raise GTError("internal: chain settings are not in one run")
        if len(params) > sysex.MAX_DT1_DATA:
            raise GTError("internal: chain doesn't fit one message")
        addr = self.d.temp_addr(1, spec.BLOCKS["master"][1]) + first
        old = list(self.d.read(addr, len(params)))
        if sorted(old) != sorted(new):
            raise ToolError("The new order must contain exactly the elements the chain has now (nothing "
                            "added, removed or repeated). Read the patch first and reorder that list.")
        if old == new:
            return "The chain is already in that order. Nothing was sent."
        self.d.write(addr, new, verify=False)       # one message: BOSS requires the group together
        back = list(self.d.read_settled(addr, new))
        if back != new:
            if back == old:
                raise ToolError("The GT didn't accept that chain order and kept the old one. (The GT "
                                "only allows orders that keep each divider, its branches and its "
                                "mixer in a valid arrangement.)")
            raise GTError("The GT's chain doesn't match either the old or the new order. Read the "
                          "patch again before doing anything else.")
        return ("Chain order changed (checked on the GT):\n%s\nNot saved yet: use gt_save_patch to keep it." %
                " > ".join(labels[i] for i in new))

    # --------------------------------------------------------------- backup
    def _gt_backup_user_patches(self, args):
        started = self.clock()
        if "backup_id" in args:
            bid = args["backup_id"]
            d = self.s.backup_dir(bid)
            start = spec.parse_user_slot(args.get("start", 1))
            manifest_path = os.path.join(d, "manifest.json")
            try:
                if os.path.getsize(manifest_path) > MAX_BACKUP_FILE:
                    raise ValueError("too large")
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)
            except (OSError, ValueError, RecursionError):
                raise ToolError("That backup's progress file is missing or damaged. Start a new backup.")
            if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
                raise ToolError("That backup's progress file isn't one this program made.")
            if manifest.get("model") != self.d.model:
                raise ToolError("That backup was made from a different GT model than the %s "
                                "connected now. Start a new backup." % self.d.model)
            done = manifest.get("done")
            if not isinstance(done, list) or not all(
                    isinstance(x, int) and not isinstance(x, bool) and 0 <= x < 250 for x in done):
                raise ToolError("That backup's progress file is damaged. Start a new backup.")
            began = manifest.get("started")
            if "completed" not in manifest and isinstance(began, (int, float)) and not isinstance(began, bool) \
                    and not (0 <= self.clock() - began <= BACKUP_RESUME_SECONDS):
                raise ToolError("That backup was started too long ago to continue: its patches would come from "
                                "different times. Start a new backup.")
        else:
            if "start" in args:
                raise ToolError("To continue a backup, give its backup_id too.")
            bid = self.s.new_backup_id()
            d = self.s.backup_dir(bid)
            start = 0
            manifest_path = os.path.join(d, "manifest.json")
            manifest = {"format": FORMAT, "model": self.d.model, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "started": self.clock(), "done": []}
            self.s.write_json(manifest_path, manifest)
        done = set(manifest["done"])
        slot = start
        copied = 0
        while slot < spec.USER_SLOTS:
            if slot in done:
                slot += 1
                continue
            if self.clock() - started > BACKUP_ROUND_SECONDS:
                break
            blocks = self.d.read_layout(lambda area, s=slot: spec.user_area_base(area, s))
            self.s.write_json(os.path.join(d, "U%03d.json" % (slot + 1)), self._patch_file(slot, blocks))
            done.add(slot)
            copied += 1
            manifest["done"] = sorted(done)
            self.s.write_json(manifest_path, manifest)
            slot += 1
        missing = [s for s in range(spec.USER_SLOTS) if s not in done]
        if not missing:
            manifest["completed"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self.s.write_json(manifest_path, manifest)
            return ("Backup %s is complete: all 250 user patches were copied to this Mac "
                    "(GT1000-MCP folder > data > backups > %s). Nothing on the GT was changed." % (bid, bid))
        took = max(self.clock() - started, 0.001)
        eta = ""
        if copied:
            left = len(missing) * took / copied
            eta = " About %d minute%s %d seconds left at this speed." % (
                int(left // 60), "" if int(left // 60) == 1 else "s", int(left % 60))
        return ("Backup %s: %d of 250 user patches copied so far. Not finished.%s Call "
                "gt_backup_user_patches again with backup_id \"%s\" and start \"U%03d\" to continue." % (
                    bid, len(done), eta, bid, missing[0] + 1))

    def _patch_file(self, slot, blocks, reason=None):
        out = {"format": FORMAT, "model": self.d.model, "slot": slot + 1, "label": self._label(slot),
               "name": clean_name(blocks[0][2][:16]),
               "blocks": [{"area": a, "offset": o, "data": data.hex()} for a, o, data in blocks],
               "sha256": layout_digest(blocks)}
        if reason:
            out["reason"] = reason
        return out

    def _load_patch_file(self, path):
        """Read a backup file and check every part of it. Returns (slot, blocks)."""
        bad = ToolError("That backup file is damaged or isn't one this program made. Nothing was changed.")
        try:
            if os.path.islink(path) or os.path.getsize(path) > MAX_BACKUP_FILE:
                raise bad
            with open(path, encoding="utf-8") as f:
                j = json.load(f)
        except (OSError, ValueError, RecursionError):
            raise bad
        if not isinstance(j, dict) or j.get("format") != FORMAT:
            raise bad
        if j.get("model") != self.d.model:
            raise ToolError("That backup was made from a different GT model than the %s connected "
                            "now, so it can't be restored to it." % self.d.model)
        slot = j.get("slot")
        if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= spec.USER_SLOTS:
            raise bad
        layout = spec.patch_layout(self.d.full_size)
        raw = j.get("blocks")
        if not isinstance(raw, list) or len(raw) != len(layout):
            raise bad
        blocks = []
        for entry, (area, o, size) in zip(raw, layout):
            if not isinstance(entry, dict) or entry.get("area") != area or entry.get("offset") != o:
                raise bad
            if isinstance(entry.get("area"), bool) or isinstance(entry.get("offset"), bool):
                raise bad
            data = entry.get("data")
            if not isinstance(data, str) or len(data) != size * 2:
                raise bad
            try:
                b = bytes.fromhex(data)
            except ValueError:
                raise bad
            if len(b) != size or any(x > 127 for x in b):
                raise bad
            blocks.append((area, o, b))
        if j.get("sha256") != layout_digest(blocks):
            raise bad
        return slot - 1, blocks

    # ----------------------------------------------------- save and restore
    def _expire_tokens(self):
        now = self.clock()
        for k in [k for k, v in self._tokens.items() if v["expires"] < now]:
            del self._tokens[k]

    def _two_step(self, kind, slot, args, get_source, source_text, again):
        """Shared by save and restore. get_source() -> (blocks, digest used to detect change)."""
        label = self._label(slot)
        slot_base = lambda area: spec.user_area_base(area, slot)
        self._expire_tokens()
        if "confirm" not in args:
            source, source_digest = get_source()
            target = self.d.read_layout(slot_base)
            old_name = clean_name(target[0][2][:16])
            path = self.s.save_backup_path(kind, "U%03d" % (slot + 1))
            self.s.write_json(path, self._patch_file(slot, target, reason="before a %s replaced it" % kind))
            token = secrets.token_hex(4)
            self._tokens[token] = {"kind": kind, "slot": slot, "expires": self.clock() + TOKEN_LIFETIME,
                                   "source": source_digest, "target": layout_digest(target),
                                   "backup": os.path.basename(path), "again": again}
            return ("Ready to %s \"%s\" into %s, replacing \"%s\".\n"
                    "%s's current contents were backed up to this Mac first (data > backups > %s).\n"
                    "To go ahead, call %s again with the same arguments plus confirm \"%s\" "
                    "(valid for 10 minutes). Ask the user before doing this." % (
                        source_text(source), clean_name(source[0][2][:16]), label, old_name or "(blank name)",
                        label, os.path.basename(path), "gt_save_patch" if kind == "save" else "gt_restore_patch", token))
        token = args["confirm"]
        if not isinstance(token, str) or len(token) > 32:
            raise ToolError("That confirm code isn't valid.")
        info = self._tokens.get(token)
        if info is None or info["kind"] != kind:
            raise ToolError("That confirm code isn't valid or has expired. Run step 1 again to get a new one.")
        if info["slot"] != slot or info["again"] != again:
            raise ToolError("That confirm code was made for a different request. Run step 1 again.")
        del self._tokens[token]          # single use, even if the write fails
        source, source_digest = get_source()
        target = self.d.read_layout(slot_base)
        if source_digest != info["source"]:
            raise ToolError("%s changed after the confirm code was made. Nothing was written. Run step 1 again." % (
                "The selected patch" if kind == "save" else "The backup file"))
        if layout_digest(target) != info["target"]:
            raise ToolError("%s changed after the confirm code was made. Nothing was written. Run "
                            "step 1 again." % label)
        try:
            self.d.write_layout(slot_base, source)
            after = self.d.read_layout(slot_base)
            matches = layout_digest(after) == layout_digest(source)
        except Exception as e:           # whatever stopped it, the slot may be half written: say so
            if not isinstance(e, (GTError, MidiError)):
                self.s.log("internal error while writing", traceback.format_exc().replace("\n", " | "))
            self.d.drop()
            matches = False
        if not matches:
            raise GTError("The %s into %s did not finish, so %s may now hold a mix of old and new "
                          "settings. What it held before is in the backup made in step 1 (data > "
                          "backups > %s). Check the USB connection, then either run the %s again from "
                          "step 1, or put the old contents back with gt_restore_patch and that file "
                          "name." % (kind, label, label, info["backup"], kind))
        return ("%s \"%s\" into %s. Every block was read back and matches." % (
            "Saved" if kind == "save" else "Restored", clean_name(source[0][2][:16]), label))

    # ------------------------------------------------------------- compare
    def _which_patch(self, value):
        """'current' or a user patch -> (label, base_of_area)."""
        if isinstance(value, str) and value.strip().lower() in ("current", "selected", "now"):
            n = self.d.current_patch_number()
            return "the current patch (%s, with any unsaved edits)" % self._label(n), (lambda a: spec.TEMP_BASE[a])
        slot = spec.parse_user_slot(value)
        return self._label(slot), (lambda a, s=slot: spec.user_area_base(a, s))

    def _gt_compare_patches(self, args):
        label_a, base_a = self._which_patch(args["a"])
        label_b, base_b = self._which_patch(args["b"])
        pa = dict(((a, o), d) for a, o, d in self.d.read_layout(base_a))
        pb = dict(((a, o), d) for a, o, d in self.d.read_layout(base_b))
        skip = set((a, o, s) for a, o, s, _ in spec.pedal_position_ranges())
        lines = []
        name_a, name_b = clean_name(pa[(1, 0)][:16]), clean_name(pb[(1, 0)][:16])
        if name_a != name_b:
            lines.append("NAME: \"%s\" -> \"%s\"" % (name_a, name_b))

        def diff(heading, key, table):
            out = []
            da, db = pa.get(key), pb.get(key)
            if da is None or db is None:
                return out
            for p in spec.tables()[table]["params"]:
                if p.fixed or p.namechar or p.group or not p.for_model(self.d.full_size):
                    continue
                if (key[0], key[1], p.offset) in skip:
                    continue
                ra = spec.decode(p, bytes(da[p.offset:p.offset + p.bytes]))
                rb = spec.decode(p, bytes(db[p.offset:p.offset + p.bytes]))
                if ra != rb:
                    out.append("%s %s -> %s" % (spec.display_name(table, p), spec.show(p, ra), spec.show(p, rb)))
            if out:
                lines.append("%s: %s" % (heading, "; ".join(out)))

        for block, (area, o, table, label) in spec.BLOCKS.items():
            if block in spec.FULL_SIZE_ONLY and not self.d.full_size:
                continue
            diff(block, (area, o), table)
            if table == "PatchFx":
                ta, tb = pa[(area, o)][1], pb[(area, o)][1]
                if ta == tb and ta < len(spec.FX_TYPES):
                    ftype = spec.FX_TYPES[ta]
                    a2, o2, t2 = spec.fx_type_location(block, ftype, self.d.full_size)
                    diff("%s %s" % (block, ftype), (a2, o2), t2)
        chain = self._chain_params()
        key = (1, spec.BLOCKS["master"][1])
        ca = [spec.show(p, pa[key][p.offset]) for p in chain]
        cb = [spec.show(p, pb[key][p.offset]) for p in chain]
        if ca != cb:
            lines.append("chain order: %s\n   -> %s" % (" > ".join(ca), " > ".join(cb)))
        head = "Comparing %s \"%s\" (A) with %s \"%s\" (B):" % (label_a, name_a, label_b, name_b)
        if not lines:
            return head + "\nNo differences in any setting this program knows about."
        if len(lines) > 200:
            lines = lines[:200] + ["(%d more blocks differ; compare fewer at a time)" % (len(lines) - 200)]
        body = "\n".join("  " + l for l in lines)
        if len(body) > MAX_COMPARE_CHARS:
            # Two unrelated patches differ almost everywhere; keep the reply a size Claude can take.
            shown = body[:MAX_COMPARE_CHARS]
            shown = shown[:shown.rfind(";")] if ";" in shown else shown
            body = shown + "\n  (The two patches differ in more settings than fit in one reply; the rest isn't shown.)"
        return head + "\n" + body

    # ------------------------------------------------- edit saved patches
    def _parse_slots(self, value):
        """'U056', 'U056-U250', 'U056, U061', 56 -> sorted list of slot numbers (0-249)."""
        if isinstance(value, bool):
            raise ToolError("Give slots like U056, U056-U250 or U056, U061.")
        if isinstance(value, int):
            return [spec.parse_user_slot(value)]
        if not isinstance(value, str) or not value.strip() or len(value) > 2000:
            raise ToolError("Give slots like U056, U056-U250 or U056, U061.")
        out = set()
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part[1:]:
                i = part.index("-", 1)
                lo, hi = spec.parse_user_slot(part[:i].strip()), spec.parse_user_slot(part[i + 1:].strip())
                if hi < lo:
                    raise ToolError("A range must go from low to high, like U056-U250.")
                out.update(range(lo, hi + 1))
            else:
                out.add(spec.parse_user_slot(part))
        if not out:
            raise ToolError("Give slots like U056, U056-U250 or U056, U061.")
        return sorted(out)

    def _gt_set_stored_parameter(self, args):
        slots = self._parse_slots(args["slots"])
        block = self._check_block(args["block"])
        pname = args["parameter"]
        if not isinstance(pname, str) or len(pname) > 64:
            raise ToolError("Parameter name must be text.")
        area, o, table, label = spec.BLOCKS[block]
        if table == "Assign":
            raise ToolError("An assign's settings must be sent together; change assigns in the selected "
                            "patch with gt_set_assign and save it.")
        p = spec.find_param(table, pname)
        if p is None or p.fixed or p.namechar or p.group or not p.for_model(self.d.full_size):
            names = [spec.display_name(table, q) for q in spec.tables()[table]["params"]
                     if q.settable and not q.group and q.for_model(self.d.full_size)]
            raise ToolError("%s has no setting called '%s' that can be changed this way. Its settings: %s." % (
                block, spec._safe(pname), ", ".join(names)))
        raw = spec.to_raw(p, args["value"])
        shown = spec.show(p, raw)
        addrs = [spec.user_area_base(area, s) + o + p.offset for s in slots]
        olds = [spec.decode(p, self.d.read(a, p.bytes)) for a in addrs]
        what = "%s %s" % (block, spec.display_name(table, p))
        where = self._slots_text(slots)
        if "confirm" not in args:
            self._expire_tokens()
            path = self.s.stored_edit_path()
            self.s.write_json(path, {"format": FORMAT + "-edit", "model": self.d.model, "block": block,
                                     "parameter": p.name, "new": shown,
                                     "old": [{"slot": self._label(s), "value": spec.show(p, v)} for s, v in zip(slots, olds)]})
            token = secrets.token_hex(4)
            self._tokens[token] = {"kind": "stored", "slots": slots, "param": (block, p.name, raw),
                                   "old": olds, "expires": self.clock() + TOKEN_LIFETIME,
                                   "file": os.path.basename(path)}
            counts = {}
            for v in olds:
                counts[spec.show(p, v)] = counts.get(spec.show(p, v), 0) + 1
            now = ", ".join("%s in %d" % (k, c) for k, c in sorted(counts.items(), key=lambda kv: -kv[1]))
            return ("Ready to set %s to %s in %d saved patch%s (%s).\nNow: %s.\nThe current values were saved to "
                    "this Mac first (data > backups > %s).\nTo go ahead, call gt_set_stored_parameter again with "
                    "the same arguments plus confirm \"%s\" (valid for 10 minutes). Ask the user before doing this." % (
                        what, shown, len(slots), "" if len(slots) == 1 else "es", where, now, os.path.basename(path), token))
        token = args["confirm"]
        if not isinstance(token, str) or len(token) > 32:
            raise ToolError("That confirm code isn't valid.")
        self._expire_tokens()
        info = self._tokens.get(token)
        if info is None or info["kind"] != "stored":
            raise ToolError("That confirm code isn't valid or has expired. Run step 1 again to get a new one.")
        if info["slots"] != slots or info["param"] != (block, p.name, raw):
            raise ToolError("That confirm code was made for a different request. Run step 1 again.")
        del self._tokens[token]
        if olds != info["old"]:
            raise ToolError("Some of those patches changed after the confirm code was made. Nothing was "
                            "written. Run step 1 again.")
        done = 0
        try:
            for a, s in zip(addrs, slots):
                self.d.write(a, spec.encode(p, raw), verify=True)
                done += 1
        except Exception as e:
            why = "internal error"
            if isinstance(e, (GTError, MidiError)):
                why = str(e).rstrip(".")
            else:
                self.s.log("internal error while writing", traceback.format_exc().replace("\n", " | "))
            self.d.drop()
            raise GTError("Stopped after %d of %d patches (%s). The ones before %s were changed, and %s itself "
                          "may have been; the old values of all of them are in data > backups > %s." % (
                              done, len(slots), why, self._label(slots[done]), self._label(slots[done]), info["file"]))
        note = ""
        try:
            if self.d.current_patch_number() in slots:
                note = ("\nThe patch selected now is one of them: the GT keeps playing the old setting until "
                        "it is selected again.")
        except (GTError, MidiError):
            pass
        return ("Set %s to %s in %d saved patch%s (%s). Each was read back and matches.%s" % (
            what, shown, len(slots), "" if len(slots) == 1 else "es", where, note))

    def _slots_text(self, slots):
        runs = []
        start = prev = slots[0]
        for s in slots[1:] + [None]:
            if s is not None and s == prev + 1:
                prev = s
                continue
            runs.append(self._label(start) if start == prev else "%s-%s" % (self._label(start), self._label(prev)))
            if s is not None:
                start = prev = s
        return ", ".join(runs)

    # ---------------------------------------------------------------- system
    def _system_section(self, name):
        if not isinstance(name, str) or len(name) > 32:
            raise ToolError("Sections: %s." % ", ".join(spec.SYSTEM_SECTIONS))
        key = spec.norm(name)
        for k in spec.SYSTEM_SECTIONS:
            if spec.norm(k) == key:
                return k
        raise ToolError("No system section called '%s'. Sections: %s." % (spec._safe(name), ", ".join(spec.SYSTEM_SECTIONS)))

    def _gt_read_system(self, args):
        if "section" not in args:
            return "System sections:\n" + "\n".join("  %-9s %s" % (k, v[2]) for k, v in spec.SYSTEM_SECTIONS.items())
        sec = self._system_section(args["section"])
        base, table, title = spec.SYSTEM_SECTIONS[sec]
        t = spec.tables()[table]
        data = self.d.read(base, t["size"])
        lines = ["%s [%s]:" % (title, sec)]
        if table == "SystemInputSetting":
            lines.append("  NAME = \"%s\"  (change it on the GT)" % clean_name(data[:16]))
        for p in t["params"]:
            if p.fixed or not p.for_model(self.d.full_size):
                continue
            raw = spec.decode(p, bytes(data[p.offset:p.offset + p.bytes]))
            lock = "  (change this on the GT itself)" if (table, p.name) in spec.SYSTEM_NO_WRITE else ""
            lines.append("  %s = %s   [%s]%s%s" % (p.name, spec.show(p, raw), spec.describe_range(p),
                                                  ("  (%s)" % p.extra) if p.extra else "", lock))
        return "\n".join(lines)

    def _gt_set_system(self, args):
        sec = self._system_section(args["section"])
        base, table, title = spec.SYSTEM_SECTIONS[sec]
        pname = args["parameter"]
        if not isinstance(pname, str) or len(pname) > 64:
            raise ToolError("Parameter name must be text.")
        p = spec.find_param(table, pname)
        if p is None or p.fixed or not p.for_model(self.d.full_size):
            names = [q.name for q in spec.tables()[table]["params"]
                     if not q.fixed and q.for_model(self.d.full_size) and (table, q.name) not in spec.SYSTEM_NO_WRITE]
            raise ToolError("%s has no setting called '%s' that can be changed. Its settings: %s." % (
                sec, spec._safe(pname), ", ".join(names)))
        if (table, p.name) in spec.SYSTEM_NO_WRITE:
            raise ToolError("%s can't be changed by this program, because changing it can cut the program "
                            "off from the GT. Change it on the GT itself. Nothing was changed." % p.name)
        if (table, p.name) in spec.SYSTEM_PAIRS:
            raise ToolError("%s is one of a pair the GT only accepts together; change the bank extent on the "
                            "GT itself. Nothing was changed." % p.name)
        raw = spec.to_raw(p, args["value"])
        addr = base + p.offset
        old = spec.decode(p, self.d.read(addr, p.bytes))
        self.d.write(addr, spec.encode(p, raw), verify=True)
        return "System %s %s: %s -> %s (checked on the GT; system settings are kept at once)." % (
            sec, p.name, spec.show(p, old), spec.show(p, raw))

    def _gt_save_patch(self, args):
        slot = spec.parse_user_slot(args["slot"])
        self._guard()

        def get_source():
            blocks = self.d.read_layout(lambda area: spec.TEMP_BASE[area])
            return blocks, self._change_digest(blocks)
        return self._two_step("save", slot, args, get_source, lambda b: "save the selected patch", "")

    def _gt_restore_patch(self, args):
        backup = args["backup"]
        if not isinstance(backup, str) or len(backup) > 80:
            raise ToolError("Give a backup name (like 20261220-140500) or a before-save file name.")
        path, needs_patch = self.s.find_backup(backup)
        if needs_patch:
            if "patch" not in args:
                raise ToolError("Say which patch to take from that backup, for example patch \"U005\".")
            src_slot = spec.parse_user_slot(args["patch"])
            path = os.path.join(path, "U%03d.json" % (src_slot + 1))
            if not os.path.isfile(path):
                raise ToolError("That backup doesn't contain %s (it may not have finished)." % self._label(src_slot))
        elif "patch" in args:
            raise ToolError("'patch' is only used with a full backup's name.")
        file_slot, _ = self._load_patch_file(path)
        if needs_patch and file_slot != src_slot:
            raise ToolError("That backup file is damaged or isn't one this program made. Nothing was changed.")
        slot = spec.parse_user_slot(args["slot"]) if "slot" in args else file_slot

        def get_source():
            _, blocks = self._load_patch_file(path)
            return blocks, layout_digest(blocks)
        again = "%s|%s" % (os.path.basename(os.path.dirname(path)) if needs_patch else "", os.path.basename(path))
        return self._two_step("restore", slot, args, get_source,
                              lambda b: "restore the backed-up patch", again)
