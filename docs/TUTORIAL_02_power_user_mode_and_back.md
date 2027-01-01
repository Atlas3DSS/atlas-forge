# Tutorial 2: Power User Mode and back

This tutorial switches Atlas Forge, a fork of Blender 5.2.5 LTS (not an official Blender Foundation release), from Creative Mode to the complete Blender interface and back. Power User Mode is the mode for direct human authorship: you work with Blender's own tools. It needs no model server.

Function and class names in brackets are in `scripts/startup/atlas_omni/__init__.py` unless another file is named.

## Steps

1. **Start in Creative Mode.** Start the program as in [Tutorial 1](TUTORIAL_01_first_session.md), step 1.

2. **Press `Ctrl+F10`.** Result: the complete Blender interface returns in the Atlas Dark theme, with the layout Blender had before Creative Mode. Overlays and gizmos return to the values they had before. The Omni Input bar is no longer drawn (`ATLAS_OT_mode_toggle`).

   ![Power User Mode](screenshots/blender_power_user_mode.png)

   *Power User Mode with a demonstration scene: top bar, 3D viewport, Outliner, Properties editor, Timeline and status bar.*

3. **Find what the fork adds to this interface.**
   - A `just create` button in the top bar (`_draw_topbar_just_create`).
   - A `Free Cam` toggle in the 3D viewport header, with a small arrow that opens a popover (`_draw_view3d_header_free_camera`).
   - The application menu at the left of the top bar, labelled `Atlas Forge` and drawn without the upstream logo (`_draw_atlas_editor_menus`).

4. **Work in Blender.** Every Blender tool, editor and key is available. `Space`, `D` and `L` belong to Blender in this mode, because the fork's operators for those keys decline outside Creative Mode (the `poll` methods of `ATLAS_OT_omni_focus`, `ATLAS_OT_omni_sketch` and `ATLAS_OT_toggle_ledger`).

5. **Note two things the switch leaves behind.**
   - The 3D viewport is still in camera view. Leave it with Blender's View menu or by orbiting.
   - The camera frame border is switched back on, but its opacity was set to 0 on the way into Creative Mode and is not set back (`ATLAS_OT_mode_toggle`). To see the border again, raise the passepartout value in the camera's Viewport Display settings.

6. **Optional: try Free Camera.** Press `Ctrl+Shift+F10`, or click `Free Cam` in the viewport header. Result: Blender's orbit method changes to Trackball and its depth navigation preference (`use_mouse_depth_navigate`) is switched on. Press `Ctrl+Alt+H` to remove roll from the view. Press `Ctrl+Shift+F10` again to restore the previous orbit settings. The choice is saved and applied at the next start (`apply_free_camera_state` in `free_camera.py`).

7. **Go back to Creative Mode.** Click `just create`, or press `Ctrl+F10`. Result: one 3D viewport fills the window again and the bar is back at the bottom centre. The ledger strip is hidden after every switch.

8. **Switch by typing.** In Creative Mode press `Space`, type `/power` and press `Enter`. Result: the same switch as `Ctrl+F10`. The words `all tools` do the same (`_execute_local_prompt`).

9. **Start directly in Power User Mode.**
   ```sh
   ATLAS_START_MODE=power_user ~/.local/bin/atlas-forge
   ```
   Result: the program starts with the complete interface and the theme. `Ctrl+F10` enters Creative Mode (`_deferred_gui_bootstrap`).

10. **Optional: make Power User Mode the default, or change the mode key.** Create the file `atlas/atlas_ui.user.json` in Blender's user configuration folder. To find that folder, run `bpy.utils.user_resource('CONFIG')` in Blender's Python console. Example content:
    ```json
    {
      "modes": { "default": "power_user" },
      "keybinds": { "mode_toggle": "Ctrl+Shift+F11" }
    }
    ```
    Restart the program. Result: it starts in Power User Mode, and `Ctrl+Shift+F11` switches modes in place of `Ctrl+F10`. Delete the file to return to the shipped defaults (`load_tokens`, `register`; `resolve` in `atlas_tokens.py`). A longer example is in [examples/atlas_ui.user.example.json](../examples/atlas_ui.user.example.json).

## If something differs

- **`Ctrl+F10` reports `Creative Mode requires a 3D viewport in this window`.** The window has no 3D viewport. Change one editor to a 3D viewport and press the key again.
- **Saving a file.** Switch to Power User Mode before you save. Saving while in Creative Mode was not exercised.

## How these steps were checked

The mode switch in both directions (steps 2 and 7) was exercised under a virtual display by a script that called the mode operator; the screenshots show one viewport in Creative Mode and the complete interface, with the `just create` button and the `Free Cam` control, in Power User Mode. `Ctrl+F10` was also sent as an X11 key event to a window under a virtual display by `tests/test_x11_space_keymap.py`; [evidence/x11_space_keymap_report.json](evidence/x11_space_keymap_report.json) records the switch to Power User Mode with four editors. Free Camera on and off, Level Horizon and the saving of the choice across a restart (step 6) were exercised in background mode ([evidence/free_camera_live_525_report.json](evidence/free_camera_live_525_report.json)). The button click, the typed command of step 8, the environment variable of step 9, the token file of step 10 and step 5 were read from code and not exercised. Nothing was run on a physical display.
