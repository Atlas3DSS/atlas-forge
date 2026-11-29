#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exhaustive Live-Stroke & Visual Proof Matrix for ALL 18 Omni-Brush Types.

Runs strictly on CPU (0 GPUs) inside compiled Atlas Forge 5.2.5 LTS:

Reproduce:
  CUDA_VISIBLE_DEVICES="" atlas-forge -b --factory-startup --python-exit-code 1 \
    --python tests/test_omni_brush_full_matrix_live.py -- --out-dir ./omni_brush_matrix_out
  python3 tools/compose_omni_brush_contact_sheets.py --out-dir ./omni_brush_matrix_out

Covers:
1. All 9 Sculpting Brush Types via compile_omni_brush_prompt() + multi-point strokes on high-res 3D meshes:
   Clay/Draw Build, Crease, Pinch, Inflate, Flatten/Scrape, Smooth, Grab/Drag, Mask+Thicken, Symmetry-X
   - Measures exact mean/max vertex delta mm, volume delta cm^3, manifold/watertight, AND runs live
     thin-region (>=1.2 mm) floor-guard probes proving clamping on 2.5 mm thin plates!
2. All 6 Meshmixer Surgery Brushes:
   Hollow+Drain (cutaway render), Keyed Cut & Peg (cross-section peg+socket clearance render),
   Support-Scar Heal (zoomed raking-light surface), Inspector Auto-Repair, Kitbash Stamp-Weld,
   Local Masked TRELLIS Weld (live out-of-process MIT trellis_server.py HTTP loopback, 0 GPUs).
3. All 3 Alpha Brushes:
   Prompt-to-Alpha Stamp (Mode A, 0.0 border), Seamless Rake/Tile Stroke (Mode B, 0.0 seam),
   Photo-to-Alpha (de-lit real directional cast-shadow gradient PNG stamped live).
4. Uncertainty-Gated Multi-Candidate Forking (Owner Add-On):
   - 2 explicit high-confidence prompts verifying 1-candidate fast path (>=0.85)
   - 5 weird/poetic/contradictory prompts (<0.85) -> 3 mechanically distinct live-stroked & rendered
     swatches (A: Sculpt Combo, B: 16-bit Alpha, C: Kitbash Weld) + Blend A+B + Pick B + Discard rollback!
   - TrellisBuildPlan uncertainty-gated hypothesis forking verification.

Writes all tile PNGs + master omni_brush_full_matrix_report.json to --out-dir.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import shutil
import sys
import json
import math
from pathlib import Path
import subprocess
import threading
import time
from typing import Any

import bmesh
import bpy
from mathutils import Matrix, Vector

