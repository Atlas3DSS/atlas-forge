"""CPU unit tests for Prompt-to-Alpha, Photo-to-Sculpt-Alpha (high-pass de-lighting + 16-bit PNG
Mode A/B), and Bones-First Rig-Conditioned TRELLIS + Omni Animation compilers/gates.

Runs with zero GPU and zero Blender dependency via system python3.
"""
from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas_blender.bones_first import (
    GODOT_HUMANOID_BONES,
    canonical_humanoid_bone_specs,
    compile_omni_animation_prompt,
)
from atlas_blender.ipc_client import AtlasIngineClient
from atlas_blender.omni_brush import compile_omni_brush_prompt, synthesize_or_convert_sculpt_alpha
from atlas_blender.sculpt_alpha import (
    decode_png_luminance,
    delight_photo_highpass,
    encode_png_rgb8,
    postprocess_sculpt_alpha,
    synthesize_procedural_alpha_heightfield,
)
from atlas_blender.trellis_slot import TrellisBuildPlan, evaluate_hard_gates
from atlas_blender.verified_ledger import AtlasVerifiedLedger


class _MockAlphaHandler(BaseHTTPRequestHandler):
    mode_oai_fallback = False

    def log_message(self, fmt: str, *args) -> None:  # noqa: A002
        pass

    def do_POST(self) -> None:  # noqa: N802
        clen = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(clen).decode("utf-8"))
        if self.path == "/v1/atlas/image/alpha" and self.mode_oai_fallback:
            raw = b'{"error":"not found"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        grid = synthesize_procedural_alpha_heightfield(body.get("prompt", "dragon scales"), size=64, seed=int(body.get("seed", 7)))
        png_bytes = encode_png_rgb8(64, 64, grid)
        b64 = base64.b64encode(png_bytes).decode("ascii")
        if self.path == "/v1/images/generations":
            resp = {"data": [{"b64_json": b64}]}
        else:
            resp = {"image_b64": b64, "seed": body.get("seed", 7)}
        raw = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestSculptAlphaAndPhotoDelight(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_loopback_alpha_ipc_primary_and_oai_fallback(self) -> None:
        for fallback in (False, True):
            handler_cls = type("H", (_MockAlphaHandler,), {"mode_oai_fallback": fallback})
            srv = HTTPServer(("127.0.0.1", 0), handler_cls)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                client = AtlasIngineClient(base_url=f"http://127.0.0.1:{port}")
                with AtlasVerifiedLedger(self.root / f"ledger_{fallback}") as ledger:
                    alpha, prov = synthesize_or_convert_sculpt_alpha(
                        prompt="overlapping dragon scales",
                        alpha_library_dir=self.root / f"lib_{fallback}",
                        mode="stamp",
                        midlevel=0.0,
                        client=client,
                        size=64,
                        seed=12,
                        ledger=ledger,
                    )
                self.assertEqual(prov["pipeline"], "neural_loopback_ipc")
                self.assertEqual(prov["endpoint"], "/v1/images/generations" if fallback else "/v1/atlas/image/alpha")
                self.assertEqual(alpha.bit_depth, 16)
                self.assertEqual(alpha.border_max_error, 0.0)
                self.assertGreater(alpha.unique_u16_levels, 256)
                # Confirm true 16-bit grayscale PNG header
                w, h, bd, ct, _g = decode_png_luminance(Path(alpha.png16_path).read_bytes())
                self.assertEqual((w, h, bd, ct), (64, 64, 16, 0))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_mode_a_stamp_zero_border_and_mode_b_rake_seamless_tiling(self) -> None:
        grid = synthesize_procedural_alpha_heightfield("battle-damaged chainmail", size=96, seed=9)
        stamp_0 = postprocess_sculpt_alpha(
            raw_grid=grid, prompt="chipped Nordic runes", alpha_library_dir=self.root / "lib", mode="stamp", midlevel=0.0
        )
        self.assertEqual(stamp_0.border_max_error, 0.0)
        self.assertGreater(stamp_0.unique_u16_levels, 256)

        stamp_half = postprocess_sculpt_alpha(
            raw_grid=grid, prompt="chipped Nordic runes", alpha_library_dir=self.root / "lib", mode="stamp", midlevel=0.5
        )
        self.assertEqual(stamp_half.border_max_error, 0.0)

        rake = postprocess_sculpt_alpha(
            raw_grid=grid, prompt="battle-damaged chainmail", alpha_library_dir=self.root / "lib", mode="rake", midlevel=0.0
        )
        self.assertLess(rake.seam_max_diff, 1e-3, f"Rake tiling seam not seamless: {rake.seam_max_diff}")

    def test_photo_to_sculpt_alpha_highpass_delighting_removes_cast_shadow_gradient(self) -> None:
        # Synthetic lit photo: heavy directional shadow gradient (0.12 left -> 0.88 right) + central raised emblem
        size = 96
        lit_photo: list[list[float]] = []
        for y in range(size):
            v = y / (size - 1)
            row = []
            for x in range(size):
                u = x / (size - 1)
                shadow_grad = 0.12 + 0.76 * u  # massive directional lighting ramp
                emblem = 0.14 * math.exp(-((u - 0.5) ** 2 + (v - 0.5) ** 2) / 0.008)
                row.append(max(0.0, min(1.0, shadow_grad + emblem)))
            lit_photo.append(row)

        photo_path = self.root / "lit_shadow_photo.png"
        photo_path.write_bytes(encode_png_rgb8(size, size, lit_photo))

        # Before de-lighting: right quarter is ~0.58 brighter than left quarter
        left_before = sum(lit_photo[size // 2][10:25]) / 15.0
        right_before = sum(lit_photo[size // 2][70:85]) / 15.0
        bias_before = abs(right_before - left_before)
        self.assertGreater(bias_before, 0.45)

        delit = delight_photo_highpass(lit_photo)
        left_after = sum(delit[size // 2][10:25]) / 15.0
        right_after = sum(delit[size // 2][70:85]) / 15.0
        bias_after = abs(right_after - left_after)
        self.assertLess(bias_after, bias_before * 0.20, f"Directional shadow not flattened: {bias_before} -> {bias_after}")

        # Full photo-to-sculpt-alpha pipeline produces 16-bit PNG with exact 0.0 border
        alpha, prov = synthesize_or_convert_sculpt_alpha(
            prompt="carved emblem from this photo",
            photo_path=photo_path,
            alpha_library_dir=self.root / "photo_lib",
            mode="stamp",
            midlevel=0.0,
            prefer_neural_ipc=False,
        )
        self.assertEqual(prov["pipeline"], "cpu_photo_highpass_delight")
        self.assertEqual(alpha.bit_depth, 16)
        self.assertEqual(alpha.border_max_error, 0.0)

    def test_omni_brush_alpha_compiler(self) -> None:
        p1 = compile_omni_brush_prompt("Make my brush an alpha of overlapping dragon scales, keep walls >= 1.3mm")
        self.assertEqual(p1.brush_kind, "sculpt_alpha")
        self.assertEqual(p1.alpha_mode, "rake")
        self.assertEqual(p1.alpha_mapping, "TILED")
        self.assertAlmostEqual(p1.min_wall_floor_mm, 1.3)

        p2 = compile_omni_brush_prompt("stamp chipped Nordic runes alpha radius 10mm")
        self.assertEqual(p2.brush_kind, "sculpt_alpha")
        self.assertEqual(p2.alpha_mode, "stamp")
        self.assertAlmostEqual(p2.alpha_midlevel, 0.5)
        self.assertEqual(p2.alpha_mapping, "ANCHORED")


class TestBonesFirstAndOmniAnimation(unittest.TestCase):
    def test_canonical_godot_humanoid_specs_and_extensions(self) -> None:
        base = canonical_humanoid_bone_specs(pose="A-pose", height_m=1.70)
        names = [b.name for b in base]
        self.assertEqual(len(base), 22)
        for req in GODOT_HUMANOID_BONES:
            self.assertIn(req, names)

        winged = canonical_humanoid_bone_specs(pose="A-pose", height_m=1.70, winged=True, quadruped_tail=True)
        self.assertEqual(len(winged), 22 + 6 + 3)

    def test_omni_animation_compiler_and_rig_alignment_gate(self) -> None:
        s1 = compile_omni_animation_prompt("heroic heavy sword slash attack")
        self.assertEqual(s1.clip_name, "slash")
        self.assertGreater(s1.intensity, 1.0)
        self.assertFalse(s1.loop)

        s2 = compile_omni_animation_prompt("confident walk cycle")
        self.assertEqual(s2.clip_name, "walk")
        self.assertTrue(s2.loop)

        plan = TrellisBuildPlan(prompt="armored knight", target_height_mm=1700.0, require_rig_alignment=True)
        good_geo = {
            "manifold": True, "watertight": True, "floating_island_count": 0, "min_wall_mm": 5.0,
            "triangle_count": 20000, "bounds_mm": [800.0, 400.0, 1700.0], "z_min_mm": 0.0,
            "volume_cm3": 60000.0, "score": 0.95,
        }
        ev_fail = evaluate_hard_gates(plan, good_geo, rig_audit={"passed": False, "containment_ratio": 0.5, "limbs_separated": False})
        self.assertFalse(ev_fail.all_passed)
        self.assertIn("rig_alignment", ev_fail.failed_gates)

        ev_pass = evaluate_hard_gates(plan, good_geo, rig_audit={"passed": True, "containment_ratio": 0.95, "limbs_separated": True})
        self.assertTrue(ev_pass.all_passed)


if __name__ == "__main__":
    unittest.main()
