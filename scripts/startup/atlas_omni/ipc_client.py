"""Out-of-process HTTP/SSE IPC client for atlas-ingine (ingine-serve) and Atlas Omni slots.

Implements contract: atlas-omni-ipc/v1 (contracts/ingine_ipc_contract.json).
Strictly standard-library Python so Atlas Forge (GPLv3) communicates with atlas-ingine (Apache-2.0)
and TRELLIS (MIT) solely across a loopback process boundary with zero shared libraries.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
from typing import Any, Callable, Iterator
from urllib.parse import urlparse


PROTOCOL_VERSION = "atlas-omni-ipc/v1"
DEFAULT_ENDPOINT = "http://127.0.0.1:8003"
MAX_SIGHT_IMAGES = 16


@dataclass(frozen=True)
class IngineHealth:
    online: bool
    status: str = "offline"
    model: str = ""
    model_family: str = ""
    kv_cache_mode: str = ""
    loop_passes: int = 0
    supports_structured_output: bool = False
    waiting: int = 0
    running: int = 0
    active: int = 0
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TrellisResult:
    ok: bool
    asset_path: str = ""
    sha256: str = ""
    format: str = "glb"
    seed: int | None = None
    prompt_sha256: str = ""
    triangle_count: int = 0
    error: str | None = None
    backend: str = ""
    model: str = ""
    elapsed_s: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SculptAlphaResult:
    ok: bool
    image_path: str = ""
    sha256: str = ""
    prompt: str = ""
    prompt_sha256: str = ""
    seed: int | None = None
    endpoint_used: str = ""
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def encode_png_data_uri(png_bytes: bytes) -> str:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class AtlasIngineClient:
    """Loopback HTTP/SSE client for shared ingine-serve (127.0.0.1:8003)."""

    def __init__(
        self,
        base_url: str | None = None,
        project_uuid: str = "default",
        timeout_s: float = 15.0,
    ) -> None:
        resolved = base_url or os.environ.get("ATLAS_INGINE_URL") or DEFAULT_ENDPOINT
        self.base_url = resolved.rstrip("/")
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"Invalid ATLAS_INGINE_URL: {self.base_url!r}")
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self.project_uuid = project_uuid
        self.timeout_s = timeout_s

    def scope_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "X-Atlas-Client-Scope": f"blender:{self.project_uuid}",
            "X-Atlas-App": "blender-by-atlas",
            "X-Atlas-Protocol": PROTOCOL_VERSION,
        }
        if extra:
            headers.update(extra)
        return headers

    def _connect(self, timeout_s: float | None = None) -> http.client.HTTPConnection:
        t = self.timeout_s if timeout_s is None else timeout_s
        if self._scheme == "https":
            return http.client.HTTPSConnection(self._host, self._port, timeout=t)
        return http.client.HTTPConnection(self._host, self._port, timeout=t)

    def _get_json(self, path: str, timeout_s: float = 3.0) -> tuple[int, dict[str, Any]]:
        conn = self._connect(timeout_s=timeout_s)
        try:
            conn.request("GET", f"{self._base_path}{path}", headers=self.scope_headers())
            resp = conn.getresponse()
            raw = resp.read()
            body = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, body
        finally:
            conn.close()

    def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        timeout_s: float | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        hdrs: dict[str, str] = {
            "Content-Type": "application/json",
            "Content-Length": str(len(raw_body)),
        }
        if extra_headers:
            hdrs.update(extra_headers)
        headers = self.scope_headers(hdrs)
        conn = self._connect(timeout_s=timeout_s)
        try:
            conn.request("POST", f"{self._base_path}{path}", body=raw_body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            parsed = json.loads(data.decode("utf-8")) if data else {}
            return resp.status, parsed
        finally:
            conn.close()

    def health(self, timeout_s: float = 2.0) -> IngineHealth:
        try:
            status, body = self._get_json("/health", timeout_s=timeout_s)
            if status != 200:
                return IngineHealth(online=False, status="error", error=f"HTTP {status}", raw=body)
            return IngineHealth(
                online=body.get("status") == "ok",
                status=str(body.get("status", "unknown")),
                model=str(body.get("model", "")),
                model_family=str(body.get("model_family", "")),
                kv_cache_mode=str(body.get("kv_cache_mode", "")),
                loop_passes=int(body.get("loop_passes", 0) or 0),
                supports_structured_output=bool(body.get("supports_structured_output", False)),
                waiting=int(body.get("waiting", 0) or 0),
                running=int(body.get("running", 0) or 0),
                active=int(body.get("active", 0) or 0),
                raw=body,
            )
        except (OSError, ValueError, http.client.HTTPException) as exc:
            return IngineHealth(online=False, status="offline", error=f"{type(exc).__name__}: {exc}")

    def models(self, timeout_s: float = 3.0) -> list[dict[str, Any]]:
        try:
            status, body = self._get_json("/v1/models", timeout_s=timeout_s)
            if status == 200 and isinstance(body.get("data"), list):
                return body["data"]
        except (OSError, ValueError, http.client.HTTPException):
            pass
        return []

    def build_sight_user_message(
        self,
        prompt_text: str,
        image_pngs: list[tuple[str, bytes]] | None = None,
    ) -> dict[str, Any]:
        """Construct an OpenAI multimodal user message carrying up to 16 base64 PNG views."""
        if not image_pngs:
            return {"role": "user", "content": prompt_text}
        if len(image_pngs) > MAX_SIGHT_IMAGES:
            raise ValueError(f"Sight image count {len(image_pngs)} exceeds ingine-serve max_images={MAX_SIGHT_IMAGES}")
        parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
        for label, png_bytes in image_pngs:
            parts.append({"type": "text", "text": f"[view: {label}]"})
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": encode_png_data_uri(png_bytes)},
                }
            )
        return {"role": "user", "content": parts}

    def chat_completions(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "blender_action_plan", "strict": True, "schema": response_schema},
            }
        status, body = self._post_json("/v1/chat/completions", payload, timeout_s=timeout_s)
        if status != 200:
            raise RuntimeError(f"ingine-serve /v1/chat/completions HTTP {status}: {body}")
        return body

    def stream_chat_completions(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        cancel_check: Callable[[], bool] | None = None,
        timeout_s: float = 120.0,
    ) -> Iterator[dict[str, Any]]:
        """Stream SSE chunks from POST /v1/chat/completions; closes socket immediately on cancel."""
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "blender_action_plan", "strict": True, "schema": response_schema},
            }
        raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers = self.scope_headers(
            {
                "Content-Type": "application/json",
                "Content-Length": str(len(raw_body)),
                "Accept": "text/event-stream",
            }
        )
        conn = self._connect(timeout_s=timeout_s)
        try:
            conn.request("POST", f"{self._base_path}/v1/chat/completions", body=raw_body, headers=headers)
            resp = conn.getresponse()
            if resp.status != 200:
                err = resp.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"ingine-serve stream HTTP {resp.status}: {err}")
            while True:
                if cancel_check and cancel_check():
                    break
                line_bytes = resp.fp.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    yield json.loads(data_str)
        except socket.timeout as exc:
            raise TimeoutError(f"ingine-serve stream timed out after {timeout_s}s") from exc
        finally:
            conn.close()

    def request_trellis_3d(
        self,
        prompt: str,
        output_dir: str | Path,
        *,
        reference_image_png: bytes | None = None,
        reference_image_path: str | Path | None = None,
        target_height_mm: float = 32.0,
        seed: int | None = None,
        fmt: str = "glb",
        timeout_s: float = 180.0,
        bearer_token: str | None = None,
        discovery_path: str | Path | None = None,
        attempt: int = 0,
        feedback: dict[str, Any] | None = None,
        resolution: int = 512,
        decimation_target: int = 100000,
        remesh: bool = False,
        extra_params: dict[str, Any] | None = None,
    ) -> TrellisResult:
        """Invoke out-of-process TRELLIS 3D slot (ingine-serve or standalone MIT worker) and verify SHA-256."""
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "prompt": prompt,
            "target_height_mm": float(target_height_mm),
            "output_dir": str(out_dir.resolve()),
            "format": fmt,
            "attempt": int(attempt),
            "resolution": int(resolution),
            "decimation_target": int(decimation_target),
            "remesh": bool(remesh),
        }
        if seed is not None:
            payload["seed"] = int(seed)
        if reference_image_png is not None:
            payload["reference_image_b64"] = base64.b64encode(reference_image_png).decode("ascii")
        elif reference_image_path is not None:
            payload["reference_image_path"] = str(Path(reference_image_path).resolve())
        if feedback is not None:
            payload["feedback"] = feedback
        if extra_params:
            payload.update(extra_params)

        token = bearer_token
        target_client: AtlasIngineClient = self
        if discovery_path is not None:
            dp = Path(discovery_path)
            if dp.is_file():
                try:
                    disc = json.loads(dp.read_text(encoding="utf-8"))
                    if disc.get("host") and disc.get("port"):
                        target_client = AtlasIngineClient(
                            base_url=f"http://{disc['host']}:{int(disc['port'])}",
                            project_uuid=self.project_uuid,
                            timeout_s=timeout_s,
                        )
                    if not token and disc.get("token"):
                        token = str(disc["token"])
                except (OSError, ValueError, TypeError):
                    pass

        extra_hdrs = {"Authorization": f"Bearer {token}"} if token else None
        try:
            status, body = target_client._post_json(
                "/v1/atlas/3d/trellis", payload, timeout_s=timeout_s, extra_headers=extra_hdrs
            )
        except (OSError, ValueError, http.client.HTTPException) as exc:
            return TrellisResult(ok=False, error=f"TRELLIS endpoint unreachable: {type(exc).__name__}: {exc}")
        if status != 200:
            return TrellisResult(ok=False, error=f"TRELLIS HTTP {status}: {body}", raw=body)
        asset_path = str(body.get("asset_path", ""))
        declared_sha = str(body.get("sha256", "")).lower()
        if not asset_path or not Path(asset_path).is_file():
            return TrellisResult(ok=False, error=f"TRELLIS returned missing asset_path: {asset_path!r}", raw=body)
        actual_sha = sha256_file(asset_path)
        if declared_sha and actual_sha != declared_sha:
            return TrellisResult(
                ok=False,
                error=f"TRELLIS SHA-256 mismatch: declared {declared_sha} != actual {actual_sha}",
                raw=body,
            )
        prompt_sha = str(body.get("prompt_sha256") or hashlib.sha256(prompt.encode("utf-8")).hexdigest())
        return TrellisResult(
            ok=True,
            asset_path=asset_path,
            sha256=actual_sha,
            format=str(body.get("format", fmt)),
            seed=body.get("seed", seed),
            prompt_sha256=prompt_sha,
            triangle_count=int(body.get("triangle_count", 0) or 0),
            backend=str(body.get("backend", "")),
            model=str(body.get("model", "")),
            elapsed_s=float(body.get("elapsed_s", 0.0) or 0.0),
            raw=body,
        )

    def request_sculpt_alpha(
        self,
        prompt: str,
        output_dir: str | Path,
        *,
        reference_image_path: str | Path | None = None,
        reference_image_b64: str | None = None,
        size: int = 512,
        mode: str = "stamp",
        seed: int | None = None,
        timeout_s: float = 90.0,
        bearer_token: str | None = None,
    ) -> SculptAlphaResult:
        """Request a top-down orthographic neutral-lit grayscale sculpt heightmap over loopback IPC.

        Supports both prompt-to-alpha AND photo-to-heightmap (passing reference_image_path or
        reference_image_b64 to extract a de-lit orthographic heightmap free of albedo/shadows).
        Tries POST /v1/atlas/image/alpha first, falling back to POST /v1/images/generations on 404/405.
        """
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        engineered_prompt = (
            f"Top-down orthographic neutral-lit grayscale heightmap sculpt alpha of {prompt.strip()}; "
            f"pure heightfield encoding where white is highest elevation and black is zero elevation, "
            f"flat shadowless lighting, zero perspective distortion, {'seamless tileable pattern' if mode == 'rake' else 'centered isolated motif on pure black background'}"
        )
        prompt_sha = hashlib.sha256(engineered_prompt.encode("utf-8")).hexdigest()
        extra_hdrs = {"Authorization": f"Bearer {bearer_token}"} if bearer_token else None

        atlas_payload: dict[str, Any] = {
            "prompt": engineered_prompt,
            "raw_prompt": prompt.strip(),
            "mode": mode,
            "width": int(size),
            "height": int(size),
            "grayscale_heightmap": True,
            "delight_albedo": True,
            "output_dir": str(out_dir.resolve()),
        }
        if reference_image_path is not None:
            atlas_payload["reference_image_path"] = str(Path(reference_image_path).resolve())
        if reference_image_b64 is not None:
            atlas_payload["reference_image_b64"] = reference_image_b64
        if seed is not None:
            atlas_payload["seed"] = int(seed)

        endpoint_used = "/v1/atlas/image/alpha"
        try:
            status, body = self._post_json(
                endpoint_used, atlas_payload, timeout_s=timeout_s, extra_headers=extra_hdrs
            )
        except (OSError, ValueError, http.client.HTTPException) as exc:
            return SculptAlphaResult(
                ok=False, prompt=prompt, prompt_sha256=prompt_sha, error=f"Alpha endpoint unreachable: {type(exc).__name__}: {exc}"
            )

        if status in (404, 405):
            endpoint_used = "/v1/images/generations"
            oai_payload: dict[str, Any] = {
                "prompt": engineered_prompt,
                "size": f"{int(size)}x{int(size)}",
                "n": 1,
                "response_format": "b64_json",
            }
            if seed is not None:
                oai_payload["seed"] = int(seed)
            try:
                status, body = self._post_json(
                    endpoint_used, oai_payload, timeout_s=timeout_s, extra_headers=extra_hdrs
                )
            except (OSError, ValueError, http.client.HTTPException) as exc:
                return SculptAlphaResult(
                    ok=False, prompt=prompt, prompt_sha256=prompt_sha, error=f"Images endpoint unreachable: {type(exc).__name__}: {exc}"
                )

        if status != 200:
            return SculptAlphaResult(
                ok=False,
                prompt=prompt,
                prompt_sha256=prompt_sha,
                endpoint_used=endpoint_used,
                error=f"Alpha HTTP {status}: {body}",
                raw=body,
            )

        # Resolve either disk path (with optional declared sha256) or inline base64 PNG
        declared_sha = str(body.get("sha256", "")).lower()
        asset_path_str = str(body.get("image_path") or body.get("asset_path") or "")
        if asset_path_str and Path(asset_path_str).is_file():
            final_path = Path(asset_path_str).resolve()
        else:
            b64_data = body.get("image_b64")
            if not b64_data and isinstance(body.get("data"), list) and body["data"]:
                b64_data = body["data"][0].get("b64_json")
            if not b64_data:
                return SculptAlphaResult(
                    ok=False,
                    prompt=prompt,
                    prompt_sha256=prompt_sha,
                    endpoint_used=endpoint_used,
                    error="Alpha response missing image_path and b64_json/image_b64",
                    raw=body,
                )
            png_bytes = base64.b64decode(str(b64_data))
            final_path = (out_dir / f"raw_alpha_{prompt_sha[:12]}_s{seed if seed is not None else 0}.png").resolve()
            tmp = final_path.with_name(f".{final_path.name}.tmp")
            with open(tmp, "wb") as f:
                f.write(png_bytes)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, final_path)

        actual_sha = sha256_file(final_path)
        if declared_sha and actual_sha != declared_sha:
            return SculptAlphaResult(
                ok=False,
                prompt=prompt,
                prompt_sha256=prompt_sha,
                endpoint_used=endpoint_used,
                error=f"Alpha SHA-256 mismatch: declared {declared_sha} != actual {actual_sha}",
                raw=body,
            )
        return SculptAlphaResult(
            ok=True,
            image_path=str(final_path),
            sha256=actual_sha,
            prompt=prompt,
            prompt_sha256=prompt_sha,
            seed=body.get("seed", seed),
            endpoint_used=endpoint_used,
            raw=body,
        )
