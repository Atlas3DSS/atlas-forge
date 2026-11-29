# Zero-chrome in Atlas Forge: the two modes as built

Atlas Forge is a fork of Blender 5.2.5 LTS and is not an official Blender Foundation release.

Unlike generative tools that hand back a finished file to be edited in another program, Atlas Forge lets you edit the result directly, in the same application. What a request makes is ordinary Blender data in the open scene. `Ctrl+F10` opens the full Blender interface on that same scene, so you can fix what is wrong and change what you want by hand, and `Ctrl+F10` takes you back. You stay in control as the author.

| Creative Mode | The same scene after `Ctrl+F10` |
|---|---|
| ![Creative Mode at rest](screenshots/blender_creative_mode.png) | ![Power User Mode](screenshots/blender_power_user_mode.png) |

*A demonstration scene built by the capture tool, in both modes. On the right are Blender's top bar, 3D viewport, Outliner, Properties editor, Timeline and status bar, with the fork's `just create` button in the top bar and its `Free Cam` control in the viewport header.*

For example: type `/hollow 2mm wall 3mm drain` in Creative Mode and the selected model becomes a shell with a drain hole; press `Ctrl+F10`, press `Tab` for Blender's Edit Mode and move the vertices you want changed; press `Ctrl+F10` to return.

The switch is a change of layout. It does not touch the scene (`__init__.py:738-793`). The brush and repair commands change meshes and add mesh objects, and `/hero` builds a demonstration scene of meshes, materials, lights and a camera. The brush and repair commands write a Verified Ledger checkpoint for each result and put the mesh back themselves if their check fails; the ledger does not restore earlier states. None of the fork's operators declares an undo step (there is no `UNDO` option in `__init__.py`), so do not count on Blender's undo to reverse a command. Edits you make by hand in Power User Mode use Blender's undo as usual.

The rest of this page describes what the code does. Where a design document or the token file specifies something the code does not do, the page says so.

Citations have the form `file:line`. Unless a path is given, the file is in `scripts/startup/atlas_omni/` in this repository. Most citations are to `__init__.py`.

## The two modes

**Creative Mode** is the zero-chrome mode. One 3D viewport fills the window and the Omni Input bar is drawn over it.

**Power User Mode** is the complete Blender 5.2.5 LTS interface with the Atlas Dark theme. It is the mode for direct human authorship.

The switch is one operator, `atlas.mode_toggle` (`__init__.py:738-793`):

- **Entering Creative Mode.** The operator picks the largest 3D viewport in the window and makes it full screen with Blender's `screen.screen_full_area(use_hide_panels=True)` (`__init__.py:764`). It saves three values and then changes them: overlays off, gizmos off, camera frame border off (`__init__.py:756-773`). If the scene has a camera it switches the viewport to camera view (`__init__.py:774-776`).
- **Leaving Creative Mode.** The same Blender call restores the previous layout. The operator restores the three saved values (`__init__.py:777-785`).
- **Both directions.** The ledger strip and the reveal pills are switched off and the bar returns to its idle state (`__init__.py:786-789`).
- **A window with no 3D viewport.** The operator reports `Creative Mode requires a 3D viewport in this window` and does nothing (`__init__.py:748-750`).

Two things are not restored on leaving Creative Mode. The viewport stays in camera view. The opacity of the camera frame border is set to 0 on entry (`__init__.py:773`) and is not set back, so the border stays invisible until you raise the camera's passepartout opacity.

## Keys

These are the keys the fork registers. The mode key and the two Free Camera keys are in Blender's `Window` keymap. `Space` is placed at the head of the `Frames` keymap, and `D` and `L` at the head of the `3D View` keymap, so that they are found before upstream bindings of the same keys. Upstream binds `Space` to animation playback in the `Frames` keymap.

