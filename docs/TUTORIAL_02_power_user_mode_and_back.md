# Tutorial 2: Power User Mode and back

This tutorial switches Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), from Creative Mode to the complete Blender interface and back. Power User Mode is the mode for direct human authorship: you work with Blender's own tools. It needs no model server.

Citations are `file:line` in `scripts/startup/atlas_omni/`.

## Steps

1. **Start in Creative Mode.** Start the program as in [Tutorial 1](TUTORIAL_01_first_session.md), step 1.

2. **Press `Ctrl+F10`.** Result: the complete Blender interface returns in the Atlas Dark theme, with the layout Blender had before Creative Mode. Overlays and gizmos return to the values they had before. The Omni Input bar is no longer drawn (`__init__.py:1308-1317`, `__init__.py:738-793`).

   ![Power User Mode](screenshots/blender_power_user_mode.png)

   *Power User Mode with a demonstration scene: top bar, 3D viewport, Outliner, Properties editor, Timeline and status bar.*

3. **Find what the fork adds to this interface.**
   - A `just create` button in the top bar (`__init__.py:719-730`).
   - A `Free Cam` toggle in the 3D viewport header, with a small arrow that opens a popover (`__init__.py:691-702`).

4. **Work in Blender.** Every Blender tool, editor and key is available. `Space`, `D` and `L` belong to Blender in this mode, because the fork's operators for those keys decline outside Creative Mode (`__init__.py:802-804`, `__init__.py:856-858`, `__init__.py:888-890`).

5. **Note two things the switch leaves behind.**
   - The 3D viewport is still in camera view. Leave it with Blender's View menu or by orbiting.
   - The camera frame border is switched back on, but its opacity was set to 0 on the way into Creative Mode and is not set back (`__init__.py:773`, `__init__.py:784-785`). To see the border again, raise the passepartout value in the camera's Viewport Display settings.

6. **Optional: try Free Camera.** Press `Ctrl+Shift+F10`, or click `Free Cam` in the viewport header. Result: Blender's orbit method changes to Trackball and orbiting pivots on the surface under the pointer. Press `Ctrl+Alt+H` to remove roll from the view. Press `Ctrl+Shift+F10` again to restore the previous orbit settings. The choice is saved and applied at the next start (`__init__.py:675-677`, `free_camera.py:327-397`).

7. **Go back to Creative Mode.** Click `just create`, or press `Ctrl+F10`. Result: one 3D viewport fills the window again and the bar is back at the bottom centre. The ledger strip is hidden after every switch (`__init__.py:786-789`).

8. **Switch by typing.** In Creative Mode press `Space`, type `/power` and press `Enter`. Result: the same switch as `Ctrl+F10`. The words `all tools` do the same (`__init__.py:239-241`).

9. **Start directly in Power User Mode.**
   ```sh
   ATLAS_START_MODE=power_user ~/.local/bin/atlas-forge
   ```
   Result: the program starts with the complete interface and the theme. `Ctrl+F10` enters Creative Mode (`__init__.py:1245-1246`).

10. **Optional: make Power User Mode the default, or change the mode key.** Create the file `atlas/atlas_ui.user.json` in Blender's user configuration folder. To find that folder, run `bpy.utils.user_resource('CONFIG')` in Blender's Python console. Example content:
    ```json
    {
      "modes": { "default": "power_user" },
      "keybinds": { "mode_toggle": "Ctrl+Shift+F11" }
    }
    ```
    Restart the program. Result: it starts in Power User Mode, and `Ctrl+Shift+F11` switches modes in place of `Ctrl+F10`. Delete the file to return to the shipped defaults (`__init__.py:116-136`, `__init__.py:1309-1317`, `atlas_tokens.py:98-115`). A longer example is in [examples/atlas_ui.user.example.json](../examples/atlas_ui.user.example.json).

## If something differs

- **`Ctrl+F10` reports `Creative Mode requires a 3D viewport in this window`.** The window has no 3D viewport. Change one editor to a 3D viewport and press the key again (`__init__.py:748-750`).
- **Saving a file.** Switch to Power User Mode before you save. Saving while in Creative Mode was not exercised.

## How these steps were checked

The mode switch in both directions (steps 2 and 7) was exercised under a virtual display by a script that called the mode operator; the screenshots show one viewport in Creative Mode and the complete interface, with the `just create` button and the `Free Cam` control, in Power User Mode. Free Camera on and off, Level Horizon and the saving of the choice across a restart (step 6) were exercised in background mode. The maintainers tested `Ctrl+F10` with a real key event under a virtual display; that test is not in this repository. The key presses, the button click, the typed command of step 8, the environment variable of step 9 and the token file of step 10 were read from code at the lines cited and not exercised for this page. Step 5 was read from code.
