# SPDX-License-Identifier: GPL-2.0-or-later
"""Optional Free Camera (Meshmixer Style) navigation mode for Atlas Forge (Built on Blender).

Design guarantees:
  1. Strictly OPT-IN (OFF by default): never alters standard Blender Turntable / Power User
     defaults or upstream keymaps when OFF.
  2. When ON: switches viewport orbit to pole-less spherical Trackball (`TRACKBALL`) + enables
     cursor-surface auto-depth pivot (`use_mouse_depth_navigate = True`), saving prior user
     preferences for 100% exact restoration on toggle-off.
  3. Level Horizon (`compute_level_horizon_quaternion` / `level_view3d_horizon`): preserves the
     exact camera look direction & target while eliminating roll so local +Y aligns upright with
     world +Z (including recovery from completely upside-down inspection of miniature undersides).
  4. Optional Meshmixer mouse sub-toggle (RMB orbit / MMB pan / Shift+RMB pan / Ctrl+MMB & wheel
     zoom) registered cleanly in `keyconfigs.addon` and removed completely on toggle-off without
     mutating the user's saved Blender keymap.
  5. Atomic per-user JSON persistence (`<CONFIG>/atlas/atlas_navigation.json`, overridable via
     `ATLAS_NAV_PREFS_PATH` for isolated testing).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
from typing import Any


PREFS_SCHEMA = "atlas-navigation-prefs/v1"
PREFS_ENV_VAR = "ATLAS_NAV_PREFS_PATH"

# Tracked addon keymap items installed strictly while Meshmixer mouse bindings are active
_MESHMIXER_KMIS: list[tuple[Any, Any]] = []

# Canonical Meshmixer mouse binding specs (installed into 3D View addon keymap only when enabled)
MESHMIXER_BINDING_SPECS: tuple[dict[str, Any], ...] = (
    {"idname": "view3d.rotate", "type": "RIGHTMOUSE", "value": "PRESS", "shift": False, "ctrl": False, "alt": False, "props": {}},
    {"idname": "view3d.move", "type": "MIDDLEMOUSE", "value": "PRESS", "shift": False, "ctrl": False, "alt": False, "props": {}},
    {"idname": "view3d.move", "type": "RIGHTMOUSE", "value": "PRESS", "shift": True, "ctrl": False, "alt": False, "props": {}},
    {"idname": "view3d.zoom", "type": "MIDDLEMOUSE", "value": "PRESS", "shift": False, "ctrl": True, "alt": False, "props": {}},
    {"idname": "view3d.zoom", "type": "WHEELUPMOUSE", "value": "PRESS", "shift": False, "ctrl": False, "alt": False, "props": {"delta": 1}},
    {"idname": "view3d.zoom", "type": "WHEELDOWNMOUSE", "value": "PRESS", "shift": False, "ctrl": False, "alt": False, "props": {"delta": -1}},
)


# ---------------------------------------------------------------------------
# Pure-Python 3D Quaternion / Vector Math (zero bpy dependency; unit-testable)
# ---------------------------------------------------------------------------

def _v_norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (v[0] / n, v[1] / n, v[2] / n)


def _v_cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def quat_normalize(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n <= 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return (w / n, x / n, y / n, z / n)


def quat_rotate_vec(q: tuple[float, float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
    """Rotate 3D vector v by unit quaternion q=(w, x, y, z)."""
    w, x, y, z = quat_normalize(q)
    vx, vy, vz = float(v[0]), float(v[1]), float(v[2])
    # t = 2 * cross(q.xyz, v); v' = v + w * t + cross(q.xyz, t)
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def _mat3_cols_to_quat(
    rx: tuple[float, float, float],
    uy: tuple[float, float, float],
    bz: tuple[float, float, float],
) -> tuple[float, float, float, float]:
    """Convert right-handed 3x3 rotation matrix with columns (rx, uy, bz) into unit quaternion (w, x, y, z)."""
    m00, m10, m20 = rx
    m01, m11, m21 = uy
    m02, m12, m22 = bz
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    return quat_normalize((w, x, y, z))


def compute_level_horizon_quaternion(
    view_rot_wxyz: tuple[float, float, float, float],
    world_up: tuple[float, float, float] = (0.0, 0.0, 1.0),
) -> tuple[float, float, float, float]:
    """Snap a rolled or upside-down 3D viewport quaternion upright while preserving exact viewing direction.

    In Blender RegionView3D, `view_rotation` maps camera local axes (+X right, +Y up, +Z back/eye)
    into world space. Leveling the horizon preserves `B = q @ (0, 0, 1)` exactly while aligning
    camera right `R'` strictly horizontal (`R' . world_up == 0`) and camera up `U'` upright
    (`U' . world_up >= 0`), handling straight-up / straight-down poles gracefully.
    """
    q_in = quat_normalize(view_rot_wxyz)
    up_w = _v_norm(world_up)
    if up_w == (0.0, 0.0, 0.0):
        up_w = (0.0, 0.0, 1.0)

    back = _v_norm(quat_rotate_vec(q_in, (0.0, 0.0, 1.0)))
    cur_right = _v_norm(quat_rotate_vec(q_in, (1.0, 0.0, 0.0)))

    # Standard non-polar case: right = normalize(world_up x back)
    if abs(_v_dot(back, up_w)) < 0.9995:
        right = _v_norm(_v_cross(up_w, back))
        up = _v_norm(_v_cross(back, right))
    else:
        # Directly at zenith/nadir pole: project current camera right onto horizontal plane
        proj = (
            cur_right[0] - _v_dot(cur_right, up_w) * up_w[0],
            cur_right[1] - _v_dot(cur_right, up_w) * up_w[1],
            cur_right[2] - _v_dot(cur_right, up_w) * up_w[2],
        )
        right = _v_norm(proj)
        if right == (0.0, 0.0, 0.0):
            # Fallback perpendicular horizontal axis
            cand = (1.0, 0.0, 0.0) if abs(up_w[0]) < 0.9 else (0.0, 1.0, 0.0)
            right = _v_norm(_v_cross(up_w, cand))
        # Re-orthogonalize against back
        up = _v_norm(_v_cross(back, right))
        right = _v_norm(_v_cross(up, back))

    q_out = _mat3_cols_to_quat(right, up, back)
    # Keep shortest-arc hemisphere relative to input quaternion
    if (q_out[0] * q_in[0] + q_out[1] * q_in[1] + q_out[2] * q_in[2] + q_out[3] * q_in[3]) < 0.0:
        q_out = (-q_out[0], -q_out[1], -q_out[2], -q_out[3])
    return q_out


# ---------------------------------------------------------------------------
# Persistent User Preferences Model (atomic JSON; pure Python)
# ---------------------------------------------------------------------------

@dataclass
class FreeCameraPrefs:
    """Persisted user configuration for Optional Free Camera (Meshmixer Style)."""

    free_camera_enabled: bool = False
    meshmixer_mouse_bindings: bool = False
    saved_prior_inputs: dict[str, Any] = field(
        default_factory=lambda: {
            "view_rotate_method": "TURNTABLE",
            "use_mouse_depth_navigate": False,
        }
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": PREFS_SCHEMA,
            "free_camera_enabled": bool(self.free_camera_enabled),
            "meshmixer_mouse_bindings": bool(self.meshmixer_mouse_bindings),
            "saved_prior_inputs": {
                "view_rotate_method": str(self.saved_prior_inputs.get("view_rotate_method", "TURNTABLE")),
                "use_mouse_depth_navigate": bool(self.saved_prior_inputs.get("use_mouse_depth_navigate", False)),
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FreeCameraPrefs":
        if not isinstance(data, dict):
            return cls()
        saved = data.get("saved_prior_inputs") if isinstance(data.get("saved_prior_inputs"), dict) else {}
        method = str(saved.get("view_rotate_method", "TURNTABLE"))
        if method not in ("TURNTABLE", "TRACKBALL"):
            method = "TURNTABLE"
        return cls(
            free_camera_enabled=bool(data.get("free_camera_enabled", False)),
            meshmixer_mouse_bindings=bool(data.get("meshmixer_mouse_bindings", False)),
            saved_prior_inputs={
                "view_rotate_method": method,
                "use_mouse_depth_navigate": bool(saved.get("use_mouse_depth_navigate", False)),
            },
        )


def resolve_navigation_prefs_path(explicit_path: str | Path | None = None) -> Path:
    """Resolve user-scoped persistence path for Atlas navigation preferences."""
    if explicit_path is not None:
        return Path(explicit_path).expanduser().resolve()
    env_p = os.environ.get(PREFS_ENV_VAR)
    if env_p:
        return Path(env_p).expanduser().resolve()
    try:
        import bpy  # type: ignore[import-not-found]

        cfg_dir = bpy.utils.user_resource("CONFIG")
        if cfg_dir:
            return (Path(cfg_dir) / "atlas" / "atlas_navigation.json").resolve()
    except Exception:
        pass
    return (Path.home() / ".config/blender/5.2/config/atlas/atlas_navigation.json").resolve()


def load_free_camera_prefs(path: str | Path | None = None) -> FreeCameraPrefs:
    p = resolve_navigation_prefs_path(path)
    if not p.is_file():
        return FreeCameraPrefs()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return FreeCameraPrefs.from_dict(data)
    except Exception:
        return FreeCameraPrefs()


def save_free_camera_prefs(prefs: FreeCameraPrefs, path: str | Path | None = None) -> Path:
    p = resolve_navigation_prefs_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(prefs.to_dict(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)
    return p


# ---------------------------------------------------------------------------
# Live Blender 5.2.5 LTS Application, Keymap Overlay, and Horizon Leveling
# ---------------------------------------------------------------------------

def remove_meshmixer_keymaps() -> int:
    """Cleanly remove every tracked Meshmixer mouse overlay item from keyconfigs.addon."""
    removed = 0
    for km, kmi in list(_MESHMIXER_KMIS):
        try:
            km.keymap_items.remove(kmi)
            removed += 1
        except Exception:
            pass
    _MESHMIXER_KMIS.clear()
    return removed


def install_meshmixer_keymaps(window_manager: Any | None = None) -> int:
    """Install reversible Meshmixer mouse bindings into keyconfigs.addon['3D View']."""
    import bpy  # type: ignore[import-not-found]

    remove_meshmixer_keymaps()
    wm = window_manager or getattr(bpy.context, "window_manager", None)
    kc = wm.keyconfigs.addon if (wm and wm.keyconfigs) else None
    if kc is None:
        return 0
    km = kc.keymaps.get("3D View") or kc.keymaps.new(name="3D View", space_type="VIEW_3D")
    for spec in MESHMIXER_BINDING_SPECS:
        kmi = km.keymap_items.new(
            spec["idname"],
            spec["type"],
            spec["value"],
            shift=bool(spec["shift"]),
            ctrl=bool(spec["ctrl"]),
            alt=bool(spec["alt"]),
        )
        for pk, pv in spec.get("props", {}).items():
            if hasattr(kmi.properties, pk):
                setattr(kmi.properties, pk, pv)
        _MESHMIXER_KMIS.append((km, kmi))
    return len(_MESHMIXER_KMIS)


def active_meshmixer_keymap_snapshot(window_manager: Any | None = None) -> list[dict[str, Any]]:
    """Return inspectable list of currently active Meshmixer addon keymap bindings."""
    out: list[dict[str, Any]] = []
    for _km, kmi in _MESHMIXER_KMIS:
        try:
            out.append(
                {
                    "idname": kmi.idname,
                    "type": kmi.type,
                    "value": kmi.value,
                    "shift": bool(kmi.shift),
                    "ctrl": bool(kmi.ctrl),
                    "alt": bool(kmi.alt),
                    "active": bool(kmi.active),
                }
            )
        except Exception:
            pass
    return out


def apply_free_camera_state(
    *,
    enabled: bool,
    meshmixer_mouse: bool | None = None,
    persist: bool = True,
    prefs_path: str | Path | None = None,
    context: Any | None = None,
) -> dict[str, Any]:
    """Apply Free Camera + optional Meshmixer mouse bindings cleanly to live Blender preferences & keymaps."""
    import bpy  # type: ignore[import-not-found]

    ctx = context or bpy.context
    prefs = load_free_camera_prefs(prefs_path)
    inputs = ctx.preferences.inputs
    wm = getattr(ctx, "window_manager", None)

    was_enabled = bool(prefs.free_camera_enabled)
    new_enabled = bool(enabled)
    new_mm = bool(prefs.meshmixer_mouse_bindings if meshmixer_mouse is None else meshmixer_mouse)

    # Snapshot user's original Blender navigation defaults ONLY on OFF -> ON transition
    if new_enabled and not was_enabled:
        prefs.saved_prior_inputs = {
            "view_rotate_method": str(inputs.view_rotate_method),
            "use_mouse_depth_navigate": bool(inputs.use_mouse_depth_navigate),
        }

    if new_enabled:
        inputs.view_rotate_method = "TRACKBALL"
        inputs.use_mouse_depth_navigate = True
        if new_mm:
            install_meshmixer_keymaps(wm)
        else:
            remove_meshmixer_keymaps()
    else:
        prior = prefs.saved_prior_inputs or {}
        inputs.view_rotate_method = str(prior.get("view_rotate_method", "TURNTABLE"))
        inputs.use_mouse_depth_navigate = bool(prior.get("use_mouse_depth_navigate", False))
        # Always remove Meshmixer mouse overrides cleanly when Free Camera is OFF
        remove_meshmixer_keymaps()

    prefs.free_camera_enabled = new_enabled
    prefs.meshmixer_mouse_bindings = new_mm

    saved_path: str | None = None
    if persist:
        saved_path = str(save_free_camera_prefs(prefs, prefs_path))

    if wm is not None:
        if hasattr(wm, "atlas_free_camera"):
            wm["atlas_free_camera_syncing"] = True
            try:
                wm.atlas_free_camera = new_enabled
            finally:
                wm["atlas_free_camera_syncing"] = False
        if hasattr(wm, "atlas_meshmixer_mouse"):
            wm["atlas_free_camera_syncing"] = True
            try:
                wm.atlas_meshmixer_mouse = new_mm
            finally:
                wm["atlas_free_camera_syncing"] = False

    return {
        "free_camera_enabled": new_enabled,
        "meshmixer_mouse_bindings": new_mm,
        "meshmixer_keymaps_active": len(_MESHMIXER_KMIS),
        "view_rotate_method": str(inputs.view_rotate_method),
        "use_mouse_depth_navigate": bool(inputs.use_mouse_depth_navigate),
        "saved_prior_inputs": dict(prefs.saved_prior_inputs),
        "prefs_path": saved_path,
    }


def bootstrap_free_camera_from_prefs(
    *,
    prefs_path: str | Path | None = None,
    context: Any | None = None,
) -> dict[str, Any]:
    """Restore persisted Free Camera prefs on startup (respecting --factory-startup unless env override set)."""
    import bpy  # type: ignore[import-not-found]

    explicit_env = bool(os.environ.get(PREFS_ENV_VAR)) or (prefs_path is not None)
    if getattr(bpy.app, "factory_startup", False) and not explicit_env:
        # Never mutate stock Blender defaults on clean --factory-startup
        remove_meshmixer_keymaps()
        return {
            "bootstrapped": False,
            "reason": "factory_startup",
            "free_camera_enabled": False,
            "meshmixer_mouse_bindings": False,
        }
    p = resolve_navigation_prefs_path(prefs_path)
    if not p.is_file():
        return {
            "bootstrapped": False,
            "reason": "no_saved_prefs",
            "free_camera_enabled": False,
            "meshmixer_mouse_bindings": False,
        }
    prefs = load_free_camera_prefs(p)
    if not prefs.free_camera_enabled:
        # Stay 100% passive when user left Free Camera OFF
        remove_meshmixer_keymaps()
        return {
            "bootstrapped": True,
            "reason": "saved_off",
            "free_camera_enabled": False,
            "meshmixer_mouse_bindings": bool(prefs.meshmixer_mouse_bindings),
        }
    state = apply_free_camera_state(
        enabled=True,
        meshmixer_mouse=prefs.meshmixer_mouse_bindings,
        persist=False,
        prefs_path=p,
        context=context,
    )
    state["bootstrapped"] = True
    state["reason"] = "restored_on"
    return state


def level_view3d_horizon(context: Any | None = None, region_3d: Any | None = None) -> dict[str, Any]:
    """Snap the active 3D viewport's horizon upright (world +Z up) while preserving viewing direction."""
    import bpy  # type: ignore[import-not-found]
    from mathutils import Quaternion  # type: ignore[import-not-found]

    ctx = context or bpy.context
    r3d = region_3d
    if r3d is None:
        sd = getattr(ctx, "space_data", None)
        if sd is not None and getattr(sd, "type", None) == "VIEW_3D":
            r3d = sd.region_3d
    if r3d is None:
        wm = getattr(ctx, "window_manager", None)
        if wm is not None:
            for win in wm.windows:
                for area in win.screen.areas:
                    if area.type == "VIEW_3D" and area.spaces.active and area.spaces.active.region_3d:
                        r3d = area.spaces.active.region_3d
                        break
                if r3d is not None:
                    break
    if r3d is None:
        return {"ok": False, "error": "No active VIEW_3D RegionView3D found"}

    q_before = (
        float(r3d.view_rotation.w),
        float(r3d.view_rotation.x),
        float(r3d.view_rotation.y),
        float(r3d.view_rotation.z),
    )
    q_after = compute_level_horizon_quaternion(q_before)
    r3d.view_rotation = Quaternion(q_after)

    right_after = quat_rotate_vec(q_after, (1.0, 0.0, 0.0))
    up_after = quat_rotate_vec(q_after, (0.0, 1.0, 0.0))
    back_before = quat_rotate_vec(q_before, (0.0, 0.0, 1.0))
    back_after = quat_rotate_vec(q_after, (0.0, 0.0, 1.0))
    return {
        "ok": True,
        "before_quat_wxyz": [round(v, 6) for v in q_before],
        "after_quat_wxyz": [round(v, 6) for v in q_after],
        "right_z_after": round(right_after[2], 6),
        "up_z_after": round(up_after[2], 6),
        "view_dir_dot": round(_v_dot(back_before, back_after), 6),
    }