| Key | What it does | Active in | Binding | Operator |
|---|---|---|---|---|
| `Ctrl+F10` | Switches between Creative Mode and Power User Mode | Both modes | `__init__.py:1308-1317`, key read from `data/atlas_ui_schema.json:395` | `__init__.py:738-793` |
| `Space` | Gives the Omni Input bar keyboard focus | Creative Mode only (`__init__.py:802-804`) | `__init__.py:1318` | `__init__.py:796-847` |
| `D` | Starts a sketch stroke; drag with the left mouse button | Creative Mode only (`__init__.py:856-858`) | `__init__.py:1319` | `__init__.py:850-879` |
| `L` | Shows or hides the Verified Ledger strip | Creative Mode only (`__init__.py:888-890`) | `__init__.py:1320` | `__init__.py:882-896` |
| `Ctrl+Shift+F10` | Switches the optional Free Camera on or off | Both modes | `__init__.py:675` | `__init__.py:1125-1153` |
| `Ctrl+Alt+H` | Level Horizon: removes roll from the view and keeps its direction | Both modes | `__init__.py:677` | `__init__.py:1192-1205` |

In Power User Mode the operators behind `Space`, `D` and `L` decline, and the key is left to Blender: `Space` plays the animation as upstream does.

The maintainers tested these keys with real key events under a virtual display: `Space` focused the bar, typing produced a draft, `Esc` left the bar, `L` showed the ledger strip, `Ctrl+F10` switched to the four-editor layout, and `Space` in Power User Mode played the animation. The script and output of that test are not in this repository.

If the mode key in the token file is not a key name Blender accepts, the code falls back to `Ctrl+F10` (`__init__.py:1312-1316`).

### Keys while the bar has focus

While the bar has focus it receives every key and mouse event (`__init__.py:815-847`). `Ctrl+F10`, `L` and `D` do not act until you leave the bar.

| Key | What it does | Line |
|---|---|---|
| Printable characters | Added to the draft | `__init__.py:844-845` |
| `Enter` or numpad `Enter` | Submits the draft | `__init__.py:821-826` |
| `Shift+Enter` | Adds a line break to the draft; the bar stays one line high | `__init__.py:822-823` |
| `Backspace` | Removes the last character | `__init__.py:827-828` |
| `Ctrl+V` | Appends clipboard text | `__init__.py:829-831` |
| `Esc` or right mouse button | Leaves the bar; the draft text stays in it | `__init__.py:816-820` |
| Left click outside the bar | Leaves the bar | `__init__.py:840-843` |
| Left click on the microphone glyph | Switches the label `listening...` on or off; captures no audio | `__init__.py:832-839` |

### Keys during a sketch

After `D`, pressing the left mouse button starts a stroke, moving the mouse extends it, and releasing the button ends it (`__init__.py:867-879`). Releasing `D` or `Esc` also ends it. Each press of `D` gives one stroke.

### Mouse bindings of the optional Free Camera

When Meshmixer mouse bindings are switched on, six bindings are added to Blender's `3D View` keymap and removed again when they are switched off (`free_camera.py:36-43`, `free_camera.py:280-303`): right mouse orbits, middle mouse pans, `Shift` + right mouse pans, `Ctrl` + middle mouse zooms, and the wheel zooms in and out.

## Typed commands

Press `Space`, type the text, press `Enter`. The text is lower-cased and compared as a whole (`__init__.py:232-304`). A match runs inside Blender and makes no network request.

