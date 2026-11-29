"""Atlas Forge (Built on Blender) — Standalone CPU-importable wrapper over scripts/startup/atlas_omni/.

Allows running unit tests, pack builders, and compliance checks outside Blender without duplicating
the built-in startup modules.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_OMNI_DIR = _REPO_ROOT / "scripts/startup/atlas_omni"
if str(_OMNI_DIR) not in __path__:
    __path__.append(str(_OMNI_DIR))

from .bones_first import (
    GODOT_HUMANOID_BONES,
    OmniAnimationSpec,
    audit_multi_pose_deformation,
    audit_rig_alignment,
    bind_mesh_to_armature,
    build_canonical_armature,
    build_omni_action,
    build_pose_guide_mannequin,
    canonical_humanoid_bone_specs,
    compile_omni_animation_prompt,
    export_posed_bake_for_dragonfruit,
    export_rigged_glb_for_godot,
    inspect_glb_rig_and_animations,
    snap_joints_to_centroids,
)
from .cross_app_bridges import deliver_to_dragonfruit_handoff, deliver_to_godot_bridge
from .free_camera import (
    FreeCameraPrefs,
    MESHMIXER_BINDING_SPECS,
    active_meshmixer_keymap_snapshot,
    apply_free_camera_state,
    bootstrap_free_camera_from_prefs,
    compute_level_horizon_quaternion,
    install_meshmixer_keymaps,
    level_view3d_horizon,
    load_free_camera_prefs,
    quat_rotate_vec,
    remove_meshmixer_keymaps,
    resolve_navigation_prefs_path,
    save_free_camera_prefs,
)
from .geometry_audit import audit_bmesh_object, compute_turntable_poses, repair_bmesh_object, score_geometry_audit
from .ipc_client import AtlasIngineClient, IngineHealth, SculptAlphaResult, TrellisResult
from .omni_brush import (
    OmniBrushCandidate,
    OmniBrushForkProposal,
    OmniBrushProgram,
    PromptAmbiguityAssessment,
    SurgeryResult,
    apply_fork_candidate_to_patch,
    apply_fork_selection,
    apply_sculpt_alpha_rake_stroke,
    apply_sculpt_alpha_stamp,
    apply_wall_guarded_sculpt_stroke,
    assess_brush_prompt_confidence,
    bind_sculpt_alpha_to_blender_brush,
    brush_hollow_and_drain,
    brush_inspector_auto_repair,
    brush_keyed_cut_and_peg,
    brush_kitbash_stamp_weld,
    brush_local_masked_trellis_weld,
    brush_support_scar_heal,
    compile_omni_brush_candidates,
    compile_omni_brush_prompt,
    compute_mesh_diagnostics,
    synthesize_or_convert_sculpt_alpha,
)
from .pro_packs import (
    AtlasProPackRegistry,
    PackVerificationResult,
    build_pack_archive,
    compute_bundle_sha256,
    sign_bundle_hmac,
    verify_bundle_hmac,
    verify_pack_archive,
    verify_pack_directory,
)
from .sculpt_alpha import (
    ProcessedSculptAlpha,
    decode_png_luminance,
    delight_photo_highpass,
    encode_png_gray16,
    postprocess_sculpt_alpha,
    synthesize_procedural_alpha_heightfield,
)
from .trellis_slot import (
    AtlasTrellisSlot,
    BlenderMeshAdapter,
    ClosedLoopOutcome,
    HardGateEvaluation,
    TrellisBuildPlan,
    TrellisCandidateHypothesis,
    TrellisForkProposal,
    evaluate_hard_gates,
    plan_trellis_candidates,
)
from .verified_ledger import AtlasVerifiedLedger, ProposalOutcome

__all__ = [
    "AtlasIngineClient",
    "AtlasTrellisSlot",
    "AtlasVerifiedLedger",
    "BlenderMeshAdapter",
    "ClosedLoopOutcome",
    "HardGateEvaluation",
    "IngineHealth",
    "OmniBrushProgram",
    "ProposalOutcome",
    "SurgeryResult",
    "TrellisBuildPlan",
    "TrellisResult",
    "apply_wall_guarded_sculpt_stroke",
    "audit_bmesh_object",
    "brush_hollow_and_drain",
    "brush_inspector_auto_repair",
    "brush_keyed_cut_and_peg",
    "brush_kitbash_stamp_weld",
    "brush_local_masked_trellis_weld",
    "brush_support_scar_heal",
    "compile_omni_brush_prompt",
    "compute_mesh_diagnostics",
    "compute_turntable_poses",
    "deliver_to_dragonfruit_handoff",
    "deliver_to_godot_bridge",
    "evaluate_hard_gates",
    "load_atlas_ui_tokens",
    "repair_bmesh_object",
    "score_geometry_audit",
]

DEFAULT_SCHEMA_PATH = _OMNI_DIR / "data" / "atlas_ui_schema.json"


def load_atlas_ui_tokens(
    *,
    ui_root: str | Path | None = None,
    user_override: str | Path | None = None,
    project_override: str | Path | None = None,
    surface: str = "blender",
) -> tuple[dict[str, Any], list[str]]:
    """Resolve shared atlas-creative-ui/v1.1 tokens from bundled atlas_tokens + schema."""
    from . import atlas_tokens

    env_root = ui_root or os.environ.get("ATLAS_UI_ROOT")
    schema_path = DEFAULT_SCHEMA_PATH
    if env_root:
        cand = Path(env_root) / "atlas_ui_schema.json"
        if cand.is_file():
            schema_path = cand
    atlas_tokens.SCHEMA = str(schema_path)

    u_path = str(user_override) if user_override and Path(user_override).is_file() else None
    p_path = str(project_override) if project_override and Path(project_override).is_file() else None
    return atlas_tokens.resolve(user=u_path, project=p_path, surface=surface)


def export_blender_object_to_godot(
    obj: Any,
    out_dir: str | Path,
    *,
    checkpoint_id: str | None = None,
    provenance: dict[str, Any] | None = None,
    discovery_path: str | Path | None = None,
    try_http_push: bool = True,
):
    """Export a single Blender mesh object to atomic .glb + atlas-asset-bridge/v1 manifest."""
    import bpy
    import uuid

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    asset_id = str(obj.get("atlas_asset_id") or uuid.uuid4())
    revision = int(obj.get("atlas_export_revision", 0)) + 1
    obj["atlas_asset_id"] = asset_id
    obj["atlas_export_revision"] = revision

    audit = audit_bmesh_object(obj)
    safe_stem = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in obj.name).strip("_") or "asset"
    glb_final = out / f"{safe_stem}.glb"
    glb_tmp = out / f"{safe_stem}.glb.tmp"

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    # glTF 2.0 exporter outputs +Y up, -Z forward, meters by default (export_yup=True)
    bpy.ops.export_scene.gltf(
        filepath=str(glb_tmp),
        export_format="GLB",
        use_selection=True,
        export_apply=True,
        export_yup=True,
    )
    # Blender's glTF exporter appends .glb if filepath doesn't end in .glb; normalize atomically
    actual_tmp = glb_tmp if glb_tmp.is_file() else Path(f"{glb_tmp}.glb")
    os.replace(actual_tmp, glb_final)

    mesh_verification = {
        "manifold": audit["manifold"],
        "watertight": audit["watertight"],
        "triangle_count": audit["triangle_count"],
        "vertex_count": audit["vertex_count"],
        "material_count": len(obj.data.materials),
        "bounds_m": audit["bounds_m"],
        "non_manifold_edges": audit["non_manifold_edges"],
        "island_count": audit["floating_island_count"],
        "min_wall_mm": audit["min_wall_mm"],
    }
    return deliver_to_godot_bridge(
        glb_path=glb_final,
        asset_name=obj.name,
        atlas_asset_id=asset_id,
        revision=revision,
        source_blend_path=bpy.data.filepath or None,
        blender_ledger_checkpoint_id=checkpoint_id,
        mesh_verification=mesh_verification,
        provenance=provenance,
        outbox_dir=out,
        discovery_path=discovery_path,
        try_http_push=try_http_push,
    )


def export_blender_object_to_dragonfruit(
    obj: Any,
    out_dir: str | Path,
    *,
    checkpoint_id: str,
    hero_face_indices: list[int] | None = None,
    verified_ledger_chain_hash: str | None = None,
    allow_non_manifold: bool = False,
    discovery_path: str | Path | None = None,
    try_http_push: bool = True,
):
    """Export a Blender mesh object to mm Z-up binary STL + atlas-mesh-handoff/v1 manifest."""
    import bpy
    import uuid

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    asset_id = str(obj.get("atlas_asset_id") or uuid.uuid4())
    revision = int(obj.get("atlas_dragonfruit_revision", 0)) + 1
    obj["atlas_asset_id"] = asset_id
    obj["atlas_dragonfruit_revision"] = revision

    audit = audit_bmesh_object(obj)
    if not audit["manifold"] and not allow_non_manifold:
        return deliver_to_dragonfruit_handoff(
            mesh_path=out / "blocked.stl",
            fmt="stl",
            checkpoint_id=checkpoint_id,
            name=obj.name,
            scale_mm=max(audit["bounds_mm"]) if audit["bounds_mm"] else 1.0,
            audit_report=audit,
            allow_non_manifold=False,
        )

    safe_stem = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in obj.name).strip("_") or "mesh"
    stl_final = out / f"{safe_stem}.stl"
    stl_tmp = out / f"{safe_stem}.tmp.stl"

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

    # Export in millimeters (1 Blender meter = 1000 mm), native Z-up
    if hasattr(bpy.ops.wm, "stl_export"):
        bpy.ops.wm.stl_export(
            filepath=str(stl_tmp),
            export_selected_objects=True,
            global_scale=1000.0,
            apply_modifiers=True,
            ascii_format=False,
        )
    else:
        bpy.ops.export_mesh.stl(
            filepath=str(stl_tmp),
            use_selection=True,
            global_scale=1000.0,
            use_mesh_modifiers=True,
            ascii=False,
        )
    os.replace(stl_tmp, stl_final)

    hero_mask = None
    if hero_face_indices is not None:
        hero_mask = {
            "schema": "atlas-hero-mask/v1",
            "object_name": obj.name,
            "groups": [{"label": "hero_surface", "triangle_indices": list(hero_face_indices)}],
        }

    scale_mm = round(max(audit["bounds_mm"]) if audit["bounds_mm"] else 1.0, 3)
    return deliver_to_dragonfruit_handoff(
        mesh_path=stl_final,
        fmt="stl",
        checkpoint_id=checkpoint_id,
        name=obj.name,
        scale_mm=scale_mm,
        audit_report=audit,
        hero_mask=hero_mask,
        atlas_asset_id=asset_id,
        revision=revision,
        source_blend_path=bpy.data.filepath or None,
        verified_ledger_chain_hash=verified_ledger_chain_hash,
        allow_non_manifold=allow_non_manifold,
        handoff_dir=out,
        discovery_path=discovery_path,
        try_http_push=try_http_push,
    )
