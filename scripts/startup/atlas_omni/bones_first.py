# SPDX-License-Identifier: GPL-3.0-or-later
"""Bones-First Rig-Conditioned TRELLIS + Omni Animation Workbench inside Atlas Forge (Built on Blender).

Inverts AI 3D rigging to BONES-FIRST so characters have clean skeletons from frame 1:
1. Canonical A-pose / T-pose Armature templates using exact Godot 4 SkeletonProfileHumanoid bone
   names (22 canonical bones) plus optional quadruped & winged extensions, paired with a clean
   watertight A-pose mannequin/silhouette guide mesh.
2. Rig-Alignment Gates for TRELLIS.2-4B generation: bone-in-volume containment check + limb
   separation (zero fused armpits / legs) verification via BVHTree.
3. Auto-Skinning: fine-snap bone joints to local limb cross-section centroids -> Blender
   ARMATURE_AUTO heat weights -> deterministic capsule/inverse-distance fallback for any missed
   vertices -> 4-bone influence normalization -> 100% skinned-vertex audit.
4. Omni Animation Compiler & Multi-Pose Deformation QA: natural-language prompt -> Blender 5.2
   Action keyframes (idle, walk, run, jump, slash, wave + procedural secondary motion + BVH hook),
   verified across rest, 90-deg elbow bend, 75-deg knee bend, and animation midpoint (zero explosion).
5. Dual Export:
   - Godot by Atlas: glTF 2.0 .glb with SkeletonProfileHumanoid Armature + Skin + Animations
     (with direct GLB JSON chunk verification of joint/skin/animation counts).
   - DragonFruit by Atlas: Pose-and-Bake watertight manifold STL from any dynamic frame.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import struct
from typing import Any

from .cross_app_bridges import deliver_to_dragonfruit_handoff, deliver_to_godot_bridge, sha256_file
from .geometry_audit import audit_bmesh_object, repair_bmesh_object
from .verified_ledger import AtlasVerifiedLedger


# Exact Godot 4 SkeletonProfileHumanoid canonical bone names (22 bones)
GODOT_HUMANOID_BONES: tuple[str, ...] = (
    "Hips",
    "Spine",
    "Chest",
    "UpperChest",
    "Neck",
    "Head",
    "LeftShoulder",
    "LeftUpperArm",
    "LeftLowerArm",
    "LeftHand",
    "RightShoulder",
    "RightUpperArm",
    "RightLowerArm",
    "RightHand",
    "LeftUpperLeg",
    "LeftLowerLeg",
    "LeftFoot",
    "LeftToes",
    "RightUpperLeg",
    "RightLowerLeg",
    "RightFoot",
    "RightToes",
)

WING_EXTENSION_BONES: tuple[str, ...] = (
    "LeftWingRoot",
    "LeftWingMid",
    "LeftWingTip",
    "RightWingRoot",
    "RightWingMid",
    "RightWingTip",
)

QUADRUPED_TAIL_BONES: tuple[str, ...] = ("TailBase", "TailMid", "TailTip")


@dataclass(frozen=True)
class BoneSpec:
    name: str
    parent: str | None
    head: tuple[float, float, float]  # normalized to 1.0m total height, Blender Z-up, facing -Y
    tail: tuple[float, float, float]
    capsule_radius: float  # normalized mannequin limb radius


def canonical_humanoid_bone_specs(
    *,
    pose: str = "A-pose",
    height_m: float = 1.70,
    winged: bool = False,
    quadruped_tail: bool = False,
) -> list[BoneSpec]:
    """Return exact Godot SkeletonProfileHumanoid bone specs scaled to height_m (Z-up, facing -Y)."""
    s = float(height_m)
    a_drop = 0.095 if pose.lower().startswith("a") else 0.0  # -35 deg downward arm angle in A-pose

    # Normalized 1.0m coordinate layout: feet at z=0.0, hips at z=0.52, shoulders at z=0.81, head top at z=1.0
    raw: list[tuple[str, str | None, tuple[float, float, float], tuple[float, float, float], float]] = [
        ("Hips", None, (0.0, 0.0, 0.50), (0.0, 0.0, 0.58), 0.095),
        ("Spine", "Hips", (0.0, 0.0, 0.58), (0.0, 0.0, 0.67), 0.088),
        ("Chest", "Spine", (0.0, 0.0, 0.67), (0.0, 0.0, 0.75), 0.098),
        ("UpperChest", "Chest", (0.0, 0.0, 0.75), (0.0, 0.0, 0.82), 0.092),
        ("Neck", "UpperChest", (0.0, 0.0, 0.82), (0.0, 0.0, 0.87), 0.042),
        ("Head", "Neck", (0.0, 0.0, 0.87), (0.0, 0.0, 0.99), 0.068),
        # Left arm (+X in Blender facing -Y)
        ("LeftShoulder", "UpperChest", (0.04, 0.0, 0.80), (0.11, 0.0, 0.80), 0.044),
        ("LeftUpperArm", "LeftShoulder", (0.11, 0.0, 0.80), (0.24, 0.0, 0.80 - a_drop), 0.040),
        ("LeftLowerArm", "LeftUpperArm", (0.24, 0.0, 0.80 - a_drop), (0.36, 0.0, 0.80 - 2.0 * a_drop), 0.034),
        ("LeftHand", "LeftLowerArm", (0.36, 0.0, 0.80 - 2.0 * a_drop), (0.42, 0.0, 0.80 - 2.4 * a_drop), 0.028),
        # Right arm (-X)
        ("RightShoulder", "UpperChest", (-0.04, 0.0, 0.80), (-0.11, 0.0, 0.80), 0.044),
        ("RightUpperArm", "RightShoulder", (-0.11, 0.0, 0.80), (-0.24, 0.0, 0.80 - a_drop), 0.040),
        ("RightLowerArm", "RightUpperArm", (-0.24, 0.0, 0.80 - a_drop), (-0.36, 0.0, 0.80 - 2.0 * a_drop), 0.034),
        ("RightHand", "RightLowerArm", (-0.36, 0.0, 0.80 - 2.0 * a_drop), (-0.42, 0.0, 0.80 - 2.4 * a_drop), 0.028),
        # Left leg (+X, clear medial leg separation >= 0.14*s)
        ("LeftUpperLeg", "Hips", (0.085, 0.0, 0.50), (0.095, 0.0, 0.27), 0.056),
        ("LeftLowerLeg", "LeftUpperLeg", (0.095, 0.0, 0.27), (0.095, 0.0, 0.06), 0.042),
        ("LeftFoot", "LeftLowerLeg", (0.095, 0.0, 0.06), (0.095, -0.075, 0.02), 0.034),
        ("LeftToes", "LeftFoot", (0.095, -0.075, 0.02), (0.095, -0.12, 0.02), 0.024),
        # Right leg (-X)
        ("RightUpperLeg", "Hips", (-0.085, 0.0, 0.50), (-0.095, 0.0, 0.27), 0.056),
        ("RightLowerLeg", "RightUpperLeg", (-0.095, 0.0, 0.27), (-0.095, 0.0, 0.06), 0.042),
        ("RightFoot", "RightLowerLeg", (-0.095, 0.0, 0.06), (-0.095, -0.075, 0.02), 0.034),
        ("RightToes", "RightFoot", (-0.095, -0.075, 0.02), (-0.095, -0.12, 0.02), 0.024),
    ]
    if winged:
        raw.extend(
            [
                ("LeftWingRoot", "UpperChest", (0.05, 0.06, 0.77), (0.22, 0.16, 0.86), 0.026),
                ("LeftWingMid", "LeftWingRoot", (0.22, 0.16, 0.86), (0.44, 0.22, 0.94), 0.022),
                ("LeftWingTip", "LeftWingMid", (0.44, 0.22, 0.94), (0.62, 0.20, 0.80), 0.016),
                ("RightWingRoot", "UpperChest", (-0.05, 0.06, 0.77), (-0.22, 0.16, 0.86), 0.026),
                ("RightWingMid", "RightWingRoot", (-0.22, 0.16, 0.86), (-0.44, 0.22, 0.94), 0.022),
                ("RightWingTip", "RightWingMid", (-0.44, 0.22, 0.94), (-0.62, 0.20, 0.80), 0.016),
            ]
        )
    if quadruped_tail:
        raw.extend(
            [
                ("TailBase", "Hips", (0.0, 0.07, 0.50), (0.0, 0.18, 0.45), 0.028),
                ("TailMid", "TailBase", (0.0, 0.18, 0.45), (0.0, 0.29, 0.38), 0.022),
                ("TailTip", "TailMid", (0.0, 0.29, 0.38), (0.0, 0.38, 0.33), 0.015),
            ]
        )

    return [
        BoneSpec(
            name=n,
            parent=p,
            head=(h[0] * s, h[1] * s, h[2] * s),
            tail=(t[0] * s, t[1] * s, t[2] * s),
            capsule_radius=r * s,
        )
        for n, p, h, t, r in raw
    ]


# ---------------------------------------------------------------------------
# 1. BONES FIRST: Build Armature + Clean A-Pose Mannequin Guide in Blender
# ---------------------------------------------------------------------------

def build_canonical_armature(
    name: str = "AtlasHumanoidRig",
    *,
    pose: str = "A-pose",
    height_m: float = 1.70,
    winged: bool = False,
    quadruped_tail: bool = False,
) -> tuple[Any, list[BoneSpec]]:
    """Create a Godot SkeletonProfileHumanoid-compatible Armature in Blender FIRST."""
    import bpy
    from mathutils import Vector

    specs = canonical_humanoid_bone_specs(pose=pose, height_m=height_m, winged=winged, quadruped_tail=quadruped_tail)
    arm_data = bpy.data.armatures.new(f"{name}Data")
    arm_obj = bpy.data.objects.new(name, arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)

    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        ebones: dict[str, Any] = {}
        for sp in specs:
            eb = arm_data.edit_bones.new(sp.name)
            eb.head = Vector(sp.head)
            eb.tail = Vector(sp.tail)
            if sp.parent and sp.parent in ebones:
                eb.parent = ebones[sp.parent]
                # Connect sequential chain links when head meets parent tail
                eb.use_connect = (eb.head - ebones[sp.parent].tail).length < 1e-4
            ebones[sp.name] = eb
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")

    arm_obj["atlas_rig_profile"] = "SkeletonProfileHumanoid"
    arm_obj["atlas_rig_pose"] = pose
    arm_obj["atlas_rig_height_m"] = float(height_m)
    return arm_obj, specs


def build_pose_guide_mannequin(
    specs: list[BoneSpec],
    *,
    name: str = "AtlasPoseGuideMannequin",
) -> Any:
    """Build a single watertight manifold A-pose character mesh cleanly aligned to the Armature."""
    import bmesh
    import bpy
    from mathutils import Matrix, Vector

    # Build overlapping sculpted bone capsules unioned via exact Manifold boolean into one watertight body
    created_parts: list[Any] = []
    for idx, sp in enumerate(specs):
        h_v = Vector(sp.head)
        t_v = Vector(sp.tail)
        axis = t_v - h_v
        seg_len = max(axis.length, 0.005)
        mid = (h_v + t_v) * 0.5
        rot_q = Vector((0.0, 0.0, 1.0)).rotation_difference(axis.normalized())
        r = sp.capsule_radius

        bm = bmesh.new()
        if sp.name == "Head":
            bmesh.ops.create_icosphere(bm, subdivisions=2, radius=r * 1.15, matrix=Matrix.Translation(mid))
        else:
            # Slightly extend length by 0.6*r at each end so adjacent joints overlap solidly for Manifold union
            bmesh.ops.create_cone(
                bm,
                cap_ends=True,
                cap_tris=False,
                segments=16,
                radius1=r * 1.02,
                radius2=r * 0.88,
                depth=seg_len + r * 0.9,
                matrix=Matrix.Translation(mid) @ rot_q.to_matrix().to_4x4(),
            )
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        m = bpy.data.meshes.new(f"{name}_part_{idx}")
        bm.to_mesh(m)
        bm.free()
        o = bpy.data.objects.new(f"{name}_part_{idx}", m)
        bpy.context.scene.collection.objects.link(o)
        created_parts.append(o)

    bpy.ops.object.select_all(action="DESELECT")
    for part in created_parts:
        part.select_set(True)
    base = created_parts[0]
    bpy.context.view_layer.objects.active = base
    if len(created_parts) > 1:
        bpy.ops.object.join()
    base = bpy.context.view_layer.objects.active
    base.name = name

    # Fuse overlapping bone capsules into a single 100% manifold, watertight, uniform-topology
    # organic A-pose mannequin via Voxel Remesh (ideal quad loops for ARMATURE_AUTO joint bending).
    max_z = max(max(sp.head[2], sp.tail[2]) for sp in specs)
    min_z = min(min(sp.head[2], sp.tail[2]) for sp in specs)
    height_m = max(max_z - min_z, 0.05)
    mod = base.modifiers.new(name="AtlasMannequinVoxelRemesh", type="REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = max(0.0008, height_m / 78.0)
    mod.use_smooth_shade = True
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.modifier_apply(modifier=mod.name)
    _prune_disconnected_micro_shells(base)
    return base


def _prune_disconnected_micro_shells(mesh_obj: Any) -> int:
    """Keep only the largest connected shell after Voxel Remesh (removes interior micro-cavities)."""
    from collections import deque
    import bmesh

    bm = bmesh.new()
    try:
        bm.from_mesh(mesh_obj.data)
        bm.faces.ensure_lookup_table()
        if not bm.faces:
            return 0
        visited = [False] * len(bm.faces)
        components: list[list[Any]] = []
        for idx, face in enumerate(bm.faces):
            if visited[idx]:
                continue
            q = deque([face])
            visited[idx] = True
            comp: list[Any] = []
            while q:
                f = q.popleft()
                comp.append(f)
                for e in f.edges:
                    for nf in e.link_faces:
                        if not visited[nf.index]:
                            visited[nf.index] = True
                            q.append(nf)
            components.append(comp)
        if len(components) <= 1:
            return 0
        components.sort(key=len, reverse=True)
        keep_faces = set(components[0])
        drop_faces = [f for f in bm.faces if f not in keep_faces]
        bmesh.ops.delete(bm, geom=drop_faces, context="FACES")
        loose_verts = [v for v in bm.verts if not v.link_faces]
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.to_mesh(mesh_obj.data)
        mesh_obj.data.update()
        return len(components) - 1
    finally:
        bm.free()


# ---------------------------------------------------------------------------
# 2. RIG-ALIGNMENT GATES (bone-in-volume containment + limb separation)
# ---------------------------------------------------------------------------

def _point_inside_bvh(bvh: Any, pt: Any) -> bool:
    """Odd-even ray-cast parity test (3-direction majority vote for robustness)."""
    from mathutils import Vector

    dirs = (Vector((1.0, 0.137, 0.091)).normalized(), Vector((0.083, 1.0, 0.193)).normalized(), Vector((0.111, 0.071, 1.0)).normalized())
    inside_votes = 0
    for d in dirs:
        hits = 0
        origin = pt.copy()
        for _ in range(16):
            loc, _norm, _idx, _dist = bvh.ray_cast(origin, d)
            if loc is None:
                break
            hits += 1
            origin = loc + d * 1e-4
        if hits % 2 == 1:
            inside_votes += 1
    return inside_votes >= 2


def audit_rig_alignment(mesh_obj: Any, armature_obj: Any, *, min_containment_ratio: float = 0.85) -> dict[str, Any]:
    """Rig-Alignment Gates: bone-in-volume containment + limb separation (zero fused arms/legs)."""
    import bmesh
    import bpy
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = mesh_obj.evaluated_get(depsgraph)
    tmp_mesh = eval_obj.to_mesh()
    bm = bmesh.new()
    try:
        bm.from_mesh(tmp_mesh)
        bm.transform(eval_obj.matrix_world)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bvh = BVHTree.FromBMesh(bm)

        arm_m = armature_obj.matrix_world
        bones = list(armature_obj.data.bones)
        contained = 0
        outside_bones: list[str] = []
        bone_midpoints: dict[str, Vector] = {}
        for b in bones:
            h_w = arm_m @ b.head_local
            t_w = arm_m @ b.tail_local
            mid_w = (h_w + t_w) * 0.5
            bone_midpoints[b.name] = mid_w
            if _point_inside_bvh(bvh, mid_w):
                contained += 1
            else:
                outside_bones.append(b.name)

        containment_ratio = contained / max(1, len(bones))

        # Limb separation check: sample air-gap checkpoints between arms & torso AND between legs
        def _has_air_gap(p_a: Vector | None, p_b: Vector | None) -> bool:
            if p_a is None or p_b is None:
                return True
            for frac in (0.40, 0.50, 0.60):
                probe = p_a.lerp(p_b, frac)
                if not _point_inside_bvh(bvh, probe):
                    return True
            return False

        left_arm_free = _has_air_gap(bone_midpoints.get("Chest"), bone_midpoints.get("LeftLowerArm"))
        right_arm_free = _has_air_gap(bone_midpoints.get("Chest"), bone_midpoints.get("RightLowerArm"))
        legs_free = _has_air_gap(bone_midpoints.get("LeftLowerLeg"), bone_midpoints.get("RightLowerLeg"))
        limbs_separated = bool(left_arm_free and right_arm_free and legs_free)

        passed = (containment_ratio >= min_containment_ratio) and limbs_separated
        return {
            "passed": passed,
            "bone_count": len(bones),
            "contained_bones": contained,
            "containment_ratio": round(containment_ratio, 4),
            "outside_bones": outside_bones,
            "left_arm_separated": left_arm_free,
            "right_arm_separated": right_arm_free,
            "legs_separated": legs_free,
            "limbs_separated": limbs_separated,
        }
    finally:
        bm.free()
        eval_obj.to_mesh_clear()


# ---------------------------------------------------------------------------
# 3. AUTO-SKINNING (Centroid Joint Snap + ARMATURE_AUTO + Fallback + 100% Audit)
# ---------------------------------------------------------------------------

def _point_to_segment_distance(pt: Any, a: Any, b: Any) -> float:
    ab = b - a
    ab_len2 = ab.length_squared
    if ab_len2 < 1e-12:
        return (pt - a).length
    t = max(0.0, min(1.0, (pt - a).dot(ab) / ab_len2))
    proj = a + ab * t
    return (pt - proj).length


def snap_joints_to_centroids(mesh_obj: Any, armature_obj: Any, *, max_shift_m: float = 0.025) -> dict[str, Any]:
    """Fine-snap interior limb joints toward local mesh cross-section vertex centroids."""
    import bpy
    from mathutils import Vector

    verts_w = [mesh_obj.matrix_world @ v.co for v in mesh_obj.data.vertices]
    if not verts_w:
        return {"snapped_joints": 0}

    arm_inv = armature_obj.matrix_world.inverted()
    bpy.ops.object.select_all(action="DESELECT")
    armature_obj.select_set(True)
    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.object.mode_set(mode="EDIT")
    snapped = 0
    try:
        for eb in armature_obj.data.edit_bones:
            if eb.name in ("Hips", "LeftToes", "RightToes", "Head"):
                continue
            head_w = armature_obj.matrix_world @ eb.head
            search_r = max(0.03, eb.length * 0.45)
            near = [vw for vw in verts_w if (vw - head_w).length <= search_r]
            if len(near) >= 4:
                centroid = sum(near, Vector((0.0, 0.0, 0.0))) / len(near)
                delta = centroid - head_w
                # Limit snap shift cleanly so skeleton symmetry/hierarchy never breaks
                if delta.length > max_shift_m:
                    delta = delta.normalized() * max_shift_m
                eb.head = arm_inv @ (head_w + delta * 0.35)
                snapped += 1
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    return {"snapped_joints": snapped}


def bind_mesh_to_armature(
    mesh_obj: Any,
    armature_obj: Any,
    *,
    max_influences: int = 4,
) -> dict[str, Any]:
    """Bind mesh to Armature via ARMATURE_AUTO heat weights + capsule fallback + 100% weight audit."""
    import bpy

    # Clear any stale armature modifiers/vertex groups
    for mod in list(mesh_obj.modifiers):
        if mod.type == "ARMATURE":
            mesh_obj.modifiers.remove(mod)
    mesh_obj.vertex_groups.clear()

    bpy.ops.object.select_all(action="DESELECT")
    mesh_obj.select_set(True)
    armature_obj.select_set(True)
    bpy.context.view_layer.objects.active = armature_obj
    auto_ok = True
    try:
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
    except Exception:
        auto_ok = False
        bpy.ops.object.parent_set(type="ARMATURE_NAME")

    # Ensure vertex groups exist for all bones
    arm_m = armature_obj.matrix_world
    bone_segs = [
        (b.name, arm_m @ b.head_local, arm_m @ b.tail_local) for b in armature_obj.data.bones
    ]
    vgroups = {vg.name: vg for vg in mesh_obj.vertex_groups}
    for bname, _h, _t in bone_segs:
        if bname not in vgroups:
            vgroups[bname] = mesh_obj.vertex_groups.new(name=bname)

    # Audit & repair any unweighted vertices via smooth inverse-distance capsule fallback
    fallback_assigned = 0
    total_verts = len(mesh_obj.data.vertices)
    mw = mesh_obj.matrix_world
    for v in mesh_obj.data.vertices:
        existing = [(g.group, g.weight) for g in v.groups if g.weight > 1e-6]
        if not existing:
            vw = mw @ v.co
            dists = sorted(
                ((_point_to_segment_distance(vw, h, t), bname) for bname, h, t in bone_segs),
                key=lambda item: item[0],
            )[:max_influences]
            inv_w = [(bname, 1.0 / ((d + 1e-4) ** 2)) for d, bname in dists]
            w_sum = sum(w for _, w in inv_w)
            for bname, w in inv_w:
                vgroups[bname].add([v.index], w / w_sum, "REPLACE")
            fallback_assigned += 1
        else:
            # Limit to max_influences (glTF 2.0 standard = 4) and normalize sum == 1.0
            existing.sort(key=lambda item: item[1], reverse=True)
            keep = existing[:max_influences]
            drop = existing[max_influences:]
            for gid, _w in drop:
                mesh_obj.vertex_groups[gid].remove([v.index])
            w_sum = sum(w for _, w in keep)
            if w_sum > 1e-9:
                for gid, w in keep:
                    mesh_obj.vertex_groups[gid].add([v.index], w / w_sum, "REPLACE")

    # Final 100% skinned-vertex audit
    unweighted = 0
    max_norm_err = 0.0
    for v in mesh_obj.data.vertices:
        ws = [g.weight for g in v.groups if g.weight > 1e-6]
        if not ws:
            unweighted += 1
        else:
            max_norm_err = max(max_norm_err, abs(sum(ws) - 1.0))

    return {
        "armature_auto_succeeded": auto_ok,
        "total_vertices": total_verts,
        "fallback_weighted_vertices": fallback_assigned,
        "unweighted_vertex_count": unweighted,
        "skinned_pct": round(100.0 * (total_verts - unweighted) / max(1, total_verts), 3),
        "max_weight_sum_error": round(max_norm_err, 6),
        "bone_count": len(bone_segs),
    }


# ---------------------------------------------------------------------------
# 4. OMNI ANIMATION COMPILER + MULTI-POSE DEFORMATION QA
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OmniAnimationSpec:
    clip_name: str  # idle | walk | run | jump | slash | wave
    raw_prompt: str
    fps: int = 24
    frame_start: int = 1
    frame_end: int = 48
    loop: bool = True
    intensity: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compile_omni_animation_prompt(prompt: str) -> OmniAnimationSpec:
    """Compile natural-language animation prompt into a structured OmniAnimationSpec."""
    low = prompt.strip().lower()
    clip = "idle"
    for cand in ("walk", "run", "jump", "slash", "wave", "idle"):
        if cand in low or (cand == "slash" and any(w in low for w in ("sword", "swing", "attack", "strike"))):
            clip = cand
            break
    intensity = 1.0
    if any(w in low for w in ("subtle", "gentle", "calm", "soft")):
        intensity = 0.65
    elif any(w in low for w in ("heroic", "heavy", "intense", "fast", "sprint", "power")):
        intensity = 1.35
    frames = 48 if clip in ("idle", "walk", "wave") else 32
    loop = clip in ("idle", "walk", "run", "wave")
    return OmniAnimationSpec(
        clip_name=clip,
        raw_prompt=prompt.strip(),
        fps=24,
        frame_start=1,
        frame_end=frames,
        loop=loop,
        intensity=intensity,
    )


def build_omni_action(armature_obj: Any, spec: OmniAnimationSpec) -> dict[str, Any]:
    """Synthesize a real Blender Action with bone keyframes & procedural secondary motion."""
    import bpy

    bpy.context.scene.render.fps = spec.fps
    bpy.context.scene.frame_start = spec.frame_start
    bpy.context.scene.frame_end = spec.frame_end

    if armature_obj.animation_data is None:
        armature_obj.animation_data_create()
    action = bpy.data.actions.new(name=f"Atlas_{spec.clip_name}")
    armature_obj.animation_data.action = action

    pbones = armature_obj.pose.bones
    for pb in pbones:
        pb.rotation_mode = "XYZ"
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.location = (0.0, 0.0, 0.0)

    k = spec.intensity
    f0, f1 = spec.frame_start, spec.frame_end
    f_q1 = f0 + (f1 - f0) // 4
    f_mid = f0 + (f1 - f0) // 2
    f_q3 = f0 + (3 * (f1 - f0)) // 4
    keyframes_written = 0

    def _key(bone_name: str, frame: int, rot_deg: tuple[float, float, float] = (0.0, 0.0, 0.0), loc: tuple[float, float, float] | None = None) -> None:
        nonlocal keyframes_written
        pb = pbones.get(bone_name)
        if pb is None:
            return
        pb.rotation_euler = tuple(math.radians(a) for a in rot_deg)
        pb.keyframe_insert(data_path="rotation_euler", frame=frame)
        keyframes_written += 1
        if loc is not None:
            pb.location = loc
            pb.keyframe_insert(data_path="location", frame=frame)
            keyframes_written += 1

    if spec.clip_name == "walk":
        for f, sgn, bob in ((f0, 1.0, 0.0), (f_q1, 0.0, 0.03 * k), (f_mid, -1.0, 0.0), (f_q3, 0.0, 0.03 * k), (f1, 1.0, 0.0)):
            _key("Hips", f, (0.0, 0.0, 6.0 * sgn * k), (0.0, 0.0, bob))
            _key("Chest", f, (2.0 * k, 0.0, -7.0 * sgn * k))
            _key("LeftUpperLeg", f, (24.0 * sgn * k, 0.0, 0.0))
            _key("LeftLowerLeg", f, (-28.0 * max(0.0, -sgn) * k, 0.0, 0.0))
            _key("RightUpperLeg", f, (-24.0 * sgn * k, 0.0, 0.0))
            _key("RightLowerLeg", f, (-28.0 * max(0.0, sgn) * k, 0.0, 0.0))
            _key("LeftUpperArm", f, (-20.0 * sgn * k, 0.0, 0.0))
            _key("RightUpperArm", f, (20.0 * sgn * k, 0.0, 0.0))
    elif spec.clip_name == "slash":
        # Dynamic hero wind-up -> strike -> follow-through -> recovery
        _key("Hips", f0, (0.0, 0.0, 0.0))
        _key("Chest", f0, (0.0, 0.0, 0.0))
        _key("RightUpperArm", f0, (0.0, 0.0, 0.0))
        _key("RightLowerArm", f0, (0.0, 0.0, 0.0))

        _key("Hips", f_q1, (0.0, 0.0, -18.0 * k))
        _key("Chest", f_q1, (-10.0 * k, 0.0, -24.0 * k))
        _key("RightUpperArm", f_q1, (-45.0 * k, 0.0, -50.0 * k))
        _key("RightLowerArm", f_q1, (0.0, 0.0, -55.0 * k))

        _key("Hips", f_mid, (0.0, 0.0, 22.0 * k))
        _key("Chest", f_mid, (14.0 * k, 0.0, 32.0 * k))
        _key("RightUpperArm", f_mid, (55.0 * k, 0.0, 42.0 * k))
        _key("RightLowerArm", f_mid, (0.0, 0.0, -20.0 * k))
        _key("LeftUpperArm", f_mid, (-18.0 * k, 0.0, -15.0 * k))

        _key("Hips", f1, (0.0, 0.0, 0.0))
        _key("Chest", f1, (0.0, 0.0, 0.0))
        _key("RightUpperArm", f1, (0.0, 0.0, 0.0))
        _key("RightLowerArm", f1, (0.0, 0.0, 0.0))
    elif spec.clip_name == "wave":
        for f, sw in ((f0, 0.0), (f_q1, 1.0), (f_mid, -1.0), (f_q3, 1.0), (f1, 0.0)):
            _key("Chest", f, (0.0, 3.0 * sw * k, 0.0))
            _key("RightUpperArm", f, (0.0, -68.0 * k, 18.0 * k))
            _key("RightLowerArm", f, (0.0, -35.0 * k, 28.0 * sw * k))
    elif spec.clip_name == "jump":
        _key("Hips", f0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        _key("Hips", f_q1, (10.0 * k, 0.0, 0.0), (0.0, 0.0, -0.12 * k))
        _key("LeftUpperLeg", f_q1, (35.0 * k, 0.0, 0.0))
        _key("LeftLowerLeg", f_q1, (-60.0 * k, 0.0, 0.0))
        _key("Hips", f_mid, (-6.0 * k, 0.0, 0.0), (0.0, 0.0, 0.35 * k))
        _key("LeftUpperArm", f_mid, (0.0, 55.0 * k, 0.0))
        _key("RightUpperArm", f_mid, (0.0, -55.0 * k, 0.0))
        _key("Hips", f1, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    elif spec.clip_name == "run":
        for f, sgn, bob in ((f0, 1.0, 0.0), (f_q1, 0.0, 0.07 * k), (f_mid, -1.0, 0.0), (f_q3, 0.0, 0.07 * k), (f1, 1.0, 0.0)):
            _key("Hips", f, (12.0 * k, 0.0, 10.0 * sgn * k), (0.0, 0.0, bob))
            _key("Chest", f, (10.0 * k, 0.0, -14.0 * sgn * k))
            _key("LeftUpperLeg", f, (42.0 * sgn * k, 0.0, 0.0))
            _key("LeftLowerLeg", f, (-65.0 * max(0.0, -sgn) * k, 0.0, 0.0))
            _key("RightUpperLeg", f, (-42.0 * sgn * k, 0.0, 0.0))
            _key("RightLowerLeg", f, (-65.0 * max(0.0, sgn) * k, 0.0, 0.0))
            _key("LeftUpperArm", f, (-38.0 * sgn * k, 0.0, 0.0))
            _key("RightUpperArm", f, (38.0 * sgn * k, 0.0, 0.0))
    else:
        # Procedural idle breathing + subtle weight shift
        for f, b in ((f0, 0.0), (f_mid, 1.0), (f1, 0.0)):
            _key("Hips", f, (0.0, 0.0, 0.0), (0.0, 0.0, 0.012 * b * k))
            _key("Chest", f, (-3.5 * b * k, 0.0, 0.0))
            _key("Head", f, (2.0 * b * k, 0.0, 2.5 * b * k))

    return {
        "action_name": action.name,
        "clip_name": spec.clip_name,
        "frame_start": f0,
        "frame_end": f1,
        "keyframes_written": keyframes_written,
    }


def retarget_bvh_to_armature(bvh_path: str | Path, armature_obj: Any) -> dict[str, Any]:
    """Hook for importing BVH motion capture onto a SkeletonProfileHumanoid Armature."""
    import bpy

    p = Path(bvh_path)
    if not p.is_file():
        return {"ok": False, "error": f"BVH file not found: {p}"}
    before = set(bpy.data.objects.keys())
    bpy.ops.import_anim.bvh(filepath=str(p))
    imported = [o for o in bpy.data.objects if o.name not in before and o.type == "ARMATURE"]
    if not imported:
        return {"ok": False, "error": "BVH import created no armature"}
    src = imported[0]
    src_action = src.animation_data.action if src.animation_data else None
    if src_action is not None:
        if armature_obj.animation_data is None:
            armature_obj.animation_data_create()
        armature_obj.animation_data.action = src_action
    return {"ok": True, "source_armature": src.name, "action": src_action.name if src_action else None}


def audit_multi_pose_deformation(mesh_obj: Any, armature_obj: Any, *, anim_mid_frame: int = 24) -> dict[str, Any]:
    """Multi-pose deformation sanity check: rest, 90-deg elbow bend, 75-deg knee bend, and action midpoint."""
    import bpy
    from mathutils import Vector

    def _measure_eval() -> dict[str, Any]:
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()
        ev = mesh_obj.evaluated_get(dg)
        m = ev.to_mesh()
        try:
            pts = [ev.matrix_world @ v.co for v in m.vertices]
            finite = all(math.isfinite(p.x) and math.isfinite(p.y) and math.isfinite(p.z) for p in pts)
            edge_lens = [(pts[e.vertices[0]] - pts[e.vertices[1]]).length for e in m.edges] if pts else []
            max_edge = max(edge_lens) if edge_lens else 0.0
            span = (
                Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
                - Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
            ).length if pts else 0.0
            return {"finite": finite, "max_edge_m": round(max_edge, 5), "bbox_diag_m": round(span, 5), "verts": len(pts)}
        finally:
            ev.to_mesh_clear()

    # Preserve current action while testing explicit elbow/knee bends
    saved_action = armature_obj.animation_data.action if armature_obj.animation_data else None
    if armature_obj.animation_data:
        armature_obj.animation_data.action = None
    for pb in armature_obj.pose.bones:
        pb.rotation_mode = "XYZ"
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.location = (0.0, 0.0, 0.0)
    rest = _measure_eval()

    # Pose 1: 90-deg elbow bend
    pb_elbow = armature_obj.pose.bones.get("LeftLowerArm")
    if pb_elbow:
        pb_elbow.rotation_euler = (0.0, 0.0, math.radians(90.0))
    elbow_90 = _measure_eval()
    if pb_elbow:
        pb_elbow.rotation_euler = (0.0, 0.0, 0.0)

    # Pose 2: 75-deg knee bend
    pb_knee = armature_obj.pose.bones.get("LeftLowerLeg")
    if pb_knee:
        pb_knee.rotation_euler = (math.radians(-75.0), 0.0, 0.0)
    knee_75 = _measure_eval()
    if pb_knee:
        pb_knee.rotation_euler = (0.0, 0.0, 0.0)

    # Pose 3: Animation midpoint frame
    if armature_obj.animation_data and saved_action is not None:
        armature_obj.animation_data.action = saved_action
        bpy.context.scene.frame_set(anim_mid_frame)
    anim_mid = _measure_eval()

    base_diag = max(rest["bbox_diag_m"], 1e-4)
    base_edge = max(rest["max_edge_m"], 1e-4)
    checks = {"rest": rest, "elbow_90": elbow_90, "knee_75": knee_75, "anim_mid": anim_mid}
    exploded = False
    for pname, st in checks.items():
        if not st["finite"] or st["bbox_diag_m"] > base_diag * 2.2 or st["max_edge_m"] > base_edge * 3.0:
            exploded = True
    return {"passed": not exploded, "exploded": exploded, "poses": checks}


# ---------------------------------------------------------------------------
# 5. DUAL EXPORT: Rigged+Animated GLB (Godot) & Posed Bake STL (DragonFruit)
# ---------------------------------------------------------------------------

def inspect_glb_rig_and_animations(glb_path: str | Path) -> dict[str, Any]:
    """Parse glTF 2.0 binary JSON chunk directly to verify SkeletonProfileHumanoid skin + animations."""
    raw = Path(glb_path).read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError(f"Invalid GLB header in {glb_path}")
    json_len, json_type = struct.unpack("<II", raw[12:20])
    if json_type != 0x4E4F534A:
        raise ValueError("Missing glTF JSON chunk")
    gltf = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    nodes = gltf.get("nodes", [])
    skins = gltf.get("skins", [])
    anims = gltf.get("animations", [])
    joint_names: list[str] = []
    if skins:
        for j_idx in skins[0].get("joints", []):
            if 0 <= j_idx < len(nodes):
                joint_names.append(str(nodes[j_idx].get("name", "")))
    return {
        "skin_count": len(skins),
        "joint_count": len(joint_names),
        "joint_names": joint_names,
        "godot_humanoid_bones_matched": sum(1 for b in GODOT_HUMANOID_BONES if b in joint_names),
        "animation_count": len(anims),
        "animation_names": [str(a.get("name", "")) for a in anims],
    }


def export_rigged_glb_for_godot(
    mesh_obj: Any,
    armature_obj: Any,
    out_dir: str | Path,
    *,
    asset_name: str = "atlas_rigged_character",
    checkpoint_id: str | None = None,
    discovery_path: str | Path | None = None,
    try_http_push: bool = True,
) -> dict[str, Any]:
    """Export rigged + animated glTF 2.0 .glb with SkeletonProfileHumanoid Armature for Godot."""
    import bpy

    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    glb_path = out / f"{asset_name}.glb"

    bpy.ops.object.select_all(action="DESELECT")
    armature_obj.select_set(True)
    mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = armature_obj
    bpy.ops.export_scene.gltf(
        filepath=str(glb_path),
        export_format="GLB",
        use_selection=True,
        export_yup=True,
        export_skins=True,
        export_animations=True,
        export_materials="EXPORT",
    )
    glb_info = inspect_glb_rig_and_animations(glb_path)
    delivery = deliver_to_godot_bridge(
        glb_path=glb_path,
        asset_name=asset_name,
        atlas_asset_id=f"{asset_name}-v1",
        revision=1,
        blender_ledger_checkpoint_id=checkpoint_id,
        provenance={"generator": "blender-by-atlas-bones-first", "rig_profile": "SkeletonProfileHumanoid"},
        outbox_dir=out,
        discovery_path=discovery_path,
        try_http_push=try_http_push,
    )
    return {
        "glb_path": str(glb_path),
        "glb_bytes": glb_path.stat().st_size,
        "glb_sha256": sha256_file(glb_path),
        "glb_inspection": glb_info,
        "delivery": asdict(delivery),
    }


def export_posed_bake_for_dragonfruit(
    mesh_obj: Any,
    armature_obj: Any,
    out_dir: str | Path,
    *,
    frame: int = 16,
    target_height_mm: float = 75.0,
    asset_name: str = "atlas_posed_miniature",
    checkpoint_id: str = "chk-pose-bake",
    hero_bone_groups: tuple[str, ...] = ("Head", "Neck", "UpperChest"),
    revision: int = 1,
    discovery_path: str | Path | None = None,
    try_http_push: bool = True,
) -> dict[str, Any]:
    """Pose-and-Bake dynamic frame into a single-shell watertight mm Z-up STL (+ hero mask) for DragonFruit."""
    import bmesh
    import bpy
    from mathutils import Vector

    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    bpy.context.scene.frame_set(int(frame))
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    ev = mesh_obj.evaluated_get(dg)
    baked_mesh = bpy.data.meshes.new_from_object(ev)
    baked_obj = bpy.data.objects.new(f"{asset_name}_f{frame}", baked_mesh)
    bpy.context.scene.collection.objects.link(baked_obj)

    try:
        # Collect hero vertex indices BEFORE micro-shell pruning so indices match mesh_obj 1:1
        hero_v_indices: set[int] = set()
        if hero_bone_groups:
            group_name_by_idx = {vg.index: vg.name for vg in mesh_obj.vertex_groups}
            hero_group_set = set(hero_bone_groups)
            if len(baked_obj.data.vertices) == len(mesh_obj.data.vertices):
                for v in mesh_obj.data.vertices:
                    best_w = 0.0
                    best_name = ""
                    for g in v.groups:
                        if g.weight > best_w:
                            best_w = g.weight
                            best_name = group_name_by_idx.get(g.group, "")
                    if best_name in hero_group_set and best_w >= 0.35:
                        hero_v_indices.add(v.index)

        # Scale baked posed mesh to exact target_height_mm, prune tiny interior shells, triangulate, seat on z=0
        bm = bmesh.new()
        bm.from_mesh(baked_obj.data)
        hero_layer = bm.verts.layers.int.new("atlas_hero_v")
        for v in bm.verts:
            v[hero_layer] = 1 if v.index in hero_v_indices else 0

        # Prune any disconnected interior remesh micro-shells while preserving hero_layer
        from collections import deque as _deque

        bm.faces.ensure_lookup_table()
        pruned_shells = 0
        if bm.faces:
            visited = [False] * len(bm.faces)
            comps: list[list[Any]] = []
            for idx, face in enumerate(bm.faces):
                if visited[idx]:
                    continue
                q = _deque([face])
                visited[idx] = True
                comp: list[Any] = []
                while q:
                    f = q.popleft()
                    comp.append(f)
                    for e in f.edges:
                        for nf in e.link_faces:
                            if not visited[nf.index]:
                                visited[nf.index] = True
                                q.append(nf)
                comps.append(comp)
            if len(comps) > 1:
                comps.sort(key=len, reverse=True)
                keep_faces = set(comps[0])
                drop_faces = [f for f in bm.faces if f not in keep_faces]
                bmesh.ops.delete(bm, geom=drop_faces, context="FACES")
                loose_verts = [v for v in bm.verts if not v.link_faces]
                if loose_verts:
                    bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
                pruned_shells = len(comps) - 1

        if bm.verts:
            zs = [v.co.z for v in bm.verts]
            xs = [v.co.x for v in bm.verts]
            ys = [v.co.y for v in bm.verts]
            cur_h = max(max(zs) - min(zs), 1e-6)
            scale = (target_height_mm / 1000.0) / cur_h
            cx = 0.5 * (min(xs) + max(xs))
            cy = 0.5 * (min(ys) + max(ys))
            z0 = min(zs)
            for v in bm.verts:
                v.co = Vector(((v.co.x - cx) * scale, (v.co.y - cy) * scale, (v.co.z - z0) * scale))
            bmesh.ops.triangulate(bm, faces=bm.faces[:])
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.faces.ensure_lookup_table()
        protected_face_indices = [
            f.index for f in bm.faces if any(v[hero_layer] == 1 for v in f.verts)
        ]
        total_tri_count = len(bm.faces)
        bm.to_mesh(baked_obj.data)
        baked_obj.data.update()
        bm.free()

        audit = audit_bmesh_object(baked_obj)
        if not (audit["manifold"] and audit["watertight"]):
            repair_bmesh_object(baked_obj)
            audit = audit_bmesh_object(baked_obj)

        stl_path = out / f"{asset_name}_f{frame}.stl"
        bpy.ops.object.select_all(action="DESELECT")
        baked_obj.select_set(True)
        bpy.context.view_layer.objects.active = baked_obj
        bpy.ops.wm.stl_export(filepath=str(stl_path), export_selected_objects=True, global_scale=1000.0)

        hero_mask: dict[str, Any] | None = None
        if protected_face_indices:
            hero_mask = {
                "schema": "atlas-hero-mask/v1",
                "asset_name": f"{asset_name}_f{frame}",
                "units": "mm",
                "up_axis": "Z",
                "protected_objects": list(hero_bone_groups),
                "protected_face_indices": protected_face_indices,
                "protected_face_count": len(protected_face_indices),
                "total_triangle_count": total_tri_count,
                "rule": "zero_support_contacts_on_protected_faces",
            }

        delivery = deliver_to_dragonfruit_handoff(
            mesh_path=stl_path,
            fmt="stl",
            checkpoint_id=checkpoint_id,
            name=f"{asset_name}_f{frame}",
            scale_mm=float(target_height_mm),
            audit_report=audit,
            hero_mask=hero_mask,
            atlas_asset_id=f"{asset_name}-v1",
            revision=int(revision),
            handoff_dir=out,
            discovery_path=discovery_path,
            try_http_push=try_http_push,
            http_timeout_s=120.0,
        )
        return {
            "frame": int(frame),
            "stl_path": str(stl_path),
            "stl_bytes": stl_path.stat().st_size,
            "stl_sha256": sha256_file(stl_path),
            "pruned_micro_shells": pruned_shells,
            "hero_mask_protected_faces": len(protected_face_indices),
            "audit": audit,
            "delivery": asdict(delivery),
        }
    finally:
        bm_data = baked_obj.data
        bpy.data.objects.remove(baked_obj, do_unlink=True)
        bpy.data.meshes.remove(bm_data, do_unlink=True)
