# Atlas Forge

Atlas Forge is a fork of Blender 5.2.5 LTS that starts in a zero-chrome mode: one 3D viewport and one input bar, with nothing else drawn.

Unlike generative tools that hand back a finished file to be edited in another program, Atlas Forge lets you edit the result directly, in the same application. What a request makes is ordinary Blender data in your open scene. Press `Ctrl+F10` and the full Blender interface opens on that same scene, so you can fix what is wrong and change what you want by hand. Press `Ctrl+F10` again to go back. You stay in control as the author.

1. In Creative Mode, with a model a few centimetres across selected, press `Space`, type `/hollow 2mm wall 3mm drain` and press `Enter`. The model becomes a shell with a drain hole.
2. Press `Ctrl+F10`. Blender's full interface opens on the same model. Press `Tab` for Edit Mode and move the vertices you want changed, or use any other Blender tool. Press `Ctrl+F10` to return.

| Creative Mode | The same scene after `Ctrl+F10` |
|---|---|
| ![Creative Mode: a 3D scene fills the window and one input bar sits at the bottom centre](docs/screenshots/blender_creative_mode.png) | ![Power User Mode: Blender's full interface around the same scene](docs/screenshots/blender_power_user_mode.png) |

*Both screenshots are 1440 x 900 and show a demonstration scene built by the capture tool. On the right are Blender's top bar, 3D viewport, Outliner, Properties editor, Timeline and status bar; the fork adds the `just create` button in the top bar and the `Free Cam` control in the viewport header.*

What the typed commands make: the brush and repair commands change meshes and add mesh objects, and `/hero` builds a demonstration scene of meshes, materials, lights and a camera. The brush and repair commands write a Verified Ledger checkpoint for each result and put the mesh back themselves if their check fails. The ledger does not restore earlier states, and the fork's operators declare no undo step, so save before a command you may want to reverse. Your own edits in Power User Mode use Blender's undo as usual.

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
| Change over upstream | 18 files, 12,476 lines added, 4 lines removed |
| The change as one patch | [source/atlas-forge-5.2.5-upstream-diff.patch](source/atlas-forge-5.2.5-upstream-diff.patch), 523,904 bytes |
| Patch sha256 | `1bd3650aa7df02d566a7fbc139575ec37bd1e68ca6f8e66b4e81e7c670a078b9` |

The pin and the patch hash are also in [source/UPSTREAM_PIN.json](source/UPSTREAM_PIN.json). The 18 files are:

- 13 Python modules and one JSON token file in `scripts/startup/atlas_omni/` (11,176 lines). Blender loads this folder at startup. `__init__.py` holds the two modes, the keys, the drawing of the input bar and the Verified Ledger strip.
- One theme preset, `scripts/presets/interface_theme/Atlas_Dark.xml` (1,273 lines).
- Two C++ files, `source/blender/windowmanager/intern/wm_window.cc` and `source/creator/creator_args.cc` (12 lines added, 4 removed). They set the product name in the window title and in `--version`. No other C++ is changed.
- One notice file, `NOTICE_ATLAS.md` (15 lines).

The patch changes no Blender startup file, data file or artwork. This repository holds the patch and a copy of the new files. It does not hold Blender's source or history.

The code names the zero-chrome mode **Creative Mode** and the complete interface **Power User Mode**. This page uses those names.

## Omni-Brush

Omni-Brush turns a typed line into one mesh operation on the active object and checks the result. It is the fork's main modelling feature. `omni_brush.py` is the largest of the 13 modules, at 2,902 lines.

What the code has:

- **Sculpt:** nine named kinds (clay, crease, pinch, inflate, flatten, scrape, smooth, grab, mask and thicken) and one generic carve, all in one function. Inward movement is clamped so that the wall behind it stays at or above a floor, 1.2 mm unless the line sets another value.
- **Surgery:** six operations. Hollow with a drain hole, keyed cut with peg and socket, scar heal, inspector repair, and stamp-and-weld can be typed. The sixth, a weld of a TRELLIS-generated part, is a Python call.
- **Alpha:** a 16-bit height image made from a prompt or a photo, applied as a stamp or raked along a path. Python calls only.
- **Forking:** a request that scores as unclear on a word-list score yields three candidates, with pick, A-then-B, and discard. Python calls only.
- **Checks and record:** every operation is audited for a closed, manifold mesh, written to the Verified Ledger with a SHA-256 of the resulting geometry, and put back automatically if the audit fails.

Two limits matter before you try it. A typed brush command acts at the origin of the active object; you cannot point at a place on the model from the input bar. Sizes are millimetres in a scene measured in metres, so the default 2 m cube is not affected.

![Contact sheet: 18 panels, each showing a test shape before and after one brush operation](docs/screenshots/omni_brush_full_matrix_contact_sheet.png)

*One recorded run of the Omni-Brush test in the repository: 18 entries, all recorded manifold and watertight. The entries call the Python functions directly. The [Omni-Brush tutorial](docs/OMNI_BRUSH_TUTORIAL.md) gives the typed forms that work, explains each check, shows how to re-run the test, and lists what the run does and does not show.*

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
| Type a command such as `/audit` or `/history` | The command runs inside Blender. A receipt line shows in the bar for 2.6 seconds. |
| Type any other sentence | The text goes to a local model server if one is running. See [Requirements](#requirements). |
| Hold `D` and drag with the left mouse button | A stroke is drawn over the viewport. |
| Press `L` | The Verified Ledger strip shows or hides along the bottom edge. |
| Press `Ctrl+F10` | The window switches to Power User Mode. |

![The input bar with keyboard focus: a lime border, typed text and a cursor](docs/screenshots/blender_creative_prompt_active.png)

*The bar with keyboard focus and a typed sentence. The capture tool set this text; it was not typed on a keyboard.*

Viewport navigation is Blender's own. The full list of keys and commands, with the file and line of each, is in [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md).

## The full Blender interface: Power User Mode

Power User Mode is the complete Blender 5.2.5 LTS interface with the Atlas Dark theme. It is the mode for direct human authorship.

- From Creative Mode press `Ctrl+F10`, or press `Space`, type `/power` and press `Enter`.
- To go back, press `Ctrl+F10` again or click the `just create` button in Blender's top bar.
- To start in Power User Mode, start the program with the environment variable `ATLAS_START_MODE=power_user`.

The switch changes the layout and nothing in the scene. The open file, the objects and the selection are the same on both sides (`scripts/startup/atlas_omni/__init__.py:738-793`).

In Power User Mode the Omni Input bar and the ledger strip are not drawn, and `Space`, `D` and `L` are left to Blender. [Tutorial 2](docs/TUTORIAL_02_power_user_mode_and_back.md) covers the switch in both directions.

## Requirements

- **Operating system:** Linux on x86_64. The window check ran on Ubuntu 24.04. There is no Windows or macOS build.
- **Display:** X11 or Wayland, with Vulkan or OpenGL. The window check ran with Mesa's Lavapipe software Vulkan driver and no GPU. The build has not been run on a hardware GPU.
- **Fonts (optional):** `NotoSans-Regular.ttf` and `NotoSansMono-Regular.ttf` in `~/.local/share/atlas/fonts`, `~/.local/share/fonts/noto-core` or `/usr/share/fonts/truetype/noto`. Without them the bar uses Blender's default font.
- **Model server (optional):** a local `ingine-serve` from [atlas-ingine](https://github.com/Atlas3DSS/atlas-ingine). The default address is `http://127.0.0.1:8003`. Set `ATLAS_INGINE_URL` to use another address. See that repository for its hardware requirements.

### What runs with no model server

Everything on this list runs inside Blender and makes no network request:

- Creative Mode, Power User Mode and the switch between them.
- The Atlas Dark theme.
- The typed commands: `/power`, `/history`, `/audit`, `/repair`, `/keep`, `/discard`, `/hero`, `/freecam`, `/level`, `/meshmixer-mouse`, and the brush commands that start with `/brush`, `/hollow`, `/cut`, `/heal`, `/inspect`, `/stamp`, `/diag` or `/alpha`.
- The Verified Ledger store and its strip.
- The optional Free Camera (`Ctrl+Shift+F10`) and Level Horizon (`Ctrl+Alt+H`).

With no model server, a sentence that is not a command produces this message in the bar and changes nothing in the scene:

```
Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)
```

The fork also contains Python modules for a TRELLIS 3D generation loop, export bridges to other applications, rig checks and asset packs. In this build no key and no typed command calls them directly. They are callable from Python.

## Install from the release bundle

| | |
|---|---|
| File | `atlas-forge-5.2.5-linux-x64.tar.gz` |
| Size | 433,422,355 bytes (413.3 MiB) |
| sha256 | `70d7ecaf236fc8faa2fd7b2693a9cf62106ce51d85f2a84f739664030078f16d` |
| Download | the [Releases page](https://github.com/Atlas3DSS/atlas-forge/releases) of this repository |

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
   Output recorded for this bundle, with the lines for commit dates and compiler flags left out:
   ```
   Atlas Forge 5.2.5 LTS
   	build date: 2026-11-29
   	build time: 18:58:24
   	build hash: 5f2fd03c4701
   	build branch: main (modified)
   	build platform: Linux
   	build type: Release
   ```
   `atlas-forge --background --version | head -n 1` prints the one-line form, `Atlas Forge 5.2.5 LTS (hash 5f2fd03c4701 built 2026-11-29 18:58:24)`. The build hash is the upstream pin, because the program is built from the pinned source with the patch applied.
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

The bundle's `source/` folder holds the same patch as this repository, and its `atlas_omni` modules are the files under `scripts/` here; both were compared by sha256.

How this was checked: the archive's hash, size and layout were read from the archive itself, and all 38 entries of its `SHA256SUMS.txt` matched hashes recomputed from the archive. The installer's steps were read from [tools/package_release.py](tools/package_release.py), which writes `install.sh`. The installer and the program were not run for this page; the version output above is the maintainers' record. The release verification report for this bundle, which is not in this repository, records one installer run with `--prefix` set to a temporary folder, `--no-desktop` and `--hardlink`, ending in a passing self-check.

## Build from source

You need Linux x86_64, git with git-lfs, CMake, Ninja, GCC 14, and the development headers for EGL, xkbcommon, XInput2, Xfixes, Xrender and xf86vmode.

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

How this was checked: a recorded build used the configure options of step 4 with GCC 14 and no GPU, on an earlier state of this source, and completed 7,903 of 7,903 targets. That build took its headers from an unpacked package folder passed through `CMAKE_PREFIX_PATH`, `CMAKE_INCLUDE_PATH` and `CMAKE_LIBRARY_PATH`, and used ccache. Steps 1 and 2 on a fresh clone were not run for this page. The patch's new files are identical to the files under `scripts/` in this repository. [tools/build_linux_desktop_525.sh](tools/build_linux_desktop_525.sh) runs steps 4 to 6 with the same options, uses ccache when it is installed, and takes a header folder through the `SYSROOT` variable. It was not run for this page.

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

Two tests run inside the built program and were not run for this page:

```sh
atlas-forge -b --factory-startup --python tests/test_blender_headless_integration.py
CUDA_VISIBLE_DEVICES="" atlas-forge -b --factory-startup --python-exit-code 1 \
  --python tests/test_omni_brush_full_matrix_live.py -- --out-dir ./omni_brush_matrix_out
```

The second is the Omni-Brush test. A recorded run of it is in `docs/evidence/omni_brush_full_matrix_report.json`.

## The Verified Ledger strip

The Verified Ledger is a record of checkpoints kept beside your project. In this build a checkpoint is written by `/repair` and by the brush commands that change a mesh.

- **Show it:** press `L` in Creative Mode, or type `/history`. The strip is hidden at rest.
- **What it shows:** the label `VERIFIED LEDGER` and the last 8 checkpoints. Each has a square (filled for verified, outline for the other states), a two-digit sequence number and a label. A line under one entry marks the current head. An empty ledger shows `no checkpoints yet`.
- **Where it is stored:** for a saved file, in the folder `.atlas_ledger` next to the `.blend` file (`ledger.sqlite`, `ledger.jsonl`, `head.json` and `snapshots/`). For an unsaved file it is in Blender's temporary folder, so save the file first if you want to keep it.
- **How entries are protected:** checkpoints are only appended. Each one stores the SHA-256 of the previous entry and of its own content, and `verify_chain()` recomputes the chain.
- **What the strip does not do:** it is display only. Clicking a checkpoint, undo and redo through the ledger, and thumbnails are not in this build.

![The ledger strip along the bottom edge reading VERIFIED LEDGER, no checkpoints yet, with the input bar raised above it and two pills at the top right](docs/screenshots/blender_creative_revealed.png)

*The strip with an empty ledger. The two pills at the top right appear in this screenshot because the capture tool switched them on. No key or command shows them in this build.*

The receipt line in the bar is separate from the ledger. It is described in [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md#the-receipt-line). [Tutorial 3](docs/TUTORIAL_03_offline_commands_and_ledger.md) writes and checks a checkpoint.

## What does not work yet

Paths below are under `scripts/startup/atlas_omni/`.

Not working:

1. **Microphone.** Clicking the microphone glyph while the bar has focus changes the bar's label to `listening...` and its colour. No audio is captured and there is no speech recognition in the code (`__init__.py:832-839`, `__init__.py:582-584`).
2. **Reveal pills.** The code can draw pills at the top right (`all tools`, `free cam`, `level horizon`). There is no corner dwell, and no key or command in this build shows them (`__init__.py:607-640`; the property is only ever set to off, `__init__.py:788`).
3. **Free-form prompts.** With a model server running, a sentence that is not a command is sent to the server, and the first 80 characters of the reply are shown as a receipt. The reply is not executed. No scene change follows from it (`__init__.py:327-358`).
4. **Sketch strokes.** A stroke drawn with `D` stays on screen until the program closes. It is not sent with a prompt and no command clears it (`__init__.py:850-879`).
5. **References.** Dropping a file on the window does nothing. `Ctrl+V` pastes clipboard text into the bar and nothing else (`__init__.py:829-831`).
6. **Receipts are not checks.** The receipt line shows a filled square and fixed text for every handled command, including when the command found nothing to act on (`__init__.py:314-325`). Only the ledger strip shows recorded checkpoints.
7. **Render and media features that are off in this build.** Cycles renders on the CPU only: CUDA, OptiX, HIP and oneAPI are off, and so is OSL. Audio (Audaspace, OpenAL, PulseAudio, JACK, SDL, libsndfile), FFmpeg video, OpenXR and 3D mouse (NDOF) input are off.
8. **Other platforms.** Linux x86_64 only.
9. **The mode is not remembered.** Each start goes to Creative Mode unless `ATLAS_START_MODE` or the user token file says otherwise (`__init__.py:1245`).
10. **`/hero` discards the open scene.** It resets Blender to an empty factory scene before building its demonstration scene, without asking (`hero_scene.py:351`).
11. **TRELLIS.** The model weights are not included. Setting up the worker in `workers/trellis_mit/` is not covered by this documentation.
12. **Omni-Brush from the input bar.** A typed brush command acts at the origin of the active object and cannot be aimed (`__init__.py:1021-1045`). Strokes along a path, alpha stamps, the TRELLIS weld and candidate forking are Python calls with no key or typed command. A line starting with `/alpha` runs a generic carve.
13. **Omni-Brush and the ledger.** A brush command that moves nothing still writes a verified checkpoint. No command restores a mesh from a checkpoint. The 1.2 mm wall floor is a default that the typed line can lower, and it does not limit the thickness of raised relief.

Not tested:

14. **Software renderer only.** The window check ran at 1440 x 900 under a virtual display (Xvfb) with Mesa Lavapipe. There has been no session on a physical display, no long session, and no run on a hardware GPU.
15. **Key presses.** The maintainers tested the keys with real key events under a virtual display: `Space` focusing the bar, typing, `Esc`, `L`, `Ctrl+F10`, and `Space` in Power User Mode playing animation as upstream does. That test's script and output are not in this repository, and it was not repeated for this page. The recorded window check sets each state from a script and sends no key event. No key has been pressed in a session on a physical display.
16. **Typed commands in a window.** Four Free Camera commands were exercised in the program in background mode. The brush commands were exercised in stock Blender 4.0.2 with these modules. The other commands were read from code. None was typed into the bar of a window.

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

## Repository layout

| Path | Contents |
|---|---|
| `scripts/startup/atlas_omni/` | The 13 Python modules and `data/atlas_ui_schema.json` |
| `scripts/presets/interface_theme/Atlas_Dark.xml` | The theme preset |
| `source/` | The patch over upstream and `UPSTREAM_PIN.json` |
| `workers/trellis_mit/` | The TRELLIS worker, a separate program |
| `contracts/` | JSON schemas for the interfaces to other programs |
| `tools/` | Build, packaging, bundle verification, capture, pixel comparison and contact sheet scripts |
| `tests/` | Unit tests and two tests that run inside the built program |
| `examples/atlas_ui.user.example.json` | An example user token file |
| `branding/` | The desktop entry template and icon |
| `docs/` | This documentation, `evidence/` and `screenshots/` |

## Documentation

- [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md): the two modes as built, every key and command with file and line, and the test evidence.
- [docs/OMNI_BRUSH_TUTORIAL.md](docs/OMNI_BRUSH_TUTORIAL.md): every brush, the typed forms that work, the checks, forking, and the recorded test run.
- [docs/TUTORIAL_01_first_session.md](docs/TUTORIAL_01_first_session.md): first start, the input bar, the ledger strip.
- [docs/TUTORIAL_02_power_user_mode_and_back.md](docs/TUTORIAL_02_power_user_mode_and_back.md): the full Blender interface and the way back.
- [docs/TUTORIAL_03_offline_commands_and_ledger.md](docs/TUTORIAL_03_offline_commands_and_ledger.md): commands that need no model server, and a ledger checkpoint.

## Related

- [atlas-ingine](https://github.com/Atlas3DSS/atlas-ingine): the engine repository. `ingine-serve`, the optional local model server, comes from it.
- [ZERO_CHROME_AGENTIC_UX.md](https://github.com/Atlas3DSS/atlas-ingine/blob/main/docs/ZERO_CHROME_AGENTIC_UX.md) in atlas-ingine: the design document for the two modes across Atlas applications. It refers to this fork by an earlier name, Blender by Atlas (Alpha), and it specifies more than this build does. [docs/ZERO_CHROME.md](docs/ZERO_CHROME.md#design-document-and-code) lists the differences.
- [Switchboard](https://github.com/Atlas3DSS/switchboard): its web interface has the same two modes on the same key.