| Text | What it does | Receipt text | Lines |
|---|---|---|---|
| `/power`, `/all tools`, `all tools`, `power user`, `show all tools` | Switches to Power User Mode | `switched to all tools` | `__init__.py:239-241` |
| `/history`, `show my history`, `history`, `ledger` | Shows or hides the ledger strip | `toggled verified ledger` | `__init__.py:242-244` |
| `/audit`, `audit`, `check mesh` | Audits the active mesh and stores the report on the object | `audited active mesh` | `__init__.py:248-250`, `__init__.py:911-931` |
| `/repair`, `repair`, `fix mesh`, `make manifold` | Repairs the active mesh, audits it and writes a ledger checkpoint | `repaired mesh` | `__init__.py:251-253`, `__init__.py:934-960` |
| `/keep`, `keep` | Marks a pending proposal on the active object as accepted | `kept proposal` | `__init__.py:254-256`, `__init__.py:1055-1067` |
| `/discard`, `discard` | Calls Blender's undo once | `discarded proposal` | `__init__.py:257-259`, `__init__.py:1070-1083` |
| `/freecam`, `free camera`, `free cam`, `meshmixer camera`, `toggle free camera` | Switches Free Camera on or off | `free camera on` or `free camera off` | `__init__.py:260-263` |
| `/freecam on`, `free camera on`, `enable free camera` | Free Camera on | `free camera on (trackball + depth pivot)` | `__init__.py:264-266` |
| `/freecam off`, `free camera off`, `disable free camera`, `turntable camera` | Free Camera off | `free camera off (restored blender defaults)` | `__init__.py:267-269` |
| `/level`, `/horizon`, `level horizon`, `snap upright`, `level camera` | Level Horizon | `leveled horizon upright` | `__init__.py:270-272` |
| `/meshmixer-mouse`, `meshmixer mouse`, `toggle meshmixer mouse` | Switches the Meshmixer mouse bindings | `meshmixer mouse on` or `meshmixer mouse off` | `__init__.py:273-276` |
| `/meshmixer-mouse on`, `/meshmixer-mouse off` (also without the slash and hyphen) | Bindings on or off | `meshmixer mouse on (RMB orbit / MMB pan)` or `meshmixer mouse off (blender keymap restored)` | `__init__.py:277-282` |
| `/hero`, `reset hero`, `load hero` | Resets Blender to an empty factory scene and builds a demonstration scene. The open scene is discarded without a question. | `loaded hero scene` | `__init__.py:245-247`, `hero_scene.py:351` |
| Text that starts with `/brush `, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag` or `/alpha` | Passes the whole text to the brush compiler and runs the result on the active mesh | `omni-brush:` and the first 42 characters | `__init__.py:283-285`, `__init__.py:978-1052` |
| Text that contains `bright` or `glow` | Only if the demonstration scene's glow material exists: multiplies its emission strength by 1.5 | `boosted core glow` | `__init__.py:288-294` |
| Text that contains `spin` or `rotate` | Only if the demonstration scene's three rings exist: turns each by 24 degrees | `rotated armillary rings` | `__init__.py:295-303` |

Notes on the brush commands. The brush compiler chooses an operation from words found anywhere in the text (`omni_brush.py:84-318`). A text with none of its words runs a generic carve at the object's origin (`omni_brush.py:290-318`, `__init__.py:1039-1045`). The forms that work for each brush, what each one changes and what is checked are in the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md).

Any other text is treated as a free-form prompt (`__init__.py:327-358`):

- The bar shows `working:` and the text. A background thread asks the model server for its health with a 1.5 second timeout.
- **No server:** the bar shows `Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)` in the error colour until the bar is focused again. The scene is unchanged.
- **Server running:** the text is sent as a chat request. The first 80 characters of the reply are shown as a receipt. The reply is not executed and the scene is unchanged.

The server address is `http://127.0.0.1:8003` unless `ATLAS_INGINE_URL` is set (`ipc_client.py:22`, `ipc_client.py:93`).

## The receipt line

After a handled command the bar shows, for 2.6 seconds, a filled square, a two-digit number and the receipt text (`__init__.py:314-325`, `__init__.py:593-598`).

- The receipt is shown for every handled command. Its text is fixed per command and its square is always filled. It is shown even when the operator behind the command cancelled, for example `/audit` with no mesh selected.
- The number is the count of ledger checkpoints plus one (`__init__.py:319`). After a first `/repair` the strip shows checkpoint `01` and the receipt shows `02`.
- A receipt is not a ledger entry. Only `/repair` and the mesh-changing brush operations write checkpoints.

## What is drawn at rest

In Creative Mode at rest the drawing code draws three things, all part of the Omni Input bar (`__init__.py:529-604`):

- the bar: a rounded rectangle at the bottom centre with a one-pixel border, containing the placeholder text `say it, type it, sketch it, or drop a reference`;
- a soft shadow around the bar (`__init__.py:544-565`);
- a microphone glyph at the right end of the bar (`__init__.py:602-604`).

Nothing is drawn in Power User Mode or in background mode (`__init__.py:393-398`).

The bar's size comes from the token file: 52 units high, between 420 and 760 wide, 32 above the bottom edge, all multiplied by Blender's interface scale (`data/atlas_ui_schema.json:161`, `__init__.py:532-535`).

## What is revealed on demand, and how