from atlas_omni.cross_app_bridges import atomic_write_json
from atlas_omni.geometry_audit import audit_bmesh_object
from atlas_omni.hero_scene import _add_area_light, _hex_to_linear_rgba, _make_pbr_material
from atlas_omni.ipc_client import AtlasIngineClient
from atlas_omni.omni_brush import (
    apply_fork_candidate_to_patch,
    apply_fork_selection,
    apply_sculpt_alpha_rake_stroke,
    apply_sculpt_alpha_stamp,
    apply_wall_guarded_sculpt_stroke,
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
from atlas_omni.sculpt_alpha import (
    decode_png_luminance,
    delight_photo_highpass,
    encode_png_rgb8,
    synthesize_procedural_alpha_heightfield,
)
from atlas_omni.trellis_slot import plan_trellis_candidates
from atlas_omni.verified_ledger import AtlasVerifiedLedger


REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_cli() -> dict[str, str]:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    cfg = {
        "out_dir": str(REPO_ROOT / "omni_brush_matrix_out"),
        "bundle_sha256": "",
        "release_tarball": "",
        "binary_version": "",
        "renderer": "CYCLES (CPU Embree, 0 GPUs)",
    }
    i = 0
    while i < len(argv):
        if argv[i] == "--out-dir" and i + 1 < len(argv):
            cfg["out_dir"] = argv[i + 1]
            i += 2
        elif argv[i] == "--bundle-sha256" and i + 1 < len(argv):
            cfg["bundle_sha256"] = argv[i + 1]
            i += 2
        elif argv[i] == "--release-tarball" and i + 1 < len(argv):
            cfg["release_tarball"] = argv[i + 1]
            i += 2
        elif argv[i] == "--binary-version" and i + 1 < len(argv):
            cfg["binary_version"] = argv[i + 1]
            i += 2
        elif argv[i] == "--renderer" and i + 1 < len(argv):
            cfg["renderer"] = argv[i + 1]
            i += 2
        else:
            i += 1
    return cfg


CLI_CFG = _parse_cli()
OUT_DIR = Path(CLI_CFG["out_dir"]).resolve()
TILES_DIR = OUT_DIR / "tiles"
SWATCH_DIR = OUT_DIR / "swatches"


def _compact_mesh_stats(audit: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(audit, dict):
        return None
    keys = (
        "triangle_count",
        "vertex_count",
        "bounds_mm",
        "volume_cm3",
        "manifold",
        "watertight",
        "non_manifold_edges",
        "boundary_edges",
        "floating_island_count",
        "min_wall_mm",
        "score",
    )
    return {k: audit[k] for k in keys if k in audit}


def _rel_under_out(val: Any) -> Any:
    if isinstance(val, str):
        p = Path(val)
        try:
            return p.resolve().relative_to(OUT_DIR).as_posix()
        except Exception:
            if str(OUT_DIR) in val:
                return val.replace(str(OUT_DIR) + "/", "")
            return val
    if isinstance(val, list):
        return [_rel_under_out(x) for x in val]
    if isinstance(val, dict):
        return {k: _rel_under_out(v) for k, v in val.items()}
    return val


class _MockAlphaIPC(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:  # noqa: A002
        pass

    def do_POST(self) -> None:  # noqa: N802
        clen = int(self.headers.get("Content-Length", "0"))
        req = json.loads(self.rfile.read(clen).decode("utf-8"))
        grid = synthesize_procedural_alpha_heightfield(
            req.get("prompt", "overlapping dragon scales"), size=128, seed=int(req.get("seed", 7))
        )
        png_bytes = encode_png_rgb8(128, 128, grid)
        raw = json.dumps({"image_b64": base64.b64encode(png_bytes).decode("ascii"), "seed": req.get("seed", 7)}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _spawn_trellis_dryrun(disc_path: Path) -> subprocess.Popen:
    py_bin = shutil.which("python3") or sys.executable
    worker_py = REPO_ROOT / "workers/trellis_mit/trellis_server.py"
    cmd = [
        py_bin,
        "-u",
        str(worker_py),
        "--backend",
        "dry-run",
        "--port",
        "0",
        "--discovery-path",
        str(disc_path),
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if disc_path.is_file():
            try:
                data = json.loads(disc_path.read_text(encoding="utf-8"))
                if data.get("port") and data.get("token"):
                    return proc
            except Exception:
                pass
        time.sleep(0.1)
    proc.terminate()
    raise RuntimeError(f"Dry-run TRELLIS worker failed to publish {disc_path}")


def _setup_studio_stage() -> dict[str, Any]:
    """Configure a fast, crisp studio Cycles CPU render rig for Before/After comparison tiles."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.length_unit = "MILLIMETERS"

    stage = bpy.data.collections.new("Stage")
    scene.collection.children.link(stage)

    world = bpy.data.worlds.new("StudioWorld")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = _hex_to_linear_rgba("#14181F")
        bg.inputs["Strength"].default_value = 0.14

    # Balanced ZBrush-style raking clay studio lighting (crisp relief contrast, zero blown highlights)
    _add_area_light("Key", stage, location=(-0.115, -0.055, 0.085), target=(0.0, 0.0, 0.015), energy=0.22, size=0.055, color_hex="#FFF1DC", spread_deg=58.0)
    _add_area_light("Fill", stage, location=(0.115, -0.070, 0.050), target=(0.0, 0.0, 0.015), energy=0.045, size=0.11, color_hex="#8BBCE6", spread_deg=105.0)
    _add_area_light("Rim", stage, location=(0.040, 0.105, 0.090), target=(0.0, 0.0, 0.018), energy=0.18, size=0.055, color_hex="#F5C978", spread_deg=55.0)

    cam_data = bpy.data.cameras.new("TileCam")
    cam_data.lens = 72.0
    cam_data.clip_start = 0.001
    cam_data.clip_end = 5.0
    cam_obj = bpy.data.objects.new("TileCam", cam_data)
    stage.objects.link(cam_obj)
    scene.camera = cam_obj

    scene.view_settings.view_transform = "AgX"
    try:
        scene.view_settings.look = "AgX - Punchy"
    except TypeError:
        scene.view_settings.look = "None"
    scene.view_settings.exposure = -0.15
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = True
    if hasattr(scene.cycles, "denoiser"):
        try:
            scene.cycles.denoiser = "OPENIMAGEDENOISE"
        except TypeError:
            pass
    scene.cycles.max_bounces = 4
    scene.cycles.diffuse_bounces = 2
    scene.cycles.glossy_bounces = 2
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    mats = {
        "clay": _make_pbr_material("AtlasSculptClay", "#9C5738", metallic=0.04, roughness=0.38, coat=0.10),
        "upper": _make_pbr_material("AtlasUpperSlate", "#4C6E8A", metallic=0.12, roughness=0.35, coat=0.14),
        "cut": _make_pbr_material("AtlasCutBrass", "#C89D52", metallic=0.35, roughness=0.30),
    }
    return {"cam": cam_obj, "mats": mats, "stage": stage}


def _render_objs(
    stage_ctx: dict[str, Any],
    objs: list[Any],
    out_png: Path,
    *,
    cam_loc: tuple[float, float, float],
    cam_target: tuple[float, float, float],
    width: int = 280,
    height: int = 260,
    lens: float = 72.0,
) -> str:
    scene = bpy.context.scene
    cam = stage_ctx["cam"]
    cam.data.lens = lens
    cam.location = Vector(cam_loc)
    cam.rotation_euler = (Vector(cam_target) - cam.location).to_track_quat("-Z", "Y").to_euler()
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    out_png.parent.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(out_png)

    show_set = set(objs)
    for o in bpy.data.objects:
        if o.type == "MESH":
            vis = o in show_set
            o.hide_render = not vis
            o.hide_viewport = not vis
    bpy.ops.render.render(write_still=True)
    return str(out_png)


def _delete_objs(objs: list[Any]) -> None:
    for o in objs:
        if o is None:
            continue
        data = o.data
        if o.name in bpy.data.objects:
            bpy.data.objects.remove(o, do_unlink=True)
        if data is not None and data.users == 0 and data.name in bpy.data.meshes:
            bpy.data.meshes.remove(data)


def _set_mat(obj: Any, mat: Any, smooth: bool = True) -> None:
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    obj.data.polygons.foreach_set("use_smooth", [smooth] * len(obj.data.polygons))


def _make_hires_sphere(name: str, mat: Any, *, radius_m: float = 0.022, subdivs: int = 5, center_z: float = 0.022) -> Any:
    bm = bmesh.new()
    bmesh.ops.create_icosphere(bm, subdivisions=subdivs, radius=radius_m, matrix=Matrix.Translation((0.0, 0.0, center_z)))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(m)
    bm.free()
    o = bpy.data.objects.new(name, m)
    bpy.context.scene.collection.objects.link(o)
    _set_mat(o, mat, smooth=True)
    return o


def _make_hires_plate(
    name: str,
    mat: Any,
    *,
    width_m: float = 0.044,
    thick_m: float = 0.006,
    cuts: int = 44,
    add_ridge: bool = False,
    add_bumps: bool = False,
    add_scars: bool = False,
) -> Any:
    """Build a watertight high-res sculpted armor/test plate seated at z=0 with optional ridges/bumps/scars."""
    bm = bmesh.new()
    bmesh.ops.create_cube(
        bm,
        size=1.0,
        matrix=Matrix.Translation((0.0, 0.0, thick_m * 0.5)) @ Matrix.Diagonal((width_m, width_m, thick_m, 1.0)),
    )
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=cuts, use_grid_fill=True)
    for v in bm.verts:
        if v.co.z > thick_m * 0.65:
            # Gentle ergonomic armor dome curvature
            r2 = (v.co.x / (width_m * 0.5)) ** 2 + (v.co.y / (width_m * 0.5)) ** 2
            dome = 0.0022 * max(0.0, 1.0 - 0.55 * r2)
            v.co.z += dome
            if add_ridge:
                # Rounded horizontal ridge across y=0 for Pinch sharpening proof
                v.co.z += 0.0042 * math.exp(-((v.co.y / 0.0055) ** 2)) * max(0.0, 1.0 - (v.co.x / 0.020) ** 2)
            if add_bumps:
                # Multi-frequency bumps/noise for Flatten/Scrape and Smooth proofs
                rad = math.hypot(v.co.x, v.co.y)
                env = max(0.0, 1.0 - (rad / 0.017) ** 2)
                bump = (
                    0.0024 * math.sin(v.co.x * 420.0) * math.cos(v.co.y * 420.0)
                    + 0.0014 * math.sin((v.co.x + v.co.y) * 780.0)
                )
                v.co.z += bump * env
            if add_scars:
                # Distinct jagged support-tip pockmarks & crater tips on top face
                for sx, sy, sr, sh in (
                    (-0.0045, -0.0025, 0.0024, 0.0019),
                    (0.0005, 0.0020, 0.0026, -0.0018),
                    (0.0048, -0.0015, 0.0022, 0.0017),
                    (-0.0012, -0.0042, 0.0020, -0.0016),
                    (0.0028, 0.0040, 0.0021, 0.0016),
                ):
                    d = math.hypot(v.co.x - sx, v.co.y - sy)
                    if d < sr:
                        t = 1.0 - d / sr
                        v.co.z += sh * (t * t)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(m)
    bm.free()
    o = bpy.data.objects.new(name, m)
    bpy.context.scene.collection.objects.link(o)
    _set_mat(o, mat, smooth=True)
    return o


def _make_sculpt_pedestal(name: str, mat: Any, *, radius_m: float = 0.018, height_m: float = 0.044) -> Any:
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=48,
        radius1=radius_m,
        radius2=radius_m * 0.80,
        depth=height_m,
        matrix=Matrix.Translation((0.0, 0.0, height_m * 0.5)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0012, segments=2, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(m)
    bm.free()
    o = bpy.data.objects.new(name, m)
    bpy.context.scene.collection.objects.link(o)
    _set_mat(o, mat, smooth=True)
    return o


def _clone_cutaway(src_obj: Any, mat: Any, cut_y: float = 0.0) -> Any:
    """Create a visualization-only Y<cut_y half-section clone so hollow walls & peg/socket clearance are visible."""
    clone_mesh = src_obj.data.copy()
    clone_obj = bpy.data.objects.new(f"{src_obj.name}_CutawayVis", clone_mesh)
    clone_obj.matrix_world = src_obj.matrix_world.copy()
    bpy.context.scene.collection.objects.link(clone_obj)

    bm = bmesh.new()
    bmesh.ops.create_cube(
        bm,
        size=1.0,
        matrix=Matrix.Translation((0.0, cut_y - 0.10, 0.025)) @ Matrix.Diagonal((0.20, 0.20, 0.20, 1.0)),
    )
    cm = bpy.data.meshes.new("VisCutBoxMesh")
    bm.to_mesh(cm)
    bm.free()
    c_obj = bpy.data.objects.new("VisCutBox", cm)
    bpy.context.scene.collection.objects.link(c_obj)

    mod = clone_obj.modifiers.new(name="VisSection", type="BOOLEAN")
    mod.operation = "DIFFERENCE"
    mod.object = c_obj
    try:
        mod.solver = "MANIFOLD"
    except TypeError:
        mod.solver = "EXACT"
    bpy.ops.object.select_all(action="DESELECT")
    clone_obj.select_set(True)
    bpy.context.view_layer.objects.active = clone_obj
    bpy.ops.object.modifier_apply(modifier=mod.name)
    _delete_objs([c_obj])
    _set_mat(clone_obj, mat, smooth=False)
    return clone_obj


def _measure_vertex_deltas_mm(obj: Any, before_coords: list[tuple[float, float, float]]) -> dict[str, Any]:
    verts = obj.data.vertices
    if len(verts) != len(before_coords):
        return {"same_topology": False, "moved_verts": len(verts), "mean_delta_mm": None, "max_delta_mm": None}
    deltas = []
    for v, bc in zip(verts, before_coords):
        d = math.sqrt((v.co.x - bc[0]) ** 2 + (v.co.y - bc[1]) ** 2 + (v.co.z - bc[2]) ** 2) * 1000.0
        if d > 1e-5:
            deltas.append(d)
    return {
        "same_topology": True,
        "moved_verts": len(deltas),
        "mean_delta_mm": round(sum(deltas) / len(deltas), 4) if deltas else 0.0,
        "max_delta_mm": round(max(deltas), 4) if deltas else 0.0,
    }


def _create_directional_shadow_photo_png(out_png: Path, size: int = 128) -> Path:
    """Create a realistic directional-lit RGB photo with a strong cast-shadow ramp over a heraldic shield/cross."""
    grid = []
    for y in range(size):
        row = []
        ny = (y / (size - 1)) * 2.0 - 1.0
        for x in range(size):
            nx = (x / (size - 1)) * 2.0 - 1.0
            # Strong low-frequency diagonal directional studio shadow gradient (0.12 -> 0.88)
            lighting_ramp = 0.50 + 0.36 * nx - 0.14 * ny
            # Crisp raised heraldic shield border + Maltese-style cross emblem in the center
            rad = math.hypot(nx, ny)
            ring = 1.0 if (0.50 <= rad <= 0.62) else 0.0
            arm_h = 1.0 if (abs(ny) <= 0.13 and abs(nx) <= 0.44) else 0.0
            arm_v = 1.0 if (abs(nx) <= 0.13 and abs(ny) <= 0.44) else 0.0
            boss = 1.0 if rad <= 0.22 else 0.0
            emblem = max(ring, arm_h, arm_v, boss) * 0.26
            val = max(0.02, min(0.98, lighting_ramp + emblem))
            row.append(val)
        grid.append(row)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(encode_png_rgb8(size, size, grid))
    return out_png


def _run_thin_wall_guard_probe(program: Any, *, inward: bool = True, depth_mm: float = 5.0, drag_vec=None) -> dict[str, Any]:
    """Run an aggressive inward stroke on a thin 2.5 mm plate and verify min_wall_mm stays >= 1.2 mm."""
    bm = bmesh.new()
    bmesh.ops.create_cube(
        bm,
        size=1.0,
        matrix=Matrix.Translation((0.0, 0.0, 0.00125)) @ Matrix.Diagonal((0.036, 0.036, 0.0025, 1.0)),
    )
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=18, use_grid_fill=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m = bpy.data.meshes.new("ThinProbeMesh")
    bm.to_mesh(m)
    bm.free()
    o = bpy.data.objects.new("ThinProbe", m)
    bpy.context.scene.collection.objects.link(o)
    try:
        pts = [(-0.006, 0.0, 0.0025), (0.0, 0.0, 0.0025), (0.006, 0.0, 0.0025)]
        res = apply_wall_guarded_sculpt_stroke(
            o,
            stroke_points_world=pts,
            program=program,
            inward=inward,
            depth_mm=depth_mm,
            drag_vector_world=drag_vec,
        )
        mw = res.after_audit.get("min_wall_mm")
        assert mw is not None and float(mw) >= program.min_wall_floor_mm - 1e-3, (
            f"Thin-wall floor violated on {program.brush_kind}: {mw} < {program.min_wall_floor_mm}"
        )
        assert res.after_audit["manifold"] and res.after_audit["watertight"]
        return {
            "plate_thickness_mm": 2.5,
            "requested_depth_mm": depth_mm,
            "min_wall_floor_mm": program.min_wall_floor_mm,
            "min_wall_after_mm": mw,
            "clamped_verts": res.metrics.get("clamped_verts", 0),
            "guard_held": True,
        }
    finally:
        _delete_objs([o])


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    TILES_DIR.mkdir(parents=True, exist_ok=True)
    SWATCH_DIR.mkdir(parents=True, exist_ok=True)
    alpha_lib = OUT_DIR / "alpha_library"

    # Start local loopback mock Omni alpha IPC server AND real out-of-process MIT TRELLIS dry-run worker
    alpha_srv = HTTPServer(("127.0.0.1", 0), _MockAlphaIPC)
    alpha_port = alpha_srv.server_address[1]
    threading.Thread(target=alpha_srv.serve_forever, daemon=True).start()

    trellis_disc = OUT_DIR / "trellis_worker_dryrun.json"
    trellis_disc.unlink(missing_ok=True)
    trellis_proc = _spawn_trellis_dryrun(trellis_disc)

    try:
        stage_ctx = _setup_studio_stage()
        mats = stage_ctx["mats"]
        client = AtlasIngineClient(base_url=f"http://127.0.0.1:{alpha_port}", project_uuid="omni-brush-full-matrix")
        matrix_entries: list[dict[str, Any]] = []

        # Sphere & plate camera presets (generous silhouette margin so bulges/horns/bilateral strokes read cleanly)
        SPHERE_CAM = ((0.0, -0.105, 0.044), (0.0, 0.0, 0.024), 66.0)
        PLATE_CAM = ((0.0, -0.068, 0.052), (0.0, 0.0, 0.006), 66.0)
        PEDESTAL_CAM = ((0.0, -0.095, 0.038), (0.0, 0.0, 0.022), 66.0)

        with AtlasVerifiedLedger(OUT_DIR / ".atlas_ledger") as ledger:
            # =====================================================================
            # CATEGORY 1: ALL 9 SCULPTING BRUSH TYPES (LIVE MULTI-POINT STROKES)
            # =====================================================================
            sculpt_specs = [
                {
                    "id": "01_clay_draw_build",
                    "title": "1. Clay / Draw Build",
                    "category": "Sculpt",
                    "prompt": "clay draw build strip radius 7.5mm strength 85%, keep walls >= 1.2mm",
                    "expected_kind": "clay",
                    "mesh_kind": "sphere",
                    "stroke": [(-0.011, -0.019, 0.026), (-0.004, -0.0215, 0.024), (0.004, -0.0215, 0.022), (0.011, -0.019, 0.020)],
                    "inward": False,
                    "depth_mm": 3.4,
                    "thin_probe_inward": False,
                },
                {
                    "id": "02_crease",
                    "title": "2. Crease",
                    "category": "Sculpt",
                    "prompt": "sharp crease groove radius 6.5mm strength 90%, keep walls >= 1.2mm",
                    "expected_kind": "crease",
                    "mesh_kind": "sphere",
                    "stroke": [(-0.012, -0.0185, 0.027), (-0.004, -0.0215, 0.023), (0.004, -0.0215, 0.020), (0.012, -0.0185, 0.017)],
                    "inward": True,
                    "depth_mm": 3.8,
                    "thin_probe_inward": True,
                },
                {
                    "id": "03_pinch",
                    "title": "3. Pinch",
                    "category": "Sculpt",
                    "prompt": "pinch sharpen ridge radius 7.5mm strength 90%, keep walls >= 1.2mm",
                    "expected_kind": "pinch",
                    "mesh_kind": "ridge_plate",
                    "stroke": [(-0.014, 0.0, 0.012), (-0.005, 0.0, 0.012), (0.005, 0.0, 0.012), (0.014, 0.0, 0.012)],
                    "inward": False,
                    "depth_mm": 3.5,
                    "thin_probe_inward": False,
                },
                {
                    "id": "04_inflate",
                    "title": "4. Inflate",
                    "category": "Sculpt",
                    "prompt": "inflate bulge radius 9.5mm strength 85%, keep walls >= 1.2mm",
                    "expected_kind": "inflate",
                    "mesh_kind": "sphere",
                    "stroke": [(-0.005, -0.021, 0.024), (0.0, -0.022, 0.024), (0.005, -0.021, 0.024)],
                    "inward": False,
                    "depth_mm": 4.2,
                    "thin_probe_inward": False,
                },
                {
                    "id": "05_flatten_scrape",
                    "title": "5. Flatten / Scrape",
                    "category": "Sculpt",
                    "prompt": "scrape flatten bumps radius 11mm strength 95%, keep walls >= 1.2mm",
                    "expected_kind": "scrape",
                    "mesh_kind": "bumpy_plate",
                    "stroke": [(-0.009, -0.004, 0.0085), (0.0, 0.0, 0.0085), (0.009, 0.004, 0.0085)],
                    "inward": True,
                    "depth_mm": 4.0,
                    "thin_probe_inward": True,
                },
                {
                    "id": "06_smooth",
                    "title": "6. Smooth",
                    "category": "Sculpt",
                    "prompt": "smooth relax surface radius 13mm strength 95%, keep walls >= 1.2mm",
                    "expected_kind": "smooth",
                    "mesh_kind": "bumpy_plate",
                    "stroke": [(-0.008, -0.005, 0.0085), (0.0, 0.0, 0.0085), (0.008, 0.005, 0.0085)],
                    "inward": True,
                    "depth_mm": 2.0,
                    "thin_probe_inward": True,
                },
                {
                    "id": "07_grab_drag",
                    "title": "7. Grab / Drag",
                    "category": "Sculpt",
                    "prompt": "grab drag pull crest radius 10mm strength 95%, keep walls >= 1.2mm",
                    "expected_kind": "grab",
                    "mesh_kind": "sphere",
                    "stroke": [(0.004, -0.016, 0.036), (0.012, -0.021, 0.048)],
                    "inward": False,
                    "depth_mm": 6.0,
                    "thin_probe_inward": True,
                    "thin_probe_drag": (0.0, 0.0, -0.006),
                },
                {
                    "id": "08_mask_thicken",
                    "title": "8. Mask + Thicken",
                    "category": "Sculpt",
                    "prompt": "mask and thicken armor plate radius 7.5mm strength 90%, keep walls >= 1.2mm",
                    "expected_kind": "mask_thicken",
                    "mesh_kind": "plate",
                    "stroke": [(-0.010, -0.003, 0.008), (0.0, 0.002, 0.008), (0.010, -0.003, 0.008)],
                    "inward": False,
                    "depth_mm": 3.0,
                    "thin_probe_inward": False,
                },
                {
                    "id": "09_symmetry_x",
                    "title": "9. Symmetry-X",
                    "category": "Sculpt",
                    "prompt": "clay build radius 6.5mm strength 90% with x-symmetry, keep walls >= 1.2mm",
                    "expected_kind": "clay",
                    "mesh_kind": "sphere",
                    "stroke": [(0.009, -0.0195, 0.028), (0.012, -0.0180, 0.022), (0.009, -0.0195, 0.016)],
                    "inward": False,
                    "depth_mm": 3.6,
                    "thin_probe_inward": False,
                },
            ]

            for sp in sculpt_specs:
                prog = compile_omni_brush_prompt(sp["prompt"])
                assert prog.brush_kind == sp["expected_kind"], f"{sp['id']}: expected {sp['expected_kind']}, got {prog.brush_kind}"
                if sp["mesh_kind"] == "sphere":
                    obj = _make_hires_sphere(sp["id"], mats["clay"], radius_m=0.022, subdivs=5, center_z=0.022)
                    cam_loc, cam_tgt, lens = SPHERE_CAM
                elif sp["mesh_kind"] == "ridge_plate":
                    obj = _make_hires_plate(sp["id"], mats["clay"], add_ridge=True)
                    cam_loc, cam_tgt, lens = PLATE_CAM
                elif sp["mesh_kind"] == "bumpy_plate":
                    obj = _make_hires_plate(sp["id"], mats["clay"], add_bumps=True)
                    cam_loc, cam_tgt, lens = PLATE_CAM
                else:
                    obj = _make_hires_plate(sp["id"], mats["clay"])
                    cam_loc, cam_tgt, lens = PLATE_CAM

                before_coords = [(v.co.x, v.co.y, v.co.z) for v in obj.data.vertices]
                b_png = _render_objs(stage_ctx, [obj], TILES_DIR / f"{sp['id']}_before.png", cam_loc=cam_loc, cam_target=cam_tgt, lens=lens)

                res = apply_wall_guarded_sculpt_stroke(
                    obj,
                    stroke_points_world=sp["stroke"],
                    program=prog,
                    inward=sp["inward"],
                    depth_mm=sp["depth_mm"],
                    ledger=ledger,
                )
                assert res.ok and res.accepted, f"{sp['id']} failed: {res}"
                assert res.after_audit["manifold"] and res.after_audit["watertight"], f"{sp['id']} broke manifold"

                vdeltas = _measure_vertex_deltas_mm(obj, before_coords)
                assert vdeltas["moved_verts"] > 20 and vdeltas["max_delta_mm"] > 0.25, f"{sp['id']} negligible displacement: {vdeltas}"
                if sp["id"] == "09_symmetry_x":
                    assert res.metrics.get("pos_x_moved_verts", 0) > 20 and res.metrics.get("neg_x_moved_verts", 0) > 20, (
                        f"Symmetry-X failed bilateral displacement: {res.metrics}"
                    )
                if sp["id"] == "08_mask_thicken":
                    assert res.metrics.get("unmasked_max_disp_mm", 99.0) == 0.0

                a_png = _render_objs(stage_ctx, [obj], TILES_DIR / f"{sp['id']}_after.png", cam_loc=cam_loc, cam_target=cam_tgt, lens=lens)
                _delete_objs([obj])

                # Live thin-wall floor guard probe (>= 1.2 mm) on a thin 2.5 mm plate
                probe_prog = compile_omni_brush_prompt(sp["prompt"])
                thin_probe = _run_thin_wall_guard_probe(
                    probe_prog,
                    inward=sp["thin_probe_inward"],
                    depth_mm=5.0,
                    drag_vec=sp.get("thin_probe_drag"),
                )
                matrix_entries.append(
                    {
                        "id": sp["id"],
                        "title": sp["title"],
                        "category": sp["category"],
                        "prompt": sp["prompt"],
                        "compiled_kind": prog.brush_kind,
                        "before_png": b_png,
                        "after_png": a_png,
                        "vertex_deltas": vdeltas,
                        "before_mesh_stats": _compact_mesh_stats(res.before_audit),
                        "after_mesh_stats": _compact_mesh_stats(res.after_audit),
                        "volume_before_cm3": res.before_audit["volume_cm3"],
                        "volume_after_cm3": res.after_audit["volume_cm3"],
                        "volume_delta_cm3": round(res.after_audit["volume_cm3"] - res.before_audit["volume_cm3"], 4),
                        "manifold": res.after_audit["manifold"],
                        "watertight": res.after_audit["watertight"],
                        "min_wall_after_mm": res.after_audit["min_wall_mm"],
                        "thin_wall_guard_probe": thin_probe,
                        "metrics": res.metrics,
                        "checkpoint_id": res.checkpoint_id,
                    }
                )

            # =====================================================================
            # CATEGORY 2: ALL 6 MESHMIXER SURGERY BRUSHES (LIVE + CUTAWAYS)
            # =====================================================================

            # 10. Hollow + Drain (cutaway visualization showing 2.0 mm wall + 3.5 mm chamfered drain bore)
            p_hol = compile_omni_brush_prompt("hollow to 2.0mm wall with 3.5mm drain hole at base")
            assert p_hol.brush_kind == "hollow_drain"
            o_hol = _make_sculpt_pedestal("10_hollow_drain", mats["clay"], radius_m=0.019, height_m=0.044)
            b_png = _render_objs(stage_ctx, [o_hol], TILES_DIR / "10_hollow_drain_before.png", cam_loc=PEDESTAL_CAM[0], cam_target=PEDESTAL_CAM[1], lens=PEDESTAL_CAM[2])
            r_hol = brush_hollow_and_drain(o_hol, wall_mm=p_hol.wall_mm, drain_hole_diameter_mm=p_hol.drain_hole_diameter_mm, ledger=ledger)
            assert r_hol.ok and r_hol.after_audit["manifold"] and r_hol.after_audit["watertight"]
            # Render cutaway visualization clone (after verifying intact watertight shell!)
            o_hol_cut = _clone_cutaway(o_hol, mats["clay"], cut_y=0.0)
            a_png = _render_objs(stage_ctx, [o_hol_cut], TILES_DIR / "10_hollow_drain_after.png", cam_loc=(0.015, -0.092, 0.040), cam_target=(0.0, 0.0, 0.021), lens=66.0)
            _delete_objs([o_hol, o_hol_cut])
            matrix_entries.append(
                {
                    "id": "10_hollow_drain",
                    "title": "10. Hollow + Drain (Cutaway)",
                    "category": "Surgery",
                    "prompt": p_hol.raw_prompt,
                    "compiled_kind": p_hol.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "before_mesh_stats": _compact_mesh_stats(r_hol.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_hol.after_audit),
                    "volume_before_cm3": r_hol.before_audit["volume_cm3"],
                    "volume_after_cm3": r_hol.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_hol.after_audit["volume_cm3"] - r_hol.before_audit["volume_cm3"], 4),
                    "manifold": r_hol.after_audit["manifold"],
                    "watertight": r_hol.after_audit["watertight"],
                    "min_wall_after_mm": r_hol.after_audit["min_wall_mm"],
                    "metrics": r_hol.metrics,
                    "checkpoint_id": r_hol.checkpoint_id,
                }
            )

            # 11. Keyed Cut & Peg (cross-section render clearly showing 6.0mm peg + 6.44mm socket + 0.22mm clearance!)
            p_cut = compile_omni_brush_prompt("keyed cut at z=22mm with 6mm peg and 0.22mm clearance")
            assert p_cut.brush_kind == "keyed_cut_peg"
            o_cut = _make_sculpt_pedestal("11_keyed_cut_peg", mats["clay"], radius_m=0.019, height_m=0.044)
            b_png = _render_objs(stage_ctx, [o_cut], TILES_DIR / "11_keyed_cut_peg_before.png", cam_loc=PEDESTAL_CAM[0], cam_target=PEDESTAL_CAM[1], lens=PEDESTAL_CAM[2])
            r_cut = brush_keyed_cut_and_peg(
                o_cut,
                cut_plane_z_mm=p_cut.cut_plane_z_mm,
                peg_diameter_mm=p_cut.peg_diameter_mm,
                peg_height_mm=6.0,
                clearance_mm=p_cut.clearance_mm,
                ledger=ledger,
            )
            assert r_cut.ok and r_cut.after_audit["manifold"] and r_cut.after_audit["watertight"]
            low_o = bpy.data.objects[r_cut.created_objects[0]]
            up_o = bpy.data.objects[r_cut.created_objects[1]]
            # Cross-section cutaway of BOTH halves with upper half lifted +2.2 mm so peg + socket clearance is unmistakable
            low_cut = _clone_cutaway(low_o, mats["clay"], cut_y=0.0)
            up_cut = _clone_cutaway(up_o, mats["upper"], cut_y=0.0)
            up_cut.location.z += 0.0022
            a_png = _render_objs(stage_ctx, [low_cut, up_cut], TILES_DIR / "11_keyed_cut_peg_after.png", cam_loc=(0.010, -0.082, 0.032), cam_target=(0.0, 0.0, 0.023), lens=74.0)
            _delete_objs([o_cut, low_o, up_o, low_cut, up_cut])
            matrix_entries.append(
                {
                    "id": "11_keyed_cut_peg",
                    "title": "11. Keyed Cut & Peg (Section)",
                    "category": "Surgery",
                    "prompt": p_cut.raw_prompt,
                    "compiled_kind": p_cut.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "before_mesh_stats": _compact_mesh_stats(r_cut.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_cut.after_audit),
                    "volume_before_cm3": r_cut.before_audit["volume_cm3"],
                    "volume_after_cm3": round(
                        r_cut.metrics["lower_audit"]["volume_cm3"] + r_cut.metrics["upper_audit"]["volume_cm3"], 4
                    ),
                    "volume_delta_cm3": round(
                        r_cut.metrics["lower_audit"]["volume_cm3"] + r_cut.metrics["upper_audit"]["volume_cm3"] - r_cut.before_audit["volume_cm3"],
                        4,
                    ),
                    "manifold": r_cut.after_audit["manifold"],
                    "watertight": r_cut.after_audit["watertight"],
                    "min_wall_after_mm": r_cut.after_audit.get("min_wall_mm"),
                    "metrics": {k: v for k, v in r_cut.metrics.items() if k not in ("lower_audit", "upper_audit")},
                    "checkpoint_id": r_cut.checkpoint_id,
                }
            )

            # 12. Support-Scar Heal (zoomed raking-light macro before/after)
            p_scar = compile_omni_brush_prompt("heal support scars radius 10mm")
            assert p_scar.brush_kind == "scar_heal"
            o_scar = _make_hires_plate("12_scar_heal", mats["clay"], add_scars=True)
            before_coords = [(v.co.x, v.co.y, v.co.z) for v in o_scar.data.vertices]
            SCAR_CAM = ((0.0, -0.044, 0.030), (0.0, 0.0, 0.0075), 82.0)
            b_png = _render_objs(stage_ctx, [o_scar], TILES_DIR / "12_scar_heal_before.png", cam_loc=SCAR_CAM[0], cam_target=SCAR_CAM[1], lens=SCAR_CAM[2])
            r_scar = brush_support_scar_heal(o_scar, scar_center_world=(0.0, 0.0, 0.008), radius_mm=12.0, iterations=24, ledger=ledger)
            assert r_scar.ok and r_scar.metrics["roughness_reduction_pct"] > 30.0, f"Scar heal low reduction: {r_scar.metrics}"
            vdeltas = _measure_vertex_deltas_mm(o_scar, before_coords)
            a_png = _render_objs(stage_ctx, [o_scar], TILES_DIR / "12_scar_heal_after.png", cam_loc=SCAR_CAM[0], cam_target=SCAR_CAM[1], lens=SCAR_CAM[2])
            _delete_objs([o_scar])
            matrix_entries.append(
                {
                    "id": "12_scar_heal",
                    "title": "12. Support-Scar Heal (Zoom)",
                    "category": "Surgery",
                    "prompt": p_scar.raw_prompt,
                    "compiled_kind": p_scar.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "vertex_deltas": vdeltas,
                    "before_mesh_stats": _compact_mesh_stats(r_scar.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_scar.after_audit),
                    "volume_before_cm3": r_scar.before_audit["volume_cm3"],
                    "volume_after_cm3": r_scar.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_scar.after_audit["volume_cm3"] - r_scar.before_audit["volume_cm3"], 4),
                    "manifold": r_scar.after_audit["manifold"],
                    "watertight": r_scar.after_audit["watertight"],
                    "min_wall_after_mm": r_scar.after_audit.get("min_wall_mm"),
                    "metrics": r_scar.metrics,
                    "checkpoint_id": r_scar.checkpoint_id,
                }
            )

            # 13. Inspector Auto-Repair (2 floating detached islands + torn open face holes -> 1 watertight shell)
            p_ins = compile_omni_brush_prompt("inspector auto-repair floating islands and open tears")
            assert p_ins.brush_kind == "inspector_repair"
            o_ins = _make_hires_sphere("13_inspector_repair", mats["clay"], radius_m=0.017, subdivs=3, center_z=0.018)
            bm_i = bmesh.new()
            bm_i.from_mesh(o_ins.data)
            # Punch visible open tear on front-upper face
            tear_faces = [f for f in bm_i.faces if f.calc_center_median().y < -0.011 and f.calc_center_median().z > 0.018][:6]
            bmesh.ops.delete(bm_i, geom=tear_faces, context="FACES")
            # Add 2 visible detached floating islands orbiting nearby
            bmesh.ops.create_icosphere(bm_i, subdivisions=2, radius=0.0042, matrix=Matrix.Translation((0.023, -0.006, 0.032)))
            bmesh.ops.create_icosphere(bm_i, subdivisions=2, radius=0.0036, matrix=Matrix.Translation((-0.022, -0.005, 0.029)))
            bm_i.to_mesh(o_ins.data)
            o_ins.data.update()
            bm_i.free()
            _set_mat(o_ins, mats["clay"], smooth=False)
            b_png = _render_objs(stage_ctx, [o_ins], TILES_DIR / "13_inspector_repair_before.png", cam_loc=(0.0, -0.098, 0.042), cam_target=(0.0, 0.0, 0.022), lens=62.0)
            r_ins = brush_inspector_auto_repair(o_ins, ledger=ledger)
            assert r_ins.ok and r_ins.after_audit["manifold"] and r_ins.after_audit["watertight"]
            assert r_ins.metrics["removed_islands"] == 2 and r_ins.metrics["filled_boundary_edges"] > 0
            a_png = _render_objs(stage_ctx, [o_ins], TILES_DIR / "13_inspector_repair_after.png", cam_loc=(0.0, -0.098, 0.042), cam_target=(0.0, 0.0, 0.022), lens=62.0)
            _delete_objs([o_ins])
            matrix_entries.append(
                {
                    "id": "13_inspector_repair",
                    "title": "13. Inspector Auto-Repair",
                    "category": "Surgery",
                    "prompt": p_ins.raw_prompt,
                    "compiled_kind": p_ins.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "before_watertight": r_ins.before_audit["watertight"],
                    "before_islands": r_ins.before_audit["floating_island_count"],
                    "before_mesh_stats": _compact_mesh_stats(r_ins.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_ins.after_audit),
                    "volume_before_cm3": r_ins.before_audit["volume_cm3"],
                    "volume_after_cm3": r_ins.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_ins.after_audit["volume_cm3"] - r_ins.before_audit["volume_cm3"], 4),
                    "manifold": r_ins.after_audit["manifold"],
                    "watertight": r_ins.after_audit["watertight"],
                    "min_wall_after_mm": r_ins.after_audit.get("min_wall_mm"),
                    "metrics": r_ins.metrics,
                    "checkpoint_id": r_ins.checkpoint_id,
                }
            )

            # 14. Kitbash Stamp-Weld (boss_rivet + spike_stud + lug_bracket oriented on curved dome)
            p_kb = compile_omni_brush_prompt("kitbash stamp spike stud radius 4.5mm")
            assert p_kb.brush_kind == "kitbash_stamp"
            o_kb = _make_hires_sphere("14_kitbash_stamp", mats["clay"], radius_m=0.020, subdivs=4, center_z=0.020)
            b_png = _render_objs(stage_ctx, [o_kb], TILES_DIR / "14_kitbash_stamp_before.png", cam_loc=SPHERE_CAM[0], cam_target=SPHERE_CAM[1], lens=SPHERE_CAM[2])
            vol_before_kb = audit_bmesh_object(o_kb)["volume_cm3"]
            r_kb1 = brush_kitbash_stamp_weld(o_kb, stamp_location_world=(0.0, -0.017, 0.030), stamp_normal_world=(0.0, -0.85, 0.52), stamp_radius_mm=4.5, stamp_primitive="spike_stud", ledger=ledger)
            r_kb2 = brush_kitbash_stamp_weld(o_kb, stamp_location_world=(-0.012, -0.015, 0.022), stamp_normal_world=(-0.60, -0.78, 0.12), stamp_radius_mm=4.0, stamp_primitive="boss_rivet", ledger=ledger)
            r_kb3 = brush_kitbash_stamp_weld(o_kb, stamp_location_world=(0.012, -0.015, 0.022), stamp_normal_world=(0.60, -0.78, 0.12), stamp_radius_mm=4.0, stamp_primitive="lug_bracket", ledger=ledger)
            assert r_kb1.ok and r_kb2.ok and r_kb3.ok and r_kb3.after_audit["manifold"] and r_kb3.after_audit["watertight"]
            a_png = _render_objs(stage_ctx, [o_kb], TILES_DIR / "14_kitbash_stamp_after.png", cam_loc=SPHERE_CAM[0], cam_target=SPHERE_CAM[1], lens=SPHERE_CAM[2])
            _delete_objs([o_kb])
            matrix_entries.append(
                {
                    "id": "14_kitbash_stamp",
                    "title": "14. Kitbash Stamp-Weld",
                    "category": "Surgery",
                    "prompt": p_kb.raw_prompt,
                    "compiled_kind": p_kb.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "before_mesh_stats": _compact_mesh_stats(r_kb1.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_kb3.after_audit),
                    "volume_before_cm3": vol_before_kb,
                    "volume_after_cm3": r_kb3.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_kb3.after_audit["volume_cm3"] - vol_before_kb, 4),
                    "manifold": r_kb3.after_audit["manifold"],
                    "watertight": r_kb3.after_audit["watertight"],
                    "min_wall_after_mm": r_kb3.after_audit.get("min_wall_mm"),
                    "metrics": {"primitives_welded": ["spike_stud", "boss_rivet", "lug_bracket"], "component_count": r_kb3.after_audit["component_count"]},
                    "checkpoint_id": r_kb3.checkpoint_id,
                }
            )

            # 15. Local Masked TRELLIS Weld (live out-of-process MIT trellis_server.py HTTP loopback, 0 GPUs)
            p_tr = compile_omni_brush_prompt("masked trellis grow gothic crest detail")
            assert p_tr.brush_kind == "masked_trellis_weld"
            o_tr = _make_sculpt_pedestal("15_masked_trellis_weld", mats["clay"], radius_m=0.017, height_m=0.026)
            b_png = _render_objs(stage_ctx, [o_tr], TILES_DIR / "15_masked_trellis_weld_before.png", cam_loc=(0.0, -0.094, 0.040), cam_target=(0.0, 0.0, 0.021), lens=64.0)
            r_tr = brush_local_masked_trellis_weld(
                o_tr,
                region_center_world=(0.0, 0.0, 0.026),
                region_height_mm=16.0,
                prompt="gothic dragon crest relief",
                client=client,
                ledger=ledger,
                work_dir=OUT_DIR / "trellis_weld_work",
                discovery_path=trellis_disc,
                seed=77,
                extra_worker_params={"dry_run_profile": "clean"},
            )
            assert r_tr.ok and r_tr.after_audit["manifold"] and r_tr.after_audit["watertight"]
            a_png = _render_objs(stage_ctx, [o_tr], TILES_DIR / "15_masked_trellis_weld_after.png", cam_loc=(0.0, -0.094, 0.040), cam_target=(0.0, 0.0, 0.021), lens=64.0)
            _delete_objs([o_tr])
            matrix_entries.append(
                {
                    "id": "15_masked_trellis_weld",
                    "title": "15. Masked TRELLIS Weld (Dry-Run Worker)",
                    "category": "Surgery",
                    "execution_backend": "local_trellis_server_dry_run_http_loopback_0_gpus",
                    "prompt": p_tr.raw_prompt,
                    "compiled_kind": p_tr.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "before_mesh_stats": _compact_mesh_stats(r_tr.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_tr.after_audit),
                    "volume_before_cm3": r_tr.before_audit["volume_cm3"],
                    "volume_after_cm3": r_tr.after_audit["volume_cm3"],
                    "volume_delta_cm3": r_tr.metrics["volume_delta_cm3"],
                    "manifold": r_tr.after_audit["manifold"],
                    "watertight": r_tr.after_audit["watertight"],
                    "min_wall_after_mm": r_tr.after_audit.get("min_wall_mm"),
                    "metrics": r_tr.metrics,
                    "checkpoint_id": r_tr.checkpoint_id,
                }
            )

            # =====================================================================
            # CATEGORY 3: ALL 3 ALPHA BRUSHES (PROMPT STAMP, SEAMLESS RAKE, PHOTO)
            # =====================================================================

            # 16. Prompt-to-Alpha Stamp (Mode A, 0.0 border, Non-Color Blender Brush bound)
            p_as = compile_omni_brush_prompt("make my brush a stamp alpha of overlapping dragon scales, keep walls >= 1.2mm")
            assert p_as.brush_kind == "sculpt_alpha" and p_as.alpha_mode == "stamp"
            o_as = _make_hires_plate("16_prompt_alpha_stamp", mats["clay"], cuts=48)
            before_coords = [(v.co.x, v.co.y, v.co.z) for v in o_as.data.vertices]
            b_png = _render_objs(stage_ctx, [o_as], TILES_DIR / "16_prompt_alpha_stamp_before.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2])
            a_stamp, a_prov = synthesize_or_convert_sculpt_alpha(
                prompt="overlapping dragon scales",
                alpha_library_dir=alpha_lib,
                mode="stamp",
                midlevel=0.0,
                client=client,
                size=128,
                seed=7,
                ledger=ledger,
            )
            bind_info = bind_sculpt_alpha_to_blender_brush(a_stamp, brush_name="AtlasMatrixStamp")
            r_as = apply_sculpt_alpha_stamp(o_as, alpha=a_stamp, center_world=(0.0, 0.0, 0.008), radius_mm=15.0, amplitude_mm=2.2, min_wall_floor_mm=1.2, ledger=ledger)
            assert r_as.ok and a_stamp.border_max_error == 0.0 and r_as.metrics["max_border_displacement_mm"] == 0.0
            assert r_as.after_audit["min_wall_mm"] is not None and float(r_as.after_audit["min_wall_mm"]) >= 1.2 - 1e-3
            vdeltas = _measure_vertex_deltas_mm(o_as, before_coords)
            a_png = _render_objs(stage_ctx, [o_as], TILES_DIR / "16_prompt_alpha_stamp_after.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2])
            _delete_objs([o_as])
            matrix_entries.append(
                {
                    "id": "16_prompt_alpha_stamp",
                    "title": "16. Prompt-to-Alpha Stamp (Mock IPC Server)",
                    "category": "Alpha",
                    "execution_backend": "local_mock_ipc_http_server_0_gpus",
                    "prompt": p_as.raw_prompt,
                    "compiled_kind": p_as.brush_kind,
                    "before_png": b_png,
                    "after_png": a_png,
                    "vertex_deltas": vdeltas,
                    "before_mesh_stats": _compact_mesh_stats(r_as.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_as.after_audit),
                    "volume_before_cm3": r_as.before_audit["volume_cm3"],
                    "volume_after_cm3": r_as.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_as.after_audit["volume_cm3"] - r_as.before_audit["volume_cm3"], 4),
                    "manifold": r_as.after_audit["manifold"],
                    "watertight": r_as.after_audit["watertight"],
                    "min_wall_after_mm": r_as.after_audit.get("min_wall_mm"),
                    "metrics": {**r_as.metrics, "border_max_error": a_stamp.border_max_error, "unique_u16_levels": a_stamp.unique_u16_levels, "brush_bind": bind_info},
                    "checkpoint_id": r_as.checkpoint_id,
                }
            )

            # 17. Seamless Rake / Tile Stroke (Mode B, 0.0 seam, dragged along curved 7-point path!)
            p_ar = compile_omni_brush_prompt("make my brush a seamless rake tile alpha of battle-damaged chainmail, keep walls >= 1.2mm")
            assert p_ar.brush_kind == "sculpt_alpha" and p_ar.alpha_mode == "rake"
            o_ar = _make_hires_plate("17_seamless_alpha_rake", mats["clay"], cuts=48)
            before_coords = [(v.co.x, v.co.y, v.co.z) for v in o_ar.data.vertices]
            b_png = _render_objs(stage_ctx, [o_ar], TILES_DIR / "17_seamless_alpha_rake_before.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2])
            a_rake, _rp = synthesize_or_convert_sculpt_alpha(
                prompt="battle-damaged chainmail",
                alpha_library_dir=alpha_lib,
                mode="rake",
                midlevel=0.0,
                client=client,
                size=128,
                seed=19,
                ledger=ledger,
            )
            bind_rake = bind_sculpt_alpha_to_blender_brush(a_rake, brush_name="AtlasMatrixRake")
            rake_curve = [
                (-0.015, -0.008, 0.008),
                (-0.010, -0.002, 0.008),
                (-0.005, 0.003, 0.008),
                (0.000, 0.005, 0.008),
                (0.005, 0.003, 0.008),
                (0.010, -0.002, 0.008),
                (0.015, -0.008, 0.008),
            ]
            r_ar = apply_sculpt_alpha_rake_stroke(
                o_ar, alpha=a_rake, stroke_points_world=rake_curve, radius_mm=8.5, tile_pitch_mm=8.0, amplitude_mm=2.0, min_wall_floor_mm=1.2, ledger=ledger
            )
            assert r_ar.ok and a_rake.seam_max_diff == 0.0 and r_ar.metrics["affected_verts"] > 100
            assert r_ar.after_audit["min_wall_mm"] is not None and float(r_ar.after_audit["min_wall_mm"]) >= 1.2 - 1e-3, (
                f"Alpha rake violated >=1.2mm wall floor: {r_ar.after_audit['min_wall_mm']}"
            )
            vdeltas = _measure_vertex_deltas_mm(o_ar, before_coords)
            assert abs(vdeltas["max_delta_mm"] - r_ar.metrics["max_displacement_mm"]) <= 0.002, (
                f"Rake displacement metric drift: actual={vdeltas['max_delta_mm']} vs reported={r_ar.metrics['max_displacement_mm']}"
            )
            a_png = _render_objs(stage_ctx, [o_ar], TILES_DIR / "17_seamless_alpha_rake_after.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2])
            _delete_objs([o_ar])
            matrix_entries.append(
                {
                    "id": "17_seamless_alpha_rake",
                    "title": "17. Seamless Alpha Rake (Mock IPC Server)",
                    "category": "Alpha",
                    "execution_backend": "local_mock_ipc_http_server_0_gpus",
                    "prompt": p_ar.raw_prompt,
                    "compiled_kind": "sculpt_alpha_rake",
                    "before_png": b_png,
                    "after_png": a_png,
                    "vertex_deltas": vdeltas,
                    "before_mesh_stats": _compact_mesh_stats(r_ar.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_ar.after_audit),
                    "volume_before_cm3": r_ar.before_audit["volume_cm3"],
                    "volume_after_cm3": r_ar.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_ar.after_audit["volume_cm3"] - r_ar.before_audit["volume_cm3"], 4),
                    "manifold": r_ar.after_audit["manifold"],
                    "watertight": r_ar.after_audit["watertight"],
                    "min_wall_after_mm": r_ar.after_audit.get("min_wall_mm"),
                    "metrics": {**r_ar.metrics, "brush_bind": bind_rake},
                    "checkpoint_id": r_ar.checkpoint_id,
                }
            )

            # 18. Photo-to-Alpha (De-Lit Real Directional Gradient Photo Stamped Live)
            photo_path = _create_directional_shadow_photo_png(OUT_DIR / "directional_shadow_emblem_photo.png", size=128)
            _pw, _ph, _pbd, _pct, raw_photo_grid = decode_png_luminance(photo_path.read_bytes())
            delit_grid = delight_photo_highpass(raw_photo_grid)

            def _lr_grad(g: list[list[float]]) -> float:
                h_n, w_n = len(g), len(g[0])
                left = sum(g[y][x] for y in range(h_n) for x in range(w_n // 4)) / (h_n * (w_n // 4))
                right = sum(g[y][x] for y in range(h_n) for x in range(3 * w_n // 4, w_n)) / (h_n * (w_n - 3 * w_n // 4))
                return abs(right - left)

            grad_before = _lr_grad(raw_photo_grid)
            grad_after = _lr_grad(delit_grid)
            shadow_reduction_pct = round(100.0 * (grad_before - grad_after) / max(grad_before, 1e-9), 2)

            o_ap = _make_hires_plate("18_photo_to_alpha", mats["clay"], cuts=48)
            before_coords = [(v.co.x, v.co.y, v.co.z) for v in o_ap.data.vertices]
            b_png = _render_objs(stage_ctx, [o_ap], TILES_DIR / "18_photo_to_alpha_before.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2])
            a_photo, p_prov = synthesize_or_convert_sculpt_alpha(
                prompt="heraldic crest from shadow photo",
                alpha_library_dir=alpha_lib,
                mode="stamp",
                midlevel=0.0,
                photo_path=photo_path,
                client=None,
                prefer_neural_ipc=False,
                size=128,
                seed=23,
                ledger=ledger,
            )
            bind_photo = bind_sculpt_alpha_to_blender_brush(a_photo, brush_name="AtlasMatrixPhoto")
            r_ap = apply_sculpt_alpha_stamp(o_ap, alpha=a_photo, center_world=(0.0, 0.0, 0.008), radius_mm=15.0, amplitude_mm=2.2, min_wall_floor_mm=1.2, ledger=ledger)
            assert r_ap.ok and a_photo.border_max_error == 0.0 and shadow_reduction_pct >= 70.0, (
                f"Photo-to-Alpha check failed: ok={r_ap.ok}, border={a_photo.border_max_error}, shadow_red={shadow_reduction_pct}"
            )
            vdeltas = _measure_vertex_deltas_mm(o_ap, before_coords)
            a_png = _render_objs(stage_ctx, [o_ap], TILES_DIR / "18_photo_to_alpha_after.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2])
            _delete_objs([o_ap])
            matrix_entries.append(
                {
                    "id": "18_photo_to_alpha",
                    "title": "18. Photo-to-Alpha (De-Lit)",
                    "category": "Alpha",
                    "prompt": f"make brush alpha from photo {photo_path}",
                    "compiled_kind": "sculpt_alpha_photo",
                    "before_png": b_png,
                    "after_png": a_png,
                    "vertex_deltas": vdeltas,
                    "before_mesh_stats": _compact_mesh_stats(r_ap.before_audit),
                    "after_mesh_stats": _compact_mesh_stats(r_ap.after_audit),
                    "volume_before_cm3": r_ap.before_audit["volume_cm3"],
                    "volume_after_cm3": r_ap.after_audit["volume_cm3"],
                    "volume_delta_cm3": round(r_ap.after_audit["volume_cm3"] - r_ap.before_audit["volume_cm3"], 4),
                    "manifold": r_ap.after_audit["manifold"],
                    "watertight": r_ap.after_audit["watertight"],
                    "min_wall_after_mm": r_ap.after_audit.get("min_wall_mm"),
                    "metrics": {
                        **r_ap.metrics,
                        "shadow_gradient_before": round(grad_before, 4),
                        "shadow_gradient_after": round(grad_after, 4),
                        "shadow_gradient_reduction_pct": shadow_reduction_pct,
                        "border_max_error": a_photo.border_max_error,
                        "photo_path": str(photo_path),
                        "brush_bind": bind_photo,
                    },
                    "checkpoint_id": r_ap.checkpoint_id,
                }
            )

            # =====================================================================
            # CATEGORY 4: UNCERTAINTY-GATED MULTI-CANDIDATE FORKING (OWNER ADD-ON)
            # =====================================================================
            explicit_fast_paths = []
            for ep in (
                "hollow 2mm with 3mm drain holes",
                "smooth brush radius 6mm, keep walls >= 1.2mm",
            ):
                ep_prop = compile_omni_brush_candidates(ep)
                assert not ep_prop.forked and ep_prop.assessment.confidence >= 0.85 and len(ep_prop.candidates) == 1
                explicit_fast_paths.append(ep_prop.to_dict())

            weird_prompts = [
                (
                    "w1_melted_wax",
                    "melted gothic wax dripping off rusty iron",
                    [(-0.008, 0.010, 0.008), (-0.006, 0.001, 0.008), (-0.005, -0.009, 0.008), (0.006, 0.008, 0.008), (0.007, -0.006, 0.008)],
                ),
                (
                    "w2_cyber_organic",
                    "make it chunky cyber-organic for 28mm",
                    [(-0.012, -0.006, 0.008), (-0.004, 0.004, 0.008), (0.004, -0.004, 0.008), (0.012, 0.006, 0.008)],
                ),
                (
                    "w3_beat_up_cape",
                    "beat up the cape dramatically",
                    [(-0.013, 0.008, 0.008), (-0.003, 0.001, 0.008), (0.006, -0.006, 0.008), (0.013, -0.010, 0.008)],
                ),
                (
                    "w4_squish_crispy",
                    "squish like old clay but keep armor crispy",
                    [(-0.012, -0.001, 0.008), (0.0, 0.004, 0.008), (0.012, -0.001, 0.008)],
                ),
                (
                    "w5_eldritch_barnacles",
                    "corrupted eldritch barnacles creeping over ancient bronze",
                    [(-0.012, -0.008, 0.008), (-0.004, -0.002, 0.008), (0.003, 0.005, 0.008), (0.011, 0.009, 0.008)],
                ),
            ]
            weird_results: list[dict[str, Any]] = []

            for w_idx, (wid, wprompt, weird_stroke) in enumerate(weird_prompts, start=1):
                prop = compile_omni_brush_candidates(wprompt)
                assert prop.forked and prop.assessment.confidence < 0.85 and len(prop.candidates) == 3

                # Render standardized Before swatch once
                base_patch = _make_hires_plate(f"{wid}_before", mats["clay"], cuts=36)
                before_png = _render_objs(stage_ctx, [base_patch], SWATCH_DIR / f"{wid}_before.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2], width=240, height=220)
                _delete_objs([base_patch])

                cand_runs: list[dict[str, Any]] = []
                for cand in prop.candidates:
                    p_obj = _make_hires_plate(f"{wid}_{cand.slot}", mats["clay"], cuts=36)
                    b_coords = [(v.co.x, v.co.y, v.co.z) for v in p_obj.data.vertices]
                    vol_0 = audit_bmesh_object(p_obj)["volume_cm3"]
                    cres = apply_fork_candidate_to_patch(
                        p_obj,
                        cand,
                        stroke_points_world=weird_stroke,
                        alpha_library_dir=alpha_lib / "weird_swatches",
                        seed=100 + w_idx * 17,
                        ledger=ledger,
                    )
                    assert cres["ok"] and cres["after_audit"]["manifold"] and cres["after_audit"]["watertight"]
                    vdel = _measure_vertex_deltas_mm(p_obj, b_coords)
                    spng = _render_objs(stage_ctx, [p_obj], SWATCH_DIR / f"{wid}_cand_{cand.slot}.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2], width=240, height=220)
                    _delete_objs([p_obj])
                    cand_runs.append(
                        {
                            "slot": cand.slot,
                            "label": cand.label,
                            "mechanism_family": cand.mechanism_family,
                            "rationale": cand.rationale,
                            "swatch_png": spng,
                            "vertex_deltas": vdel,
                            "volume_delta_cm3": round(cres["after_audit"]["volume_cm3"] - vol_0, 4),
                            "manifold": cres["after_audit"]["manifold"],
                            "watertight": cres["after_audit"]["watertight"],
                            "min_wall_after_mm": cres["after_audit"]["min_wall_mm"],
                        }
                    )

                # Also execute Blend A+B live swatch (and Discard exact SHA-256 rollback proof on prompt 1!)
                blend_obj = _make_hires_plate(f"{wid}_blend_AB", mats["clay"], cuts=36)
                b_vol0 = audit_bmesh_object(blend_obj)["volume_cm3"]
                blend_res = apply_fork_selection(
                    blend_obj,
                    prop,
                    action="blend_AB",
                    stroke_points_world=weird_stroke,
                    alpha_library_dir=alpha_lib / "weird_swatches",
                    seed=100 + w_idx * 17,
                    ledger=ledger,
                )
                assert blend_res["ok"] and blend_res["after_audit"]["manifold"] and blend_res["after_audit"]["watertight"]
                blend_png = _render_objs(stage_ctx, [blend_obj], SWATCH_DIR / f"{wid}_blend_AB.png", cam_loc=PLATE_CAM[0], cam_target=PLATE_CAM[1], lens=PLATE_CAM[2], width=240, height=220)
                _delete_objs([blend_obj])

                discard_proof = None
                if w_idx == 1:
                    disc_obj = _make_hires_plate(f"{wid}_discard_test", mats["clay"], cuts=32)
                    discard_proof = apply_fork_selection(
                        disc_obj,
                        prop,
                        action="discard",
                        stroke_points_world=weird_stroke,
                        alpha_library_dir=alpha_lib / "weird_swatches",
                        seed=101,
                        ledger=ledger,
                    )
                    assert discard_proof["ok"] and discard_proof["restored_exact"]
                    _delete_objs([disc_obj])

                weird_results.append(
                    {
                        "id": wid,
                        "prompt": wprompt,
                        "confidence": prop.assessment.confidence,
                        "forked": prop.forked,
                        "reason": prop.assessment.reason,
                        "before_png": before_png,
                        "candidates": cand_runs,
                        "blend_AB": {
                            "ok": blend_res["ok"],
                            "swatch_png": blend_png,
                            "volume_delta_cm3": round(blend_res["after_audit"]["volume_cm3"] - b_vol0, 4),
                            "manifold": blend_res["after_audit"]["manifold"],
                            "watertight": blend_res["after_audit"]["watertight"],
                        },
                        "discard_rollback_proof": discard_proof,
                    }
                )

            # TrellisBuildPlan uncertainty-gated hypothesis forking verification
            trellis_fork_checks = {
                "explicit_fast_path": plan_trellis_candidates(
                    "solid 75mm upright flat base manifold humanoid knight wall >= 1.2mm"
                ).to_dict(),
                "weird_fork_1": plan_trellis_candidates("melted gothic wax cathedral spider for 28mm").to_dict(),
                "weird_fork_2": plan_trellis_candidates("make it chunky cyber-organic relic").to_dict(),
            }
            assert not trellis_fork_checks["explicit_fast_path"]["forked"]
            assert trellis_fork_checks["weird_fork_1"]["forked"] and trellis_fork_checks["weird_fork_1"]["hypothesis_count"] == 3
            assert trellis_fork_checks["weird_fork_2"]["forked"] and trellis_fork_checks["weird_fork_2"]["hypothesis_count"] == 3

            chain_ok, chain_errs = ledger.verify_chain()
            assert chain_ok and not chain_errs, f"Verified Ledger chain broken: {chain_errs}"
            all_ckpts = ledger.list_checkpoints()
            ckpt_by_id = {c["id"]: c for c in all_ckpts}
            for entry in matrix_entries:
                cid = entry.get("checkpoint_id")
                ck = ckpt_by_id.get(cid) if cid else None
                if ck:
                    entry["checkpoint_chain_hash"] = ck.get("chain_hash")
                    entry["checkpoint_scene_sha256"] = ck.get("scene_sha256")
            ledger_summary = {
                "ok": chain_ok,
                "errors": chain_errs,
                "checkpoint_count": len(all_ckpts),
                "head_checkpoint_id": all_ckpts[-1]["id"] if all_ckpts else None,
                "head_chain_hash": all_ckpts[-1]["chain_hash"] if all_ckpts else None,
            }

        report = {
            "schema": "atlas-omni-brush-matrix/v1",
            "binary_version_line": CLI_CFG["binary_version"] or f"Atlas Forge {bpy.app.version_string}",
            "blender_version": bpy.app.version_string,
            "release_tarball_name": CLI_CFG["release_tarball"] or None,
            "release_tarball_sha256": CLI_CFG["bundle_sha256"] or None,
            "renderer": CLI_CFG["renderer"],
            "tile_display_size": "280x260",
            "swatch_display_size": "240x220",
            "captured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "gpu_used": 0,
            "brush_matrix_count": len(matrix_entries),
            "all_brushes_manifold": all(e["manifold"] and e["watertight"] for e in matrix_entries),
            "brushes": _rel_under_out(matrix_entries),
            "uncertainty_forking": _rel_under_out(
                {
                    "explicit_fast_paths": explicit_fast_paths,
                    "weird_prompt_count": len(weird_results),
                    "weird_prompts": weird_results,
                    "trellis_plan_forking": trellis_fork_checks,
                }
            ),
            "verified_ledger": ledger_summary,
        }
        rep_path = OUT_DIR / "omni_brush_full_matrix_report.json"
        atomic_write_json(rep_path, report)
        print("ATLAS_OMNI_BRUSH_FULL_MATRIX_PASS", f"brushes={len(matrix_entries)}", f"weird_prompts={len(weird_results)}", f"ledger_ckpts={ledger_summary['checkpoint_count']}")
        return 0
    finally:
        alpha_srv.shutdown()
        alpha_srv.server_close()
        trellis_proc.terminate()
        try:
            trellis_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            trellis_proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
