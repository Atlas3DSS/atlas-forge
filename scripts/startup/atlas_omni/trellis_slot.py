# SPDX-License-Identifier: GPL-3.0-or-later
"""Closed-loop monotonic Plan -> Generate -> Audit -> Repair -> Regenerate engine for TRELLIS.2-4B.

Communicates strictly out-of-process with the MIT TRELLIS.2 worker over loopback HTTP
(POST /v1/atlas/3d/trellis) + SHA-256 atomic .glb staging. Keeps every repair step and every
regeneration attempt strictly monotonic (commit-or-keep best verified candidate; never overwrites a
passing or strictly better mesh with a degraded retry), records full attempt lineage in the
Verified Ledger, and surfaces the winner in Blender's `proposing` state (keep / try again / discard).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable, Protocol

from .geometry_audit import (
    audit_bmesh_object,
    compute_turntable_poses,
    repair_bmesh_object,
    score_geometry_audit,
)
from .ipc_client import AtlasIngineClient, TrellisResult, sha256_file
from .verified_ledger import AtlasVerifiedLedger


REPAIR_LADDER: tuple[str, ...] = (
    "remove_loose_islands",
    "manifold_fill_holes",
    "voxel_remesh",
    "decimate_to_budget",
    "flat_base_cut",
)


@dataclass
class TrellisBuildPlan:
    """Step 1 (PLAN): Structured 3D build specification governing generation, audit, repair, and regen."""

    prompt: str
    target_height_mm: float = 48.0
    require_manifold: bool = True
    require_watertight: bool = True
    min_wall_mm: float = 0.8
    max_triangles: int = 150000
    flat_base: bool = True
    orientation_hint: str = "upright_z_up"
    silhouette_criteria: dict[str, Any] = field(
        default_factory=lambda: {
            "min_views_ok": 6,
            "min_visual_score": 0.65,
            "min_height_ratio": 0.20,
            "max_aspect_ratio": 8.0,
        }
    )
    seed: int = 42
    max_regen: int = 3
    resolution: int = 512
    decimation_target: int = 100000
    remesh: bool = False
    reference_image_png: bytes | None = None
    reference_image_path: str | None = None
    print_bound: bool = False
    require_rig_alignment: bool = False
    rig_template: str | None = None  # e.g. "humanoid_a_pose" | "humanoid_winged" | "quadruped"
    extra_worker_params: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "target_height_mm": self.target_height_mm,
            "require_manifold": self.require_manifold,
            "require_watertight": self.require_watertight,
            "min_wall_mm": self.min_wall_mm,
            "max_triangles": self.max_triangles,
            "flat_base": self.flat_base,
            "orientation_hint": self.orientation_hint,
            "silhouette_criteria": dict(self.silhouette_criteria),
            "seed": self.seed,
            "max_regen": self.max_regen,
            "resolution": self.resolution,
            "decimation_target": self.decimation_target,
            "remesh": self.remesh,
            "has_reference_image": bool(self.reference_image_png or self.reference_image_path),
            "print_bound": self.print_bound,
            "require_rig_alignment": self.require_rig_alignment,
            "rig_template": self.rig_template,
        }


@dataclass(frozen=True)
class TrellisCandidateHypothesis:
    """One distinct TrellisBuildPlan hypothesis forked for an ambiguous/weird mesh-creation prompt."""

    slot: str  # "A" | "B" | "C"
    style_family: str  # "heroic_printable_solid" | "high_detail_sculptural" | "rig_ready_modular"
    rationale: str
    plan: TrellisBuildPlan

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "style_family": self.style_family,
            "rationale": self.rationale,
            "plan": self.plan.to_public_dict(),
        }


@dataclass(frozen=True)
class TrellisForkProposal:
    """Uncertainty-gated TrellisBuildPlan fork proposal before committing repair/rigging."""

    prompt: str
    confidence: float
    forked: bool
    threshold: float
    reason: str
    hypotheses: tuple[TrellisCandidateHypothesis, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "confidence": self.confidence,
            "forked": self.forked,
            "threshold": self.threshold,
            "hypothesis_count": len(self.hypotheses),
            "reason": self.reason,
            "hypotheses": [h.to_dict() for h in self.hypotheses],
        }


def plan_trellis_candidates(
    prompt: str,
    *,
    target_height_mm: float = 48.0,
    min_wall_mm: float = 1.2,
    seed: int = 42,
    confidence_threshold: float = 0.85,
) -> TrellisForkProposal:
    """Fork 2-3 mechanically distinct TrellisBuildPlan hypotheses when a mesh-creation prompt is ambiguous."""
    import re

    raw = prompt.strip()
    low = f" {raw.lower()} "

    # Detect explicit dimensions, print/rig targets, and poetic/contradictory cues
    m_mm = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*mm", low)
    h_mm = float(m_mm.group(1)) if m_mm else float(target_height_mm)
    explicit_spec = sum(
        1
        for pat in (
            r"\b(?:manifold|watertight|flat base|flat_base|upright|a-pose|t-pose|rigged|humanoid|solid|hollow)\b",
            r"[0-9]+(?:\.[0-9]+)?\s*mm",
            r"\b(?:wall|min_wall|poly|triangles)\b",
        )
        if re.search(pat, low)
    )
    weird_cues = [
        w
        for w in (
            "melted",
            "gothic",
            "wax",
            "dripping",
            "rusty",
            "chunky",
            "cyber-organic",
            "cyber",
            "eldritch",
            "weird",
            "floating",
            "squish",
            "crispy",
            "beat up",
            "dramatically",
            "corrupted",
            "ethereal",
            "vibe",
            "barnacle",
            "ancient",
        )
        if w in low
    ]
    has_tension = any(k in low for k in (" but ", " yet ", " mixed ", " dripping off ", " cyber-organic "))

    score = 0.58 + 0.14 * explicit_spec - 0.16 * len(weird_cues) - (0.18 if has_tension else 0.0)
    if len(raw.split()) <= 3 and explicit_spec == 0:
        score -= 0.15
    confidence = round(max(0.05, min(0.99, score)), 4)

    want_rig = any(w in low for w in ("character", "knight", "warrior", "creature", "humanoid", "rig", "pose", "hero"))
    if confidence >= confidence_threshold:
        direct = TrellisBuildPlan(
            prompt=raw,
            target_height_mm=h_mm,
            min_wall_mm=max(0.8, min_wall_mm),
            flat_base=True,
            seed=seed,
            print_bound=("print" in low or "mm" in low),
            require_rig_alignment=want_rig,
            rig_template=("humanoid_a_pose" if want_rig else None),
        )
        return TrellisForkProposal(
            prompt=raw,
            confidence=confidence,
            forked=False,
            threshold=confidence_threshold,
            reason=f"explicit 3D build specification ({confidence:.2f} >= {confidence_threshold:.2f})",
            hypotheses=(
                TrellisCandidateHypothesis(
                    slot="A",
                    style_family="direct_spec",
                    rationale="Single unambiguous build specification",
                    plan=direct,
                ),
            ),
        )

    plan_a = TrellisBuildPlan(
        prompt=f"{raw} — heroic chunky resin-printable proportions, reinforced silhouettes, solid flat base",
        target_height_mm=h_mm,
        min_wall_mm=max(1.4, min_wall_mm),
        max_triangles=90000,
        flat_base=True,
        seed=seed,
        resolution=512,
        print_bound=True,
    )
    plan_b = TrellisBuildPlan(
        prompt=f"{raw} — crisp high-frequency sculptural surface detail, sharp bevels, dramatic silhouette",
        target_height_mm=h_mm,
        min_wall_mm=max(1.2, min_wall_mm),
        max_triangles=150000,
        flat_base=True,
        seed=seed + 101,
        resolution=1024,
        print_bound=True,
    )
    plan_c = TrellisBuildPlan(
        prompt=f"{raw} — clean separated modular forms / A-pose rig-friendly silhouette with clear air gaps",
        target_height_mm=h_mm,
        min_wall_mm=max(1.2, min_wall_mm),
        max_triangles=120000,
        flat_base=True,
        seed=seed + 203,
        resolution=512,
        require_rig_alignment=want_rig,
        rig_template=("humanoid_a_pose" if want_rig else None),
    )
    return TrellisForkProposal(
        prompt=raw,
        confidence=confidence,
        forked=True,
        threshold=confidence_threshold,
        reason=f"ambiguous/poetic mesh creation prompt ({confidence:.2f} < {confidence_threshold:.2f}, cues={weird_cues[:4]})",
        hypotheses=(
            TrellisCandidateHypothesis("A", "heroic_printable_solid", "Chunky print-safe miniature proportions (>=1.4mm walls)", plan_a),
            TrellisCandidateHypothesis("B", "high_detail_sculptural", "High-res sharp-detail sculptural interpretation", plan_b),
            TrellisCandidateHypothesis("C", "rig_ready_modular", "Separated-appendage / rig-friendly modular silhouette", plan_c),
        ),
    )


@dataclass(frozen=True)
class HardGateEvaluation:
    """Evaluation of all hard geometry, silhouette/Sight, and optional printability gates."""

    passed_gates: tuple[str, ...]
    failed_gates: tuple[str, ...]
    all_passed: bool
    composite_score: float
    defects: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed_gates": list(self.passed_gates),
            "failed_gates": list(self.failed_gates),
            "all_passed": self.all_passed,
            "composite_score": self.composite_score,
            "defects": list(self.defects),
        }


def evaluate_hard_gates(
    plan: TrellisBuildPlan,
    geo_audit: dict[str, Any],
    visual_audit: dict[str, Any] | None = None,
    print_audit: dict[str, Any] | None = None,
    rig_audit: dict[str, Any] | None = None,
) -> HardGateEvaluation:
    """Check every hard invariant in TrellisBuildPlan and compute composite quality score."""
    passed: list[str] = []
    failed: list[str] = []
    defects: list[str] = []

    def _gate(name: str, ok: bool, detail: str) -> None:
        if ok:
            passed.append(name)
        else:
            failed.append(name)
            defects.append(detail)

    # 1. Manifold & watertight
    if plan.require_manifold:
        nm_e = int(geo_audit.get("non_manifold_edges", 0))
        nm_v = int(geo_audit.get("non_manifold_verts", 0))
        _gate("manifold", bool(geo_audit.get("manifold", False)), f"non-manifold geometry (edges={nm_e}, verts={nm_v})")
    if plan.require_watertight:
        be = int(geo_audit.get("boundary_edges", 0))
        _gate("watertight", bool(geo_audit.get("watertight", False)), f"open boundary edges={be}")

    # 2. Zero floating islands
    islands = int(geo_audit.get("floating_island_count", 0))
    _gate("no_floating_islands", islands == 0, f"floating_island_count={islands}")

    # 3. Minimum wall thickness (for dense organic meshes with >500 samples, allow <=2% isolated surface micro-ridges if p05 >= target)
    mw = geo_audit.get("min_wall_mm")
    p05 = geo_audit.get("p05_wall_mm")
    sample_n = int(geo_audit.get("wall_sample_count", 0) or 0)
    thin_ratio = float(geo_audit.get("thin_wall_face_ratio", 1.0) if geo_audit.get("thin_wall_face_ratio") is not None else 1.0)
    if mw is not None:
        strict_ok = float(mw) >= float(plan.min_wall_mm) - 1e-3
        dense_organic_ok = (
            p05 is not None
            and sample_n >= 500
            and float(p05) >= float(plan.min_wall_mm) - 1e-3
            and thin_ratio <= 0.02
        )
        _gate(
            "min_wall_mm",
            strict_ok or dense_organic_ok,
            f"min_wall_mm={float(mw):.3f} (p05={p05}, thin_ratio={thin_ratio:.3f}) < target {plan.min_wall_mm:.3f}",
        )
    else:
        _gate("min_wall_mm", False, "min_wall_mm could not be measured (degenerate/empty shell)")

    # 4. Polygon budget
    tris = int(geo_audit.get("triangle_count", 0))
    _gate("poly_budget", 4 <= tris <= int(plan.max_triangles), f"triangle_count={tris} outside [4, {plan.max_triangles}]")

    # 5. Scale / height fidelity (within +-15% of target_height_mm)
    bounds_mm = geo_audit.get("bounds_mm") or [0.0, 0.0, 0.0]
    height_mm = float(bounds_mm[2]) if len(bounds_mm) >= 3 else 0.0
    max_xy = max(float(bounds_mm[0]), float(bounds_mm[1]), 1e-6) if len(bounds_mm) >= 2 else 1e-6
    height_ratio = height_mm / max(plan.target_height_mm, 1e-6)
    min_h_ratio = float(plan.silhouette_criteria.get("min_height_ratio", 0.20))
    scale_ok = (min_h_ratio <= height_ratio <= 1.25) and (height_mm > 0.5)
    _gate("scale_mm", scale_ok, f"height_mm={height_mm:.2f} vs target {plan.target_height_mm:.2f} (ratio={height_ratio:.2f})")

    # 6. Flat base contact when required
    if plan.flat_base:
        z_min_mm = float(geo_audit.get("z_min_mm", 999.0))
        _gate("flat_base", abs(z_min_mm) <= 0.35, f"z_min_mm={z_min_mm:.3f} not seated flat on build plane")

    # 7. 6-angle Sight / silhouette check
    vis_score = 1.0
    if visual_audit is not None:
        min_vis = float(plan.silhouette_criteria.get("min_visual_score", 0.65))
        vis_score = float(visual_audit.get("visual_score", 0.0))
        sil_ok = bool(visual_audit.get("silhouette_ok", False)) and (vis_score >= min_vis)
        vdefs = visual_audit.get("defects") or []
        _gate("silhouette_sight", sil_ok, f"6-angle Sight failed (score={vis_score:.2f}, defects={vdefs})")
    else:
        aspect = max(height_mm / max_xy, max_xy / max(height_mm, 1e-6))
        max_asp = float(plan.silhouette_criteria.get("max_aspect_ratio", 8.0))
        _gate("silhouette_sight", aspect <= max_asp and height_ratio >= min_h_ratio, f"collapsed/extreme aspect={aspect:.2f}")

    # 8. Optional DragonFruit printability gate
    if plan.print_bound and print_audit is not None:
        p_ok = bool(print_audit.get("ok", False)) and int(print_audit.get("hero_heavy_contact_violations", 0)) == 0
        _gate("dragonfruit_printability", p_ok, f"DragonFruit printability failed: {print_audit.get('reason', 'gate fail')}")

    # 9. Optional Bones-First Rig-Alignment Gates (bone-in-volume containment + limb separation)
    if plan.require_rig_alignment and rig_audit is not None:
        r_ok = bool(rig_audit.get("passed", False))
        _gate(
            "rig_alignment",
            r_ok,
            f"rig alignment failed (containment={rig_audit.get('containment_ratio')}, limbs_separated={rig_audit.get('limbs_separated')})",
        )

    geo_score = float(geo_audit.get("score", score_geometry_audit(geo_audit, min_wall_floor_mm=plan.min_wall_mm)))
    composite = round(0.70 * geo_score + 0.30 * max(0.0, min(1.0, vis_score)), 6)
    return HardGateEvaluation(
        passed_gates=tuple(passed),
        failed_gates=tuple(failed),
        all_passed=(len(failed) == 0),
        composite_score=composite,
        defects=tuple(defects),
    )


def monotonic_step_acceptable(
    before_eval: HardGateEvaluation,
    after_eval: HardGateEvaluation,
    *,
    strict_improvement: bool = True,
) -> tuple[bool, str]:
    """Enforce monotonic commit-or-keep: never break a passing hard gate and never degrade score."""
    before_set = set(before_eval.passed_gates)
    after_set = set(after_eval.passed_gates)
    regressed_gates = sorted(before_set - after_set)
    if regressed_gates:
        return False, f"regressed hard invariants: {regressed_gates}"

    gained_gates = sorted(after_set - before_set)
    if gained_gates:
        return True, f"cleared hard gates {gained_gates} (score {before_eval.composite_score:.4f} -> {after_eval.composite_score:.4f})"

    if strict_improvement:
        if after_eval.composite_score > before_eval.composite_score + 1e-6:
            return True, f"score improved {before_eval.composite_score:.4f} -> {after_eval.composite_score:.4f}"
        return False, f"no strict improvement ({before_eval.composite_score:.4f} -> {after_eval.composite_score:.4f})"
    if after_eval.composite_score >= before_eval.composite_score - 1e-6:
        return True, f"preserved score {after_eval.composite_score:.4f} -> {after_eval.composite_score:.4f}"
    return False, f"score degraded {before_eval.composite_score:.4f} -> {after_eval.composite_score:.4f}"


def candidate_rank(ev: HardGateEvaluation) -> tuple[int, int, float]:
    """Total ordering across candidates: all_passed > count of passed hard gates > composite score."""
    return (1 if ev.all_passed else 0, len(ev.passed_gates), ev.composite_score)


def build_regen_feedback(
    plan: TrellisBuildPlan,
    attempt: int,
    ev: HardGateEvaluation,
    geo_audit: dict[str, Any],
    visual_audit: dict[str, Any] | None,
) -> dict[str, Any]:
    """Synthesize structured defect feedback & deterministic seed/conditioning adjustment for retry."""
    next_attempt = attempt + 1
    next_seed = int(plan.seed) + next_attempt * 9973
    adjustments: list[str] = []
    if "manifold" in ev.failed_gates or "watertight" in ev.failed_gates:
        adjustments.append("solid closed watertight volume, zero thin shells or open holes")
    if "no_floating_islands" in ev.failed_gates:
        adjustments.append("single unified connected solid body, no detached floating parts")
    if "silhouette_sight" in ev.failed_gates or "scale_mm" in ev.failed_gates:
        adjustments.append("clear upright 3D volumetric silhouette, balanced proportions, no flat pancake collapse")
    if "min_wall_mm" in ev.failed_gates:
        adjustments.append(f"thick sturdy walls >= {plan.min_wall_mm:.1f} mm")
    if "flat_base" in ev.failed_gates:
        adjustments.append("flat grounded pedestal base")

    return {
        "from_attempt": attempt,
        "next_attempt": next_attempt,
        "next_seed": next_seed,
        "failed_gates": list(ev.failed_gates),
        "defects": list(ev.defects),
        "prior_score": ev.composite_score,
        "prior_triangle_count": int(geo_audit.get("triangle_count", 0)),
        "prior_visual_score": float(visual_audit.get("visual_score", 0.0)) if visual_audit else None,
        "conditioning_hints": adjustments,
        "adjusted_prompt": f"{plan.prompt}; {'; '.join(adjustments)}" if adjustments else plan.prompt,
        "guidance_delta": round(0.5 * next_attempt, 2),
        "force_remesh": False,
    }


@dataclass
class RepairStepRecord:
    step_name: str
    accepted: bool
    reason: str
    before_score: float
    after_score: float
    before_failed_gates: list[str]
    after_failed_gates: list[str]
    checkpoint_id: str | None = None


@dataclass
class AttemptRecord:
    attempt: int
    seed: int
    prompt_used: str
    trellis_result: dict[str, Any]
    initial_audit: dict[str, Any]
    initial_visual_audit: dict[str, Any]
    initial_gates: dict[str, Any]
    repair_steps: list[RepairStepRecord]
    final_audit: dict[str, Any]
    final_visual_audit: dict[str, Any]
    final_gates: dict[str, Any]
    checkpoint_id: str
    accepted_as_new_best: bool
    rolled_back_to: str | None
    feedback_for_next: dict[str, Any] | None = None


@dataclass
class ClosedLoopOutcome:
    ok: bool
    all_hard_gates_passed: bool
    winning_attempt: int
    winning_checkpoint_id: str
    winning_asset_path: str
    winning_asset_sha256: str
    winning_audit: dict[str, Any]
    winning_visual_audit: dict[str, Any]
    winning_gates: dict[str, Any]
    proposal_state: str  # "proposing" | "accepted" | "discarded"
    rolled_back_attempts: list[int]
    total_attempts: int
    attempts: list[dict[str, Any]]
    plan: dict[str, Any]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class MeshEngineAdapter(Protocol):
    """Pluggable geometry/render adapter implemented by BlenderMeshAdapter & SimulatedMeshAdapter."""

    def load_generated_asset(self, asset_path: str, plan: TrellisBuildPlan, attempt: int) -> Any: ...

    def snapshot_handle(self, handle: Any) -> Any: ...

    def restore_handle(self, handle: Any, snapshot: Any) -> Any: ...

    def audit_geometry(self, handle: Any, plan: TrellisBuildPlan) -> dict[str, Any]: ...

    def audit_six_angle_sight(self, handle: Any, plan: TrellisBuildPlan) -> dict[str, Any]: ...

    def apply_repair_step(self, handle: Any, step_name: str, plan: TrellisBuildPlan) -> dict[str, Any]: ...

    def export_verified_glb(self, handle: Any, out_path: Path) -> str: ...

    def set_proposing_mesh(self, handle: Any) -> None: ...


class BlenderMeshAdapter:
    """Real Blender 5.2.5 LTS BMesh/Manifold/Turntable adapter for AtlasTrellisSlot."""

    def __init__(self, *, ingine_client: AtlasIngineClient | None = None) -> None:
        self.ingine_client = ingine_client

    def load_generated_asset(self, asset_path: str, plan: TrellisBuildPlan, attempt: int) -> Any:
        import bpy
        from mathutils import Vector

        before = set(bpy.data.objects.keys())
        bpy.ops.import_scene.gltf(filepath=str(asset_path))
        new_objs = [o for o in bpy.data.objects if o.name not in before and o.type == "MESH"]
        if not new_objs:
            raise RuntimeError(f"glTF import produced zero mesh objects from {asset_path}")

        bpy.ops.object.select_all(action="DESELECT")
        for o in new_objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = new_objs[0]
        if len(new_objs) > 1:
            bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active
        obj.name = f"AtlasTrellisCandidate_a{attempt}"
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

        # Normalize placement so z_min rests at 0.0 (XY centered)
        coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        min_z = min(c.z for c in coords)
        cx = 0.5 * (min(c.x for c in coords) + max(c.x for c in coords))
        cy = 0.5 * (min(c.y for c in coords) + max(c.y for c in coords))
        obj.location.x -= cx
        obj.location.y -= cy
        obj.location.z -= min_z
        bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
        return obj

    def snapshot_handle(self, handle: Any) -> dict[str, Any]:
        """Clone the complete Blender Mesh datablock (preserving UVs, PBR materials, attributes, and geometry)."""
        mesh_copy = handle.data.copy()
        return {"mesh": mesh_copy, "matrix_world": [list(row) for row in handle.matrix_world]}

    def restore_handle(self, handle: Any, snapshot: dict[str, Any]) -> Any:
        import bpy
        from mathutils import Matrix

        old_mesh = handle.data
        handle.data = snapshot["mesh"].copy()
        handle.data.update()
        if old_mesh is not None and old_mesh != snapshot["mesh"] and old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)
        handle.matrix_world = Matrix(snapshot["matrix_world"])
        return handle

    def audit_geometry(self, handle: Any, plan: TrellisBuildPlan) -> dict[str, Any]:
        return audit_bmesh_object(handle, min_wall_threshold_mm=plan.min_wall_mm)

    def audit_six_angle_sight(self, handle: Any, plan: TrellisBuildPlan) -> dict[str, Any]:
        """Compute 6 canonical Sight turntable poses & deterministic silhouette/occupancy audit."""
        from mathutils import Vector

        coords = [handle.matrix_world @ Vector(c) for c in handle.bound_box]
        min_v = Vector((min(c.x for c in coords), min(c.y for c in coords), min(c.z for c in coords)))
        max_v = Vector((max(c.x for c in coords), max(c.y for c in coords), max(c.z for c in coords)))
        center = (min_v + max_v) * 0.5
        ext = max_v - min_v
        radius = max(ext.length * 0.5, 1e-4)
        poses = compute_turntable_poses((center.x, center.y, center.z), radius=radius)

        # Deterministic geometric silhouette evaluation across all 6 canonical angles:
        # checks non-collapsed 3D volume, aspect balance, height ratio vs plan, and mesh coverage.
        bx, by, bz = ext.x * 1000.0, ext.y * 1000.0, ext.z * 1000.0
        target_h = max(plan.target_height_mm, 1e-6)
        height_ratio = bz / target_h
        max_xy = max(bx, by, 1e-6)
        aspect = max(bz / max_xy, max_xy / max(bz, 1e-6))
        min_h_ratio = float(plan.silhouette_criteria.get("min_height_ratio", 0.20))
        max_asp = float(plan.silhouette_criteria.get("max_aspect_ratio", 8.0))

        defects: list[str] = []
        views_ok = 6
        score = 1.0
        if height_ratio < min_h_ratio:
            defects.append(f"collapsed_vertical_silhouette (height_ratio={height_ratio:.2f} < {min_h_ratio})")
            views_ok = 2
            score -= 0.55
        if aspect > max_asp:
            defects.append(f"extreme_aspect_ratio ({aspect:.2f} > {max_asp})")
            views_ok = min(views_ok, 3)
            score -= 0.40
        if len(handle.data.polygons) < 12:
            defects.append(f"insufficient_silhouette_detail (polys={len(handle.data.polygons)})")
            views_ok = min(views_ok, 2)
            score -= 0.50

        score = round(max(0.0, min(1.0, score)), 4)
        return {
            "angles": [p.name for p in poses],
            "views_ok": views_ok,
            "visual_score": score,
            "silhouette_ok": (len(defects) == 0 and views_ok >= int(plan.silhouette_criteria.get("min_views_ok", 6))),
            "defects": defects,
            "bounds_mm": [round(bx, 2), round(by, 2), round(bz, 2)],
            "critic_mode": "deterministic_6angle_turntable",
        }

    def apply_repair_step(self, handle: Any, step_name: str, plan: TrellisBuildPlan) -> dict[str, Any]:
        import bmesh
        import bpy
        from mathutils import Vector

        if step_name == "remove_loose_islands":
            bm = bmesh.new()
            bm.from_mesh(handle.data)
            # Weld coincident glTF UV-chart seam vertices FIRST so UV charts are not split into false islands
            bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-4)
            bm.verts.ensure_lookup_table()
            bm.faces.ensure_lookup_table()
            loose_verts = [v for v in bm.verts if not v.link_faces]
            if loose_verts:
                bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
            # Keep largest connected component when disconnected islands exist
            bm.faces.ensure_lookup_table()
            visited = [False] * len(bm.faces)
            comps: list[list[Any]] = []
            for idx, f in enumerate(bm.faces):
                if visited[idx]:
                    continue
                stack = [f]
                visited[idx] = True
                comp = []
                while stack:
                    cur = stack.pop()
                    comp.append(cur)
                    for e in cur.edges:
                        for nf in e.link_faces:
                            if not visited[nf.index]:
                                visited[nf.index] = True
                                stack.append(nf)
                comps.append(comp)
            removed_islands = 0
            if len(comps) > 1:
                comps.sort(key=len, reverse=True)
                to_del = [f for comp in comps[1:] for f in comp]
                bmesh.ops.delete(bm, geom=to_del, context="FACES")
                removed_islands = len(comps) - 1
                loose2 = [v for v in bm.verts if not v.link_faces]
                if loose2:
                    bmesh.ops.delete(bm, geom=loose2, context="VERTS")
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
            bm.to_mesh(handle.data)
            handle.data.update()
            bm.free()
            return {"removed_loose_verts": len(loose_verts), "removed_islands": removed_islands}

        if step_name == "manifold_fill_holes":
            return repair_bmesh_object(handle, merge_distance=1e-4)

        if step_name == "voxel_remesh":
            coords = [handle.matrix_world @ Vector(c) for c in handle.bound_box]
            max_dim = max(
                max(c.x for c in coords) - min(c.x for c in coords),
                max(c.y for c in coords) - min(c.y for c in coords),
                max(c.z for c in coords) - min(c.z for c in coords),
                0.005,
            )
            bpy.ops.object.select_all(action="DESELECT")
            handle.select_set(True)
            bpy.context.view_layer.objects.active = handle

            # Check if raw neural mesh has open boundary slits or non-manifold edges:
            # OpenVDB VOXEL fails flood-fill on open meshes, so close via Octree SMOOTH first.
            bm_chk = bmesh.new()
            bm_chk.from_mesh(handle.data)
            has_open_or_nm = any(len(e.link_faces) != 2 for e in bm_chk.edges)
            bm_chk.free()
            octree_closed = False
            if has_open_or_nm:
                m_oct = handle.modifiers.new(name="AtlasOctreeClose", type="REMESH")
                m_oct.mode = "SMOOTH"
                m_oct.octree_depth = 7
                m_oct.use_remove_disconnected = True
                bpy.ops.object.modifier_apply(modifier=m_oct.name)
                octree_closed = True

            voxel_size = max(0.00045, min(max_dim / 96.0, max(0.00055, (plan.min_wall_mm / 1000.0) * 0.68)))
            mod = handle.modifiers.new(name="AtlasVoxelRemesh", type="REMESH")
            mod.mode = "VOXEL"
            mod.voxel_size = voxel_size
            mod.use_smooth_shade = False
            bpy.ops.object.modifier_apply(modifier=mod.name)

            # Prune any tiny detached marching-cubes micro-islands WITHOUT remove_doubles (which can pinch vertices)
            bm_p = bmesh.new()
            bm_p.from_mesh(handle.data)
            bm_p.faces.ensure_lookup_table()
            vis = [False] * len(bm_p.faces)
            comps_v: list[list[Any]] = []
            for idx, f in enumerate(bm_p.faces):
                if vis[idx]:
                    continue
                stk = [f]
                vis[idx] = True
                comp = []
                while stk:
                    cur = stk.pop()
                    comp.append(cur)
                    for e in cur.edges:
                        for nf in e.link_faces:
                            if not vis[nf.index]:
                                vis[nf.index] = True
                                stk.append(nf)
                comps_v.append(comp)
            pruned = 0
            if len(comps_v) > 1:
                comps_v.sort(key=len, reverse=True)
                to_del = [f for c in comps_v[1:] for f in c]
                bmesh.ops.delete(bm_p, geom=to_del, context="FACES")
                pruned = len(comps_v) - 1
                lv = [v for v in bm_p.verts if not v.link_faces]
                if lv:
                    bmesh.ops.delete(bm_p, geom=lv, context="VERTS")
            if bm_p.verts:
                min_z = min(v.co.z for v in bm_p.verts)
                for v in bm_p.verts:
                    v.co.z -= min_z
            bmesh.ops.recalc_face_normals(bm_p, faces=bm_p.faces[:])
            bm_p.to_mesh(handle.data)
            handle.data.update()
            bm_p.free()
            return {"octree_closed": octree_closed, "voxel_size_m": round(voxel_size, 6), "pruned_islands": pruned}

        if step_name == "decimate_to_budget":
            tri_count = sum(max(1, len(p.vertices) - 2) for p in handle.data.polygons)
            if tri_count <= plan.max_triangles:
                return {"skipped": True, "tri_count": tri_count}
            ratio = max(0.05, min(0.95, 0.92 * float(plan.max_triangles) / float(tri_count)))
            mod = handle.modifiers.new(name="AtlasDecimate", type="DECIMATE")
            mod.ratio = ratio
            bpy.ops.object.select_all(action="DESELECT")
            handle.select_set(True)
            bpy.context.view_layer.objects.active = handle
            bpy.ops.object.modifier_apply(modifier=mod.name)
            tri_after = sum(max(1, len(p.vertices) - 2) for p in handle.data.polygons)
            return {"decimate_ratio": round(ratio, 4), "tri_before": tri_count, "tri_after": tri_after}

        if step_name == "flat_base_cut":
            if not plan.flat_base:
                return {"skipped": True}
            bm = bmesh.new()
            bm.from_mesh(handle.data)
            if bm.verts:
                min_z = min(v.co.z for v in bm.verts)
                for v in bm.verts:
                    v.co.z -= min_z
                # Bisect slight 0.15 mm skim to guarantee a flat printable base contact plane
                geom = list(bm.verts) + list(bm.edges) + list(bm.faces)
                bmesh.ops.bisect_plane(
                    bm,
                    geom=geom,
                    plane_co=(0.0, 0.0, 0.00015),
                    plane_no=(0.0, 0.0, 1.0),
                    clear_inner=True,
                    clear_outer=False,
                )
                boundary = [e for e in bm.edges if len(e.link_faces) == 1]
                if boundary:
                    bmesh.ops.holes_fill(bm, edges=boundary, sides=0)
                min_z2 = min(v.co.z for v in bm.verts)
                for v in bm.verts:
                    v.co.z -= min_z2
                bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
            bm.to_mesh(handle.data)
            handle.data.update()
            bm.free()
            return {"seated_z_min_mm": 0.0}

        raise ValueError(f"Unknown repair step: {step_name!r}")

    def export_verified_glb(self, handle: Any, out_path: Path) -> str:
        import bpy

        out_path.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.object.select_all(action="DESELECT")
        handle.select_set(True)
        bpy.context.view_layer.objects.active = handle
        bpy.ops.export_scene.gltf(
            filepath=str(out_path),
            export_format="GLB",
            use_selection=True,
            export_yup=True,
            export_apply=True,
            export_materials="EXPORT",
        )
        return sha256_file(out_path)

    def set_proposing_mesh(self, handle: Any) -> None:
        import bpy

        handle["atlas_proposal_state"] = "proposing"
        bpy.ops.object.select_all(action="DESELECT")
        handle.select_set(True)
        bpy.context.view_layer.objects.active = handle


class AtlasTrellisSlot:
    """Closed-loop monotonic Plan -> Generate -> Audit -> Repair -> Regenerate orchestrator."""

    def __init__(
        self,
        *,
        client: AtlasIngineClient,
        ledger: AtlasVerifiedLedger,
        adapter: MeshEngineAdapter,
        work_dir: str | Path,
        discovery_path: str | Path | None = None,
        bearer_token: str | None = None,
        printability_auditor: Callable[[Any, TrellisBuildPlan], dict[str, Any]] | None = None,
        rig_auditor: Callable[[Any, TrellisBuildPlan], dict[str, Any]] | None = None,
    ) -> None:
        self.client = client
        self.ledger = ledger
        self.adapter = adapter
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.discovery_path = discovery_path
        self.bearer_token = bearer_token
        self.printability_auditor = printability_auditor
        self.rig_auditor = rig_auditor

    def run_closed_loop(self, plan: TrellisBuildPlan) -> ClosedLoopOutcome:
        """Execute Plan -> Generate -> Audit -> Repair -> Regenerate with strict monotonic rollback."""
        max_attempts = 1 + max(0, int(plan.max_regen))
        attempts: list[AttemptRecord] = []
        rolled_back_attempts: list[int] = []

        best_rank: tuple[int, int, float] | None = None
        best_handle: Any = None
        best_snapshot: Any = None
        best_attempt_idx = -1
        best_ckpt_id = ""
        best_audit: dict[str, Any] = {}
        best_visual: dict[str, Any] = {}
        best_eval: HardGateEvaluation | None = None
        best_asset_path = ""

        feedback: dict[str, Any] | None = None
        current_prompt = plan.prompt
        current_seed = int(plan.seed)

        for attempt in range(max_attempts):
            attempt_dir = self.work_dir / f"attempt_{attempt:02d}"
            attempt_dir.mkdir(parents=True, exist_ok=True)

            # 2. GENERATE via out-of-process MIT TRELLIS worker
            extra = dict(plan.extra_worker_params)
            if feedback and feedback.get("guidance_delta"):
                extra["guidance"] = float(extra.get("guidance", 7.5)) + float(feedback["guidance_delta"])
            t_res: TrellisResult = self.client.request_trellis_3d(
                prompt=current_prompt,
                output_dir=attempt_dir,
                reference_image_png=plan.reference_image_png,
                reference_image_path=plan.reference_image_path,
                target_height_mm=plan.target_height_mm,
                seed=current_seed,
                fmt="glb",
                timeout_s=300.0,
                bearer_token=self.bearer_token,
                discovery_path=self.discovery_path,
                attempt=attempt,
                feedback=feedback,
                resolution=plan.resolution,
                decimation_target=plan.decimation_target,
                remesh=bool(plan.remesh or (feedback and feedback.get("force_remesh"))),
                extra_params=extra or None,
            )
            if not t_res.ok:
                # Record failed generation attempt in lineage without disturbing any winning head
                empty_audit = {"manifold": False, "watertight": False, "score": 0.0, "geometry_sha256": "0" * 64}
                empty_vis = {"visual_score": 0.0, "silhouette_ok": False, "defects": [t_res.error or "generate_failed"]}
                fail_eval = evaluate_hard_gates(plan, empty_audit, empty_vis)
                ckpt = self.ledger.append_checkpoint(
                    label=f"trellis a{attempt} generate failed",
                    scene_sha256="0" * 64,
                    source_channel="trellis",
                    verification="failed",
                    verification_report={"error": t_res.error, "attempt": attempt, "seed": current_seed},
                    advance_head=False,
                )
                feedback = build_regen_feedback(plan, attempt, fail_eval, empty_audit, empty_vis)
                attempts.append(
                    AttemptRecord(
                        attempt=attempt,
                        seed=current_seed,
                        prompt_used=current_prompt,
                        trellis_result=asdict(t_res),
                        initial_audit=empty_audit,
                        initial_visual_audit=empty_vis,
                        initial_gates=fail_eval.to_dict(),
                        repair_steps=[],
                        final_audit=empty_audit,
                        final_visual_audit=empty_vis,
                        final_gates=fail_eval.to_dict(),
                        checkpoint_id=ckpt["id"],
                        accepted_as_new_best=False,
                        rolled_back_to=best_ckpt_id or None,
                        feedback_for_next=feedback if attempt + 1 < max_attempts else None,
                    )
                )
                rolled_back_attempts.append(attempt)
                current_seed = int(feedback["next_seed"])
                current_prompt = str(feedback["adjusted_prompt"])
                continue

            # 3. AUDIT (geometry + 6-angle Sight + optional DragonFruit printability)
            handle = self.adapter.load_generated_asset(t_res.asset_path, plan, attempt)
            init_audit = self.adapter.audit_geometry(handle, plan)
            init_visual = self.adapter.audit_six_angle_sight(handle, plan)
            init_print = self.printability_auditor(handle, plan) if (plan.print_bound and self.printability_auditor) else None
            init_rig = self.rig_auditor(handle, plan) if (plan.require_rig_alignment and self.rig_auditor) else None
            init_eval = evaluate_hard_gates(plan, init_audit, init_visual, init_print, init_rig)

            cur_audit = init_audit
            cur_visual = init_visual
            cur_eval = init_eval
            repair_records: list[RepairStepRecord] = []

            # 4. REPAIR (monotonic commit-or-keep ladder) if any geometry/budget/base gate failed
            geom_repairable_gates = {"manifold", "watertight", "no_floating_islands", "poly_budget", "flat_base", "min_wall_mm"}
            if not cur_eval.all_passed and (set(cur_eval.failed_gates) & geom_repairable_gates):
                for step_name in REPAIR_LADDER:
                    if cur_eval.all_passed:
                        break
                    # Skip unnecessary steps when already clean on that dimension
                    if step_name == "decimate_to_budget" and "poly_budget" not in cur_eval.failed_gates:
                        continue
                    if step_name == "flat_base_cut" and "flat_base" not in cur_eval.failed_gates:
                        continue
                    if step_name == "remove_loose_islands" and "no_floating_islands" not in cur_eval.failed_gates and cur_audit.get("manifold"):
                        continue

                    pre_snap = self.adapter.snapshot_handle(handle)
                    self.adapter.apply_repair_step(handle, step_name, plan)
                    post_audit = self.adapter.audit_geometry(handle, plan)
                    post_visual = self.adapter.audit_six_angle_sight(handle, plan)
                    post_print = self.printability_auditor(handle, plan) if (plan.print_bound and self.printability_auditor) else None
                    post_eval = evaluate_hard_gates(plan, post_audit, post_visual, post_print)

                    ok_step, step_reason = monotonic_step_acceptable(cur_eval, post_eval, strict_improvement=True)
                    if ok_step:
                        step_ckpt = self.ledger.append_checkpoint(
                            label=f"trellis a{attempt} repair:{step_name}",
                            scene_sha256=str(post_audit.get("geometry_sha256") or t_res.sha256),
                            source_channel="repair",
                            verification="verified" if post_eval.all_passed else "unverified",
                            verification_report={"step": step_name, "audit": post_audit, "gates": post_eval.to_dict()},
                            advance_head=False,
                        )
                        repair_records.append(
                            RepairStepRecord(
                                step_name=step_name,
                                accepted=True,
                                reason=step_reason,
                                before_score=cur_eval.composite_score,
                                after_score=post_eval.composite_score,
                                before_failed_gates=list(cur_eval.failed_gates),
                                after_failed_gates=list(post_eval.failed_gates),
                                checkpoint_id=step_ckpt["id"],
                            )
                        )
                        cur_audit = post_audit
                        cur_visual = post_visual
                        cur_eval = post_eval
                    else:
                        # Rollback failed/non-improving repair step immediately
                        self.adapter.restore_handle(handle, pre_snap)
                        repair_records.append(
                            RepairStepRecord(
                                step_name=step_name,
                                accepted=False,
                                reason=f"rolled_back: {step_reason}",
                                before_score=cur_eval.composite_score,
                                after_score=post_eval.composite_score,
                                before_failed_gates=list(cur_eval.failed_gates),
                                after_failed_gates=list(post_eval.failed_gates),
                                checkpoint_id=None,
                            )
                        )

            # Cross-attempt monotonic commit-or-keep decision
            cur_rank = candidate_rank(cur_eval)
            is_new_best = best_rank is None or (cur_rank > best_rank)
            # Never replace an already passing candidate with a failing one (guaranteed by cur_rank[0])
            if is_new_best:
                ver_state = "verified" if cur_eval.all_passed else "unverified"
                ckpt = self.ledger.append_checkpoint(
                    label=f"trellis a{attempt} {'pass' if cur_eval.all_passed else 'candidate'}",
                    scene_sha256=str(cur_audit.get("geometry_sha256") or t_res.sha256),
                    source_channel="trellis",
                    verification=ver_state,
                    verification_report={
                        "attempt": attempt,
                        "seed": current_seed,
                        "asset_sha256": t_res.sha256,
                        "audit": cur_audit,
                        "visual": cur_visual,
                        "gates": cur_eval.to_dict(),
                        "repair_steps": [asdict(r) for r in repair_records],
                    },
                    advance_head=True,
                )
                best_rank = cur_rank
                best_handle = handle
                best_snapshot = self.adapter.snapshot_handle(handle)
                best_attempt_idx = attempt
                best_ckpt_id = ckpt["id"]
                best_audit = cur_audit
                best_visual = cur_visual
                best_eval = cur_eval
                best_asset_path = t_res.asset_path
                rolled_back_to = None
            else:
                # Retry degraded or failed to improve -> record failed attempt, keep Verified Ledger head on best!
                ckpt = self.ledger.append_checkpoint(
                    label=f"trellis a{attempt} rejected (kept a{best_attempt_idx})",
                    scene_sha256=str(cur_audit.get("geometry_sha256") or t_res.sha256),
                    source_channel="trellis",
                    verification="failed",
                    verification_report={
                        "attempt": attempt,
                        "seed": current_seed,
                        "kept_best_attempt": best_attempt_idx,
                        "kept_best_checkpoint": best_ckpt_id,
                        "audit": cur_audit,
                        "gates": cur_eval.to_dict(),
                    },
                    advance_head=False,
                )
                if best_handle is not None and best_snapshot is not None:
                    self.adapter.restore_handle(best_handle, best_snapshot)
                rolled_back_attempts.append(attempt)
                rolled_back_to = best_ckpt_id

            next_fb = None
            if not cur_eval.all_passed and (attempt + 1) < max_attempts:
                next_fb = build_regen_feedback(plan, attempt, cur_eval, cur_audit, cur_visual)

            attempts.append(
                AttemptRecord(
                    attempt=attempt,
                    seed=current_seed,
                    prompt_used=current_prompt,
                    trellis_result=asdict(t_res),
                    initial_audit=init_audit,
                    initial_visual_audit=init_visual,
                    initial_gates=init_eval.to_dict(),
                    repair_steps=repair_records,
                    final_audit=cur_audit,
                    final_visual_audit=cur_visual,
                    final_gates=cur_eval.to_dict(),
                    checkpoint_id=ckpt["id"],
                    accepted_as_new_best=is_new_best,
                    rolled_back_to=rolled_back_to,
                    feedback_for_next=next_fb,
                )
            )

            # Stop early once all hard & Sight gates pass!
            if best_eval is not None and best_eval.all_passed:
                break

            if next_fb is not None:
                feedback = next_fb
                current_seed = int(next_fb["next_seed"])
                current_prompt = str(next_fb["adjusted_prompt"])

        # Present winning candidate in Blender's `proposing` state (keep / try again / discard)
        winning_glb_path = best_asset_path
        winning_glb_sha = sha256_file(best_asset_path) if best_asset_path and Path(best_asset_path).is_file() else ""
        if best_handle is not None and best_snapshot is not None:
            self.adapter.restore_handle(best_handle, best_snapshot)
            self.adapter.set_proposing_mesh(best_handle)
            out_glb = self.work_dir / f"winning_a{best_attempt_idx:02d}.glb"
            winning_glb_sha = self.adapter.export_verified_glb(best_handle, out_glb)
            winning_glb_path = str(out_glb)

        all_passed = bool(best_eval is not None and best_eval.all_passed)
        reason = (
            f"Verified on attempt {best_attempt_idx} (checkpoint {best_ckpt_id})"
            if all_passed
            else f"Exhausted {len(attempts)} attempt(s); kept best candidate from attempt {best_attempt_idx} ({best_ckpt_id})"
        )
        return ClosedLoopOutcome(
            ok=(best_handle is not None),
            all_hard_gates_passed=all_passed,
            winning_attempt=best_attempt_idx,
            winning_checkpoint_id=best_ckpt_id,
            winning_asset_path=winning_glb_path,
            winning_asset_sha256=winning_glb_sha,
            winning_audit=best_audit,
            winning_visual_audit=best_visual,
            winning_gates=best_eval.to_dict() if best_eval is not None else {},
            proposal_state="proposing",
            rolled_back_attempts=rolled_back_attempts,
            total_attempts=len(attempts),
            attempts=[asdict(a) for a in attempts],
            plan=plan.to_public_dict(),
            reason=reason,
        )
