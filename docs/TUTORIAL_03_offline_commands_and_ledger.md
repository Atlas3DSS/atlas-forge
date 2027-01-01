# Tutorial 3: offline commands and the Verified Ledger

This tutorial uses typed commands that run inside Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), and writes a checkpoint to the Verified Ledger. Every step works with no model server and no network.

Function and class names in brackets are in `scripts/startup/atlas_omni/`, in `__init__.py` unless another file is named. The full command table is in [ZERO_CHROME.md](ZERO_CHROME.md#typed-commands).

## How a typed command works

Press `Space`, type the text, press `Enter`. If the text matches a command, the command runs and the bar shows its result for 2.6 seconds: a filled square, a two-digit number and a text of at most 72 characters. The number is the count of checkpoints in the ledger. A refused command shows its reason in the error colour until you press `Space` again. The Verified Ledger strip is the record of what was written.

## Steps

1. **Start with a saved file.** Start the program. Switch to Power User Mode with `Ctrl+F10`, save the default scene as a `.blend` file in a folder of your choice with Blender's File menu, and switch back with `Ctrl+F10`. Result: the ledger for this file will be kept in a folder named `.atlas_ledger` next to it, unless the environment variable `ATLAS_LEDGER_DIR` names another folder. For an unsaved file the ledger is in Blender's temporary folder, which Blender removes when it closes (`_project_ledger_dir`).

2. **Press `L`.** Result: the strip shows `VERIFIED LEDGER` and `no checkpoints yet`.

3. **Press `Space`, type `/audit`, press `Enter`.** Result: the default cube, which is the active object, is audited. The receipt reads `00` and a text that starts `Audit Cube: manifold=True watertight=True`. The strip still shows `no checkpoints yet`, because an audit writes no checkpoint. The full report is stored on the cube as the custom property `atlas_last_audit_json`. It holds, among other values, `manifold`, `watertight`, `floating_island_count`, `min_wall_mm`, `volume_cm3` and `score` (`ATLAS_OT_audit_mesh`; `audit_bmesh_object` in `geometry_audit.py`).

4. **Press `Space`, type `/repair`, press `Enter`.** Result: the mesh is repaired (duplicate vertices merged, loose vertices removed, holes filled, normals recalculated), audited again, and offered to the ledger. `/repair` applies no wall floor. The cube is closed and manifold, so the checkpoint is accepted. The strip now shows a filled square, `01` and `repair Cube`, with a line under it marking the head. The receipt in the bar reads `01 Repaired Cube (chk-…)` (`ATLAS_OT_repair_mesh`; `repair_bmesh_object` in `geometry_audit.py`; `propose_and_commit_monotonic` in `verified_ledger.py`).

5. **Repeat step 4.** Result: a second checkpoint, `02 repair Cube`, is appended and becomes the head. The first one stays. Checkpoints are never removed or changed (`append_checkpoint` in `verified_ledger.py`).

6. **Type `/rollback`.** Result: the cube's mesh is restored from the copy stored with checkpoint `01`, and the head line in the strip moves back to `01`. The bar shows a text that starts `restored 'Cube' to chk-…`. Checkpoint `02` stays in the record. `/rollback 2` moves the head forward again (`ATLAS_OT_ledger_rollback`). A restore rebuilds the mesh from stored vertices, faces, material slots, smooth flags, UV maps and vertex groups; seams, sharp edges, custom normals and colour attributes are dropped. The full list is in [ZERO_CHROME.md](ZERO_CHROME.md#going-back).

7. **Look at the files.** In a file manager or terminal, open the folder `.atlas_ledger` next to your `.blend` file. Result: it holds `ledger.sqlite`, `ledger.jsonl` with one line per checkpoint, `head.json`, and a `snapshots/` folder with one sub-folder per checkpoint that contains `geometry_audit.json` and `mesh_snapshot.json.gz` (`AtlasVerifiedLedger` in `verified_ledger.py`).

8. **Check the chain.** Switch to Power User Mode with `Ctrl+F10`, open Blender's Scripting workspace, and run this in the Python console:
   ```python
   import bpy
   from pathlib import Path
   from atlas_omni.verified_ledger import AtlasVerifiedLedger
   with AtlasVerifiedLedger(Path(bpy.data.filepath).parent / ".atlas_ledger") as led:
       print(led.verify_chain())
   ```
   Result: `(True, [])`. Each checkpoint stores the hash of the one before it and of its own content. `verify_chain()` recomputes every hash and compares the database with `ledger.jsonl`. If a line in `ledger.jsonl` or a row in the database is altered, the result is `False` with a list of the differences.

9. **Read the audit report.** Still in Power User Mode, select the cube and open the Custom Properties panel of the Object properties. Result: `atlas_last_audit_json` holds the report from the last audit or repair. Switch back with `Ctrl+F10`.

10. **Free Camera by command.** In Creative Mode, enter these one at a time:

    | Type | Receipt text |
    |---|---|
    | `/freecam on` | `free camera on (trackball + depth pivot)` |
    | `/level` | `Leveled horizon (right_z=…, up_z=…)` |
    | `/freecam off` | `free camera off (restored blender defaults)` |

    Result: the first switches Blender's orbit method to Trackball, the second removes roll from the view, the third restores the previous orbit settings.

11. **A free-form sentence, offline.** Press `Space`, type `add a second cube` and press `Enter`. Result with no model server: `Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)`. Result with a model server: a receipt with the first 80 characters of the reply, and no change to the scene. In both cases the offline way to change the scene is Power User Mode (`Ctrl+F10`) or one of the typed commands.

## Commands left out of this tutorial

- **`/hero`** resets Blender to an empty factory scene and builds a demonstration scene. It discards the open scene without a question (`build_atlas_hero_scene` in `hero_scene.py`). Save first if you try it.
- **Brush commands** (`/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag`, `/alpha`, `/trellis`) change the active mesh. They have their own page: the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md).
- **`/fork`, `/keep`, `/blend` and `/discard`** make, accept and remove brush candidates. The Omni-Brush tutorial, step 5, uses them.

## If something differs

- **The bar shows `Select a mesh object to repair`.** No mesh was the active object. Nothing was written.
- **The strip is empty after you save the file under a new name or folder.** The strip reads the `.atlas_ledger` folder next to the file's current location.
- **The bar shows `Repair rolled back (…)` and a checkpoint has an outline square.** The repair was recorded as failed: the mesh was not closed and manifold after repair, had separate floating parts, or scored lower than the current head. The mesh is put back, with the same loss of seams, sharp edges, custom normals and colour attributes as a restore, and the head stays on the last verified checkpoint (`ATLAS_OT_repair_mesh`).

## How these steps were checked

The commands of steps 3 to 6, 10 and 11 (with no server), and `verify_chain()`, were run by passing the lines to the command function in background mode, with the program from the release bundle; the receipt texts, strip entries and ledger files quoted come from that run, in which `ATLAS_LEDGER_DIR` named the ledger folder. A failed repair that puts the mesh back is one check of [evidence/omni_input_typed_e2e_report.json](evidence/omni_input_typed_e2e_report.json). An audit of a cube, one ledger commit and `verify_chain()` are also part of the bundle's self-check `atlas-forge-verify`, which passed when the installer was run from the release bundle. The ledger store's append, head and chain functions are covered by the unit tests in `tests/test_atlas_blender.py`, which pass. Nothing was typed into the bar or the Python console of a window: the key presses, steps 1, 2 and 9, and the strip as drawn were read from code. Step 11 with a running model server was not exercised.
