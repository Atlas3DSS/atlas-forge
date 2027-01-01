#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Turnkey Linux x64 Release Bundler for Atlas Forge (Built on Blender 5.2.5 LTS).

Produces a self-contained, relocatable, trademark- and GPLv3-compliant release directory and
compressed archive containing:
  - app/                  Relocatable Atlas Forge 5.2.5 LTS binary + runtime + atlas_omni (upstream brand icons stripped)
  - bin/atlas-forge       Turnkey launcher wrapper
  - bin/atlas-forge-verify Post-install offline self-verifier (BMesh audit, Verified Ledger, Pro Packs, MIT wall)
  - branding/             Original Atlas Forge SVG icon & .desktop template
  - workers/trellis_mit/  Strictly separated MIT out-of-process TRELLIS.2-4B loopback HTTP worker
  - packs/                Verified CC0-1.0 Open Starter Pack (.atlaspack.zip, pure data, zero code)
  - contracts/            Machine-readable IPC, Verified Ledger, Godot/DragonFruit, and Pro Pack schemas
  - source/               Exact GPL-3.0 corresponding source patch over upstream Blender v5.2.5 + pin JSON
  - install.sh / uninstall.sh Zero-root 1-command installer & uninstaller
  - GPL3_SOURCE_OFFER.txt, TRADEMARK_NOTICE.txt, README_RELEASE.md, release_manifest.json, SHA256SUMS.txt
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas_blender.pro_packs import verify_pack_archive
from tools.build_pro_pack import build_starter_pack


UPSTREAM_TAG = "v5.2.5"
UPSTREAM_COMMIT = "5f2fd03c4701bff02694e06c861d9a4658155710"
UPSTREAM_LIBS_COMMIT = "754e07f9c992d03370bf944e66d9fb03177b0fc0"
PUBLIC_PRODUCT_NAME = "Atlas Forge"
PUBLIC_SLUG = "atlas-forge"
VERSION = "5.2.5"
ATTRIBUTION_LINE = "Built on Blender 5.2.5 LTS (GPL-3.0-or-later). Not an official Blender Foundation release."

# Blender Foundation logo / launcher assets stripped from turnkey app/ so zero upstream marks ship
STRIPPED_UPSTREAM_BRAND_FILES: tuple[str, ...] = (
    "blender.desktop",
    "blender.svg",
    "blender-symbolic.svg",
)

ATLAS_FORGE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <rect x="2" y="2" width="60" height="60" rx="12" fill="#0A0B0C" stroke="#2B3034" stroke-width="2"/>
  <g fill="none" stroke="#82C232" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">
    <polygon points="32,12 50,22 50,42 32,52 14,42 14,22"/>
    <polyline points="14,22 32,32 50,22"/>
    <line x1="32" y1="32" x2="32" y2="52"/>
  </g>
  <circle cx="32" cy="32" r="3" fill="#A5DB5C"/>
