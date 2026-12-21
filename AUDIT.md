# AUDIT — GT-1000 Connector

Built and audited in one working session on 2026-12-20. Full passes were repeated until a
whole pass found nothing new. v1: 92 automated tests. v2: 132 tests, run on Python 3.11, 3.12
and 3.13. Run them with `python3 -m unittest discover -s tests` (needs `gcc` for the stand-in
MIDI library). The first part of this file describes v1; the v2 log follows it.

## What could not be tested here

The build environment is Linux with no Mac and no GT-1000. So:

- Apple's real CoreMIDI was not exercised. The ctypes calls were run against a compiled
  stand-in library that has the same function names and argument types as Apple's headers.
- No real GT-1000 was exercised. The tests use a simulated GT that follows BOSS's MIDI
  Implementation document.

The first run on a real Mac with a real GT is therefore the hardware test. The first tools to
run (`gt_status`, `gt_read_current_patch`, `gt_list_patches`) only read.

## Test areas

| Area | What was checked |
|---|---|
| Messages (9 tests) | Checksums against captured GT traffic; 3,000 random write messages round-trip, and any single corrupted byte is rejected; 20,000 garbage messages never crash the parser; split/interleaved incoming data reassembles exactly; runaway messages are dropped |
| Values and memory map (12 tests) | All 47 table sizes equal BOSS's printed "Total Size"; every value of every settable setting (30,000+) converts to its on-screen form and back; 28 hostile values against every setting; block layout has no overlaps and covers every editable setting; addresses match BOSS's address map and the addresses already proven on a real GT-1000CORE |
| Tools (38 tests) | Every block read; all 34 FX types on FX1-3; every settable setting written at min and max through the tool (1,500+ writes, exact address and bytes checked); effect on/off on every block; full 250-patch backup in rounds, compared byte for byte; backup resume after unplug; two-step save (writes only inside the target slot, single-use code, expiry, refused when either patch changed); GT unplugged, silent, bad checksums, ignored writes, look-alike device, impossible values; full-size GT-1000 with FX4 |
| Claude Desktop connection (6 tests) | Handshake, tool list, 23 hostile messages, 3,000 random messages, oversized lines, real separate process with a planted module beside it |
| macOS MIDI code (10 tests) | Packet layouts for Intel and Apple silicon (2,000 random lists each); connect/read/write/close through the stand-in library; garbage and flood from the callback; 200 reconnect cycles leave nothing open |
| Installer (11 tests) | Fresh install; other settings preserved and backed up; second run changes nothing; damaged settings left alone; backups survive updates; broken or incomplete program not registered; linked destination refused; odd characters in paths; launcher end to end |
| Attack payloads and stress (6 tests) | 44 payloads + 13 structured values into every argument of every tool (800+ calls); payload patch names coming from the GT; hostile files in the backup folder; writes outside the data folder refused; log capped and control characters stripped; 300-cycle session with flat memory, no leftover codes, threads or queued data |

## Security review

Places data enters, and what guards each:

- **Tool arguments**: unknown arguments refused; block and setting names matched against fixed
  lists; values validated against the setting's range or choices; NaN/Infinity, wrong types and
  over-long text refused; slot must be U001-U250; backup names must match the program's own
  date-time pattern and be a real (non-link) folder.
- **Messages from Claude Desktop**: 1 MB limit, depth limit, NaN/Infinity refused, batches
  refused, replies ASCII-only. stdout carries protocol only.
- **Data from the GT**: checksum, device ID and model checked; names reduced to printable
  ASCII; out-of-range values shown as such; queue capped.
- **Files on disk** (backup progress file, Claude Desktop settings): parsed defensively;
  damaged files are reported, never half-used or overwritten.
- **Environment**: started with `python3 -I` so environment variables and nearby files can't
  inject modules.
- No `eval`, `exec`, shell commands, network access or pickles in the program. The installer
  starts one subprocess (the program itself) with an argument list, no shell.
- Data folder mode 700, files 600, atomic writes.

Not applicable to this program: browser UI tests, screenshots at several widths, HTTP server
hardening. It has no screens and opens no network port.

## Problems found and fixed

