"""Out-of-process 1-click export bridges for Godot by Atlas (MIT) and DragonFruit by Atlas (AGPL-3.0).

Strictly writes atomic files + optional loopback HTTP push so Atlas Forge (GPLv3) shares zero code
or linked libraries with Godot (MIT) or DragonFruit (AGPL-3.0).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
from typing import Any
import uuid


GODOT_BRIDGE_SCHEMA = "atlas-asset-bridge/v1"
DRAGONFRUIT_HANDOFF_SCHEMA = "atlas-mesh-handoff/v1"

DEFAULT_GODOT_PORT = 47192
DEFAULT_DRAGONFRUIT_PORT = 47391


@dataclass(frozen=True)
class BridgeDeliveryResult:
    ok: bool
    transport: str  # "http_push" | "dropbox" | "error"
    manifest_path: str
    payload_path: str
    payload_sha256: str
    http_status: int | None = None
    response: dict[str, Any] | None = None
    error: str | None = None


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def atomic_write_json(path: Path, obj: dict[str, Any]) -> None:
    raw = json.dumps(obj, indent=2, sort_keys=False, ensure_ascii=False).encode("utf-8") + b"\n"
    atomic_write_bytes(path, raw)


def _read_discovery(path: Path, default_port: int) -> tuple[int, str | None]:
    if not path.is_file():
        return default_port, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port = int(data.get("port", default_port))
        token = data.get("token")
        return port, (str(token) if token else None)
    except (OSError, ValueError, TypeError):
        return default_port, None


def _try_loopback_post(
    port: int,
    endpoint_path: str,
    payload: dict[str, Any],
    token: str | None = None,
    timeout_s: float = 3.0,
) -> tuple[bool, int | None, dict[str, Any] | None, str | None]:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(raw)),
        "X-Atlas-App": "blender-by-atlas",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_s)
    try:
        conn.request("POST", endpoint_path, body=raw, headers=headers)
        resp = conn.getresponse()
        body_raw = resp.read()
        parsed = json.loads(body_raw.decode("utf-8")) if body_raw else {}
        return (200 <= resp.status < 300), resp.status, parsed, None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return False, None, None, f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()


def deliver_to_godot_bridge(
    *,
    glb_path: str | Path,
    asset_name: str,
    atlas_asset_id: str | None = None,
    revision: int = 1,
    source_blend_path: str | None = None,
    blender_ledger_checkpoint_id: str | None = None,
    mesh_verification: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    import_intent: dict[str, Any] | None = None,
    outbox_dir: str | Path | None = None,
    discovery_path: str | Path | None = None,
    try_http_push: bool = True,
) -> BridgeDeliveryResult:
    """Write atomic .atlas_asset.json (atlas-asset-bridge/v1) and push to Godot or dropbox."""
    glb = Path(glb_path).resolve()
    if not glb.is_file():
        return BridgeDeliveryResult(
            ok=False,
            transport="error",
            manifest_path="",
            payload_path=str(glb),
            payload_sha256="",
            error=f"Missing GLB payload: {glb}",
        )

    asset_uuid = atlas_asset_id or str(uuid.uuid4())
    glb_sha = sha256_file(glb)
    blend_sha = sha256_file(source_blend_path) if source_blend_path and Path(source_blend_path).is_file() else None
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    manifest: dict[str, Any] = {
        "schema": GODOT_BRIDGE_SCHEMA,
        "atlas_asset_id": asset_uuid,
        "revision": int(revision),
        "source_app": "blender-by-atlas",
        "asset_name": asset_name,
        "glb_path": str(glb),
        "glb_sha256": glb_sha,
        "source_blend_path": str(Path(source_blend_path).resolve()) if source_blend_path else None,
        "source_blend_sha256": blend_sha,
        "blender_ledger_checkpoint_id": blender_ledger_checkpoint_id,
        "created_at": ts,
        "coordinate_system": {"up": "+Y", "forward": "-Z", "units": "meters"},
    }
    if mesh_verification is not None:
        manifest["mesh_verification"] = mesh_verification
    if provenance is not None:
        manifest["provenance"] = provenance
    manifest["import_intent"] = import_intent or {
        "target_project_dir": None,
        "target_res_dir": "res://assets/from_blender",
        "auto_place_in_scene": True,
        "replace_existing_by_asset_id": True,
        "preserve_godot_scripts_and_transforms": True,
        "generate_collision": "auto",
    }

    dest_dir = Path(outbox_dir) if outbox_dir is not None else glb.parent
    manifest_path = dest_dir / f"{glb.stem}.atlas_asset.json"
    atomic_write_json(manifest_path, manifest)

    if try_http_push:
        disc = Path(discovery_path) if discovery_path else Path.home() / ".local/state/atlas/godot_bridge.json"
        port, token = _read_discovery(disc, DEFAULT_GODOT_PORT)
        ok, status, resp, _err = _try_loopback_post(port, "/v1/bridge/import", manifest, token=token)
        if ok:
            return BridgeDeliveryResult(
                ok=True,
                transport="http_push",
                manifest_path=str(manifest_path),
                payload_path=str(glb),
                payload_sha256=glb_sha,
                http_status=status,
                response=resp,
            )

    return BridgeDeliveryResult(
        ok=True,
        transport="dropbox",
        manifest_path=str(manifest_path),
        payload_path=str(glb),
        payload_sha256=glb_sha,
    )


def deliver_to_dragonfruit_handoff(
    *,
    mesh_path: str | Path,
    fmt: str,
    checkpoint_id: str,
    name: str,
    scale_mm: float,
    audit_report: dict[str, Any] | None = None,
    hero_mask: dict[str, Any] | None = None,
    atlas_asset_id: str | None = None,
    revision: int = 1,
    source_blend_path: str | None = None,
    verified_ledger_chain_hash: str | None = None,
    allow_non_manifold: bool = False,
    handoff_dir: str | Path | None = None,
    discovery_path: str | Path | None = None,
    try_http_push: bool = True,
    http_timeout_s: float = 120.0,
) -> BridgeDeliveryResult:
    """Write atomic atlas-mesh-handoff/v1 manifest (+ optional hero mask) and push to DragonFruit or dropbox."""
    fmt_norm = fmt.lower().lstrip(".")
    if fmt_norm not in ("stl", "3mf"):
        return BridgeDeliveryResult(
            ok=False,
            transport="error",
            manifest_path="",
            payload_path=str(mesh_path),
            payload_sha256="",
            error=f"Unsupported DragonFruit format {fmt!r}; expected 'stl' or '3mf'",
        )
    mesh = Path(mesh_path).resolve()
    if not mesh.is_file():
        return BridgeDeliveryResult(
            ok=False,
            transport="error",
            manifest_path="",
            payload_path=str(mesh),
            payload_sha256="",
            error=f"Missing mesh payload: {mesh}",
        )

    if audit_report is not None and not audit_report.get("manifold", True) and not allow_non_manifold:
        return BridgeDeliveryResult(
            ok=False,
            transport="error",
            manifest_path="",
            payload_path=str(mesh),
            payload_sha256=sha256_file(mesh),
            error="Refused DragonFruit handoff: mesh is non-manifold (repair first or pass allow_non_manifold=True)",
        )

    handoff_uuid = str(uuid.uuid4())
    dest_dir = Path(handoff_dir) if handoff_dir is not None else (Path.home() / ".local/share/atlas/handoff/dragonfruit")
    dest_dir.mkdir(parents=True, exist_ok=True)

    mesh_sha = sha256_file(mesh)
    hero_mask_path: str | None = None
    hero_mask_sha: str | None = None
    if hero_mask is not None:
        hm_file = dest_dir / f"{handoff_uuid}.hero_mask.json"
        atomic_write_json(hm_file, hero_mask)
        hero_mask_path = str(hm_file.resolve())
        hero_mask_sha = sha256_file(hm_file)

    blend_sha = sha256_file(source_blend_path) if source_blend_path and Path(source_blend_path).is_file() else None
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    metadata: dict[str, Any] = {
        "name": name,
        "scale_mm": float(scale_mm),
        "source_blend_path": str(Path(source_blend_path).resolve()) if source_blend_path else None,
        "source_blend_sha256": blend_sha,
        "verified_ledger_chain_hash": verified_ledger_chain_hash,
    }
    if audit_report is not None:
        metadata.update(
            {
                "bounds_mm": audit_report.get("bounds_mm"),
                "manifold": bool(audit_report.get("manifold", False)),
                "watertight": bool(audit_report.get("watertight", False)),
                "triangle_count": int(audit_report.get("triangle_count", 0)),
                "min_wall_mm": audit_report.get("min_wall_mm"),
                "island_count_est": audit_report.get("floating_island_count"),
                "volume_cm3": audit_report.get("volume_cm3"),
            }
        )

    manifest: dict[str, Any] = {
        "schema": DRAGONFRUIT_HANDOFF_SCHEMA,
        "source_app": "blender-by-atlas",
        "atlas_asset_id": atlas_asset_id or handoff_uuid,
        "revision": int(revision),
        "checkpoint_id": checkpoint_id,
        "mesh_path": str(mesh),
        "format": fmt_norm,
        "sha256": mesh_sha,
        "units": "mm",
        "up_axis": "Z",
        "hero_mask_path": hero_mask_path,
        "hero_mask_sha256": hero_mask_sha,
        "created_at": ts,
        "metadata": metadata,
    }

    manifest_path = dest_dir / f"{handoff_uuid}.handoff.json"
    atomic_write_json(manifest_path, manifest)

    if try_http_push:
        disc = Path(discovery_path) if discovery_path else Path.home() / ".local/state/atlas/dragonfruit_bridge.json"
        port, token = _read_discovery(disc, DEFAULT_DRAGONFRUIT_PORT)
        ok, status, resp, err = _try_loopback_post(
            port, "/v1/handoff/mesh", manifest, token=token, timeout_s=http_timeout_s
        )
        if ok:
            return BridgeDeliveryResult(
                ok=True,
                transport="http_push",
                manifest_path=str(manifest_path),
                payload_path=str(mesh),
                payload_sha256=mesh_sha,
                http_status=status,
                response=resp,
            )
        if status is not None or err is not None:
            return BridgeDeliveryResult(
                ok=True,
                transport="dropbox",
                manifest_path=str(manifest_path),
                payload_path=str(mesh),
                payload_sha256=mesh_sha,
                http_status=status,
                response=resp,
                error=err,
            )

    return BridgeDeliveryResult(
        ok=True,
        transport="dropbox",
        manifest_path=str(manifest_path),
        payload_path=str(mesh),
        payload_sha256=mesh_sha,
    )
