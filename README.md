# GT-1000 MCP

Lets Claude (in the Claude Desktop app on a Mac) talk to a BOSS GT-1000 or GT-1000CORE over USB.
It is an MCP server: MCP is the system Claude Desktop uses to add tools like this one.

Once installed, you can ask Claude things like "what patch am I on", "set delay 1 to 350ms",
"turn the reverb off", "back up my user patches" or "save this to U005".

Not made by or affiliated with BOSS or Roland.

## Download

Get the latest zip from the [Releases page](https://github.com/sushiseason/gt1000-mcp/releases)
(under "Assets", the file named `gt1000-mcp-vN.zip`).

Tested on a real GT-1000CORE only. The full-size GT-1000 and the GT-1000L use the same BOSS
document and are handled by the program, but have not been tried on real hardware.

## What you need

- A Mac with the Claude Desktop app installed and opened at least once.
- Python 3.8 or newer. The installer finds it and tells you what to do if it's missing.
- The GT plugged into the Mac by USB and switched on.

Nothing else gets installed. The program uses only what comes with Python and macOS.

## Install

1. Unzip the download.
2. Open Terminal and run this once. It clears the block macOS puts on downloaded files.
   Type `xattr -cr ` (with a space after it), drag the unzipped folder into the Terminal window, and press Return.
3. Double-click `Install.command` in the folder.
4. Quit Claude Desktop completely (Command-Q) and open it again.

The installer does three things:

1. Copies the program into a folder named `GT1000-MCP` in your home folder.
2. Starts it once to check it runs and looks for the GT.
3. Adds one entry named `gt1000` to Claude Desktop's settings file. It saves a copy of that
   file first, next to it, with `.before-gt1000` on the end of the name.

To update later, run the new version's `Install.command` the same way. Your backups are kept.

Up to v8 this program was called GT-1000 Connector and lived in a folder named
`GT1000-Connector`. Installing v9 or later moves that folder, backups included, to `GT1000-MCP`.

To remove it: open Claude Desktop > Settings > Developer > Edit Config, delete the `gt1000`
entry, and delete the `GT1000-MCP` folder (move the `data` folder somewhere first if you
want to keep your backups).

## What Claude can do with it

| Tool | What it does | Changes the GT? |
|---|---|---|
| `gt_status` | Finds the GT, reports the model and selected patch | No |
| `gt_hardware_check` | Asks your GT for every memory block the program uses and reports any that don't answer. Times a patch read and estimates backup time. Run it once after installing. | No |
| `gt_read_current_patch` | Reads the selected patch: name, level, BPM, key, every effect's on/off and type, assigns that are on, the chain. Or every setting in one block. | No |
| `gt_list_patches` | Lists patch names: user (U001-U250) or preset (P001-P250) | No |
| `gt_select_patch` | Switches to another patch | Switches patch (unsaved edits are lost, as on the GT) |
| `gt_set_parameter` | Changes one setting in the selected patch | Live edit, not saved |
| `gt_set_effect` | Turns one effect block or assign on or off | Live edit, not saved |
| `gt_set_assign` | Changes several settings of one assign in one step | Live edit, not saved |
| `gt_set_chain` | Reorders the effect chain | Live edit, not saved |
| `gt_backup_user_patches` | Copies all 250 user patches to this Mac | No |
| `gt_save_patch` | Saves the selected patch into a user slot | Yes, after you confirm |
| `gt_restore_patch` | Writes a patch from a backup into a user slot | Yes, after you confirm |
| `gt_compare_patches` | Lists every setting that differs between two patches (user slots, or the selected patch) | No |
| `gt_set_stored_parameter` | Changes one setting in one or more saved user patches (a range like U056-U250 or a list), without selecting them | Yes, after you confirm |
| `gt_read_system` | Reads the GT's system settings (common, control, MIDI, input/output, effects, pitch, input settings 1-10) | No |
| `gt_set_system` | Changes one system setting | Yes, right away, with no second step (system settings are stored by the GT itself) |

Blocks: common, master, comp, dist1, dist2, preamp1, preamp2, ns1, ns2, eq1-eq4, delay1-delay4,
master_delay, chorus, fx1-fx3 (fx4 on the full-size GT-1000), reverb, pedal_fx, mix_levels,
assign1-assign16, stompbox (which stompbox preset each block uses), led (switch LED colours; on the
GT-1000CORE NUM1 is the DOWN switch and NUM2 the UP switch).

Assigns: a target can be given by name ("DELAY 1: EFFECT LEVEL") or by BOSS's target number.
BOSS requires all of an assign's settings to be sent together, so every assign change sends the
whole assign in one message. TARGET MIN and TARGET MAX must be inside the range of the setting
being targeted, or the GT rejects the change.

Settings that exist only on the full-size GT-1000 (CTL6, CTL7, NUM3-5, BANK switches, EXP3) are
hidden when a GT-1000CORE is connected, and the other way round.

Not covered: BOSS's document lists four master delay settings (FILTER, TIMEx2, DELAY PHASE,
FBK PHASE) without saying where they are stored. They can't be read, edited, backed up or
saved by this program until `gt_hardware_check` on a real unit shows where they live.