</svg>
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _chmod_exec(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _git_output(repo: Path, args: list[str]) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _sync_atlas_omni_into_app(app_dir: Path) -> None:
    """Ensure the latest verified atlas_blender Python modules are synced inside bundled app/."""
    dst = app_dir / "5.2/scripts/startup/atlas_omni"
    src_pkg = ROOT / "scripts/startup/atlas_omni"
    sync_files = (
        "bones_first.py",
        "cross_app_bridges.py",
        "free_camera.py",
        "geometry_audit.py",
        "hero_scene.py",
        "ipc_client.py",
        "omni_brush.py",
        "pro_packs.py",
        "sculpt_alpha.py",
        "trellis_slot.py",
        "verified_ledger.py",
    )
    for fname in sync_files:
        s = src_pkg / fname
        if s.is_file():
            shutil.copy2(s, dst / fname)
    # Also sync the startup package __init__.py and UI schema directly from the repo
    fork_init = ROOT / "scripts/startup/atlas_omni/__init__.py"
    if fork_init.is_file():
        shutil.copy2(fork_init, dst / "__init__.py")
    schema_src = ROOT / "scripts/startup/atlas_omni/data/atlas_ui_schema.json"
    if schema_src.is_file():
        (dst / "data").mkdir(parents=True, exist_ok=True)
        shutil.copy2(schema_src, dst / "data/atlas_ui_schema.json")
    # Remove any stale __pycache__ to keep bundle clean & reproducible
    for pc in app_dir.rglob("__pycache__"):
        if pc.is_dir():
            shutil.rmtree(pc, ignore_errors=True)


def _write_scripts(bundle_dir: Path, starter_zip_name: str) -> None:
    bin_dir = bundle_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    launcher = bin_dir / "atlas-forge"
    launcher.write_text(
        """#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Atlas Forge 5.2.5 LTS launcher (Built on Blender 5.2.5 LTS, GPL-3.0-or-later. Not an official Blender Foundation release.)
set -euo pipefail

SELF_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
ROOT_DIR="$(cd "${SELF_DIR}/.." && pwd)"

export ATLAS_FORGE_ROOT="${ROOT_DIR}"
export ATLAS_PACKS_ROOT="${ATLAS_PACKS_ROOT:-${HOME}/.local/share/atlas/packs}"

if [[ "${1:-}" == "--verify" ]]; then
  shift
  exec "${SELF_DIR}/atlas-forge-verify" "$@"
fi

exec "${ROOT_DIR}/app/blender" "$@"
""",
        encoding="utf-8",
    )
    _chmod_exec(launcher)

    verify_sh = bin_dir / "atlas-forge-verify"
    verify_sh.write_text(
        """#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Offline turnkey self-verification for an installed Atlas Forge 5.2.5 LTS bundle.
set -euo pipefail

SELF_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
ROOT_DIR="$(cd "${SELF_DIR}/.." && pwd)"
export ATLAS_FORGE_ROOT="${ROOT_DIR}"
export ATLAS_PACKS_ROOT="${ATLAS_PACKS_ROOT:-${HOME}/.local/share/atlas/packs}"

CUDA_VISIBLE_DEVICES="" "${ROOT_DIR}/app/blender" --factory-startup --background --python-exit-code 1 --python-expr '
import ast, json, os, tempfile
from pathlib import Path
import bmesh, bpy
from atlas_omni.free_camera import active_meshmixer_keymap_snapshot, apply_free_camera_state, level_view3d_horizon
from atlas_omni.geometry_audit import audit_bmesh_object
from atlas_omni.pro_packs import AtlasProPackRegistry, verify_pack_archive
from atlas_omni.verified_ledger import AtlasVerifiedLedger

root = Path(os.environ["ATLAS_FORGE_ROOT"])
# Verify Optional Free Camera (Meshmixer Style) defaults OFF and round-trips cleanly without leaking keymaps
inp = bpy.context.preferences.inputs
assert inp.view_rotate_method == "TURNTABLE" and inp.use_mouse_depth_navigate is False, (inp.view_rotate_method, inp.use_mouse_depth_navigate)
with tempfile.TemporaryDirectory() as td_fc:
    fc_pref = Path(td_fc) / "nav.json"
    st_on = apply_free_camera_state(enabled=True, meshmixer_mouse=True, persist=True, prefs_path=fc_pref)
    assert st_on["view_rotate_method"] == "TRACKBALL" and st_on["use_mouse_depth_navigate"] is True and st_on["meshmixer_keymaps_active"] == 6, st_on
    lv = level_view3d_horizon()
    assert lv["ok"] and abs(lv["right_z_after"]) < 1e-4, lv
    st_off = apply_free_camera_state(enabled=False, persist=True, prefs_path=fc_pref)
    assert st_off["view_rotate_method"] == "TURNTABLE" and st_off["use_mouse_depth_navigate"] is False and len(active_meshmixer_keymap_snapshot()) == 0, st_off

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add(size=0.024, location=(0.0, 0.0, 0.012))
cube = bpy.context.active_object
audit = audit_bmesh_object(cube, min_wall_threshold_mm=0.8)
assert audit["manifold"] and audit["watertight"] and abs(audit["min_wall_mm"] - 24.0) < 0.25, audit

with tempfile.TemporaryDirectory() as td:
    with AtlasVerifiedLedger(Path(td) / ".atlas_ledger") as led:
        o = led.propose_and_commit_monotonic(
            label="turnkey verify cube",
            scene_sha256=audit["geometry_sha256"],
            source_channel="manual",
            audit_report=audit,
            require_manifold=True,
            require_watertight=True,
        )
        assert o.accepted
        ok, msg = led.verify_chain()
        assert ok, msg

# Verify MIT TRELLIS worker has zero GPL imports
worker_py = root / "workers/trellis_mit/trellis_server.py"
tree = ast.parse(worker_py.read_text(encoding="utf-8"))
forbidden = {"bpy", "bmesh", "mathutils", "atlas_omni", "atlas_blender"}
for node in ast.walk(tree):
    if isinstance(node, ast.Import):
        for alias in node.names:
            assert alias.name.split(".")[0] not in forbidden, f"GPL import in MIT worker: {alias.name}"
    elif isinstance(node, ast.ImportFrom) and node.module:
        assert node.module.split(".")[0] not in forbidden, f"GPL import in MIT worker: {node.module}"

# Verify bundled starter packs & installed pack registry
packs_dir = root / "packs"
pack_zips = sorted(packs_dir.glob("*.atlaspack.zip"))
assert pack_zips, "No bundled starter pack found"
for pz in pack_zips:
    res = verify_pack_archive(pz)
    assert res.ok, f"Bundled pack failed verification: {res.errors}"

reg = AtlasProPackRegistry(os.environ["ATLAS_PACKS_ROOT"])
installed = reg.list_installed_packs()
print("ATLAS_FORGE_VERIFY_PASS:", json.dumps({
    "blender_version": bpy.app.version_string,
    "audit_score": audit["score"],
    "min_wall_mm": audit["min_wall_mm"],
    "bundled_packs": [p.name for p in pack_zips],
    "installed_packs": installed,
    "mit_worker_isolated": True,
}))
'
""",
        encoding="utf-8",
    )
    _chmod_exec(verify_sh)

    install_sh = bundle_dir / "install.sh"
    install_sh.write_text(
        f"""#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Zero-root 1-command turnkey installer for Atlas Forge 5.2.5 LTS.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
PREFIX="${{HOME}}/.local/opt/atlas-forge"
BIN_DIR="${{HOME}}/.local/bin"
PACKS_DIR="${{HOME}}/.local/share/atlas/packs"
APPS_DIR="${{HOME}}/.local/share/applications"
ICONS_DIR="${{HOME}}/.local/share/icons/hicolor/scalable/apps"
INSTALL_DESKTOP=1
RUN_VERIFY=1
USE_HARDLINKS=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --bin-dir) BIN_DIR="$2"; shift 2 ;;
    --packs-dir) PACKS_DIR="$2"; shift 2 ;;
    --no-desktop) INSTALL_DESKTOP=0; shift ;;
    --skip-verify) RUN_VERIFY=0; shift ;;
    --hardlink) USE_HARDLINKS=1; shift ;;
    -h|--help)
      echo "Usage: ./install.sh [--prefix DIR] [--bin-dir DIR] [--packs-dir DIR] [--no-desktop] [--skip-verify] [--hardlink]"
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

echo "[atlas-forge] Verifying release SHA256SUMS.txt..."
(cd "${{SRC_DIR}}" && sha256sum -c SHA256SUMS.txt --quiet)

echo "[atlas-forge] Installing Atlas Forge 5.2.5 LTS into ${{PREFIX}}..."
if [[ -e "${{PREFIX}}" ]]; then
  if [[ ! -d "${{PREFIX}}" ]]; then
    echo "ERROR: Refusing to replace existing non-directory path: ${{PREFIX}}" >&2
    exit 1
  fi
  if [[ -n "$(ls -A "${{PREFIX}}" 2>/dev/null)" ]]; then
    if [[ ! -x "${{PREFIX}}/bin/atlas-forge" || ! -f "${{PREFIX}}/release_manifest.json" ]]; then
      echo "ERROR: Refusing to replace existing non-empty directory that is not an Atlas Forge install: ${{PREFIX}}" >&2
      echo "       (Expected both bin/atlas-forge and release_manifest.json. Choose an empty or dedicated --prefix.)" >&2
      exit 1
    fi
  fi
fi
mkdir -p "$(dirname "${{PREFIX}}")" "${{BIN_DIR}}" "${{PACKS_DIR}}"
STAGE="${{PREFIX}}.stage.$$"
rm -rf "${{STAGE}}"
if [[ "${{USE_HARDLINKS}}" -eq 1 ]]; then
  if ! cp -al "${{SRC_DIR}}" "${{STAGE}}" 2>/dev/null; then
    rm -rf "${{STAGE}}"
    cp -a "${{SRC_DIR}}" "${{STAGE}}"
  fi
else
  cp -a "${{SRC_DIR}}" "${{STAGE}}"
fi
if [[ -e "${{PREFIX}}" ]]; then
  BACKUP="${{PREFIX}}.prev.$$"
  mv "${{PREFIX}}" "${{BACKUP}}"
  mv "${{STAGE}}" "${{PREFIX}}"
  rm -rf "${{BACKUP}}"
else
  mv "${{STAGE}}" "${{PREFIX}}"
fi

ln -sfn "${{PREFIX}}/bin/atlas-forge" "${{BIN_DIR}}/atlas-forge"
ln -sfn "${{PREFIX}}/bin/atlas-forge-verify" "${{BIN_DIR}}/atlas-forge-verify"

echo "[atlas-forge] Installing verified Open Starter Pack into ${{PACKS_DIR}}..."
CUDA_VISIBLE_DEVICES="" "${{PREFIX}}/app/blender" --factory-startup --background --python-exit-code 1 --python-expr "
from atlas_omni.pro_packs import AtlasProPackRegistry
reg = AtlasProPackRegistry('${{PACKS_DIR}}')
res = reg.install_archive('${{PREFIX}}/packs/{starter_zip_name}')
assert res.ok, res.errors
print('[atlas-forge] Installed pack:', res.pack_id, res.version, 'files=', res.file_count, 'bundle_sha256=', res.bundle_sha256[:16])
"

if [[ "${{INSTALL_DESKTOP}}" -eq 1 ]]; then
  mkdir -p "${{APPS_DIR}}" "${{ICONS_DIR}}"
  cp -f "${{PREFIX}}/branding/atlas-forge.svg" "${{ICONS_DIR}}/atlas-forge.svg"
  sed "s|@ATLAS_FORGE_EXEC@|${{PREFIX}}/bin/atlas-forge|g; s|@ATLAS_FORGE_ICON@|${{ICONS_DIR}}/atlas-forge.svg|g" \
    "${{PREFIX}}/branding/atlas-forge.desktop" > "${{APPS_DIR}}/atlas-forge.desktop"
  echo "[atlas-forge] Installed desktop entry: ${{APPS_DIR}}/atlas-forge.desktop"
fi

if [[ "${{RUN_VERIFY}}" -eq 1 ]]; then
  echo "[atlas-forge] Running post-install offline self-verification..."
  ATLAS_PACKS_ROOT="${{PACKS_DIR}}" "${{PREFIX}}/bin/atlas-forge-verify"
fi

echo "[atlas-forge] Installation complete. Launch with: ${{BIN_DIR}}/atlas-forge"
""",
        encoding="utf-8",
    )
    _chmod_exec(install_sh)

    uninstall_sh = bundle_dir / "uninstall.sh"
    uninstall_sh.write_text(
        """#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

PREFIX="${1:-${HOME}/.local/opt/atlas-forge}"
BIN_DIR="${2:-${HOME}/.local/bin}"

if [[ -e "${PREFIX}" ]]; then
  if [[ ! -d "${PREFIX}" || ! -x "${PREFIX}/bin/atlas-forge" || ! -f "${PREFIX}/release_manifest.json" ]]; then
    echo "ERROR: Refusing to remove path that is not a verified Atlas Forge install: ${PREFIX}" >&2
    echo "       (Expected both bin/atlas-forge and release_manifest.json.)" >&2
    exit 1
  fi
  rm -rf "${PREFIX}"
fi
rm -f "${BIN_DIR}/atlas-forge" "${BIN_DIR}/atlas-forge-verify"
rm -f "${HOME}/.local/share/applications/atlas-forge.desktop"
rm -f "${HOME}/.local/share/icons/hicolor/scalable/apps/atlas-forge.svg"
echo "[atlas-forge] Uninstalled from ${PREFIX} (user packs in ~/.local/share/atlas/packs preserved)."
""",
        encoding="utf-8",
    )
    _chmod_exec(uninstall_sh)


def render_trademark_notice() -> str:
    return f"""{PUBLIC_PRODUCT_NAME} {VERSION} LTS — Trademark & Attribution Notice
===================================================================

{ATTRIBUTION_LINE}

1. Independent Atlas Product Mark
   "Atlas Forge" and "Atlas Creative Suite" are independent names for Atlas Creative Lab's
   distribution. "Blender" and the Blender logo are registered trademarks of the Blender
   Foundation. No Blender Foundation logo is used as the Atlas Forge product icon, desktop
   launcher, or application top-bar menu (app/blender.svg, app/blender-symbolic.svg, and
   app/blender.desktop are stripped from the release bundle). Upstream Blender splash and
   About dialog artwork remain compiled inside the app/blender binary (with the splash
   screen disabled at startup by atlas_omni).

2. Four-Way License Isolation
   - Atlas Forge core application (app/, bin/, source/): GPL-3.0-or-later.
   - TRELLIS.2-4B out-of-process worker (workers/trellis_mit/): MIT License, invoked
     strictly across a localhost HTTP/JSON process boundary with zero GPL code imports.
   - Open Starter Pack (packs/*.atlaspack.zip): CC0-1.0 pure declarative data/media assets
     (zero executable code; enforced by pro_packs.py data-only firewall).
   - Sibling integrations (Godot by Atlas [MIT], DragonFruit by Atlas [AGPL-3.0],
     atlas-ingine [Apache-2.0]) operate strictly out-of-process over documented localhost
     contracts (contracts/).
"""


def render_gpl3_source_offer(patch_sha: str) -> str:
    return f"""{PUBLIC_PRODUCT_NAME} {VERSION} LTS — GPL-3.0-or-later Corresponding Source Offer
===================================================================================

This distribution includes a modified build of Blender {VERSION} LTS licensed under the
GNU General Public License v3.0 or later (full license texts in app/license/).

Exact Corresponding Source Reproduction:
  1. Upstream Blender repository : https://projects.blender.org/blender/blender.git
  2. Pinned upstream tag         : {UPSTREAM_TAG}
  3. Pinned upstream commit      : {UPSTREAM_COMMIT}
  4. Pinned Linux x64 libs commit: {UPSTREAM_LIBS_COMMIT} (tag {UPSTREAM_TAG})
  5. Bundled complete diff patch : source/atlas-forge-{VERSION}-upstream-diff.patch
     SHA-256                     : {patch_sha}

Applying source/atlas-forge-{VERSION}-upstream-diff.patch onto upstream Blender commit
{UPSTREAM_COMMIT} reproduces 100% of the C++, Python, startup template, and theme source
code compiled into app/blender.

Written Offer (GPLv3 Section 6(b)):
Atlas Creative Lab will provide the complete machine-readable corresponding source code
for this binary distribution for at least three years following distribution.
To request the corresponding source, open an issue or download from the public repository
at https://github.com/Atlas3DSS/atlas-forge or contact opensource@atlas3dss.com.
"""


def _write_branding_and_legal(bundle_dir: Path, patch_sha: str, *, sync_repo_root: bool = False) -> None:
    bdir = bundle_dir / "branding"
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / "atlas-forge.svg").write_text(ATLAS_FORGE_SVG, encoding="utf-8")
    (bdir / "atlas-forge.desktop").write_text(
        f"""[Desktop Entry]
Name={PUBLIC_PRODUCT_NAME}
GenericName=3D Modeler & Creative Suite
Comment={ATTRIBUTION_LINE}
Exec=@ATLAS_FORGE_EXEC@ %f
Icon=@ATLAS_FORGE_ICON@
Terminal=false
Type=Application
Categories=Graphics;3DGraphics;
StartupNotify=true
StartupWMClass=AtlasForge
""",
        encoding="utf-8",
    )

    tm_text = render_trademark_notice()
    gpl_text = render_gpl3_source_offer(patch_sha)
    (bundle_dir / "TRADEMARK_NOTICE.txt").write_text(tm_text, encoding="utf-8")
    (bundle_dir / "GPL3_SOURCE_OFFER.txt").write_text(gpl_text, encoding="utf-8")
    if sync_repo_root:
        (ROOT / "TRADEMARK_NOTICE.txt").write_text(tm_text, encoding="utf-8")
        (ROOT / "GPL3_SOURCE_OFFER.txt").write_text(gpl_text, encoding="utf-8")

    (bundle_dir / "README_RELEASE.md").write_text(
        f"""# {PUBLIC_PRODUCT_NAME} {VERSION} LTS (Linux x64 Turnkey Bundle)

> {ATTRIBUTION_LINE}

## Quick Install (Zero Root)

```sh
./install.sh
```

Installs to `~/.local/opt/atlas-forge`, links `atlas-forge` and `atlas-forge-verify` into
`~/.local/bin`, installs the verified CC0-1.0 Open Starter Pack (`5` 16-bit sculpt alphas,
`8` Omni-Brush presets, `3` resin/FDM print profiles, `3` Godot humanoid rig templates,
`2` AgX look-dev studio rigs, and the Atlas Dark theme), and runs an offline
post-install self-verification.

Custom prefix / headless install:

```sh
./install.sh --prefix /opt/atlas-forge --bin-dir /usr/local/bin --no-desktop
```

Uninstall:

```sh
./uninstall.sh
```

## Included Components & License Boundaries

| Directory | License | Purpose |
|---|---|---|
| `app/`, `bin/` | GPL-3.0-or-later | Compiled Atlas Forge {VERSION} LTS binary + built-in `atlas_omni` Creative Mode (`Ctrl+F10` toggles full Power User Mode), Verified Ledger, Omni-Brush surgery workbench, 16-bit Sculpt Alphas, Bones-First rigging, and Godot/DragonFruit bridges |
| `workers/trellis_mit/` | MIT | Strictly out-of-process TRELLIS.2-4B loopback HTTP worker (zero GPL imports) |
| `packs/` | CC0-1.0 (pure data) | Verified `atlas-miniature-sculpt-starter` pack (zero executable code) |
| `contracts/` | MIT / JSON Schema | IPC (`atlas-omni-ipc/v1`), Verified Ledger, Godot/DragonFruit bridges, and Pro Pack (`atlas-pro-pack/v1`) contracts |
| `source/` | GPL-3.0-or-later | Complete corresponding source diff over pinned upstream Blender `{UPSTREAM_TAG}` (`{UPSTREAM_COMMIT[:12]}`) |

## Optional Local GPU Backends

- **Atlas Omni / `ingine-serve`**: set `ATLAS_INGINE_URL=http://127.0.0.1:8003` (works 100% offline when unset).
- **TRELLIS.2-4B GPU Worker**: launch `./workers/trellis_mit/run_worker_gpu.sh --port 47290` in a separate process.
""",
        encoding="utf-8",
    )


