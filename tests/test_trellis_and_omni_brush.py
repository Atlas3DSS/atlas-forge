"""CPU unit tests for Phase 3 out-of-process MIT TRELLIS.2 worker, closed-loop Plan->Generate->
Audit->Repair->Regenerate engine, and Omni-First Meshmixer / Omni-Brush compiler & math.

Runs with zero GPU and zero Blender dependency via system python3.
"""
from __future__ import annotations

import copy
import hashlib
import http.client
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "workers/trellis_mit"))

from atlas_blender.ipc_client import AtlasIngineClient, sha256_file
from atlas_blender.omni_brush import (
    _convex_hull_2d,
    _point_in_convex_polygon_margin,
    assess_brush_prompt_confidence,
    compile_omni_brush_candidates,
    compile_omni_brush_prompt,
)
from atlas_blender.trellis_slot import (
    AtlasTrellisSlot,
    TrellisBuildPlan,
    evaluate_hard_gates,
    monotonic_step_acceptable,
    plan_trellis_candidates,
)
from atlas_blender.verified_ledger import AtlasVerifiedLedger
import trellis_server


class SimulatedMeshAdapter:
    """Deterministic in-memory MeshEngineAdapter exercising every closed-loop branch on CPU."""

    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.proposing_state: dict | None = None

    def load_generated_asset(self, asset_path: str, plan: TrellisBuildPlan, attempt: int) -> dict:
        base_sha = sha256_file(asset_path)
        if self.scenario == "clean":
            return {
                "attempt": attempt,
                "asset_path": asset_path,
                "manifold": True,
                "watertight": True,
                "non_manifold_edges": 0,
                "boundary_edges": 0,
                "floating_island_count": 0,
                "triangle_count": 12000,
                "min_wall_mm": 1.8,
                "bounds_mm": [28.0, 28.0, plan.target_height_mm],
                "z_min_mm": 0.0,
                "volume_cm3": 14.2,
                "overhang_face_ratio": 0.05,
                "visual_score": 0.92,
                "silhouette_ok": True,
                "visual_defects": [],
                "geometry_sha256": base_sha,
            }

        if self.scenario == "repair_fixed":
            return {
                "attempt": attempt,
                "asset_path": asset_path,
                "manifold": False,
                "watertight": False,
                "non_manifold_edges": 6,
                "boundary_edges": 14,
                "floating_island_count": 2,
                "triangle_count": 14500,
                "min_wall_mm": 1.6,
                "bounds_mm": [30.0, 30.0, plan.target_height_mm],
                "z_min_mm": 1.5,
                "volume_cm3": 15.0,
                "overhang_face_ratio": 0.06,
                "visual_score": 0.88,
                "silhouette_ok": True,
                "visual_defects": [],
                "geometry_sha256": base_sha,
            }

        if self.scenario == "repair_failed_then_regen_pass":
            if attempt == 0:
                return {
                    "attempt": attempt,
                    "asset_path": asset_path,
                    "manifold": False,
                    "watertight": False,
                    "non_manifold_edges": 40,
                    "boundary_edges": 80,
                    "floating_island_count": 5,
                    "triangle_count": 800,
                    "min_wall_mm": 0.2,
                    "bounds_mm": [20.0, 20.0, 3.0],  # collapsed pancake fails silhouette & scale
                    "z_min_mm": 0.0,
                    "volume_cm3": 0.5,
                    "overhang_face_ratio": 0.45,
                    "visual_score": 0.22,
                    "silhouette_ok": False,
                    "visual_defects": ["melted_collapsed_silhouette", "missing_limbs"],
                    "unrepairable": True,
                    "geometry_sha256": base_sha,
                }
            return {
                "attempt": attempt,
                "asset_path": asset_path,
                "manifold": True,
                "watertight": True,
                "non_manifold_edges": 0,
                "boundary_edges": 0,
                "floating_island_count": 0,
                "triangle_count": 22000,
                "min_wall_mm": 1.9,
                "bounds_mm": [32.0, 30.0, plan.target_height_mm],
                "z_min_mm": 0.0,
                "volume_cm3": 18.4,
                "overhang_face_ratio": 0.04,
                "visual_score": 0.94,
                "silhouette_ok": True,
                "visual_defects": [],
                "geometry_sha256": base_sha,
            }

        if self.scenario == "degraded_retry":
            if attempt == 0:
                # Attempt 0 passes almost every hard gate except silhouette slightly below threshold (0.60 < 0.65)
                return {
                    "attempt": attempt,
                    "asset_path": asset_path,
                    "manifold": True,
                    "watertight": True,
                    "non_manifold_edges": 0,
                    "boundary_edges": 0,
                    "floating_island_count": 0,
                    "triangle_count": 18000,
                    "min_wall_mm": 1.5,
                    "bounds_mm": [28.0, 28.0, plan.target_height_mm],
                    "z_min_mm": 0.0,
                    "volume_cm3": 16.0,
                    "overhang_face_ratio": 0.05,
                    "visual_score": 0.60,
                    "silhouette_ok": False,
                    "visual_defects": ["minor_asymmetry"],
                    "geometry_sha256": base_sha,
                }
            # Attempt 1+ retries severely degrade (non-manifold, floating islands, broken visual)
            return {
                "attempt": attempt,
                "asset_path": asset_path,
                "manifold": False,
                "watertight": False,
                "non_manifold_edges": 25,
                "boundary_edges": 30,
                "floating_island_count": 4,
                "triangle_count": 1200,
                "min_wall_mm": 0.3,
                "bounds_mm": [15.0, 15.0, 6.0],
                "z_min_mm": 2.0,
                "volume_cm3": 1.2,
                "overhang_face_ratio": 0.50,
                "visual_score": 0.18,
                "silhouette_ok": False,
                "visual_defects": ["severe_melt"],
                "unrepairable": True,
                "geometry_sha256": base_sha,
            }
        raise ValueError(self.scenario)

    def snapshot_handle(self, handle: dict) -> dict:
        return copy.deepcopy(handle)

    def restore_handle(self, handle: dict, snapshot: dict) -> dict:
        handle.clear()
        handle.update(copy.deepcopy(snapshot))
        return handle

    def audit_geometry(self, handle: dict, plan: TrellisBuildPlan) -> dict:
        rep = {
            "manifold": handle["manifold"],
            "watertight": handle["watertight"],
            "non_manifold_edges": handle["non_manifold_edges"],
            "boundary_edges": handle["boundary_edges"],
            "floating_island_count": handle["floating_island_count"],
            "triangle_count": handle["triangle_count"],
            "min_wall_mm": handle["min_wall_mm"],
            "bounds_mm": list(handle["bounds_mm"]),
            "z_min_mm": handle["z_min_mm"],
            "volume_cm3": handle["volume_cm3"],
            "overhang_face_ratio": handle["overhang_face_ratio"],
            "geometry_sha256": handle["geometry_sha256"],
        }
        from atlas_blender.geometry_audit import score_geometry_audit

        rep["score"] = score_geometry_audit(rep, min_wall_floor_mm=plan.min_wall_mm)
        return rep

    def audit_six_angle_sight(self, handle: dict, plan: TrellisBuildPlan) -> dict:
        return {
            "angles": ["front", "right", "back", "left", "top", "hero_3_4"],
            "views_ok": 6 if handle["silhouette_ok"] else 2,
            "visual_score": handle["visual_score"],
            "silhouette_ok": handle["silhouette_ok"],
            "defects": list(handle["visual_defects"]),
        }

    def apply_repair_step(self, handle: dict, step_name: str, plan: TrellisBuildPlan) -> dict:
        if handle.get("unrepairable"):
            # Unfixable case: repair does not improve geometry
            return {"changed": False}
        if step_name == "remove_loose_islands" and handle["floating_island_count"] > 0:
            handle["floating_island_count"] = 0
            handle["geometry_sha256"] = hashlib.sha256((handle["geometry_sha256"] + ":islands").encode()).hexdigest()
        elif step_name == "manifold_fill_holes" and not handle["watertight"]:
            handle["manifold"] = True
            handle["watertight"] = True
            handle["non_manifold_edges"] = 0
            handle["boundary_edges"] = 0
            handle["geometry_sha256"] = hashlib.sha256((handle["geometry_sha256"] + ":fill").encode()).hexdigest()
        elif step_name == "flat_base_cut" and abs(handle["z_min_mm"]) > 0.1:
            handle["z_min_mm"] = 0.0
            handle["geometry_sha256"] = hashlib.sha256((handle["geometry_sha256"] + ":base").encode()).hexdigest()
        return {"step": step_name}

    def export_verified_glb(self, handle: dict, out_path: Path) -> str:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(Path(handle["asset_path"]).read_bytes())
        return sha256_file(out_path)

    def set_proposing_mesh(self, handle: dict) -> None:
        self.proposing_state = copy.deepcopy(handle)


