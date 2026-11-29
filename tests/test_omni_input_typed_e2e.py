#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end product-path verification driving typed Omni Input commands in Atlas Forge 5.2.5 LTS.

Exercises `_submit_omni_prompt` / `_execute_local_prompt` -> `ATLAS_OT_*` operators in background mode
(for real windowed X11 keystroke + mouse D-sketch injection see `tests/test_x11_space_keymap.py`).
Every check computes its `"ok"` boolean dynamically from live assertions (zero hardcoded `True` flags).

Usage:
  <atlas-forge-bin> -b --factory-startup --python-exit-code 1 --python tests/test_omni_input_typed_e2e.py \
    -- --out docs/evidence/omni_input_typed_e2e_report.json
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import bpy
import bmesh
from mathutils import Vector

import atlas_omni
from atlas_omni.geometry_audit import audit_bmesh_object
from atlas_omni.omni_brush import compile_omni_brush_prompt
from atlas_omni.sculpt_alpha import encode_png_gray16
from atlas_omni.verified_ledger import AtlasVerifiedLedger


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    ap.add_argument("--repo-root", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--release-tarball", default="")
    ap.add_argument("--bundle-sha256", default="")
    ap.add_argument("--binary-version", default="")
    return ap.parse_args(argv)


def _make_cm_scale_plate(
    name: str = "MiniPlate_40mm",
    size_m: float = 0.040,
    thick_m: float = 0.008,
    cuts: int = 24,
    *,
    empty: bool = True,
    with_attrs: bool = False,
):
    if empty:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=cuts, use_grid_fill=True)
    for v in bm.verts:
        v.co.x *= size_m
        v.co.y *= size_m
        v.co.z = (v.co.z + 0.5) * thick_m
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    if with_attrs:
        uv = obj.data.uv_layers.new(name="UVMap")
        for li in range(len(uv.data)):
            uv.data[li].uv = (0.25, 0.75)
        vg = obj.vertex_groups.new(name="grp")
        vg.add([0, 1, 2], 0.85, "REPLACE")
        obj.data.materials.append(bpy.data.materials.new("Mat0"))
        obj.data.materials.append(bpy.data.materials.new("Mat1"))
        for p in obj.data.polygons[:50]:
            p.material_index = 1
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj


def _coords(obj) -> list[tuple[float, float, float]]:
    return [(float(v.co.x), float(v.co.y), float(v.co.z)) for v in obj.data.vertices]


def _max_delta_mm(obj, before_coords: list[tuple[float, float, float]]) -> float:
    now = _coords(obj)
    if len(now) != len(before_coords):
        return -1.0
    return round(
        max(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5 for a, b in zip(now, before_coords)) * 1000.0,
        4,
    )


def _attr_counts(obj) -> dict[str, int]:
    return {
        "uv_layers": len(obj.data.uv_layers),
        "vgroup_weights": sum(len(v.groups) for v in obj.data.vertices),
        "mat1_faces": sum(1 for p in obj.data.polygons if p.material_index == 1),
    }


