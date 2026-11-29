# SPDX-License-Identifier: GPL-2.0-or-later
"""Deterministic 16-bit Sculpt Alpha synthesizer, post-processor, and library cache.

Runs cleanly in BOTH plain Python 3 (unit tests) and Blender 5.2.5 LTS bundled Python with zero
external dependencies (pure stdlib PNG 16-bit encoder/decoder + float32 heightfield processing).

Critical invariants for production sculpting quality:
  - True 16-bit grayscale PNG output (bit_depth=16, color_type=0) eliminates 8-bit stair-stepping.
  - Auto-normalized dynamic range + 3x3 Gaussian anti-stairstep filter + configurable midlevel
    (0.0 = emboss-only, 0.5 = carve+emboss).
  - Mode A ("stamp" / anchored): smooth radial raised-cosine border falloff reaching EXACT midlevel
    on all four edges so stamps blend seamlessly with zero square-box borders.
  - Mode B ("rake" / tile stroke): periodic seamless toroidal edge cross-fade so continuous strokes
    (dragon scales, chainmail, stitches, stone) tile cleanly without seams.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import struct
from typing import Any
import zlib

from .ipc_client import sha256_file


PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def encode_png_gray16(width: int, height: int, grid: list[list[float]]) -> bytes:
    """Encode a [height][width] float [0.0, 1.0] grid as a true 16-bit grayscale PNG."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        row = grid[y]
        for x in range(width):
            v = max(0.0, min(1.0, float(row[x])))
            u16 = int(round(v * 65535.0))
            raw.extend(struct.pack(">H", u16))
    ihdr = struct.pack(">IIBBBBB", width, height, 16, 0, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return PNG_SIG + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def encode_png_rgb8(width: int, height: int, grid: list[list[float]]) -> bytes:
    """Encode a [height][width] float [0.0, 1.0] grid as an 8-bit RGB PNG (for mock image generator inputs)."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        row = grid[y]
        for x in range(width):
            u8 = int(round(max(0.0, min(1.0, float(row[x]))) * 255.0))
            raw.extend((u8, u8, u8))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return PNG_SIG + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_luminance(png_bytes: bytes) -> tuple[int, int, int, int, list[list[float]]]:
    """Decode non-interlaced 8-bit or 16-bit Gray/GA/RGB/RGBA PNG to float [0,1] luminance grid.

    Returns (width, height, bit_depth, color_type, grid).
    """
    if not png_bytes.startswith(PNG_SIG):
        raise ValueError("Not a valid PNG byte stream")
    pos = 8
    width = height = bit_depth = color_type = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        cdata = png_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", cdata)
            if interlace != 0:
                raise ValueError("Interlaced PNG is not supported")
        elif ctype == b"IDAT":
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            break

    channels_map = {0: 1, 2: 3, 4: 2, 6: 4}
    if color_type not in channels_map or bit_depth not in (8, 16):
        raise ValueError(f"Unsupported PNG format: bit_depth={bit_depth}, color_type={color_type}")
    ch = channels_map[color_type]
    bpc = bit_depth // 8
    bpp = ch * bpc
    stride = width * bpp

    decomp = zlib.decompress(b"".join(idat_parts))
    prev = bytearray(stride)
    grid: list[list[float]] = []
    idx = 0
    max_val = 65535.0 if bit_depth == 16 else 255.0

    for _y in range(height):
        ftype = decomp[idx]
        idx += 1
        row = bytearray(decomp[idx : idx + stride])
        idx += stride
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"Unsupported PNG scanline filter: {ftype}")

        lum_row: list[float] = []
        for x in range(width):
            off = x * bpp
            if bit_depth == 16:
                vals = [struct.unpack(">H", row[off + c * 2 : off + c * 2 + 2])[0] / max_val for c in range(ch)]
            else:
                vals = [row[off + c] / max_val for c in range(ch)]
            if color_type in (0, 4):
                lum = vals[0]
            else:
                lum = 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]
            lum_row.append(max(0.0, min(1.0, lum)))
        grid.append(lum_row)
        prev = row

    return width, height, bit_depth, color_type, grid


def synthesize_procedural_alpha_heightfield(
    prompt: str,
    *,
    size: int = 128,
    seed: int = 42,
) -> list[list[float]]:
    """Deterministic procedural heightfield generator for offline CPU tests & fallback previews."""
    low = prompt.lower()
    grid: list[list[float]] = []
    phase = (seed % 97) * 0.063

    for y in range(size):
        v = y / max(1, size - 1)
        row: list[float] = []
        for x in range(size):
            u = x / max(1, size - 1)
            if "scale" in low or "dragon" in low:
                # Overlapping dragon scales (staggered scalloped rows with raised bevel ridge)
                rows = 5.0
                cols = 5.0
                sy = v * rows
                ri = math.floor(sy)
                fy = sy - ri
                sx = u * cols + (0.5 if int(ri) % 2 == 1 else 0.0)
                fx = (sx - math.floor(sx)) - 0.5
                dist = math.hypot(fx * 1.45, (fy - 0.22) * 1.15)
                scale_h = max(0.0, 1.0 - dist * 1.25)
                ridge = math.exp(-((abs(fx) - 0.08) ** 2) / 0.012) * 0.22
                h = min(1.0, scale_h * 0.85 + ridge + 0.05 * math.sin((u + v + phase) * 24.0))
            elif "rune" in low or "nordic" in low or "glyph" in low:
                # Chipped carved Nordic rune strokes (deep vertical + diagonal carved grooves with raised chipped edges)
                cx = abs(u - 0.5)
                # Main stem + two chevron branches
                d_stem = cx
                d_arm1 = abs((v - 0.35) - (u - 0.5) * 0.85) if 0.5 <= u <= 0.78 else 1.0
                d_arm2 = abs((v - 0.58) + (u - 0.5) * 0.85) if 0.22 <= u <= 0.5 else 1.0
                in_y = 0.16 <= v <= 0.84
                d_min = min(d_stem, d_arm1, d_arm2) if in_y else 1.0
                chip = 0.012 * math.sin(u * 45.0 + phase) * math.cos(v * 39.0)
                if d_min < 0.045 + chip:
                    h = 0.08  # carved deep groove
                elif d_min < 0.085 + chip:
                    h = 0.88  # chipped raised rim
                else:
                    h = 0.50 + 0.04 * math.sin(u * 29.0) * math.sin(v * 31.0)
            elif "chain" in low or "mail" in low:
                # Interlocking chainmail rings
                cells = 6.0
                fx = (u * cells) % 1.0 - 0.5
                fy = (v * cells) % 1.0 - 0.5
                r1 = math.hypot(fx, fy)
                r2 = math.hypot(((u * cells + 0.5) % 1.0) - 0.5, ((v * cells + 0.5) % 1.0) - 0.5)
                ring1 = math.exp(-((r1 - 0.34) ** 2) / 0.008)
                ring2 = math.exp(-((r2 - 0.34) ** 2) / 0.008) * 0.85
                h = max(ring1, ring2)
            elif any(w in low for w in ("wax", "drip", "melted", "molten")):
                # Vertical teardrop molten wax drips + bulbous hanging beads
                cols = 5.0
                sx = u * cols
                ci = int(math.floor(sx))
                fx = (sx - ci) - 0.5
                drip_len = 0.45 + 0.38 * (0.5 + 0.5 * math.sin(ci * 2.1 + phase))
                stem = math.exp(-((fx / 0.16) ** 2)) * (1.0 if v <= drip_len else math.exp(-(((v - drip_len) / 0.08) ** 2)))
                bead = math.exp(-(((fx / 0.24) ** 2) + (((v - drip_len) / 0.11) ** 2))) * 1.15
                pool = max(0.0, 1.0 - v * 3.2) * 0.72
                h = min(1.0, max(pool, stem * 0.78, bead))
            elif any(w in low for w in ("cyber", "circuit", "hex", "mech", "tech")):
                # Interlocking beveled hexagonal cyber-armor plates + recessed circuit trenches
                gx = u * 4.5
                gy = v * 4.5
                ri = math.floor(gy)
                fx = ((gx + (0.5 if int(ri) % 2 == 1 else 0.0)) % 1.0) - 0.5
                fy = (gy % 1.0) - 0.5
                hex_d = max(abs(fx) * 1.15, abs(fx) * 0.575 + abs(fy))
                if hex_d < 0.38:
                    h = 0.88 - 0.18 * (hex_d / 0.38) ** 2
                elif hex_d < 0.45:
                    h = 0.14  # sharp recessed seam channel
                else:
                    h = 0.52
                # Geometric micro-trace bus notch across center
                if abs(fy) < 0.05 and abs(fx) < 0.30:
                    h = 0.96
            elif any(w in low for w in ("barnacle", "eldritch", "coral", "crater", "pustule")):
                # Clustered organic volcano-like barnacle craters with raised ribbed rims and recessed pores
                centers = (
                    (0.24, 0.28, 0.17),
                    (0.54, 0.24, 0.20),
                    (0.78, 0.36, 0.15),
                    (0.36, 0.60, 0.21),
                    (0.68, 0.66, 0.18),
                    (0.20, 0.76, 0.13),
                    (0.52, 0.82, 0.14),
                )
                h = 0.12
                for cx, cy, cr in centers:
                    dx = ((u - cx + 0.5) % 1.0) - 0.5
                    dy = ((v - cy + 0.5) % 1.0) - 0.5
                    r = math.hypot(dx, dy) / cr
                    if r < 1.25:
                        ang = math.atan2(dy, dx)
                        rib = 1.0 + 0.14 * math.cos(ang * 7.0 + phase)
                        volcano = math.exp(-((r - 0.62) ** 2) / 0.09) * rib
                        pore_cut = -0.35 * math.exp(-(r ** 2) / 0.08)
                        h = max(h, min(1.0, 0.18 + 0.82 * volcano + pore_cut))
            elif any(w in low for w in ("cape", "beat up", "slash", "gash", "tatter")):
                # Deep diagonal blade slashes with raised bruised edges + cloth fray ripples
                d1 = abs((v - 0.28) - (u - 0.35) * 0.75)
                d2 = abs((v - 0.58) - (u - 0.55) * 0.65)
                d3 = abs((v - 0.72) + (u - 0.45) * 0.55)
                d_min = min(d1, d2, d3)
                fray = 0.08 * math.sin((u * 18.0 + v * 6.0 + phase) * math.pi)
                if d_min < 0.042:
                    h = 0.06  # deep cut gash
                elif d_min < 0.095:
                    h = 0.90  # raised folded cloth rim
                else:
                    h = 0.48 + fray
            elif any(w in low for w in ("squish", "crispy", "armor", "chisel", "plate")):
                # Crisp beveled diamond armor plates with sharp recessed seam lines
                du = ((u * 4.0) % 1.0) - 0.5
                dv = ((v * 4.0) % 1.0) - 0.5
                diamond = abs(du) + abs(dv)
                if diamond < 0.36:
                    h = 0.92 - 0.25 * (diamond / 0.36)
                elif diamond < 0.44:
                    h = 0.12
                else:
                    h = 0.68 - 0.18 * abs(diamond - 0.58)
            else:
                # Torn leather / organic cracked grain
                n1 = 0.5 + 0.5 * math.sin((u * 9.0 + phase) * math.pi) * math.cos((v * 7.0 - phase) * math.pi)
                crack = abs(math.sin((u * 5.0 + v * 3.0 + 0.2 * math.sin(v * 12.0)) * math.pi))
                h = max(0.0, min(1.0, 0.35 + 0.45 * n1 - (0.35 if crack < 0.12 else 0.0)))
            row.append(max(0.0, min(1.0, h)))
        grid.append(row)
    return grid


def _gaussian_blur_3x3(grid: list[list[float]], *, periodic: bool = False) -> list[list[float]]:
    h = len(grid)
    w = len(grid[0]) if h else 0
    out: list[list[float]] = []
    for y in range(h):
        ym = (y - 1) % h if periodic else max(0, y - 1)
        yp = (y + 1) % h if periodic else min(h - 1, y + 1)
        r_m, r_c, r_p = grid[ym], grid[y], grid[yp]
        row: list[float] = []
        for x in range(w):
            xm = (x - 1) % w if periodic else max(0, x - 1)
            xp = (x + 1) % w if periodic else min(w - 1, x + 1)
            val = (
                r_m[xm] + 2.0 * r_m[x] + r_m[xp]
                + 2.0 * r_c[xm] + 4.0 * r_c[x] + 2.0 * r_c[xp]
                + r_p[xm] + 2.0 * r_p[x] + r_p[xp]
            ) / 16.0
            row.append(val)
        out.append(row)
    return out


def _apply_seamless_tile_blend(grid: list[list[float]], band_frac: float = 0.18) -> list[list[float]]:
    """Toroidal periodic blend so opposite borders match seamlessly for continuous rake/tile strokes."""
    h = len(grid)
    w = len(grid[0]) if h else 0
    # Shift by half-period and cross-fade with raised cosine mask centered in interior
    half_x = w // 2
    half_y = h // 2
    out: list[list[float]] = [[0.0] * w for _ in range(h)]
    bx = max(2, int(w * band_frac))
    by = max(2, int(h * band_frac))

    def _edge_weight(idx: int, size: int, band: int) -> float:
        d = min(idx, size - 1 - idx)
        if d >= band:
            return 1.0
        # Exact 0.0 at idx == 0 and idx == size - 1 so opposite borders sample identical shifted interior!
        t = d / float(band)
        return 0.5 - 0.5 * math.cos(math.pi * t)

    for y in range(h):
        wy = _edge_weight(y, h, by)
        sy = (y + half_y) % max(1, h - 1)
        for x in range(w):
            wx = _edge_weight(x, w, bx)
            sx = (x + half_x) % max(1, w - 1)
            w_orig = wx * wy
            out[y][x] = w_orig * grid[y][x] + (1.0 - w_orig) * grid[sy][sx]
    return out


def _apply_radial_stamp_falloff(
    grid: list[list[float]],
    *,
    midlevel: float = 0.0,
    inner_radius: float = 0.65,
) -> list[list[float]]:
    """Mode A (stamp/anchored): smooth raised-cosine radial falloff to EXACT midlevel at r >= 1.0."""
    h = len(grid)
    w = len(grid[0]) if h else 0
    cx = (w - 1) * 0.5
    cy = (h - 1) * 0.5
    rx = max(1.0, (w - 1) * 0.5)
    ry = max(1.0, (h - 1) * 0.5)
    out: list[list[float]] = []

    for y in range(h):
        dy = (y - cy) / ry
        row: list[float] = []
        for x in range(w):
            dx = (x - cx) / rx
            r = math.hypot(dx, dy)
            if r >= 1.0 or x == 0 or y == 0 or x == w - 1 or y == h - 1:
                row.append(midlevel)
            elif r <= inner_radius:
                row.append(grid[y][x])
            else:
                t = (r - inner_radius) / max(1e-6, 1.0 - inner_radius)
                w_rad = 0.5 * (1.0 + math.cos(math.pi * t))
                row.append(midlevel + (grid[y][x] - midlevel) * w_rad)
        out.append(row)
    return out


@dataclass(frozen=True)
class ProcessedSculptAlpha:
    alpha_id: str
    prompt: str
    mode: str  # "stamp" | "rake"
    midlevel: float  # 0.0 | 0.5
    width: int
    height: int
    bit_depth: int
    png16_path: str
    png16_sha256: str
    meta_path: str
    source_sha256: str
    unique_u16_levels: int
    border_max_error: float
    seam_max_diff: float
    checkpoint_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _box_blur_separable(grid: list[list[float]], radius: int) -> list[list[float]]:
    """Fast O(W*H) separable box blur used for high-pass illumination flattening / de-lighting."""
    h = len(grid)
    w = len(grid[0]) if h else 0
    r = max(1, min(radius, max(1, min(w, h) // 3)))
    # Horizontal pass via prefix sums
    horiz: list[list[float]] = []
    for y in range(h):
        row = grid[y]
        ps = [0.0] * (w + 1)
        for x in range(w):
            ps[x + 1] = ps[x] + row[x]
        hrow = [0.0] * w
        for x in range(w):
            x0 = max(0, x - r)
            x1 = min(w - 1, x + r)
            hrow[x] = (ps[x1 + 1] - ps[x0]) / float(x1 - x0 + 1)
        horiz.append(hrow)
    # Vertical pass via prefix sums
    out: list[list[float]] = [[0.0] * w for _ in range(h)]
    for x in range(w):
        ps = [0.0] * (h + 1)
        for y in range(h):
            ps[y + 1] = ps[y] + horiz[y][x]
        for y in range(h):
            y0 = max(0, y - r)
            y1 = min(h - 1, y + r)
            out[y][x] = (ps[y1 + 1] - ps[y0]) / float(y1 - y0 + 1)
    return out


def delight_photo_highpass(
    grid: list[list[float]],
    *,
    radius_frac: float = 0.14,
    contrast_gain: float = 1.6,
) -> list[list[float]]:
    """Fast deterministic CPU de-lighting: high-pass illumination flattening + edge-preserving contrast.

    Estimates slow directional lighting / cast-shadow gradients via 2-pass wide separable blur
    (approximating a wide Gaussian low-pass field) and subtracts it so dark cast shadows never
    falsely carve pits into sculpted geometry.
    """
    h = len(grid)
    w = len(grid[0]) if h else 0
    if w < 4 or h < 4:
        return grid
    rad = max(3, int(round(min(w, h) * radius_frac)))
    low_pass = _box_blur_separable(_box_blur_separable(grid, rad), rad)
    # Subtract illumination gradient and apply gentle S-curve edge-preserving contrast around 0.5
    out: list[list[float]] = []
    for y in range(h):
        row: list[float] = []
        for x in range(w):
            hp = grid[y][x] - low_pass[y][x]
            # Soft tanh edge-preserving contrast
            shaped = 0.5 + 0.5 * math.tanh(hp * contrast_gain * 3.0)
            row.append(max(0.0, min(1.0, shaped)))
        out.append(row)
    return out


def load_image_luminance_any_format(image_path: str | Path, *, max_dim: int = 512) -> tuple[int, int, str, list[list[float]]]:
    """Load PNG/JPG/WebP image into [0,1] luminance grid (supports pure-PNG, PIL, or Blender bpy.data.images)."""
    p = Path(image_path)
    raw = p.read_bytes()
    src_sha = hashlib.sha256(raw).hexdigest()
    # Fast pure-stdlib path for PNG
    if raw.startswith(PNG_SIG):
        w, h, _bd, _ct, grid = decode_png_luminance(raw)
        return w, h, src_sha, grid

    # PIL fallback (handles JPG, WebP, BMP, TIFF in host Python)
    try:
        from PIL import Image, ImageOps  # type: ignore[import-not-found]

        im = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
        if max(im.width, im.height) > max_dim:
            im.thumbnail((max_dim, max_dim))
        w, h = im.width, im.height
        px = list(im.getdata())
        grid = []
        for y in range(h):
            row = []
            off = y * w
            for x in range(w):
                r, g, b = px[off + x]
                row.append((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0)
            grid.append(row)
        return w, h, src_sha, grid
    except ImportError:
        pass

    # Blender native image loader fallback (handles JPG, WebP, PNG, EXR inside Blender)
    import bpy

    img = bpy.data.images.load(str(p), check_existing=False)
    try:
        w, h = int(img.size[0]), int(img.size[1])
        pix = list(img.pixels)
        grid = []
        # Blender images are stored bottom-up RGBA; flip to top-down
        for y in range(h - 1, -1, -1):
            row = []
            row_off = y * w * 4
            for x in range(w):
                o = row_off + x * 4
                lum = 0.2126 * pix[o] + 0.7152 * pix[o + 1] + 0.0722 * pix[o + 2]
                row.append(max(0.0, min(1.0, float(lum))))
            grid.append(row)
        return w, h, src_sha, grid
    finally:
        bpy.data.images.remove(img)


def postprocess_sculpt_alpha(
    *,
    input_png_path: str | Path | None = None,
    raw_grid: list[list[float]] | None = None,
    prompt: str,
    alpha_library_dir: str | Path,
    mode: str = "stamp",
    midlevel: float = 0.0,
    seed: int = 42,
    smooth_passes: int = 2,
    delight_photo: bool = False,
    checkpoint_id: str | None = None,
) -> ProcessedSculptAlpha:
    """Convert raw heightmap or real photo into a normalized 16-bit grayscale sculpt alpha PNG cached in alpha_library."""
    mode_norm = "rake" if mode.lower() in ("rake", "tile", "tiled", "stroke") else "stamp"
    mid = 0.5 if abs(float(midlevel) - 0.5) < 0.25 else 0.0

    if input_png_path is not None:
        width, height, src_sha, grid = load_image_luminance_any_format(input_png_path)
    elif raw_grid is not None:
        height = len(raw_grid)
        width = len(raw_grid[0]) if height else 0
        grid = [[float(v) for v in row] for row in raw_grid]
        src_sha = hashlib.sha256(f"{prompt}:{seed}:{width}x{height}".encode("utf-8")).hexdigest()
    else:
        raise ValueError("Provide either input_png_path or raw_grid")

    # 0. Optional fast CPU photo de-lighting (high-pass illumination flattening)
    if delight_photo:
        grid = delight_photo_highpass(grid, radius_frac=0.14, contrast_gain=1.6)

    # 1. Auto-normalize dynamic range cleanly to [0.0, 1.0]
    flat = [v for row in grid for v in row]
    lo, hi = min(flat), max(flat)
    span = hi - lo
    if span > 1e-6:
        grid = [[(v - lo) / span for v in row] for row in grid]
    else:
        grid = [[mid for _ in row] for row in grid]

    # 2. Gentle 3x3 Gaussian anti-stairstep smoothing in float32 (before 16-bit quantization)
    for _ in range(max(0, int(smooth_passes))):
        grid = _gaussian_blur_3x3(grid, periodic=(mode_norm == "rake"))

    # 3. Mode-specific boundary conditioning
    if mode_norm == "stamp":
        grid = _apply_radial_stamp_falloff(grid, midlevel=mid, inner_radius=0.64)
    else:
        grid = _apply_seamless_tile_blend(grid, band_frac=0.18)

    # 4. Measure border exactness (Mode A) & tiling seam continuity (Mode B)
    border_vals = (
        grid[0]
        + grid[height - 1]
        + [grid[y][0] for y in range(height)]
        + [grid[y][width - 1] for y in range(height)]
    )
    border_max_err = max(abs(v - mid) for v in border_vals) if border_vals else 0.0
    seam_lr = max(abs(grid[y][0] - grid[y][width - 1]) for y in range(height)) if height else 0.0
    seam_tb = max(abs(grid[0][x] - grid[height - 1][x]) for x in range(width)) if width else 0.0
    seam_max_diff = max(seam_lr, seam_tb)

    # 5. Encode true 16-bit grayscale PNG atomically into alpha_library
    u16_set = {int(round(max(0.0, min(1.0, v)) * 65535.0)) for row in grid for v in row}
    png16_bytes = encode_png_gray16(width, height, grid)
    png16_sha = hashlib.sha256(png16_bytes).hexdigest()

    lib_dir = Path(alpha_library_dir).resolve()
    lib_dir.mkdir(parents=True, exist_ok=True)
    slug = "".join(c if c.isalnum() else "_" for c in prompt.lower()).strip("_")[:28] or "alpha"
    alpha_id = f"{slug}_{mode_norm}_{png16_sha[:10]}"
    png16_path = lib_dir / f"{alpha_id}_16bit.png"
    meta_path = lib_dir / f"{alpha_id}.alpha_meta.json"

    tmp_png = png16_path.with_name(f".{png16_path.name}.tmp")
    with open(tmp_png, "wb") as f:
        f.write(png16_bytes)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_png, png16_path)

    result = ProcessedSculptAlpha(
        alpha_id=alpha_id,
        prompt=prompt,
        mode=mode_norm,
        midlevel=mid,
        width=width,
        height=height,
        bit_depth=16,
        png16_path=str(png16_path),
        png16_sha256=png16_sha,
        meta_path=str(meta_path),
        source_sha256=src_sha,
        unique_u16_levels=len(u16_set),
        border_max_error=round(border_max_err, 6),
        seam_max_diff=round(seam_max_diff, 6),
        checkpoint_id=checkpoint_id,
    )
    meta_raw = json.dumps(result.to_dict(), indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
    tmp_meta = meta_path.with_name(f".{meta_path.name}.tmp")
    with open(tmp_meta, "wb") as f:
        f.write(meta_raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_meta, meta_path)
    return result


def sample_heightfield_bilinear(grid: list[list[float]], u: float, v: float, *, tile: bool = False) -> float:
    """Bilinear sample float heightfield at normalized UV in [0, 1]."""
    h = len(grid)
    w = len(grid[0]) if h else 0
    if w == 0 or h == 0:
        return 0.0
    if tile:
        u = u % 1.0
        v = v % 1.0
    else:
        if u <= 0.0 or u >= 1.0 or v <= 0.0 or v >= 1.0:
            return grid[0][0]
    fx = u * (w - 1)
    fy = v * (h - 1)
    x0 = int(math.floor(fx))
    y0 = int(math.floor(fy))
    x1 = min(w - 1, x0 + 1)
    y1 = min(h - 1, y0 + 1)
    tx = fx - x0
    ty = fy - y0
    v00 = grid[y0][x0]
    v10 = grid[y0][x1]
    v01 = grid[y1][x0]
    v11 = grid[y1][x1]
    return (v00 * (1.0 - tx) + v10 * tx) * (1.0 - ty) + (v01 * (1.0 - tx) + v11 * tx) * ty
