"""Pure-Python CPU unit tests for Atlas Forge core contracts, ledger, and bridges (zero GPUs)."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas_blender import (
    AtlasIngineClient,
    AtlasVerifiedLedger,
    compute_turntable_poses,
    deliver_to_dragonfruit_handoff,
    deliver_to_godot_bridge,
    load_atlas_ui_tokens,
    score_geometry_audit,
)


class _MockSuiteServer:
    """In-process loopback HTTP server simulating ingine-serve, Godot bridge, and DragonFruit handoff."""

    def __init__(self, expected_token: str = "test-token-1234", trellis_dir: Path | None = None) -> None:
        self.expected_token = expected_token
        self.trellis_dir = trellis_dir
        self.requests: list[dict] = []
        self.tamper_trellis_sha = False

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

            def _record(self, body: bytes = b"") -> None:
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body.decode("utf-8", errors="replace"),
                    }
                )

            def _send_json(self, status: int, obj: dict) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._record()
                if self.path == "/health":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "model": "inkling-2-mini",
                            "model_family": "inkling2",
                            "kv_cache_mode": "q4_0",
                            "loop_passes": 3,
                            "supports_structured_output": True,
                            "waiting": 0,
                            "running": 0,
                            "active": 0,
                        },
                    )
                elif self.path == "/v1/models":
                    self._send_json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {
                                    "id": "inkling-2-mini",
                                    "max_model_len": 32768,
                                    "input_modalities": ["text", "image"],
                                    "supports_structured_output": True,
                                }
                            ],
                        },
                    )
                else:
                    self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                self._record(body)
                data = json.loads(body.decode("utf-8")) if body else {}

                if self.path == "/v1/chat/completions":
                    if data.get("stream"):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        chunks = [
                            b": keep-alive\n\n",
                            b'data: {"choices":[{"delta":{"content":"{\\"summary\\":\\"bevel\\""}}]}\n\n',
                            b'data: {"choices":[{"delta":{"content":",\\"ops\\":[],\\"verify\\":{}}"}}]}\n\n',
                            b"data: [DONE]\n\n",
                        ]
                        for c in chunks:
                            self.wfile.write(c)
                            self.wfile.flush()
                    else:
                        self._send_json(
                            200,
                            {
                                "id": "cmpl-test",
                                "choices": [
                                    {
                                        "message": {
                                            "role": "assistant",
                                            "content": json.dumps({"summary": "add base", "ops": [], "verify": {}}),
                                        }
                                    }
                                ],
                            },
                        )
                elif self.path == "/v1/atlas/3d/trellis":
                    out_dir = Path(data["output_dir"])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    glb = out_dir / "trellis_goblin.glb"
                    payload = b"glTF\x02\x00\x00\x00FAKE_TRELLIS_MESH"
                    glb.write_bytes(payload)
                    digest = hashlib.sha256(payload).hexdigest()
                    if outer.tamper_trellis_sha:
                        digest = "f" * 64
                    self._send_json(
                        200,
                        {
                            "asset_path": str(glb),
                            "sha256": digest,
                            "format": "glb",
                            "seed": data.get("seed", 42),
                            "prompt_sha256": hashlib.sha256(data["prompt"].encode()).hexdigest(),
                            "triangle_count": 12480,
                        },
                    )
                elif self.path == "/v1/bridge/import":
                    if self.headers.get("Authorization") != f"Bearer {outer.expected_token}":
                        self._send_json(401, {"error": "unauthorized"})
                        return
                    self._send_json(
                        200,
                        {
                            "status": "imported",
                            "res_path": "res://assets/from_blender/goblin/goblin.glb",
                            "atlas_asset_id": data.get("atlas_asset_id"),
                        },
                    )
                elif self.path == "/v1/handoff/mesh":
                    if self.headers.get("Authorization") != f"Bearer {outer.expected_token}":
                        self._send_json(401, {"error": "unauthorized"})
                        return
                    self._send_json(
                        200,
                        {
                            "status": "queued_on_plate",
                            "checkpoint_id": data.get("checkpoint_id"),
                            "format": data.get("format"),
                        },
                    )
                else:
                    self._send_json(404, {"error": "unknown route"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "_MockSuiteServer":
        self._thread.start()
        return self

    def __exit__(self, *args) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class TestContractsAndAtlasUI(unittest.TestCase):
    def test_all_four_contracts_parse_valid_json(self) -> None:
        contracts_dir = ROOT / "contracts"
        expected = [
            "ingine_ipc_contract.json",
            "blender_godot_bridge.schema.json",
            "blender_dragonfruit_handoff.schema.json",
            "ledger_checkpoint.schema.json",
        ]
        for name in expected:
            p = contracts_dir / name
            self.assertTrue(p.is_file(), f"Missing contract: {p}")
            parsed = json.loads(p.read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, dict)

    def test_atlas_ui_tokens_and_override_fallback(self) -> None:
        tokens, problems = load_atlas_ui_tokens(surface="blender")
        self.assertEqual(tokens["schema"], "atlas-creative-ui/v1.1")
        self.assertEqual(tokens["modes"]["default"], "creative")
        self.assertEqual(tokens["modes"]["creative"]["visible"], ["viewport", "omni_input"])
        self.assertEqual(tokens["layout"]["omni_input"]["bottom_offset_px"], 32)
        self.assertEqual(tokens["layout"]["ledger_strip"]["height_collapsed_px"], 26)
        self.assertEqual(tokens["keybinds"]["mode_toggle"], "Ctrl+F10")
        self.assertEqual(tokens["keybinds"]["omni_focus_power_user"], "")
        self.assertEqual(tokens["color"]["accent"]["primary"], "#82C232")
        self.assertEqual(problems, [])

        # Confirm per-surface mode_toggle_by_surface resolves Ctrl+F10 for Godot
        godot_tokens, godot_problems = load_atlas_ui_tokens(surface="godot")
        self.assertEqual(godot_tokens["keybinds"]["mode_toggle"], "Ctrl+F10")
        self.assertEqual(godot_problems, [])

        # Verify user_overrides.example.json cleanly overrides accent + mode without crashing
        ex_path = ROOT / "examples/atlas_ui.user.example.json"
        over_tokens, _ = load_atlas_ui_tokens(user_override=ex_path, surface="blender")
        self.assertEqual(over_tokens["color"]["accent"]["primary"], "#6FB3D9")
        self.assertEqual(over_tokens["modes"]["default"], "power_user")
        self.assertEqual(over_tokens["keybinds"]["mode_toggle"], "F11")

        # Bad override keys fall back safely per key
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text(json.dumps({"color": {"accent": {"primary": "not-a-color"}}, "bogus_key": 123}))
            safe_tokens, bad_problems = load_atlas_ui_tokens(user_override=bad)
            self.assertEqual(safe_tokens["color"]["accent"]["primary"], "#82C232")
            self.assertGreaterEqual(len(bad_problems), 2)


class TestIngineIPC(unittest.TestCase):
    def test_health_models_sse_sight_and_trellis(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockSuiteServer(trellis_dir=Path(td)) as srv:
            client = AtlasIngineClient(base_url=f"http://127.0.0.1:{srv.port}", project_uuid="proj-demo")
            h = client.health()
            self.assertTrue(h.online)
            self.assertEqual(h.model, "inkling-2-mini")
            self.assertTrue(h.supports_structured_output)

            models = client.models()
            self.assertEqual(models[0]["id"], "inkling-2-mini")
            self.assertIn("image", models[0]["input_modalities"])

            # Verify scope header and Content-Length on Sight 6-angle chat request
            fake_png = b"\x89PNG\r\n\x1a\nFAKE"
            msg = client.build_sight_user_message(
                "check overhang",
                [(name, fake_png) for name in ("front", "right", "back", "left", "top", "hero_3_4")],
            )
            chunks = list(client.stream_chat_completions("inkling-2-mini", [msg]))
            combined = "".join(c["choices"][0]["delta"]["content"] for c in chunks)
            self.assertEqual(json.loads(combined)["summary"], "bevel")

            post_req = [r for r in srv.requests if r["path"] == "/v1/chat/completions"][0]
            self.assertEqual(post_req["headers"]["x-atlas-client-scope"], "blender:proj-demo")
            self.assertEqual(post_req["headers"]["x-atlas-app"], "blender-by-atlas")
            self.assertIn("content-length", post_req["headers"])

            # Verify max_images=16 guard
            with self.assertRaises(ValueError):
                client.build_sight_user_message("too many", [(f"v{i}", fake_png) for i in range(17)])

            # Verify TRELLIS 3D slot + SHA-256 verification
            tres = client.request_trellis_3d("goblin alchemist", Path(td) / "trellis_out", seed=77)
            self.assertTrue(tres.ok)
            self.assertEqual(tres.triangle_count, 12480)
            self.assertTrue(Path(tres.asset_path).is_file())

            # Tampered SHA-256 must fail closed
            srv.tamper_trellis_sha = True
            bad_res = client.request_trellis_3d("goblin alchemist", Path(td) / "trellis_out2", seed=77)
            self.assertFalse(bad_res.ok)
            self.assertIn("SHA-256 mismatch", bad_res.error or "")

    def test_offline_degrades_without_raising(self) -> None:
        client = AtlasIngineClient(base_url="http://127.0.0.1:1", project_uuid="offline-test", timeout_s=0.3)
        h = client.health(timeout_s=0.3)
        self.assertFalse(h.online)
        self.assertEqual(h.status, "offline")


class TestVerifiedLedgerAndTurntable(unittest.TestCase):
    def test_monotonic_commit_or_keep_branching_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with AtlasVerifiedLedger(Path(td) / ".atlas_ledger") as ledger:
                good_audit = {
                    "manifold": True,
                    "watertight": True,
                    "non_manifold_edges": 0,
                    "boundary_edges": 0,
                    "floating_island_count": 0,
                    "volume_cm3": 12.4,
                    "min_wall_mm": 1.6,
                    "overhang_face_ratio": 0.05,
                }
                good_audit["score"] = score_geometry_audit(good_audit)

                # Commit #1: verified
                o1 = ledger.propose_and_commit_monotonic(
                    label="base sculpt",
                    scene_sha256="a" * 64,
                    source_channel="trellis",
                    audit_report=good_audit,
                    require_manifold=True,
                    require_watertight=True,
                    min_wall_mm_floor=0.8,
                )
                self.assertTrue(o1.accepted)
                self.assertEqual(o1.active_head["sequence"], 1)

                # Commit #2: broken mesh rejected, recorded as failed, head stays at seq 1!
                bad_audit = {
                    "manifold": False,
                    "watertight": False,
                    "non_manifold_edges": 14,
                    "boundary_edges": 8,
                    "floating_island_count": 2,
                    "volume_cm3": 12.1,
                    "min_wall_mm": 0.3,
                    "overhang_face_ratio": 0.25,
                }
                bad_audit["score"] = score_geometry_audit(bad_audit)
                o2 = ledger.propose_and_commit_monotonic(
                    label="bad boolean cut",
                    scene_sha256="b" * 64,
                    source_channel="text",
                    audit_report=bad_audit,
                    require_manifold=True,
                    require_watertight=True,
                    min_wall_mm_floor=0.8,
                )
                self.assertFalse(o2.accepted)
                self.assertEqual(o2.checkpoint["sequence"], 2)
                self.assertEqual(o2.checkpoint["verification"], "failed")
                self.assertEqual(o2.active_head["sequence"], 1)

                # Commit #3 from seq 1 head records restored_from = chk-000001-...
                better_audit = {**good_audit, "overhang_face_ratio": 0.01}
                better_audit["score"] = score_geometry_audit(better_audit)
                o3 = ledger.propose_and_commit_monotonic(
                    label="manifold bevel pass",
                    scene_sha256="c" * 64,
                    source_channel="repair",
                    audit_report=better_audit,
                    require_manifold=True,
                    require_watertight=True,
                    min_wall_mm_floor=0.8,
                )
                self.assertTrue(o3.accepted)
                self.assertEqual(o3.checkpoint["sequence"], 3)
                self.assertEqual(o3.checkpoint["restored_from"], o1.checkpoint["id"])
                self.assertEqual(o3.active_head["sequence"], 3)

                # Undo / redo moves head without deleting seq 3
                ledger.undo()
                self.assertEqual(ledger.get_head()["sequence"], 2)
                ledger.redo()
                self.assertEqual(ledger.get_head()["sequence"], 3)
                self.assertEqual(len(ledger.list_checkpoints()), 3)

                ok, errs = ledger.verify_chain()
                self.assertTrue(ok, errs)

            # Tamper directly with SQLite and verify chain catches it
            conn = sqlite3.connect(str(Path(td) / ".atlas_ledger" / "ledger.sqlite"))
            conn.execute("UPDATE checkpoints SET label = 'tampered' WHERE sequence = 1")
            conn.commit()
            conn.close()
            with AtlasVerifiedLedger(Path(td) / ".atlas_ledger") as ledger2:
                ok2, errs2 = ledger2.verify_chain()
                self.assertFalse(ok2)
                self.assertTrue(any("tamper" in e for e in errs2))

    def test_turntable_six_canonical_poses(self) -> None:
        poses = compute_turntable_poses((0.0, 0.0, 0.016), radius=0.020)
        self.assertEqual([p.name for p in poses], ["front", "right", "back", "left", "top", "hero_3_4"])
        for p in poses:
            dx = p.location[0] - p.target[0]
            dy = p.location[1] - p.target[1]
            dz = p.location[2] - p.target[2]
            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            self.assertAlmostEqual(dist, p.distance, places=4)


class TestCrossAppBridges(unittest.TestCase):
    def test_godot_bridge_http_push_and_dropbox_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockSuiteServer(expected_token="godot-tok-99") as srv:
            tmp = Path(td)
            glb = tmp / "hero.glb"
            glb.write_bytes(b"glTF\x02\x00\x00\x00HERO_DATA")
            disc = tmp / "godot_bridge.json"
            disc.write_text(json.dumps({"port": srv.port, "token": "godot-tok-99"}))

            res = deliver_to_godot_bridge(
                glb_path=glb,
                asset_name="HeroGoblin",
                blender_ledger_checkpoint_id="chk-000003-deadbeef",
                provenance={"origin": "trellis", "trellis_seed": 77},
                outbox_dir=tmp / "outbox",
                discovery_path=disc,
                try_http_push=True,
            )
            self.assertTrue(res.ok)
            self.assertEqual(res.transport, "http_push")
            self.assertEqual(res.http_status, 200)
            manifest = json.loads(Path(res.manifest_path).read_text())
            self.assertEqual(manifest["schema"], "atlas-asset-bridge/v1")
            self.assertEqual(manifest["coordinate_system"], {"up": "+Y", "forward": "-Z", "units": "meters"})
            self.assertEqual(manifest["provenance"]["origin"], "trellis")

            # Closed Godot -> clean dropbox fallback
            res_drop = deliver_to_godot_bridge(
                glb_path=glb,
                asset_name="HeroGoblin",
                outbox_dir=tmp / "outbox_closed",
                discovery_path=tmp / "nonexistent_disc.json",
                try_http_push=False,
            )
            self.assertTrue(res_drop.ok)
            self.assertEqual(res_drop.transport, "dropbox")
            self.assertTrue(Path(res_drop.manifest_path).is_file())

    def test_dragonfruit_handoff_manifold_gate_hero_mask_and_push(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockSuiteServer(expected_token="df-tok-42") as srv:
            tmp = Path(td)
            stl = tmp / "goblin.stl"
            stl.write_bytes(b"solid atlas\nendsolid atlas\n")
            disc = tmp / "dragonfruit_bridge.json"
            disc.write_text(json.dumps({"port": srv.port, "token": "df-tok-42"}))

            # Non-manifold mesh refused unless explicitly overridden
            blocked = deliver_to_dragonfruit_handoff(
                mesh_path=stl,
                fmt="stl",
                checkpoint_id="chk-000001-12345678",
                name="Goblin",
                scale_mm=32.0,
                audit_report={"manifold": False, "watertight": False, "triangle_count": 100},
                handoff_dir=tmp / "df_blocked",
                discovery_path=disc,
            )
            self.assertFalse(blocked.ok)
            self.assertIn("non-manifold", blocked.error or "")

            # Clean manifold mesh + hero-surface mask pushes cleanly
            res = deliver_to_dragonfruit_handoff(
                mesh_path=stl,
                fmt="stl",
                checkpoint_id="chk-000003-12345678",
                name="Goblin",
                scale_mm=32.0,
                audit_report={
                    "manifold": True,
                    "watertight": True,
                    "triangle_count": 1200,
                    "bounds_mm": [22.0, 18.0, 32.0],
                    "min_wall_mm": 1.4,
                    "floating_island_count": 0,
                    "volume_cm3": 4.2,
                },
                hero_mask={"schema": "atlas-hero-mask/v1", "groups": [{"label": "face", "triangle_indices": [1, 2, 3]}]},
                handoff_dir=tmp / "df_ok",
                discovery_path=disc,
                try_http_push=True,
            )
            self.assertTrue(res.ok)
            self.assertEqual(res.transport, "http_push")
            self.assertEqual(res.http_status, 200)
            manifest = json.loads(Path(res.manifest_path).read_text())
            self.assertEqual(manifest["schema"], "atlas-mesh-handoff/v1")
            self.assertEqual(manifest["units"], "mm")
            self.assertEqual(manifest["up_axis"], "Z")
            self.assertTrue(Path(manifest["hero_mask_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
