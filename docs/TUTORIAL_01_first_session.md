# Tutorial 1: a first session

This tutorial starts Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), and uses the input bar and the Verified Ledger strip. It needs no model server and no network.

Citations are `file:line` in `scripts/startup/atlas_omni/`. Install steps are in the [README](../README.md#install-from-the-release-bundle).

## Before you start

- Atlas Forge is installed and `~/.local/bin/atlas-forge` exists.
- Nothing else is needed. If a model server is running, step 8 gives a different result, which the step describes.

## Steps

1. **Start the program.**
   ```sh
   ~/.local/bin/atlas-forge
   ```
   Result: one 3D viewport fills the window. Blender's menus, panels and status bar are hidden. Grid, axes and gizmos are off. The viewport looks through the scene's camera at Blender's default scene. The Omni Input bar is at the bottom centre with the text `say it, type it, sketch it, or drop a reference` and a microphone glyph (`__init__.py:1232-1254`, `__init__.py:764-776`, `__init__.py:529-604`).

   ![Creative Mode at rest](screenshots/blender_creative_mode.png)

   *The layout you should see. The screenshot shows a demonstration scene; your first start shows Blender's default scene.*

2. **Look around.** Orbit, pan and zoom with the mouse as in Blender. The fork does not change viewport navigation unless you switch Free Camera on ([Tutorial 2](TUTORIAL_02_power_user_mode_and_back.md), step 6).

3. **Press `Space`.** Result: the bar's border changes to the focus colour and a blinking cursor appears. The bar now receives everything you type (`__init__.py:1318`, `__init__.py:806-813`, `__init__.py:589-592`).

4. **Type `/audit` and press `Enter`.** Result: the active mesh, which is the default cube, is audited. For 2.6 seconds the bar shows a filled square, the number `01` and the text `audited active mesh`. Nothing in the scene changes (`__init__.py:248-250`, `__init__.py:911-931`, `__init__.py:314-325`).

5. **Press `L`.** Result: a strip appears along the bottom edge with the label `VERIFIED LEDGER` and the text `no checkpoints yet`. The bar moves up by the height of the strip. An audit does not write a checkpoint, so the ledger is still empty (`__init__.py:1320`, `__init__.py:882-896`, `__init__.py:496-507`, `__init__.py:535`).

6. **Press `L` again.** Result: the strip is hidden and the bar returns to its place.

7. **Press `Space`, type `/history` and press `Enter`.** Result: the strip appears again. This is the typed form of `L`. Press `L` to hide it (`__init__.py:242-244`).

8. **Press `Space`, type `make the cube taller` and press `Enter`.** This text is not a command, so it is treated as a free-form prompt (`__init__.py:327-358`).
   - **With no model server:** the bar shows `working: make the cube taller`, and within about two seconds it shows `Omni engine offline at http://127.0.0.1:8003 (start ingine-serve)` in the error colour. The cube is unchanged. The message stays until you press `Space` again.
   - **With a model server running:** the bar shows the first 80 characters of the server's reply as a receipt. The cube is unchanged in this case too. This build does not carry out replies.
   - **Offline alternative:** use the typed commands. [Tutorial 3](TUTORIAL_03_offline_commands_and_ledger.md) goes through them.

9. **Press `Space`, type a few letters, then press `Esc`.** Result: the bar loses focus. The letters stay in the bar. Press `Space` again to continue typing, and use `Backspace` to remove them (`__init__.py:816-820`, `__init__.py:827-828`).

10. **Optional: draw a sketch stroke.** Hold `D`, press the left mouse button, drag, and release. Result: a line in the accent colour is drawn over the viewport. The stroke is not sent anywhere and no command removes it. It stays until you close the program, so skip this step if you want a clean view (`__init__.py:1319`, `__init__.py:850-879`, `__init__.py:484-493`).

11. **Close the program.** Close the window, or switch to Power User Mode with `Ctrl+F10` and use Blender's File menu.

## If something differs

- **The full Blender interface appears at start.** The environment variable `ATLAS_START_MODE` or `ATLAS_NO_AUTO_CREATIVE` may be set, or a user token file sets another start mode. Press `Ctrl+F10` to enter Creative Mode.
- **Step 4 shows the receipt but you had no mesh selected.** The receipt text is fixed. It does not confirm that an audit ran.

## How these steps were checked

Steps 1 to 11 were read from code at the lines cited. The layout of step 1 and the strip of step 5 match screenshots taken under a virtual display, where a script set each state; the automatic start into Creative Mode was switched off for that capture. The maintainers tested `Space`, typing, `Esc`, `L` and `Ctrl+F10` with real key events under a virtual display; that test is not in this repository. No key press and no typed text was exercised for this page, and none on a physical display. Step 8 with a running model server was not exercised.
