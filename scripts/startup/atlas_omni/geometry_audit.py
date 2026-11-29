"""Deterministic BMesh geometry verifier, Manifold repair helpers, and 6-angle turntable rig math.

Pure-math functions (turntable camera framing, scoring) run in plain Python 3 for fast unit tests.
BMesh / BVHTree functions require Blender (`bpy`, `bmesh`, `mathutils`).
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import hashlib
import math
from pathlib import Path
from typing import Any


TURNTABLE_ANGLES: tuple[tuple[str, float, float], ...] = (
    ("front", 0.0, 10.0),
    ("right", 90.0, 10.0),
    ("back", 180.0, 10.0),
    ("left", 270.0, 10.0),
    ("top", 0.0, 85.0),
    ("hero_3_4", 35.0, 22.0),
)


@dataclass(frozen=True)
class TurntableCameraPose:
    name: str
    azimuth_deg: float
    elevation_deg: float
    location: tuple[float, float, float]
    target: tuple[float, float, float]
    distance: float


def compute_turntable_poses(
    center: tuple[float, float, float],
    radius: float,
    fov_deg: float = 39.6,
    padding: float = 1.15,
) -> list[TurntableCameraPose]:
    """Compute 6 deterministic camera poses framing a bounding sphere for Atlas Omni Sight."""
    r = max(float(radius), 1e-4)
    half_fov = math.radians(max(5.0, min(120.0, fov_deg)) * 0.5)
    dist = (r * padding) / math.sin(half_fov)
    cx, cy, cz = center
    poses: list[TurntableCameraPose] = []
    for name, az_deg, el_deg in TURNTABLE_ANGLES:
        az = math.radians(az_deg)
        el = math.radians(el_deg)
        # Blender Z-up convention: front looks along +Y from -Y.
        horiz = dist * math.cos(el)
        x = cx + horiz * math.sin(az)
        y = cy - horiz * math.cos(az)
        z = cz + dist * math.sin(el)
        poses.append(
            TurntableCameraPose(
                name=name,
                azimuth_deg=az_deg,
                elevation_deg=el_deg,
                location=(round(x, 6), round(y, 6), round(z, 6)),
                target=(round(cx, 6), round(cy, 6), round(cz, 6)),
                distance=round(dist, 6),
            )
        )
    return poses


def score_geometry_audit(report: dict[str, Any], min_wall_floor_mm: float = 0.8) -> float:
    """Deterministic [0.0, 1.0] print/mesh quality score used by monotonic keep-best checks."""
    score = 1.0
    if not report.get("manifold", False):
        score -= 0.45
    if not report.get("watertight", False):
        score -= 0.25
    islands = int(report.get("floating_island_count", 0))
    if islands > 0:
        score -= min(0.25, 0.10 * islands)
    if float(report.get("volume_cm3", 0.0)) <= 0.0:
        score -= 0.20
    mw = report.get("min_wall_mm")
    if mw is not None and float(mw) < min_wall_floor_mm:
        deficit = (min_wall_floor_mm - float(mw)) / max(min_wall_floor_mm, 1e-6)
        score -= min(0.20, 0.20 * deficit)
    overhang = float(report.get("overhang_face_ratio", 0.0))
    score -= min(0.10, 0.10 * overhang)
    return round(max(0.0, min(1.0, score)), 6)


def audit_bmesh_object(
    obj: Any,
    *,
    depsgraph: Any | None = None,
    min_wall_threshold_mm: float = 0.8,
    max_wall_samples: int = 0,
    overhang_deg: float = 45.0,
    unit_scale_m: float = 1.0,
) -> dict[str, Any]:
    """Run deterministic BMesh + BVHTree audit on a Blender mesh object.

    Checks EVERY triangle center AND EVERY vertex inward normal when max_wall_samples <= 0 (default),
    eliminating sampling blind spots and single-vertex pits.
    """
    import bmesh
    import bpy
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    if depsgraph is None:
        depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)
    mesh = eval_obj.to_mesh()
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.transform(eval_obj.matrix_world)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.verts.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        bm.normal_update()

        vert_count = len(bm.verts)
        edge_count = len(bm.edges)
        face_count = len(bm.faces)
        non_manifold_edges = sum(1 for e in bm.edges if len(e.link_faces) > 2 or len(e.link_faces) == 0)
        boundary_edges = sum(1 for e in bm.edges if len(e.link_faces) == 1)
        non_manifold_verts = sum(1 for v in bm.verts if not v.is_manifold)
        zero_area_faces = sum(1 for f in bm.faces if f.calc_area() <= 1e-12)

        manifold = non_manifold_edges == 0 and non_manifold_verts == 0 and face_count >= 4
        watertight = manifold and boundary_edges == 0

        # Connected components via face-edge adjacency BFS
        visited = [False] * face_count
        components: list[tuple[int, float]] = []
        for idx in range(face_count):
            if visited[idx]:
                continue
            q = deque([bm.faces[idx]])
            visited[idx] = True
            comp_faces = 0
            comp_z_min = float("inf")
            while q:
                f = q.popleft()
                comp_faces += 1
                for v in f.verts:
                    if v.co.z < comp_z_min:
                        comp_z_min = v.co.z
                for e in f.edges:
                    for nf in e.link_faces:
                        if not visited[nf.index]:
                            visited[nf.index] = True
                            q.append(nf)
            components.append((comp_faces, comp_z_min))

        component_count = len(components)
        if vert_count > 0:
            xs = [v.co.x * unit_scale_m for v in bm.verts]
            ys = [v.co.y * unit_scale_m for v in bm.verts]
            zs = [v.co.z * unit_scale_m for v in bm.verts]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            min_z, max_z = min(zs), max(zs)
            bounds_m = [round(max_x - min_x, 6), round(max_y - min_y, 6), round(max_z - min_z, 6)]
            bounds_mm = [round(b * 1000.0, 3) for b in bounds_m]
            z_min_mm = round(min_z * 1000.0, 3)
        else:
            bounds_m = [0.0, 0.0, 0.0]
            bounds_mm = [0.0, 0.0, 0.0]
            z_min_mm = 0.0

        # Floating islands: disconnected components floating > 0.25 mm above the lowest z
        z_floor_m = (z_min_mm / 1000.0) / max(unit_scale_m, 1e-9)
        floating_island_count = 0
        if component_count > 1:
            for _cf, cz in components:
                if (cz - z_floor_m) * unit_scale_m * 1000.0 > 0.25:
                    floating_island_count += 1

        # Signed volume in cm^3 (1 m^3 = 1e6 cm^3)
        volume_m3 = bm.calc_volume(signed=True) * (unit_scale_m ** 3)
        volume_cm3 = round(volume_m3 * 1e6, 4)

        # Inward-normal BVHTree wall thickness over EVERY triangle center AND EVERY vertex
        # (opposing walls only: hit_norm . n < -0.25). Inverted shells (signed volume <= 0) remain unmeasured (None).
        bvh = BVHTree.FromBMesh(bm)
        wall_samples_mm: list[float] = []
        any_hit_min_mm: float | None = None
        face_min_wall_mm: float | None = None
        vertex_min_wall_mm: float | None = None
        min_wall_mm: float | None = None
        thin_wall_faces = 0
        thin_wall_verts = 0
        overhang_faces = 0
        overhang_cos = -math.cos(math.radians(overhang_deg))
        step = (
            max(1, face_count // max(1, max_wall_samples))
            if (max_wall_samples > 0 and face_count > max_wall_samples)
            else 1
        )
        eps = 1e-5 / max(unit_scale_m, 1e-6)
        v_eps = 2e-5 / max(unit_scale_m, 1e-6)
        inverted_closed_shell = bool(watertight and volume_m3 <= 0.0)

        for i, f in enumerate(bm.faces):
            n = f.normal
            center = f.calc_center_median()
            if n.z < overhang_cos and (center.z - z_floor_m) * unit_scale_m * 1000.0 > 0.2:
                overhang_faces += 1
            if inverted_closed_shell or i % step != 0 or f.calc_area() <= 1e-12:
                continue
            origin = center - n * eps
            hit_loc, hit_norm, _hit_idx, hit_dist = bvh.ray_cast(origin, -n)
            if hit_loc is not None and hit_dist is not None:
                thickness_mm = (hit_dist + eps) * unit_scale_m * 1000.0
                if any_hit_min_mm is None or thickness_mm < any_hit_min_mm:
                    any_hit_min_mm = thickness_mm
                if hit_norm is None or hit_norm.dot(n) < -0.25:
                    wall_samples_mm.append(thickness_mm)
                    if face_min_wall_mm is None or thickness_mm < face_min_wall_mm:
                        face_min_wall_mm = thickness_mm
                    if min_wall_mm is None or thickness_mm < min_wall_mm:
                        min_wall_mm = thickness_mm
                    if thickness_mm < min_wall_threshold_mm:
                        thin_wall_faces += 1

        # Vertex inward-normal rays catch single-vertex pits & narrow grooves between triangle centers
        if not inverted_closed_shell:
            v_step = (
                max(1, vert_count // max(1, max_wall_samples))
                if (max_wall_samples > 0 and vert_count > max_wall_samples)
                else 1
            )
            for vi, v in enumerate(bm.verts):
                if vi % v_step != 0:
                    continue
                vn = v.normal
                if vn.length < 0.5:
                    continue
                hit_loc, hit_norm, _hit_idx, hit_dist = bvh.ray_cast(v.co - vn * v_eps, -vn)
                if hit_loc is not None and hit_dist is not None:
                    thickness_mm = (hit_dist + v_eps) * unit_scale_m * 1000.0
                    if hit_norm is None or hit_norm.dot(vn) < -0.25:
                        wall_samples_mm.append(thickness_mm)
                        if vertex_min_wall_mm is None or thickness_mm < vertex_min_wall_mm:
                            vertex_min_wall_mm = thickness_mm
                        if min_wall_mm is None or thickness_mm < min_wall_mm:
                            min_wall_mm = thickness_mm
                        if thickness_mm < min_wall_threshold_mm:
                            thin_wall_verts += 1

        if min_wall_mm is None and not inverted_closed_shell and any_hit_min_mm is not None:
            min_wall_mm = any_hit_min_mm
        wall_sample_count = len(wall_samples_mm)
        p05_wall_mm: float | None = None
        if wall_samples_mm:
            wall_samples_mm.sort()
            p05_idx = min(wall_sample_count - 1, max(0, int(0.05 * wall_sample_count)))
            p05_wall_mm = round(wall_samples_mm[p05_idx], 4)
        thin_wall_face_ratio = round((thin_wall_faces + thin_wall_verts) / wall_sample_count, 6) if wall_sample_count > 0 else 0.0

        overhang_ratio = round(overhang_faces / face_count, 6) if face_count > 0 else 0.0
        report: dict[str, Any] = {
            "object_name": obj.name,
            "manifold": manifold,
            "watertight": watertight,
            "non_manifold_edges": non_manifold_edges,
            "boundary_edges": boundary_edges,
            "non_manifold_verts": non_manifold_verts,
            "zero_area_faces": zero_area_faces,
            "component_count": component_count,
            "floating_island_count": floating_island_count,
            "triangle_count": face_count,
            "vertex_count": vert_count,
            "edge_count": edge_count,
            "bounds_m": bounds_m,
            "bounds_mm": bounds_mm,
            "z_min_mm": z_min_mm,
            "volume_cm3": volume_cm3,
            "min_wall_mm": round(min_wall_mm, 4) if min_wall_mm is not None else None,
            "face_min_wall_mm": round(face_min_wall_mm, 4) if face_min_wall_mm is not None else None,
            "vertex_min_wall_mm": round(vertex_min_wall_mm, 4) if vertex_min_wall_mm is not None else None,
            "p05_wall_mm": p05_wall_mm,
            "wall_sample_count": wall_sample_count,
            "thin_wall_face_count": thin_wall_faces,
            "thin_wall_vertex_count": thin_wall_verts,
            "thin_wall_face_ratio": thin_wall_face_ratio,
            "overhang_face_ratio": overhang_ratio,
        }
        report["score"] = score_geometry_audit(report, min_wall_floor_mm=min_wall_threshold_mm)

        # Deterministic geometry hash (quantized to 0.01 mm)
        h = hashlib.sha256()
        for v in bm.verts:
            h.update(f"{round(v.co.x*1e5)},{round(v.co.y*1e5)},{round(v.co.z*1e5)};".encode("ascii"))
        for f in bm.faces:
            h.update(",".join(str(v.index) for v in f.verts).encode("ascii") + b";")
        report["geometry_sha256"] = h.hexdigest()
        return report
    finally:
        bm.free()
        eval_obj.to_mesh_clear()


def repair_bmesh_object(obj: Any, merge_distance: float = 1e-5) -> dict[str, Any]:
    """Deterministic manifold repair: remove doubles, delete loose, fill holes, recalc outward normals.

    Leaves obj.data completely untouched (preserving sharp edges, seams, custom normals, vertex colors,
    and shape keys) when zero geometry/winding defects exist.
    """
    import bmesh

    mesh = obj.data
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.normal_update()
        verts_before = len(bm.verts)
        orig_normals = [f.normal.copy() for f in bm.faces]
        vol_before = bm.calc_volume(signed=True)

        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=merge_distance)
        merged_verts = max(0, verts_before - len(bm.verts))

        loose_verts = [v for v in bm.verts if not v.link_faces]
        removed_loose_verts = len(loose_verts)
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
        loose_edges = [e for e in bm.edges if not e.link_faces]
        removed_loose_edges = len(loose_edges)
        if loose_edges:
            bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")

        boundary = [e for e in bm.edges if len(e.link_faces) == 1]
        filled_boundary_edges = len(boundary)
        if boundary:
            bmesh.ops.holes_fill(bm, edges=boundary, sides=0)

        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.normal_update()
        normals_flipped = 0
        if merged_verts == 0 and removed_loose_verts == 0 and removed_loose_edges == 0 and filled_boundary_edges == 0:
            if len(bm.faces) == len(orig_normals):
                normals_flipped = sum(1 for old_n, f in zip(orig_normals, bm.faces) if old_n.dot(f.normal) < 0.0)
            if normals_flipped == 0 and abs(bm.calc_volume(signed=True) - vol_before) > 1e-12:
                normals_flipped = 1

        changed = bool(
            merged_verts > 0
            or removed_loose_verts > 0
            or removed_loose_edges > 0
            or filled_boundary_edges > 0
            or normals_flipped > 0
        )
        if changed:
            bm.to_mesh(mesh)
            mesh.update()
        return {
            "merged_verts": merged_verts,
            "removed_loose_verts": removed_loose_verts,
            "removed_loose_edges": removed_loose_edges,
            "filled_boundary_edges": filled_boundary_edges,
            "normals_flipped": normals_flipped,
            "changed": changed,
        }
    finally:
        bm.free()
