# SPDX-License-Identifier: GPL-2.0-or-later
"""Open-Core / Pro Studio Asset Pack verifier, builder, and local registry for Atlas Forge (Built on Blender).

Implements contract: atlas-pro-pack/v1 (contracts/pro_pack.schema.json).

Strict Dual Firewall:
1. License Isolation (GPLv3 Core <-> Commercial Studio Packs):
   Pro Packs contain ONLY pure declarative data & media assets (16-bit PNG sculpt alphas, JSON
   brush/lighting/print/rig presets, manifold STL/GLB kitbash stamps, XML themes, TXT/MD notices).
   Zero Python, C/C++, shared libraries, or shell scripts may exist inside a pack archive.
2. Cryptographic Integrity & Supply-Chain Safety:
   - Blocks path traversal (.., absolute paths, symlinks).
   - Verifies exact per-file SHA-256 and canonical bundle_sha256 before installing or loading.
   - Optional HMAC-SHA256 release verification for studio/enterprise signed packs.
   - Atomic directory installation (stage -> verify -> os.replace) with zero partial installs.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
import zipfile


SCHEMA_VERSION = "atlas-pro-pack/v1"
DEFAULT_PACKS_ROOT = Path.home() / ".local/share/atlas/packs"

ALLOWED_DATA_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".json",
        ".stl",
        ".glb",
        ".xml",
        ".txt",
        ".md",
    }
)

FORBIDDEN_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".pyc",
        ".pyo",
        ".pyd",
        ".so",
        ".dll",
        ".dylib",
        ".sh",
        ".bash",
        ".zsh",
        ".exe",
        ".bat",
        ".cmd",
        ".ps1",
        ".js",
        ".mjs",
        ".wasm",
        ".c",
        ".cc",
        ".cpp",
        ".h",
        ".hpp",
        ".rs",
    }
)

VALID_TIERS: frozenset[str] = frozenset({"open_starter", "pro_studio", "enterprise_onprem"})
VALID_KINDS: frozenset[str] = frozenset(
    {
        "sculpt_alpha_16bit",
        "sculpt_alpha_meta",
        "omni_brush_preset",
        "resin_print_profile",
        "lighting_rig_preset",
        "rig_template",
        "kitbash_stamp_glb",
        "kitbash_stamp_stl",
        "theme_xml",
        "license_notice",
        "preview_png",
    }
)
PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9._-]+)?$")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_bundle_sha256(file_entries: list[dict[str, Any]]) -> str:
    """Canonical SHA-256 over sorted '<relpath>\\t<sha256>\\n' entries."""
    lines = sorted(f"{e['relpath']}\t{e['sha256'].lower()}\n" for e in file_entries)
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def sign_bundle_hmac(bundle_sha256: str, secret_key: bytes, *, key_id: str = "atlas-release-hmac-v1") -> dict[str, str]:
    sig = hmac.new(secret_key, bundle_sha256.encode("ascii"), hashlib.sha256).hexdigest()
    return {"algorithm": "hmac-sha256", "key_id": key_id, "sig_hex": sig}


def verify_bundle_hmac(bundle_sha256: str, signature: dict[str, Any] | None, secret_key: bytes) -> bool:
    if not signature or signature.get("algorithm") != "hmac-sha256":
        return False
    expected = hmac.new(secret_key, bundle_sha256.encode("ascii"), hashlib.sha256).hexdigest()
    supplied = str(signature.get("sig_hex", "")).lower()
    return hmac.compare_digest(expected, supplied)


def _validate_relpath(relpath: str) -> str:
    norm = relpath.replace("\\", "/").lstrip("./")
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        raise ValueError(f"Unsafe pack relative path: {relpath!r}")
    p = Path(norm)
    ext = p.suffix.lower()
    if ext in FORBIDDEN_CODE_EXTENSIONS:
        raise ValueError(f"Data-only firewall violation: executable/code file forbidden in pack: {norm!r}")
    if ext not in ALLOWED_DATA_EXTENSIONS:
        raise ValueError(f"Disallowed file extension {ext!r} in pack: {norm!r}")
    return norm


@dataclass(frozen=True)
class PackVerificationResult:
    ok: bool
    pack_id: str
    version: str
    tier: str
    bundle_sha256: str
    file_count: int
    errors: tuple[str, ...] = ()
    manifest: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def verify_pack_directory(
    pack_dir: str | Path,
    *,
    hmac_secret: bytes | None = None,
    require_signature: bool = False,
) -> PackVerificationResult:
    """Strictly verify an unpacked Pro Pack directory against atlas-pro-pack/v1."""
    root = Path(pack_dir).resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return PackVerificationResult(False, "", "", "", "", 0, ("Missing manifest.json",))

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return PackVerificationResult(False, "", "", "", "", 0, (f"Invalid manifest.json: {exc}",))

    errors: list[str] = []
    if manifest.get("schema") != SCHEMA_VERSION:
        errors.append(f"Unsupported schema: {manifest.get('schema')!r}")
    pack_id = str(manifest.get("pack_id", ""))
    version = str(manifest.get("version", ""))
    tier = str(manifest.get("tier", ""))
    if not PACK_ID_RE.match(pack_id):
        errors.append(f"Invalid pack_id: {pack_id!r}")
    if not SEMVER_RE.match(version):
        errors.append(f"Invalid semver version: {version!r}")
    if tier not in VALID_TIERS:
        errors.append(f"Invalid tier: {tier!r}")

    fw = manifest.get("data_only_firewall") or {}
    if fw.get("executable_code_forbidden") is not True:
        errors.append("Manifest must assert data_only_firewall.executable_code_forbidden=true")

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        errors.append("Manifest files list must be a non-empty array")
        files = []

    declared_paths: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            errors.append("Non-object file entry in manifest")
            continue
        rel = str(entry.get("relpath", ""))
        kind = str(entry.get("kind", ""))
        if kind not in VALID_KINDS:
            errors.append(f"Invalid asset kind {kind!r} for {rel!r}")
        try:
            norm = _validate_relpath(rel)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if norm in declared_paths:
            errors.append(f"Duplicate relpath in manifest: {norm}")
        declared_paths.add(norm)
        full = (root / norm).resolve()
        try:
            full.relative_to(root)
        except ValueError:
            errors.append(f"Path escapes pack root: {norm}")
            continue
        if full.is_symlink():
            errors.append(f"Symlinks are forbidden inside pack: {norm}")
            continue
        if not full.is_file():
            errors.append(f"Declared file missing: {norm}")
            continue
        actual_size = full.stat().st_size
        if int(entry.get("size_bytes", -1)) != actual_size:
            errors.append(f"Size mismatch for {norm}: declared {entry.get('size_bytes')} != actual {actual_size}")
        actual_sha = sha256_file(full)
        if str(entry.get("sha256", "")).lower() != actual_sha:
            errors.append(f"SHA-256 mismatch for {norm}: declared {entry.get('sha256')} != actual {actual_sha}")

    # Walk entire directory to forbid undeclared files or smuggled code
    for p in root.rglob("*"):
        if p.is_dir():
            continue
        rel = p.relative_to(root).as_posix()
        if rel == "manifest.json":
            continue
        if p.is_symlink():
            errors.append(f"Symlink found inside pack directory: {rel}")
            continue
        try:
            _validate_relpath(rel)
        except ValueError as exc:
            errors.append(str(exc))
        if rel not in declared_paths:
            errors.append(f"Undeclared file in pack directory: {rel}")

    computed_bundle_sha = compute_bundle_sha256([e for e in files if isinstance(e, dict) and "relpath" in e and "sha256" in e])
    declared_bundle_sha = str(manifest.get("bundle_sha256", "")).lower()
    if declared_bundle_sha != computed_bundle_sha:
        errors.append(f"bundle_sha256 mismatch: declared {declared_bundle_sha} != computed {computed_bundle_sha}")

    if require_signature or hmac_secret is not None:
        if hmac_secret is None:
            errors.append("Signature required but no verification key supplied")
        elif not verify_bundle_hmac(computed_bundle_sha, manifest.get("signature"), hmac_secret):
            errors.append("Invalid or missing HMAC-SHA256 pack signature")

    return PackVerificationResult(
        ok=(len(errors) == 0),
        pack_id=pack_id,
        version=version,
        tier=tier,
        bundle_sha256=computed_bundle_sha,
        file_count=len(declared_paths),
        errors=tuple(errors),
        manifest=manifest if len(errors) == 0 else {},
    )


def verify_pack_archive(
    archive_path: str | Path,
    *,
    hmac_secret: bytes | None = None,
    require_signature: bool = False,
) -> PackVerificationResult:
    """Verify an .atlaspack.zip archive in an isolated temp directory before installation."""
    ap = Path(archive_path).resolve()
    if not ap.is_file():
        return PackVerificationResult(False, "", "", "", "", 0, (f"Archive not found: {ap}",))
    with tempfile.TemporaryDirectory(prefix="atlas_pack_verify_") as td:
        tmp_root = Path(td)
        try:
            with zipfile.ZipFile(ap, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    # Reject zip symlinks (Unix mode 0o120000)
                    unix_mode = (info.external_attr >> 16) & 0o170000
                    if unix_mode == 0o120000:
                        return PackVerificationResult(False, "", "", "", "", 0, (f"Symlink entry forbidden in zip: {info.filename}",))
                    norm = info.filename.replace("\\", "/").lstrip("./")
                    if norm != "manifest.json":
                        _validate_relpath(norm)
                    dest = (tmp_root / norm).resolve()
                    dest.relative_to(tmp_root.resolve())
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info))
        except Exception as exc:
            return PackVerificationResult(False, "", "", "", "", 0, (f"Archive firewall rejected {ap.name}: {exc}",))
        return verify_pack_directory(tmp_root, hmac_secret=hmac_secret, require_signature=require_signature)


def build_pack_archive(
    *,
    staging_dir: str | Path,
    output_zip: str | Path,
    pack_id: str,
    version: str,
    tier: str,
    title: str,
    description: str,
    license_info: dict[str, Any],
    file_specs: list[dict[str, Any]],
    author: str = "Atlas Creative Lab",
    min_atlas_version: str = "5.2.5",
    compatibility: dict[str, bool] | None = None,
    hmac_secret: bytes | None = None,
    hmac_key_id: str = "atlas-release-hmac-v1",
) -> dict[str, Any]:
    """Validate staging_dir, write canonical manifest.json, and emit a deterministic .atlaspack.zip."""
    root = Path(staging_dir).resolve()
    if not PACK_ID_RE.match(pack_id):
        raise ValueError(f"Invalid pack_id: {pack_id!r}")
    if not SEMVER_RE.match(version):
        raise ValueError(f"Invalid version: {version!r}")
    if tier not in VALID_TIERS:
        raise ValueError(f"Invalid tier: {tier!r}")

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for spec in sorted(file_specs, key=lambda s: str(s["relpath"])):
        rel = _validate_relpath(str(spec["relpath"]))
        if rel in seen:
            raise ValueError(f"Duplicate relpath: {rel}")
        seen.add(rel)
        kind = str(spec["kind"])
        if kind not in VALID_KINDS:
            raise ValueError(f"Invalid kind: {kind!r}")
        fp = (root / rel).resolve()
        fp.relative_to(root)
        if not fp.is_file() or fp.is_symlink():
            raise FileNotFoundError(f"Pack asset missing or symlink: {fp}")
        entries.append(
            {
                "relpath": rel,
                "kind": kind,
                "sha256": sha256_file(fp),
                "size_bytes": int(fp.stat().st_size),
                "metadata": dict(spec.get("metadata") or {}),
            }
        )

    bundle_sha = compute_bundle_sha256(entries)
    sig = sign_bundle_hmac(bundle_sha, hmac_secret, key_id=hmac_key_id) if hmac_secret else None

    manifest: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "pack_id": pack_id,
        "version": version,
        "tier": tier,
        "title": title,
        "description": description,
        "license": license_info,
        "author": author,
        "min_atlas_version": min_atlas_version,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_only_firewall": {
            "executable_code_forbidden": True,
            "allowed_extensions": sorted(ALLOWED_DATA_EXTENSIONS),
        },
        "compatibility": compatibility or {"blender_by_atlas": True, "godot_by_atlas": True, "dragonfruit_by_atlas": True},
        "files": entries,
        "bundle_sha256": bundle_sha,
        "signature": sig,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    (root / "manifest.json").write_bytes(manifest_bytes)

    # Verify staging dir before zipping
    chk = verify_pack_directory(root, hmac_secret=hmac_secret, require_signature=(hmac_secret is not None))
    if not chk.ok:
        raise RuntimeError(f"Staging pack failed self-verification: {chk.errors}")

    out_p = Path(output_zip).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_p.with_name(f".{out_p.name}.{os.getpid()}.tmp")
    fixed_dt = (2026, 11, 28, 0, 0, 0)
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in ["manifest.json"] + [e["relpath"] for e in entries]:
            zi = zipfile.ZipInfo(filename=rel, date_time=fixed_dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, (root / rel).read_bytes())
    os.replace(tmp_zip, out_p)

    # Final read-back verification of the emitted zip
    zchk = verify_pack_archive(out_p, hmac_secret=hmac_secret, require_signature=(hmac_secret is not None))
    if not zchk.ok:
        raise RuntimeError(f"Built archive failed verification: {zchk.errors}")

    return {
        "archive_path": str(out_p),
        "archive_sha256": sha256_file(out_p),
        "archive_size_bytes": int(out_p.stat().st_size),
        "pack_id": pack_id,
        "version": version,
        "tier": tier,
        "bundle_sha256": bundle_sha,
        "file_count": len(entries),
        "signed": sig is not None,
    }


class AtlasProPackRegistry:
    """Local atomic installer and asset resolver for Open-Core & Pro Studio Packs."""

    def __init__(self, packs_root: str | Path | None = None) -> None:
        env_root = os.environ.get("ATLAS_PACKS_ROOT")
        self.packs_root = Path(packs_root or env_root or DEFAULT_PACKS_ROOT).resolve()
        self.packs_root.mkdir(parents=True, exist_ok=True)

    def install_archive(
        self,
        archive_path: str | Path,
        *,
        hmac_secret: bytes | None = None,
        require_signature: bool = False,
    ) -> PackVerificationResult:
        res = verify_pack_archive(archive_path, hmac_secret=hmac_secret, require_signature=require_signature)
        if not res.ok:
            return res

        target = self.packs_root / res.pack_id
        stage = self.packs_root / f".stage_{res.pack_id}_{os.getpid()}"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    norm = info.filename.replace("\\", "/").lstrip("./")
                    dest = (stage / norm).resolve()
                    dest.relative_to(stage.resolve())
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info))
            stage_chk = verify_pack_directory(stage, hmac_secret=hmac_secret, require_signature=require_signature)
            if not stage_chk.ok:
                shutil.rmtree(stage, ignore_errors=True)
                return stage_chk
            backup = self.packs_root / f".old_{res.pack_id}_{os.getpid()}"
            if target.exists():
                os.replace(target, backup)
            os.replace(stage, target)
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
            return stage_chk
        except Exception:
            shutil.rmtree(stage, ignore_errors=True)
            raise

    def list_installed_packs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.packs_root.is_dir():
            return out
        for child in sorted(self.packs_root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            chk = verify_pack_directory(child)
            out.append(
                {
                    "pack_id": chk.pack_id or child.name,
                    "version": chk.version,
                    "tier": chk.tier,
                    "verified": chk.ok,
                    "bundle_sha256": chk.bundle_sha256,
                    "file_count": chk.file_count,
                    "path": str(child),
                    "errors": list(chk.errors),
                }
            )
        return out

    def query_assets(self, *, kind: str | None = None, tier: str | None = None) -> list[dict[str, Any]]:
        """Return verified assets across all installed packs (skipping any tampered pack)."""
        assets: list[dict[str, Any]] = []
        for child in sorted(self.packs_root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            chk = verify_pack_directory(child)
            if not chk.ok:
                continue
            if tier is not None and chk.tier != tier:
                continue
            for entry in chk.manifest.get("files", []):
                if kind is not None and entry.get("kind") != kind:
                    continue
                assets.append(
                    {
                        "pack_id": chk.pack_id,
                        "pack_version": chk.version,
                        "pack_tier": chk.tier,
                        "bundle_sha256": chk.bundle_sha256,
                        "kind": entry["kind"],
                        "relpath": entry["relpath"],
                        "abs_path": str((child / entry["relpath"]).resolve()),
                        "sha256": entry["sha256"],
                        "metadata": entry.get("metadata", {}),
                    }
                )
        return assets