class TestTrellisWorkerAndClosedLoop(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.disc_path = self.root / "trellis_worker.json"
        self.srv = trellis_server.TrellisWorkerServer(
            host="127.0.0.1",
            port=0,
            backend_mode="dry-run",
            discovery_path=self.disc_path,
        )
        self.port = self.srv.start()
        self.srv.serve_in_background()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self._tmp.cleanup()

    def test_worker_health_bearer_auth_and_atomic_glb_contract(self) -> None:
        # Discovery file exists with 0600 permissions
        self.assertTrue(self.disc_path.is_file())
        mode = stat.S_IMODE(self.disc_path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        disc = json.loads(self.disc_path.read_text(encoding="utf-8"))
        self.assertEqual(disc["port"], self.port)

        # GET /health returns valid status and cache introspection (works with empty HF cache in dry-run mode)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3.0)
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["status"], "ok")
            self.assertIsInstance(body["weights_cached"], bool)
            self.assertIsInstance(body["cached_repos"], list)
            self.assertIsInstance(body["missing_deps"], list)
            self.assertEqual(len(body["cached_repos"]) + len(body["missing_deps"]), len(trellis_server.PINNED_DEPS))
        finally:
            conn.close()

        # Verify cache resolver against an isolated stub Hugging Face hub directory (zero external weight download required)
        stub_hub = self.root / "stub_hf_hub"
        for repo_id, (folder, rev) in trellis_server.PINNED_DEPS.items():
            (stub_hub / folder / "snapshots" / rev).mkdir(parents=True, exist_ok=True)
        resolved, missing = trellis_server.resolve_cached_dependencies(hf_root=stub_hub)
        self.assertEqual(missing, [])
        self.assertIn("microsoft/TRELLIS.2-4B", resolved)
        self.assertIn("microsoft/TRELLIS-image-large", resolved)

        # POST without Bearer token MUST fail with 401
        client_no_auth = AtlasIngineClient(base_url=f"http://127.0.0.1:{self.port}")
        bad = client_no_auth.request_trellis_3d("unauthed test", self.root / "out_unauth")
        self.assertFalse(bad.ok)
        self.assertIn("401", bad.error or "")

        # POST with discovery Bearer auth succeeds and produces valid binary glTF 2.0 (.glb) + SHA-256 match
        ok = client_no_auth.request_trellis_3d(
            "faceted atlas guardian miniature",
            self.root / "out_ok",
            target_height_mm=48.0,
            seed=77,
            discovery_path=self.disc_path,
        )
        self.assertTrue(ok.ok, ok.error)
        self.assertEqual(ok.format, "glb")
        self.assertEqual(ok.seed, 77)
        self.assertGreater(ok.triangle_count, 20)
        glb_bytes = Path(ok.asset_path).read_bytes()
        self.assertEqual(glb_bytes[:4], b"glTF")
        self.assertEqual(ok.sha256, sha256_file(ok.asset_path))

    def test_closed_loop_clean_pass(self) -> None:
        client = AtlasIngineClient(base_url=f"http://127.0.0.1:{self.port}")
        adapter = SimulatedMeshAdapter("clean")
        with AtlasVerifiedLedger(self.root / "ledger_clean") as ledger:
            slot = AtlasTrellisSlot(
                client=client,
                ledger=ledger,
                adapter=adapter,
                work_dir=self.root / "work_clean",
                discovery_path=self.disc_path,
            )
            out = slot.run_closed_loop(TrellisBuildPlan(prompt="clean hero totem", target_height_mm=48.0, seed=11))
            self.assertTrue(out.ok)
            self.assertTrue(out.all_hard_gates_passed)
            self.assertEqual(out.winning_attempt, 0)
            self.assertEqual(out.total_attempts, 1)
            self.assertEqual(out.rolled_back_attempts, [])
            self.assertEqual(out.proposal_state, "proposing")
            self.assertEqual(len(out.attempts[0]["repair_steps"]), 0)
            self.assertEqual(ledger.get_head()["id"], out.winning_checkpoint_id)
            self.assertEqual(ledger.get_head()["verification"], "verified")

    def test_closed_loop_repair_fixed_pass(self) -> None:
        client = AtlasIngineClient(base_url=f"http://127.0.0.1:{self.port}")
        adapter = SimulatedMeshAdapter("repair_fixed")
        with AtlasVerifiedLedger(self.root / "ledger_repair") as ledger:
            slot = AtlasTrellisSlot(
                client=client,
                ledger=ledger,
                adapter=adapter,
                work_dir=self.root / "work_repair",
                discovery_path=self.disc_path,
            )
            out = slot.run_closed_loop(TrellisBuildPlan(prompt="repairable organic bust", target_height_mm=50.0, seed=22))
            self.assertTrue(out.ok)
            self.assertTrue(out.all_hard_gates_passed)
            self.assertEqual(out.winning_attempt, 0)
            self.assertEqual(out.total_attempts, 1)
            steps = out.attempts[0]["repair_steps"]
            accepted_steps = [s["step_name"] for s in steps if s["accepted"]]
            self.assertIn("remove_loose_islands", accepted_steps)
            self.assertIn("manifold_fill_holes", accepted_steps)
            self.assertIn("flat_base_cut", accepted_steps)
            self.assertEqual(ledger.get_head()["id"], out.winning_checkpoint_id)
            self.assertEqual(ledger.get_head()["verification"], "verified")

    def test_closed_loop_repair_failed_regenerate_pass(self) -> None:
        client = AtlasIngineClient(base_url=f"http://127.0.0.1:{self.port}")
        adapter = SimulatedMeshAdapter("repair_failed_then_regen_pass")
        with AtlasVerifiedLedger(self.root / "ledger_regen") as ledger:
            slot = AtlasTrellisSlot(
                client=client,
                ledger=ledger,
                adapter=adapter,
                work_dir=self.root / "work_regen",
                discovery_path=self.disc_path,
            )
            out = slot.run_closed_loop(
                TrellisBuildPlan(prompt="armored crystal golem", target_height_mm=60.0, seed=33, max_regen=3)
            )
            self.assertTrue(out.ok)
            self.assertTrue(out.all_hard_gates_passed)
            self.assertEqual(out.winning_attempt, 1)
            self.assertEqual(out.total_attempts, 2)
            # Attempt 0 generated structured feedback and adjusted seed/prompt for attempt 1
            fb0 = out.attempts[0]["feedback_for_next"]
            self.assertIsNotNone(fb0)
            self.assertEqual(fb0["next_seed"], 33 + 9973)
            self.assertEqual(out.attempts[1]["seed"], 33 + 9973)
            self.assertIn("silhouette_sight", fb0["failed_gates"])
            self.assertEqual(ledger.get_head()["id"], out.winning_checkpoint_id)
            self.assertEqual(ledger.get_head()["verification"], "verified")

    def test_closed_loop_monotonic_rollback_on_degraded_retry(self) -> None:
        client = AtlasIngineClient(base_url=f"http://127.0.0.1:{self.port}")
        adapter = SimulatedMeshAdapter("degraded_retry")
        with AtlasVerifiedLedger(self.root / "ledger_rollback") as ledger:
            slot = AtlasTrellisSlot(
                client=client,
                ledger=ledger,
                adapter=adapter,
                work_dir=self.root / "work_rollback",
                discovery_path=self.disc_path,
            )
            out = slot.run_closed_loop(
                TrellisBuildPlan(prompt="fragile relic", target_height_mm=45.0, seed=44, max_regen=2)
            )
            self.assertTrue(out.ok)
            self.assertFalse(out.all_hard_gates_passed)
            # Must keep Attempt 0 (better manifold candidate), rolling back degraded Attempt 1 & 2!
            self.assertEqual(out.winning_attempt, 0)
            self.assertEqual(out.total_attempts, 3)
            self.assertEqual(out.rolled_back_attempts, [1, 2])
            self.assertEqual(out.attempts[1]["rolled_back_to"], out.winning_checkpoint_id)
            self.assertEqual(out.attempts[2]["rolled_back_to"], out.winning_checkpoint_id)
            # Verified Ledger head MUST remain on Attempt 0 while recording failed retries in lineage
            self.assertEqual(ledger.get_head()["id"], out.winning_checkpoint_id)
            self.assertTrue(adapter.proposing_state["manifold"])
            self.assertEqual(adapter.proposing_state["attempt"], 0)
            chain_ok, _chain_msg = ledger.verify_chain()
            self.assertTrue(chain_ok)


class TestOmniBrushCompilerAndMath(unittest.TestCase):
    def test_compiler_sculpt_with_wall_floor_guard(self) -> None:
        p = compile_omni_brush_prompt("soft mirrored clay sculpt brush radius 8mm, keep walls >= 1.4mm")
        self.assertEqual(p.brush_kind, "clay")
        self.assertEqual(p.radius_mm, 8.0)
        self.assertAlmostEqual(p.strength, 0.25)
        self.assertIn("X", p.symmetry)
        self.assertAlmostEqual(p.min_wall_floor_mm, 1.4)

    def test_compiler_all_six_meshmixer_surgery_brushes_and_overlays(self) -> None:
        p1 = compile_omni_brush_prompt("hollow to 2.2mm wall with 3.5mm drain hole at base")
        self.assertEqual(p1.brush_kind, "hollow_drain")
        self.assertAlmostEqual(p1.wall_mm, 2.2)
        self.assertAlmostEqual(p1.drain_hole_diameter_mm, 3.5)

        p2 = compile_omni_brush_prompt("keyed cut at z=45mm with 8mm peg and 0.24mm clearance")
        self.assertEqual(p2.brush_kind, "keyed_cut_peg")
        self.assertAlmostEqual(p2.cut_plane_z_mm, 45.0)
        self.assertAlmostEqual(p2.peg_diameter_mm, 8.0)
        self.assertAlmostEqual(p2.clearance_mm, 0.24)

        p3 = compile_omni_brush_prompt("heal support scars radius 5mm")
        self.assertEqual(p3.brush_kind, "scar_heal")
        self.assertAlmostEqual(p3.radius_mm, 5.0)

        p4 = compile_omni_brush_prompt("inspector auto-repair floating islands and tears")
        self.assertEqual(p4.brush_kind, "inspector_repair")

        p5 = compile_omni_brush_prompt("kitbash stamp spike stud radius 4mm")
        self.assertEqual(p5.brush_kind, "kitbash_stamp")
        self.assertEqual(p5.stamp_primitive, "spike_stud")

        p6 = compile_omni_brush_prompt("masked trellis grow dragon crest detail")
        self.assertEqual(p6.brush_kind, "masked_trellis_weld")

        # Bare slash shorthands routed by Omni Input must dispatch to their respective handlers
        self.assertEqual(compile_omni_brush_prompt("/cut").brush_kind, "keyed_cut_peg")
        self.assertEqual(compile_omni_brush_prompt("/inspect").brush_kind, "inspector_repair")
        self.assertEqual(compile_omni_brush_prompt("/diag").brush_kind, "diagnostic_overlay")

        p7 = compile_omni_brush_prompt("show overhangs, thin walls >= 1.2mm, trapped pockets, center of mass")
        self.assertEqual(p7.brush_kind, "diagnostic_overlay")
        self.assertEqual(set(p7.overlay_modes), {"overhangs", "thin_walls", "trapped_pockets", "center_of_mass"})

    def test_com_stability_convex_hull_math(self) -> None:
        square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (5.0, 5.0)]
        hull = _convex_hull_2d(square)
        self.assertEqual(len(hull), 4)
        inside, margin = _point_in_convex_polygon_margin((5.0, 5.0), hull)
        self.assertTrue(inside)
        self.assertAlmostEqual(margin, 5.0, places=4)
        outside, neg_margin = _point_in_convex_polygon_margin((12.0, 5.0), hull)
        self.assertFalse(outside)
        self.assertLess(neg_margin, 0.0)

    def test_compiler_all_nine_sculpt_brush_types(self) -> None:
        cases = [
            ("clay draw build strip radius 8mm, keep walls >= 1.2mm", "clay"),
            ("sharp crease groove radius 6mm, keep walls >= 1.2mm", "crease"),
            ("pinch ridge edge radius 6mm, keep walls >= 1.2mm", "pinch"),
            ("inflate plump bulge radius 8mm, keep walls >= 1.2mm", "inflate"),
            ("flatten scrape surface radius 7mm, keep walls >= 1.2mm", "scrape"),
            ("flatten plane surface radius 7mm, keep walls >= 1.2mm", "flatten"),
            ("smooth relax surface radius 7mm, keep walls >= 1.2mm", "smooth"),
            ("grab drag pull horn radius 9mm, keep walls >= 1.2mm", "grab"),
            ("mask and thicken armor shell radius 8mm, keep walls >= 1.2mm", "mask_thicken"),
        ]
        for prompt, expected_kind in cases:
            prog = compile_omni_brush_prompt(prompt)
            self.assertEqual(prog.brush_kind, expected_kind, f"Failed for {prompt!r}")
            self.assertGreaterEqual(prog.min_wall_floor_mm, 1.2)
        sym_prog = compile_omni_brush_prompt("clay build radius 7mm with x-symmetry, keep walls >= 1.2mm")
        self.assertEqual(sym_prog.brush_kind, "clay")
        self.assertIn("X", sym_prog.symmetry)

    def test_uncertainty_gated_multicandidate_forking_brushes_and_trellis(self) -> None:
        # High-confidence explicit technical prompts -> 1 direct candidate (fast path)
        for explicit in (
            "hollow 2mm with 3mm drain holes",
            "smooth brush radius 6mm, keep walls >= 1.2mm",
            "keyed cut at z=24mm with 6mm peg and 0.22mm clearance",
        ):
            prop = compile_omni_brush_candidates(explicit)
            self.assertFalse(prop.forked, f"Expected 1-candidate fast path for {explicit!r}, got {prop.assessment}")
            self.assertGreaterEqual(prop.assessment.confidence, 0.85)
            self.assertEqual(len(prop.candidates), 1)

        # Weird / poetic / contradictory prompts -> <0.85 confidence -> 3 mechanically distinct forks
        weird_prompts = [
            "melted gothic wax dripping off rusty iron",
            "make it chunky cyber-organic for 28mm",
            "beat up the cape dramatically",
            "squish like old clay but keep armor crispy",
            "corrupted eldritch barnacles creeping over ancient bronze",
        ]
        for wp in weird_prompts:
            prop = compile_omni_brush_candidates(wp)
            self.assertTrue(prop.forked, f"Expected fork for weird prompt {wp!r}, got {prop.assessment}")
            self.assertLess(prop.assessment.confidence, 0.85)
            self.assertEqual(len(prop.candidates), 3)
            fams = {c.mechanism_family for c in prop.candidates}
            self.assertEqual(fams, {"geometry_sculpt", "sculpt_alpha", "surgery_or_trellis"})
            for c in prop.candidates:
                self.assertGreaterEqual(c.program.min_wall_floor_mm, 1.2)
            self.assertIn("blend_AB", prop.selector_actions)
            self.assertIn("discard", prop.selector_actions)

        # TrellisBuildPlan uncertainty-gated hypothesis forking
        t_explicit = plan_trellis_candidates("solid 75mm upright flat base manifold humanoid knight wall >= 1.2mm")
        self.assertFalse(t_explicit.forked)
        self.assertEqual(len(t_explicit.hypotheses), 1)

        t_weird = plan_trellis_candidates("melted gothic wax cathedral spider, chunky cyber-organic 28mm")
        self.assertTrue(t_weird.forked)
        self.assertLess(t_weird.confidence, 0.85)
        self.assertEqual(len(t_weird.hypotheses), 3)
        self.assertEqual(len({h.plan.seed for h in t_weird.hypotheses}), 3)
        self.assertEqual(len({h.style_family for h in t_weird.hypotheses}), 3)


if __name__ == "__main__":
    unittest.main()