1. Typed values ignored minus signs when matched to choices ("50" could match "-50").
2. EQ had two settings named LEVEL; the second is now GRAPHIC LEVEL, and the build refuses duplicate names.
3. Setting names containing a colon didn't match when typed with a space.
4. An FX block's type and an effect's own TYPE setting shared a name; the block's is now FX TYPE.
5. An invalid value from the GT surfaced as a raw internal error; now shown as "(unreadable)".
6. A damaged backup progress file had its contents echoed in an error message.
7. The "no such setting" error didn't say which settings exist; it now lists them.
8. A save interrupted partway claimed nothing had changed; it now says the slot may be mixed and names the backup file.
9. Backup resume could re-read patches already copied.
10. Added the newer connection-format version to the accepted list.
11. Build check used a compile call that fails on newer Python; replaced.

## Sources checked against

- BOSS "GT-1000 / GT-1000CORE MIDI Implementation" (GT-1000 ver.4.02 / GT-1000CORE ver.2.02):
  message formats, address map, every table's Total Size.
- pygt1000 (MIT): transcribed parameter tables, captured message examples.
- Apple MIDIServices.h: function signatures and packet layout.

---

# v2 running log (2026-12-20)

Kept as the work happens. Items are the 17 from the "what was missed" list, done in order.

- 14:07 Answers from the owner: no screens (item 6 settled: background program stays); MIT license (item 14); copyright name: GitHub username.
- 14:10 Item 16 checked against the MCP site: 2025-11-25 is a real protocol version. A newer 2026-07-28 revision exists; its clients probe stdio servers with `server/discover` and fall back to `initialize` when that is unknown. Test added.
- 14:12 Item 11: Assign table (21 settings, 0x2C bytes) taken from BOSS's document via a summarising reader, so it is less certain than the other tables. TARGET stays a number: the 1,469-entry target list could not be extracted exactly. Direct download of the PDF is blocked in the build environment.
- 14:20 Items 1, 2, 4, 9, 10, 11, 12, 15 written: call lock + TONE STUDIO check; gt_hardware_check; pedal-position bytes ignored when deciding whether a patch changed; gt_select_patch; gt_restore_patch; gt_set_chain + assign1-16 blocks; preset names; backup time measured.
- 14:20 The owner attached BOSS's PDF. Direct comparison showed the pygt1000 tables used in v1 were OLDER than BOSS's current document. Differences found: 32 preamp types (v1 had 23), 40 speaker types (30), 9 mic types (5), different CTL/NUM function lists (v1's list would have named the wrong function), EXP function list, model-only markers. **All 50 tables are now generated from BOSS's PDF text** (tools/pdf_to_tbl.py), and build_spec refuses a table unless its rows add up to BOSS's printed Total Size.
- 14:30 From the PDF: an assign's settings are "group parameters" (must be sent together) and TARGET MIN/MAX carry a +32768 offset. v2's first assign code wrote one setting at a time, which a real GT would have ignored. Rewritten: every assign change sends the whole 44-byte assign in one message; gt_set_assign added; BOSS's own example (100 -> 32868) is a test.
- 14:32 Assign target list parsed from the PDF: 1,440 named targets, numbers 0-1468, 29 reserved numbers (refused). Chain element list in the PDF matches the one used.
- 14:35 Open gap recorded: BOSS's table "PatchMstDelay2" (master delay FILTER, TIMEx2, DELAY PHASE, FBK PHASE) has no address in any map of the document. gt_hardware_check probes the "(Reserved)" places and reports which answer.
- 14:36 Block sizes re-checked against the PDF itself (not a summary): PatchStompBox 0x68, PatchStompBox2 0x11, PatchStompBox3 0x25, PatchLed 0x20, PatchEfct2 0x07. All match the layout.
- 14:40 Review pass after the three-version run found: (a) gt_hardware_check could wait minutes on a GT that stops answering, now stops a section after 5 silent blocks in a row; (b) gt_list_patches was described as changing nothing although it can switch editor mode on and off for presets, description corrected; (c) table text from the PDF is now checked for plain characters at build time.
- 14:45 Python: full suite passes on 3.11, 3.12, 3.13. 3.8, 3.9, 3.10 are not available in the build environment; they are covered by a syntax check only (item 5, partly done).

## The 17 items

| # | Item | Result |
|---|---|---|
| 1 | Two copies at once | Done: lock around every tool call (tested with real separate processes); edits refused while BOSS TONE STUDIO for GT-1000 is open |
| 2 | Never run on real hardware | Cannot be done here. gt_hardware_check added to test every block on the real unit, read-only |
| 3 | May not show up in this chat | Cannot be checked until installed |
| 4 | Pedal movement blocks a save | Done: pedal-position bytes are ignored when deciding whether the patch changed; neighbouring bytes still count |
| 5 | Older Python versions | Partly: 3.11 and 3.12 now run the full suite; 3.8-3.10 syntax-checked only |
| 6 | Program shape (no screens) | Asked; owner chose no screens |
| 7 | Line-by-line requirements check | Done, below |
| 8 | Running audit log | Done: this log |
| 9 | Switch patches | Done: gt_select_patch |
| 10 | Restore | Done: gt_restore_patch, two steps, every backup file fully validated |
| 11 | Chain order and assigns | Done: gt_set_chain (one group message), assign1-16 and gt_set_assign (one group message, named targets) |
| 12 | Preset names | Done: gt_list_patches bank preset; needs confirming on the real unit |
| 13 | GitHub | Waiting: the repository must be created by the owner; the connection used here is not allowed to create one |
| 14 | License | Done: MIT, copyright sushiseason |
| 15 | Backup time was a guess | Done: gt_hardware_check times a real patch read and reports the estimate; each backup round reports time left |
| 16 | Version number from memory | Checked against the MCP site; test added for the newer probe-and-fall-back behaviour |
| 17 | Folder location not flagged | Done: installer and README both say the program lives in GT1000-Connector in the home folder |

## Requirements check, line by line (REQUIREMENTS.md)

- Connect to the GT-1000 over USB: built; unproven until run on the Mac (item 2).
- Research the forum method: done before the build.
- Custom program engineered for Mac: CoreMIDI through Python's standard library, macOS paths, double-click installer. Met.
- Talk through it while doing it: updates sent at each step. Met.
- Keep going when asked for an update: met since it was said.
- Public GitHub when ready: NOT met yet (item 13).
- Do all 17 in priority order, ask where needed: done in order; two questions asked; items 2, 3, 13 need the owner; item 5 partly.
- This is a GT-1000CORE: CORE is the default in tests; CORE numbering; FX4 off; full-size-only settings hidden; CORE-only settings shown. Met.
- PopSquiz-level audit in one session, no untested version: v1 and v2 each passed full passes before a zip was built. Browser and server steps do not apply (no screens, no network port).
- Don't add unasked features: v2 additions are the items the owner approved, plus gt_set_assign and mix_levels (needed for assigns to work at all, and for BOSS's mixer levels table).
- Plain wording, no analogies; no usernames, hostnames or IPs in files: build scan passes.
- No long commands; no browser tools: one double-click installer; no browser.

