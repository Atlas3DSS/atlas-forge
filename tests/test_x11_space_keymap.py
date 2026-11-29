#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Live X11 XTestFakeKeyEvent + mouse D-sketch verification for Atlas Forge 5.2.5 LTS.

Verifies on a real windowed Atlas Forge 5.2.5 LTS process under Xvfb + Vulkan Lavapipe:
  1. Creative Mode: real X11 Space key focuses Omni Input WITHOUT starting timeline animation playback.
  2. Typing 'abc' populates `_OMNI_STATE["draft"] == "abc"`.
  3. Escape dismisses Omni Input back to idle.
  4. Real X11 D-key hold + mouse drag across the 3D viewport records a 2D stroke (`sketch_strokes`),
     then Space + real X11 keystrokes `/brush inflate radius 300mm` + Enter raycasts through the
     VIEW_3D camera (`aim_source == "d_sketch_raycast"`) while 3D cursor is parked far away at (5,5,5),
     moves targeted vertices, and clears `sketch_strokes` after consumption.
  5. L toggles the on-demand Verified Ledger strip.
  6. Ctrl+F10 switches cleanly to Power User Mode, where real X11 Space plays Blender animation.

Usage:
  xvfb-run -a -s "-screen 0 1440x900x24" env CUDA_VISIBLE_DEVICES="" \
    VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json ATLAS_NO_AUTO_CREATIVE=1 \
    <atlas-forge-bin> --factory-startup --gpu-backend vulkan --window-geometry 0 0 1440 900 \
    --python tests/test_x11_space_keymap.py -- --out docs/evidence/x11_space_keymap_report.json
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile

import bpy
from bpy_extras import view3d_utils
from mathutils import Vector

import atlas_omni


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    ap.add_argument("--release-tarball", default="")
    ap.add_argument("--bundle-sha256", default="")
    ap.add_argument("--binary-version", default="")
    return ap.parse_args(argv)


ARGS = parse_args()
LEDGER_TMP = tempfile.mkdtemp(prefix="atlas_x11_ledger_")
os.environ["ATLAS_LEDGER_DIR"] = LEDGER_TMP
CMD_BRUSH = "/brush inflate radius 300mm"
STATE: dict = {"step": 0, "report": {"checks": {}}, "xy": [], "before": [], "ci": 0, "si": 1}


