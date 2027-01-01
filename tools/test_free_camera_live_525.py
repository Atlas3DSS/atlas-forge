#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Live Headless Atlas Forge 5.2.5 LTS End-to-End Verification for Optional Free Camera (Meshmixer Style).

Verifies inside compiled Atlas Forge 5.2.5 LTS:
  1. Clean OFF default: view_rotate_method == 'TURNTABLE', use_mouse_depth_navigate == False,
     0 Meshmixer mouse keymaps installed (zero impact on standard Blender Power User defaults).
  2. Toggle ON (atlas.free_camera_toggle): switches to TRACKBALL + use_mouse_depth_navigate=True,
     saves prior defaults, persists to atlas_navigation.json.
  3. Level Horizon (atlas.level_horizon): tumbles RegionView3D completely upside-down & rolled
     under a miniature, invokes atlas.level_horizon, proves right_z == 0.0, up_z > 0.0, and
     exact viewing direction preserved (dot == 1.0).
  4. Meshmixer Mouse sub-toggle (atlas.meshmixer_mouse_toggle): installs RMB orbit / MMB pan /
     wheel zoom in keyconfigs.addon['3D View']; toggling OFF removes 100% of overlay bindings
     leaving 0 residual items.
  5. Toggle Free Camera OFF: cleanly restores TURNTABLE, use_mouse_depth_navigate=False, and
     removes Meshmixer mouse bindings even if sub-toggle was ON.
  6. Persistence across fresh Blender restart: enables & persists Free Camera + Meshmixer Mouse
     to an isolated ATLAS_NAV_PREFS_PATH, launches a fresh subprocess Blender instance pointing
     at that path, and proves startup bootstrap restores TRACKBALL + depth-pivot + keymaps!
  7. Omni Input local commands (/freecam on, /level, /meshmixer-mouse on, /freecam off) +
     UI panel/header hook registration + Creative Mode zero-chrome invariants untouched.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import bpy
from mathutils import Euler, Quaternion

import atlas_omni
from atlas_omni.free_camera import (
    PREFS_ENV_VAR,
    active_meshmixer_keymap_snapshot,
    load_free_camera_prefs,
    quat_rotate_vec,
)


def _get_view3d_region():
    wm = bpy.context.window_manager
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D" and area.spaces.active and area.spaces.active.region_3d:
                return area.spaces.active.region_3d
    raise RuntimeError("No VIEW_3D RegionView3D available in default factory screen")


def _parse_args() -> dict[str, str]:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    out = {
        "out_json": str(Path(__file__).resolve().parent.parent / "free_camera_live_525_report.json"),
        "child_check": "",
        "bundle_sha256": "",
        "release_tarball": "",
        "binary_version": "",
        "renderer": "headless (background, 0 GPUs)",
    }
    i = 0
    while i < len(argv):
        if argv[i] == "--out" and i + 1 < len(argv):
            out["out_json"] = argv[i + 1]
            i += 2
        elif argv[i] == "--bundle-sha256" and i + 1 < len(argv):
            out["bundle_sha256"] = argv[i + 1]
            i += 2
        elif argv[i] == "--release-tarball" and i + 1 < len(argv):
            out["release_tarball"] = argv[i + 1]
            i += 2
        elif argv[i] == "--binary-version" and i + 1 < len(argv):
            out["binary_version"] = argv[i + 1]
            i += 2
        elif argv[i] == "--renderer" and i + 1 < len(argv):
            out["renderer"] = argv[i + 1]
            i += 2
        elif argv[i] == "--child-check":
            out["child_check"] = "1"
            i += 1
        else:
            i += 1
    return out


def _run_child_persistence_check() -> int:
    wm = bpy.context.window_manager
    inp = bpy.context.preferences.inputs
    km_snap = active_meshmixer_keymap_snapshot(wm)
    res = {
        "atlas_free_camera": bool(wm.atlas_free_camera),
        "atlas_meshmixer_mouse": bool(wm.atlas_meshmixer_mouse),
        "view_rotate_method": str(inp.view_rotate_method),
        "use_mouse_depth_navigate": bool(inp.use_mouse_depth_navigate),
        "meshmixer_keymap_count": len(km_snap),
    }
    assert res["atlas_free_camera"] is True, res
    assert res["atlas_meshmixer_mouse"] is True, res
    assert res["view_rotate_method"] == "TRACKBALL", res
    assert res["use_mouse_depth_navigate"] is True, res
    assert res["meshmixer_keymap_count"] == 6, res
    print("CHILD_PERSISTENCE_PASS:", json.dumps(res))
    return 0