## Known gaps in v2

- Not run on a Mac or a real GT (first run is the hardware test).
- Master delay FILTER / TIMEx2 / DELAY PHASE / FBK PHASE: BOSS's document gives no address; not handled.
- Stompbox links and LED colours are backed up and saved but not editable.
- If the GT's firmware is older than BOSS's document, the newest types may be refused by the GT.
- Python 3.8-3.10 untested by running.

---

# v3 log (2026-12-20): full code audit after v2

All 3,355 lines re-read; static check for unused imports and unparsable files; every finding fixed and given a test.

1. Saving split the chain order across two messages (the 161-byte routing block was cut at byte 128; the chain is bytes 104-152). BOSS: group parameters. Now the chain always travels in one message, as does each whole assign; a test inspects the messages of a save.
2. The installer recorded Python's resolved, versioned path, which disappears when Python is updated (Homebrew). It now records the stable path the launcher found.
3. A backup round (40 s) plus the wait for another copy (20 s) could reach a typical 60 s tool-call limit. Now 25 s and 10 s.
4. Listing presets by plain number (1-10) was read as user patches and refused.
5. From the TouchOSC project on the real GT: right after a change the GT can still report the old value. The read-back now retries (5 reads, 0.1 s apart) before reporting failure; the simulated GT can now lag, and a test covers edits, patch select, chain, assigns and save.
6. Unused import removed. LICENSE name aligned with the repository's.