| Element | How it is shown | Lines |
|---|---|---|
| Focused bar: brighter border, blinking cursor, your text | `Space` | `__init__.py:589-592` |
| Verified Ledger strip along the bottom edge; the bar moves up by the strip's height | `L`, or the typed command `/history` | `__init__.py:496-527`, `__init__.py:535` |
| Sketch strokes in the accent colour | `D` and a drag | `__init__.py:484-493` |
| Receipt line | After a handled command, for 2.6 seconds | `__init__.py:593-598` |
| `working:` line, error line | During and after a free-form prompt | `__init__.py:585-588` |
| `listening...` label and listening colour | Left click on the microphone glyph while the bar has focus | `__init__.py:582-584` |
| Pills at the top right: `all tools`, `free cam: on` or `off`, and `level horizon` when Free Camera is on | No key or command. The code draws them when the property `atlas_reveal_toggle` is on (`__init__.py:607-640`), and nothing in the fork switches it on. | `__init__.py:788`, `__init__.py:1283` |

![The bar with keyboard focus](screenshots/blender_creative_prompt_active.png)

*The bar with keyboard focus. The capture tool set the focus state and the text directly.*

![The ledger strip and the pills](screenshots/blender_creative_revealed.png)

*The ledger strip with an empty ledger, the bar raised above it, and two pills at the top right. The capture tool set both properties directly. The pills cannot be reached from the keyboard in this build.*

The strip shows the last 8 checkpoints (`__init__.py:183`, `__init__.py:505-527`). It does not respond to the mouse.

In Power User Mode the fork adds:

- the `just create` button in Blender's top bar, which runs the mode switch (`__init__.py:719-730`);
- a `Free Cam` toggle, a `Level` button when Free Camera is on, and a popover in the 3D viewport header (`__init__.py:691-702`, `__init__.py:1208-1229`);
- a Free Camera box in Preferences, Navigation (`__init__.py:705-716`).

## What opens by default

At startup with a window, the fork registers a timer that runs once, 0.25 seconds after registration (`__init__.py:1322-1323`, `__init__.py:1232-1254`). It:

1. switches off Blender's splash screen preference (`__init__.py:1240`);
2. applies the Atlas Dark theme from `scripts/presets/interface_theme/Atlas_Dark.xml` (`__init__.py:139-164`, `__init__.py:1243`);
3. reads the start mode from the environment variable `ATLAS_START_MODE`, or else from `modes.default` in the token file, which is `creative` (`__init__.py:1245`, `data/atlas_ui_schema.json:94`);
4. enters Creative Mode if the start mode is `creative` (`__init__.py:1246-1253`).

Ways to change this:

- `ATLAS_START_MODE=power_user` starts in Power User Mode with the theme. Any value other than `creative` has this effect.
- `ATLAS_NO_AUTO_CREATIVE=1` skips the whole timer: no theme, no splash change, no mode switch (`__init__.py:1322`).
- A user token file can set `modes.default`. See the next section.
- In background mode (`--background`) nothing is drawn and the timer is not registered (`__init__.py:1305`).

The scene that opens is Blender's. The fork does not change Blender's startup file. The token file states that no opening scene has been made (`data/atlas_ui_schema.json:155`).

## What is stored between sessions

| What | Where | Notes |
|---|---|---|
| Free Camera settings | `atlas/atlas_navigation.json` in Blender's user configuration folder, or the path in `ATLAS_NAV_PREFS_PATH` | Written on every Free Camera change and read at startup (`free_camera.py:221-260`, `free_camera.py:400-445`). Not read when Blender is started with `--factory-startup`. |
| Verified Ledger | `.atlas_ledger/` next to the saved `.blend` file | `ledger.sqlite`, `ledger.jsonl`, `head.json`, `snapshots/` (`__init__.py:167-171`, `verified_ledger.py:64-74`). For an unsaved file the ledger is in Blender's temporary folder. |
| Audit and brush results | Custom properties on the object, saved with the `.blend` file | `atlas_last_audit_json`, `atlas_active_brush_json`, `atlas_diagnostics_json` (`__init__.py:925`, `__init__.py:992-995`) |
| Project identifier | Custom property `atlas_project_uuid` on the scene | Created when a free-form prompt is first sent (`__init__.py:174-180`) |
| Your token overrides | `atlas/atlas_ui.user.json` in Blender's user configuration folder, and `atlas_ui.user.json` next to the `.blend` file | Read at startup, never written (`__init__.py:116-136`). An example is in `examples/atlas_ui.user.example.json`. |