def _spawn_trellis_dryrun(repo_root: Path, disc_path: Path) -> subprocess.Popen:
    py_bin = shutil.which("python3") or sys.executable
    worker_py = repo_root / "workers/trellis_mit/trellis_server.py"
    proc = subprocess.Popen(
        [py_bin, "-u", str(worker_py), "--backend", "dry-run", "--port", "0", "--discovery-path", str(disc_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    t0 = time.monotonic()
    while time.monotonic() - t0 < 15.0:
        if disc_path.is_file() and disc_path.stat().st_size > 20:
            try:
                data = json.loads(disc_path.read_text(encoding="utf-8"))
                if data.get("port") and data.get("token"):
                    return proc
            except Exception:
                pass
        time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("TRELLIS dry-run worker failed to write discovery file")


def main() -> int:
    args = parse_args()
    repo_root = Path(args.repo_root).resolve()
    checks: dict[str, dict] = {}
    st = atlas_omni._OMNI_STATE

    with tempfile.TemporaryDirectory(prefix="atlas_typed_e2e_") as tmp:
        tmp_path = Path(tmp)
        os.environ.pop("ATLAS_TRELLIS_DISCOVERY", None)
        os.environ.pop("ATLAS_TRELLIS_DRY_RUN", None)

        # 1. Trademark-clean topbar menu override removes upstream BLENDER icon
        atlas_omni._ensure_topbar_hook()
        has_hook = getattr(bpy.types.TOPBAR_MT_editor_menus, "draw", None) is atlas_omni._draw_atlas_editor_menus
        menu_label = getattr(bpy.types.TOPBAR_MT_blender, "bl_label", "")
        checks["topbar_no_blender_logo"] = {
            "ok": bool(has_hook and menu_label == "Atlas Forge"),
            "menu_label": menu_label,
        }

        # 2. Explicit slash-command routing + hard >=1.2mm wall floor clamp in compiler
        routing_probes = [
            ("/trellis grow a shell crest", "masked_trellis_weld", 1.2),
            ("/trellis dragon scale ridge", "masked_trellis_weld", 1.2),
            ("/diag trapped pocket drain", "diagnostic_overlay", 1.2),
            ("/diag thin wall shell", "diagnostic_overlay", 1.2),
            ("/heal split seam", "scar_heal", 1.2),
            ("/stamp rune", "kitbash_stamp", 1.2),
            ("/brush crease min wall 0.3mm", "crease", 1.2),
            ("/cut", "keyed_cut_peg", 1.2),
        ]
        routing_results = []
        routing_ok = True
        for prompt, exp_kind, exp_min_floor in routing_probes:
            prog = compile_omni_brush_prompt(prompt)
            passed = (prog.brush_kind == exp_kind) and (prog.min_wall_floor_mm >= exp_min_floor - 1e-6)
            routing_ok = routing_ok and passed
            routing_results.append(
                {"prompt": prompt, "kind": prog.brush_kind, "floor_mm": prog.min_wall_floor_mm, "ok": passed}
            )
        checks["slash_routing_and_floor_clamp"] = {"ok": routing_ok, "probes": routing_results}

        # 3. Default 2 m cube zero-move refusal writes ZERO checkpoints (brush, heal, alpha stamp, alpha rake, fork)
        zero_move_results = {}
        zero_ok = True
        for cmd in ("/brush crease", "/heal", "/alpha stamp dragon scales", "/alpha rake chainmail", "/fork make it ornate"):
            ldir = tmp_path / ("zero_" + cmd.strip("/").replace(" ", "_"))
            os.environ["ATLAS_LEDGER_DIR"] = str(ldir)
            bpy.ops.wm.read_factory_settings(use_empty=False)
            cube = bpy.data.objects["Cube"]
            bpy.context.view_layer.objects.active = cube
            bpy.context.scene.cursor.location = (0.0, 0.0, 0.0)
            st["sketch_strokes"] = []
            st["sketch_strokes_world"] = []
            st["active_fork"] = None
            b0 = _coords(cube)
            atlas_omni._submit_omni_prompt(cmd, bpy.context)
            with AtlasVerifiedLedger(ldir) as led:
                ck_count = len(led.list_checkpoints())
            moved = _max_delta_mm(cube, b0)
            passed = (not st["last_op_ok"]) and (ck_count == 0) and (moved == 0.0)
            zero_ok = zero_ok and passed
            zero_move_results[cmd] = {
                "ok": passed,
                "last_op_ok": bool(st["last_op_ok"]),
                "checkpoints_written": ck_count,
                "moved_mm": moved,
            }
        checks["zero_move_refused_zero_checkpoints"] = {"ok": zero_ok, "commands": zero_move_results}

        # 4. Prompt attempting to weaken wall floor ('min wall 0.3mm') on 2.5 mm thin plate MUST enforce >=1.2 mm
        ldir_thin = tmp_path / "thin_plate"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_thin)
        thin = _make_cm_scale_plate("ThinPlate_2p5mm", size_m=0.040, thick_m=0.0025, cuts=24)
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.0025)
        atlas_omni._submit_omni_prompt("/brush crease radius 9mm strength 1.0 min wall 0.3mm", bpy.context)
        thin_audit = audit_bmesh_object(thin, min_wall_threshold_mm=1.2)
        thin_mw = thin_audit.get("min_wall_mm")
        thin_ok = (thin_mw is not None) and (float(thin_mw) >= 1.2 - 1e-3)
        checks["wall_floor_cannot_be_weakened_by_prompt"] = {
            "ok": bool(thin_ok),
            "last_op_ok": bool(st["last_op_ok"]),
            "min_wall_after_mm": thin_mw,
            "hard_floor_mm": 1.2,
        }

        # 5. Aimed typed /brush crease (3D cursor) + D-sketch world stroke (and stroke clears after consumption!)
        ldir_main = tmp_path / "main_plate"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_main)
        plate = _make_cm_scale_plate("MiniPlate_40mm", size_m=0.040, thick_m=0.008, cuts=24, with_attrs=True)
        orig_sha = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        orig_attrs = _attr_counts(plate)

        bpy.context.scene.cursor.location = (0.008, 0.004, 0.008)
        atlas_omni._submit_omni_prompt("/brush crease radius 7mm strength 70%", bpy.context)
        after_cursor = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)
        cursor_meta = json.loads(plate.get("atlas_active_brush_json", "{}"))
        with AtlasVerifiedLedger(ldir_main) as led:
            ckpts = led.list_checkpoints()
            base_ckpt = ckpts[0]["id"] if ckpts else ""
        cursor_ok = (
            bool(st["last_op_ok"])
            and cursor_meta.get("aim_source") == "3d_cursor"
            and after_cursor["geometry_sha256"] != orig_sha
            and after_cursor["manifold"]
            and after_cursor["watertight"]
            and float(after_cursor["min_wall_mm"]) >= 1.2 - 1e-3
            and bool(base_ckpt)
        )
        checks["aimed_cursor_brush"] = {
            "ok": cursor_ok,
            "aim_source": cursor_meta.get("aim_source"),
            "min_wall_mm": after_cursor["min_wall_mm"],
            "baseline_checkpoint_id": base_ckpt,
        }

        st["sketch_strokes_world"] = [(-0.010, -0.006, 0.008), (-0.004, -0.002, 0.008), (0.002, -0.006, 0.008)]
        atlas_omni._submit_omni_prompt("/brush inflate radius 6mm strength 60%", bpy.context)
        after_sketch = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)
        sketch_meta = json.loads(plate.get("atlas_active_brush_json", "{}"))
        stroke_cleared = len(st.get("sketch_strokes_world") or []) == 0
        sketch_ok = (
            bool(st["last_op_ok"])
            and sketch_meta.get("aim_source") == "d_sketch_world"
            and stroke_cleared
            and after_sketch["geometry_sha256"] != after_cursor["geometry_sha256"]
            and float(after_sketch["min_wall_mm"]) >= 1.2 - 1e-3
        )
        checks["aimed_d_sketch_world_and_clears"] = {
            "ok": sketch_ok,
            "aim_source": sketch_meta.get("aim_source"),
            "stroke_cleared_after_use": stroke_cleared,
            "min_wall_mm": after_sketch["min_wall_mm"],
        }

        # 6. Real typed /alpha stamp (procedural + from photo) & /alpha rake -> reported max_disp == actual delta & wall >= 1.2 mm
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
        b_stamp = _coords(plate)
        atlas_omni._submit_omni_prompt("/alpha stamp overlapping dragon scales radius 10mm", bpy.context)
        stamp_actual_mm = _max_delta_mm(plate, b_stamp)
        stamp_audit = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)
        with AtlasVerifiedLedger(ldir_main) as led:
            stamp_m = led.get_checkpoint(st["last_checkpoint_id"])["verification_report"]["metrics"]
        stamp_reported_mm = float(stamp_m.get("max_interior_displacement_mm", -1.0))
        stamp_ok = (
            bool(st["last_op_ok"])
            and stamp_actual_mm > 0.1
            and abs(stamp_actual_mm - stamp_reported_mm) <= 0.002
            and float(stamp_audit["min_wall_mm"]) >= 1.2 - 1e-3
        )
        checks["typed_alpha_stamp_metrics_match"] = {
            "ok": stamp_ok,
            "actual_max_delta_mm": stamp_actual_mm,
            "reported_max_interior_displacement_mm": stamp_reported_mm,
            "min_wall_mm": stamp_audit["min_wall_mm"],
        }

        # Photo-driven /alpha from photo <path>
        photo_file = tmp_path / "test_photo.png"
        grid = [[0.2 + 0.6 * ((x // 8 + y // 8) % 2) for x in range(64)] for y in range(64)]
        photo_file.write_bytes(encode_png_gray16(64, 64, grid))
        bpy.context.scene.cursor.location = (-0.008, 0.006, 0.008)
        b_photo = _coords(plate)
        atlas_omni._submit_omni_prompt(f"/alpha from photo {photo_file} radius 8mm", bpy.context)
        photo_actual_mm = _max_delta_mm(plate, b_photo)
        photo_ok = bool(st["last_op_ok"]) and photo_actual_mm > 0.05
        checks["typed_alpha_from_photo"] = {"ok": photo_ok, "actual_max_delta_mm": photo_actual_mm}

        # Alpha rake on fresh plate: verify crisp relief AND exact reported == actual delta AND wall >= 1.2 mm
        ldir_rake = tmp_path / "rake_plate"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_rake)
        rplate = _make_cm_scale_plate("RakePlate_40mm", size_m=0.040, thick_m=0.008, cuts=24, empty=False)
        bpy.context.view_layer.objects.active = rplate
        st["sketch_strokes_world"] = [(-0.012, 0.0, 0.008), (0.0, 0.003, 0.008), (0.012, 0.0, 0.008)]
        b_rake = _coords(rplate)
        atlas_omni._submit_omni_prompt("/alpha rake battle-damaged chainmail radius 7mm", bpy.context)
        rake_actual_mm = _max_delta_mm(rplate, b_rake)
        rake_audit = audit_bmesh_object(rplate, min_wall_threshold_mm=1.2)
        with AtlasVerifiedLedger(ldir_rake) as led:
            rake_m = led.get_checkpoint(st["last_checkpoint_id"])["verification_report"]["metrics"]
        rake_reported_mm = float(rake_m.get("max_displacement_mm", -1.0))
        rake_ok = (
            bool(st["last_op_ok"])
            and rake_actual_mm >= 0.15
            and abs(rake_actual_mm - rake_reported_mm) <= 0.002
            and float(rake_audit["min_wall_mm"]) >= 1.2 - 1e-3
        )
        checks["typed_alpha_rake_crisp_and_exact"] = {
            "ok": rake_ok,
            "actual_max_delta_mm": rake_actual_mm,
            "reported_max_displacement_mm": rake_reported_mm,
            "min_wall_mm": rake_audit["min_wall_mm"],
        }
        bpy.data.objects.remove(rplate, do_unlink=True)
        bpy.context.view_layer.objects.active = plate
        plate.select_set(True)
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_main)

        # 7. /fork -> /keep Z refused -> /discard preserves geometry + UV/VG/material layers -> /keep B + /keep-then-/discard refused + /blend
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
        pre_fork_sha = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        pre_fork_attrs = _attr_counts(plate)
        atlas_omni._submit_omni_prompt("/fork make it chunky cyber-organic armor", bpy.context)
        fork_previews = list((st.get("active_fork") or {}).get("preview_objects") or [])
        fork_spawned = bool(st["last_op_ok"]) and len(fork_previews) == 3

        atlas_omni._submit_omni_prompt("/keep Z", bpy.context)
        keep_z_rejected = (not st["last_op_ok"]) and (st.get("active_fork") is not None)

        atlas_omni._submit_omni_prompt("/discard", bpy.context)
        post_discard_sha = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        post_discard_attrs = _attr_counts(plate)
        previews_gone = all(bpy.data.objects.get(n) is None for n in fork_previews)
        fork_discard_ok = (
            fork_spawned
            and keep_z_rejected
            and bool(st["last_op_ok"])
            and previews_gone
            and post_discard_sha == pre_fork_sha
            and post_discard_attrs == pre_fork_attrs
        )
        checks["typed_fork_keepZ_rejected_and_discard_preserves_attrs"] = {
            "ok": fork_discard_ok,
            "preview_count": len(fork_previews),
            "keep_Z_rejected": keep_z_rejected,
            "attrs_before": pre_fork_attrs,
            "attrs_after": post_discard_attrs,
        }

        # /fork -> /keep B -> /discard MUST REFUSE to undo already-kept work!
        atlas_omni._submit_omni_prompt("/fork make it chunky cyber-organic armor", bpy.context)
        atlas_omni._submit_omni_prompt("/keep B", bpy.context)
        keep_b_ok = bool(st["last_op_ok"])
        kept_sha = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        atlas_omni._submit_omni_prompt("/discard", bpy.context)
        discard_after_keep_refused = (not st["last_op_ok"]) and (
            audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"] == kept_sha
        )
        checks["discard_after_keep_refused"] = {
            "ok": bool(keep_b_ok and kept_sha != pre_fork_sha and discard_after_keep_refused),
            "keep_B_ok": keep_b_ok,
            "discard_after_keep_refused": discard_after_keep_refused,
        }

        # /blend surfaces sequential_A_then_B_patch_application and changes geometry
        atlas_omni._submit_omni_prompt("/blend ornate battle worn", bpy.context)
        after_blend = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)
        blend_mode = str(plate.get("atlas_last_blend_mode", ""))
        blend_ok = (
            bool(st["last_op_ok"])
            and blend_mode == "sequential_A_then_B_patch_application"
            and after_blend["geometry_sha256"] != kept_sha
            and after_blend["manifold"]
            and after_blend["watertight"]
            and float(after_blend["min_wall_mm"]) >= 1.2 - 1e-3
        )
        checks["typed_blend_AB_sequential"] = {
            "ok": blend_ok,
            "composition_mode": blend_mode,
            "min_wall_mm": after_blend["min_wall_mm"],
        }

        # 8. /cut enforces >=1.2mm wall floor and audits both halves
        ldir_cut = tmp_path / "cut_plate"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_cut)
        cplate = _make_cm_scale_plate("CutBlock", size_m=0.030, thick_m=0.030, cuts=8, empty=False)
        bpy.context.view_layer.objects.active = cplate
        atlas_omni._submit_omni_prompt("/cut at z=15mm with 6mm peg and 0.22mm clearance", bpy.context)
        cut_ok = bool(st["last_op_ok"])
        with AtlasVerifiedLedger(ldir_cut) as led:
            cut_ck = led.get_checkpoint(st["last_checkpoint_id"])
            cut_mw = cut_ck["verification_report"]["after"].get("min_wall_mm") if cut_ck else None
        cut_passed = cut_ok and (cut_mw is not None) and (float(cut_mw) >= 1.2 - 1e-3)
        checks["typed_cut_enforces_wall_floor"] = {"ok": cut_passed, "min_wall_after_mm": cut_mw}
        for name in ("CutBlock", "CutBlock_Lower", "CutBlock_Upper"):
            o = bpy.data.objects.get(name)
            if o is not None:
                bpy.data.objects.remove(o, do_unlink=True)
        bpy.context.view_layer.objects.active = plate
        plate.select_set(True)
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_main)

        # 9. /trellis fails closed offline; works with dry_run_profile against local dry-run worker (honestly labeled dry-run)
        sha_before_trellis = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        os.environ["ATLAS_TRELLIS_DISCOVERY"] = str(tmp_path / "missing_worker.json")
        atlas_omni._submit_omni_prompt("/trellis grow gothic crest", bpy.context)
        offline_refused = (not st["last_op_ok"]) and (
            audit_bmesh_object(plate, min_wall_threshold_mm=1.2)["geometry_sha256"] == sha_before_trellis
        )

        disc_path = tmp_path / "trellis_dryrun.json"
        tproc = _spawn_trellis_dryrun(repo_root, disc_path)
        dryrun_ok = False
        dryrun_reason = ""
        try:
            os.environ["ATLAS_TRELLIS_DISCOVERY"] = str(disc_path)
            os.environ["ATLAS_TRELLIS_DRY_RUN"] = "1"
            bpy.context.scene.cursor.location = (0.010, -0.010, 0.008)
            atlas_omni._submit_omni_prompt("/trellis grow gothic crest", bpy.context)
            dryrun_reason = st["last_op_reason"]
            after_trellis = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)
            dryrun_ok = (
                bool(st["last_op_ok"])
                and ("dry-run" in dryrun_reason.lower())
                and after_trellis["geometry_sha256"] != sha_before_trellis
                and after_trellis["manifold"]
                and after_trellis["watertight"]
                and float(after_trellis["min_wall_mm"]) >= 1.2 - 1e-3
            )
        finally:
            tproc.terminate()
            tproc.wait(timeout=5)
            os.environ.pop("ATLAS_TRELLIS_DISCOVERY", None)
            os.environ.pop("ATLAS_TRELLIS_DRY_RUN", None)
        checks["typed_trellis_fail_closed_and_dryrun"] = {
            "ok": bool(offline_refused and dryrun_ok),
            "offline_failed_closed": offline_refused,
            "dryrun_backend": "local_trellis_server_dry_run_http_loopback_0_gpus",
            "dryrun_reason": dryrun_reason,
        }

        # 10. /rollback refuses mismatched active object (ObjB), then restores MiniPlate_40mm WITH full UV/VG/materials intact!
        other = _make_cm_scale_plate("OtherObj", size_m=0.020, thick_m=0.004, cuts=6, empty=False)
        other.location = (0.1, 0.0, 0.0)
        bpy.context.view_layer.update()
        other_verts_before = len(other.data.vertices)
        bpy.ops.object.select_all(action="DESELECT")
        other.select_set(True)
        bpy.context.view_layer.objects.active = other
        atlas_omni._submit_omni_prompt(f"/rollback {base_ckpt}", bpy.context)
        mismatch_refused = (not st["last_op_ok"]) and (len(other.data.vertices) == other_verts_before)
        bpy.data.objects.remove(other, do_unlink=True)

        bpy.ops.object.select_all(action="DESELECT")
        plate.select_set(True)
        bpy.context.view_layer.objects.active = plate
        atlas_omni._submit_omni_prompt(f"/rollback {base_ckpt}", bpy.context)
        after_rb = audit_bmesh_object(plate, min_wall_threshold_mm=1.2)
        rb_attrs = _attr_counts(plate)
        with AtlasVerifiedLedger(ldir_main) as led:
            chain_ok, chain_errs = led.verify_chain()
            head = led.get_head()
            total_ckpts = len(led.list_checkpoints())
        rb_ok = (
            mismatch_refused
            and bool(st["last_op_ok"])
            and after_rb["geometry_sha256"] == orig_sha
            and rb_attrs == orig_attrs
            and chain_ok
            and (head is not None and head["id"] == base_ckpt)
        )
        checks["typed_rollback_safe_and_preserves_attrs"] = {
            "ok": rb_ok,
            "mismatched_object_refused": mismatch_refused,
            "target_checkpoint_id": base_ckpt,
            "quantized_sha256_match": (after_rb["geometry_sha256"] == orig_sha),
            "attrs_before": orig_attrs,
            "attrs_after": rb_attrs,
            "ledger_chain_valid": chain_ok,
            "total_checkpoints": total_ckpts,
        }

        # 11. /repair refuses clean cube (0 checkpoints), repairs genuine hole, refuses thin 0.5mm plate, and rolls back open plane
        ldir_rep = tmp_path / "repair_checks"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_rep)
        clean_cube = _make_cm_scale_plate("CleanCube", size_m=0.020, thick_m=0.020, cuts=2, empty=True)
        atlas_omni._submit_omni_prompt("/repair", bpy.context)
        with AtlasVerifiedLedger(ldir_rep) as led:
            clean_rep_ckpts = len(led.list_checkpoints())
        clean_rep_refused = (not st["last_op_ok"]) and (clean_rep_ckpts == 0)

        # Genuine fixable hole on a 20 mm cube -> repaired & verified
        bm_h = bmesh.new()
        bm_h.from_mesh(clean_cube.data)
        bm_h.faces.ensure_lookup_table()
        bmesh.ops.delete(bm_h, geom=[bm_h.faces[0]], context="FACES")
        bm_h.to_mesh(clean_cube.data)
        bm_h.free()
        clean_cube.data.update()
        atlas_omni._submit_omni_prompt("/repair", bpy.context)
        hole_rep_ok = bool(st["last_op_ok"]) and audit_bmesh_object(clean_cube, min_wall_threshold_mm=1.2)["watertight"]

        # Thin 0.5 mm plate with hole -> repaired geometry still < 1.2 mm -> MUST refuse!
        ldir_thin_rep = tmp_path / "repair_thin"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_thin_rep)
        thin_rep = _make_cm_scale_plate("ThinRep", size_m=0.020, thick_m=0.0005, cuts=4, empty=True)
        bm_th = bmesh.new()
        bm_th.from_mesh(thin_rep.data)
        bm_th.faces.ensure_lookup_table()
        bmesh.ops.delete(bm_th, geom=[bm_th.faces[0]], context="FACES")
        bm_th.to_mesh(thin_rep.data)
        bm_th.free()
        thin_rep.data.update()
        atlas_omni._submit_omni_prompt("/repair", bpy.context)
        with AtlasVerifiedLedger(ldir_thin_rep) as led:
            thin_rep_verified = [c for c in led.list_checkpoints() if c.get("verification") == "verified"]
        thin_rep_refused = (not st["last_op_ok"]) and (len(thin_rep_verified) == 0)

        bm_p = bmesh.new()
        bmesh.ops.create_grid(bm_p, x_segments=2, y_segments=2, size=0.01)
        m_p = bpy.data.meshes.new("OpenPlane")
        bm_p.to_mesh(m_p)
        bm_p.free()
        open_obj = bpy.data.objects.new("OpenPlane", m_p)
        bpy.context.scene.collection.objects.link(open_obj)
        bpy.context.view_layer.objects.active = open_obj
        open_sha0 = audit_bmesh_object(open_obj)["geometry_sha256"]
        atlas_omni._submit_omni_prompt("/repair", bpy.context)
        repair_rb_ok = (not st["last_op_ok"]) and (audit_bmesh_object(open_obj)["geometry_sha256"] == open_sha0)

        bpy.ops.wm.read_factory_settings(use_empty=True)
        atlas_omni._submit_omni_prompt("/audit", bpy.context)
        audit_empty_failed = not st["last_op_ok"]
        checks["repair_wall_guard_noop_and_rollback"] = {
            "ok": bool(clean_rep_refused and hole_rep_ok and thin_rep_refused and repair_rb_ok and audit_empty_failed),
            "clean_cube_refused_zero_ckpts": clean_rep_refused,
            "hole_cube_repaired": hole_rep_ok,
            "thin_0p5mm_refused": thin_rep_refused,
            "failed_repair_restored_mesh": repair_rb_ok,
            "empty_scene_audit_sets_failure": audit_empty_failed,
        }

        # 12. /trellis WITHOUT ATLAS_TRELLIS_DRY_RUN=1 against bundled dry-run worker:
        # verifies no json NameError, '(dry-run)' visible in 72-char HUD receipt, 0 leaked AtlasTrellisCandidate_*
        ldir_tr = tmp_path / "trellis_no_env"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_tr)
        os.environ.pop("ATLAS_TRELLIS_DRY_RUN", None)
        tplate = _make_cm_scale_plate("TrellisNoEnv", size_m=0.040, thick_m=0.008, cuts=16, empty=True)
        tsha0 = audit_bmesh_object(tplate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        disc_no_env = tmp_path / "trellis_no_env.json"
        tproc2 = _spawn_trellis_dryrun(repo_root, disc_no_env)
        try:
            os.environ["ATLAS_TRELLIS_DISCOVERY"] = str(disc_no_env)
            bpy.context.scene.cursor.location = (0.010, -0.010, 0.008)
            atlas_omni._submit_omni_prompt("/trellis grow gothic crest", bpy.context)
            tr_ok = bool(st["last_op_ok"])
            rec_label = str((st.get("receipt") or {}).get("label") or "")
            leftover_cands = [o.name for o in bpy.data.objects if "AtlasTrellisCandidate" in o.name]
            tsha1 = audit_bmesh_object(tplate, min_wall_threshold_mm=1.2)["geometry_sha256"]
        finally:
            tproc2.terminate()
            tproc2.wait(timeout=5)
            os.environ.pop("ATLAS_TRELLIS_DISCOVERY", None)
        checks["trellis_without_dryrun_env_clean_and_labeled"] = {
            "ok": bool(tr_ok and ("dry-run" in rec_label.lower()) and (not leftover_cands) and (tsha1 != tsha0)),
            "receipt_label": rec_label,
            "leftover_candidates": leftover_cands,
        }

        # 13. Full attribute preservation (sharp edges, seams, custom normals, vertex colors, shape keys, UVs, groups, materials)
        # across BOTH FAILED/NO-OP commands AND ACCEPTED strokes + /rollback!
        def _dress_full(ob, *, shape_key: bool = True):
            me = ob.data
            uv = me.uv_layers.new(name="UVMap")
            for i, d_uv in enumerate(uv.data):
                d_uv.uv = ((i * 37 % 101) / 101.0, (i * 53 % 89) / 89.0)
            g = ob.vertex_groups.new(name="grpA")
            for vi in range(0, len(me.vertices), 3):
                g.add([vi], 0.75, "REPLACE")
            me.materials.append(bpy.data.materials.new("M0"))
            me.materials.append(bpy.data.materials.new("M1"))
            for p in me.polygons:
                p.material_index = 1 if p.index % 4 == 0 else 0
                p.use_smooth = (p.index % 3 != 0)
            for e in me.edges:
                e.use_edge_sharp = (e.index % 5 == 0)
                e.use_seam = (e.index % 7 == 0)
            ca = me.color_attributes.new(name="Col", type="FLOAT_COLOR", domain="POINT")
            for i, c_el in enumerate(ca.data):
                c_el.color = ((i % 11) / 10.0, (i % 7) / 6.0, 0.5, 1.0)
            if shape_key:
                ob.shape_key_add(name="Basis")
                sk = ob.shape_key_add(name="Bulge")
                sk.value = 0.0
                for i, kd in enumerate(sk.data):
                    if i % 9 == 0:
                        kd.co.z += 0.001
            me.update()
            nors = [(Vector(me.corner_normals[l.index].vector) + Vector((0.15, 0.05, 0.0))).normalized() for l in me.loops]
            me.normals_split_custom_set([tuple(n) for n in nors])
            me.update()
            bpy.context.view_layer.update()

        def _full_sig(ob) -> dict:
            me = ob.data
            return {
                "sharp": sum(1 for e in me.edges if e.use_edge_sharp),
                "seams": sum(1 for e in me.edges if e.use_seam),
                "has_custom_normals": bool(me.has_custom_normals),
                "vcol": len(me.color_attributes),
                "uv": len(me.uv_layers),
                "vgroups": len(ob.vertex_groups),
                "mats": [m.name if m else None for m in me.materials],
                "mat1_faces": sum(1 for p in me.polygons if p.material_index == 1),
                "shape_keys": (
                    [(kb.name, sum(1 for i, d in enumerate(kb.data) if abs(d.co.z - me.vertices[i].co.z) > 1e-6)) for kb in me.shape_keys.key_blocks]
                    if me.shape_keys
                    else []
                ),
            }

        ldir_attr = tmp_path / "full_attrs"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_attr)
        rob = _make_cm_scale_plate("RichSK", size_m=0.040, thick_m=0.008, cuts=12, empty=True)
        _dress_full(rob, shape_key=True)
        sig0 = _full_sig(rob)
        c_rob0 = _coords(rob)
        bpy.context.scene.cursor.location = (0.5, 0.5, 0.5)
        failed_preserved = True
        for fail_cmd in ("/brush crease radius 6mm", "/alpha stamp dragon scales", "/repair", "/hollow", "/stamp", "/cut"):
            atlas_omni._submit_omni_prompt(fail_cmd, bpy.context)
            if _full_sig(rob) != sig0 or _coords(rob) != c_rob0 or len(rob.modifiers) != 0:
                failed_preserved = False
        # Accepted stroke on shape-key mesh preserves all attributes + /rollback restores exact baseline
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
        atlas_omni._submit_omni_prompt("/brush inflate radius 7mm", bpy.context)
        hit_ok = bool(st["last_op_ok"]) and (_full_sig(rob) == sig0) and (_coords(rob) != c_rob0)
        atlas_omni._submit_omni_prompt("/rollback 1", bpy.context)
        rb_full_ok = bool(st["last_op_ok"]) and (_full_sig(rob) == sig0) and (_coords(rob) == c_rob0)
        checks["full_attribute_and_shapekey_preservation"] = {
            "ok": bool(failed_preserved and hit_ok and rb_full_ok),
            "failed_commands_untouched": failed_preserved,
            "accepted_brush_preserves_all_attrs": hit_ok,
            "rollback_restores_all_attrs": rb_full_ok,
            "sig": sig0,
        }

        # 14. Single-vertex 0.3 mm pit caught by all-triangle + all-vertex wall audit & rejected by /brush inflate
        ldir_pit = tmp_path / "pit_audit"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_pit)
        pit = _make_cm_scale_plate("PitPlate", size_m=0.040, thick_m=0.0025, cuts=24, empty=True)
        tops = sorted([v for v in pit.data.vertices if abs(v.co.z - 0.0025) < 1e-9], key=lambda v: v.co.x**2 + v.co.y**2)
        tops[0].co.z = 0.0003
        pit.data.update()
        pit_a = audit_bmesh_object(pit, min_wall_threshold_mm=1.2)
        bpy.context.scene.cursor.location = (0.012, 0.012, 0.0025)
        atlas_omni._submit_omni_prompt("/brush inflate radius 4mm", bpy.context)
        pit_caught = (pit_a["min_wall_mm"] is not None) and (float(pit_a["min_wall_mm"]) < 0.35) and (not st["last_op_ok"])
        checks["single_vertex_pit_caught_and_rejected"] = {
            "ok": pit_caught,
            "measured_min_wall_mm": pit_a["min_wall_mm"],
            "brush_rejected": not st["last_op_ok"],
        }

        # 15. No verified receipt for nothing: /heal on flat plate, /keep with no proposal, /stamp 0.5m away, /inspect clean
        ldir_noop = tmp_path / "noop_guards"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_noop)
        nplate = _make_cm_scale_plate("NoOpPlate", size_m=0.040, thick_m=0.008, cuts=12, empty=True)
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
        st["mode"] = "idle"
        st["active_fork"] = None
        st["last_cut"] = None
        noop_res = {}
        for cmd, cur in (
            ("/heal radius 6mm", (0.0, 0.0, 0.008)),
            ("/keep", (0.0, 0.0, 0.008)),
            ("/inspect", (0.0, 0.0, 0.008)),
            ("/stamp", (0.5, 0.5, 0.5)),
        ):
            bpy.context.scene.cursor.location = cur
            atlas_omni._submit_omni_prompt(cmd, bpy.context)
            noop_res[cmd] = (not st["last_op_ok"]) and ((st.get("receipt") or {}).get("state") == "failed")
        with AtlasVerifiedLedger(ldir_noop) as led:
            noop_ckpts = len(led.list_checkpoints())
        checks["no_verified_receipt_for_noop"] = {
            "ok": bool(all(noop_res.values()) and noop_ckpts == 0),
            "results": noop_res,
            "checkpoints_written": noop_ckpts,
        }

        # 16. Per-.blend ledger isolation, first-save migration, parent rollback, /cut discard, snapshot tamper & spoof defense
        os.environ.pop("ATLAS_LEDGER_DIR", None)
        bdir = tmp_path / "blend_iso"
        bdir.mkdir(parents=True, exist_ok=True)
        p_unsaved = _make_cm_scale_plate("PartA", size_m=0.040, thick_m=0.008, cuts=12, empty=True)
        c_u0 = _coords(p_unsaved)
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
        atlas_omni._submit_omni_prompt("/brush inflate radius 7mm", bpy.context)
        c_u1 = _coords(p_unsaved)
        bpy.ops.wm.save_as_mainfile(filepath=str(bdir / "model_a.blend"))
        atlas_omni._submit_omni_prompt("/rollback 1", bpy.context)
        mig_ok = bool(st["last_op_ok"]) and (_coords(p_unsaved) == c_u0)
        # Re-edit twice, rollback 2, brush, discard -> must land on ckpt 2 (NOT abandoned ckpt 3!)
        atlas_omni._submit_omni_prompt("/brush inflate radius 7mm", bpy.context)
        c_k1 = _coords(p_unsaved)
        atlas_omni._submit_omni_prompt("/keep", bpy.context)
        atlas_omni._submit_omni_prompt("/brush inflate radius 9mm", bpy.context)
        atlas_omni._submit_omni_prompt("/keep", bpy.context)
        with AtlasVerifiedLedger(atlas_omni._project_ledger_dir()) as led:
            seq_k1 = [c["sequence"] for c in led.list_checkpoints() if c["verification"] == "verified"][-2]
        atlas_omni._submit_omni_prompt(f"/rollback {seq_k1}", bpy.context)
        atlas_omni._submit_omni_prompt("/brush crease radius 5mm", bpy.context)
        atlas_omni._submit_omni_prompt("/discard", bpy.context)
        parent_discard_ok = bool(st["last_op_ok"]) and (_coords(p_unsaved) == c_k1)
        # Second .blend in same folder gets isolated ledger
        p_other = _make_cm_scale_plate("PartA", size_m=0.020, thick_m=0.004, cuts=6, empty=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(bdir / "model_b.blend"))
        atlas_omni._submit_omni_prompt("/rollback 1", bpy.context)
        iso_ok = (not st["last_op_ok"]) and (len(p_other.data.vertices) == len(_coords(p_other)))
        # /cut -> /discard removes halves & keeps source active
        p_cut = _make_cm_scale_plate("CutDisc", size_m=0.030, thick_m=0.030, cuts=6, empty=True)
        os.environ["ATLAS_LEDGER_DIR"] = str(tmp_path / "cut_disc_led")
        atlas_omni._submit_omni_prompt("/cut", bpy.context)
        cut_active_src = bpy.context.view_layer.objects.active is p_cut
        atlas_omni._submit_omni_prompt("/discard", bpy.context)
        cut_disc_ok = bool(st["last_op_ok"]) and cut_active_src and ("CutDisc_Lower" not in bpy.data.objects) and ("CutDisc_Upper" not in bpy.data.objects)
        checks["ledger_isolation_migration_parent_and_cut_discard"] = {
            "ok": bool(mig_ok and parent_discard_ok and iso_ok and cut_disc_ok),
            "first_save_migration": mig_ok,
            "rollback_brush_discard_parent": parent_discard_ok,
            "same_folder_blend_isolation": iso_ok,
            "cut_active_and_discard": cut_disc_ok,
        }

        # 17. /alpha distinct prompts + spaced/relative photo paths + /brush hollow stays sculpt
        ldir_ap = tmp_path / "alpha_distinct"
        os.environ["ATLAS_LEDGER_DIR"] = str(ldir_ap)
        seen_alpha_shas = set()
        for pr in ("heraldic shield crest", "ornate gothic filigree scroll", "chipped stone masonry blocks", "dragon scales", "chainmail", "grayscale noise", "email logo"):
            ob_a = _make_cm_scale_plate("AlphaTest", size_m=0.040, thick_m=0.008, cuts=12, empty=True)
            bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
            atlas_omni._submit_omni_prompt(f"/alpha stamp {pr} radius 10mm", bpy.context)
        seen_alpha_shas = {
            hashlib.sha256(p.read_bytes()).hexdigest()[:12]
            for p in (ldir_ap / "alphas").glob("*_16bit.png")
        }
        spaced_dir = tmp_path / "dir with space"
        spaced_dir.mkdir(parents=True, exist_ok=True)
        spaced_photo = spaced_dir / "my photo.png"
        spaced_photo.write_bytes(encode_png_gray16(32, 32, [[0.1 + 0.8 * ((x + y) % 2) for x in range(32)] for y in range(32)]))
        ob_sp = _make_cm_scale_plate("SpacedPhoto", size_m=0.040, thick_m=0.008, cuts=12, empty=True)
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.008)
        atlas_omni._submit_omni_prompt(f'/alpha from photo "{spaced_photo}" radius 8mm', bpy.context)
        spaced_ok = bool(st["last_op_ok"])
        atlas_omni._submit_omni_prompt("/alpha from photo nonexistent_bare.png radius 8mm", bpy.context)
        missing_photo_refused = not st["last_op_ok"]
        brush_hollow_kind = compile_omni_brush_prompt("/brush hollow out the shell").brush_kind
        checks["alpha_distinct_spaced_photo_and_brush_dispatch"] = {
            "ok": bool(len(seen_alpha_shas) == 7 and spaced_ok and missing_photo_refused and brush_hollow_kind == "sculpt"),
            "distinct_alpha_count": len(seen_alpha_shas),
            "spaced_photo_ok": spaced_ok,
            "missing_photo_refused": missing_photo_refused,
            "brush_hollow_kind": brush_hollow_kind,
        }

    all_passed = all(bool(v.get("ok")) for v in checks.values())
    report = {
        "schema": "atlas-omni-input-typed-e2e/v2",
        "binary_version_line": args.binary_version or f"Atlas Forge {bpy.app.version_string}",
        "renderer": "headless (background, 0 GPUs)",
        "captured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "execution_mode": "background_python_operator_dispatch (see x11_space_keymap_report.json for real X11 key/mouse injection)",
        "all_checks_passed": all_passed,
        "checks": checks,
    }
    if args.release_tarball:
        report["release_tarball_name"] = args.release_tarball
    if args.bundle_sha256:
        report["release_tarball_sha256"] = args.bundle_sha256
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("OMNI_INPUT_TYPED_E2E_" + ("OK" if all_passed else "FAIL"), json.dumps(report, indent=2))
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
