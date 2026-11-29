# Tutorial 3: offline commands and the Verified Ledger

This tutorial uses typed commands that run inside Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), and writes a checkpoint to the Verified Ledger. Every step works with no model server and no network.

Citations are `file:line` in `scripts/startup/atlas_omni/`. The full command table is in [ZERO_CHROME.md](ZERO_CHROME.md#typed-commands).

## How a typed command works

Press `Space`, type the text, press `Enter`. If the text matches a command, the command runs and the bar shows a receipt for 2.6 seconds: a filled square, a two-digit number and a fixed text. The receipt only says that the text was recognised. The Verified Ledger strip is the record of what was written.

## Steps

1. **Start with a saved file.** Start the program. Switch to Power User Mode with `Ctrl+F10`, save the default scene as a `.blend` file in a folder of your choice with Blender's File menu, and switch back with `Ctrl+F10`. Result: the ledger for this file will be kept in a folder named `.atlas_ledger` next to it. For an unsaved file the ledger is in Blender's temporary folder (`__init__.py:167-171`).

2. **Press `L`.** Result: the strip shows `VERIFIED LEDGER` and `no checkpoints yet` (`__init__.py:496-507`).

3. **Press `Space`, type `/audit`, press `Enter`.** Result: the default cube, which is the active object, is audited. The receipt reads `01 audited active mesh`. The strip still shows `no checkpoints yet`, because an audit writes no checkpoint. The full report is stored on the cube as the custom property `atlas_last_audit_json`. It holds, among other values, `manifold`, `watertight`, `floating_island_count`, `min_wall_mm`, `volume_cm3` and `score` (`__init__.py:248-250`, `__init__.py:911-931`, `geometry_audit.py:222-254`).

4. **Press `Space`, type `/repair`, press `Enter`.** Result: the mesh is repaired (duplicate vertices merged, loose vertices removed, holes filled, normals recalculated), audited again, and offered to the ledger. The cube is closed and manifold, so the checkpoint is accepted. The strip now shows a filled square, `01` and `repair Cube`, with a line under it marking the head (`__init__.py:251-253`, `__init__.py:934-960`, `geometry_audit.py:261-284`, `verified_ledger.py:278-340`).

   The receipt in the bar reads `02 repaired mesh`. Its number is the count of checkpoints plus one, so it is one higher than the checkpoint just written (`__init__.py:319`).

5. **Repeat step 4.** Result: a second checkpoint, `02 repair Cube`, is appended and becomes the head. The first one stays. Checkpoints are never removed or changed (`verified_ledger.py:162-253`).

6. **Look at the files.** In a file manager or terminal, open the folder `.atlas_ledger` next to your `.blend` file. Result: it holds `ledger.sqlite`, `ledger.jsonl` with one line per checkpoint, `head.json`, and a `snapshots/` folder with one sub-folder per checkpoint that contains `geometry_audit.json` (`verified_ledger.py:64-74`, `verified_ledger.py:248-252`).

7. **Check the chain.** Switch to Power User Mode with `Ctrl+F10`, open Blender's Scripting workspace, and run this in the Python console:
   ```python
   import bpy
   from pathlib import Path
   from atlas_omni.verified_ledger import AtlasVerifiedLedger
   with AtlasVerifiedLedger(Path(bpy.data.filepath).parent / ".atlas_ledger") as led:
       print(led.verify_chain())
   ```
   Result: `(True, [])`. Each checkpoint stores the hash of the one before it and of its own content. `verify_chain()` recomputes every hash and compares the database with `ledger.jsonl` (`verified_ledger.py:342-367`). If a line in `ledger.jsonl` or a row in the database is altered, the result is `False` with a list of the differences.

8. **Read the audit report.** Still in Power User Mode, select the cube and open the Custom Properties panel of the Object properties. Result: `atlas_last_audit_json` holds the report from the last audit or repair. Switch back with `Ctrl+F10`.

9. **Free Camera by command.** In Creative Mode, enter these one at a time:

   | Type | Receipt text |
   |---|---|
   | `/freecam on` | `free camera on (trackball + depth pivot)` |
   | `/level` | `leveled horizon upright` |
   | `/freecam off` | `free camera off (restored blender defaults)` |

   Result: the first switches Blender's orbit method to Trackball, the second removes roll from the view, the third restores the previous orbit settings (`__init__.py:264-272`).

10. **A free-form sentence, offline.** Press `Space`, type `add a second cube` and press `Enter`. Result with no model server: `Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)`. Result with a model server: a receipt with the first 80 characters of the reply, and no change to the scene. In both cases the offline way to change the scene is Power User Mode (`Ctrl+F10`) or one of the typed commands (`__init__.py:327-358`).

## Commands left out of this tutorial

- **`/hero`** resets Blender to an empty factory scene and builds a demonstration scene. It discards the open scene without a question (`hero_scene.py:351`). Save first if you try it.
- **Brush commands** (`/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag`, `/alpha`) change the active mesh. They have their own page: the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md).
- **`/keep` and `/discard`** act on a pending brush proposal.

## If something differs

- **The strip shows `no checkpoints yet` after `/repair`.** Check that an object of type mesh is active. With no active mesh the command does nothing and the receipt still appears.
- **The strip is empty after you save the file under a new name or folder.** The strip reads the `.atlas_ledger` folder next to the file's current location (`__init__.py:167-171`).
- **A checkpoint shows an outline square.** The repair was recorded as failed: the mesh was not closed and manifold after repair, had separate floating parts, or scored lower than the current head. The head stays on the last verified checkpoint (`verified_ledger.py:293-327`).

## How these steps were checked

The receipt texts of step 9, and Free Camera on, off and Level Horizon, were exercised in background mode by passing the command texts to the command function. An audit of a cube, one ledger commit and `verify_chain()` are part of the bundle's self-check `atlas-forge-verify`, which the release verification report records as passing; that report is not in this repository. The ledger store's append, head and chain functions are covered by the unit tests in `tests/test_atlas_blender.py`, which passed when run for this page. Steps 1 to 8 and 10 as typed in a window, and the strip with checkpoints in it, were read from code at the lines cited and not exercised.