Not stored: the current mode, the draft text, sketch strokes, and the reveal state of the ledger strip. Each start goes through the steps in the previous section.

The code does not handle a file saved while in Creative Mode in any special way, and this case was not exercised. Switching to Power User Mode before saving avoids the question.

To find Blender's user configuration folder, run `bpy.utils.user_resource('CONFIG')` in Blender's Python console.

## Design document and code

The design document is [ZERO_CHROME_AGENTIC_UX.md](https://github.com/Atlas3DSS/atlas-ingine/blob/main/docs/ZERO_CHROME_AGENTIC_UX.md) in atlas-ingine. It refers to this fork by an earlier name, Blender by Atlas (Alpha). The token file `data/atlas_ui_schema.json` carries the detailed specification. This table lists where the code does less than they specify.

| Specified | In the code |
|---|---|
| Voice input, hold to talk (`data/atlas_ui_schema.json:193`) | Not implemented. The microphone glyph changes a label. |
| Mode toggle shown when the pointer rests in a corner; ledger strip shown when the pointer rests on the bottom edge (`data/atlas_ui_schema.json:99-100`, `data/atlas_ui_schema.json:163-168`) | Not implemented. There is no pointer tracking at rest. |
| A dropped or pasted reference appears as a chip in the bar (`data/atlas_ui_schema.json:102`) | Not implemented. `Ctrl+V` pastes text. |
| A sketch stroke is sent with the current view (`data/atlas_ui_schema.json:195`) | Strokes are drawn and kept in memory. They are not sent. |
| In Power User Mode the Omni Input is shown collapsed and the ledger strip is one row high (`data/atlas_ui_schema.json:115-121`) | Neither is drawn in Power User Mode. |
| The chosen mode is remembered per project and as the application default (`data/atlas_ui_schema.json:131`) | Not stored. |
| Clicking a checkpoint moves the head; undo and redo move the head (`data/atlas_ui_schema.json:227-232`) | The ledger store has these functions (`verified_ledger.py:255-276`). No key, click or command calls them. |
| Every committed action writes exactly one checkpoint (`data/atlas_ui_schema.json:210`) | `/repair` and mesh-changing brush operations write checkpoints. Other commands do not. |
| A failed check stays in the bar with one sentence (`data/atlas_ui_schema.json:189`) | A failed free-form prompt stays in the bar. A cancelled command shows the normal receipt. |
| Creative Mode never opens on the upstream default scene (`data/atlas_ui_schema.json:137`) | It opens on whatever Blender opens. |
| `Esc` cancels work in progress (`data/atlas_ui_schema.json:202`) | `Esc` sets a flag that nothing reads (`__init__.py:818`). A request in progress runs to its timeout. |

## Evidence

Three evidence files and six pictures are in this repository. Each evidence file carries a version line, a bundle file name, a bundle sha256 and a renderer name. Those four values are text given on the command line of the tool that wrote the file; the tools do not measure them.

All three files give the same values:

| Field | Value |
|---|---|
| `binary_version_line` | `Atlas Forge 5.2.5 LTS (hash 5f2fd03c4701 built 2026-11-29 18:58:24)` |
| `release_tarball_name` | `atlas-forge-5.2.5-linux-x64.tar.gz` |
| `release_tarball_sha256` | `70d7ecaf236fc8faa2fd7b2693a9cf62106ce51d85f2a84f739664030078f16d` |

### Test conditions

- **Window check.** `tools/capture_windowed_screenshots.py` ran inside the program under a virtual display (Xvfb, 1440 x 900, 24-bit) with Mesa's Lavapipe software Vulkan driver, with no GPU, started with `--factory-startup` and `ATLAS_NO_AUTO_CREATIVE=1` (`tools/capture_windowed_screenshots.py:3-8`).
- **What the tool does.** It applies the theme, builds a demonstration scene, and then sets each state from Python: it calls the mode operator (`tools/capture_windowed_screenshots.py:103`, `:177`, `:194`), switches the two reveal properties on and off (`:132-133`), and sets the bar's focus state and text (`:159`). It takes a screenshot after each step.
- **What this does not cover.** No key press or mouse event was sent to the window. The automatic start into Creative Mode was switched off for the capture. The run was short. There was no physical monitor and no hardware GPU.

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
| `renderer` | `Xvfb + Mesa Vulkan Lavapipe (software Vulkan, 0 GPUs)` |
| `shadow_mask_pad_px` | 40 |
| `creative_areas` / `power_user_areas` | 1 / 4 |
| `captured_at_utc` | `2026-11-29T19:01:15Z` |

| Screenshot | `diff_outside_mask_px` | `diff_vs_initial_rest_px` |
|---|---|---|
| `blender_creative_mode.png` (at rest) | 0 | 0 |
| `blender_creative_after_reveal.png` (after the strip and pills were shown and hidden) | 0 | 0 |
| `blender_creative_after_roundtrip.png` (after a switch to Power User Mode and back) | 0 | 0 |

How to read it. `diff_outside_mask_px` counts pixels that differ from a reference screenshot of the same view with the bar not drawn, outside a rectangle 40 pixels larger than the bar on every side. `diff_vs_initial_rest_px` counts pixels that differ from the first at-rest screenshot. The area counts say that Creative Mode had one editor and Power User Mode had four.

Limits. Of the images the file names, `blender_creative_mode.png` is in `docs/screenshots/`; the other two and the reference image are not in this repository, so the comparison cannot be repeated from the repository alone. Make a new capture with `tools/capture_windowed_screenshots.py` to repeat it.

### `docs/screenshots/`

Four window screenshots, each 1440 x 900: `blender_creative_mode.png` (at rest), `blender_creative_prompt_active.png` (bar focused with text), `blender_creative_revealed.png` (ledger strip and pills) and `blender_power_user_mode.png` (full interface). They are shown above. Two contact sheets from the Omni-Brush test are shown in the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md#results).

### `docs/evidence/free_camera_live_525_report.json`

Produced by `tools/test_free_camera_live_525.py` inside the program in background mode, with no window and no GPU. The file records `blender_version` `5.2.5 LTS`, read from the program, and `captured_at_utc` `2026-11-29T18:58:55Z`. `all_checks_passed` is `true`.

| Check | Recorded values |
|---|---|
| Free Camera off by default | orbit method `TURNTABLE`, depth navigation `false`, 0 Meshmixer bindings |
| Free Camera on | orbit method `TRACKBALL`, depth navigation `true` |
| Level Horizon from an upside-down view | up vector z from -0.742404 to 0.854266; right vector z 0.0; view direction dot product 1.0 |
| Meshmixer mouse bindings | 6 bindings when on, 0 left when off |
| Persistence across a restart | a second, freshly started program read the saved settings: Free Camera on, Meshmixer mouse on, `TRACKBALL`, depth navigation `true`, 6 bindings |
| Typed commands | `/freecam on`, `/meshmixer-mouse on`, `/level`, `/freecam off` returned the receipt texts listed in the command table |
| Interface hooks | viewport header hook, Preferences hook and popover panel registered |

The four typed commands were passed straight to the command function (`tools/test_free_camera_live_525.py:197-203`). They were not typed into the bar.

### `docs/evidence/omni_brush_full_matrix_report.json`

The report of the Omni-Brush test: 18 brush entries, five forking prompts and the ledger chain. Its numbers, what each entry checks and how to re-run it are in the [Omni-Brush tutorial](OMNI_BRUSH_TUTORIAL.md#the-proof).

### Unit tests

The five unit test files in `tests/` hold 32 tests and run without Blender. Measured with Python 3.12.3 on a copy of this repository with an empty Hugging Face cache: all 32 pass. `tests/test_blender_headless_integration.py` and `tests/test_omni_brush_full_matrix_live.py` run inside the built program and were not run for this page.

### Read from code only

Apart from the maintainers' key test described under Keys, everything on this page that is not listed under Evidence was read from the code and not exercised in Atlas Forge: typing a command in the bar, the sketch stroke, the microphone click, `/audit`, `/repair`, `/history`, `/power`, `/hero`, free-form prompts with and without a server, the start into Creative Mode, the token override files, and the ledger strip with checkpoints in it. The typed brush commands were passed to the command function in stock Blender 4.0.2 with these modules, as the Omni-Brush tutorial describes.
