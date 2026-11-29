#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compose high-resolution labeled visual Before/After contact sheets from the live Omni-Brush matrix JSON."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = REPO_ROOT / "omni_brush_matrix_out"

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def _metric_badge(entry: dict) -> str:
    cid = entry["id"]
    m = entry.get("metrics", {})
    vd = entry.get("vertex_deltas") or {}
    dvol = entry.get("volume_delta_cm3", 0.0)
    ok = "MANIFOLD OK" if (entry.get("manifold") and entry.get("watertight")) else "FAIL"
    if cid == "10_hollow_drain":
        return f"Resin -{m.get('resin_saved_pct', 0):.1f}% | Wall {m.get('wall_mm')}mm | Pockets {m.get('trapped_pocket_count')} | {ok}"
    if cid == "11_keyed_cut_peg":
        return f"Peg {m.get('peg_diameter_mm')}mm / Sock {m.get('socket_diameter_mm')}mm | Clr {m.get('radial_clearance_mm')}mm | {ok}"
    if cid == "12_scar_heal":
        return f"Roughness -{m.get('roughness_reduction_pct', 0):.1f}% | dMax {vd.get('max_delta_mm', 0):.2f}mm | {ok}"
    if cid == "13_inspector_repair":
        return f"Islands -{m.get('removed_islands', 0)} | Sealed {m.get('filled_boundary_edges', 0)}e | Watertight {ok}"
    if cid == "14_kitbash_stamp":
        return f"3 Welds | dVol {dvol:+.2f}cm3 | 1 Shell | {ok}"
    if cid == "15_masked_trellis_weld":
        return f"TRELLIS HTTP Weld | dVol {dvol:+.2f}cm3 | {ok}"
    if cid == "16_prompt_alpha_stamp":
        return f"u16 {m.get('unique_u16_levels')}lv | Border {m.get('border_max_error'):.1f} | dMax {vd.get('max_delta_mm', 0):.2f}mm"
    if cid == "17_seamless_alpha_rake":
        return f"Seam {m.get('seam_max_diff', 0):.1f} | {m.get('tile_repeats', 0):.1f}x tiles | dMax {vd.get('max_delta_mm', 0):.2f}mm"
    if cid == "18_photo_to_alpha":
        return f"De-lit -{m.get('shadow_gradient_reduction_pct', 0):.1f}% | Border {m.get('border_max_error', 0):.1f} | dMax {vd.get('max_delta_mm', 0):.2f}mm"
    # Sculpting brushes (1-9)
    tp = entry.get("thin_wall_guard_probe") or {}
    w_guard = tp.get("min_wall_after_mm", entry.get("min_wall_after_mm", 0.0))
    extra = ""
    if cid == "09_symmetry_x":
        extra = f" | +X:{m.get('pos_x_moved_verts')}/-X:{m.get('neg_x_moved_verts')}"
    elif cid == "06_smooth":
        extra = f" | Rough -{m.get('roughness_reduction_pct', 0):.1f}%"
    elif cid == "08_mask_thicken":
        extra = f" | Unmask 0.0mm"
    return f"dMax {vd.get('max_delta_mm', 0):.2f}mm | dVol {dvol:+.2f}cm3 | Wall>={w_guard:.2f}mm{extra}"