def build_release(
    *,
    out_root: Path,
    make_archive: bool = True,
    use_hardlinks: bool = False,
) -> dict[str, Any]:
    out_root = out_root.resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    release_name = f"{PUBLIC_SLUG}-{VERSION}-linux-x64"
    bundle_dir = out_root / release_name
    stage_dir = out_root / f".stage_{release_name}_{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    # 1. Stage compiled relocatable app/ (stripping Blender Foundation brand icons/desktop)
    app_src = Path(os.environ.get("ATLAS_INSTALL_DIR", str(ROOT / "install_desktop")))
    app_dst = stage_dir / "app"
    if use_hardlinks:
        subprocess.run(["cp", "-al", str(app_src), str(app_dst)], check=True)
    else:
        subprocess.run(["cp", "-a", str(app_src), str(app_dst)], check=True)
    for stripped in STRIPPED_UPSTREAM_BRAND_FILES:
        p = app_dst / stripped
        if p.exists():
            p.unlink()
    _sync_atlas_omni_into_app(app_dst)

    # 2. Stage strictly separated MIT TRELLIS.2-4B worker
    worker_dst = stage_dir / "workers/trellis_mit"
    worker_dst.mkdir(parents=True, exist_ok=True)
    for fname in ("LICENSE", "trellis_server.py", "run_worker_gpu.sh"):
        shutil.copy2(ROOT / "workers/trellis_mit" / fname, worker_dst / fname)
    _chmod_exec(worker_dst / "run_worker_gpu.sh")

    # 3. Build & bundle verified Open Starter Pack (.atlaspack.zip)
    packs_dst = stage_dir / "packs"
    starter_summary = build_starter_pack(packs_dst, version="1.0.0", alpha_size=256)
    starter_zip_name = Path(starter_summary["archive_path"]).name
    starter_summary["archive_path"] = f"packs/{starter_zip_name}"

    # 4. Copy all machine-readable contracts
    contracts_dst = stage_dir / "contracts"
    contracts_dst.mkdir(parents=True, exist_ok=True)
    for cfile in sorted((ROOT / "contracts").glob("*.json")):
        shutil.copy2(cfile, contracts_dst / cfile.name)

    # 5. Copy exact GPL-3.0 corresponding source patch over pinned upstream v5.2.5
    blender_repo = Path(os.environ.get("ATLAS_BLENDER_REPO", str(ROOT / "blender")))
    src_dst = stage_dir / "source"
    src_dst.mkdir(parents=True, exist_ok=True)
    patch_path = src_dst / f"{PUBLIC_SLUG}-{VERSION}-upstream-diff.patch"
    if (blender_repo / ".git").exists():
        diff_proc = subprocess.run(["git", "-C", str(blender_repo), "diff", "--binary", f"{UPSTREAM_COMMIT}..HEAD"], capture_output=True, check=True)
        patch_path.write_bytes(diff_proc.stdout)
    else:
        shutil.copy2(ROOT / "source" / patch_path.name, patch_path)
    patch_sha = sha256_file(patch_path)
    pin_payload = {
        "product": PUBLIC_PRODUCT_NAME,
        "version": VERSION,
        "upstream_repo": "https://projects.blender.org/blender/blender.git",
        "upstream_tag": UPSTREAM_TAG,
        "upstream_commit": UPSTREAM_COMMIT,
        "upstream_libs_commit": UPSTREAM_LIBS_COMMIT,
        "diff_patch_file": patch_path.name,
        "diff_patch_sha256": patch_sha,
        "diff_patch_bytes": int(patch_path.stat().st_size),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    pin_text = json.dumps(pin_payload, indent=2) + "\n"
    (src_dst / "UPSTREAM_PIN.json").write_text(pin_text, encoding="utf-8")
    if (ROOT / "source").is_dir():
        (ROOT / "source/UPSTREAM_PIN.json").write_text(pin_text, encoding="utf-8")

    # 6. Write launcher scripts, branding, legal notices, and README (sync single canonical legal texts to repo root too)
    _write_scripts(stage_dir, starter_zip_name)
    _write_branding_and_legal(stage_dir, patch_sha, sync_repo_root=True)

    # 7. Compute deterministic SHA256SUMS.txt covering critical binaries, startup modules, workers, packs, contracts, legal, source
    checksum_targets: list[Path] = []
    fixed_rel_paths = [
        "app/blender",
        "app/license/license.md",
        "app/license/licenses.json",
        "bin/atlas-forge",
        "bin/atlas-forge-verify",
        "branding/atlas-forge.svg",
        "branding/atlas-forge.desktop",
        "install.sh",
        "uninstall.sh",
        "GPL3_SOURCE_OFFER.txt",
        "TRADEMARK_NOTICE.txt",
        "README_RELEASE.md",
    ]
    for rel in fixed_rel_paths:
        p = stage_dir / rel
        if p.is_file():
            checksum_targets.append(p)
    for glob_dir in (
        stage_dir / "app/5.2/scripts/startup/atlas_omni",
        stage_dir / "workers/trellis_mit",
        stage_dir / "packs",
        stage_dir / "contracts",
        stage_dir / "source",
    ):
        for p in sorted(glob_dir.rglob("*")):
            if p.is_file():
                checksum_targets.append(p)

    seen_rel: set[str] = set()
    sum_lines: list[str] = []
    manifest_files: list[dict[str, Any]] = []
    for p in sorted(checksum_targets, key=lambda x: x.relative_to(stage_dir).as_posix()):
        rel = p.relative_to(stage_dir).as_posix()
        if rel in seen_rel:
            continue
        seen_rel.add(rel)
        digest = sha256_file(p)
        sum_lines.append(f"{digest}  {rel}\n")
        manifest_files.append({"relpath": rel, "sha256": digest, "size_bytes": int(p.stat().st_size)})

    (stage_dir / "SHA256SUMS.txt").write_text("".join(sum_lines), encoding="utf-8")
    release_sha = hashlib.sha256("".join(sum_lines).encode("utf-8")).hexdigest()

    release_manifest = {
        "schema": "atlas-forge-release/v1",
        "product_name": PUBLIC_PRODUCT_NAME,
        "slug": PUBLIC_SLUG,
        "version": VERSION,
        "platform": "linux-x64",
        "attribution": ATTRIBUTION_LINE,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "upstream_tag": UPSTREAM_TAG,
        "upstream_commit": UPSTREAM_COMMIT,
        "diff_patch_file": patch_path.name,
        "diff_patch_sha256": patch_sha,
        "stripped_upstream_brand_files": list(STRIPPED_UPSTREAM_BRAND_FILES),
        "starter_pack": starter_summary,
        "checksum_file_count": len(manifest_files),
        "release_manifest_sha256": release_sha,
        "files": manifest_files,
    }
    (stage_dir / "release_manifest.json").write_text(
        json.dumps(release_manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # Atomic swap into final release directory
    if bundle_dir.exists():
        old_dir = out_root / f".old_{release_name}_{os.getpid()}"
        os.replace(bundle_dir, old_dir)
        os.replace(stage_dir, bundle_dir)
        shutil.rmtree(old_dir, ignore_errors=True)
    else:
        os.replace(stage_dir, bundle_dir)

    result: dict[str, Any] = {
        "release_dir": str(bundle_dir),
        "release_manifest_path": str(bundle_dir / "release_manifest.json"),
        "release_manifest_sha256": release_sha,
        "checksum_file_count": len(manifest_files),
        "diff_patch_sha256": patch_sha,
        "starter_pack": starter_summary,
    }

    if make_archive:
        tar_path = out_root / f"{release_name}.tar.gz"
        tmp_tar = out_root / f".{release_name}.{os.getpid()}.tar.gz.tmp"
        compressor = "pigz -1" if shutil.which("pigz") else "gzip -1"
        subprocess.run(
            ["tar", "-C", str(out_root), "-I", compressor, "-cf", str(tmp_tar), release_name],
            check=True,
        )
        os.replace(tmp_tar, tar_path)
        tar_sha = sha256_file(tar_path)
        (out_root / f"{release_name}.tar.gz.sha256").write_text(
            f"{tar_sha}  {tar_path.name}\n", encoding="utf-8"
        )
        result["archive_path"] = str(tar_path)
        result["archive_sha256"] = tar_sha
        result["archive_size_bytes"] = int(tar_path.stat().st_size)

    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Package turnkey Linux x64 Atlas Forge 5.2.5 LTS release")
    ap.add_argument("--out-dir", default=str(ROOT / "releases"))
    ap.add_argument("--no-archive", action="store_true")
    ap.add_argument("--hardlink", action="store_true", help="Hardlink app/ files when staging on same filesystem")
    args = ap.parse_args(argv)

    res = build_release(
        out_root=Path(args.out_dir),
        make_archive=(not args.no_archive),
        use_hardlinks=args.hardlink,
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