def _x11_call(fn) -> None:
    disp = os.environ.get("DISPLAY", "")
    assert disp and disp not in (":0", ":0.0"), f"Refusing to inject X11 input on non-Xvfb display {disp!r}"
    x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
    xtst = ctypes.cdll.LoadLibrary("libXtst.so.6")
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XKeysymToKeycode.restype = ctypes.c_ubyte
    x11.XFlush.argtypes = [ctypes.c_void_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    dpy = x11.XOpenDisplay(disp.encode("ascii"))
    if not dpy:
        raise RuntimeError(f"Failed to open X11 display {disp!r}")
    try:
        fn(x11, xtst, dpy)
        x11.XFlush(dpy)
    finally:
        x11.XCloseDisplay(dpy)


def _x11_send_key(keysym_hex: int, *, ctrl: bool = False, down: bool | None = None) -> None:
    def _do(x11, xtst, dpy):
        ctrl_code = int(x11.XKeysymToKeycode(dpy, 0xFFE3))
        key_code = int(x11.XKeysymToKeycode(dpy, keysym_hex))
        if ctrl:
            xtst.XTestFakeKeyEvent(dpy, ctrl_code, 1, 0)
        if down is None:
            xtst.XTestFakeKeyEvent(dpy, key_code, 1, 0)
            xtst.XTestFakeKeyEvent(dpy, key_code, 0, 0)
        else:
            xtst.XTestFakeKeyEvent(dpy, key_code, 1 if down else 0, 0)
        if ctrl:
            xtst.XTestFakeKeyEvent(dpy, ctrl_code, 0, 0)

    _x11_call(_do)


def _x11_motion(x: float, y: float) -> None:
    _x11_call(lambda _x11, xtst, dpy: xtst.XTestFakeMotionEvent(dpy, -1, int(x), int(y), 0))


def _x11_button(down: bool) -> None:
    _x11_call(lambda _x11, xtst, dpy: xtst.XTestFakeButtonEvent(dpy, 1, 1 if down else 0, 0))


def _largest_v3d(win):
    a = max((ar for ar in win.screen.areas if ar.type == "VIEW_3D"), key=lambda ar: ar.width * ar.height)
    return a, next(r for r in a.regions if r.type == "WINDOW")


def _tick():
    wm = bpy.context.window_manager
    if not wm.windows:
        return 0.2
    win = wm.windows[0]
    scr = win.screen
    step = STATE["step"]
    st = atlas_omni._OMNI_STATE

    try:
        if step == 0:
            STATE["report"]["binary_version_line"] = ARGS.binary_version or f"Atlas Forge {bpy.app.version_string}"
            STATE["report"]["renderer"] = "Xvfb + Mesa Vulkan Lavapipe"
            STATE["report"]["captured_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if ARGS.release_tarball:
                STATE["report"]["release_tarball_name"] = ARGS.release_tarball
            if ARGS.bundle_sha256:
                STATE["report"]["release_tarball_sha256"] = ARGS.bundle_sha256
            v3d, reg = _largest_v3d(win)
            with bpy.context.temp_override(window=win, screen=scr, area=v3d, region=reg):
                bpy.ops.atlas.mode_toggle()
            assert wm.atlas_creative, "Failed to enter Creative Mode"
            STATE["step"] = 1
            return 0.6

        if step == 1:
            _x11_send_key(0x0020)  # Space
            STATE["step"] = 2
            return 0.4

        if step == 2:
            mode = st["mode"]
            playing = bool(win.screen.is_animation_playing)
            ok = (mode == "focused") and (not playing)
            STATE["report"]["checks"]["creative_space_focuses_omni_without_playback"] = {
                "ok": ok,
                "mode": mode,
                "is_animation_playing": playing,
            }
            assert ok, f"Creative Space failed: mode={mode} playing={playing}"
            for ch in ("a", "b", "c"):
                _x11_send_key(ord(ch))
            STATE["step"] = 3
            return 0.4

        if step == 3:
            draft = st["draft"]
            ok = (draft == "abc")
            STATE["report"]["checks"]["typed_text_captured"] = {"ok": ok, "draft": draft}
            assert ok, f"Expected draft 'abc', got {draft!r}"
            _x11_send_key(0xFF1B)  # Escape
            STATE["step"] = 4
            return 0.4

        if step == 4:
            ok = (st["mode"] == "idle")
            STATE["report"]["checks"]["escape_returns_idle"] = {"ok": ok, "mode": st["mode"]}
            assert ok, f"Escape did not return to idle: {st['mode']}"
            # Clear leftover draft from the escaped 'abc' test before real X11 D-sketch + brush typing
            st["draft"] = ""
            # Project 5 points across the default Cube's top face into X11 window coordinates;
            # park 3D cursor far away at (5,5,5) so ONLY real 2D viewport D-sketch raycast can hit the Cube!
            v3d, reg = _largest_v3d(win)
            rv = v3d.spaces.active.region_3d
            pts3 = [Vector((0.55 + 0.1 * i, -0.90 - 0.0125 * i, 1.0)) for i in range(5)]
            p2 = [view3d_utils.location_3d_to_region_2d(reg, rv, p) for p in pts3]
            STATE["xy"] = [(reg.x + p.x, win.height - (reg.y + p.y)) for p in p2]
            cube = bpy.data.objects["Cube"]
            STATE["before"] = [tuple(v.co) for v in cube.data.vertices]
            bpy.context.scene.cursor.location = (5.0, 5.0, 5.0)
            _x11_motion(*STATE["xy"][0])
            STATE["step"] = 41
            return 0.35

        if step == 41:
            _x11_send_key(ord("d"), down=True)
            STATE["step"] = 42
            return 0.35

        if step == 42:
            _x11_button(True)
            STATE["si"] = 1
            STATE["step"] = 43
            return 0.25

        if step == 43:
            _x11_motion(*STATE["xy"][STATE["si"]])
            STATE["si"] += 1
            if STATE["si"] >= len(STATE["xy"]):
                STATE["step"] = 44
            return 0.2

        if step == 44:
            _x11_button(False)
            STATE["step"] = 45
            return 0.25

        if step == 45:
            _x11_send_key(ord("d"), down=False)
            STATE["sketch_len"] = sum(len(s) for s in st["sketch_strokes"])
            STATE["step"] = 46
            return 0.35

        if step == 46:
            _x11_send_key(0x0020)  # Space to focus Omni Input
            STATE["ci"] = 0
            STATE["step"] = 47
            return 0.4

        if step == 47:
            ch = CMD_BRUSH[STATE["ci"]]
            _x11_send_key(ord(ch))
            STATE["ci"] += 1
            if STATE["ci"] >= len(CMD_BRUSH):
                STATE["step"] = 48
                return 0.5
            return 0.08

        if step == 48:
            STATE["typed_brush_draft"] = st["draft"]
            _x11_send_key(0xFF0D)  # Enter submits typed brush command
            STATE["step"] = 49
            return 1.5

        if step == 49:
            cube = bpy.data.objects["Cube"]
            now = [tuple(v.co) for v in cube.data.vertices]
            moved_count = sum(
                1 for a, b in zip(STATE["before"], now) if max(abs(x - y) for x, y in zip(a, b)) > 1e-6
            )
            brush_meta = json.loads(cube.get("atlas_active_brush_json", "{}"))
            aim = brush_meta.get("aim_source", "")
            strokes_left = len(st.get("sketch_strokes") or [])
            ok = (
                STATE["sketch_len"] >= 2
                and STATE["typed_brush_draft"] == CMD_BRUSH
                and bool(st["last_op_ok"])
                and aim == "d_sketch_raycast"
                and moved_count > 0
                and strokes_left == 0
            )
            STATE["report"]["checks"]["x11_d_sketch_raycast_and_typed_brush"] = {
                "ok": ok,
                "sketch_points_captured": STATE["sketch_len"],
                "typed_draft": STATE["typed_brush_draft"],
                "aim_source": aim,
                "moved_vertices": moved_count,
                "strokes_left_after_command": strokes_left,
                "last_op_reason": st["last_op_reason"],
            }
            assert ok, f"X11 D-sketch + typed brush failed: {STATE['report']['checks']['x11_d_sketch_raycast_and_typed_brush']}"
            _x11_send_key(ord("l"))  # L toggles Verified Ledger strip
            STATE["step"] = 5
            return 0.4

        if step == 5:
            ok = bool(wm.atlas_reveal_ledger)
            STATE["report"]["checks"]["l_toggles_ledger"] = {"ok": ok, "atlas_reveal_ledger": ok}
            assert ok, "L key did not toggle Verified Ledger strip"
            _x11_send_key(0xFFC7, ctrl=True)  # Ctrl+F10 -> Power User Mode
            STATE["step"] = 6
            return 0.8

        if step == 6:
            ok = not bool(wm.atlas_creative)
            STATE["report"]["checks"]["ctrl_f10_power_user"] = {"ok": ok, "areas": len(win.screen.areas)}
            assert ok, "Ctrl+F10 did not exit Creative Mode into Power User Mode"
            _x11_send_key(0x0020)  # Space in Power User Mode -> animation playback
            STATE["step"] = 7
            return 0.5

        if step == 7:
            playing = bool(win.screen.is_animation_playing)
            STATE["report"]["checks"]["power_user_space_plays_animation"] = {"ok": playing, "is_animation_playing": playing}
            assert playing, "Space in Power User Mode did not start Blender animation playback"
            all_ok = all(bool(v.get("ok")) for v in STATE["report"]["checks"].values())
            STATE["report"]["all_checks_passed"] = all_ok
            if ARGS.out:
                out_p = Path(ARGS.out)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps(STATE["report"], indent=2) + "\n", encoding="utf-8")
            print("X11_SPACE_KEYMAP_OK", json.dumps(STATE["report"], indent=2), flush=True)
            bpy.ops.wm.quit_blender()
            return None
    except Exception as exc:
        import traceback

        STATE["report"]["all_checks_passed"] = False
        STATE["report"]["error"] = f"{exc}\n{traceback.format_exc()}"
        if ARGS.out:
            Path(ARGS.out).write_text(json.dumps(STATE["report"], indent=2) + "\n", encoding="utf-8")
        print("X11_SPACE_KEYMAP_FAIL", STATE["report"]["error"], flush=True)
        bpy.ops.wm.quit_blender()
        sys.exit(1)


bpy.app.timers.register(_tick, first_interval=0.5, persistent=True)
