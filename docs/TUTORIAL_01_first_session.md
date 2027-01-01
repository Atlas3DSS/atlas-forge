# Tutorial 1: a first session

This tutorial starts Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), and uses the input bar and the Verified Ledger strip. It needs no model server and no network.

Function and class names in brackets are in `scripts/startup/atlas_omni/__init__.py`. Install steps are in the [README](../README.md#install-from-the-release-bundle).

## Before you start

- Atlas Forge is installed and `~/.local/bin/atlas-forge` exists.
- Nothing else is needed. If a model server is running, step 8 gives a different result, which the step describes.

## Steps

1. **Start the program.**
   ```sh
   ~/.local/bin/atlas-forge
   ```
   Result: one 3D viewport fills the window. Blender's menus, panels and status bar are hidden. Grid, axes and gizmos are off. The viewport looks through the scene's camera at Blender's default scene. The Omni Input bar is at the bottom centre with the text `say it, type it, sketch it, or drop a reference` and a microphone glyph (`_deferred_gui_bootstrap`, `ATLAS_OT_mode_toggle`, `_draw_hud`).

   ![Creative Mode at rest](screenshots/blender_creative_mode.png)

   *The layout you should see. The screenshot shows a demonstration scene; your first start shows Blender's default scene.*

2. **Look around.** Orbit, pan and zoom with the mouse as in Blender. The fork does not change viewport navigation unless you switch Free Camera on ([Tutorial 2](TUTORIAL_02_power_user_mode_and_back.md), step 6).

3. **Press `Space`.** Result: the bar's border changes to the focus colour and a blinking cursor appears. The bar now receives everything you type (`ATLAS_OT_omni_focus`).

4. **Type `/audit` and press `Enter`.** Result: the active mesh, which is the default cube, is audited. For 2.6 seconds the bar shows a filled square, the number `00` and a text that starts `Audit Cube: manifold=True watertight=True islands=0 min_wall_mm=2000.0`; the bar cuts it off after 72 characters. Nothing in the scene changes (`ATLAS_OT_audit_mesh`, `_submit_omni_prompt`).

5. **Press `L`.** Result: a strip appears along the bottom edge with the label `VERIFIED LEDGER` and the text `no checkpoints yet`. The bar moves up by the height of the strip. An audit does not write a checkpoint, so the ledger is still empty, and the `00` of step 4 was the number of checkpoints (`ATLAS_OT_toggle_ledger`).

6. **Press `L` again.** Result: the strip is hidden and the bar returns to its place.

7. **Press `Space`, type `/history` and press `Enter`.** Result: the strip appears again. This is the typed form of `L`. Press `L` to hide it.

8. **Press `Space`, type `make the cube taller` and press `Enter`.** This text is not a command, so it is treated as a free-form prompt (`_submit_omni_prompt`).
   - **With no model server:** the bar shows `working: make the cube taller`, and within about two seconds it shows `Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)` in the error colour. The cube is unchanged. The message stays until you press `Space` again.
   - **With a model server running:** the bar shows the first 80 characters of the server's reply as a receipt. The cube is unchanged in this case too. This build does not carry out replies.
   - **Offline alternative:** use the typed commands. [Tutorial 3](TUTORIAL_03_offline_commands_and_ledger.md) goes through them.

9. **Press `Space`, type a few letters, then press `Esc`.** Result: the bar loses focus. The letters stay in the bar. Press `Space` again to continue typing, and use `Backspace` to remove them.

10. **Optional: draw a sketch stroke.** Hold `D`, press the left mouse button, drag, and release. Result: a line in the accent colour is drawn over the viewport. The stroke is not sent anywhere. It aims the next brush or fork command, which removes it; no other command does. Skip this step if you want a clean view (`ATLAS_OT_omni_sketch`, `_resolve_omni_target`).

11. **Close the program.** Close the window, or switch to Power User Mode with `Ctrl+F10` and use Blender's File menu.

## If something differs

- **The full Blender interface appears at start.** The environment variable `ATLAS_START_MODE` or `ATLAS_NO_AUTO_CREATIVE` may be set, or a user token file sets another start mode. Press `Ctrl+F10` to enter Creative Mode.
- **Step 4 shows `Select a mesh object to audit` in the error colour.** No mesh was the active object. The message stays until you press `Space`.

## How these steps were checked

The texts of steps 4 and 8 (with no server) were produced by passing the lines to the command function in background mode, with the program from the release bundle. The layout of step 1 and the strip of step 5 match screenshots taken under a virtual display, where a script set each state; the automatic start into Creative Mode was switched off for that capture. `Space`, typing, `Esc`, one `D` stroke, `L` and `Ctrl+F10` were sent as X11 key and mouse events to a window under a virtual display by `tests/test_x11_space_keymap.py`; its recorded output is [evidence/x11_space_keymap_report.json](evidence/x11_space_keymap_report.json). The other steps were read from code. Nothing was run on a physical display, and step 8 with a running model server was not exercised.
