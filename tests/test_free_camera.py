"""CPU unit tests for Optional Free Camera (Meshmixer Style) quaternion math & prefs persistence."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas_blender.free_camera import (
    FreeCameraPrefs,
    MESHMIXER_BINDING_SPECS,
    compute_level_horizon_quaternion,
    load_free_camera_prefs,
    quat_normalize,
    quat_rotate_vec,
    save_free_camera_prefs,
)


def _quat_mul(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def _quat_axis_angle(axis: tuple[float, float, float], deg: float) -> tuple[float, float, float, float]:
    n = math.sqrt(sum(c * c for c in axis))
    ax, ay, az = (c / n for c in axis)
    h = math.radians(deg) * 0.5
    s = math.sin(h)
    return quat_normalize((math.cos(h), ax * s, ay * s, az * s))


class TestFreeCameraMathAndPrefs(unittest.TestCase):
    def test_level_horizon_recovers_upside_down_and_rolled_views_preserving_look_direction(self) -> None:
        # Base view looking at origin from front-below-right (inspecting underside of a miniature!)
        base = _quat_mul(
            _quat_axis_angle((0.0, 0.0, 1.0), 35.0),
            _quat_axis_angle((1.0, 0.0, 0.0), 65.0),  # tilted up from underneath
        )
        for roll_deg in (45.0, 90.0, 135.0, 180.0, -120.0):
            rolled = _quat_mul(base, _quat_axis_angle((0.0, 0.0, 1.0), roll_deg))
            back_before = quat_rotate_vec(rolled, (0.0, 0.0, 1.0))
            leveled = compute_level_horizon_quaternion(rolled)

            right_after = quat_rotate_vec(leveled, (1.0, 0.0, 0.0))
            up_after = quat_rotate_vec(leveled, (0.0, 1.0, 0.0))
            back_after = quat_rotate_vec(leveled, (0.0, 0.0, 1.0))

            # Exact viewing direction preserved
            dot_back = sum(a * b for a, b in zip(back_before, back_after))
            self.assertAlmostEqual(dot_back, 1.0, places=5, msg=f"roll={roll_deg}")
            # Camera right vector is strictly horizontal (zero horizon roll)
            self.assertAlmostEqual(right_after[2], 0.0, places=5, msg=f"roll={roll_deg}")
            # Camera up vector points upright (world +Z hemisphere)
            self.assertGreater(up_after[2], 0.0, msg=f"roll={roll_deg} up_after={up_after}")

    def test_level_horizon_handles_zenith_and_nadir_poles_cleanly(self) -> None:
        # Straight-down top view (back == +Z) and straight-up underside view (back == -Z)
        for q_pole in (
            _quat_axis_angle((0.0, 0.0, 1.0), 37.0),  # top-down rotated
            _quat_mul(_quat_axis_angle((1.0, 0.0, 0.0), 180.0), _quat_axis_angle((0.0, 0.0, 1.0), 73.0)),  # straight underside
        ):
            back_before = quat_rotate_vec(q_pole, (0.0, 0.0, 1.0))
            leveled = compute_level_horizon_quaternion(q_pole)
            right_after = quat_rotate_vec(leveled, (1.0, 0.0, 0.0))
            back_after = quat_rotate_vec(leveled, (0.0, 0.0, 1.0))
            dot_back = sum(a * b for a, b in zip(back_before, back_after))
            self.assertAlmostEqual(dot_back, 1.0, places=5)
            self.assertAlmostEqual(right_after[2], 0.0, places=5)
            # Orthonormality check
            up_after = quat_rotate_vec(leveled, (0.0, 1.0, 0.0))
            self.assertAlmostEqual(sum(a * b for a, b in zip(right_after, up_after)), 0.0, places=5)
            self.assertAlmostEqual(sum(a * b for a, b in zip(up_after, back_after)), 0.0, places=5)

    def test_prefs_atomic_roundtrip_and_defaults_stay_off(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "atlas/atlas_navigation.json"
            # Missing file -> safe OFF defaults
            d0 = load_free_camera_prefs(p)
            self.assertFalse(d0.free_camera_enabled)
            self.assertFalse(d0.meshmixer_mouse_bindings)
            self.assertEqual(d0.saved_prior_inputs["view_rotate_method"], "TURNTABLE")
            self.assertFalse(d0.saved_prior_inputs["use_mouse_depth_navigate"])

            # Save ON + Meshmixer mouse -> reload identically
            prefs = FreeCameraPrefs(
                free_camera_enabled=True,
                meshmixer_mouse_bindings=True,
                saved_prior_inputs={"view_rotate_method": "TURNTABLE", "use_mouse_depth_navigate": False},
            )
            save_free_camera_prefs(prefs, p)
            loaded = load_free_camera_prefs(p)
            self.assertTrue(loaded.free_camera_enabled)
            self.assertTrue(loaded.meshmixer_mouse_bindings)
            self.assertEqual(loaded.saved_prior_inputs["view_rotate_method"], "TURNTABLE")

            # Corrupt file -> safe OFF fallback (never crashes startup)
            p.write_text("{corrupt json", encoding="utf-8")
            fallback = load_free_camera_prefs(p)
            self.assertFalse(fallback.free_camera_enabled)

    def test_meshmixer_binding_specs_cover_rmb_orbit_mmb_pan_wheel_zoom(self) -> None:
        pairs = {(s["idname"], s["type"], s["shift"], s["ctrl"]) for s in MESHMIXER_BINDING_SPECS}
        self.assertIn(("view3d.rotate", "RIGHTMOUSE", False, False), pairs)
        self.assertIn(("view3d.move", "MIDDLEMOUSE", False, False), pairs)
        self.assertIn(("view3d.zoom", "WHEELUPMOUSE", False, False), pairs)
        self.assertIn(("view3d.zoom", "WHEELDOWNMOUSE", False, False), pairs)


if __name__ == "__main__":
    unittest.main()