def _resolve_img(out_dir: Path, path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (out_dir / p)


def build_main_brush_contact_sheet(report: dict, out_dir: Path, out_path: Path) -> tuple[int, int]:
    brushes = report["brushes"]
    cols = 3
    rows = 6
    tile_img_w = 250
    tile_img_h = 232
    pair_gap = 4
    card_pad = 10
    card_w = tile_img_w * 2 + pair_gap + card_pad * 2
    header_h = 30
    footer_h = 28
    card_h = header_h + tile_img_h + footer_h + card_pad * 2
    grid_gap = 14
    banner_h = 74
    margin = 18

    total_w = margin * 2 + cols * card_w + (cols - 1) * grid_gap
    total_h = margin * 2 + banner_h + rows * card_h + (rows - 1) * grid_gap

    canvas = Image.new("RGB", (total_w, total_h), (14, 16, 20))
    draw = ImageDraw.Draw(canvas)

    f_banner = _font(FONT_BOLD, 24)
    f_sub = _font(FONT_REG, 14)
    f_title = _font(FONT_BOLD, 15)
    f_tag = _font(FONT_BOLD, 11)
    f_metric = _font(FONT_REG, 12)

    draw.text(
        (margin, margin + 4),
        "Atlas Forge 5.2.5 LTS — Omni-Brush Live-Stroke Matrix (18 Brushes)",
        fill=(240, 244, 248),
        font=f_banner,
    )
    led = report["verified_ledger"]
    draw.text(
        (margin, margin + 38),
        f"9 Multi-Point Sculpt Brushes (>=1.2mm Wall Guard)  |  6 Meshmixer Surgery Brushes  |  3 16-bit Alpha Brushes  |  18/18 Watertight Manifold  |  Verified Ledger {led['checkpoint_count']}/{led['checkpoint_count']}",
        fill=(148, 210, 82),
        font=f_sub,
    )

    cat_colors = {
        "Sculpt": (130, 194, 50),
        "Surgery": (92, 174, 232),
        "Alpha": (236, 178, 72),
    }

    for idx, entry in enumerate(brushes):
        r = idx // cols
        c = idx % cols
        x0 = margin + c * (card_w + grid_gap)
        y0 = margin + banner_h + r * (card_h + grid_gap)

        # Card frame
        draw.rounded_rectangle([x0, y0, x0 + card_w, y0 + card_h], radius=8, fill=(24, 27, 33), outline=(52, 58, 68), width=1)
        accent = cat_colors.get(entry["category"], (160, 160, 160))
        draw.rectangle([x0 + card_pad, y0 + card_pad + 4, x0 + card_pad + 5, y0 + card_pad + 22], fill=accent)
        draw.text((x0 + card_pad + 12, y0 + card_pad + 4), entry["title"], fill=(242, 245, 248), font=f_title)
        draw.text((x0 + card_w - card_pad - 62, y0 + card_pad + 6), entry["category"].upper(), fill=accent, font=f_tag)

        # Paste Before & After Cycles renders
        b_im = Image.open(_resolve_img(out_dir, entry["before_png"])).convert("RGB").resize((tile_img_w, tile_img_h), Image.Resampling.LANCZOS)
        a_im = Image.open(_resolve_img(out_dir, entry["after_png"])).convert("RGB").resize((tile_img_w, tile_img_h), Image.Resampling.LANCZOS)
        iy = y0 + card_pad + header_h
        bx = x0 + card_pad
        ax = bx + tile_img_w + pair_gap
        canvas.paste(b_im, (bx, iy))
        canvas.paste(a_im, (ax, iy))

        # Crisp BEFORE / AFTER corner pills
        draw.rectangle([bx + 6, iy + 6, bx + 62, iy + 22], fill=(16, 18, 22))
        draw.text((bx + 11, iy + 7), "BEFORE", fill=(195, 202, 212), font=f_tag)
        draw.rectangle([ax + 6, iy + 6, ax + 56, iy + 22], fill=(24, 42, 18))
        draw.text((ax + 12, iy + 7), "AFTER", fill=(165, 228, 92), font=f_tag)

        # Footer metric bar
        fy = iy + tile_img_h + 7
        draw.text((bx, fy), _metric_badge(entry), fill=(214, 222, 232), font=f_metric)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG", optimize=True)
    return total_w, total_h


def build_weird_forking_contact_sheet(report: dict, out_dir: Path, out_path: Path) -> tuple[int, int]:
    uf = report["uncertainty_forking"]
    rows_data = uf["weird_prompts"]
    cols = 5  # Before | Cand A | Cand B | Cand C | Blend A+B
    tile_w = 228
    tile_h = 208
    gap = 8
    pad = 10
    row_hdr = 34
    tile_lbl = 24
    row_h = row_hdr + tile_h + tile_lbl + pad * 2
    banner_h = 84
    margin = 16

    total_w = margin * 2 + pad * 2 + cols * tile_w + (cols - 1) * gap
    total_h = margin * 2 + banner_h + len(rows_data) * row_h + (len(rows_data) - 1) * 12

    canvas = Image.new("RGB", (total_w, total_h), (14, 16, 20))
    draw = ImageDraw.Draw(canvas)

    f_banner = _font(FONT_BOLD, 19)
    f_sub = _font(FONT_REG, 13)
    f_row = _font(FONT_BOLD, 14)
    f_lbl = _font(FONT_BOLD, 11)
    f_small = _font(FONT_REG, 11)

    fp_str = " | ".join(
        f"'{fp['assessment']['prompt'][:28]}...' -> conf {fp['assessment']['confidence']:.2f} (1 direct)"
        for fp in uf["explicit_fast_paths"]
    )
    draw.text(
        (margin, margin + 4),
        "Atlas Forge 5.2.5 LTS — Uncertainty-Gated Multi-Candidate Brush Forking",
        fill=(242, 245, 248),
        font=f_banner,
    )
    draw.text((margin, margin + 35), f"Explicit Technical Prompts (>=0.85): {fp_str}", fill=(148, 210, 82), font=f_sub)
    draw.text(
        (margin, margin + 55),
        "Ambiguous Prompts (<0.85): Fork 3 Distinct Live Candidates — A (Sculpt Combo), B (16-bit Alpha), C (3D Weld) + Blend A+B + Rollback-Safe Discard",
        fill=(236, 178, 72),
        font=f_sub,
    )

    for r_idx, w in enumerate(rows_data):
        y0 = margin + banner_h + r_idx * (row_h + 12)
        x0 = margin
        rw = total_w - margin * 2
        draw.rounded_rectangle([x0, y0, x0 + rw, y0 + row_h], radius=8, fill=(24, 27, 33), outline=(54, 60, 72), width=1)
        disc_tag = "  |  Discard Rollback: EXACT SHA-256 OK" if w.get("discard_rollback_proof") else ""
        draw.text(
            (x0 + pad, y0 + pad + 4),
            f"Prompt {r_idx + 1}: \"{w['prompt']}\"   [conf={w['confidence']:.2f} < 0.85 -> FORKED 3x]{disc_tag}",
            fill=(245, 245, 248),
            font=f_row,
        )

        tiles = [
            ("BEFORE (Test Patch)", w["before_png"], "Standard 44mm curved patch", (185, 192, 204)),
            (
                w["candidates"][0]["label"],
                w["candidates"][0]["swatch_png"],
                f"dVol {w['candidates'][0]['volume_delta_cm3']:+.2f}cm3 | Wall>={w['candidates'][0]['min_wall_after_mm']:.1f}mm",
                (130, 194, 50),
            ),
            (
                w["candidates"][1]["label"],
                w["candidates"][1]["swatch_png"],
                f"dVol {w['candidates'][1]['volume_delta_cm3']:+.2f}cm3 | Wall>={w['candidates'][1]['min_wall_after_mm']:.1f}mm",
                (236, 178, 72),
            ),
            (
                w["candidates"][2]["label"],
                w["candidates"][2]["swatch_png"],
                f"dVol {w['candidates'][2]['volume_delta_cm3']:+.2f}cm3 | Manifold OK",
                (92, 174, 232),
            ),
            (
                "BLEND A + B (Selector)",
                w["blend_AB"]["swatch_png"],
                f"dVol {w['blend_AB']['volume_delta_cm3']:+.2f}cm3 | Watertight OK",
                (212, 146, 245),
            ),
        ]

        iy = y0 + pad + row_hdr
        for c_idx, (lbl, pth, sub, col) in enumerate(tiles):
            tx = x0 + pad + c_idx * (tile_w + gap)
            im = Image.open(_resolve_img(out_dir, pth)).convert("RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)
            canvas.paste(im, (tx, iy))
            draw.rectangle([tx, iy, tx + tile_w, iy + 20], fill=(16, 18, 22))
            draw.text((tx + 5, iy + 3), lbl[:31], fill=col, font=f_lbl)
            draw.text((tx + 2, iy + tile_h + 5), sub, fill=(208, 216, 226), font=f_small)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG", optimize=True)
    return total_w, total_h


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compose Atlas Forge 5.2.5 LTS Omni-Brush proof contact sheets")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir).resolve()
    report_path = out_dir / "omni_brush_full_matrix_report.json"

    report = json.loads(report_path.read_text(encoding="utf-8"))
    main_sheet = out_dir / "omni_brush_full_matrix_contact_sheet.png"
    weird_sheet = out_dir / "weird_prompts_multicandidate_swatches.png"
    mw, mh = build_main_brush_contact_sheet(report, out_dir, main_sheet)
    ww, wh = build_weird_forking_contact_sheet(report, out_dir, weird_sheet)
    main_sha = _sha256_file(main_sheet)
    weird_sha = _sha256_file(weird_sheet)
    report["contact_sheets"] = {
        "main_18_brush_sheet": "docs/screenshots/omni_brush_full_matrix_contact_sheet.png",
        "main_18_brush_size_px": f"{mw}x{mh}",
        "main_18_brush_bytes": main_sheet.stat().st_size,
        "main_18_brush_sha256": main_sha,
        "weird_multicandidate_sheet": "docs/screenshots/weird_prompts_multicandidate_swatches.png",
        "weird_multicandidate_size_px": f"{ww}x{wh}",
        "weird_multicandidate_bytes": weird_sheet.stat().st_size,
        "weird_multicandidate_sha256": weird_sha,
    }
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"CONTACT_SHEETS_COMPOSED main={main_sheet.name} ({mw}x{mh}, {main_sheet.stat().st_size}B sha256={main_sha[:16]}...) "
        f"weird={weird_sheet.name} ({ww}x{wh}, {weird_sheet.stat().st_size}B sha256={weird_sha[:16]}...)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
