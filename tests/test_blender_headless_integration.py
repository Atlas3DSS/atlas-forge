"""Headless Blender CPU integration test for Atlas Forge (Built on Blender).

Run inside Blender with zero GPUs:
  blender -b --factory-startup --python tests/test_blender_headless_integration.py
"""
from __future__ import annotations

import bmesh
import bpy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas_blender import (
    AtlasVerifiedLedger,
    audit_bmesh_object,
    export_blender_object_to_dragonfruit,
    export_blender_object_to_godot,
    repair_bmesh_object,
)


def _start_mock_receivers():
    received = {"godot": [], "dragonfruit": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            if self.path == "/v1/bridge/import":
                received["godot"].append(data)
                resp = {"status": "imported", "asset": data["asset_name"]}
            elif self.path == "/v1/handoff/mesh":
                received["dragonfruit"].append(data)
                resp = {"status": "accepted_on_plate", "name": data["metadata"]["name"]}
            else:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, received


def main() -> None:
    print(f"BLENDER_INTEGRATION_START version={bpy.app.version_string}")
    bpy.ops.wm.read_factory_settings(use_empty=True)

    # 1. Create clean 20mm solid cube sitting on Z=0
    bpy.ops.mesh.primitive_cube_add(size=0.020, location=(0.0, 0.0, 0.010))
    cube = bpy.context.active_object
    cube.name = "AtlasTestCube"

    clean_audit = audit_bmesh_object(cube, min_wall_threshold_mm=0.8)
    assert clean_audit["manifold"] is True, clean_audit
    assert clean_audit["watertight"] is True, clean_audit
    assert clean_audit["non_manifold_edges"] == 0, clean_audit
    assert clean_audit["boundary_edges"] == 0, clean_audit
    assert clean_audit["component_count"] == 1, clean_audit
    assert clean_audit["floating_island_count"] == 0, clean_audit
    assert all(abs(b - 20.0) < 0.05 for b in clean_audit["bounds_mm"]), clean_audit
    assert abs(clean_audit["z_min_mm"] - 0.0) < 0.05, clean_audit
    assert abs(clean_audit["volume_cm3"] - 8.0) < 0.05, clean_audit
    assert clean_audit["min_wall_mm"] is not None and abs(clean_audit["min_wall_mm"] - 20.0) < 0.5, clean_audit
    print("CHECK_1_CLEAN_CUBE PASS:", json.dumps({k: clean_audit[k] for k in ("manifold", "watertight", "bounds_mm", "volume_cm3", "min_wall_mm", "score")}))

    # 2. Break cube: remove top face (open hole) + add detached floating island
    bm = bmesh.new()
    bm.from_mesh(cube.data)
    bm.faces.ensure_lookup_table()
    top_face = max(bm.faces, key=lambda f: f.calc_center_median().z)
    bmesh.ops.delete(bm, geom=[top_face], context="FACES_ONLY")
    bmesh.ops.create_cube(bm, size=0.004)
    # Shift newly added island vertices upward by +0.025m so it floats cleanly above the cube
    for v in bm.verts[-8:]:
        v.co.z += 0.025
    bm.to_mesh(cube.data)
    bm.free()
    cube.data.update()

    broken_audit = audit_bmesh_object(cube, min_wall_threshold_mm=0.8)
    assert broken_audit["watertight"] is False, broken_audit
    assert broken_audit["boundary_edges"] == 4, broken_audit
    assert broken_audit["component_count"] == 2, broken_audit
    assert broken_audit["floating_island_count"] == 1, broken_audit
    print("CHECK_2_BROKEN_ISLAND PASS:", json.dumps({k: broken_audit[k] for k in ("watertight", "boundary_edges", "component_count", "floating_island_count", "score")}))

    # 3. Remove floating island and repair open hole -> back to watertight 8.0 cm^3
    bm = bmesh.new()
    bm.from_mesh(cube.data)
    high_verts = [v for v in bm.verts if v.co.z > 0.015]
    bmesh.ops.delete(bm, geom=high_verts, context="VERTS")
    bm.to_mesh(cube.data)
    bm.free()
    cube.data.update()

    repair_stats = repair_bmesh_object(cube)
    repaired_audit = audit_bmesh_object(cube, min_wall_threshold_mm=0.8)
    assert repaired_audit["manifold"] is True, repaired_audit
    assert repaired_audit["watertight"] is True, repaired_audit
    assert repaired_audit["floating_island_count"] == 0, repaired_audit
    assert abs(repaired_audit["volume_cm3"] - 8.0) < 0.05, repaired_audit
    print("CHECK_3_REPAIR PASS:", repair_stats, "vol_cm3=", repaired_audit["volume_cm3"])

    # 4. End-to-end Verified Ledger monotonic gate + real GLB -> Godot & real STL -> DragonFruit push
    srv, thread, received = _start_mock_receivers()
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with AtlasVerifiedLedger(tmp / ".atlas_ledger") as ledger:
                o1 = ledger.propose_and_commit_monotonic(
                    label="clean 20mm cube",
                    scene_sha256=clean_audit["geometry_sha256"],
                    source_channel="manual",
                    audit_report=clean_audit,
                    require_manifold=True,
                    require_watertight=True,
                )
                assert o1.accepted is True

                o2 = ledger.propose_and_commit_monotonic(
                    label="broken island attempt",
                    scene_sha256=broken_audit["geometry_sha256"],
                    source_channel="text",
                    audit_report=broken_audit,
                    require_manifold=True,
                    require_watertight=True,
                )
                assert o2.accepted is False
                assert ledger.get_head()["id"] == o1.checkpoint["id"]

                o3 = ledger.propose_and_commit_monotonic(
                    label="repaired watertight cube",
                    scene_sha256=repaired_audit["geometry_sha256"],
                    source_channel="repair",
                    audit_report=repaired_audit,
                    require_manifold=True,
                    require_watertight=True,
                )
                assert o3.accepted is True
                ok_chain, errs = ledger.verify_chain()
                assert ok_chain, errs

                disc_g = tmp / "godot_bridge.json"
                disc_g.write_text(json.dumps({"port": srv.server_address[1], "token": "tok-g"}))
                g_res = export_blender_object_to_godot(
                    cube,
                    tmp / "godot_out",
                    checkpoint_id=o3.checkpoint["id"],
                    provenance={"origin": "bmesh", "verified_ledger_chain_hash": o3.checkpoint["chain_hash"]},
                    discovery_path=disc_g,
                    try_http_push=True,
                )
                assert g_res.ok and g_res.transport == "http_push", g_res
                assert Path(g_res.payload_path).stat().st_size > 100
                assert len(received["godot"]) == 1

                disc_df = tmp / "dragonfruit_bridge.json"
                disc_df.write_text(json.dumps({"port": srv.server_address[1], "token": "tok-df"}))
                df_res = export_blender_object_to_dragonfruit(
                    cube,
                    tmp / "dragonfruit_out",
                    checkpoint_id=o3.checkpoint["id"],
                    hero_face_indices=[0, 1],
                    verified_ledger_chain_hash=o3.checkpoint["chain_hash"],
                    discovery_path=disc_df,
                    try_http_push=True,
                )
                assert df_res.ok and df_res.transport == "http_push", df_res
                assert Path(df_res.payload_path).stat().st_size > 100
                assert len(received["dragonfruit"]) == 1
                assert received["dragonfruit"][0]["units"] == "mm"
                assert received["dragonfruit"][0]["up_axis"] == "Z"
                assert Path(received["dragonfruit"][0]["hero_mask_path"]).is_file()
                print(
                    "CHECK_4_BRIDGES_AND_LEDGER PASS:",
                    f"glb_bytes={Path(g_res.payload_path).stat().st_size}",
                    f"stl_bytes={Path(df_res.payload_path).stat().st_size}",
                    f"head={o3.checkpoint['id']}",
                )
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)
    print("BLENDER_HEADLESS_INTEGRATION_ALL_PASS")


if __name__ == "__main__":
    main()
