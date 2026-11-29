#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Standalone out-of-process MIT TRELLIS.2-4B loopback HTTP worker for Atlas Creative Suite.

Implements contract: atlas-omni-ipc/v1 (POST /v1/atlas/3d/trellis + GET /health).
Strict license wall: imports ZERO GPLv3 (Blender) or AGPL-3.0 (DragonFruit) code.
Communicates exclusively via Bearer-authenticated localhost HTTP + atomic .glb files.

Backends:
  - gpu:     Real Microsoft TRELLIS.2-4B (Trellis2ImageTo3DPipeline + o_voxel.postprocess.to_glb)
             using pre-cached offline Hugging Face snapshots and Blackwell/Ada/Ampere .venv-runtime.
  - dry-run: Pure-CPU deterministic binary glTF 2.0 (.glb) generator for zero-GPU unit tests,
             CI, and Blender 5.2.5 LTS closed-loop Plan->Generate->Audit->Repair->Regenerate tests.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import secrets
import signal
import struct
import sys
import tempfile
import threading
import time
from typing import Any


SCHEMA_VERSION = "atlas-omni-ipc/v1"
DEFAULT_PORT = 47290
DEFAULT_DISCOVERY_PATH = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "atlas/trellis_worker.json"
TRELLIS_RUNTIME_ROOT = Path(os.environ.get("TRELLIS_ROOT", str(Path.home() / ".local/share/atlas/trellis")))
HF_HUB_ROOT = Path(os.environ.get("HF_HOME", str(Path.home() / ".cache/huggingface"))) / "hub"

PINNED_DEPS: dict[str, tuple[str, str]] = {
    "microsoft/TRELLIS.2-4B": (
        "models--microsoft--TRELLIS.2-4B",
        "af44b45f2e35a493886929c6d786e563ec68364d",
    ),
    "microsoft/TRELLIS-image-large": (
        "models--microsoft--TRELLIS-image-large",
        "25e0d31ffbebe4b5a97464dd851910efc3002d96",
    ),
    "facebook/dinov3-vitl16-pretrain-lvd1689m": (
        "models--facebook--dinov3-vitl16-pretrain-lvd1689m",
        "ea8dc2863c51be0a264bab82070e3e8836b02d51",
    ),
    "briaai/RMBG-2.0": (
        "models--briaai--RMBG-2.0",
        "5df4c9c76d8170882c34f6986e848ee07fd0ba43",
    ),
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def atomic_write_json(path: Path, obj: dict[str, Any], mode: int | None = None) -> None:
    raw = json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
    atomic_write_bytes(path, raw, mode=mode)


def resolve_cached_dependencies(hf_root: Path = HF_HUB_ROOT) -> tuple[dict[str, str], list[str]]:
    resolved: dict[str, str] = {}
    missing: list[str] = []
    for repo_id, (folder, rev) in PINNED_DEPS.items():
        snap = hf_root / folder / "snapshots" / rev
        if snap.is_dir():
            resolved[repo_id] = str(snap)
        else:
            missing.append(f"{repo_id}@{rev}")
    return resolved, missing


# ---------------------------------------------------------------------------
# Minimal pure-stdlib binary glTF 2.0 (.glb) builder for CPU dry-run mode
# ---------------------------------------------------------------------------

def _build_glb_bytes(
    vertices: list[tuple[float, float, float]],
    triangles: list[tuple[int, int, int]],
    *,
    mesh_name: str = "TrellisAsset",
    base_color: tuple[float, float, float, float] = (0.38, 0.56, 0.24, 1.0),
) -> bytes:
    """Pack vertices (Y-up meters) and triangle indices into a valid glTF 2.0 binary (.glb)."""
    if not vertices or not triangles:
        raise ValueError("Cannot pack empty mesh into GLB")

    pos_bytes = bytearray()
    xs, ys, zs = [], [], []
    for x, y, z in vertices:
        fx, fy, fz = float(x), float(y), float(z)
        xs.append(fx)
        ys.append(fy)
        zs.append(fz)
        pos_bytes.extend(struct.pack("<fff", fx, fy, fz))

    idx_bytes = bytearray()
    for a, b, c in triangles:
        idx_bytes.extend(struct.pack("<III", int(a), int(b), int(c)))

    # 4-byte alignment
    while len(pos_bytes) % 4:
        pos_bytes.append(0)
    pos_len = len(pos_bytes)
    while len(idx_bytes) % 4:
        idx_bytes.append(0)
    idx_len = len(idx_bytes)
    bin_blob = bytes(pos_bytes) + bytes(idx_bytes)

    gltf = {
        "asset": {"version": "2.0", "generator": "atlas-trellis-worker/1.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": mesh_name, "mesh": 0}],
        "materials": [
            {
                "name": f"{mesh_name}Mat",
                "pbrMetallicRoughness": {
                    "baseColorFactor": list(base_color),
                    "metallicFactor": 0.15,
                    "roughnessFactor": 0.42,
                },
            }
        ],
        "meshes": [
            {
                "name": mesh_name,
                "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0, "mode": 4}],
            }
        ],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": pos_len, "target": 34962},
            {"buffer": 0, "byteOffset": pos_len, "byteLength": idx_len, "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(vertices),
                "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
            },
            {
                "bufferView": 1,
                "componentType": 5125,
                "count": len(triangles) * 3,
                "type": "SCALAR",
                "min": [0],
                "max": [len(vertices) - 1],
            },
        ],
    }

    json_chunk = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_chunk) % 4:
        json_chunk += b" "

    total_len = 12 + 8 + len(json_chunk) + 8 + len(bin_blob)
    header = struct.pack("<III", 0x46546C67, 2, total_len)  # 'glTF', version 2
    chunk0 = struct.pack("<II", len(json_chunk), 0x4E4F534A) + json_chunk  # 'JSON'
    chunk1 = struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob  # 'BIN\0'
    return header + chunk0 + chunk1


