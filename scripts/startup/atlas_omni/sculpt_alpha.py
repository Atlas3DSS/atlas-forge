# SPDX-License-Identifier: GPL-3.0-or-later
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
import re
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


def _has_word(low: str, *words: str) -> bool:
    for w in words:
        if " " in w:
            if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", low):
                return True
        elif re.search(r"\b" + re.escape(w) + r"s?\b", low):
            return True
    return False


def _value_noise_2d(x: float, y: float, seed_int: int) -> float:
    ix = math.floor(x)
    iy = math.floor(y)
    fx = x - ix
    fy = y - iy
    sx = fx * fx * (3.0 - 2.0 * fx)
    sy = fy * fy * (3.0 - 2.0 * fy)

    def _h(a: int, b: int) -> float:
        n = (a * 374761393 + b * 668265263 + seed_int * 1442695041) & 0xFFFFFFFF
        n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
        return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0

    n00 = _h(ix, iy)
    n10 = _h(ix + 1, iy)
    n01 = _h(ix, iy + 1)
    n11 = _h(ix + 1, iy + 1)
    nx0 = n00 * (1.0 - sx) + n10 * sx
    nx1 = n01 * (1.0 - sx) + n11 * sx
    return nx0 * (1.0 - sy) + nx1 * sy


def synthesize_procedural_alpha_heightfield(
    prompt: str,
    *,
    size: int = 128,
    seed: int = 42,
) -> list[list[float]]:
    """Deterministic prompt-conditioned procedural heightfield generator for offline CPU sculpting.

    Uses word-boundary intent matching across 18 rich relief families plus a SHA-256 prompt-seeded
    parameterization so distinct prompts never collapse onto identical fallback PNGs.
    """
    raw = prompt.strip()
    low = raw.lower()
    # Deterministic per-prompt hash seed so distinct prompts produce distinct relief even inside shared families
    p_digest = hashlib.sha256(f"{low}|{seed}".encode("utf-8")).digest()
    p_int = int.from_bytes(p_digest[:4], "big")
    p_phase = (p_digest[4] / 255.0) * 6.2831853 + (seed % 97) * 0.063
    p_freq_scale = 0.85 + 0.35 * (p_digest[5] / 255.0)
    p_ang = (p_digest[6] / 255.0) * math.pi
    p_var = p_digest[7] / 255.0

    # Classify using strict word boundaries (avoids 'grayscale'->scale, 'email'->mail false positives)
    if _has_word(low, "heraldic", "shield", "crest", "escutcheon", "coat of arms"):
        kind = "heraldic"
    elif _has_word(low, "filigree", "gothic", "scroll", "ornate", "baroque", "cathedral", "arabesque"):
        kind = "filigree"
    elif _has_word(low, "honeycomb", "hexcomb", "beehive"):
        kind = "honeycomb"
    elif _has_word(low, "brick", "masonry", "cobble", "cobblestone", "stone", "ashlar"):
        kind = "masonry"
    elif _has_word(low, "bark", "wood", "tree", "timber", "plank"):
        kind = "bark"
    elif _has_word(low, "ocean", "wave", "surf", "ripple", "water"):
        kind = "wave"
    elif _has_word(low, "skull", "crossbone", "skeleton", "cranium"):
        kind = "skull"
    elif _has_word(low, "gear", "cog", "clockwork", "sprocket", "technical"):
        kind = "gear"
    elif _has_word(low, "email", "envelope", "mail icon", "logo", "badge"):
        kind = "emblem"
    elif re.search(r"\b(?:letter|monogram|glyph|character)\s+[a-z0-9]\b", low) or _has_word(low, "letter", "monogram"):
        kind = "letter"
    elif _has_word(low, "grayscale", "noise", "perlin", "static", "stipple", "pebble", "grain"):
        kind = "noise"
    elif _has_word(low, "scale", "dragon", "fish", "reptile", "serpent"):
        kind = "scale"
    elif _has_word(low, "rune", "nordic", "futhark"):
        kind = "rune"
    elif _has_word(low, "chainmail", "chain", "mail", "ringmail"):
        kind = "chainmail"
    elif _has_word(low, "wax", "drip", "dripping", "melted", "molten"):
        kind = "wax"
    elif _has_word(low, "cyber", "circuit", "hex", "mech", "tech"):
        kind = "cyber"
    elif _has_word(low, "barnacle", "eldritch", "coral", "crater", "pustule"):
        kind = "barnacle"
    elif _has_word(low, "cape", "beat up", "slash", "gash", "tatter", "gouge"):
        kind = "slash"
    elif _has_word(low, "squish", "crispy", "armor", "chisel", "plate", "diamond"):
        kind = "diamond"
    else:
        kind = "organic_seeded"

    letter_ch = "A"
    if kind == "letter":
        m_ch = re.search(r"\b(?:letter|monogram|character)\s+([a-z0-9])\b", low)
        if m_ch:
            letter_ch = m_ch.group(1).upper()

    grid: list[list[float]] = []
    for y in range(size):
        v = y / max(1, size - 1)
        row: list[float] = []
        for x in range(size):
            u = x / max(1, size - 1)
            if kind == "scale":
                # Overlapping dragon / fish scales (frequency & aspect conditioned on prompt)
                is_fish = _has_word(low, "fish")
                rows = (6.5 if is_fish else 5.0) * p_freq_scale
                cols = (6.0 if is_fish else 5.0) * p_freq_scale
                sy = v * rows
                ri = math.floor(sy)
                fy = sy - ri
                sx = u * cols + (0.5 if int(ri) % 2 == 1 else 0.0)
                fx = (sx - math.floor(sx)) - 0.5
                dist = math.hypot(fx * (1.25 if is_fish else 1.45), (fy - 0.22) * 1.15)
                scale_h = max(0.0, 1.0 - dist * 1.25)
                ridge = math.exp(-((abs(fx) - 0.08) ** 2) / 0.012) * (0.10 if is_fish else 0.24)
                h = min(1.0, scale_h * 0.85 + ridge + 0.05 * math.sin((u + v + p_phase) * 24.0))
            elif kind == "heraldic":
                # Raised heraldic heater shield escutcheon with double rim, cross/chevron, and center boss
                dx = (u - 0.5) * 2.0
                dy = (v - 0.48) * 2.0
                # Heater shield profile: straight top, curved taper to bottom point
                half_w = 0.66 if dy < 0.05 else max(0.0, 0.66 * (1.0 - ((dy - 0.05) / 0.82) ** 1.65))
                in_y = -0.68 <= dy <= 0.84
                d_edge = (half_w - abs(dx)) if in_y else -1.0
                d_top = (dy + 0.68) if in_y else -1.0
                d_in = min(d_edge, d_top)
                if d_in < 0.0:
                    h = 0.05
                elif d_in < 0.095:
                    h = 0.94  # raised beveled shield rim
                elif d_in < 0.14:
                    h = 0.22  # inner trim groove
                else:
                    # Raised heraldic cross + chevron + central diamond boss
                    cross = max(
                        math.exp(-((dx / 0.085) ** 2)),
                        math.exp(-(((dy + 0.10) / 0.085) ** 2)),
                    )
                    chev = math.exp(-(((dy - 0.22 - abs(dx) * 0.65) / 0.065) ** 2))
                    boss = math.exp(-((dx * dx + (dy + 0.10) ** 2) / 0.018))
                    h = min(1.0, 0.34 + 0.46 * max(cross, chev * 0.85) + 0.22 * boss)
            elif kind == "filigree":
                # Ornate symmetric gothic filigree: pointed arch ribs + twin C-scroll volutes + beaded spine
                ax = abs(u - 0.5)
                dy = v - 0.5
                # Pointed gothic ogive arch
                r_arch = math.hypot(ax + 0.18, (v - 0.56) * 0.92)
                arch_rib = math.exp(-(((r_arch - 0.46) / 0.042) ** 2))
                inner_arch = math.exp(-(((r_arch - 0.34) / 0.032) ** 2)) * 0.80
                # Twin upper & lower C-scroll volute spirals
                s1 = math.hypot(ax - 0.19, v - 0.34)
                ang1 = math.atan2(v - 0.34, ax - 0.19)
                spiral1 = math.exp(-((((s1 - 0.075 - 0.018 * (ang1 / math.pi)) % 0.09 - 0.045) / 0.022) ** 2)) * math.exp(-((s1 / 0.19) ** 2))
                s2 = math.hypot(ax - 0.16, v - 0.68)
                spiral2 = math.exp(-(((s2 - 0.09) / 0.028) ** 2))
                # Beaded central trefoil spine
                spine = math.exp(-((ax / 0.032) ** 2)) * (0.65 + 0.35 * math.sin(v * 34.0 + p_phase))
                h = min(1.0, 0.10 + 0.86 * max(arch_rib, inner_arch, spiral1, spiral2 * 0.9, spine))
            elif kind == "honeycomb":
                # Crisp regular hexagonal honeycomb cells (recessed cavities + sharp raised wax walls)
                sc = 5.5 * p_freq_scale
                gx = u * sc
                gy = v * sc * 1.1547
                ri = math.floor(gy)
                fx = ((gx + (0.5 if int(ri) % 2 == 1 else 0.0)) % 1.0) - 0.5
                fy = (gy % 1.0) - 0.5
                hd = max(abs(fx) * 1.15, abs(fx) * 0.575 + abs(fy))
                if hd > 0.40:
                    h = 0.95  # crisp raised honeycomb cell wall
                elif hd > 0.33:
                    h = 0.55 + 0.40 * ((hd - 0.33) / 0.07)
                else:
                    h = 0.10 + 0.12 * (hd / 0.33) ** 2
            elif kind == "masonry":
                # Running-bond chipped stone masonry courses with recessed mortar seams and chiseled faces
                rows = 5.0 * p_freq_scale
                cols = 3.0 * p_freq_scale
                sy = v * rows
                ri = int(math.floor(sy))
                fy = sy - ri
                sx = u * cols + (0.5 if ri % 2 == 1 else 0.0)
                ci = int(math.floor(sx))
                fx = sx - ci
                # Edge wobble for hand-chipped stone blocks
                wob = 0.025 * math.sin((u * 19.0 + ri * 1.7 + p_phase)) * math.cos((v * 23.0 + ci * 2.3))
                d_mortar = min(fy, 1.0 - fy, (fx) * 1.4, (1.0 - fx) * 1.4) + wob
                if d_mortar < 0.065:
                    h = 0.08  # deep mortar joint
                else:
                    bevel = min(1.0, (d_mortar - 0.065) / 0.12)
                    chisel = 0.16 * (_value_noise_2d(u * 14.0 + ci, v * 14.0 + ri, p_int) - 0.5)
                    block_tilt = 0.08 * math.sin(ci * 3.1 + ri * 2.7 + p_phase)
                    h = min(1.0, max(0.12, 0.55 + 0.34 * bevel + chisel + block_tilt))
            elif kind == "bark":
                # Longitudinal furrowed tree bark ridges + occasional knot whorl
                warp = 0.07 * math.sin(v * 9.0 + p_phase) + 0.04 * _value_noise_2d(u * 6.0, v * 4.0, p_int)
                furrow = abs(math.sin(((u + warp) * 11.0 * p_freq_scale) * math.pi))
                micro = _value_noise_2d(u * 26.0, v * 8.0, p_int ^ 0x5A5A)
                knot_d = math.hypot((u - 0.52) * 1.8, (v - 0.48) * 0.9)
                knot = 0.30 * math.exp(-((knot_d - 0.14) ** 2) / 0.004)
                h = min(1.0, max(0.05, (0.18 + 0.68 * (furrow ** 0.65)) * (0.78 + 0.32 * micro) + knot))
            elif kind == "wave":
                # Rolling multi-harmonic cresting ocean waves with sharp ridges and trough ripples
                w1 = v * 4.5 * p_freq_scale + 0.28 * math.sin(u * 6.28318 * 2.0 + p_phase)
                w2 = v * 9.0 * p_freq_scale - 0.18 * math.cos(u * 6.28318 * 3.0 - p_phase)
                crest1 = (0.5 + 0.5 * math.sin(w1 * 6.28318)) ** 2.2
                crest2 = (0.5 + 0.5 * math.sin(w2 * 6.28318)) ** 1.6
                foam = math.exp(-(((w1 % 1.0) - 0.25) ** 2) / 0.008) * 0.22
                h = min(1.0, 0.12 + 0.62 * crest1 + 0.22 * crest2 + foam)
            elif kind == "skull":
                # High-relief stylized skull with cranium dome, sunken eye sockets, nose cavity, teeth, and crossbones
                dx = (u - 0.5) * 2.0
                dy = (v - 0.44) * 2.0
                cranium = max(0.0, 1.0 - math.hypot(dx / 0.48, (dy + 0.10) / 0.46) ** 2)
                jaw = max(0.0, 1.0 - math.hypot(dx / 0.28, (dy - 0.36) / 0.26) ** 2) * (1.0 if dy > 0.05 else 0.0)
                skull_h = max(cranium, jaw * 0.85)
                # Deep eye sockets & nasal cavity
                eye_l = math.exp(-(((dx + 0.18) / 0.11) ** 2 + ((dy - 0.04) / 0.11) ** 2))
                eye_r = math.exp(-(((dx - 0.18) / 0.11) ** 2 + ((dy - 0.04) / 0.11) ** 2))
                nose = math.exp(-(((dx) / 0.065) ** 2 + ((dy - 0.20) / 0.085) ** 2))
                teeth = 0.18 * math.cos(dx * 34.0) if (abs(dx) < 0.20 and 0.34 < dy < 0.52) else 0.0
                # Crossed femurs behind
                b1 = math.exp(-((((dy - 0.08) - dx * 0.72) / 0.075) ** 2)) * (1.0 if abs(dx) < 0.78 else 0.0)
                b2 = math.exp(-((((dy - 0.08) + dx * 0.72) / 0.075) ** 2)) * (1.0 if abs(dx) < 0.78 else 0.0)
                h = max(b1 * 0.58, b2 * 0.58, max(0.0, 0.15 + 0.85 * skull_h - 0.72 * max(eye_l, eye_r) - 0.55 * nose + teeth))
            elif kind == "gear":
                # Mechanical involute toothed gear wheel with hub bore and radial spokes
                dx = (u - 0.5) * 2.0
                dy = (v - 0.5) * 2.0
                r = math.hypot(dx, dy)
                ang = math.atan2(dy, dx) + p_phase * 0.25
                teeth_n = 12
                tooth = 0.5 + 0.5 * math.tanh(3.5 * math.cos(ang * teeth_n))
                outer_r = 0.62 + 0.15 * tooth
                if r > outer_r:
                    h = 0.06
                elif r > 0.46:
                    h = 0.90  # solid toothed rim
                elif r < 0.16:
                    h = 0.08  # central axle bore
                elif r < 0.28:
                    h = 0.88  # raised central hub
                else:
                    spoke = max(0.0, math.cos(ang * 5.0) - 0.45) / 0.55
                    h = 0.22 + 0.66 * (1.0 if spoke > 0.25 else spoke * 2.5)
            elif kind == "emblem":
                # Crisp geometric envelope / emblem medallion (never falsely matched as chainmail!)
                dx = abs(u - 0.5) * 2.0
                dy = (v - 0.5) * 2.0
                in_box = dx < 0.68 and abs(dy) < 0.46
                border = in_box and (dx > 0.58 or abs(dy) > 0.36)
                flap = in_box and dy < 0.18 and abs((dy + 0.40) - dx * 0.72) < 0.075
                ring = abs(math.hypot(dx, dy) - 0.78) < 0.065
                if border or flap or ring:
                    h = 0.92
                elif in_box:
                    h = 0.36
                else:
                    h = 0.10
            elif kind == "letter":
                # Crisp high-relief capital glyph (supports 'A' cleanly + deterministic stroke layout for others)
                dx = (u - 0.5) * 2.0
                dy = (v - 0.5) * 2.0
                if letter_ch == "A":
                    left_leg = abs((dx + 0.02) + (dy + 0.62) * 0.44) < 0.11 and -0.64 <= dy <= 0.64
                    right_leg = abs((dx - 0.02) - (dy + 0.62) * 0.44) < 0.11 and -0.64 <= dy <= 0.64
                    crossbar = abs(dy - 0.14) < 0.095 and abs(dx) < 0.38
                    serif_l = abs(dy - 0.60) < 0.065 and -0.72 <= dx <= -0.34
                    serif_r = abs(dy - 0.60) < 0.065 and 0.34 <= dx <= 0.72
                    on_glyph = left_leg or right_leg or crossbar or serif_l or serif_r
                else:
                    code = ord(letter_ch)
                    ring = abs(math.hypot(dx * 1.1, dy) - 0.52) < 0.11
                    bar = abs(dx + 0.25 * math.sin(code)) < 0.10 and abs(dy) < 0.60
                    mid = abs(dy - 0.15 * math.cos(code)) < 0.09 and abs(dx) < 0.48
                    on_glyph = ring or bar or mid
                h = 0.94 if on_glyph else 0.10
            elif kind == "noise":
                # Multi-octave deterministic fBm value noise (never falsely matched as dragon scales!)
                n1 = _value_noise_2d(u * 6.0 * p_freq_scale, v * 6.0 * p_freq_scale, p_int)
                n2 = _value_noise_2d(u * 13.0 * p_freq_scale + 7.1, v * 13.0 * p_freq_scale + 3.4, p_int ^ 0x1357)
                n3 = _value_noise_2d(u * 27.0 * p_freq_scale + 2.9, v * 27.0 * p_freq_scale + 11.2, p_int ^ 0x2468)
                h = min(1.0, max(0.0, 0.54 * n1 + 0.30 * n2 + 0.16 * n3))
            elif kind == "rune":
                # Chipped carved Nordic rune strokes
                cx = abs(u - 0.5)
                d_stem = cx
                d_arm1 = abs((v - 0.35) - (u - 0.5) * 0.85) if 0.5 <= u <= 0.78 else 1.0
                d_arm2 = abs((v - 0.58) + (u - 0.5) * 0.85) if 0.22 <= u <= 0.5 else 1.0
                in_y = 0.16 <= v <= 0.84
                d_min = min(d_stem, d_arm1, d_arm2) if in_y else 1.0
                chip = 0.012 * math.sin(u * 45.0 + p_phase) * math.cos(v * 39.0)
                if d_min < 0.045 + chip:
                    h = 0.08
                elif d_min < 0.085 + chip:
                    h = 0.88
                else:
                    h = 0.50 + 0.04 * math.sin(u * 29.0 + p_phase) * math.sin(v * 31.0)
            elif kind == "chainmail":
                # Interlocking periodic chainmail rings (integer cell count prevents quadrant seams when tiled)
                cells = max(5, int(round(6.0 * p_freq_scale)))
                pu = (x / float(size)) * cells
                pv = (y / float(size)) * cells
                fx = (pu % 1.0) - 0.5
                fy = (pv % 1.0) - 0.5
                r1 = math.hypot(fx, fy)
                r2 = math.hypot(((pu + 0.5) % 1.0) - 0.5, ((pv + 0.5) % 1.0) - 0.5)
                ring1 = math.exp(-((r1 - 0.34) ** 2) / 0.008)
                ring2 = math.exp(-((r2 - 0.34) ** 2) / 0.008) * 0.85
                h = max(ring1, ring2)
            elif kind == "wax":
                # Vertical teardrop molten wax drips + bulbous hanging beads
                cols = 5.0 * p_freq_scale
                sx = u * cols
                ci = int(math.floor(sx))
                fx = (sx - ci) - 0.5
                drip_len = 0.45 + 0.38 * (0.5 + 0.5 * math.sin(ci * 2.1 + p_phase))
                stem = math.exp(-((fx / 0.16) ** 2)) * (1.0 if v <= drip_len else math.exp(-(((v - drip_len) / 0.08) ** 2)))
                bead = math.exp(-(((fx / 0.24) ** 2) + (((v - drip_len) / 0.11) ** 2))) * 1.15
                pool = max(0.0, 1.0 - v * 3.2) * 0.72
                h = min(1.0, max(pool, stem * 0.78, bead))
            elif kind == "cyber":
                # Interlocking beveled hexagonal cyber-armor plates + recessed circuit trenches
                gx = u * 4.5 * p_freq_scale
                gy = v * 4.5 * p_freq_scale
                ri = math.floor(gy)
                fx = ((gx + (0.5 if int(ri) % 2 == 1 else 0.0)) % 1.0) - 0.5
                fy = (gy % 1.0) - 0.5
                hex_d = max(abs(fx) * 1.15, abs(fx) * 0.575 + abs(fy))
                if hex_d < 0.38:
                    h = 0.88 - 0.18 * (hex_d / 0.38) ** 2
                elif hex_d < 0.45:
                    h = 0.14
                else:
                    h = 0.52
                if abs(fy) < 0.05 and abs(fx) < 0.30:
                    h = 0.96
            elif kind == "barnacle":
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
                        rib = 1.0 + 0.14 * math.cos(ang * 7.0 + p_phase)
                        volcano = math.exp(-((r - 0.62) ** 2) / 0.09) * rib
                        pore_cut = -0.35 * math.exp(-(r ** 2) / 0.08)
                        h = max(h, min(1.0, 0.18 + 0.82 * volcano + pore_cut))
            elif kind == "slash":
                # Deep diagonal blade slashes with raised bruised edges + cloth fray ripples
                d1 = abs((v - 0.28) - (u - 0.35) * 0.75)
                d2 = abs((v - 0.58) - (u - 0.55) * 0.65)
                d3 = abs((v - 0.72) + (u - 0.45) * 0.55)
                d_min = min(d1, d2, d3)
                fray = 0.08 * math.sin((u * 18.0 + v * 6.0 + p_phase) * math.pi)
                if d_min < 0.042:
                    h = 0.06
                elif d_min < 0.095:
                    h = 0.90
                else:
                    h = 0.48 + fray
            elif kind == "diamond":
                # Crisp beveled diamond armor plates with sharp recessed seam lines
                sc = 4.0 * p_freq_scale
                du = ((u * sc) % 1.0) - 0.5
                dv = ((v * sc) % 1.0) - 0.5
                diamond = abs(du) + abs(dv)
                if diamond < 0.36:
                    h = 0.92 - 0.25 * (diamond / 0.36)
                elif diamond < 0.44:
                    h = 0.12
                else:
                    h = 0.68 - 0.18 * abs(diamond - 0.58)
            else:
                # Prompt-SHA256-seeded organic cracked/veined relief (never identical for distinct prompts!)
                ca, sa = math.cos(p_ang), math.sin(p_ang)
                ru = (u - 0.5) * ca - (v - 0.5) * sa + 0.5
                rv = (u - 0.5) * sa + (v - 0.5) * ca + 0.5
                f1 = 5.0 + 6.0 * p_var
                f2 = 4.0 + 5.0 * (1.0 - p_var)
                n_val = _value_noise_2d(ru * f1, rv * f2, p_int)
                wave = 0.5 + 0.5 * math.sin((ru * f1 + p_phase) * math.pi) * math.cos((rv * f2 - p_phase) * math.pi)
                crack = abs(math.sin((ru * (4.0 + 2.0 * p_var) + rv * 3.0 + 0.22 * math.sin(rv * 11.0 + p_phase)) * math.pi))
                h = max(0.0, min(1.0, 0.28 + 0.36 * n_val + 0.26 * wave - (0.34 if crack < 0.12 else 0.0)))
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