Still open after v3 (cannot be closed without the hardware, or out of scope):
- Never run on a Mac or a real GT. In particular unproven: Apple's MIDI callback through Python's ctypes on Apple silicon; that the GT keeps patches written to user slots this way; the shared FX slots; preset names; how fast the real GT answers (a slow unit could make save or a 250-name list approach the tool-call time limit).
- Master delay FILTER/TIMEx2/DELAY PHASE/FBK PHASE: no address in BOSS's document.
- BOSS's "(*)" marks inside lists of choices (for example which switch functions or assign sources exist only on the full-size unit) were removed when cleaning the lists, so a few choices offered on a CORE may be refused by the GT.
- before-save / before-restore files are never deleted automatically, so the backups folder grows.
- Stompbox links and LED colours are saved and backed up but not editable. System settings are not backed up.
- Python 3.8-3.10 not run.

---

# v4 log (2026-12-20)

The address map and identity reply were re-checked against the PDF itself (v2 had only rebuilt the parameter tables from it). Result: identity reply layout, model byte (GT-1000CORE = 02H), patch number address, playing-patch areas (10 00 / 10 01 / 10 02) and user-patch areas (20 00 .. 25 6D) all match. The patch-name-list and editor-mode addresses are NOT in BOSS's document; they rest on pygt1000's captured traffic only.

Found while reading the document's first page: when the GT's USB IN THRU setting is USB OUT or USB/MIDI, the GT sends back over USB everything it receives. The program's own write message would return and could be taken for the GT's read-back answer, making a failed write look checked. Fix: every changing tool reads that setting first and refuses unless it is OFF or MIDI OUT; gt_status and gt_hardware_check report it. The simulated GT now echoes when the setting is on; a test covers all seven changing tools and confirms reading still works with echo.

---

# v5 log (2026-12-20): first contact with the real Mac and GT-1000CORE

v4 was installed on the owner's Mac. Result: the program started and loaded Apple's MIDI system, but reported that the GT wasn't in the Mac's MIDI devices, while Audio MIDI Setup showed a "GT-1000" device online with ports "GT-1000" and "GT-1000 DAW CTRL".

A read-only diagnostic run on the Mac showed why: macOS returned 2 sources and 2 destinations, but with BLANK names on the first request for their names. Asked again later in the same process, the names were correct, and the program then connected: identity reply = GT-1000CORE, device ID 17, patch number and patch name read correctly.

Fix: the search for the GT now looks at the device list up to 12 times, 0.2 s apart, before deciding the GT isn't there. The simulated Mac MIDI list and the stand-in MIDI library can now return blank names first; two tests cover it.

Now proven on real hardware: Apple's MIDI calls through ctypes on Apple silicon (Python 3.15 from Homebrew), endpoint listing, the identity handshake, the model byte for the CORE, reading the patch number and patch name.

---

# v6 log (2026-12-20)

v5's fix (look again for 2.4 s) did not help on the real Mac. A second diagnostic there found the actual cause: Apple's property-name constants (kMIDIPropertyDisplayName, kMIDIPropertyName) are NULL when read straight after loading the CoreMIDI library and are only filled in once the library has been used. The program read them at load time and kept the NULLs, so every request for a device name failed, however often it was repeated. Printed on the Mac: before first call = None; after = valid; names then = "GT-1000" and "GT-1000 GT-1000 DAW CTRL".

Fix: one harmless CoreMIDI call is made before the constants are read, and they are re-read whenever they are still empty. The stand-in MIDI library now starts with NULL constants like Apple's, and a test loads a fresh copy of it to prove the names arrive. The v5 retry loop stays; it is harmless.

Lesson recorded: the stand-in library copied Apple's function signatures but not this start-up behaviour, so 142 tests passed over a bug that stopped the program at its first step on real hardware.

Real-Mac result for v6: installer printed "GT check: Connected to the GT-1000CORE over USB (device ID 17, MIDI port "GT-1000"). Selected patch: U003 "Clean". USB IN THRU on the GT is OFF: fine."
(AUDIT.md in the v6 zip was written before this run; this line is in the GitHub copy.)

---

# v7 log (2026-12-20)