## How edits and saving work

- An edit changes the patch you're playing right away. Every edit is read back from the GT to
  confirm it took. If the GT still shows the old value for a moment, the program waits and reads
  again (up to half a second) before calling it a failure.
- Edits are not saved. If you switch patches on the GT, they're gone, the same as turning a
  knob on the GT without pressing WRITE.
- Saving takes two steps. Step 1 copies the target slot's current contents to this Mac and
  reports what will be replaced. Step 2 writes the patch, then reads every block back and
  compares. Step 2 is refused if either patch changed after step 1.
- Restoring from a backup works the same two-step way as saving.
- Changing a saved patch (`gt_set_stored_parameter`) works the same two-step way. Step 1 copies
  the old value of that setting in every listed slot to this Mac (`before-edit-....json`) and
  reports how many slots have which value. Step 2 writes only that setting in each slot and reads
  it back. If any slot changed after step 1, nothing is written.
- If the patch is changed on the GT itself (by foot) after Claude last read or selected it, the
  next edit or save is refused and nothing is changed. Claude reads the patch again first.
- MIDI receive channel, OMNI and USB IN THRU can only be changed on the GT itself, because the
  program needs them to talk to the GT.
- Moving an expression pedal between step 1 and step 2 does not block a save. Any other change does.
- The chain is reordered as a whole. You give the full list of elements in the new order, and
  the GT itself rejects orders it doesn't allow.
- Edits are refused while BOSS TONE STUDIO for GT-1000 is open. Reading still works.
- If two copies of this program are running, they take turns: only one talks to the GT at a time.

## Where your backups are

`GT1000-MCP` > `data` > `backups` in your home folder.

- A full backup is a folder named by date and time with one file per user patch.
- Each save or restore also leaves a file named `before-save-U005-(date)-(time).json` (or
  `before-restore-...`) holding what was in the slot before.
- Only your Mac user account can open the data folder.
- To put a patch back, ask Claude to restore it and give the backup's name.

## If something doesn't work

- **"The GT-1000 isn't showing up"**: check the USB cable and that the GT is on. If
  BOSS TONE STUDIO can't see it either, install the GT-1000 driver from BOSS's support page.
- **"It didn't answer"**: turn the GT off and on, wait for it to finish starting, ask again.
- **Claude doesn't list the tools**: quit Claude Desktop with Command-Q (closing the window
  isn't enough) and reopen it.
- **"USB IN THRU setting is USB OUT"**: on the GT press MENU > MIDI > MIDI SETTING and set
  USB IN THRU to OFF. With it on, the GT sends back everything it receives over USB, and the
  program can't tell its own messages from the GT's answers, so it refuses to make changes.