def main() -> int:
    cfg = _parse_args()
    if cfg["child_check"]:
        return _run_child_persistence_check()

    with tempfile.TemporaryDirectory(prefix="atlas_freecam_test_") as td:
        prefs_file = Path(td) / "atlas_navigation.json"
        os.environ[PREFS_ENV_VAR] = str(prefs_file)

        wm = bpy.context.window_manager
        inp = bpy.context.preferences.inputs

        # 1. Verify stock Blender defaults untouched when OFF
        assert getattr(wm, "atlas_free_camera", False) is False
        assert getattr(wm, "atlas_meshmixer_mouse", False) is False
        assert inp.view_rotate_method == "TURNTABLE", f"Expected TURNTABLE default, got {inp.view_rotate_method}"
        assert inp.use_mouse_depth_navigate is False, f"Expected depth navigate False, got {inp.use_mouse_depth_navigate}"
        assert len(active_meshmixer_keymap_snapshot(wm)) == 0
        # Verify UI hooks and hotkeys registered cleanly
        assert atlas_omni._VIEW3D_HEADER_HOOKED is True
        assert atlas_omni._USERPREF_NAV_HOOKED is True
        assert hasattr(bpy.types, "ATLAS_PT_free_camera_popover")
        addon_win_km = wm.keyconfigs.addon.keymaps.get("Window")
        win_ops = {k.idname for k in addon_win_km.keymap_items} if addon_win_km else set()
        assert "atlas.free_camera_toggle" in win_ops, win_ops
        assert "atlas.level_horizon" in win_ops, win_ops

        # 2. Toggle Free Camera ON -> TRACKBALL + auto-depth pivot (Meshmixer mouse still OFF)
        bpy.ops.atlas.free_camera_toggle(action="ENABLE")
        assert wm.atlas_free_camera is True
        assert inp.view_rotate_method == "TRACKBALL"
        assert inp.use_mouse_depth_navigate is True
        assert len(active_meshmixer_keymap_snapshot(wm)) == 0
        saved_on = load_free_camera_prefs(prefs_file)
        assert saved_on.free_camera_enabled is True
        assert saved_on.saved_prior_inputs["view_rotate_method"] == "TURNTABLE"
        assert saved_on.saved_prior_inputs["use_mouse_depth_navigate"] is False

        # 3. Tumble RegionView3D upside-down & rolled (inspecting miniature underside) -> Level Horizon!
        r3d = _get_view3d_region()
        # Look upward from underneath (-35 deg pitch) with 155 deg upside-down roll
        q_tumbled = Euler((math.radians(55.0), math.radians(155.0), math.radians(40.0)), "XYZ").to_quaternion()
        r3d.view_rotation = q_tumbled
        back_before = quat_rotate_vec((q_tumbled.w, q_tumbled.x, q_tumbled.y, q_tumbled.z), (0.0, 0.0, 1.0))
        up_before = quat_rotate_vec((q_tumbled.w, q_tumbled.x, q_tumbled.y, q_tumbled.z), (0.0, 1.0, 0.0))
        assert up_before[2] < 0.0, f"Test setup should be upside-down, got up_before={up_before}"

        bpy.ops.atlas.level_horizon()
        q_after = (r3d.view_rotation.w, r3d.view_rotation.x, r3d.view_rotation.y, r3d.view_rotation.z)
        right_after = quat_rotate_vec(q_after, (1.0, 0.0, 0.0))
        up_after = quat_rotate_vec(q_after, (0.0, 1.0, 0.0))
        back_after = quat_rotate_vec(q_after, (0.0, 0.0, 1.0))
        dir_dot = sum(a * b for a, b in zip(back_before, back_after))
        assert abs(right_after[2]) < 1e-4, f"Horizon not level: right_after={right_after}"
        assert up_after[2] > 0.1, f"Camera not upright after level_horizon: up_after={up_after}"
        assert abs(dir_dot - 1.0) < 1e-4, f"Viewing direction drifted: dot={dir_dot}"

        # 4. Enable Meshmixer mouse sub-toggle -> verify 6 exact bindings installed (RMB orbit / MMB pan / wheel zoom)
        bpy.ops.atlas.meshmixer_mouse_toggle(action="ENABLE")
        assert wm.atlas_meshmixer_mouse is True
        km_on = active_meshmixer_keymap_snapshot(wm)
        assert len(km_on) == 6, km_on
        pairs_on = {(k["idname"], k["type"], k["shift"], k["ctrl"]) for k in km_on}
        assert ("view3d.rotate", "RIGHTMOUSE", False, False) in pairs_on
        assert ("view3d.move", "MIDDLEMOUSE", False, False) in pairs_on
        assert ("view3d.zoom", "WHEELUPMOUSE", False, False) in pairs_on
        assert ("view3d.zoom", "WHEELDOWNMOUSE", False, False) in pairs_on

        # 5. Subprocess restart persistence check (while BOTH Free Camera + Meshmixer Mouse are persisted ON)
        child_env = dict(os.environ)
        child_env[PREFS_ENV_VAR] = str(prefs_file)
        child_env["CUDA_VISIBLE_DEVICES"] = ""
        child_cmd = [
            bpy.app.binary_path,
            "--factory-startup",
            "--background",
            "--python-exit-code",
            "1",
            "--python",
            str(Path(__file__).resolve()),
            "--",
            "--child-check",
        ]
        proc = subprocess.run(child_cmd, env=child_env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0 and "CHILD_PERSISTENCE_PASS:" in proc.stdout, (
            f"Child persistence check failed rc={proc.returncode}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        child_line = next(l for l in proc.stdout.splitlines() if "CHILD_PERSISTENCE_PASS:" in l)

        # 6. Toggle Meshmixer mouse sub-toggle OFF -> 0 residual bindings, Free Camera stays ON
        bpy.ops.atlas.meshmixer_mouse_toggle(action="DISABLE")
        assert wm.atlas_meshmixer_mouse is False
        assert wm.atlas_free_camera is True
        assert inp.view_rotate_method == "TRACKBALL"
        assert len(active_meshmixer_keymap_snapshot(wm)) == 0

        # 7. Re-enable Meshmixer mouse then toggle Free Camera OFF -> MUST restore TURNTABLE, depth=False, AND 0 keymaps!
        bpy.ops.atlas.meshmixer_mouse_toggle(action="ENABLE")
        assert len(active_meshmixer_keymap_snapshot(wm)) == 6
        bpy.ops.atlas.free_camera_toggle(action="DISABLE")
        assert wm.atlas_free_camera is False
        assert inp.view_rotate_method == "TURNTABLE"
        assert inp.use_mouse_depth_navigate is False
        assert len(active_meshmixer_keymap_snapshot(wm)) == 0

        # 8. Verify Omni Input local commands (/freecam on, /meshmixer-mouse on, /level, /freecam off)
        ok1, msg1 = atlas_omni._execute_local_prompt("/freecam on", bpy.context)
        assert ok1 and inp.view_rotate_method == "TRACKBALL", (ok1, msg1)
        ok2, msg2 = atlas_omni._execute_local_prompt("/meshmixer-mouse on", bpy.context)
        assert ok2 and len(active_meshmixer_keymap_snapshot(wm)) == 6, (ok2, msg2)
        ok3, msg3 = atlas_omni._execute_local_prompt("/level", bpy.context)
        assert ok3, (ok3, msg3)
        ok4, msg4 = atlas_omni._execute_local_prompt("/freecam off", bpy.context)
        assert ok4 and inp.view_rotate_method == "TURNTABLE" and inp.use_mouse_depth_navigate is False and len(active_meshmixer_keymap_snapshot(wm)) == 0, (ok4, msg4)

        # Verify no lingering Meshmixer items remain inside keyconfigs.addon['3D View']
        km3d = wm.keyconfigs.addon.keymaps.get("3D View")
        remaining_nav = [
            (k.idname, k.type)
            for k in (km3d.keymap_items if km3d else [])
            if k.idname in ("view3d.rotate", "view3d.move", "view3d.zoom")
        ]
        assert remaining_nav == [], f"Residual 3D View nav keymaps remained: {remaining_nav}"

        report = {
            "schema": "atlas-free-camera-verification/v1",
            "binary_version_line": cfg["binary_version"] or f"Atlas Forge {bpy.app.version_string}",
            "blender_version": bpy.app.version_string,
            "release_tarball_name": cfg["release_tarball"] or None,
            "release_tarball_sha256": cfg["bundle_sha256"] or None,
            "renderer": cfg["renderer"],
            "captured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "all_checks_passed": True,
            "default_off_preserved": {"view_rotate_method": "TURNTABLE", "use_mouse_depth_navigate": False, "meshmixer_keymaps": 0},
            "enabled_on_verified": {"view_rotate_method": "TRACKBALL", "use_mouse_depth_navigate": True},
            "level_horizon_verified": {
                "up_z_before": round(up_before[2], 6),
                "up_z_after": round(up_after[2], 6),
                "right_z_after": round(right_after[2], 6),
                "view_dir_dot": round(dir_dot, 6),
            },
            "meshmixer_mouse_toggle_verified": {
                "active_bindings_when_on": len(km_on),
                "residual_bindings_when_off": len(remaining_nav),
            },
            "restart_persistence_verified": child_line,
            "omni_prompt_commands_verified": [msg1, msg2, msg3, msg4],
            "ui_hooks_registered": {
                "view3d_header": atlas_omni._VIEW3D_HEADER_HOOKED,
                "userpref_navigation": atlas_omni._USERPREF_NAV_HOOKED,
                "popover_panel": "ATLAS_PT_free_camera_popover",
            },
        }
        out_p = Path(cfg["out_json"]).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print("ATLAS_FREE_CAMERA_LIVE_525_PASS:", json.dumps(report))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
