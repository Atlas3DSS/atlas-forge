# Zero-chrome in Atlas Forge: the two modes as built

Atlas Forge is a fork of Blender 5.2.5 LTS and is not an official Blender Foundation release.

What a typed request makes is ordinary Blender data in the open scene. `Ctrl+F10` opens the full Blender interface on that same scene, so you can change the result by hand, and `Ctrl+F10` takes you back.

| Creative Mode | The same scene after `Ctrl+F10` |
|---|---|
| ![Creative Mode at rest](screenshots/blender_creative_mode.png) | ![Power User Mode](screenshots/blender_power_user_mode.png) |

*A demonstration scene built by the capture tool, in both modes. On the right are Blender's top bar, 3D viewport, Outliner, Properties editor, Timeline and status bar, with the fork's `just create` button in the top bar and its `Free Cam` control in the viewport header.*

The switch is a change of layout and viewport display. It does not change objects or meshes. The brush and repair commands change meshes and add mesh objects, and `/hero` builds a demonstration scene. Each brush or repair result is checked and written to the Verified Ledger, and the mesh is put back if a check fails. `/rollback` restores a mesh from a checkpoint, within the limits listed under [Going back](#going-back). No operator of the fork declares an undo step (there is no `bl_options` in `__init__.py`), so do not count on Blender's undo to reverse a command.

The rest of this page describes what the code does. Where the token file specifies something the code does not do, the page says so.

References name a file and a function or class. Where no file is named, it is `__init__.py` in `scripts/startup/atlas_omni/`; other module names are files in that folder.

## The two modes

**Creative Mode** is the zero-chrome mode. One 3D viewport fills the window and the Omni Input bar is drawn over it.

**Power User Mode** is the complete Blender 5.2.5 LTS interface with the Atlas Dark theme. It is the mode for direct human authorship.

The switch is one operator, `atlas.mode_toggle` (class `ATLAS_OT_mode_toggle`):

- **Entering Creative Mode.** The operator picks the largest 3D viewport in the window and makes it full screen with Blender's `screen.screen_full_area(use_hide_panels=True)`. It saves three values and then changes them: overlays off, gizmos off, camera frame border off. If the scene has a camera it switches the viewport to camera view.
- **Leaving Creative Mode.** The same Blender call restores the previous layout. The operator restores the three saved values.
- **Both directions.** The ledger strip and the reveal pills are switched off and the bar returns to its idle state.
- **A window with no 3D viewport.** The operator reports `Creative Mode requires a 3D viewport in this window` and does nothing.

Two things are not restored on leaving Creative Mode. The viewport stays in camera view. The opacity of the camera frame border is set to 0 on entry and is not set back, so the border stays invisible until you raise the camera's passepartout opacity.

## Keys

These are the keys the fork registers (`register` and `_ensure_free_camera_hotkeys`). The mode key and the two Free Camera keys are in Blender's `Window` keymap. `Space` is placed at the head of the `Frames` keymap, and `D` and `L` at the head of the `3D View` keymap, so that they are found before upstream bindings of the same keys.

| Key | What it does | Active in | Operator class |
|---|---|---|---|
| `Ctrl+F10` | Switches between Creative Mode and Power User Mode. The key is read from `keybinds.mode_toggle` in the token file. | Both modes | `ATLAS_OT_mode_toggle` |
| `Space` | Gives the Omni Input bar keyboard focus | Creative Mode only | `ATLAS_OT_omni_focus` |
| `D` | Starts a sketch stroke; drag with the left mouse button | Creative Mode only | `ATLAS_OT_omni_sketch` |
| `L` | Shows or hides the Verified Ledger strip | Creative Mode only | `ATLAS_OT_toggle_ledger` |
| `Ctrl+Shift+F10` | Switches the optional Free Camera on or off | Both modes | `ATLAS_OT_free_camera_toggle` |
| `Ctrl+Alt+H` | Level Horizon: removes roll from the view and keeps its direction | Both modes | `ATLAS_OT_level_horizon` |

In Power User Mode the operators behind `Space`, `D` and `L` decline (their `poll` methods), and the key is left to Blender.

These keys were sent as X11 key events to a window under a virtual display by `tests/test_x11_space_keymap.py`. Its recorded output is described under [Evidence](#docsevidencex11_space_keymap_reportjson).

If the mode key in the token file is not a key name Blender accepts, the code falls back to `Ctrl+F10`.

### Keys while the bar has focus

While the bar has focus it receives every key and mouse event (`ATLAS_OT_omni_focus.modal`). `Ctrl+F10`, `L` and `D` do not act until you leave the bar.

| Key | What it does |
|---|---|
| Printable characters | Added to the draft |
| `Enter` or numpad `Enter` | Submits the draft |
| `Shift+Enter` | Adds a line break to the draft; the bar stays one line high |
| `Backspace` | Removes the last character |
| `Ctrl+V` | Appends clipboard text |
| `Esc` or right mouse button | Leaves the bar; the draft text stays in it |
| Left click outside the bar | Leaves the bar |
| Left click on the microphone glyph | Switches the label `listening...` on or off; captures no audio |

### Keys during a sketch

After `D`, pressing the left mouse button starts a stroke, moving the mouse extends it, and releasing the button ends it (`ATLAS_OT_omni_sketch.modal`). Releasing `D` or `Esc` also ends it. Each press of `D` gives one stroke.

The stroke aims the next brush or fork command; see [Where a brush command acts](#where-a-brush-command-acts).

### Mouse bindings of the optional Free Camera

When Meshmixer mouse bindings are switched on, six bindings are added to Blender's `3D View` keymap and removed again when they are switched off (`MESHMIXER_BINDING_SPECS` and `install_meshmixer_keymaps` in `free_camera.py`): right mouse orbits, middle mouse pans, `Shift` + right mouse pans, `Ctrl` + middle mouse zooms, and the wheel zooms in and out.

## Typed commands

Press `Space`, type the text, press `Enter`. The text is trimmed, lower-cased and matched in `_execute_local_prompt`. Every command in this table runs inside Blender and needs no server and no GPU, except `/trellis` in the brush row. Where the "Ledger" column says none, nothing is written.

| Text | What it does | Ledger | Result text; failures |
|---|---|---|---|
| `/power`, `/all tools`, `all tools`, `power user`, `show all tools` | Switches to Power User Mode | none | No result is seen, because the bar is not drawn in Power User Mode. No 3D viewport: `Creative Mode requires a 3D viewport in this window`. |
| `/history`, `show my history`, `history`, `ledger` | Shows or hides the ledger strip | none | `toggled verified ledger` |
| `/audit`, `audit`, `check mesh` | Audits the active mesh and stores the report in the object property `atlas_last_audit_json` | none | `Audit <object>: manifold=… watertight=… islands=… min_wall_mm=… score=…`. No active mesh: `Select a mesh object to audit`. |
| `/repair`, `repair`, `fix mesh`, `make manifold` | Merges duplicate vertices, removes loose vertices, fills holes and recalculates normals on the active mesh, then audits it. No wall floor is applied. | One checkpoint `repair <object>`: verified, with a mesh copy, or failed | `Repaired <object> (<checkpoint id>)`. If the result is not manifold, not watertight, has floating parts, or scores lower than a verified head, the mesh is put back: `Repair rolled back (<checkpoint id>: <reason>)`. No active mesh: `Select a mesh object to repair`. |
| `/rollback`, `/rollback <number>`, `/rollback <checkpoint id or unique start of one>` | Restores the active mesh from a checkpoint's mesh copy and removes fork previews. With no argument: the newest verified checkpoint before the head that has a mesh copy. Seams, sharp edges, custom normals and colour attributes are not restored; see [Going back](#going-back). | No new checkpoint. The head moves to the target. | `restored '<object>' to <checkpoint id> (seq <number>, …)`. Failures: `Select a mesh object for /rollback`; `No restorable verified checkpoint found for …`; `Checkpoint <id> has no stored mesh_snapshot.json.gz`; `Checkpoint <id> belongs to object '<name>', not active object '<name>'`; `Rollback verification failed: …`. |
| `/fork`, `/fork <prompt>` | Adds three preview objects, `<object>_Fork_A`, `_B` and `_C`, beside the active mesh along +X. Each is a copy with one candidate applied. The mesh itself is unchanged. Bare `/fork` uses the prompt `make it feel ornate yet battle worn`. Earlier previews are removed first. | none. Candidate B writes its height image in `alphas/`. | `forked candidates A/B/C (<aim>); use /keep A\|B\|C, /blend, or /discard`, naming the candidates that applied. If two or more did not: `fork aborted (<aim>): candidates … affected 0 vertices or failed wall guard …`, and the previews are removed. No active mesh: `Select a mesh object for /fork`. |
| `/keep`, `/keep A`, `/keep B`, `/keep C`, `keep` | After `/fork`: applies that candidate (A if none is named) to the mesh and removes the previews. With no fork: marks the last brush result as kept, so `/discard` no longer reverses it. | After `/fork`: one checkpoint `fork keep <letter> (<prompt>)`: verified, with a mesh copy, or failed with the mesh put back. With no fork: none. | `kept fork candidate <letter>`; `fork <letter> failed verification (<reason>)`; `kept proposal`. Another letter: `Invalid /keep slot '<letter>' (expected A, B, or C)`. |
| `/blend`, `/blend <prompt>` | Needs a fork on the active mesh: applies candidate A and then candidate B to it, one after the other, and removes the previews. With a prompt and no fork it runs `/fork <prompt>` first. With a fork the prompt is ignored. | One checkpoint `fork blend A+B (<prompt>)`: verified, with a mesh copy, or failed with the mesh put back | `blended fork A+B (sequential_A_then_B_patch_application; verified)`; `blend A+B rolled back (<reason>)`; `No active fork to blend — run /fork <prompt> first or pass /blend <prompt>`; `Select a mesh object for /blend`. |
| `/discard`, `discard` | After `/fork`: removes the previews. Otherwise, if the active mesh's last brush result has not been kept: restores the mesh as a bare `/rollback` does, with the same limits. | After `/fork`: one checkpoint `fork discard (<prompt>)`, verified, with no mesh copy; the head does not move. Otherwise no new checkpoint; the head moves. | `discarded fork candidates (original mesh untouched)`; `discarded proposal (restored …)`; `Nothing proposing to discard — use /rollback <checkpoint_id> to revert kept work`; `discard rollback failed: <reason>`. |
| `/freecam`, `free camera`, `free cam`, `meshmixer camera`, `toggle free camera` | Switches Free Camera on or off | none | `free camera on` or `free camera off` |
| `/freecam on`, `free camera on`, `enable free camera` | Free Camera on | none | `free camera on (trackball + depth pivot)` |
| `/freecam off`, `free camera off`, `disable free camera`, `turntable camera` | Free Camera off | none | `free camera off (restored blender defaults)` |
| `/level`, `/horizon`, `level horizon`, `snap upright`, `level camera` | Level Horizon | none | `Leveled horizon (right_z=…, up_z=…)`. No 3D viewport: a message from `level_view3d_horizon`. |
| `/meshmixer-mouse`, `meshmixer mouse`, `toggle meshmixer mouse` | Switches the Meshmixer mouse bindings; switching them on also switches Free Camera on | none | `meshmixer mouse on` or `meshmixer mouse off` |
| `/meshmixer-mouse on`, `meshmixer mouse on`; `/meshmixer-mouse off`, `meshmixer mouse off` | Bindings on or off | none | `meshmixer mouse on (RMB orbit / MMB pan)` or `meshmixer mouse off (blender keymap restored)` |
| `/hero`, `reset hero`, `load hero` | Resets Blender to an empty factory scene and builds a demonstration scene. The open scene is discarded without a question. | none | `loaded hero scene` |
| `/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag`, `/alpha` or `/trellis`, alone or followed by a space and more text | Passes the whole text to the brush compiler and runs the result on the active mesh | See the tutorial | See the tutorial. No active mesh: `Select a mesh object for Omni-Brush`. |
| Text that contains `bright` or `glow` | Only if the demonstration scene's glow material exists: multiplies its emission strength by 1.5, up to 40 | none | `boosted core glow` |
| Text that contains `spin` or `rotate` | Only if the demonstration scene's three rings exist: turns each by 24 degrees | none | `rotated armillary rings` |

The Free Camera and Meshmixer commands also write the Free Camera settings file. Wherever this table or the tutorial says a mesh is put back, it is rebuilt from a stored copy with the limits listed under [Going back](#going-back).

Brush commands. Every form of each brush command, its checkpoint label, its failure messages and its checks are in the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md). `/trellis` is the one command that needs another program, a TRELLIS worker, and it completes only in the worker's dry-run setup; the tutorial describes the failure outside it. `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag`, `/alpha` and `/trellis` always run their own operation. After `/brush`, the compiler chooses the operation from words anywhere in the line (`compile_omni_brush_prompt` in `omni_brush.py`), so `/brush pit` runs the scar heal and `/brush trellis` the TRELLIS weld; a line with none of its words runs a generic carve.

### Where a brush command acts

`_resolve_omni_target` chooses the aim point for the brush commands and `/fork`:

1. **The last `D` stroke.** Its points are cast from the largest 3D viewport onto the active mesh. The points that hit become the stroke path and the middle hit is the aim point. The result text then contains `d_sketch_raycast`.
2. **Blender's 3D cursor**, when there is no stroke or the stroke misses the mesh. The result text contains `3d_cursor`. In a new scene the cursor is at the world origin. It is not drawn in Creative Mode, because overlays are off.

All strokes are removed when such a command runs, including commands that are not aimed, such as `/hollow` and `/diag`.

### Free-form prompts

Any other text is treated as a free-form prompt (`_submit_omni_prompt`). It needs the model server.

- The bar shows `working:` and the text. A background thread asks the model server for its health with a 1.5 second timeout.
- **No server:** the bar shows `Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)` in the error colour until the bar is focused again. The scene is unchanged.
- **Server running:** the text is sent as a chat request with a 20 second timeout. The first 80 characters of the reply are shown as a receipt. The reply is not executed and the scene is unchanged.

The server address is `http://127.0.0.1:8003` unless `ATLAS_INGINE_URL` is set (`DEFAULT_ENDPOINT` and `AtlasIngineClient` in `ipc_client.py`).

## The receipt line

After a handled command the bar shows its result (`_submit_omni_prompt`, `_draw_hud`).

- **Success:** for 2.6 seconds, a filled square, a two-digit number and the result text, cut to 72 characters.
- **Failure:** the reason, cut to 72 characters, in the error colour. It stays until the bar is focused again.
- The number is the count of ledger checkpoints. After a first `/repair` the strip and the receipt both show `01`. A model server's reply is shown with the count plus one.
- A receipt is not a ledger entry. The strip shows what was recorded.

## What is drawn at rest

In Creative Mode at rest `_draw_hud` draws three things, all part of the Omni Input bar:

- the bar: a rounded rectangle at the bottom centre with a one-pixel border, containing the placeholder text `say it, type it, sketch it, or drop a reference`;
- a soft shadow around the bar;
- a microphone glyph at the right end of the bar.

Nothing is drawn in Power User Mode or in background mode.

The bar's size comes from `layout.omni_input` in the token file: 52 units high, between 420 and 760 wide, 32 above the bottom edge, all multiplied by Blender's interface scale.

## What is revealed on demand, and how

| Element | How it is shown |
|---|---|
| Focused bar: brighter border, blinking cursor, your text | `Space` |
| Verified Ledger strip along the bottom edge; the bar moves up by the strip's height | `L`, or the typed command `/history` |
| Sketch strokes in the accent colour | `D` and a drag; removed by the next brush or fork command |
| Receipt line, error line | After a handled command |
| `working:` line | During a free-form prompt |
| `listening...` label and listening colour | Left click on the microphone glyph while the bar has focus |
| Pills at the top right: `all tools`, `free cam: on` or `off`, and `level horizon` when Free Camera is on | No key or command. `_draw_hud` draws them when the property `atlas_reveal_toggle` is on, and nothing in the fork switches it on. |

![The bar with keyboard focus](screenshots/blender_creative_prompt_active.png)

*The bar with keyboard focus. The capture tool set the focus state and the text directly.*

![The ledger strip and the pills](screenshots/blender_creative_revealed.png)

*The ledger strip with an empty ledger, the bar raised above it, and two pills at the top right. The capture tool set both properties directly. The pills cannot be reached from the keyboard in this build.*

The strip shows the last 8 checkpoints (`_ledger_checkpoints_for_hud`). A filled square is a verified checkpoint and an outline square any other state. It does not respond to the mouse.

In Power User Mode the fork adds:

- the `just create` button in Blender's top bar, which runs the mode switch (`_draw_topbar_just_create`);
- a `Free Cam` toggle, a `Level` button when Free Camera is on, and a popover in the 3D viewport header (`_draw_view3d_header_free_camera`, `ATLAS_PT_free_camera_popover`);
- a Free Camera box in Preferences, Navigation (`_draw_userpref_free_camera`);
- its own drawing of the application menu at the left of the top bar, labelled `Atlas Forge`, without the upstream logo (`_draw_atlas_editor_menus`).

## Going back

`/rollback`, and `/discard` with no fork, call `restore_mesh_from_checkpoint` in `omni_brush.py`.

- **Brought back:** vertices, faces, material slots (by material name), each face's material and smooth flag, UV maps, vertex groups with their weights, and the object's world matrix (`_snapshot_mesh` and `_restore_mesh` in `omni_brush.py`). The geometry hash of the restored mesh must equal the checkpoint's, or the command fails.
- **Not brought back:** seams, sharp edges, custom normals and colour attributes are dropped from the mesh, and shape keys are not stored. Modifiers, custom properties and other objects are left as they are; the two halves made by `/cut` stay in the scene.
- **Put-backs lose the same data.** A command that fails a check, and a sculpt, stamp or alpha command refused for changing nothing, rebuilds the mesh from the same kind of copy. On a mesh with seams, sharp edges, custom normals or colour attributes, a refused command therefore still changes the mesh.
- **One object only.** A checkpoint is restored only into the object it was taken from, matched by name. The ledger is one per file, not one per object, so a bare `/rollback` can pick a checkpoint of another object and be refused. Name the checkpoint by number in that case.
- **Which checkpoints hold a mesh copy:** `baseline`, verified brush results, verified `fork keep` and `fork blend` results, and verified `/repair` results. `/cut` checkpoints, `fork discard` checkpoints, failed checkpoints and `/trellis` attempt checkpoints do not.
- **The baseline.** The state of a mesh before a brush command is stored only once per ledger: by the first accepted brush, keep or blend result written to an empty ledger (`_commit_surgery_ledger`). A second object in the same file has no baseline, so its first brush result cannot be reversed from the ledger. Neither can the first result in a ledger that already holds another entry, such as a `/repair`, a `/cut` or a failed `/trellis` attempt.
- **`/discard` with no fork** acts only while the active mesh's last brush result is pending, that is, before `/keep` and before another restore.
- **The record is kept.** No checkpoint is removed. The head marker moves, and the next checkpoint written stores the id it was restored from.

## What opens by default

At startup with a window, `register` sets a timer that runs `_deferred_gui_bootstrap` once, 0.25 seconds later. It:

1. switches off Blender's splash screen preference;
2. applies the Atlas Dark theme from `scripts/presets/interface_theme/Atlas_Dark.xml` (`apply_atlas_theme`);
3. reads the start mode from the environment variable `ATLAS_START_MODE`, or else from `modes.default` in the token file, which is `creative`;
4. enters Creative Mode if the start mode is `creative`.

In background mode (`--background`) nothing is drawn and the timer is not registered.

The scene that opens is Blender's. The fork does not change Blender's startup file. The token file states under `first_view.status` that no opening scene has been made.

### Environment variables

| Variable | Effect | Read in |
|---|---|---|
| `ATLAS_START_MODE` | Start mode. Any value other than `creative` starts in Power User Mode with the theme. | `_deferred_gui_bootstrap` |
| `ATLAS_NO_AUTO_CREATIVE` | `1` skips the start-up timer: no theme, no splash change, no mode switch. | `register` |
| `ATLAS_INGINE_URL` | Address of the model server | `AtlasIngineClient` in `ipc_client.py` |
| `ATLAS_LEDGER_DIR` | Ledger folder, in place of the folder next to the `.blend` file | `_project_ledger_dir` |
| `ATLAS_NAV_PREFS_PATH` | Path of the Free Camera settings file | `resolve_navigation_prefs_path` in `free_camera.py` |
| `ATLAS_TRELLIS_DISCOVERY` | Path of a JSON file with the `host`, `port` and `token` of a TRELLIS worker. Without it, `/trellis` sends its request to the model server address. | `ATLAS_OT_omni_brush_run` |
| `ATLAS_TRELLIS_DRY_RUN` | `1` adds `dry_run_profile: clean` to the `/trellis` request and marks the result text `(dry-run)`. Only a worker started in dry-run mode reads that field. Without this variable `/trellis` does not complete. | `ATLAS_OT_omni_brush_run` |
| `ATLAS_UI_ROOT` | Folder holding another `atlas_ui_schema.json` | `_resolve_schema_path` |
| `ATLAS_PACKS_ROOT` | Asset pack folder. Set by the launcher; no typed command uses it. | `AtlasProPackRegistry` in `pro_packs.py` |

A user token file can also set `modes.default`. See the next section.

## What is stored between sessions

| What | Where | Notes |
|---|---|---|
| Free Camera settings | `atlas/atlas_navigation.json` in Blender's user configuration folder, or the path in `ATLAS_NAV_PREFS_PATH` | Written on every Free Camera change and read at startup (`save_free_camera_prefs`, `bootstrap_free_camera_from_prefs` in `free_camera.py`). Not read when Blender is started with `--factory-startup`, unless the variable is set. |
| Verified Ledger | `ATLAS_LEDGER_DIR`, or `.atlas_ledger/` next to the saved `.blend` file | `ledger.sqlite`, `ledger.jsonl`, `head.json`, and `snapshots/<checkpoint id>/` with `geometry_audit.json` and, where a mesh copy is kept, `mesh_snapshot.json.gz` (`_project_ledger_dir`; `AtlasVerifiedLedger` in `verified_ledger.py`). `alphas/` holds the height images of `/alpha` and `/fork`, and `trellis_weld_work/` the files of `/trellis`. For an unsaved file the ledger is in Blender's temporary folder, which Blender removes when it closes. |
| Audit and brush results | Custom properties on the object, saved with the `.blend` file | `atlas_last_audit_json`, `atlas_active_brush_json`, `atlas_diagnostics_json`, `atlas_proposal_state`, `atlas_last_blend_mode`. Fork previews carry `atlas_fork_slot`. |
| Alpha brushes | Blender brushes named `AtlasAlpha_…` and `AtlasFork_…`, with the properties `atlas_alpha_id` and `atlas_alpha_sha256` | Made by `/alpha`, `/fork`, `/keep B` and `/blend` (`bind_sculpt_alpha_to_blender_brush` in `omni_brush.py`) |
| Project identifier | Custom property `atlas_project_uuid` on the scene | Created when a free-form prompt or `/trellis` is first sent (`_project_uuid`) |
| Your token overrides | `atlas/atlas_ui.user.json` in Blender's user configuration folder, and `atlas_ui.user.json` next to the `.blend` file | Read at startup, never written (`load_tokens`). An example is in `examples/atlas_ui.user.example.json`. |

Not stored: the current mode, the draft text, sketch strokes, an open fork, and the reveal state of the ledger strip. Each start goes through the steps in the previous section.

The code does not handle a file saved while in Creative Mode in any special way, and this case was not exercised. Switching to Power User Mode before saving avoids the question.

To find Blender's user configuration folder, run `bpy.utils.user_resource('CONFIG')` in Blender's Python console.

## Design document and code

The design document is [ZERO_CHROME_AGENTIC_UX.md](https://github.com/Atlas3DSS/atlas-ingine/blob/main/docs/ZERO_CHROME_AGENTIC_UX.md) in atlas-ingine. The token file `data/atlas_ui_schema.json` carries the detailed specification. This table lists where the code does less than the token file specifies; the first column names the key.

| Specified | In the code |
|---|---|
| Voice input, hold to talk (`omni_input.channels.voice`) | Not implemented. The microphone glyph changes a label. |
| Mode toggle shown when the pointer rests in a corner; ledger strip shown when the pointer rests on the bottom edge (`modes.creative.on_demand`, `layout.reveal`) | Not implemented. There is no pointer tracking at rest. |
| A dropped or pasted reference appears as a chip in the bar (`modes.creative.on_demand.references`) | Not implemented. `Ctrl+V` pastes text. |
| A sketch stroke is sent with the current view (`omni_input.channels.sketch`) | The last stroke aims the next brush or fork command. Strokes are not sent to the model server. |
| In Power User Mode the Omni Input is shown collapsed and the ledger strip is one row high (`modes.power_user`) | Neither is drawn in Power User Mode. |
| The chosen mode is remembered per project and as the application default (`modes.toggle.requirements`) | Not stored. |
| Clicking a checkpoint moves the head; undo and redo move the head (`ledger_strip.interaction`) | `/rollback` and `/discard` move the head and restore the mesh. No click or key does, and the store's `undo()` and `redo()` are not called. |
| Every committed action writes exactly one checkpoint (`omni_input.rules`) | The first brush command also writes a `baseline`; a `/trellis` run writes one per attempt; `/audit`, `/diag` and the camera commands write none. |
| Creative Mode never opens on the upstream default scene (`first_view.rule`) | It opens on whatever Blender opens. |
| `Esc` cancels work in progress (`omni_input.states.working.cancel`) | `Esc` sets a flag, `cancel_flag`, that nothing reads. A request in progress runs to its timeout. |

## Evidence

Five evidence files and six pictures are in this repository. Each evidence file carries a version line, a bundle file name, a bundle sha256 and a renderer name. The first three are text given on the command line of the tool that wrote the file, and the renderer is command-line or fixed text; the tools do not measure them.

All five files give the same first three values:

| Field | Value |
|---|---|
| `binary_version_line` | `Atlas Forge 5.2.5 LTS` |
| `release_tarball_name` | `atlas-forge-5.2.5-linux-x64.tar.gz` |
| `release_tarball_sha256` | `b6cb1968251b175e42c2b860c8d962eaead08b79d2e7c75bdd5045590f6c218f` |

That sha256 equals the hash computed from the release archive.

### Window capture

- **Conditions.** `tools/capture_windowed_screenshots.py` runs inside the program under a virtual display (Xvfb, 1440 x 900, 24-bit) with Mesa's Lavapipe software Vulkan driver, with no GPU, started with `--factory-startup` and `ATLAS_NO_AUTO_CREATIVE=1` (the tool's header).
- **What the tool does.** Its `_tick` function applies the theme, builds a demonstration scene, and then sets each state from Python: it calls the mode operator, switches the two reveal properties on and off, and sets the bar's focus state and text. It takes a screenshot after each step.
- **What this does not cover.** No key press or mouse event is sent to the window. The automatic start into Creative Mode is switched off for the capture. There is no physical monitor and no hardware GPU.

### `docs/evidence/zero_chrome_3state.json`

Written by `tools/check_zero_chrome.py`, which compares the screenshots pixel by pixel. To repeat the comparison on a capture folder:

```sh
python3 tools/check_zero_chrome.py --capture-dir ./screenshots
```

The tool needs the numpy and Pillow packages.

What the file records:

| Field | Value |
|---|---|
| `all_zero` | `true` |
| `display_size` | `1440x900` |
| `renderer` | `Xvfb + Mesa Vulkan Lavapipe` |
| `shadow_mask_pad_px` | 40 |
| `creative_areas` / `power_user_areas` | 1 / 4 |
| `captured_at_utc` | `2026-11-29T22:51:59Z` |

| Screenshot | `diff_outside_mask_px` | `diff_vs_initial_rest_px` |
|---|---|---|
| `blender_creative_mode.png` (at rest) | 0 | 0 |
| `blender_creative_after_reveal.png` (after the strip and pills were shown and hidden) | 0 | 0 |
| `blender_creative_after_roundtrip.png` (after a switch to Power User Mode and back) | 0 | 0 |

How to read it. `diff_outside_mask_px` counts pixels that differ from a reference screenshot of the same view with the bar not drawn, outside a rectangle 40 pixels larger than the bar on every side. `diff_vs_initial_rest_px` counts pixels that differ from the first at-rest screenshot. The area counts say that Creative Mode had one editor and Power User Mode had four.

Limits. Of the images the file names, `blender_creative_mode.png` is in `docs/screenshots/`; the other two and the reference image are not in this repository, so the comparison cannot be repeated from the repository alone. Make a new capture with `tools/capture_windowed_screenshots.py` to repeat it.

### `docs/screenshots/`

Four window screenshots, each 1440 x 900: `blender_creative_mode.png` (at rest), `blender_creative_prompt_active.png` (bar focused with text), `blender_creative_revealed.png` (ledger strip and pills) and `blender_power_user_mode.png` (full interface). They are shown above. Two contact sheets from the Omni-Brush test are shown in the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md#results).

### `docs/evidence/x11_space_keymap_report.json`

Written by `tests/test_x11_space_keymap.py` in a window under Xvfb with Lavapipe, `captured_at_utc` `2026-11-29T22:49:24Z`. The test sends synthetic X11 key, pointer and button events (XTest). Seven checks, all passed: `Space` focused the bar without starting playback, typing produced the draft `abc`, `Esc` left the bar, a `D` drag followed by a typed brush command moved the mesh, `L` showed the ledger strip, `Ctrl+F10` switched to a four-editor layout, and `Space` in Power User Mode played the animation. In the stroke check the 3D cursor was parked away from Blender's default cube, five stroke points were captured across the cube's top face, `/brush inflate radius 300mm` was typed key by key, the result named `d_sketch_raycast`, one vertex moved, and no stroke was left afterwards. This is the only recorded run of a drawn stroke and of a command typed into the bar.

### `docs/evidence/omni_input_typed_e2e_report.json`

Written by `tests/test_omni_input_typed_e2e.py` in background mode, with no window and no GPU, `captured_at_utc` `2026-11-29T21:30:56Z`. Every command text was passed to `_submit_omni_prompt`; no key was pressed. 16 checks, all passed. They cover:

- the application menu label `Atlas Forge`;
- eight lines compiled to the expected operation with a floor of 1.2 mm, including `/brush crease min wall 0.3mm`;
- `/brush crease`, `/heal`, two `/alpha` lines and `/fork` on the 2 m default cube, each refused with 0 checkpoints and no vertex moved;
- a strong crease on a 2.5 mm plate with `min wall 0.3mm` in the line, ending at 1.2 mm;
- a crease at the 3D cursor, and an inflate along a stroke given as world points from Python and cleared after use;
- an alpha stamp, a stamp from a generated PNG file named in the line, and a rake;
- `/fork`, `/keep Z` refused, `/discard` leaving geometry, UV map, vertex group and materials as they were, `/keep B`, a refused `/discard` after it, and `/blend`;
- `/cut` with both halves audited against the floor;
- `/trellis` refused with no worker, then welded against a worker in dry-run mode with `ATLAS_TRELLIS_DRY_RUN=1`, the result text marked `(dry-run)`;
- `/rollback` refused with another object active, then the plate restored to its baseline with hash, UV map, vertex group and materials matching, and the chain valid over 13 checkpoints;
- a repair accepted, a repair of an open plane put back, and `/audit` with no mesh reported as a failure.

No model ran: the alphas came from the built-in patterns and the TRELLIS part from the dry-run worker. The test does not check seams, sharp edges, custom normals or colour attributes.

### `docs/evidence/free_camera_live_525_report.json`

Produced by `tools/test_free_camera_live_525.py` inside the program in background mode, with no window and no GPU. The file records `blender_version` `5.2.5 LTS`, read from the program, and `captured_at_utc` `2026-11-29T21:31:11Z`. `all_checks_passed` is `true`.

| Check | Recorded values |
|---|---|
| Free Camera off by default | orbit method `TURNTABLE`, depth navigation `false`, 0 Meshmixer bindings |
| Free Camera on | orbit method `TRACKBALL`, depth navigation `true` |
| Level Horizon from an upside-down view | up vector z from -0.742404 to 0.854266; right vector z 0.0; view direction dot product 1.0 |
| Meshmixer mouse bindings | 6 bindings when on, 0 left when off |
| Persistence across a restart | a second, freshly started program read the saved settings: Free Camera on, Meshmixer mouse on, `TRACKBALL`, depth navigation `true`, 6 bindings |
| Typed commands | `/freecam on`, `/meshmixer-mouse on`, `/level`, `/freecam off` returned `free camera on (trackball + depth pivot)`, `meshmixer mouse on (RMB orbit / MMB pan)`, `Leveled horizon (right_z=-0.0, up_z=0.854266)` and `free camera off (restored blender defaults)` |
| Interface hooks | viewport header hook, Preferences hook and popover panel registered |

The four typed commands were passed straight to `_execute_local_prompt` in the tool's `main`. They were not typed into the bar.

### `docs/evidence/omni_brush_full_matrix_report.json`

The report of the Omni-Brush test: 18 brush entries, five forking prompts and the ledger chain. Its numbers, what each entry checks and how to re-run it are in the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md#the-proof).

### Unit tests and background tests

The five unit test files in `tests/` hold 32 tests and run without Blender. Measured with Python 3.12.3 on a copy of this repository with an empty Hugging Face cache: all 32 pass. `tests/test_blender_headless_integration.py` and `tests/test_omni_input_typed_e2e.py` were run in background mode with the program from the release bundle and passed. `tests/test_omni_brush_full_matrix_live.py` and `tests/test_x11_space_keymap.py` were not re-run.

### Read from code only

Not exercised in a window: every typed command except the one in the key test, the microphone click, the start into Creative Mode, the token override files, and the ledger strip with checkpoints in it. The result texts in the command table were read from code; those of the successful paths and most of the refusals were also produced by passing the commands to the command function in background mode, with the program from the release bundle. Free-form prompts were run with no server only. No run used a model server, a TRELLIS model, a hardware GPU or a physical display.
