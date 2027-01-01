# Atlas Forge

Atlas Forge is a fork of Blender 5.2.5 LTS that starts in a zero-chrome mode: one 3D viewport and one input bar, with nothing else drawn.

What a typed request makes is ordinary Blender data in your open scene. Press `Ctrl+F10` and the full Blender interface opens on that same scene, so you can change the result by hand. Press `Ctrl+F10` again to go back.

1. In Creative Mode, with a model a few centimetres across selected, press `Space`, type `/hollow 2mm wall 3mm drain` and press `Enter`. The model becomes a shell with a drain hole.
2. Press `Ctrl+F10`. Blender's full interface opens on the same model. Press `Tab` for Edit Mode and move the vertices you want changed, or use any other Blender tool. Press `Ctrl+F10` to return.

| Creative Mode | The same scene after `Ctrl+F10` |
|---|---|
| ![Creative Mode: a 3D scene fills the window and one input bar sits at the bottom centre](docs/screenshots/blender_creative_mode.png) | ![Power User Mode: Blender's full interface around the same scene](docs/screenshots/blender_power_user_mode.png) |

*Both screenshots are 1440 x 900 and show a demonstration scene built by the capture tool. On the right are Blender's top bar, 3D viewport, Outliner, Properties editor, Timeline and status bar. The fork adds the `just create` button in the top bar and the `Free Cam` control in the viewport header, and draws the application menu without the upstream logo.*

What the typed commands make: the brush and repair commands change meshes and add mesh objects, and `/hero` builds a demonstration scene of meshes, materials, lights and a camera. Each brush or repair result is checked and written to the Verified Ledger; if a check fails, the mesh is put back. `/rollback` restores the active mesh from an earlier checkpoint; [The Verified Ledger strip](#the-verified-ledger-strip) says what a restore brings back and what it does not. The fork's operators declare no Blender undo step, so do not rely on Blender's undo to reverse a typed command.

From [TRADEMARK_NOTICE.txt](TRADEMARK_NOTICE.txt):

> Built on Blender 5.2.5 LTS (GPL-3.0-or-later). Not an official Blender Foundation release.
>
> "Blender" and the Blender logo are registered trademarks of the Blender Foundation.

This is an early build. Read [What does not work yet](#what-does-not-work-yet) before you rely on it.

## What this is

| | |
|---|---|
| Upstream | `https://projects.blender.org/blender/blender.git`, tag `v5.2.5` |
| Upstream commit (the pin) | `5f2fd03c4701bff02694e06c861d9a4658155710` |
| Change over upstream | 18 files, 15,259 lines added, 4 lines removed |
| The change as one patch | [source/atlas-forge-5.2.5-upstream-diff.patch](source/atlas-forge-5.2.5-upstream-diff.patch), 649,220 bytes |
| Patch sha256 | `81de3bcb5a20a3d7016a1bc48269de587add3ab776b7a179cdf2a2fbbcfdf0ef` |

The pin, the patch size and the patch hash are also in [source/UPSTREAM_PIN.json](source/UPSTREAM_PIN.json). The 18 files are:

- 13 Python modules and one JSON token file in `scripts/startup/atlas_omni/` (13,959 lines). Blender loads this folder at startup. `__init__.py` holds the two modes, the keys, the typed commands, and the drawing of the input bar and the Verified Ledger strip.
- One theme preset, `scripts/presets/interface_theme/Atlas_Dark.xml` (1,273 lines).
- Two C++ files, `source/blender/windowmanager/intern/wm_window.cc` and `source/creator/creator_args.cc` (12 lines added, 4 removed). They set the product name in the window title and in `--version`. No other C++ is changed.
- One notice file, `NOTICE_ATLAS.md` (15 lines).

The patch changes no Blender startup file, data file or artwork. This repository holds the patch and a copy of the new files. It does not hold Blender's source or history.

The code names the zero-chrome mode **Creative Mode** and the complete interface **Power User Mode**. This page uses those names.

## Omni-Brush

Omni-Brush turns a typed line into one mesh operation on the active object and checks the result. It is the fork's main modelling feature. `omni_brush.py` is the largest of the 13 modules, at 3,571 lines.

What the code has:

- **Sculpt:** nine named kinds (clay, crease, pinch, inflate, flatten, scrape, smooth, grab, mask and thicken) and one generic carve, typed as `/brush <kind>`.
- **Surgery:** `/hollow` (shell with a drain hole), `/cut` (two halves with peg and socket), `/heal` (smooth a scar), `/inspect` (repair), `/stamp` (weld a small part) and `/trellis` (weld a part from a TRELLIS worker; it completes only in the worker's dry-run setup, see [What does not work yet](#what-does-not-work-yet)).
- **Alpha:** `/alpha <words>` presses a 16-bit height image into the surface as a stamp or a rake. The image is one of nine fixed procedural patterns, picked by a keyword in the line, or is made from a photo file named in the line. The wording shapes nothing beyond picking the pattern, and no model is asked.
- **Forking:** `/fork <prompt>` adds three candidate previews beside the model, chosen from word lists. `/keep A`, `/keep B` or `/keep C` applies one, `/blend` applies A and then B, `/discard` removes them.
- **Checks and record:** after every operation that changes the mesh, the mesh must be closed and manifold and its thinnest sampled wall at or above the wall floor: 1.2 mm, which a line can raise and cannot lower. A result that passes is written to the Verified Ledger with a SHA-256 of its geometry and a copy of the mesh. A result that fails is put back and recorded as failed. A command that changes nothing writes no checkpoint. Putting a mesh back rebuilds it from a stored copy, which keeps less than the mesh had: see [The Verified Ledger strip](#the-verified-ledger-strip).

Two limits matter before you try it. A brush command acts where the last `D` stroke lies on the active object or, with no stroke, at Blender's 3D cursor, which is at the world origin in a new scene. Sizes are millimetres in a scene measured in metres, so on the default 2 m cube a brush command is refused: no vertex is within reach.

![Contact sheet: 18 panels, each showing a test shape before and after one brush operation](docs/screenshots/omni_brush_full_matrix_contact_sheet.png)

*One recorded run of the Omni-Brush test: 18 entries, all recorded manifold and watertight. The run was in background mode and called the Python functions directly; the TRELLIS entry used the worker's dry-run mode and two alpha entries a stand-in server, so no model ran. The [Omni-Brush tutorial](docs/OMNI_BRUSH_TUTORIAL.md) gives every typed form, explains each check, shows how to re-run the test, and lists what the runs do and do not show.*

## What you see when it starts

Atlas Forge starts in Creative Mode:

- One 3D viewport fills the window. Blender's top bar, status bar, other editors, viewport header, toolbar and sidebar are hidden.
- Overlays (grid, axes, viewport text), gizmos and the camera frame border are switched off.
- If the scene has a camera, the viewport looks through it.
- The Omni Input bar is drawn at the bottom centre. It shows the text `say it, type it, sketch it, or drop a reference` and a microphone glyph at its right end.
- The Atlas Dark theme is applied and Blender's splash screen preference is switched off.

The scene is whatever Blender opens. On a first start that is Blender's default startup scene, not the demonstration scene of the screenshots.

## How you work in it

| You do | Result |
|---|---|
| Press `Space` | The bar takes keyboard focus. Type, then press `Enter`. `Esc` leaves the bar. |
| Type a command such as `/audit` or `/history` | The command runs inside Blender. Its result shows in the bar for 2.6 seconds. A refused command shows its reason until you press `Space` again. |
| Type any other sentence | The text goes to a local model server if one is running. See [Requirements](#requirements). |
| Hold `D` and drag with the left mouse button | A stroke is drawn over the viewport. The next brush or fork command is aimed by it and removes it. |
| Press `L` | The Verified Ledger strip shows or hides along the bottom edge. |
| Press `Ctrl+F10` | The window switches to Power User Mode. |

![The input bar with keyboard focus: a lime border, typed text and a cursor](docs/screenshots/blender_creative_prompt_active.png)

*The bar with keyboard focus and a typed sentence. The capture tool set this text; it was not typed on a keyboard.*

Viewport navigation is Blender's own. The full list of keys and commands, with the file and function behind each, is in [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md).

## The full Blender interface: Power User Mode

Power User Mode is the complete Blender 5.2.5 LTS interface with the Atlas Dark theme. It is the mode for direct human authorship.

- From Creative Mode press `Ctrl+F10`, or press `Space`, type `/power` and press `Enter`.
- To go back, press `Ctrl+F10` again or click the `just create` button in Blender's top bar.
- To start in Power User Mode, start the program with the environment variable `ATLAS_START_MODE=power_user`.

The switch changes the layout and the viewport's display settings. It does not change objects, meshes or the selection (`ATLAS_OT_mode_toggle` in `scripts/startup/atlas_omni/__init__.py`). One camera display value is not put back; [Tutorial 2](docs/TUTORIAL_02_power_user_mode_and_back.md), step 5, describes it.

In Power User Mode the Omni Input bar and the ledger strip are not drawn, and `Space`, `D` and `L` are left to Blender. Tutorial 2 covers the switch in both directions.

## Requirements

- **Operating system:** Linux on x86_64. There is no Windows or macOS build.
- **Display:** X11 or Wayland, with Vulkan or OpenGL. The recorded window runs used a virtual display (Xvfb) with Mesa's Lavapipe software Vulkan driver. No recorded run used a hardware GPU or a physical display.
- **Fonts (optional):** `NotoSans-Regular.ttf` and `NotoSansMono-Regular.ttf` in `~/.local/share/atlas/fonts`, `~/.local/share/fonts/noto-core` or `/usr/share/fonts/truetype/noto`. Without them the bar uses Blender's default font.
- **Model server (optional):** a local `ingine-serve` from [atlas-ingine](https://github.com/Atlas3DSS/atlas-ingine). The default address is `http://127.0.0.1:8003`. Set `ATLAS_INGINE_URL` to use another address. See that repository for its hardware requirements.
- **TRELLIS worker (optional, for `/trellis` only):** `workers/trellis_mit/trellis_server.py`, a separate program. Its model weights are not included, and only its dry-run mode has been exercised.

### What runs with no model server

Everything on this list runs inside Blender and makes no network request:

- Creative Mode, Power User Mode and the switch between them.
- The Atlas Dark theme.
- The typed commands `/power`, `/history`, `/audit`, `/repair`, `/rollback`, `/fork`, `/keep`, `/blend`, `/discard`, `/hero`, `/freecam`, `/level`, `/meshmixer-mouse`, and the brush commands `/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag` and `/alpha`.
- The Verified Ledger store and its strip.
- The optional Free Camera (`Ctrl+Shift+F10`) and Level Horizon (`Ctrl+Alt+H`).

`/trellis` is the exception: it sends an HTTP request to a TRELLIS worker. With no worker it fails with a message and leaves the mesh as it was.

With no model server, a sentence that is not a command produces this message in the bar and changes nothing in the scene:

```
Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)
```

The fork also contains Python modules for export bridges to other applications, rig checks and asset packs. No key and no typed command calls them. They are callable from Python.

## Install from the release bundle

| | |
|---|---|
| File | `atlas-forge-5.2.5-linux-x64.tar.gz` |
| Recorded evidence sha256 | `b6cb1968251b175e42c2b860c8d962eaead08b79d2e7c75bdd5045590f6c218f` |
| Download | the [Releases page](https://github.com/Atlas3DSS/atlas-forge/releases) of this repository (when binary releases are published), or build from source below |

1. Check the hash. The printed value must equal the sha256 above.
   ```sh
   sha256sum atlas-forge-5.2.5-linux-x64.tar.gz
   ```
   If you also downloaded `atlas-forge-5.2.5-linux-x64.tar.gz.sha256`, this does the comparison for you:
   ```sh
   sha256sum -c atlas-forge-5.2.5-linux-x64.tar.gz.sha256
   ```
2. Unpack and install. No root access is needed.
   ```sh
   tar -xzf atlas-forge-5.2.5-linux-x64.tar.gz
   cd atlas-forge-5.2.5-linux-x64
   ./install.sh
   ```
3. Check the name and version.
   ```sh
   ~/.local/bin/atlas-forge --version
   ```
   Output of this bundle, with the lines for commit dates and compiler flags left out:
   ```
   Atlas Forge 5.2.5 LTS
   	build date: 2026-11-29
   	build time: 18:58:24
   	build hash: 5f2fd03c4701
   	build branch: main (modified)
   	build platform: Linux
   	build type: Release
   ```
   `atlas-forge --background --version | head -n 1` prints the one-line form, `Atlas Forge 5.2.5 LTS (hash 5f2fd03c4701 built 2026-11-29 18:58:24)`. The build hash is the start of the upstream pin, because the program is built from the pinned source with the patch applied.
4. Start it.
   ```sh
   ~/.local/bin/atlas-forge
   ```

`install.sh` does the following, in this order:

- checks the files in the bundle against `SHA256SUMS.txt`;
- copies the bundle to `~/.local/opt/atlas-forge`;
- links `atlas-forge` and `atlas-forge-verify` into `~/.local/bin`;
- installs the bundled starter asset pack into `~/.local/share/atlas/packs`;
- adds a desktop entry and an icon under `~/.local/share`;
- runs `atlas-forge-verify`, a self-check that needs no network and prints a line starting with `ATLAS_FORGE_VERIFY_PASS`.

Options: `--prefix DIR`, `--bin-dir DIR`, `--packs-dir DIR`, `--no-desktop`, `--skip-verify`, `--hardlink`. To remove the installation run `./uninstall.sh` from the unpacked folder. It leaves the asset packs in place.

The archive unpacks to one folder, `atlas-forge-5.2.5-linux-x64/`. `install.sh`, `uninstall.sh` and `SHA256SUMS.txt` are at its top level, the program is `app/blender`, and the launcher is `bin/atlas-forge`.

The bundle's `source/` folder holds the same patch file as this repository, and its `atlas_omni` modules and theme preset are the files under `scripts/` here.

How this was checked: the hash and size were computed from the archive. In an unpacked copy all 38 entries of `SHA256SUMS.txt` matched, the patch, the modules and the theme were byte for byte those of this repository, and the program printed the version output above. `./install.sh --hardlink`, run with `HOME` set to an empty folder, ended with the `ATLAS_FORGE_VERIFY_PASS` line. Step 4, starting the program in a window, was not run.

## Build from source

You need Linux x86_64, git with git-lfs, CMake, Ninja and GCC 14, plus the X11, Wayland and EGL development headers that a Blender build on Linux needs.

1. **Upstream source at the pin.**
   ```sh
   git clone https://projects.blender.org/blender/blender.git
   cd blender
   git checkout 5f2fd03c4701bff02694e06c861d9a4658155710
   git lfs pull
   ```
2. **Apply the patch.**
   ```sh
   git apply /path/to/atlas-forge/source/atlas-forge-5.2.5-upstream-diff.patch
   cd ..
   ```
3. **Blender's precompiled Linux libraries**, tag `v5.2.5`, commit `754e07f9c992d03370bf944e66d9fb03177b0fc0`.
   ```sh
   git clone --depth 1 --branch v5.2.5 https://projects.blender.org/blender/lib-linux_x64.git lib/linux_x64
   git -C lib/linux_x64 lfs pull
   ```
4. **Configure.**
   ```sh
   cmake -S blender -B build_desktop -G Ninja \
     -DCMAKE_C_COMPILER=gcc-14 -DCMAKE_CXX_COMPILER=g++-14 \
     -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=install_desktop \
     -DLIBDIR="$PWD/lib/linux_x64" \
     -DWITH_HEADLESS=OFF \
     -DWITH_GHOST_X11=ON -DWITH_GHOST_WAYLAND=ON -DWITH_GHOST_WAYLAND_DYNLOAD=ON \
     -DWITH_GHOST_WAYLAND_LIBDECOR=OFF -DWITH_GHOST_WAYLAND_DBUS=OFF \
     -DWITH_VULKAN_BACKEND=ON -DWITH_OPENGL_BACKEND=ON \
     -DWITH_CYCLES=ON -DWITH_CYCLES_OSL=OFF -DWITH_CYCLES_EMBREE=ON \
     -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF \
     -DWITH_CYCLES_DEVICE_HIP=OFF -DWITH_CYCLES_DEVICE_ONEAPI=OFF \
     -DWITH_MANIFOLD=ON -DWITH_AUDASPACE=OFF -DWITH_CODEC_FFMPEG=OFF \
     -DWITH_CODEC_SNDFILE=OFF -DWITH_OPENAL=OFF -DWITH_PULSEAUDIO=OFF \
     -DWITH_JACK=OFF -DWITH_SDL=OFF -DWITH_OPENXR=OFF -DWITH_INPUT_NDOF=OFF \
     -DWITH_DOC_MANPAGE=OFF -DWITH_INSTALL_PORTABLE=ON
   ```
5. **Build and install.**
   ```sh
   ninja -C build_desktop install
   ```
6. **Check.**
   ```sh
   install_desktop/blender --background --version
   ```
   The first line names the product and the version. The product name comes from the C definition `ATLAS_BRAND_NAME`, whose default in the patch is `Atlas Forge`.

How this was checked: these steps were not run; they need network access. The pin and the library commit are copied from `source/UPSTREAM_PIN.json`. The configure options of step 4 are those in [tools/build_linux_desktop_525.sh](tools/build_linux_desktop_525.sh), which runs steps 4 to 6, uses ccache when it is installed, and takes a header folder through the `SYSROOT` variable. The patch's new files were written out from the patch and are identical to `NOTICE_ATLAS.md` and the files under `scripts/` in this repository.

## Tests

The unit tests need Python 3 and no Blender, GPU or network. Run each file from the repository root:

```sh
python3 tests/test_atlas_blender.py
python3 tests/test_free_camera.py
python3 tests/test_pro_packs_and_release.py
python3 tests/test_sculpt_alpha_and_bones_first.py
python3 tests/test_trellis_and_omni_brush.py
```

Measured with Python 3.12.3 on a copy of this repository with an empty Hugging Face cache: the five files hold 32 tests and all 32 pass.

Four tests run inside the built program:

```sh
atlas-forge -b --factory-startup --python tests/test_blender_headless_integration.py
atlas-forge -b --factory-startup --python-exit-code 1 --python tests/test_omni_input_typed_e2e.py \
  -- --out ./omni_input_typed_e2e_report.json
CUDA_VISIBLE_DEVICES="" atlas-forge -b --factory-startup --python-exit-code 1 \
  --python tests/test_omni_brush_full_matrix_live.py -- --out-dir ./omni_brush_matrix_out
xvfb-run -a -s "-screen 0 1440x900x24" env CUDA_VISIBLE_DEVICES="" \
  VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json ATLAS_NO_AUTO_CREATIVE=1 \
  atlas-forge --factory-startup --gpu-backend vulkan --window-geometry 0 0 1440 900 \
  --python tests/test_x11_space_keymap.py -- --out ./x11_space_keymap_report.json
```

The first two were run with the program from the release bundle and passed: the first printed `BLENDER_HEADLESS_INTEGRATION_ALL_PASS`, the second passed all 16 of its checks. The third is the Omni-Brush test and the fourth sends key and mouse events to a window under a virtual display; neither was re-run. The second and third start the TRELLIS worker in its dry-run mode. Recorded runs of the last three are in `docs/evidence/`.

## The Verified Ledger strip

The Verified Ledger is a record of checkpoints kept beside your project. Checkpoints are written by `/repair`, by the brush commands, by `/keep`, `/blend` and `/discard` after a fork, and by each `/trellis` attempt.

- **Show it:** press `L` in Creative Mode, or type `/history`. The strip is hidden at rest.
- **What it shows:** the label `VERIFIED LEDGER` and the last 8 checkpoints. Each has a square (filled for verified, outline for the other states), a two-digit sequence number and a label. A line under one entry marks the current head. An empty ledger shows `no checkpoints yet`.
- **Where it is stored:** in the folder named by `ATLAS_LEDGER_DIR` if that variable is set. Otherwise, for a saved file, in the folder `.atlas_ledger` next to the `.blend` file. It holds `ledger.sqlite`, `ledger.jsonl`, `head.json`, `snapshots/`, and, once used, `alphas/` and `trellis_weld_work/`. For an unsaved file the ledger is in Blender's temporary folder, which Blender removes when it closes, so save the file first.
- **How entries are protected:** checkpoints are only appended. Each one stores the SHA-256 of the previous entry and of its own content, and `verify_chain()` recomputes the chain.
- **What the strip does not do:** it is display only. Clicking a checkpoint and thumbnails are not in this build.

Going back is a typed command: `/rollback`, `/rollback <number>` or `/rollback <checkpoint id>`. Its limits:

- A restore brings back vertices, faces, material slots, smooth flags, UV maps, vertex groups and the object's world matrix. Seams, sharp edges, custom normals and colour attributes are dropped, and shape keys are not stored. The same holds whenever a command puts a mesh back, including a brush command refused for moving nothing.
- A checkpoint is restored only into the object it was taken from. `/cut` checkpoints and failed checkpoints hold no mesh copy.
- The state of a mesh before its first brush command is kept only for the first object worked on in a ledger.

The full list is in [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md#going-back).

![The ledger strip along the bottom edge reading VERIFIED LEDGER, no checkpoints yet, with the input bar raised above it and two pills at the top right](docs/screenshots/blender_creative_revealed.png)

*The strip with an empty ledger. The two pills at the top right appear in this screenshot because the capture tool switched them on. No key or command shows them in this build.*

The receipt line in the bar is separate from the ledger. It is described in [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md#the-receipt-line). [Tutorial 3](docs/TUTORIAL_03_offline_commands_and_ledger.md) writes and checks a checkpoint.

## What does not work yet

Function and class names below are in `scripts/startup/atlas_omni/__init__.py` unless another file is named.

Not working:

1. **Microphone.** Clicking the microphone glyph while the bar has focus changes the bar's label to `listening...` and its colour. No audio is captured and there is no speech recognition in the code (`ATLAS_OT_omni_focus`, `_draw_hud`).
2. **Reveal pills.** The code can draw pills at the top right (`all tools`, `free cam`, `level horizon`). There is no corner dwell, and no key or command in this build shows them (`_draw_hud`; `ATLAS_OT_mode_toggle` only ever sets the property to off).
3. **Free-form prompts.** With a model server running, a sentence that is not a command is sent to the server, and the first 80 characters of the reply are shown as a receipt. The reply is not executed. No scene change follows from it (`_submit_omni_prompt`).
4. **Sketch strokes.** A stroke drawn with `D` only aims the next brush or fork command, which removes it. Only the last stroke is used. It is not sent to the model server (`ATLAS_OT_omni_sketch`, `_resolve_omni_target`).
5. **Aiming without a stroke.** With no stroke a brush command acts at Blender's 3D cursor. Overlays are off in Creative Mode, so the cursor is not drawn there.
6. **References.** Dropping a file on the window does nothing. `Ctrl+V` pastes clipboard text into the bar and nothing else (`ATLAS_OT_omni_focus`).
7. **Render and media features that are off in this build.** Cycles renders on the CPU only: CUDA, OptiX, HIP and oneAPI are off, and so is OSL. Audio (Audaspace, OpenAL, PulseAudio, JACK, SDL, libsndfile), FFmpeg video, OpenXR and 3D mouse (NDOF) input are off.
8. **Other platforms.** Linux x86_64 only.
9. **The mode is not remembered.** Each start goes to Creative Mode unless `ATLAS_START_MODE` or the user token file says otherwise (`_deferred_gui_bootstrap`).
10. **`/hero` discards the open scene.** It resets Blender to an empty factory scene before building its demonstration scene, without asking (`build_atlas_hero_scene` in `hero_scene.py`).
11. **TRELLIS.** `/trellis` completes only in the recorded setup: a worker started in dry-run mode, which returns a stand-in part, and `ATLAS_TRELLIS_DRY_RUN=1`. Without that variable the command stops with `TRELLIS worker unavailable (…): name 'json' is not defined` after the part has been welded in; the mesh stays changed and no weld checkpoint is written (`brush_local_masked_trellis_weld` in `omni_brush.py` uses `json` without importing it). The path with a real model is not verified. The model weights are not included and setting up the GPU worker is not covered.
12. **Restores are partial.** See the limits above under [The Verified Ledger strip](#the-verified-ledger-strip).
13. **The wall floor is a sampled check.** The audit measures wall thickness at triangle centres, and on a mesh of 4,000 triangles or more at every n-th triangle only, so a thin spot between samples can go unmeasured. `/repair` applies no wall floor; like `/audit`, it only reports the thinnest wall.
14. **`/stamp` does not check that the part touches the model.** Aimed away from the surface, it adds a detached part and records a verified checkpoint.

Not tested:

15. **Physical display and GPU.** The window runs were at 1440 x 900 under a virtual display (Xvfb) with Mesa Lavapipe. There has been no session on a physical display, no long session, and no run on a hardware GPU.
16. **Key presses.** `tests/test_x11_space_keymap.py` sent X11 key and mouse events to a window under a virtual display; `docs/evidence/x11_space_keymap_report.json` records its seven checks, all passed: `Space`, typing, `Esc`, one `D` stroke followed by one typed brush command, `L`, `Ctrl+F10`, and `Space` in Power User Mode. The screenshots were made by a script that set each state and sent no key event.
17. **Typed commands in a window.** Apart from the one command in that test, the commands were passed to the command function in background mode (`docs/evidence/omni_input_typed_e2e_report.json`). `/power`, `/history` and `/hero` were not run in a window.
18. **Live services.** No run used a model server or a TRELLIS model.

## Licence and trademark

The notices are files in this repository. Read them in full there; the lines below are short quotes.

- [LICENSE](LICENSE): the GNU General Public License, version 3.
- [TRADEMARK_NOTICE.txt](TRADEMARK_NOTICE.txt):

  > "Atlas Forge" and "Atlas Creative Suite" are independent names for Atlas Creative Lab's distribution. "Blender" and the Blender logo are registered trademarks of the Blender Foundation.

- [GPL3_SOURCE_OFFER.txt](GPL3_SOURCE_OFFER.txt):

  > Applying source/atlas-forge-5.2.5-upstream-diff.patch onto upstream Blender commit 5f2fd03c4701bff02694e06c861d9a4658155710 reproduces 100% of the C++, Python, startup overlay, and theme source code in this distribution (with default ATLAS_BRAND_NAME="Atlas Forge").

- [NOTICE_ATLAS.md](NOTICE_ATLAS.md): the attribution, the licence of the fork's changes, and the separate programs the fork talks to.

The licence each notice states for each part:

| Part | Licence as stated | Stated in |
|---|---|---|
| The fork's changes to Blender, including `scripts/startup/atlas_omni/` and the patch in `source/` | GPL-3.0-or-later | `NOTICE_ATLAS.md`, `TRADEMARK_NOTICE.txt` |
| `workers/trellis_mit/`, a separate program | MIT | [workers/trellis_mit/LICENSE](workers/trellis_mit/LICENSE), `TRADEMARK_NOTICE.txt` |
| The starter asset pack in the release bundle (`packs/`) | CC0-1.0 | `TRADEMARK_NOTICE.txt` |
| `ingine-serve` from atlas-ingine, a separate program | Apache-2.0 | `NOTICE_ATLAS.md` |

### Nonbinding Axiom-0 preference notice

This repository and its Blender fork modifications are distributed strictly under the unmodified GNU General Public License, version 3 or later (`GPL-3.0-or-later`), with zero additional binding restrictions (GPL-3.0 Section 7), while preserving all separate-program upstream licenses (`MIT`, `CC0-1.0`, `Apache-2.0`) verbatim. As a nonbinding preference statement only, Atlas 3DSS states that we would exclude Anthropic, PBC / Claude where legally permissible.

## Repository layout

| Path | Contents |
|---|---|
| `scripts/startup/atlas_omni/` | The 13 Python modules and `data/atlas_ui_schema.json` |
| `scripts/presets/interface_theme/Atlas_Dark.xml` | The theme preset |
| `source/` | The patch over upstream and `UPSTREAM_PIN.json` |
| `atlas_blender/` | A wrapper that lets the unit tests import the modules without Blender |
| `workers/trellis_mit/` | The TRELLIS worker, a separate program |
| `contracts/` | JSON schemas for the interfaces to other programs |
| `tools/` | Build, packaging, bundle verification, capture, pixel comparison and contact sheet scripts |
| `tests/` | Five unit test files and four tests that run inside the built program |
| `examples/atlas_ui.user.example.json` | An example user token file |
| `branding/` | The desktop entry template and icon |
| `docs/` | This documentation, `evidence/` and `screenshots/` |

## Documentation

- [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md): the two modes as built, every key and command with file and function, and the test evidence.
- [docs/OMNI_BRUSH_TUTORIAL.md](docs/OMNI_BRUSH_TUTORIAL.md): every brush, the typed forms, the checks, forking, rollback, and the recorded test runs.
- [docs/TUTORIAL_01_first_session.md](docs/TUTORIAL_01_first_session.md): first start, the input bar, the ledger strip.
- [docs/TUTORIAL_02_power_user_mode_and_back.md](docs/TUTORIAL_02_power_user_mode_and_back.md): the full Blender interface and the way back.
- [docs/TUTORIAL_03_offline_commands_and_ledger.md](docs/TUTORIAL_03_offline_commands_and_ledger.md): commands that need no model server, and a ledger checkpoint.

## Related

- [atlas-toolkit](https://github.com/Atlas3DSS/atlas-toolkit): the hub linking Atlas 3DSS standalone mesh tools.
- [atlas-ingine](https://github.com/Atlas3DSS/atlas-ingine): the engine repository. `ingine-serve`, the optional local model server, comes from it.
- [ZERO_CHROME_AGENTIC_UX.md](https://github.com/Atlas3DSS/atlas-ingine/blob/main/docs/ZERO_CHROME_AGENTIC_UX.md) in atlas-ingine: the design document for the two modes. [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md#design-document-and-code) lists where this build does less than the specification in the token file.