First use from Claude Desktop on the real GT-1000CORE: gt_status OK; gt_hardware_check OK (all 135 blocks answered in the selected patch and in U001, 4.3 s per patch, full backup estimate about 18 minutes; preset name list answers); reading single blocks OK. The patch overview (gt_read_current_patch with no block) failed twice with "no reply at 10 00 1D 00".

Cause: the overview asked each block for its first 2 bytes (switch + type). In the delay blocks the second setting is TIME, 4 bytes long, so the request stopped inside it. The real GT gives no answer at all to a read that stops inside a multi-byte setting. Reading the whole delay block on the same GT worked, which confirms it.

Fix: the overview reads 2 bytes only where the second setting is one byte, otherwise 1. The stand-in GT now refuses any read that starts or stops inside a multi-byte setting, so the whole test suite checks every read in the program for this; no other read was affected. Writes were checked by hand: the only block split across messages is master/chain, and its split points fall on setting boundaries.

---

# v8 log (2026-12-20)

First real patch work on the GT-1000CORE: six patches built with the edit tools and saved to U006-U011. Every edit and every save was read back by the tools; afterwards all six slots were copied off the GT again and compared byte by byte with the patch they started from. The only differences are the intended settings, plus the GT's own "ON OFF STATE" bytes in its LED block (BOSS table PatchLed, 00 16-00 1D), which the GT updates itself when switches change. U001-U005 were unchanged (same checksums before and after). Save, select, set value, set effect and backup now all have real-hardware results.

Found on the real GT and fixed:

1. Master delay TIME. BOSS's MIDI document gives 1-4018 ("1ms - 4000ms" then the note values), which puts a dotted 8th at 4009. The real unit holds 2009 for it: five third-party patches, three factory user patches (2009, 2010, 2012) and built-in preset P020 all have values 2001-2018, and BOSS's parameter guide lists the setting as "1ms-2000ms, BPM". The program showed "2009ms" and would have written 4009 for "Dotted8thNote". Now 1-2000 = ms and 2001-2018 = note values, as on the other delays; 2019-4018 are not offered because their meaning on the unit is not confirmed.
2. Patch change. Right after a patch change the playing patch still read as the previous one, so the reply named the old patch (seen twice). The program now looks up the new patch's name where it is stored and waits until the playing patch shows it. The stand-in GT can now load a patch late, and a test covers it.

Noted, not a fault: with TEMPO HOLD on, the GT keeps the current tempo across patch changes, so a patch's BPM can read differently after a change; BPM is now set explicitly before saving.

Not confirmed: whether the saved patches survive a power cycle (they read back correctly from user memory twice, minutes apart, but the unit was not switched off).

Real-use finding (2026-12-20, not a code change): while patches were being edited from the chat, the patch was changed by foot on the GT. Edits then landed on the newly selected patch (unsaved), and one save was correctly refused by the "selected patch changed after the confirm code was made" check. Nothing wrong was written. Edits have no such check: they act on whatever patch is playing.

---

# v9 log (2026-12-20): renamed to GT-1000 MCP

Asked for: a better name, applied to the whole program. Chosen: GT-1000 MCP.

Changed: README, launcher and installer text, installed folder (GT1000-MCP), log file (gt1000-mcp.log), MCP server name (gt1000-mcp), macOS MIDI client name, zip name (gt1000-mcp-vN.zip), GitHub repository name.
Kept on purpose: the Claude Desktop entry name "gt1000" (the tools keep their names), and the backup file format id "gt1000-connector-backup-1" (existing backups must still load).

Found while renaming: the TONE STUDIO check treated any process line containing "gt1000" as BOSS TONE STUDIO, except lines containing "connector". The new folder name contains "gt1000", so the program would have taken itself for TONE STUDIO and refused every write. The check now ignores lines for GT1000-MCP, GT1000-Connector or any .../server/run.py, with tests for each.

Installer: an existing GT1000-Connector folder is moved (not copied) to GT1000-MCP, backups included. Before moving, the new program is started once from the download; if it doesn't answer, nothing is moved and the settings file is not touched. If both folders exist, nothing is merged and the old one is left in place with a note. Four new tests.

Tests: 150, on Python 3.11, 3.12 and 3.13.