def _make_faceted_totem_mesh(
    height_m: float,
    seed: int = 42,
    *,
    drop_bottom_tris: int = 0,
    add_floating_island: bool = False,
    add_loose_verts: bool = False,
    collapse_pancake: bool = False,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Generate a deterministic Y-up (glTF convention) manifold sculptural prism resting at y=0."""
    sides = 8 + (abs(seed) % 5)  # 8..12 sides
    r_base = height_m * 0.34
    r_mid = height_m * (0.42 if not collapse_pancake else 0.04)
    r_top = height_m * 0.24
    y0 = 0.0
    y1 = height_m * (0.35 if not collapse_pancake else 0.02)
    y2 = height_m * (0.72 if not collapse_pancake else 0.04)
    y3 = height_m if not collapse_pancake else height_m * 0.05

    verts: list[tuple[float, float, float]] = [
        (0.0, y0, 0.0),  # 0: bottom center
        (0.0, y3, 0.0),  # 1: top apex
    ]
    ring0: list[int] = []
    ring1: list[int] = []
    ring2: list[int] = []
    for i in range(sides):
        ang = (2.0 * math.pi * i) / sides
        wobble = 1.0 + 0.08 * math.sin(ang * 3.0 + seed * 0.37)
        c, s = math.cos(ang), math.sin(ang)
        ring0.append(len(verts))
        verts.append((r_base * c, y0, r_base * s))
        ring1.append(len(verts))
        verts.append((r_mid * wobble * c, y1, r_mid * wobble * s))
        ring2.append(len(verts))
        verts.append((r_top * wobble * c, y2, r_top * wobble * s))

    tris: list[tuple[int, int, int]] = []
    # Outward normals in right-handed Y-up:
    # Bottom cap (normal -Y): (0, ring0[i], ring0[j]) when ring goes +X -> +Z (CW from +Y)
    for i in range(sides):
        j = (i + 1) % sides
        # Bottom cap
        tris.append((0, ring0[i], ring0[j]))
        # Lower band (ring0 -> ring1)
        tris.append((ring0[i], ring1[i], ring1[j]))
        tris.append((ring0[i], ring1[j], ring0[j]))
        # Upper band (ring1 -> ring2)
        tris.append((ring1[i], ring2[i], ring2[j]))
        tris.append((ring1[i], ring2[j], ring1[j]))
        # Top cap (ring2 -> apex 1)
        tris.append((ring2[i], 1, ring2[j]))

    if drop_bottom_tris > 0:
        # Remove boundary triangles from the upper side band to create a clean hole for repair tests
        tris = tris[drop_bottom_tris:]

    if add_floating_island:
        # Detached tetrahedron floating cleanly above the main mesh
        base_idx = len(verts)
        fy = y3 + height_m * 0.28
        fr = height_m * 0.06
        verts.extend(
            [
                (0.0, fy, 0.0),
                (fr, fy, 0.0),
                (0.0, fy, fr),
                (0.0, fy + fr, 0.0),
            ]
        )
        tris.extend(
            [
                (base_idx, base_idx + 2, base_idx + 1),
                (base_idx, base_idx + 1, base_idx + 3),
                (base_idx + 1, base_idx + 2, base_idx + 3),
                (base_idx + 2, base_idx, base_idx + 3),
            ]
        )

    if add_loose_verts:
        verts.append((height_m * 0.8, height_m * 0.5, 0.0))
        verts.append((-height_m * 0.8, height_m * 0.5, 0.0))

    return verts, tris


class TrellisDryRunBackend:
    """Zero-GPU deterministic binary glTF 2.0 (.glb) backend for testing and closed-loop validation."""

    name = "trellis2-dry-run-cpu"
    model_id = "microsoft/TRELLIS.2-4B"
    model_revision = PINNED_DEPS["microsoft/TRELLIS.2-4B"][1]

    def generate(self, req: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        prompt = str(req.get("prompt", "")).strip() or "atlas organic asset"
        out_dir = Path(str(req["output_dir"])).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        seed = int(req.get("seed", 42))
        attempt = int(req.get("attempt", 0))
        target_height_mm = max(2.0, float(req.get("target_height_mm", 32.0)))
        height_m = target_height_mm / 1000.0
        profile = str(req.get("dry_run_profile", "clean")).strip().lower()

        # Sequence profiles let end-to-end tests exercise repair and regeneration deterministically
        if profile == "unfixable_then_clean":
            effective = "collapse_pancake" if attempt == 0 else "clean"
        elif profile == "degrading_retry":
            effective = "clean" if attempt == 0 else "collapse_pancake"
        else:
            effective = profile

        drop_tris = 2 if effective == "repairable_hole" else 0
        add_island = effective == "repairable_floating_island"
        add_loose = effective in ("repairable_hole", "repairable_floating_island")
        collapse = effective == "collapse_pancake"

        verts, tris = _make_faceted_totem_mesh(
            height_m=height_m,
            seed=seed,
            drop_bottom_tris=drop_tris,
            add_floating_island=add_island,
            add_loose_verts=add_loose,
            collapse_pancake=collapse,
        )
        glb_bytes = _build_glb_bytes(verts, tris, mesh_name=f"TrellisAsset_s{seed}_a{attempt}")
        prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        fname = f"trellis_{prompt_sha[:10]}_s{seed}_a{attempt}.glb"
        asset_path = out_dir / fname
        atomic_write_bytes(asset_path, glb_bytes)
        file_sha = sha256_file(asset_path)

        meta = {
            "schema": SCHEMA_VERSION,
            "asset_path": str(asset_path),
            "sha256": file_sha,
            "format": "glb",
            "seed": seed,
            "attempt": attempt,
            "prompt": prompt,
            "prompt_sha256": prompt_sha,
            "triangle_count": len(tris),
            "vertex_count": len(verts),
            "target_height_mm": target_height_mm,
            "model": self.model_id,
            "model_revision": self.model_revision,
            "backend": self.name,
            "dry_run_profile": effective,
            "elapsed_s": round(time.monotonic() - started, 4),
            "vram_peak_mib": 0.0,
        }
        atomic_write_json(asset_path.with_suffix(".trellis_meta.json"), meta)
        return meta


class Trellis2GpuBackend:
    """Real Microsoft TRELLIS.2-4B GPU inference backend (lazy-loaded on first GPU request)."""

    name = "trellis2-4b-gpu"
    model_id = "microsoft/TRELLIS.2-4B"
    model_revision = PINNED_DEPS["microsoft/TRELLIS.2-4B"][1]

    def __init__(self, upstream_dir: Path | None = None, hf_root: Path = HF_HUB_ROOT) -> None:
        self.upstream_dir = upstream_dir or (TRELLIS_RUNTIME_ROOT / "upstream")
        self.hf_root = hf_root
        self._lock = threading.Lock()
        self._pipelines: dict[int, Any] = {}  # resolution -> loaded Trellis2ImageTo3DPipeline
        self._config_dirs: dict[int, Path] = {}

    def _ensure_pipeline(self, resolution: int) -> Any:
        if resolution in self._pipelines:
            return self._pipelines[resolution]
        os.environ.setdefault("ATTN_BACKEND", "xformers")
        os.environ.setdefault("SPARSE_ATTN_BACKEND", "xformers")
        os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        if str(self.upstream_dir) not in sys.path:
            sys.path.insert(0, str(self.upstream_dir))

        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA GPU unavailable for Trellis2GpuBackend")

        deps, missing = resolve_cached_dependencies(self.hf_root)
        if missing:
            raise RuntimeError(f"Missing locally cached TRELLIS.2 dependencies: {', '.join(missing)}")

        model_path = Path(deps[self.model_id])
        config = json.loads((model_path / "pipeline.json").read_text(encoding="utf-8"))
        cargs = config["args"]
        if resolution == 512:
            cargs["models"] = {k: v for k, v in cargs["models"].items() if not k.endswith("_1024")}
        for key, value in list(cargs["models"].items()):
            if value.startswith("microsoft/TRELLIS-image-large/"):
                cargs["models"][key] = value.replace(
                    "microsoft/TRELLIS-image-large", deps["microsoft/TRELLIS-image-large"], 1
                )
            else:
                cargs["models"][key] = str(model_path / value)
        for key in ("image_cond_model", "rembg_model"):
            repo = cargs[key]["args"]["model_name"]
            if repo in deps:
                cargs[key]["args"]["model_name"] = deps[repo]

        cfg_dir = Path(tempfile.mkdtemp(prefix=f"atlas_trellis2_cfg_{resolution}_"))
        atomic_write_json(cfg_dir / "pipeline.json", config)
        self._config_dirs[resolution] = cfg_dir

        from trellis2.pipelines import Trellis2ImageTo3DPipeline

        pipeline = Trellis2ImageTo3DPipeline.from_pretrained(str(cfg_dir))
        total_vram_gib = torch.cuda.get_device_properties(0).total_memory / (1024.0 ** 3)
        # Keep weights GPU-resident on >=40 GiB cards (e.g. PRO 6000 96 GiB) to cut host RAM & speed up inference
        pipeline.low_vram = total_vram_gib < 40.0
        pipeline.cuda()
        self._pipelines[resolution] = pipeline
        return pipeline

    def generate(self, req: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        prompt = str(req.get("prompt", "")).strip() or "atlas trellis 3d asset"
        out_dir = Path(str(req["output_dir"])).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        seed = int(req.get("seed", 42))
        attempt = int(req.get("attempt", 0))
        resolution = int(req.get("resolution", 512))
        if resolution not in (512, 1024):
            resolution = 512
        steps = max(4, min(50, int(req.get("steps", 12))))
        guidance = float(req.get("guidance", 7.5))
        texture_size = int(req.get("texture_size", 1024))
        decimation_target = max(1000, min(500000, int(req.get("decimation_target", 100000))))
        remesh = bool(req.get("remesh", False))
        target_height_mm = max(2.0, float(req.get("target_height_mm", 32.0)))

        # Resolve reference image (TRELLIS.2-4B is image-conditioned)
        img_bytes: bytes | None = None
        if req.get("reference_image_b64"):
            img_bytes = base64.b64decode(str(req["reference_image_b64"]))
        elif req.get("reference_image_path"):
            p = Path(str(req["reference_image_path"]))
            if not p.is_file():
                raise ValueError(f"reference_image_path not found: {p}")
            img_bytes = p.read_bytes()
        if not img_bytes:
            raise ValueError(
                "TRELLIS.2-4B requires image conditioning: pass reference_image_b64 or reference_image_path"
            )

        with self._lock:
            import io
            import numpy as np
            from PIL import Image, ImageOps
            import torch

            pipeline = self._ensure_pipeline(resolution)
            import o_voxel

            image = ImageOps.exif_transpose(Image.open(io.BytesIO(img_bytes)))
            torch.cuda.reset_peak_memory_stats()

            params = {"steps": steps, "guidance_strength": guidance}
            tex_params = {"steps": steps, "guidance_strength": float(req.get("texture_guidance", 1.0))}
            with torch.inference_mode():
                meshes = pipeline.run(
                    image,
                    seed=seed,
                    pipeline_type="512" if resolution == 512 else f"{resolution}_cascade",
                    sparse_structure_sampler_params=params,
                    shape_slat_sampler_params=params,
                    tex_slat_sampler_params=tex_params,
                    preprocess_image=bool(req.get("preprocess_image", True)),
                )
                mesh = meshes[0]
                mesh.simplify(16777216)
                glb_mesh = o_voxel.postprocess.to_glb(
                    vertices=mesh.vertices,
                    faces=mesh.faces,
                    attr_volume=mesh.attrs,
                    coords=mesh.coords,
                    attr_layout=mesh.layout,
                    voxel_size=mesh.voxel_size,
                    aabb=[[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]],
                    decimation_target=decimation_target,
                    texture_size=texture_size,
                    remesh=remesh,
                    verbose=False,
                )

            if not np.isfinite(glb_mesh.vertices).all() or len(glb_mesh.faces) == 0:
                raise RuntimeError("TRELLIS.2 produced empty or non-finite geometry")

            # Normalize to target_height_mm in meters (glTF Y-up) resting on y=0
            verts = np.asarray(glb_mesh.vertices, dtype=np.float64)
            y_min, y_max = float(verts[:, 1].min()), float(verts[:, 1].max())
            cur_h = max(y_max - y_min, 1e-6)
            scale = (target_height_mm / 1000.0) / cur_h
            cx = 0.5 * (float(verts[:, 0].min()) + float(verts[:, 0].max()))
            cz = 0.5 * (float(verts[:, 2].min()) + float(verts[:, 2].max()))
            verts[:, 0] = (verts[:, 0] - cx) * scale
            verts[:, 1] = (verts[:, 1] - y_min) * scale
            verts[:, 2] = (verts[:, 2] - cz) * scale
            glb_mesh.vertices = verts

            prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            fname = f"trellis2_{prompt_sha[:10]}_s{seed}_a{attempt}.glb"
            asset_path = out_dir / fname
            tmp_glb = asset_path.with_name(f".{asset_path.name}.{os.getpid()}.tmp.glb")
            glb_mesh.export(str(tmp_glb), extension_webp=False)
            with open(tmp_glb, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp_glb, asset_path)
            file_sha = sha256_file(asset_path)
            peak_mib = round(torch.cuda.max_memory_allocated() / 1048576.0, 2)

            meta = {
                "schema": SCHEMA_VERSION,
                "asset_path": str(asset_path),
                "sha256": file_sha,
                "format": "glb",
                "seed": seed,
                "attempt": attempt,
                "prompt": prompt,
                "prompt_sha256": prompt_sha,
                "triangle_count": int(len(glb_mesh.faces)),
                "vertex_count": int(len(glb_mesh.vertices)),
                "target_height_mm": target_height_mm,
                "resolution": resolution,
                "model": self.model_id,
                "model_revision": self.model_revision,
                "backend": self.name,
                "elapsed_s": round(time.monotonic() - started, 3),
                "vram_peak_mib": peak_mib,
            }
            atomic_write_json(asset_path.with_suffix(".trellis_meta.json"), meta)
            return meta


class TrellisWorkerServer:
    """Thread-safe loopback HTTP server wrapping a TRELLIS backend with Bearer auth."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = DEFAULT_PORT,
        backend_mode: str = "dry-run",
        token: str | None = None,
        discovery_path: Path | None = DEFAULT_DISCOVERY_PATH,
        hf_root: Path = HF_HUB_ROOT,
    ) -> None:
        self.host = host
        self.requested_port = int(port)
        self.backend_mode = backend_mode
        self.token = token or secrets.token_hex(24)
        self.discovery_path = discovery_path
        self.hf_root = hf_root
        self.started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.requests_served = 0
        self.busy = False
        self._state_lock = threading.Lock()
        self.backend: Any = (
            Trellis2GpuBackend(hf_root=hf_root) if backend_mode == "gpu" else TrellisDryRunBackend()
        )
        self._httpd: ThreadingHTTPServer | None = None
        self.port: int = self.requested_port

    def _make_handler(self):
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    return False
                supplied = auth[7:].strip()
                return secrets.compare_digest(supplied, srv.token)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.rstrip("/") in ("/health", "/v1/health"):
                    deps, missing = resolve_cached_dependencies(srv.hf_root)
                    self._send_json(
                        200,
                        {
                            "schema": SCHEMA_VERSION,
                            "status": "ok",
                            "backend": srv.backend.name,
                            "backend_mode": srv.backend_mode,
                            "model": srv.backend.model_id,
                            "model_revision": srv.backend.model_revision,
                            "weights_cached": len(missing) == 0,
                            "missing_deps": missing,
                            "cached_repos": sorted(deps.keys()),
                            "requests_served": srv.requests_served,
                            "busy": srv.busy,
                            "port": srv.port,
                            "started_at": srv.started_at,
                        },
                    )
                    return
                self._send_json(404, {"error": f"Unknown route: {self.path}"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path.rstrip("/") != "/v1/atlas/3d/trellis":
                    self._send_json(404, {"error": f"Unknown route: {self.path}"})
                    return
                if not self._check_auth():
                    self._send_json(401, {"error": "Unauthorized: missing or invalid Bearer token"})
                    return
                try:
                    clen = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(clen) if clen > 0 else b"{}"
                    req = json.loads(raw.decode("utf-8"))
                    if not isinstance(req, dict):
                        raise ValueError("JSON body must be an object")
                    if not req.get("output_dir"):
                        raise ValueError("output_dir is required")
                    fmt = str(req.get("format", "glb")).lower().lstrip(".")
                    if fmt != "glb":
                        raise ValueError(f"Unsupported format {fmt!r}; only 'glb' is supported")
                except (ValueError, UnicodeDecodeError) as exc:
                    self._send_json(422, {"error": f"Invalid request: {exc}"})
                    return

                with srv._state_lock:
                    srv.busy = True
                try:
                    result = srv.backend.generate(req)
                    with srv._state_lock:
                        srv.requests_served += 1
                    self._send_json(200, result)
                except ValueError as exc:
                    self._send_json(422, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
                finally:
                    with srv._state_lock:
                        srv.busy = False

        return Handler

    def start(self) -> int:
        handler_cls = self._make_handler()
        try:
            self._httpd = ThreadingHTTPServer((self.host, self.requested_port), handler_cls)
        except OSError:
            self._httpd = ThreadingHTTPServer((self.host, 0), handler_cls)
        self.port = int(self._httpd.server_address[1])
        if self.discovery_path is not None:
            disc = {
                "schema": SCHEMA_VERSION,
                "host": self.host,
                "port": self.port,
                "endpoint": f"http://{self.host}:{self.port}/v1/atlas/3d/trellis",
                "health_endpoint": f"http://{self.host}:{self.port}/health",
                "token": self.token,
                "backend": self.backend.name,
                "backend_mode": self.backend_mode,
                "model": self.backend.model_id,
                "pid": os.getpid(),
                "started_at": self.started_at,
            }
            atomic_write_json(self.discovery_path, disc, mode=0o600)
        return self.port

    def serve_forever(self) -> None:
        assert self._httpd is not None
        self._httpd.serve_forever(poll_interval=0.25)

    def serve_in_background(self) -> threading.Thread:
        assert self._httpd is not None
        t = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        return t

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self.discovery_path is not None and self.discovery_path.is_file():
            try:
                data = json.loads(self.discovery_path.read_text(encoding="utf-8"))
                if int(data.get("pid", -1)) == os.getpid():
                    self.discovery_path.unlink(missing_ok=True)
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Out-of-process MIT TRELLIS.2-4B loopback HTTP worker")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--backend", choices=("dry-run", "gpu"), default="dry-run")
    ap.add_argument("--discovery-path", default=str(DEFAULT_DISCOVERY_PATH))
    ap.add_argument("--no-discovery", action="store_true")
    ap.add_argument("--self-check", action="store_true", help="Print cached dependency status and exit")
    args = ap.parse_args(argv)

    if args.self_check:
        deps, missing = resolve_cached_dependencies()
        print(
            json.dumps(
                {
                    "schema": SCHEMA_VERSION,
                    "backend": args.backend,
                    "weights_cached": len(missing) == 0,
                    "missing_deps": missing,
                    "cached_repos": deps,
                    "runtime_venv_python": str(TRELLIS_RUNTIME_ROOT / ".venv-runtime/bin/python"),
                    "runtime_venv_exists": (TRELLIS_RUNTIME_ROOT / ".venv-runtime/bin/python").is_file(),
                    "upstream_exists": (TRELLIS_RUNTIME_ROOT / "upstream/trellis2").is_dir(),
                },
                indent=2,
            )
        )
        return 0 if not missing else 1

    disc_path = None if args.no_discovery else Path(args.discovery_path)
    srv = TrellisWorkerServer(
        host=args.host,
        port=args.port,
        backend_mode=args.backend,
        discovery_path=disc_path,
    )
    port = srv.start()
    print(
        json.dumps(
            {
                "event": "trellis_worker_started",
                "host": args.host,
                "port": port,
                "backend": srv.backend.name,
                "discovery_path": str(disc_path) if disc_path else None,
            }
        ),
        flush=True,
    )

    def _stop(_sig: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        srv.serve_forever()
    finally:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