- **"BOSS TONE STUDIO is open"**: close it, then ask again.
- **"Another copy is using the GT"**: wait a few seconds and ask again.
- **Only one computer at a time**: the GT has one USB port. While it's plugged into this Mac,
  nothing else (for example a controller screen on another computer) can talk to it over USB.
- **Preset names don't list**: some units only give the preset name list in "editor mode". The
  program switches that on briefly and off again. If the GT still doesn't answer, preset names
  aren't available over USB on that unit.
- There is a log at `GT1000-MCP` > `data` > `logs` > `gt1000-mcp.log`.

## How it was tested

See `AUDIT.md`. In short:

- Every build runs the full test suite (194 tests) on Python 3.11, 3.12 and 3.13. The tests run
  against a simulated GT that follows BOSS's MIDI document, and the macOS MIDI calls run against
  a stand-in library that behaves like Apple's.
- v11 is the result of a security audit of all the code: every way data gets in (Claude's
  requests, files in the data folder, Claude Desktop's settings file, data coming from the GT)
  was attacked, and each problem found was fixed and given a test. The list is in `AUDIT.md`.
- Since v6 it has also been used on a real GT-1000CORE from an Apple-silicon Mac: status, the
  hardware check, reading patches and patch names, backups of all 250 user patches, changing
  settings, selecting patches, saving to user slots, and a power cycle afterwards. Each problem
  found there was fixed and the simulated GT was changed to behave the same way, so the tests
  catch it from then on.
- Also used on the real GT-1000CORE: restoring from a backup (239 patches), comparing patches,
  and step 1 of changing a saved patch (reading and backing up the old values).
- Not yet tried on real hardware: the full-size GT-1000 and GT-1000L, changing the effect chain,
  assigns, step 2 of changing a saved patch (the write), and reading or changing system settings.

Run `gt_hardware_check` first on your own unit; it changes nothing.

## Known limits

- `gt_set_system` changes a system setting in one step, with no confirm code and no backup file.
  Its reply shows the old value, which is the only record of it.
- An unfinished backup can be continued for 2 hours. After that, start a new one.
- The confirm codes stop accidents (a save nobody asked for, a slot that changed in between).
  They are not a password: anything that can make Claude call these tools can also ask for a code.
- The patch-change check only covers changes made after Claude's last read. A patch change by
  foot in the same instant as an edit can't be detected.
- Stompbox presets 2 and 3 (BOSS tables PatchStompBox2/3) are not included: BOSS's document gives
  sizes that don't add up for them.
- Master delay TIME: BOSS's document lists values up to 4018, but a real unit stores the note
  values at 2001-2018. Only 1-2000ms and the note values are offered.
- Four master delay settings (FILTER, TIMEx2, DELAY PHASE, FBK PHASE) have no address in BOSS's
  document and can't be changed.

The program lives in `GT1000-MCP` in your home folder after installing (not in the folder
you unzipped). The unzipped folder can be deleted afterwards.

## Sources

- BOSS "GT-1000 / GT-1000CORE MIDI Implementation" for GT-1000 ver.4.02 / GT-1000CORE ver.2.02:
  the message format, address map, every parameter table in `specs/`, the chain element list and
  the assign target list. The tables are generated from the document's text by
  `tools/pdf_to_tbl.py`, and the build refuses any table whose rows don't add up to the
  "Total Size" BOSS prints for it. The document itself is BOSS's and is not included.
- The pygt1000 project (MIT license, see `LICENSES/`): captured message examples used in the
  tests, and the address of the patch name list.

If your GT has older firmware than the document covers, newer types in the lists (for example
the newest preamp types) may be refused by the GT. The program reports that when it happens.

## License

MIT. See `LICENSE`.

The tables in `specs/` are data taken from BOSS's published GT-1000 / GT-1000CORE MIDI
Implementation document. See `LICENSES/` for third-party notices.
