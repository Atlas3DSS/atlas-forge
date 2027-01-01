#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automated Release Compliance & Turnkey Install Verification Gate for Atlas Forge.

Checks all 6 hard ship gates on a packaged release bundle:
  1. Trademark Separation: zero Blender Foundation logo/launcher assets in app/; Atlas Forge SVG & desktop present; nominative attribution present.
  2. GPL-3.0 Corresponding Source: app/license/license.md, GPL3_SOURCE_OFFER.txt, non-empty upstream diff patch + UPSTREAM_PIN.json.
  3. MIT License Firewall: AST import scan verifies ZERO GPL imports (bpy, bmesh, mathutils, atlas_omni, atlas_blender) in workers/trellis_mit/.
  4. Pro Pack Data-Only Firewall: every bundled *.atlaspack.zip passes verify_pack_archive() (zero code, valid SHA-256).
  5. Cryptographic Integrity: every line in SHA256SUMS.txt matches exact file SHA-256 on disk.
  6. Turnkey Relocatable Install Smoke Test: runs ./install.sh --prefix <isolated_tmp> --no-desktop --hardlink and verifies atlas-forge-verify exits 0.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas_blender.pro_packs import verify_pack_archive


FORBIDDEN_UPSTREAM_MARKS = ("app/blender.svg", "app/blender-symbolic.svg", "app/blender.desktop")
FORBIDDEN_MIT_IMPORTS = {"bpy", "bmesh", "mathutils", "atlas_omni", "atlas_blender"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_release_bundle(
    release_dir: str | Path,
    *,
    run_install_smoke: bool = True,
) -> dict[str, Any]:
    rdir = Path(release_dir).resolve()
    gates: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    def _rec(name: str, ok: bool, detail: Any) -> None:
        gates[name] = {"passed": bool(ok), "detail": detail}
        if not ok:
            errors.append(f"{name}: {detail}")

    # Gate 1: Trademark separation
    found_forbidden = [rel for rel in FORBIDDEN_UPSTREAM_MARKS if (rdir / rel).exists()]
    atlas_svg = rdir / "branding/atlas-forge.svg"
    atlas_desk = rdir / "branding/atlas-forge.desktop"
    tm_notice = rdir / "TRADEMARK_NOTICE.txt"
    tm_text = tm_notice.read_text(encoding="utf-8") if tm_notice.is_file() else ""
    tm_ok = (
        len(found_forbidden) == 0
        and atlas_svg.is_file()
        and atlas_desk.is_file()
        and "Not an official Blender Foundation release" in tm_text
        and "Not an official Blender Foundation release" in (atlas_desk.read_text(encoding="utf-8") if atlas_desk.is_file() else "")
    )
    _rec(
        "trademark_separation",
        tm_ok,
        {
            "forbidden_upstream_marks_found": found_forbidden,
            "atlas_svg_present": atlas_svg.is_file(),
            "atlas_desktop_present": atlas_desk.is_file(),
            "attribution_verified": "Not an official Blender Foundation release" in tm_text,
        },
    )

    # Gate 2: GPL-3.0 corresponding source, patch/binary brand parity, and zero local build paths
    lic_md = rdir / "app/license/license.md"
    src_offer = rdir / "GPL3_SOURCE_OFFER.txt"
    pin_json = rdir / "source/UPSTREAM_PIN.json"
    patch_files = sorted((rdir / "source").glob("*.patch")) if (rdir / "source").is_dir() else []
    patch_ok = bool(patch_files) and patch_files[0].stat().st_size > 100
    patch_text = patch_files[0].read_text(encoding="utf-8", errors="replace") if patch_ok else ""
    patch_brand_defs = patch_text.count('+#  define ATLAS_BRAND_NAME "Atlas Forge"')
    patch_legacy_brand_hits = patch_text.count("Blender by Atlas")

    blender_bin = rdir / "app/blender"
    bin_version_line = ""
    bin_legacy_brand_hits = -1
    bin_local_path_hits: list[str] = []
    if blender_bin.is_file():
        vp = subprocess.run([str(blender_bin), "--version"], capture_output=True, text=True, timeout=30)
        bin_version_line = vp.stdout.splitlines()[0].strip() if vp.stdout.splitlines() else ""
        raw_bin = blender_bin.read_bytes()
        bin_legacy_brand_hits = raw_bin.count(b"Blender by Atlas")
        forbidden_prefixes: list[bytes] = [b"/blender_by_atlas"]
        home_dir = os.path.expanduser("~").rstrip("/")
        if home_dir and home_dir != "~":
            forbidden_prefixes.append((home_dir + "/").encode("utf-8"))
        extra_prefixes = os.environ.get("ATLAS_FORBIDDEN_BUILD_PREFIXES", "")
        for item in extra_prefixes.split(":"):
            item = item.strip()
            if item:
                forbidden_prefixes.append(item.encode("utf-8"))
        for forbidden_prefix in forbidden_prefixes:
            if forbidden_prefix in raw_bin:
                bin_local_path_hits.append(forbidden_prefix.decode("utf-8", errors="ignore"))
        for m in re.finditer(rb"/(?:home|mnt|Users)/[A-Za-z0-9_.-]+/[^\x00\s]*atlas[^\x00\s]*", raw_bin):
            hit = m.group(0).decode("utf-8", errors="ignore")
            if hit not in bin_local_path_hits:
                bin_local_path_hits.append(hit)

    brand_parity_ok = (
        patch_brand_defs >= 2
        and patch_legacy_brand_hits == 0
        and bin_version_line.startswith("Atlas Forge 5.2.5 LTS")
        and bin_legacy_brand_hits == 0
        and len(bin_local_path_hits) == 0
    )
    gpl_ok = lic_md.is_file() and src_offer.is_file() and pin_json.is_file() and patch_ok and brand_parity_ok
    _rec(
        "gpl3_corresponding_source",
        gpl_ok,
        {
            "license_md_present": lic_md.is_file(),
            "source_offer_present": src_offer.is_file(),
            "upstream_pin_present": pin_json.is_file(),
            "diff_patch_bytes": patch_files[0].stat().st_size if patch_files else 0,
            "patch_atlas_forge_brand_defs": patch_brand_defs,
            "patch_legacy_brand_hits": patch_legacy_brand_hits,
            "binary_version_line": bin_version_line,
            "binary_legacy_brand_hits": bin_legacy_brand_hits,
            "binary_local_build_path_prefixes": bin_local_path_hits,
        },
    )

    # Gate 3: MIT worker AST license firewall
    worker_dir = rdir / "workers/trellis_mit"
    worker_lic = worker_dir / "LICENSE"
    mit_violations: list[str] = []
    scanned_py = 0
    if worker_dir.is_dir():
        for pyf in sorted(worker_dir.rglob("*.py")):
            scanned_py += 1
            tree = ast.parse(pyf.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top in FORBIDDEN_MIT_IMPORTS:
                            mit_violations.append(f"{pyf.name}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    if top in FORBIDDEN_MIT_IMPORTS:
                        mit_violations.append(f"{pyf.name}: from {node.module}")
    mit_ok = worker_lic.is_file() and scanned_py > 0 and len(mit_violations) == 0
    _rec(
        "mit_license_firewall",
        mit_ok,
        {"mit_license_present": worker_lic.is_file(), "scanned_py_files": scanned_py, "violations": mit_violations},
    )

    # Gate 4: Pro Pack data-only firewall & SHA-256 verification
    pack_zips = sorted((rdir / "packs").glob("*.atlaspack.zip")) if (rdir / "packs").is_dir() else []
    pack_results: list[dict[str, Any]] = []
    all_packs_ok = bool(pack_zips)
    for pz in pack_zips:
        pr = verify_pack_archive(pz)
        pack_results.append({"archive": pz.name, "ok": pr.ok, "pack_id": pr.pack_id, "files": pr.file_count, "bundle_sha256": pr.bundle_sha256, "errors": list(pr.errors)})
        if not pr.ok:
            all_packs_ok = False
    _rec("pro_pack_data_firewall", all_packs_ok, {"packs": pack_results})

    # Gate 5: SHA256SUMS.txt cryptographic verification
    sums_path = rdir / "SHA256SUMS.txt"
    checked = 0
    bad_sums: list[str] = []
    if sums_path.is_file():
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2:
                bad_sums.append(f"malformed line: {line}")
                continue
            want_sha, rel = parts
            fp = rdir / rel
            if not fp.is_file():
                bad_sums.append(f"missing: {rel}")
                continue
            actual = sha256_file(fp)
            if actual != want_sha:
                bad_sums.append(f"mismatch: {rel} ({want_sha} != {actual})")
            checked += 1
    sums_ok = sums_path.is_file() and checked >= 15 and len(bad_sums) == 0
    _rec("sha256_integrity", sums_ok, {"checked_files": checked, "mismatches": bad_sums})

    # Gate 6: Relocatable turnkey installer + offline self-verifier smoke test (staged on same mount to avoid /tmp fill)
    if run_install_smoke:
        with tempfile.TemporaryDirectory(prefix=".atlas_forge_install_smoke_", dir=str(rdir.parent)) as td:
            tmp = Path(td)
            prefix = tmp / "opt/atlas-forge"
            bin_dir = tmp / "bin"
            packs_dir = tmp / "packs"
            cmd = [
                str(rdir / "install.sh"),
                "--prefix",
                str(prefix),
                "--bin-dir",
                str(bin_dir),
                "--packs-dir",
                str(packs_dir),
                "--no-desktop",
                "--hardlink",
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)

            # Also verify install.sh & uninstall.sh refuse to clobber non-Atlas-Forge directories
            foreign_dir = tmp / "foreign_apps"
            foreign_dir.mkdir(parents=True, exist_ok=True)
            sentinel = foreign_dir / "keep_me.txt"
            sentinel.write_text("do-not-delete\n", encoding="utf-8")
            refuse_inst = subprocess.run(
                [str(rdir / "install.sh"), "--prefix", str(foreign_dir), "--bin-dir", str(bin_dir), "--packs-dir", str(packs_dir), "--no-desktop", "--skip-verify", "--hardlink"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            refuse_uninst = subprocess.run(
                [str(rdir / "uninstall.sh"), str(foreign_dir), str(bin_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            prefix_guard_ok = (
                refuse_inst.returncode != 0
                and refuse_uninst.returncode != 0
                and sentinel.is_file()
                and sentinel.read_text(encoding="utf-8") == "do-not-delete\n"
            )

            smoke_ok = (
                proc.returncode == 0
                and "ATLAS_FORGE_VERIFY_PASS:" in proc.stdout
                and (bin_dir / "atlas-forge").is_symlink()
                and (packs_dir / "atlas-miniature-sculpt-starter/manifest.json").is_file()
                and prefix_guard_ok
            )
            verify_line = next((l for l in proc.stdout.splitlines() if "ATLAS_FORGE_VERIFY_PASS:" in l), "")
            _rec(
                "turnkey_install_smoke",
                smoke_ok,
                {
                    "returncode": proc.returncode,
                    "prefix_safety_guard_ok": prefix_guard_ok,
                    "verify_line": verify_line,
                    "stderr_tail": proc.stderr[-400:] if proc.returncode != 0 else "",
                },
            )

    return {
        "schema": "atlas-forge-compliance-report/v1",
        "release_dir": str(rdir),
        "all_gates_passed": len(errors) == 0,
        "gate_count": len(gates),
        "gates": gates,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Atlas Forge turnkey release compliance & installability")
    ap.add_argument("release_dir", help="Path to staged atlas-forge-5.2.5-linux-x64 release directory")
    ap.add_argument("--no-install-smoke", action="store_true")
    ap.add_argument("--out", default="", help="Optional path to write compliance JSON report")
    args = ap.parse_args(argv)

    report = verify_release_bundle(args.release_dir, run_install_smoke=(not args.no_install_smoke))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
