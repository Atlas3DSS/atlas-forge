#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build and cryptographically verify Atlas Creative Suite Open Starter & Pro Studio Packs.

Generates pure-data .atlaspack.zip bundles (ZERO executable code; strict GPLv3 <-> Commercial Data
firewall) with real 16-bit grayscale sculpt alphas, calibrated Omni-Brush presets, resin/FDM print
profiles, Bones-First rig templates, AgX studio lighting rigs, and Atlas Dark theme presets.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas_blender.pro_packs import AtlasProPackRegistry, build_pack_archive, verify_pack_archive
from atlas_blender.sculpt_alpha import (
    encode_png_gray16,
    postprocess_sculpt_alpha,
    synthesize_procedural_alpha_heightfield,
)


STARTER_ALPHAS: tuple[tuple[str, str, str, str], ...] = (
    ("dragon_scales", "overlapping dragon scales", "stamp", "Anchored organic armor scale stamp (exact 0.0 border)"),
    ("chainmail_rake", "battle-damaged chainmail links", "rake", "Tileable seamless armor weave rake (exact 0.0 seam)"),
    ("heraldic_crest", "heraldic shield crest", "stamp", "Crisp high-relief heraldic emblem stamp"),
    ("stone_masonry", "chipped stone masonry blocks", "rake", "Seamless weathered architectural stone rake"),
    ("gothic_filigree", "ornate gothic filigree scroll", "stamp", "Decorative cathedral trim and pauldron filigree stamp"),
)


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_starter_pack(
    output_dir: Path,
    *,
    version: str = "1.0.0",
    alpha_size: int = 256,
    hmac_secret: bytes | None = None,
) -> dict[str, Any]:
    """Build the verified CC0-1.0 Open Starter Pack (atlas-miniature-sculpt-starter)."""
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    pack_id = "atlas-miniature-sculpt-starter"
    zip_path = output_dir / f"{pack_id}-{version}.atlaspack.zip"

    with tempfile.TemporaryDirectory(prefix="atlas_starter_pack_") as td:
        stage = Path(td)
        file_specs: list[dict[str, Any]] = []

        # 1. Generate 5 genuinely distinct verified 16-bit grayscale sculpt alphas (exact 0.0 border/seam)
        seen_png_shas: dict[str, str] = {}
        for slug, prompt, mode, desc in STARTER_ALPHAS:
            raw_hf = synthesize_procedural_alpha_heightfield(prompt, size=alpha_size, seed=42)
            proc = postprocess_sculpt_alpha(
                raw_grid=raw_hf,
                prompt=prompt,
                alpha_library_dir=stage / "alphas",
                mode=mode,
                seed=42,
                delight_photo=False,
            )
            if proc.png16_sha256 in seen_png_shas:
                raise RuntimeError(
                    f"Starter pack alpha collision: {slug!r} matched {seen_png_shas[proc.png16_sha256]!r} ({proc.png16_sha256})"
                )
            seen_png_shas[proc.png16_sha256] = slug
            png_rel = Path(proc.png16_path).relative_to(stage).as_posix()
            meta_rel = Path(proc.meta_path).relative_to(stage).as_posix()
            # Strip build-time absolute /tmp staging paths from packaged alpha_meta.json
            meta_obj = json.loads(Path(proc.meta_path).read_text(encoding="utf-8"))
            meta_obj.pop("png16_path", None)
            meta_obj.pop("meta_path", None)
            meta_obj["png16_relpath"] = png_rel
            meta_obj["meta_relpath"] = meta_rel
            _write_json(Path(proc.meta_path), meta_obj)
            file_specs.append(
                {
                    "relpath": png_rel,
                    "kind": "sculpt_alpha_16bit",
                    "metadata": {
                        "slug": slug,
                        "mode": mode,
                        "width": proc.width,
                        "height": proc.height,
                        "bit_depth": 16,
                        "unique_u16_levels": proc.unique_u16_levels,
                        "border_max_error": proc.border_max_error,
                        "seam_max_diff": proc.seam_max_diff,
                        "description": desc,
                    },
                }
            )
            file_specs.append(
                {
                    "relpath": meta_rel,
                    "kind": "sculpt_alpha_meta",
                    "metadata": {"slug": slug, "mode": mode},
                }
            )

        # 2. Calibrated Omni-Brush Presets (pure declarative JSON)
        brushes_rel = "presets/omni_brush_presets.json"
        _write_json(
            stage / brushes_rel,
            {
                "schema": "atlas-omni-brush-presets/v1",
                "presets": [
                    {
                        "id": "mini_28mm_clay_build",
                        "title": "28mm Heroic Clay Strips",
                        "prompt": "clay build strips radius 4.5mm, keep walls >= 1.2mm",
                        "min_wall_floor_mm": 1.2,
                        "recommended_scale_mm": 32.0,
                    },
                    {
                        "id": "mini_armor_crease",
                        "title": "Crisp Armor Panel Crease",
                        "prompt": "sharp crease groove radius 3.5mm with x-symmetry, keep walls >= 1.2mm",
                        "min_wall_floor_mm": 1.2,
                        "recommended_scale_mm": 75.0,
                    },
                    {
                        "id": "mini_cloth_pinch",
                        "title": "Heroic Drapery Ridge Pinch",
                        "prompt": "pinch ridge edge radius 5.0mm, keep walls >= 1.2mm",
                        "min_wall_floor_mm": 1.2,
                        "recommended_scale_mm": 75.0,
                    },
                    {
                        "id": "resin_hollow_collector",
                        "title": "Collector 75mm Hollow + Drain",
                        "prompt": "hollow to 2.0mm wall with 3.5mm drain hole at base",
                        "wall_mm": 2.0,
                        "drain_hole_diameter_mm": 3.5,
                    },
                    {
                        "id": "resin_keyed_cut_standard",
                        "title": "Resin Keyed Cut & Peg (0.22 mm clearance)",
                        "prompt": "keyed cut at z=36mm with 6.0mm peg and 0.22mm clearance",
                        "peg_diameter_mm": 6.0,
                        "clearance_mm": 0.22,
                    },
                    {
                        "id": "support_scar_taubin_heal",
                        "title": "Support-Scar Harmonic Heal",
                        "prompt": "heal support scars radius 5.0mm",
                        "iterations": 12,
                    },
                    {
                        "id": "inspector_print_preflight",
                        "title": "Print Preflight Inspector Auto-Repair",
                        "prompt": "inspector auto-repair floating islands and tears",
                        "require_watertight": True,
                    },
                    {
                        "id": "armor_shell_mask_thicken",
                        "title": "Mask & Thicken Pauldron Plate",
                        "prompt": "mask and thicken armor shell radius 6.0mm, keep walls >= 1.4mm",
                        "min_wall_floor_mm": 1.4,
                    },
                ],
            },
        )
        file_specs.append({"relpath": brushes_rel, "kind": "omni_brush_preset", "metadata": {"count": 8}})

        # 3. Calibrated Resin / FDM Print Profiles (aligned with DragonFruit)
        print_rel = "profiles/resin_print_profiles.json"
        _write_json(
            stage / print_rel,
            {
                "schema": "atlas-print-profiles/v1",
                "dragonfruit_contract": "atlas-mesh-handoff/v1",
                "profiles": [
                    {
                        "id": "resin_28mm_heroic",
                        "title": "28-32mm Tabletop Resin Miniature (MSLA 50um)",
                        "min_wall_mm": 1.2,
                        "recommended_hollow": False,
                        "peg_clearance_mm": 0.20,
                        "overhang_deg": 45.0,
                        "max_peel_force_n": 18.0,
                        "units": "mm",
                        "up_axis": "Z",
                    },
                    {
                        "id": "resin_75mm_collector",
                        "title": "75mm Collector Bust / Statue (MSLA 30-50um)",
                        "min_wall_mm": 1.4,
                        "recommended_hollow": True,
                        "hollow_wall_mm": 2.0,
                        "drain_hole_diameter_mm": 3.5,
                        "peg_clearance_mm": 0.22,
                        "overhang_deg": 45.0,
                        "max_peel_force_n": 25.0,
                        "units": "mm",
                        "up_axis": "Z",
                    },
                    {
                        "id": "fdm_04mm_terrain",
                        "title": "FDM 0.4mm Nozzle Terrain & Props",
                        "min_wall_mm": 1.6,
                        "recommended_hollow": False,
                        "peg_clearance_mm": 0.30,
                        "overhang_deg": 50.0,
                        "units": "mm",
                        "up_axis": "Z",
                    },
                ],
            },
        )
        file_specs.append({"relpath": print_rel, "kind": "resin_print_profile", "metadata": {"count": 3}})

        # 4. Bones-First Rig Templates (aligned with Godot SkeletonProfileHumanoid)
        rig_rel = "rigs/bones_first_rig_templates.json"
        _write_json(
            stage / rig_rel,
            {
                "schema": "atlas-rig-templates/v1",
                "godot_profile": "SkeletonProfileHumanoid",
                "templates": [
                    {
                        "id": "humanoid_22_godot",
                        "title": "Canonical 22-Bone Godot Humanoid A-Pose",
                        "bone_count": 22,
                        "arm_spread_deg": 35.0,
                        "leg_spread_deg": 8.0,
                        "target_height_m": 1.75,
                    },
                    {
                        "id": "heroic_miniature_28mm",
                        "title": "Heroic Proportions Miniature Armature (32mm / 75mm)",
                        "bone_count": 22,
                        "arm_spread_deg": 38.0,
                        "leg_spread_deg": 10.0,
                        "head_scale_ratio": 1.22,
                        "target_height_m": 0.075,
                    },
                    {
                        "id": "dynamic_action_slash",
                        "title": "Action Sword-Slash Keyframe Preset (24 fps, 32 frames)",
                        "action_name": "Atlas_slash",
                        "fps": 24,
                        "frame_start": 1,
                        "frame_end": 32,
                        "hero_print_frame": 16,
                    },
                ],
            },
        )
        file_specs.append({"relpath": rig_rel, "kind": "rig_template", "metadata": {"count": 3}})

        # 5. AgX Studio Look-Dev Lighting Rigs
        light_rel = "lighting/agx_studio_rigs.json"
        _write_json(
            stage / light_rel,
            {
                "schema": "atlas-lighting-rigs/v1",
                "view_transform": "AgX",
                "rigs": [
                    {
                        "id": "atlas_obsidian_rim",
                        "title": "Atlas Obsidian Rim Showcase",
                        "background_hex": "#0E1014",
                        "cyclorama_hex": "#14171D",
                        "lights": [
                            {"name": "Key", "color_hex": "#FFF2DC", "energy": 6.5, "spread_deg": 70.0},
                            {"name": "Fill", "color_hex": "#A8CEF0", "energy": 2.6, "spread_deg": 95.0},
                            {"name": "Rim", "color_hex": "#F5D082", "energy": 5.0, "spread_deg": 65.0},
                        ],
                    },
                    {
                        "id": "atlas_warm_clay_turntable",
                        "title": "Warm Clay Sculpt Inspection (6-Angle Sight)",
                        "background_hex": "#111315",
                        "cyclorama_hex": "#1E2225",
                        "lights": [
                            {"name": "Key", "color_hex": "#FFEBD2", "energy": 5.8, "spread_deg": 75.0},
                            {"name": "Fill", "color_hex": "#C8DCF2", "energy": 2.8, "spread_deg": 100.0},
                            {"name": "Rim", "color_hex": "#F8D89C", "energy": 4.2, "spread_deg": 68.0},
                        ],
                    },
                ],
            },
        )
        file_specs.append({"relpath": light_rel, "kind": "lighting_rig_preset", "metadata": {"count": 2}})

        # 6. Atlas Dark 5.2.5 Theme XML
        theme_src = ROOT / "scripts/presets/interface_theme/Atlas_Dark.xml"
        theme_rel = "themes/Atlas_Dark_525.xml"
        if theme_src.is_file():
            (stage / theme_rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(theme_src, stage / theme_rel)
            file_specs.append({"relpath": theme_rel, "kind": "theme_xml", "metadata": {"blender_version": "5.2.5"}})

        # 7. Pure-Data License Notice
        lic_rel = "LICENSE_PACK.txt"
        (stage / lic_rel).write_text(
            "Atlas Miniature Sculpt Starter Pack (atlas-miniature-sculpt-starter)\n"
            "License: CC0-1.0 Universal (Public Domain Dedication)\n\n"
            "This pack contains strictly pure declarative data and media assets (16-bit PNG heightmaps,\n"
            "JSON presets, XML theme tokens). It contains ZERO executable code and is completely\n"
            "independent of the GPL-3.0-or-later Atlas Forge application binary.\n\n"
            "Commercial and non-commercial use of assets sculpted with this pack is 100% unrestricted.\n",
            encoding="utf-8",
        )
        file_specs.append({"relpath": lic_rel, "kind": "license_notice", "metadata": {"spdx": "CC0-1.0"}})

        summary = build_pack_archive(
            staging_dir=stage,
            output_zip=zip_path,
            pack_id=pack_id,
            version=version,
            tier="open_starter",
            title="Atlas Miniature & Sculpt Starter Pack",
            description=(
                "Verified CC0-1.0 starter bundle for Atlas Forge 5.2.5 LTS (Built on Blender): "
                "5 real 16-bit PNG sculpt alphas (exact 0.0 border/seam), 8 calibrated Omni-Brush presets, "
                "3 resin/FDM print profiles aligned with DragonFruit, 3 Godot humanoid rig templates, "
                "2 AgX studio look-dev lighting rigs, and the Atlas Dark theme."
            ),
            license_info={
                "spdx_or_id": "CC0-1.0",
                "commercial_use_allowed": True,
                "redistributable": True,
                "notice_file": lic_rel,
            },
            file_specs=file_specs,
            hmac_secret=hmac_secret,
        )

    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build and verify Atlas Open Starter / Pro Studio Pack archives")
    ap.add_argument("--out-dir", default=str(ROOT / "packs"))
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--alpha-size", type=int, default=256)
    ap.add_argument("--verify-install", action="store_true", help="Also test atomic install into a temp registry")
    args = ap.parse_args(argv)

    summary = build_starter_pack(Path(args.out_dir), version=args.version, alpha_size=args.alpha_size)
    if args.verify_install:
        with tempfile.TemporaryDirectory(prefix="atlas_pack_reg_test_") as td:
            reg = AtlasProPackRegistry(td)
            res = reg.install_archive(summary["archive_path"])
            if not res.ok:
                raise SystemExit(f"Registry install verification failed: {res.errors}")
            summary["registry_install_verified"] = {
                "installed_packs": reg.list_installed_packs(),
                "alpha_count": len(reg.query_assets(kind="sculpt_alpha_16bit")),
                "total_verified_assets": len(reg.query_assets()),
            }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
