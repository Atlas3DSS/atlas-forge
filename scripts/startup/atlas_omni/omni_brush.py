# SPDX-License-Identifier: GPL-3.0-or-later
"""Omni-First Meshmixer / Omni-Brush Surgery Workbench inside Atlas Forge (Built on Blender).

Keeps Creative Mode zero-chrome at rest (atlas-creative-ui/v1.1 + Ctrl+F10 Power User) while
letting natural-language / voice prompts compile directly into transactional, wall-guarded BMesh
and Manifold surgery tools with live diagnostic overlays (overhangs, thin walls, trapped pockets,
center-of-mass stability) and monotonic Verified Ledger checkpoints (keep / try again / discard).
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
from typing import Any
import uuid

from .geometry_audit import audit_bmesh_object, repair_bmesh_object, score_geometry_audit
from .ipc_client import AtlasIngineClient, sha256_file
from .sculpt_alpha import (
    ProcessedSculptAlpha,
    decode_png_luminance,
    delight_photo_highpass,
    postprocess_sculpt_alpha,
    sample_heightfield_bilinear,
    synthesize_procedural_alpha_heightfield,
)
from .trellis_slot import AtlasTrellisSlot, BlenderMeshAdapter, TrellisBuildPlan
from .verified_ledger import AtlasVerifiedLedger


# ---------------------------------------------------------------------------
# 1. Omni-Brush Compiler (natural-language / voice -> structured brush program)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OmniBrushProgram:
    """Compiled tactile brush / surgery specification from an Omni prompt."""

    brush_kind: str  # sculpt|clay|crease|pinch|smooth|inflate|flatten|scrape|grab|mask_thicken|sculpt_alpha|hollow_drain|keyed_cut_peg|scar_heal|inspector_repair|kitbash_stamp|masked_trellis_weld|diagnostic_overlay
    raw_prompt: str
    radius_mm: float = 6.0
    strength: float = 0.55
    falloff: str = "SMOOTH"  # SMOOTH | SPHERE | SHARP | CONSTANT
    symmetry: tuple[str, ...] = ()
    min_wall_floor_mm: float = 1.2  # Hard physical floor guard: strokes refuse to thin below this
    # Surgery-specific parameters
    wall_mm: float = 2.0
    drain_hole_diameter_mm: float = 3.0
    cut_plane_z_mm: float | None = None
    cut_normal: tuple[float, float, float] = (0.0, 0.0, 1.0)
    peg_diameter_mm: float = 6.0
    peg_height_mm: float = 5.0
    clearance_mm: float = 0.22  # Resin tolerance clearance (0.20-0.25 mm) for DragonFruit
    stamp_primitive: str = "boss_rivet"
    trellis_prompt: str = ""
    overlay_modes: tuple[str, ...] = ()
    # Synthesized / Photo-to-Sculpt-Alpha fields
    alpha_prompt: str = ""
    alpha_photo_path: str = ""
    alpha_photo_requested: bool = False
    alpha_mode: str = "stamp"  # "stamp" (Mode A radial 0 border) | "rake" (Mode B seamless tile)
    alpha_midlevel: float = 0.0  # 0.0 (emboss-only) | 0.5 (carve+emboss)
    alpha_mapping: str = "ANCHORED"  # ANCHORED | VIEW_PLANE | TILED | RAKE

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["symmetry"] = list(self.symmetry)
        d["cut_normal"] = list(self.cut_normal)
        d["overlay_modes"] = list(self.overlay_modes)
        return d


def _extract_mm(text: str, patterns: tuple[str, ...], default: float) -> float:
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            try:
                return float(m.group(1))
            except (ValueError, IndexError):
                pass
    return default


def _extract_photo_path(raw: str, low: str) -> tuple[str, bool]:
    """Extract photo path for /alpha from photo ..., supporting quotes, spaces, relative, and bare filenames.

    Returns (photo_path, photo_requested). When photo_requested is True, callers MUST fail closed if
    photo_path is missing or unreadable (never silently fall back to procedural synthesis).
    """
    explicit_req = bool(re.search(r"\b(?:from|using|with)\s+(?:this\s+)?(?:photo|image)\b", low))

    # 1. Quoted path after photo/image keyword (handles spaces, relative paths, bare filenames)
    m_q = re.search(r"""(?:(?:from|using|with)\s+(?:this\s+)?(?:photo|image)|photo)\s+(['"])(.+?)\1""", raw, re.IGNORECASE)
    if m_q:
        return m_q.group(2).strip(), True

    # 2. Unquoted path after photo/image keyword ending in a recognized image extension (supports spaces & relative paths)
    m_u = re.search(
        r"""(?:(?:from|using|with)\s+(?:this\s+)?(?:photo|image)|photo)\s+(.+?\.(?:png|jpe?g|webp|bmp|tiff?|exr))(?=\s|$)""",
        raw,
        re.IGNORECASE,
    )
    if m_u:
        return m_u.group(1).strip().strip("'\""), True

    # 3. Explicit 'from photo ...' without recognized extension -> capture token(s) up to option keyword so caller fails closed
    if explicit_req:
        m_any = re.search(
            r"""\b(?:from|using|with)\s+(?:this\s+)?(?:photo|image)\s+(.+?)(?=\s+(?:radius|size|strength|intensity|min(?:imum)?\s*wall|wall\s*(?:floor|guard|>=?)|>=|midlevel|stamp|rake)\b|$)""",
            raw,
            re.IGNORECASE,
        )
        tok = m_any.group(1).strip().strip("'\"") if m_any else ""
        return tok, True

    # 4. Quoted or unquoted image file path anywhere in the prompt (without 'from photo')
    m_q2 = re.search(r"""(['"])([^'"]+\.(?:png|jpe?g|webp|bmp|tiff?|exr))\1""", raw, re.IGNORECASE)
    if m_q2:
        return m_q2.group(2).strip(), True
    m_bare = re.search(r"""(?:^|\s)((?:[/~.]|[A-Za-z0-9_-]+/)?[^\s'"]+\.(?:png|jpe?g|webp|bmp|tiff?|exr))(?=\s|$)""", raw, re.IGNORECASE)
    if m_bare:
        return m_bare.group(1).strip(), True

    return "", False


def _classify_sculpt_brush_kind(low: str) -> str:
    """Classify strictly among tactile sculpt brush kinds (never surgery/alpha/trellis/diag)."""
    if ("mask" in low and any(w in low for w in ("thicken", "extrud", "extract", "plate", "shell", "armor", "raise"))) or "mask_thicken" in low:
        return "mask_thicken"
    if any(w in low for w in ("grab", "drag", "pull", "snake hook")):
        return "grab"
    if "pinch" in low or "sharpen ridge" in low or "tighten edge" in low:
        return "pinch"
    if "scrape" in low or "shave" in low or "plane down" in low:
        return "scrape"
    if "flatten" in low or "level" in low:
        return "flatten"
    if "crease" in low or "groove" in low or "wrinkle" in low or "carve line" in low or "carve" in low:
        return "crease"
    if "inflate" in low or "plump" in low or "puff" in low or "bulge" in low:
        return "inflate"
    if "smooth" in low or "relax" in low or "blend" in low:
        return "smooth"
    if any(w in low for w in ("clay", "draw", "build", "add strips", "sculpt up")):
        return "clay"
    return "sculpt"


HARD_MIN_WALL_FLOOR_MM = 1.2


def compile_omni_brush_prompt(prompt: str, *, default_min_wall_mm: float = HARD_MIN_WALL_FLOOR_MM) -> OmniBrushProgram:
    """Compile natural-language / voice / slash prompt into a validated OmniBrushProgram.

    Explicit leading slash commands (/diag, /trellis, /heal, /cut, /hollow, /inspect, /stamp, /alpha)
    always take precedence over generic keyword substring matching, and min_wall_floor_mm is hard-clamped
    >= HARD_MIN_WALL_FLOOR_MM (1.2 mm) so prompts can never weaken the physical wall floor.
    """
    raw = prompt.strip()
    low = raw.lower()

    base_floor = max(HARD_MIN_WALL_FLOOR_MM, float(default_min_wall_mm))
    min_wall = max(
        HARD_MIN_WALL_FLOOR_MM,
        _extract_mm(
            low,
            (
                r"(?:min(?:imum)?\s*wall|wall\s*(?:floor|guard|>=?)|at\s*least|keep\s*walls?\s*(?:above|>=?))\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm",
                r">=\s*([0-9]+(?:\.[0-9]+)?)\s*mm",
            ),
            base_floor,
        ),
    )
    radius_mm = _extract_mm(
        low,
        (r"(?:radius|size|brush)\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm",),
        6.0,
    )
    strength = 0.55
    m_str = re.search(r"(?:strength|intensity)\s*([0-9]+(?:\.[0-9]+)?)\s*(%?)", low)
    if m_str:
        val = float(m_str.group(1))
        strength = max(0.05, min(1.0, val / 100.0 if (m_str.group(2) == "%" or val > 1.0) else val))
    elif any(w in low for w in ("gentle", "soft", "subtle", "light")):
        strength = 0.25
    elif any(w in low for w in ("strong", "deep", "heavy", "hard")):
        strength = 0.85

    falloff = "SMOOTH"
    if "sharp" in low or "pinch" in low or "crease" in low:
        falloff = "SHARP"
    elif re.search(r"\b(?:constant|flat\s+falloff)\b", low):
        falloff = "CONSTANT"
    elif "sphere" in low or "round" in low:
        falloff = "SPHERE"

    sym: list[str] = []
    if any(w in low for w in ("mirror", "symmetr", "x-sym", "bilateral")):
        sym.append("X")
    if "y-sym" in low:
        sym.append("Y")

    # Explicit leading slash-command dispatch FIRST (never let substring keywords hijack an explicit command!)
    m_slash = re.match(r"^(/[a-z0-9_-]+)(?:\s+(.*))?$", low)
    slash_cmd = m_slash.group(1) if m_slash else ""
    if slash_cmd == "/diag":
        modes: list[str] = []
        if "overhang" in low:
            modes.append("overhangs")
        if "thin" in low or "wall" in low or "shell" in low:
            modes.append("thin_walls")
        if "pocket" in low or "trap" in low or "cavity" in low or "drain" in low:
            modes.append("trapped_pockets")
        if "mass" in low or "com" in low or "stabil" in low or "balance" in low:
            modes.append("center_of_mass")
        if not modes:
            modes = ["overhangs", "thin_walls", "trapped_pockets", "center_of_mass"]
        return OmniBrushProgram(
            brush_kind="diagnostic_overlay",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            overlay_modes=tuple(modes),
        )
    if slash_cmd == "/trellis":
        return OmniBrushProgram(
            brush_kind="masked_trellis_weld",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            trellis_prompt=raw[len("/trellis"):].strip() or raw,
        )
    if slash_cmd == "/heal":
        return OmniBrushProgram(
            brush_kind="scar_heal",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
        )
    if slash_cmd == "/inspect":
        return OmniBrushProgram(
            brush_kind="inspector_repair",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
        )
    if slash_cmd == "/cut":
        cut_z = _extract_mm(low, (r"(?:z\s*=\s*|at\s*z\s*|height\s*)([0-9]+(?:\.[0-9]+)?)\s*mm",), -1.0)
        clearance = _extract_mm(low, (r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*(?:clearance|tolerance|gap)", r"(?:clearance|tolerance)\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm"), 0.22)
        peg_d = _extract_mm(low, (r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*peg", r"peg\s*(?:diameter\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm"), 6.0)
        return OmniBrushProgram(
            brush_kind="keyed_cut_peg",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            cut_plane_z_mm=(cut_z if cut_z >= 0.0 else None),
            peg_diameter_mm=max(2.0, peg_d),
            clearance_mm=max(0.10, min(0.60, clearance)),
        )
    if slash_cmd == "/hollow":
        wall_mm = _extract_mm(low, (r"(?:hollow(?:\s*to)?|wall(?:\s*thickness)?)\s*(?:of\s*|to\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm", r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*(?:wall|shell|hollow)"), max(2.0, min_wall))
        drain_mm = _extract_mm(low, (r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*drain", r"drain(?:\s*holes?)?\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm"), 3.0)
        return OmniBrushProgram(
            brush_kind="hollow_drain",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            wall_mm=max(wall_mm, min_wall),
            drain_hole_diameter_mm=max(1.5, drain_mm),
        )
    if slash_cmd == "/stamp":
        part = "spike_stud" if ("spike" in low or "horn" in low) else ("lug_bracket" if ("bracket" in low or "lug" in low) else "boss_rivet")
        return OmniBrushProgram(
            brush_kind="kitbash_stamp",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            stamp_primitive=part,
        )
    if slash_cmd == "/brush":
        body_low = raw[len("/brush"):].strip().lower()
        return OmniBrushProgram(
            brush_kind=_classify_sculpt_brush_kind(body_low),
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
        )
    if slash_cmd == "/alpha":
        photo_path, photo_requested = _extract_photo_path(raw, low)
        if re.match(r"^/alpha\s+rake\b", low):
            alpha_mode = "rake"
        elif re.match(r"^/alpha\s+stamp\b", low) or photo_requested:
            alpha_mode = "stamp"
        else:
            alpha_mode = "rake" if any(w in low for w in ("rake", "tile", "chainmail", "scale", "stitch", "stroke", "seamless")) else "stamp"
            if "stamp" in low or "anchored" in low or "rune" in low:
                alpha_mode = "stamp"
        midlevel = 0.5 if any(w in low for w in ("carve", "rune", "chipped", "engrave", "crack", "torn", "gouge", "midlevel 0.5")) else 0.0
        mapping = "TILED" if alpha_mode == "rake" else "ANCHORED"
        return OmniBrushProgram(
            brush_kind="sculpt_alpha",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            alpha_prompt=raw[len("/alpha"):].strip() or raw,
            alpha_photo_path=photo_path,
            alpha_photo_requested=photo_requested,
            alpha_mode=alpha_mode,
            alpha_midlevel=midlevel,
            alpha_mapping=mapping,
        )

    # Synthesized / photo-to-sculpt-alpha intent ("make my brush an alpha of ...", "alpha from photo ...")
    if any(w in low for w in ("alpha", "heightmap", "dragon scale", "nordic rune", "chainmail", "torn leather", "from photo", "this photo")):
        photo_path, photo_requested = _extract_photo_path(raw, low)
        alpha_mode = "rake" if any(w in low for w in ("rake", "tile", "chainmail", "scale", "stitch", "stroke", "seamless")) else "stamp"
        if "stamp" in low or "anchored" in low or "rune" in low or photo_requested:
            alpha_mode = "stamp"
        midlevel = 0.5 if any(w in low for w in ("carve", "rune", "chipped", "engrave", "crack", "torn", "gouge", "midlevel 0.5")) else 0.0
        mapping = "TILED" if alpha_mode == "rake" else "ANCHORED"
        return OmniBrushProgram(
            brush_kind="sculpt_alpha",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            alpha_prompt=raw,
            alpha_photo_path=photo_path,
            alpha_photo_requested=photo_requested,
            alpha_mode=alpha_mode,
            alpha_midlevel=midlevel,
            alpha_mapping=mapping,
        )

    # Check Mask+Thicken BEFORE hollow/shell so "mask and thicken armor shell" never collides with hollow_drain
    if ("mask" in low and any(w in low for w in ("thicken", "extrud", "extract", "plate", "shell", "armor", "raise"))) or "mask_thicken" in low:
        return OmniBrushProgram(
            brush_kind="mask_thicken",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
        )

    # Classify surgery & diagnostic brush intents first
    if any(w in low for w in ("hollow", "drain", "shell")):
        wall_mm = _extract_mm(
            low,
            (
                r"(?:hollow(?:\s*to)?|wall(?:\s*thickness)?)\s*(?:of\s*|to\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm",
                r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*(?:wall|shell|hollow)",
            ),
            max(2.0, min_wall),
        )
        drain_mm = _extract_mm(
            low,
            (
                r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*drain",
                r"drain(?:\s*holes?)?\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm",
            ),
            3.0,
        )
        return OmniBrushProgram(
            brush_kind="hollow_drain",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            wall_mm=max(wall_mm, min_wall),
            drain_hole_diameter_mm=max(1.5, drain_mm),
        )

    if any(w in low for w in ("keyed cut", "plane cut", "split", "peg", "socket", "key cut", "/cut")):
        cut_z = _extract_mm(low, (r"(?:z\s*=\s*|at\s*z\s*|height\s*)([0-9]+(?:\.[0-9]+)?)\s*mm",), -1.0)
        clearance = _extract_mm(
            low,
            (
                r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*(?:clearance|tolerance|gap)",
                r"(?:clearance|tolerance)\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm",
            ),
            0.22,
        )
        peg_d = _extract_mm(low, (r"([0-9]+(?:\.[0-9]+)?)\s*mm\s*peg", r"peg\s*(?:diameter\s*)?([0-9]+(?:\.[0-9]+)?)\s*mm"), 6.0)
        return OmniBrushProgram(
            brush_kind="keyed_cut_peg",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            cut_plane_z_mm=(cut_z if cut_z >= 0.0 else None),
            peg_diameter_mm=max(2.0, peg_d),
            clearance_mm=max(0.10, min(0.60, clearance)),
        )

    if any(w in low for w in ("scar", "pit", "heal", "pockmark", "support mark")):
        return OmniBrushProgram(
            brush_kind="scar_heal",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
        )

    if any(w in low for w in ("inspector", "auto-repair", "auto repair", "fix island", "fix mesh", "repair tear", "/inspect")):
        return OmniBrushProgram(
            brush_kind="inspector_repair",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
        )

    if any(w in low for w in ("kitbash", "stamp", "rivet", "weld part", "boss")):
        part = "boss_rivet"
        if "spike" in low or "horn" in low:
            part = "spike_stud"
        elif "bracket" in low or "lug" in low:
            part = "lug_bracket"
        return OmniBrushProgram(
            brush_kind="kitbash_stamp",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            stamp_primitive=part,
        )

    if any(w in low for w in ("trellis", "masked regen", "regenerate region", "grow detail")):
        return OmniBrushProgram(
            brush_kind="masked_trellis_weld",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            trellis_prompt=raw,
        )

    if any(w in low for w in ("overlay", "overhang", "thin wall", "trapped pocket", "center of mass", "com ", "stability", "diagnostic", "/diag")):
        modes: list[str] = []
        if "overhang" in low:
            modes.append("overhangs")
        if "thin" in low or "wall" in low:
            modes.append("thin_walls")
        if "pocket" in low or "trap" in low or "cavity" in low:
            modes.append("trapped_pockets")
        if "mass" in low or "com" in low or "stabil" in low or "balance" in low:
            modes.append("center_of_mass")
        if not modes:
            modes = ["overhangs", "thin_walls", "trapped_pockets", "center_of_mass"]
        return OmniBrushProgram(
            brush_kind="diagnostic_overlay",
            raw_prompt=raw,
            radius_mm=radius_mm,
            strength=strength,
            falloff=falloff,
            symmetry=tuple(sym),
            min_wall_floor_mm=min_wall,
            overlay_modes=tuple(modes),
        )

    # Sculpt brush family (order checks multi-word / specific intents before generic keywords)
    kind = "sculpt"
    if ("mask" in low and any(w in low for w in ("thicken", "extrud", "extract", "plate", "shell", "armor", "raise"))) or "mask_thicken" in low:
        kind = "mask_thicken"
    elif any(w in low for w in ("grab", "drag", "pull", "snake hook")):
        kind = "grab"
    elif "pinch" in low or "sharpen ridge" in low or "tighten edge" in low:
        kind = "pinch"
    elif "scrape" in low or "shave" in low or "plane down" in low:
        kind = "scrape"
    elif "flatten" in low or "level" in low:
        kind = "flatten"
    elif "crease" in low or "groove" in low or "wrinkle" in low or "carve line" in low:
        kind = "crease"
    elif "inflate" in low or "plump" in low or "puff" in low or "bulge" in low:
        kind = "inflate"
    elif "smooth" in low or "relax" in low or "blend" in low:
        kind = "smooth"
    elif any(w in low for w in ("clay", "draw", "build", "add strips", "sculpt up")):
        kind = "clay"
    return OmniBrushProgram(
        brush_kind=kind,
        raw_prompt=raw,
        radius_mm=radius_mm,
        strength=strength,
        falloff=falloff,
        symmetry=tuple(sym),
        min_wall_floor_mm=min_wall,
    )


# ---------------------------------------------------------------------------
# Transactional snapshot + Verified Ledger helper
# ---------------------------------------------------------------------------

@dataclass
class SurgeryResult:
    ok: bool
    brush_kind: str
    accepted: bool
    rolled_back: bool
    checkpoint_id: str | None
    proposal_state: str  # "proposing" | "rolled_back"
    before_audit: dict[str, Any]
    after_audit: dict[str, Any]
    metrics: dict[str, Any] = field(default_factory=dict)
    created_objects: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ensure_object_uuid(obj: Any) -> str:
    """Ensure a stable per-object UUID custom property so ledger checkpoints never overwrite another object."""
    uid = str(obj.get("atlas_object_uuid") or "").strip() if hasattr(obj, "get") else ""
    if not uid:
        uid = str(uuid.uuid4())
        try:
            obj["atlas_object_uuid"] = uid
        except Exception:
            pass
    return uid


def _exact_mesh_coords_sha256(verts: list[tuple[float, float, float]] | list[list[float]], faces: list[tuple[int, ...]] | list[list[int]]) -> str:
    """Exact full-precision IEEE-754 vertex+face SHA-256 (detects sub-0.01 mm snapshot tampering)."""
    h = hashlib.sha256()
    h.update(struct.pack("<II", len(verts), len(faces)))
    for v in verts:
        h.update(struct.pack("<3d", float(v[0]), float(v[1]), float(v[2])))
    for f in faces:
        h.update(struct.pack("<I", len(f)))
        for idx in f:
            h.update(struct.pack("<I", int(idx)))
    return h.hexdigest()


def _clone_mesh_backup(obj: Any) -> dict[str, Any]:
    """Losslessly clone full Blender Mesh datablock + object vertex groups + world matrix for atomic rollback.

    Preserves 100% of sharp edges, UV seams, custom split normals, color attributes, shape keys,
    UV layers, materials, smooth flags, vertex groups, and world transform.
    """
    mesh = obj.data
    vg_names = [g.name for g in getattr(obj, "vertex_groups", [])]
    vg_weights: list[list[tuple[int, float]]] = []
    if vg_names:
        for v in mesh.vertices:
            vg_weights.append([(int(ge.group), float(ge.weight)) for ge in v.groups])
    return {
        "mesh": mesh.copy(),
        "mesh_name": mesh.name,
        "matrix_world": obj.matrix_world.copy() if hasattr(obj, "matrix_world") else None,
        "vertex_groups": vg_names,
        "vertex_group_weights": vg_weights,
        "active_shape_key_index": int(getattr(obj, "active_shape_key_index", 0)),
    }


def _restore_vertex_groups(obj: Any, vg_names: list[str], vg_weights: list[Any]) -> None:
    if not hasattr(obj, "vertex_groups"):
        return
    obj.vertex_groups.clear()
    groups = [obj.vertex_groups.new(name=str(gname)) for gname in vg_names]
    if groups and len(vg_weights) == len(obj.data.vertices):
        for v_idx, entries in enumerate(vg_weights):
            for g_idx, w in entries:
                gi = int(g_idx)
                if 0 <= gi < len(groups):
                    groups[gi].add([v_idx], float(w), "REPLACE")


def _restore_mesh_backup(obj: Any, backup: dict[str, Any] | None) -> None:
    """Atomically swap the untouched cloned Mesh datablock, vertex groups, and matrix_world back onto obj."""
    import bpy

    if not backup:
        return
    bmesh_db = backup.get("mesh")
    if bmesh_db is not None:
        old_mesh = obj.data
        obj.data = bmesh_db
        backup["mesh"] = None
        if old_mesh is not None and old_mesh != bmesh_db and old_mesh.users == 0:
            bpy.data.meshes.remove(old_mesh)
        try:
            obj.data.name = str(backup.get("mesh_name") or obj.data.name)
        except Exception:
            pass
    if backup.get("matrix_world") is not None and hasattr(obj, "matrix_world"):
        obj.matrix_world = backup["matrix_world"].copy()
    if "vertex_groups" in backup:
        _restore_vertex_groups(obj, backup["vertex_groups"], backup.get("vertex_group_weights") or [])
    if obj.data.shape_keys is not None and "active_shape_key_index" in backup:
        try:
            obj.active_shape_key_index = int(backup["active_shape_key_index"])
        except Exception:
            pass
    obj.data.update()
    try:
        bpy.context.view_layer.update()
    except Exception:
        pass


def _discard_mesh_backup(backup: dict[str, Any] | None) -> None:
    """Release an unused backup Mesh datablock cleanly so zero orphan meshes or shape keys accumulate."""
    import bpy

    if not backup:
        return
    bmesh_db = backup.get("mesh")
    backup["mesh"] = None
    if bmesh_db is not None and getattr(bmesh_db, "users", 0) == 0:
        try:
            bpy.data.meshes.remove(bmesh_db)
        except Exception:
            pass


def _apply_vertex_coords_in_place(obj: Any, new_coords_by_idx: dict[int, Any]) -> None:
    """Mutate only moved vertex coordinates in-place on obj.data (and relative shape keys if present).

    Never calls bm.to_mesh(obj.data), so sharp edges, UV seams, custom split normals, color attributes,
    shape keys, UVs, vertex groups, materials, and smooth flags remain 100% intact.
    """
    from mathutils import Vector

    mesh = obj.data
    verts = mesh.vertices
    sk = getattr(mesh, "shape_keys", None)
    key_blocks = list(sk.key_blocks) if (sk is not None and len(sk.key_blocks) > 0) else []
    basis = key_blocks[0] if key_blocks else None

    for idx, raw_co in new_coords_by_idx.items():
        new_co = Vector(raw_co)
        if basis is not None and idx < len(basis.data):
            delta = new_co - basis.data[idx].co
            basis.data[idx].co = new_co
            for kb in key_blocks[1:]:
                if idx < len(kb.data):
                    kb.data[idx].co = kb.data[idx].co + delta
        if idx < len(verts):
            verts[idx].co = new_co
    mesh.update()


def _write_blend_datablock_file(mesh_db: Any, dest_path: Path) -> str:
    """Persist a Blender Mesh datablock atomically to a compressed .blend sidecar and return its SHA-256."""
    import bpy

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_blend = dest_path.with_name(f".{dest_path.stem}.{os.getpid()}.tmp.blend")
    try:
        bpy.data.libraries.write(str(tmp_blend), {mesh_db}, compress=True, fake_user=False)
        os.replace(tmp_blend, dest_path)
    finally:
        if tmp_blend.exists():
            try:
                tmp_blend.unlink()
            except Exception:
                pass
    return sha256_file(dest_path)


def _load_blend_datablock_onto_obj(obj: Any, blend_path: Path, snap: dict[str, Any]) -> bool:
    """Load a full-fidelity Mesh datablock from mesh_backup.blend onto obj and rebind materials cleanly."""
    import bpy

    before_mats = set(bpy.data.materials.keys())
    with bpy.data.libraries.load(str(blend_path), link=False) as (data_from, data_to):
        if not data_from.meshes:
            return False
        data_to.meshes = [data_from.meshes[0]]
    loaded_mesh = data_to.meshes[0] if data_to.meshes else None
    if loaded_mesh is None:
        return False

    # Rebind material slots IN PLACE to existing scene materials by name (NEVER call .clear(), which zeroes polygon.material_index!)
    if "materials" in snap:
        mat_names = list(snap["materials"])
        for i, mname in enumerate(mat_names):
            target_mat = bpy.data.materials.get(mname) if mname else None
            if i < len(loaded_mesh.materials):
                loaded_mesh.materials[i] = target_mat
            else:
                loaded_mesh.materials.append(target_mat)
        while len(loaded_mesh.materials) > len(mat_names):
            loaded_mesh.materials.pop()
    mat_idx = snap.get("material_indices") or []
    if len(mat_idx) == len(loaded_mesh.polygons):
        loaded_mesh.polygons.foreach_set("material_index", mat_idx)
    # Remove any newly imported duplicate materials that are now unreferenced
    for m in list(bpy.data.materials):
        if m.name not in before_mats and m.users == 0:
            try:
                bpy.data.materials.remove(m)
            except Exception:
                pass

    old_mesh = obj.data
    orig_name = old_mesh.name if old_mesh is not None else loaded_mesh.name
    obj.data = loaded_mesh
    if old_mesh is not None and old_mesh != loaded_mesh and old_mesh.users == 0:
        bpy.data.meshes.remove(old_mesh)
    try:
        loaded_mesh.name = orig_name
    except Exception:
        pass
    if "vertex_groups" in snap:
        _restore_vertex_groups(obj, snap["vertex_groups"], snap.get("vertex_group_weights") or [])
    if obj.data.shape_keys is not None and "active_shape_key_index" in snap:
        try:
            obj.active_shape_key_index = int(snap["active_shape_key_index"])
        except Exception:
            pass
    obj.data.update()
    return True


def _reject_if_shape_keys(obj: Any, brush_kind: str, before: dict[str, Any]) -> SurgeryResult | None:
    """Fail closed cleanly before boolean/topology surgery when a mesh carries shape keys."""
    if getattr(obj.data, "shape_keys", None) is not None:
        return SurgeryResult(
            ok=False,
            brush_kind=brush_kind,
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"{brush_kind} does not support meshes with shape keys; apply or remove shape keys first (no changes made)",
        )
    return None


def _snapshot_mesh(obj: Any) -> dict[str, Any]:
    """Capture full mesh state: verts, faces, UV layers, vertex groups & weights, materials, material_index, use_smooth."""
    mesh = obj.data
    verts = [(float(v.co.x), float(v.co.y), float(v.co.z)) for v in mesh.vertices]
    faces = [tuple(int(i) for i in p.vertices) for p in mesh.polygons]
    material_indices = [int(p.material_index) for p in mesh.polygons]
    use_smooth = [bool(p.use_smooth) for p in mesh.polygons]
    materials = [m.name if m is not None else None for m in mesh.materials]

    uv_layers: list[dict[str, Any]] = []
    for uv in mesh.uv_layers:
        per_face_uv: list[list[list[float]]] = []
        for p in mesh.polygons:
            per_face_uv.append([[float(uv.data[li].uv.x), float(uv.data[li].uv.y)] for li in p.loop_indices])
        uv_layers.append({"name": uv.name, "active_render": bool(uv.active_render), "faces": per_face_uv})

    vg_names = [g.name for g in getattr(obj, "vertex_groups", [])]
    vg_weights: list[list[list[float]]] = []
    if vg_names:
        for v in mesh.vertices:
            vg_weights.append([[int(ge.group), float(ge.weight)] for ge in v.groups])

    mat_world = [list(float(c) for c in row) for row in obj.matrix_world] if hasattr(obj, "matrix_world") else None
    return {
        "object_name": str(getattr(obj, "name", "Mesh")),
        "object_uuid": _ensure_object_uuid(obj),
        "exact_coords_sha256": _exact_mesh_coords_sha256(verts, faces),
        "active_shape_key_index": int(getattr(obj, "active_shape_key_index", 0)),
        "verts": verts,
        "faces": faces,
        "materials": materials,
        "material_indices": material_indices,
        "use_smooth": use_smooth,
        "uv_layers": uv_layers,
        "vertex_groups": vg_names,
        "vertex_group_weights": vg_weights,
        "matrix_world": mat_world,
    }


def _restore_mesh(obj: Any, snap: dict[str, Any]) -> None:
    """Restore full mesh state including verts, faces, UV layers, vertex groups & weights, materials & smooth flags."""
    import bmesh
    import bpy

    bm = bmesh.new()
    bverts = [bm.verts.new(tuple(co)) for co in snap["verts"]]
    bm.verts.ensure_lookup_table()
    for f_idx in snap["faces"]:
        try:
            bm.faces.new([bverts[int(i)] for i in f_idx])
        except ValueError:
            pass
    bm.to_mesh(obj.data)
    bm.free()

    mesh = obj.data
    # Restore material slots
    if "materials" in snap:
        mesh.materials.clear()
        for mname in snap["materials"]:
            mesh.materials.append(bpy.data.materials.get(mname) if mname else None)
    # Restore per-polygon material_index & use_smooth
    mat_idx = snap.get("material_indices") or []
    smooth_flags = snap.get("use_smooth") or []
    if len(mat_idx) == len(mesh.polygons):
        mesh.polygons.foreach_set("material_index", mat_idx)
    if len(smooth_flags) == len(mesh.polygons):
        mesh.polygons.foreach_set("use_smooth", smooth_flags)

    # Restore all UV layers
    if "uv_layers" in snap:
        while len(mesh.uv_layers) > 0:
            mesh.uv_layers.remove(mesh.uv_layers[0])
        for layer_spec in snap["uv_layers"]:
            uv = mesh.uv_layers.new(name=str(layer_spec["name"]))
            uv.active_render = bool(layer_spec.get("active_render", False))
            faces_uv = layer_spec.get("faces") or []
            if len(faces_uv) == len(mesh.polygons):
                for poly, f_uvs in zip(mesh.polygons, faces_uv):
                    if len(f_uvs) == len(poly.loop_indices):
                        for li, pair in zip(poly.loop_indices, f_uvs):
                            uv.data[li].uv = (float(pair[0]), float(pair[1]))

    # Restore vertex groups & exact per-vertex weights
    if "vertex_groups" in snap and hasattr(obj, "vertex_groups"):
        obj.vertex_groups.clear()
        groups = [obj.vertex_groups.new(name=str(gname)) for gname in snap["vertex_groups"]]
        vg_w = snap.get("vertex_group_weights") or []
        if groups and len(vg_w) == len(mesh.vertices):
            for v_idx, entries in enumerate(vg_w):
                for g_idx, w in entries:
                    gi = int(g_idx)
                    if 0 <= gi < len(groups):
                        groups[gi].add([v_idx], float(w), "REPLACE")

    mesh.update()


def _apply_manifold_boolean(target_obj: Any, cutter_obj: Any, operation: str) -> None:
    """Apply exact Blender MANIFOLD boolean modifier and clean up (fail-closed on shape keys)."""
    import bpy

    if getattr(target_obj.data, "shape_keys", None) is not None:
        raise RuntimeError("Boolean surgery does not support meshes with shape keys; apply or remove shape keys first")
    mod = target_obj.modifiers.new(name=f"AtlasBool_{operation}", type="BOOLEAN")
    mod.operation = operation
    mod.object = cutter_obj
    if hasattr(mod, "solver"):
        try:
            mod.solver = "MANIFOLD"
        except TypeError:
            mod.solver = "EXACT"
    try:
        bpy.ops.object.select_all(action="DESELECT")
        target_obj.select_set(True)
        bpy.context.view_layer.objects.active = target_obj
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception:
        try:
            if mod.name in target_obj.modifiers:
                target_obj.modifiers.remove(target_obj.modifiers[mod.name])
        except Exception:
            pass
        raise


def _save_full_snapshot_to_ledger(
    ledger: AtlasVerifiedLedger,
    ckpt_id: str,
    snap: dict[str, Any],
    geometry_sha256: str,
    *,
    mesh_datablock: Any = None,
    prewritten_blend_path: Path | None = None,
    blend_sha256: str = "",
) -> None:
    ckpt = ledger.get_checkpoint(ckpt_id)
    snap_dir = (ledger.root / ckpt["snapshot_dir"]) if ckpt is not None else None
    blend_rel = ""
    if snap_dir is not None:
        dest_blend = snap_dir / "mesh_backup.blend"
        if prewritten_blend_path is not None and prewritten_blend_path.is_file():
            shutil.move(str(prewritten_blend_path), str(dest_blend))
            if not blend_sha256:
                blend_sha256 = sha256_file(dest_blend)
            blend_rel = "mesh_backup.blend"
        elif mesh_datablock is not None:
            blend_sha256 = _write_blend_datablock_file(mesh_datablock, dest_blend)
            blend_rel = "mesh_backup.blend"

    extra = {
        k: snap[k]
        for k in (
            "object_uuid",
            "exact_coords_sha256",
            "active_shape_key_index",
            "materials",
            "material_indices",
            "use_smooth",
            "uv_layers",
            "vertex_groups",
            "vertex_group_weights",
        )
        if k in snap
    }
    if blend_rel:
        extra["blend_datablock_file"] = blend_rel
        extra["blend_datablock_sha256"] = blend_sha256
    ledger.save_mesh_snapshot(
        ckpt_id,
        object_name=str(snap.get("object_name") or "Mesh"),
        verts=snap["verts"],
        faces=snap["faces"],
        matrix_world=snap.get("matrix_world"),
        geometry_sha256=geometry_sha256,
        extra=extra,
    )


def _backoff_mesh_for_wall_floor(
    obj: Any,
    orig_co: dict[int, Any],
    target_delta: dict[int, Any],
    eff_floor_mm: float,
) -> tuple[dict[str, Any], int]:
    """Centralized wall-thickness safety backoff shared by sculpt strokes, alpha stamps, and alpha rakes.

    Updates vertex coordinates strictly IN PLACE (preserving sharp edges, seams, custom normals,
    color attributes, shape keys, UVs, groups, and materials) and checks EVERY face AND vertex.
    """
    import bmesh
    from mathutils.bvhtree import BVHTree

    after = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor_mm)
    if not orig_co:
        return after, 0

    cur_mw = after.get("min_wall_mm")
    if cur_mw is not None and float(cur_mw) >= eff_floor_mm:
        return after, 0

    per_vert_scale: dict[int, float] = {idx: 1.0 for idx in orig_co}
    clamped_set: set[int] = set()
    eps = 1e-5
    v_eps = 2e-5
    wm = obj.matrix_world

    # Phase 1: targeted relaxation of locally thin ridge/pit vertices (all faces + all vertices)
    for _step in range(10):
        cur_mw = after.get("min_wall_mm")
        if cur_mw is not None and float(cur_mw) >= eff_floor_mm:
            break
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bm.verts.index_update()
        bm.faces.ensure_lookup_table()
        bm_w = bm.copy()
        bm_w.transform(wm)
        bmesh.ops.triangulate(bm_w, faces=bm_w.faces[:])
        bm_w.verts.ensure_lookup_table()
        bm_w.verts.index_update()
        bm_w.faces.ensure_lookup_table()
        bm_w.normal_update()
        bvh = BVHTree.FromBMesh(bm_w)

        thin_v_indices: set[int] = set()
        for f in bm_w.faces:
            if f.calc_area() <= 1e-12:
                continue
            n = f.normal
            c = f.calc_center_median()
            hit_loc, hn, _hi, hit_dist = bvh.ray_cast(c - n * eps, -n)
            if hit_loc is not None and hit_dist is not None and (hn is None or hn.dot(n) < -0.25):
                w_mm = (hit_dist + eps) * 1000.0
                if w_mm < eff_floor_mm + 0.08:
                    for fv in f.verts:
                        if fv.index < len(bm.verts) and fv.index in orig_co:
                            thin_v_indices.add(fv.index)
        for v in bm_w.verts:
            vn = v.normal
            if vn.length < 0.5:
                continue
            hit_loc, hn, _hi, hit_dist = bvh.ray_cast(v.co - vn * v_eps, -vn)
            if hit_loc is not None and hit_dist is not None and (hn is None or hn.dot(vn) < -0.25):
                w_mm = (hit_dist + v_eps) * 1000.0
                if w_mm < eff_floor_mm + 0.08 and v.index < len(bm.verts) and v.index in orig_co:
                    thin_v_indices.add(v.index)
        bm_w.free()

        if not thin_v_indices:
            bm.free()
            break

        expanded: set[int] = set(thin_v_indices)
        for vi in thin_v_indices:
            for e in bm.verts[vi].link_edges:
                ov = e.other_vert(bm.verts[vi]).index
                if ov in orig_co:
                    expanded.add(ov)
        bm.free()

        updates: dict[int, Any] = {}
        for vi in expanded:
            per_vert_scale[vi] *= 0.62 if vi in thin_v_indices else 0.80
            updates[vi] = orig_co[vi] + target_delta[vi] * per_vert_scale[vi]
            clamped_set.add(vi)

        _apply_vertex_coords_in_place(obj, updates)
        after = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor_mm)

    # Phase 2: fallback uniform monotonic scale-back if any thin region persists
    for step_idx in range(10):
        cur_mw = after.get("min_wall_mm")
        if cur_mw is not None and float(cur_mw) >= eff_floor_mm:
            break
        factor = 0.0 if step_idx == 9 else 0.65
        updates2: dict[int, Any] = {}
        for idx, oco in orig_co.items():
            per_vert_scale[idx] *= factor
            updates2[idx] = oco + target_delta[idx] * per_vert_scale[idx]
            clamped_set.add(idx)
        _apply_vertex_coords_in_place(obj, updates2)
        after = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor_mm)

    return after, len(clamped_set)


def _ckpt_belongs_to_object(ledger: AtlasVerifiedLedger, ckpt: dict[str, Any], obj_uuid: str, obj_name: str) -> bool:
    vr = ckpt.get("verification_report") or {}
    c_uid = str(vr.get("object_uuid") or "").strip()
    if c_uid:
        return bool(obj_uuid and c_uid == obj_uuid)
    snap = ledger.load_mesh_snapshot(ckpt["id"])
    if snap is not None:
        s_uid = str(snap.get("object_uuid") or "").strip()
        if s_uid:
            return bool(obj_uuid and s_uid == obj_uuid)
        return str(snap.get("object_name") or "") == obj_name
    c_name = str(vr.get("object_name") or "").strip()
    return bool(c_name and c_name == obj_name)


def _baseline_verification_state(audit: dict[str, Any]) -> str:
    mw = audit.get("min_wall_mm")
    ok = (
        bool(audit.get("manifold", False))
        and bool(audit.get("watertight", False))
        and int(audit.get("floating_island_count", 0)) == 0
        and mw is not None
        and float(mw) >= HARD_MIN_WALL_FLOOR_MM
    )
    return "verified" if ok else "unverified"


def _ensure_object_baseline_in_ledger(
    ledger: AtlasVerifiedLedger,
    *,
    obj_uuid: str,
    obj_name: str,
    before_audit: dict[str, Any],
    pre_snapshot: dict[str, Any],
    pre_mesh_datablock: Any = None,
) -> str:
    """Ensure this specific object has a snapshot-bearing baseline checkpoint and return its parent checkpoint ID."""
    head = ledger.get_head()
    if head is not None and _ckpt_belongs_to_object(ledger, head, obj_uuid, obj_name) and ledger.load_mesh_snapshot(head["id"]) is not None:
        return str(head["id"])

    existing_for_obj = [
        c for c in ledger.list_checkpoints()
        if _ckpt_belongs_to_object(ledger, c, obj_uuid, obj_name)
        and ledger.load_mesh_snapshot(c["id"]) is not None
    ]
    if existing_for_obj:
        return str(existing_for_obj[-1]["id"])

    base_sha = str(before_audit.get("geometry_sha256") or ("0" * 64))
    base_exact = str(pre_snapshot.get("exact_coords_sha256") or _exact_mesh_coords_sha256(pre_snapshot["verts"], pre_snapshot["faces"]))
    tmp_blend: Path | None = None
    blend_sha = ""
    if pre_mesh_datablock is not None:
        tmp_blend = ledger.snapshots_dir / f".base_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.blend"
        blend_sha = _write_blend_datablock_file(pre_mesh_datablock, tmp_blend)

    b_state = _baseline_verification_state(before_audit)
    b_report: dict[str, Any] = {
        "after": before_audit,
        "baseline": True,
        "object_name": obj_name,
        "object_uuid": obj_uuid,
        "exact_coords_sha256": base_exact,
    }
    if blend_sha:
        b_report["blend_datablock_sha256"] = blend_sha
    b_ckpt = ledger.append_checkpoint(
        label=f"baseline {obj_name}",
        scene_sha256=base_sha,
        source_channel="manual",
        verification=b_state,
        verification_report=b_report,
        advance_head=True,
    )
    _save_full_snapshot_to_ledger(
        ledger,
        b_ckpt["id"],
        pre_snapshot,
        base_sha,
        prewritten_blend_path=tmp_blend,
        blend_sha256=blend_sha,
    )
    return str(b_ckpt["id"])


def _commit_surgery_ledger(
    ledger: AtlasVerifiedLedger | None,
    *,
    label: str,
    before_audit: dict[str, Any],
    after_audit: dict[str, Any],
    require_manifold: bool = True,
    require_watertight: bool = True,
    min_wall_floor_mm: float = HARD_MIN_WALL_FLOOR_MM,
    obj: Any = None,
    pre_snapshot: dict[str, Any] | None = None,
    pre_backup: dict[str, Any] | None = None,
    extra_failures: list[str] | None = None,
    metrics: dict[str, Any] | None = None,
    source_channel: str = "manual",
    extra_report: dict[str, Any] | None = None,
) -> tuple[bool, str | None, str]:
    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(min_wall_floor_mm))
    failures: list[str] = list(extra_failures or [])
    if require_manifold and not after_audit.get("manifold", False):
        failures.append("failed manifold invariant")
    if require_watertight and not after_audit.get("watertight", False):
        failures.append("failed watertight invariant")
    if int(after_audit.get("floating_island_count", 0)) > 0:
        failures.append(f"floating islands detected ({after_audit.get('floating_island_count')})")
    mw = after_audit.get("min_wall_mm")
    if mw is None:
        failures.append(f"min_wall_mm unmeasured (fail-closed against floor {eff_floor:.3f}mm)")
    elif float(mw) < eff_floor:
        failures.append(f"min_wall_mm {float(mw):.4f} < floor {eff_floor:.4f}")
    ok_geom = len(failures) == 0
    reason = "verified" if ok_geom else ("rolled back: " + "; ".join(failures))
    if ledger is None:
        return ok_geom, None, reason

    obj_name = str(getattr(obj, "name", None) or (pre_snapshot or {}).get("object_name") or "Mesh")
    obj_uuid = _ensure_object_uuid(obj) if obj is not None else str((pre_snapshot or {}).get("object_uuid") or "")

    parent_ckpt_id: str | None = None
    if ok_geom and pre_snapshot is not None:
        pre_mesh_db = pre_backup.get("mesh") if pre_backup else None
        parent_ckpt_id = _ensure_object_baseline_in_ledger(
            ledger,
            obj_uuid=obj_uuid,
            obj_name=obj_name,
            before_audit=before_audit,
            pre_snapshot=pre_snapshot,
            pre_mesh_datablock=pre_mesh_db,
        )

    snap_now: dict[str, Any] | None = None
    tmp_after_blend: Path | None = None
    after_blend_sha = ""
    after_exact_sha = ""
    if ok_geom and obj is not None:
        snap_now = _snapshot_mesh(obj)
        after_exact_sha = str(snap_now["exact_coords_sha256"])
        tmp_after_blend = ledger.snapshots_dir / f".post_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp.blend"
        after_blend_sha = _write_blend_datablock_file(obj.data, tmp_after_blend)

    v_report: dict[str, Any] = {
        "before": before_audit,
        "after": after_audit,
        "metrics": metrics or {},
        "reason": reason,
        "object_name": obj_name,
        "object_uuid": obj_uuid,
        "parent_checkpoint_id": parent_ckpt_id,
    }
    if after_exact_sha:
        v_report["exact_coords_sha256"] = after_exact_sha
    if after_blend_sha:
        v_report["blend_datablock_sha256"] = after_blend_sha
    if extra_report:
        v_report.update(extra_report)

    ckpt = ledger.append_checkpoint(
        label=label,
        scene_sha256=str(after_audit.get("geometry_sha256") or ("0" * 64)),
        source_channel=source_channel,
        verification="verified" if ok_geom else "failed",
        verification_report=v_report,
        advance_head=ok_geom,
    )
    if ok_geom and snap_now is not None:
        _save_full_snapshot_to_ledger(
            ledger,
            ckpt["id"],
            snap_now,
            str(after_audit.get("geometry_sha256") or ""),
            prewritten_blend_path=tmp_after_blend,
            blend_sha256=after_blend_sha,
        )
    elif tmp_after_blend is not None and tmp_after_blend.exists():
        tmp_after_blend.unlink(missing_ok=True)
    return ok_geom, ckpt["id"], reason


def ensure_baseline_checkpoint(obj: Any, ledger: AtlasVerifiedLedger) -> dict[str, Any] | None:
    """Ensure the ledger has a full-fidelity baseline snapshot for this specific object."""
    obj_uuid = _ensure_object_uuid(obj)
    obj_name = str(getattr(obj, "name", "Mesh"))
    audit = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    snap = _snapshot_mesh(obj)
    ckpt_id = _ensure_object_baseline_in_ledger(
        ledger,
        obj_uuid=obj_uuid,
        obj_name=obj_name,
        before_audit=audit,
        pre_snapshot=snap,
        pre_mesh_datablock=obj.data,
    )
    return ledger.get_checkpoint(ckpt_id)


def restore_mesh_from_checkpoint(
    obj: Any,
    ledger: AtlasVerifiedLedger,
    checkpoint_id_or_seq: str | int | None = None,
) -> SurgeryResult:
    """Restore full-fidelity mesh state (all attributes + world matrix) from a Verified Ledger snapshot.

    Enforces object UUID ownership, snapshot checkpoint_id match, quantized + exact-float SHA-256
    integrity, and .blend datablock SHA-256 verification BEFORE touching obj (atomic rollback on error).
    """
    import bpy
    from mathutils import Matrix

    before = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    obj_uuid = str(obj.get("atlas_object_uuid") or "").strip() if hasattr(obj, "get") else ""
    obj_name = str(getattr(obj, "name", ""))
    target_ckpt: dict[str, Any] | None = None
    cut_objs_to_remove: list[str] = []

    if checkpoint_id_or_seq is None or str(checkpoint_id_or_seq).strip() == "":
        head = ledger.get_head()
        # Follow explicit parent_checkpoint_id first so /rollback 2 -> brush -> /discard lands on ckpt 2 (not abandoned ckpt 3!)
        if head is not None and _ckpt_belongs_to_object(ledger, head, obj_uuid, obj_name):
            h_vr = head.get("verification_report") or {}
            if h_vr.get("created_objects"):
                cut_objs_to_remove = [str(n) for n in h_vr["created_objects"]]
            parent_id = h_vr.get("parent_checkpoint_id")
            if parent_id:
                cand_parent = ledger.get_checkpoint(str(parent_id))
                if (
                    cand_parent is not None
                    and cand_parent.get("verification") in ("verified", "unverified")
                    and _ckpt_belongs_to_object(ledger, cand_parent, obj_uuid, obj_name)
                    and ledger.load_mesh_snapshot(cand_parent["id"]) is not None
                ):
                    target_ckpt = cand_parent
        if target_ckpt is None:
            head_seq = int(head["sequence"]) if head is not None else 999999999
            prev_list = [
                c for c in ledger.list_checkpoints()
                if c.get("verification") in ("verified", "unverified")
                and int(c["sequence"]) < head_seq
                and _ckpt_belongs_to_object(ledger, c, obj_uuid, obj_name)
                and ledger.load_mesh_snapshot(c["id"]) is not None
            ]
            if prev_list:
                target_ckpt = prev_list[-1]
    else:
        raw = str(checkpoint_id_or_seq).strip()
        if raw.isdigit():
            target_ckpt = ledger.get_checkpoint(int(raw))
        else:
            target_ckpt = ledger.get_checkpoint(raw)
            if target_ckpt is None:
                matches = [c for c in ledger.list_checkpoints() if c["id"].startswith(raw)]
                if len(matches) == 1:
                    target_ckpt = matches[0]
        head_now = ledger.get_head()
        if head_now is not None:
            h_vr = head_now.get("verification_report") or {}
            if h_vr.get("created_objects"):
                cut_objs_to_remove = [str(n) for n in h_vr["created_objects"]]

    if target_ckpt is None:
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=None,
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"No restorable checkpoint found for {checkpoint_id_or_seq!r}",
        )

    snap = ledger.load_mesh_snapshot(target_ckpt["id"])
    if snap is None:
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=target_ckpt["id"],
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"Checkpoint {target_ckpt['id']} has no stored mesh_snapshot.json.gz",
        )

    # 1. Verify snapshot belongs to THIS checkpoint ID (reject swapped snapshot files!)
    if str(snap.get("checkpoint_id") or "") != str(target_ckpt["id"]):
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=target_ckpt["id"],
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"Snapshot checkpoint_id {snap.get('checkpoint_id')!r} != ledger {target_ckpt['id']!r} (tamper/swap rejected)",
        )

    # 2. Verify object ownership by persistent object UUID (blocks renamed-object spoofing!)
    vr = target_ckpt.get("verification_report") or {}
    snap_obj_uuid = str(snap.get("object_uuid") or vr.get("object_uuid") or "").strip()
    snap_obj_name = str(snap.get("object_name") or "").strip()
    if snap_obj_uuid:
        if obj_uuid != snap_obj_uuid:
            return SurgeryResult(
                ok=False,
                brush_kind="rollback",
                accepted=False,
                rolled_back=False,
                checkpoint_id=target_ckpt["id"],
                proposal_state="failed",
                before_audit=before,
                after_audit=before,
                reason=f"Checkpoint {target_ckpt['id']} belongs to a different object (uuid mismatch; '{snap_obj_name}' vs active '{obj_name}')",
            )
    elif snap_obj_name and obj_name != snap_obj_name:
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=target_ckpt["id"],
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"Checkpoint {target_ckpt['id']} belongs to object '{snap_obj_name}', not active object '{obj_name}'",
        )

    # 3. Verify BOTH snapshot & ledger geometry_sha256 are valid 64-hex and identical (rejects emptied or edited hashes!)
    snap_sha = str(snap.get("geometry_sha256") or "").strip()
    ckpt_sha = str(target_ckpt.get("scene_sha256") or "").strip()
    if len(snap_sha) != 64 or snap_sha == ("0" * 64) or len(ckpt_sha) != 64 or ckpt_sha == ("0" * 64) or snap_sha != ckpt_sha:
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=target_ckpt["id"],
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"Checkpoint {target_ckpt['id']} snapshot geometry_sha256 mismatch or missing (fail-closed)",
        )
    expected_sha = ckpt_sha

    # 4. Verify exact full-precision coordinate SHA-256 (catches even sub-0.01 mm edits BEFORE touching obj!)
    computed_exact = _exact_mesh_coords_sha256(snap["verts"], snap["faces"])
    snap_exact = str(snap.get("exact_coords_sha256") or "").strip()
    ckpt_exact = str(vr.get("exact_coords_sha256") or "").strip()
    if (snap_exact and snap_exact != computed_exact) or (ckpt_exact and ckpt_exact != computed_exact):
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=target_ckpt["id"],
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"Checkpoint {target_ckpt['id']} snapshot vertex/face tamper detected (exact_coords_sha256 mismatch)",
        )

    # 5. Verify full-fidelity .blend datablock backup SHA-256 if present
    blend_rel = str(snap.get("blend_datablock_file") or "").strip()
    blend_path: Path | None = None
    if blend_rel:
        cand_blend = ledger.root / target_ckpt["snapshot_dir"] / blend_rel
        want_bsha = str(vr.get("blend_datablock_sha256") or snap.get("blend_datablock_sha256") or "").strip()
        if not cand_blend.is_file() or (want_bsha and sha256_file(cand_blend) != want_bsha):
            return SurgeryResult(
                ok=False,
                brush_kind="rollback",
                accepted=False,
                rolled_back=False,
                checkpoint_id=target_ckpt["id"],
                proposal_state="failed",
                before_audit=before,
                after_audit=before,
                reason=f"Checkpoint {target_ckpt['id']} mesh_backup.blend missing or SHA-256 mismatch (fail-closed)",
            )
        blend_path = cand_blend

    backup = _clone_mesh_backup(obj)
    try:
        loaded_full = False
        if blend_path is not None:
            loaded_full = _load_blend_datablock_onto_obj(obj, blend_path, snap)
        if not loaded_full:
            _restore_mesh(obj, snap)
        if snap.get("matrix_world") and hasattr(obj, "matrix_world"):
            obj.matrix_world = Matrix(snap["matrix_world"])
        bpy.context.view_layer.update()

        after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
        restored_exact = _exact_mesh_coords_sha256(
            [(float(v.co.x), float(v.co.y), float(v.co.z)) for v in obj.data.vertices],
            [tuple(int(i) for i in p.vertices) for p in obj.data.polygons],
        )
        sha_match = (after.get("geometry_sha256") == expected_sha) and (not ckpt_exact or restored_exact == ckpt_exact)
        if not sha_match:
            _restore_mesh_backup(obj, backup)
            return SurgeryResult(
                ok=False,
                brush_kind="rollback",
                accepted=False,
                rolled_back=False,
                checkpoint_id=target_ckpt["id"],
                proposal_state="failed",
                before_audit=before,
                after_audit=before,
                reason=f"Rollback verification failed: restored geometry_sha256 {after.get('geometry_sha256')} != {expected_sha}",
            )
    except Exception as exc:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="rollback",
            accepted=False,
            rolled_back=False,
            checkpoint_id=target_ckpt["id"],
            proposal_state="failed",
            before_audit=before,
            after_audit=before,
            reason=f"Rollback failed cleanly (mesh & matrix restored): {exc}",
        )

    _discard_mesh_backup(backup)
    # Remove any cut child objects created by the rolled-back head checkpoint
    for cname in cut_objs_to_remove:
        if cname != obj.name:
            co = bpy.data.objects.get(cname)
            if co is not None:
                cm = co.data if co.type == "MESH" else None
                bpy.data.objects.remove(co, do_unlink=True)
                if cm is not None and cm.users == 0:
                    bpy.data.meshes.remove(cm, do_unlink=True)

    ledger.move_head(target_ckpt["id"])
    obj["atlas_proposal_state"] = "rolled_back"
    return SurgeryResult(
        ok=True,
        brush_kind="rollback",
        accepted=True,
        rolled_back=True,
        checkpoint_id=target_ckpt["id"],
        proposal_state="rolled_back",
        before_audit=before,
        after_audit=after,
        metrics={
            "restored_checkpoint_id": target_ckpt["id"],
            "restored_sequence": target_ckpt["sequence"],
            "object_name": snap_obj_name or obj_name,
            "expected_geometry_sha256": expected_sha,
            "restored_geometry_sha256": after.get("geometry_sha256"),
            "quantized_geometry_sha256_match": True,
            "full_datablock_restored": bool(blend_path is not None),
            "restored_vertex_count": len(obj.data.vertices),
            "restored_face_count": len(obj.data.polygons),
            "restored_uv_layers": len(obj.data.uv_layers),
            "restored_vertex_groups": len(obj.vertex_groups),
            "restored_materials": len(obj.data.materials),
        },
        reason=(
            f"restored '{snap_obj_name or obj_name}' to {target_ckpt['id']} (seq {target_ckpt['sequence']})"
        ),
    )


# ---------------------------------------------------------------------------
# Hard Physical Wall-Thickness Floor Guard for Multi-Point Sculpt Strokes
# ---------------------------------------------------------------------------

def _brush_falloff_weight(dist: float, radius: float, falloff: str) -> float:
    if dist >= radius or radius <= 1e-9:
        return 0.0
    t = 1.0 - (dist / radius)
    if falloff == "SMOOTH":
        return t * t * (3.0 - 2.0 * t)
    if falloff == "SHARP":
        return t * t
    if falloff == "CONSTANT":
        return 1.0
    return math.sqrt(max(0.0, 1.0 - (dist / radius) ** 2))


def _mirror_point_for_symmetry(pt: Any, symmetry: tuple[str, ...]) -> list[Any]:
    """Return unique stroke points after applying any requested X/Y/Z bilateral symmetry."""
    from mathutils import Vector

    pts = [Vector(pt)]
    for axis in symmetry:
        ax = axis.upper()
        next_pts: list[Any] = list(pts)
        for p in pts:
            if ax == "X":
                mp = Vector((-p.x, p.y, p.z))
            elif ax == "Y":
                mp = Vector((p.x, -p.y, p.z))
            elif ax == "Z":
                mp = Vector((p.x, p.y, -p.z))
            else:
                continue
            if all((mp - ex).length > 1e-6 for ex in next_pts):
                next_pts.append(mp)
        pts = next_pts
    return pts


def _mirror_stroke_paths(stroke_pts: list[Any], symmetry: tuple[str, ...]) -> list[list[Any]]:
    """Expand a multi-point stroke polyline into 1..8 mirrored paths for X/Y/Z symmetry."""
    from mathutils import Vector

    paths: list[list[Any]] = [[Vector(p) for p in stroke_pts]]
    for axis in symmetry:
        ax = axis.upper()
        if ax not in ("X", "Y", "Z"):
            continue
        mirrored_batch: list[list[Any]] = []
        for path in paths:
            if ax == "X":
                mpath = [Vector((-p.x, p.y, p.z)) for p in path]
            elif ax == "Y":
                mpath = [Vector((p.x, -p.y, p.z)) for p in path]
            else:
                mpath = [Vector((p.x, p.y, -p.z)) for p in path]
            # Avoid duplicating a path that lies directly on the mirror plane
            if any((a - b).length > 1e-6 for a, b in zip(path, mpath)):
                mirrored_batch.append(mpath)
        paths.extend(mirrored_batch)
    return paths


def _closest_point_on_polyline(pt: Any, poly: list[Any]) -> tuple[Any, float, Any]:
    """Return (closest_point, distance, local_tangent) from pt to a polyline."""
    from mathutils import Vector

    if len(poly) == 1:
        return poly[0], (pt - poly[0]).length, Vector((1.0, 0.0, 0.0))
    best_p = poly[0]
    best_d = float("inf")
    best_tan = Vector((1.0, 0.0, 0.0))
    for i in range(len(poly) - 1):
        a, b = poly[i], poly[i + 1]
        ab = b - a
        ab_len2 = ab.length_squared
        if ab_len2 < 1e-12:
            q = a
            tan = best_tan
        else:
            t = max(0.0, min(1.0, (pt - a).dot(ab) / ab_len2))
            q = a + ab * t
            tan = ab.normalized()
        d = (pt - q).length
        if d < best_d:
            best_d = d
            best_p = q
            best_tan = tan
    return best_p, best_d, best_tan


def apply_wall_guarded_sculpt_stroke(
    obj: Any,
    *,
    center_world: tuple[float, float, float] | None = None,
    stroke_points_world: list[tuple[float, float, float]] | None = None,
    program: OmniBrushProgram,
    inward: bool = True,
    depth_mm: float = 4.0,
    drag_vector_world: tuple[float, float, float] | None = None,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Apply a multi-point, symmetry-aware sculpt stroke with real per-brush physics & >=min_wall floor guard.

    Supports all sculpt brush types compiled by compile_omni_brush_prompt:
    - clay: plane-averaged additive clay strip buildup along the stroke
    - crease: sharp inward V-groove carve + lateral pinch toward stroke centerline
    - pinch: lateral tangential pull toward stroke ridge + crisp crest lift
    - inflate: per-vertex local-normal radial expansion
    - flatten / scrape: weighted local plane projection (scrape shaves peaks only)
    - smooth: multi-pass Taubin volume-preserving tangential smoothing along the stroke
    - grab: directional drag from stroke_points[0] -> stroke_points[-1] (or drag_vector_world)
    - mask_thicken: paints a feathered mask layer along the stroke and thickens ONLY masked vertices
    - sculpt: general inward/outward normal displacement
    All inward-moving displacements enforce hard BVHTree wall-thickness clamping >= program.min_wall_floor_mm.
    """
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    if stroke_points_world:
        raw_pts = [Vector(p) for p in stroke_points_world]
    elif center_world is not None:
        raw_pts = [Vector(center_world)]
    else:
        raise ValueError("Either center_world or stroke_points_world must be provided")

    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(program.min_wall_floor_mm))
    before = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    radius_m = max(0.0005, program.radius_mm / 1000.0)
    depth_m = max(0.0001, depth_mm / 1000.0) * program.strength
    floor_m = max(0.0002, (eff_floor + 0.025) / 1000.0)
    inv_mat = obj.matrix_world.inverted()
    local_base_path = [inv_mat @ p for p in raw_pts]
    mirrored_paths = _mirror_stroke_paths(local_base_path, program.symmetry)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.normal_update()
    bvh = BVHTree.FromBMesh(bm)

    orig_co_all: dict[int, Vector] = {v.index: v.co.copy() for v in bm.verts}
    orig_normals: dict[int, Vector] = {v.index: v.normal.copy() for v in bm.verts}
    kind = program.brush_kind

    clamped = 0
    blocked = 0
    eps = 1e-5
    masked_vert_count = 0
    unmasked_max_disp_mm = 0.0
    rough_before_mm: float | None = None
    rough_after_mm: float | None = None

    def _laplacian_roughness_subset(vert_list: list[Any]) -> float:
        vals = []
        for vv in vert_list:
            nbrs = [e.other_vert(vv).co for e in vv.link_edges]
            if nbrs:
                avg = sum(nbrs, Vector((0.0, 0.0, 0.0))) / len(nbrs)
                vals.append((vv.co - avg).length)
        return (sum(vals) / len(vals)) * 1000.0 if vals else 0.0

    def _clamp_inward_component(v_orig: Vector, v_norm: Vector, delta: Vector) -> Vector:
        nonlocal clamped, blocked
        inward_mag = -delta.dot(v_norm)
        if inward_mag <= 1e-9:
            return delta
        hit_loc, _hn, _hi, hit_dist = bvh.ray_cast(v_orig - v_norm * eps, -v_norm)
        if hit_loc is None or hit_dist is None:
            return delta
        local_wall = hit_dist + eps
        max_allow = max(0.0, local_wall - floor_m)
        if inward_mag > max_allow:
            if max_allow <= 1e-6:
                blocked += 1
            else:
                clamped += 1
            tangential = delta + v_norm * inward_mag
            return tangential - v_norm * max_allow
        return delta

    def _path_front_normal(path: list[Any]) -> Vector | None:
        if not bm.verts:
            return None
        acc = Vector((0.0, 0.0, 0.0))
        for pt in path:
            cv = min(bm.verts, key=lambda vv: (vv.co - pt).length)
            if cv.normal.length > 1e-8:
                acc += cv.normal.normalized()
        return acc.normalized() if acc.length > 1e-8 else None

    if kind == "smooth":
        # Multi-pass volume-preserving Taubin smoothing along each mirrored stroke polyline
        roi_weights: dict[int, float] = {}
        for path in mirrored_paths:
            f_norm = _path_front_normal(path)
            for v in bm.verts:
                n = orig_normals[v.index]
                if n.length < 1e-8 or (f_norm is not None and n.dot(f_norm) <= 0.15):
                    continue
                _cp, d, _tan = _closest_point_on_polyline(v.co, path)
                if d < radius_m:
                    w = _brush_falloff_weight(d, radius_m, program.falloff)
                    roi_weights[v.index] = max(roi_weights.get(v.index, 0.0), w)
        roi_verts = [bm.verts[idx] for idx in roi_weights]
        rough_before_mm = _laplacian_roughness_subset(roi_verts)
        iters = max(4, int(round(10 * program.strength)))
        lam, mu = 0.45, -0.42
        for _ in range(iters):
            for factor in (lam, mu):
                step_d: dict[int, Vector] = {}
                for v in roi_verts:
                    if v.is_boundary:
                        continue
                    nbrs = [e.other_vert(v).co for e in v.link_edges]
                    if not nbrs:
                        continue
                    avg = sum(nbrs, Vector((0.0, 0.0, 0.0))) / len(nbrs)
                    step_d[v.index] = (avg - v.co) * (factor * roi_weights[v.index])
                for v in roi_verts:
                    if v.index in step_d:
                        v.co += step_d[v.index]
        # Guard any net inward movement against wall floor
        for v in roi_verts:
            net = v.co - orig_co_all[v.index]
            guarded = _clamp_inward_component(orig_co_all[v.index], orig_normals[v.index], net)
            v.co = orig_co_all[v.index] + guarded
        rough_after_mm = _laplacian_roughness_subset(roi_verts)

    elif kind == "grab":
        # Grab / Drag: pull vertices within radius of stroke start along drag vector (start -> end)
        for path in mirrored_paths:
            anchor = path[0]
            if drag_vector_world is not None:
                # Transform world drag vector into local space (respecting symmetry sign)
                dv = (inv_mat.to_3x3() @ Vector(drag_vector_world))
                if len(local_base_path) > 0 and (anchor.x * local_base_path[0].x) < -1e-9:
                    dv.x = -dv.x
            elif len(path) >= 2:
                dv = path[-1] - path[0]
            else:
                f_norm = _path_front_normal(path) or Vector((0.0, 0.0, 1.0))
                dv = f_norm * depth_m
            f_norm = _path_front_normal([anchor])
            for v in bm.verts:
                n = orig_normals[v.index]
                if n.length < 1e-8 or (f_norm is not None and n.dot(f_norm) <= -0.15):
                    continue
                d = (orig_co_all[v.index] - anchor).length
                if d >= radius_m:
                    continue
                w = _brush_falloff_weight(d, radius_m, program.falloff)
                delta = dv * (program.strength * w)
                delta = _clamp_inward_component(orig_co_all[v.index], n, delta)
                v.co += delta

    elif kind == "mask_thicken":
        # Paint feathered mask along stroke polyline into a real BMesh layer, then thicken ONLY masked verts
        mask_layer = bm.verts.layers.float.get("atlas_mask") or bm.verts.layers.float.new("atlas_mask")
        for v in bm.verts:
            v[mask_layer] = 0.0
        for path in mirrored_paths:
            f_norm = _path_front_normal(path)
            for v in bm.verts:
                n = orig_normals[v.index]
                if n.length < 1e-8 or (f_norm is not None and n.dot(f_norm) <= 0.15):
                    continue
                _cp, d, _tan = _closest_point_on_polyline(orig_co_all[v.index], path)
                if d < radius_m:
                    w = _brush_falloff_weight(d, radius_m, program.falloff)
                    if w > v[mask_layer]:
                        v[mask_layer] = w
        for v in bm.verts:
            mval = float(v[mask_layer])
            if mval > 1e-6:
                masked_vert_count += 1
                n = orig_normals[v.index]
                delta = n * (depth_m * mval)
                v.co += delta
            else:
                unmasked_max_disp_mm = max(unmasked_max_disp_mm, (v.co - orig_co_all[v.index]).length * 1000.0)

    else:
        # Per-vertex stroke-accumulated physics for clay, crease, pinch, inflate, flatten, scrape, sculpt
        accum_delta: dict[int, Vector] = {}
        for path in mirrored_paths:
            f_norm = _path_front_normal(path)
            # Precompute local area plane (center, normal) per dab for clay / flatten / scrape
            dab_planes: list[tuple[Vector, Vector]] = []
            if kind in ("clay", "flatten", "scrape"):
                for dab in path:
                    near = [
                        vv for vv in bm.verts
                        if (orig_co_all[vv.index] - dab).length <= radius_m
                        and orig_normals[vv.index].length > 1e-8
                        and (f_norm is None or orig_normals[vv.index].dot(f_norm) > 0.15)
                    ]
                    if near:
                        pc = sum((orig_co_all[vv.index] for vv in near), Vector((0.0, 0.0, 0.0))) / len(near)
                        pn = sum((orig_normals[vv.index] for vv in near), Vector((0.0, 0.0, 0.0))).normalized()
                    else:
                        pc = dab
                        pn = f_norm or Vector((0.0, 0.0, 1.0))
                    dab_planes.append((pc, pn))

            for v in bm.verts:
                v0 = orig_co_all[v.index]
                n = orig_normals[v.index]
                if n.length < 1e-8:
                    continue
                if f_norm is not None and n.dot(f_norm) <= 0.15:
                    continue
                cp, d, _tan = _closest_point_on_polyline(v0, path)
                if d >= radius_m:
                    continue
                w = _brush_falloff_weight(d, radius_m, program.falloff)
                if w <= 1e-9:
                    continue

                if kind == "clay":
                    # Plane-averaged additive clay buildup (caps height softly like Clay Strips)
                    best_i = min(range(len(path)), key=lambda idx: (v0 - path[idx]).length)
                    pc, pn = dab_planes[best_i]
                    target_plane_h = depth_m
                    cur_h = (v0 - pc).dot(pn)
                    add_h = max(0.0, target_plane_h - max(0.0, cur_h * 0.35))
                    delta = pn * (add_h * w)
                elif kind == "inflate":
                    # Expand along each vertex's OWN local normal
                    delta = n * (depth_m * w)
                elif kind == "crease":
                    # Sharp inward groove + lateral pinch toward stroke centerline
                    to_line = cp - v0
                    tang = to_line - n * to_line.dot(n)
                    pinch_vec = tang * (0.42 * program.strength * w)
                    carve_vec = -n * (depth_m * (w ** 1.35))
                    delta = pinch_vec + carve_vec
                elif kind == "pinch":
                    # Pull surface laterally toward stroke ridge + subtle crest sharpening
                    to_line = cp - v0
                    tang = to_line - n * to_line.dot(n)
                    ridge_lift = n * (depth_m * 0.35 * (w ** 1.5))
                    delta = tang * (0.58 * program.strength * w) + ridge_lift
                elif kind in ("flatten", "scrape"):
                    best_i = min(range(len(path)), key=lambda idx: (v0 - path[idx]).length)
                    pc, pn = dab_planes[best_i]
                    # Shift scrape plane slightly inward so peaks are actively planed down
                    plane_ref = pc - pn * (depth_m * 0.45 if kind == "scrape" else depth_m * 0.25)
                    signed_h = (v0 - plane_ref).dot(pn)
                    if kind == "scrape" and signed_h <= 0.0:
                        delta = Vector((0.0, 0.0, 0.0))
                    else:
                        delta = -pn * (signed_h * min(1.0, program.strength * 1.15) * w)
                else:
                    # Generic sculpt (inward carve or outward build)
                    sign = -1.0 if inward else 1.0
                    delta = n * (sign * depth_m * w)

                delta = _clamp_inward_component(v0, n, delta)
                if v.index in accum_delta:
                    accum_delta[v.index] = accum_delta[v.index] + delta
                else:
                    accum_delta[v.index] = delta

        for idx, delta in accum_delta.items():
            bm.verts[idx].co = orig_co_all[idx] + delta

    # Collect exact per-vertex displacement statistics before applying IN PLACE (preserves ALL attributes!)
    orig_co: dict[int, Vector] = {}
    target_delta: dict[int, Vector] = {}
    new_coords: dict[int, Vector] = {}
    for v in bm.verts:
        dvec = v.co - orig_co_all[v.index]
        if dvec.length > 1e-9:
            orig_co[v.index] = orig_co_all[v.index]
            target_delta[v.index] = dvec
            new_coords[v.index] = v.co.copy()
    bm.free()

    if not orig_co:
        _discard_mesh_backup(backup)
        return SurgeryResult(
            ok=False,
            brush_kind=program.brush_kind,
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics={
                "brush_kind": kind,
                "stroke_point_count": len(raw_pts),
                "mirrored_path_count": len(mirrored_paths),
                "symmetry": list(program.symmetry),
                "affected_verts": 0,
                "mean_vertex_delta_mm": 0.0,
                "max_vertex_delta_mm": 0.0,
                "volume_delta_cm3": 0.0,
                "clamped_verts": clamped,
                "blocked_verts": blocked,
                "min_wall_floor_mm": eff_floor,
                "min_remaining_wall_mm": before.get("min_wall_mm"),
            },
            reason=(
                f"no vertices moved within radius {program.radius_mm:.1f}mm at target "
                f"(aim the 3D cursor or draw a D-sketch stroke on the mesh surface; no ledger checkpoint written)"
            ),
        )

    _apply_vertex_coords_in_place(obj, new_coords)
    after, backoff_clamped = _backoff_mesh_for_wall_floor(obj, orig_co, target_delta, eff_floor)
    clamped = max(clamped, backoff_clamped)

    # Measure final exact vertex deltas on the committed mesh
    final_deltas_mm: list[float] = []
    pos_x_moved = 0
    neg_x_moved = 0
    for idx, oco in orig_co.items():
        vco = obj.data.vertices[idx].co
        d_mm = (vco - oco).length * 1000.0
        if d_mm > 1e-5:
            final_deltas_mm.append(d_mm)
            if vco.x > 1e-5:
                pos_x_moved += 1
            elif vco.x < -1e-5:
                neg_x_moved += 1

    affected = len(final_deltas_mm)
    mean_delta_mm = round(sum(final_deltas_mm) / affected, 4) if affected else 0.0
    max_delta_mm = round(max(final_deltas_mm), 4) if affected else 0.0
    vol_delta_cm3 = round(float(after.get("volume_cm3", 0.0)) - float(before.get("volume_cm3", 0.0)), 4)

    metrics: dict[str, Any] = {
        "brush_kind": kind,
        "stroke_point_count": len(raw_pts),
        "mirrored_path_count": len(mirrored_paths),
        "symmetry": list(program.symmetry),
        "affected_verts": affected,
        "mean_vertex_delta_mm": mean_delta_mm,
        "max_vertex_delta_mm": max_delta_mm,
        "volume_delta_cm3": vol_delta_cm3,
        "clamped_verts": clamped,
        "blocked_verts": blocked,
        "min_wall_floor_mm": eff_floor,
        "min_remaining_wall_mm": after.get("min_wall_mm"),
    }
    if program.symmetry:
        metrics["pos_x_moved_verts"] = pos_x_moved
        metrics["neg_x_moved_verts"] = neg_x_moved
    if kind == "mask_thicken":
        metrics["masked_verts"] = masked_vert_count
        metrics["unmasked_max_disp_mm"] = round(unmasked_max_disp_mm, 6)
    if rough_before_mm is not None and rough_after_mm is not None:
        metrics["roughness_before_mm"] = round(rough_before_mm, 5)
        metrics["roughness_after_mm"] = round(rough_after_mm, 5)
        metrics["roughness_reduction_pct"] = round(
            100.0 * (rough_before_mm - rough_after_mm) / max(rough_before_mm, 1e-9), 2
        )

    # Fail-closed zero-vertex no-op guard: NEVER write a false Verified Ledger checkpoint when 0 vertices moved!
    if affected == 0:
        _restore_mesh_backup(obj, backup)
        pre_mw = before.get("min_wall_mm")
        if pre_mw is None or float(pre_mw) < eff_floor:
            no_op_reason = (
                f"blocked by wall guard: mesh min_wall_mm={pre_mw} < floor {eff_floor:.2f}mm "
                f"(no changes made; no ledger checkpoint written)"
            )
        else:
            no_op_reason = (
                f"no vertices moved within radius {program.radius_mm:.1f}mm at target "
                f"(aim the 3D cursor or draw a D-sketch stroke on the mesh surface; no ledger checkpoint written)"
            )
        return SurgeryResult(
            ok=False,
            brush_kind=program.brush_kind,
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics=metrics,
            reason=no_op_reason,
        )

    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"omni-brush {program.brush_kind} (wall>={eff_floor}mm)",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=eff_floor,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        metrics=metrics,
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind=program.brush_kind,
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind=program.brush_kind,
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# 2. Six Transactional Meshmixer Surgery Brushes
# ---------------------------------------------------------------------------

def brush_hollow_and_drain(
    obj: Any,
    *,
    wall_mm: float = 2.0,
    drain_hole_diameter_mm: float = 3.0,
    drain_locations_world: list[tuple[float, float, float]] | None = None,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Brush 1: Hollow to exact wall_mm + carve chamfered drain holes + trapped-pocket check."""
    import bmesh
    import bpy
    from mathutils import Matrix, Vector

    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(wall_mm) * 0.75)
    before = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    sk_rej = _reject_if_shape_keys(obj, "hollow_drain", before)
    if sk_rej is not None:
        return sk_rej

    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)
    wall_m = max(0.0008, wall_mm / 1000.0)
    drain_r = max(0.00075, (drain_hole_diameter_mm * 0.5) / 1000.0)

    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    min_v = Vector((min(c.x for c in coords), min(c.y for c in coords), min(c.z for c in coords)))
    max_v = Vector((max(c.x for c in coords), max(c.y for c in coords), max(c.z for c in coords)))
    center = (min_v + max_v) * 0.5
    ext = max_v - min_v

    temp_objs: list[tuple[Any, Any]] = []
    try:
        inner_mesh = obj.data.copy()
        inner_obj = bpy.data.objects.new(f"{obj.name}_InnerCavityTmp", inner_mesh)
        bpy.context.scene.collection.objects.link(inner_obj)
        temp_objs.append((inner_obj, inner_mesh))
        inner_obj.matrix_world = obj.matrix_world.copy()

        bm_in = bmesh.new()
        bm_in.from_mesh(inner_obj.data)
        bm_in.normal_update()
        eff_wall_m = wall_m * 1.06
        sx = max(0.15, (ext.x - 2.0 * eff_wall_m) / max(ext.x, 1e-6))
        sy = max(0.15, (ext.y - 2.0 * eff_wall_m) / max(ext.y, 1e-6))
        sz = max(0.15, (ext.z - 2.0 * eff_wall_m) / max(ext.z, 1e-6))
        inv_m = obj.matrix_world.inverted()
        c_loc = inv_m @ center
        for v in bm_in.verts:
            d = v.co - c_loc
            v.co = c_loc + Vector((d.x * sx, d.y * sy, d.z * sz))
        bmesh.ops.recalc_face_normals(bm_in, faces=bm_in.faces[:])
        bm_in.to_mesh(inner_obj.data)
        inner_obj.data.update()
        bm_in.free()

        _apply_manifold_boolean(obj, inner_obj, "DIFFERENCE")
        bpy.data.objects.remove(inner_obj, do_unlink=True)
        bpy.data.meshes.remove(inner_mesh, do_unlink=True)
        temp_objs.clear()

        holes = drain_locations_world or [(center.x, center.y, min_v.z)]
        for idx, loc in enumerate(holes):
            bm_d = bmesh.new()
            hole_depth = max(wall_m * 3.5, ext.z * 0.35)
            bmesh.ops.create_cone(
                bm_d,
                cap_ends=True,
                cap_tris=False,
                segments=32,
                radius1=drain_r * 1.18,
                radius2=drain_r,
                depth=hole_depth,
                matrix=Matrix.Translation((loc[0], loc[1], loc[2] + hole_depth * 0.30)),
            )
            bmesh.ops.recalc_face_normals(bm_d, faces=bm_d.faces[:])
            dm = bpy.data.meshes.new(f"AtlasDrainTmp_{idx}")
            bm_d.to_mesh(dm)
            bm_d.free()
            d_obj = bpy.data.objects.new(f"AtlasDrainTmp_{idx}", dm)
            bpy.context.scene.collection.objects.link(d_obj)
            temp_objs.append((d_obj, dm))
            _apply_manifold_boolean(obj, d_obj, "DIFFERENCE")
            bpy.data.objects.remove(d_obj, do_unlink=True)
            bpy.data.meshes.remove(dm, do_unlink=True)
            temp_objs.clear()
    except Exception as exc:
        for to, tm in temp_objs:
            try:
                bpy.data.objects.remove(to, do_unlink=True)
            except Exception:
                pass
            try:
                if tm is not None and tm.users == 0:
                    bpy.data.meshes.remove(tm, do_unlink=True)
            except Exception:
                pass
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="hollow_drain",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=before,
            reason=f"hollow failed cleanly (mesh restored): {exc}",
        )

    after = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    diag = compute_mesh_diagnostics(obj, min_wall_floor_mm=eff_floor)
    vol_before = float(before.get("volume_cm3", 0.0))
    vol_after = float(after.get("volume_cm3", 0.0))
    trapped = int(diag["trapped_pockets"]["count"])
    metrics = {
        "wall_mm": wall_mm,
        "drain_hole_diameter_mm": drain_hole_diameter_mm,
        "drain_hole_count": len(holes),
        "volume_before_cm3": vol_before,
        "volume_after_cm3": vol_after,
        "resin_saved_pct": round(100.0 * (vol_before - vol_after) / max(vol_before, 1e-6), 2),
        "trapped_pocket_count": trapped,
    }
    extra_fail: list[str] = []
    if not (vol_after < vol_before):
        extra_fail.append(f"volume did not decrease ({vol_before}->{vol_after})")
    if trapped != 0:
        extra_fail.append(f"trapped_pockets={trapped}")
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"hollow {wall_mm:.1f}mm + {len(holes)} drain ({drain_hole_diameter_mm:.1f}mm)",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=eff_floor,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        extra_failures=extra_fail,
        metrics=metrics,
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="hollow_drain",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="hollow_drain",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason="hollowed + drained with 0 trapped pockets",
    )


def brush_keyed_cut_and_peg(
    obj: Any,
    *,
    cut_plane_z_mm: float | None = None,
    peg_diameter_mm: float = 6.0,
    peg_height_mm: float = 5.0,
    clearance_mm: float = 0.22,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Brush 2: Plane cut -> exact Manifold split into Lower + Upper halves with tolerance-matched peg & socket."""
    import bmesh
    import bpy
    from mathutils import Matrix, Vector

    before = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    sk_rej = _reject_if_shape_keys(obj, "keyed_cut_peg", before)
    if sk_rej is not None:
        return sk_rej

    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    min_v = Vector((min(c.x for c in coords), min(c.y for c in coords), min(c.z for c in coords)))
    max_v = Vector((max(c.x for c in coords), max(c.y for c in coords), max(c.z for c in coords)))
    center = (min_v + max_v) * 0.5
    ext = max_v - min_v
    span = max(ext.x, ext.y, ext.z, 0.02) * 3.0

    cut_z = (cut_plane_z_mm / 1000.0) if cut_plane_z_mm is not None else center.z
    cut_z = max(min_v.z + ext.z * 0.2, min(max_v.z - ext.z * 0.2, cut_z))

    lower_obj = None
    upper_obj = None
    temp_objs: list[Any] = []

    def _cleanup_obj(o: Any) -> None:
        if o is None:
            return
        try:
            m = o.data if o.type == "MESH" else None
            bpy.data.objects.remove(o, do_unlink=True)
            if m is not None and m.users == 0:
                bpy.data.meshes.remove(m, do_unlink=True)
        except Exception:
            pass

    def _restore_active_source() -> None:
        try:
            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
        except Exception:
            pass

    try:
        lower_mesh = obj.data.copy()
        lower_obj = bpy.data.objects.new(f"{obj.name}_Lower", lower_mesh)
        lower_obj.matrix_world = obj.matrix_world.copy()
        bpy.context.scene.collection.objects.link(lower_obj)

        upper_mesh = obj.data.copy()
        upper_obj = bpy.data.objects.new(f"{obj.name}_Upper", upper_mesh)
        upper_obj.matrix_world = obj.matrix_world.copy()
        bpy.context.scene.collection.objects.link(upper_obj)

        def _make_halfspace_box(name: str, z_low: float, z_high: float) -> Any:
            bm_b = bmesh.new()
            bmesh.ops.create_cube(
                bm_b,
                size=1.0,
                matrix=Matrix.Translation((center.x, center.y, 0.5 * (z_low + z_high)))
                @ Matrix.Diagonal((span, span, max(0.001, z_high - z_low), 1.0)),
            )
            m = bpy.data.meshes.new(name)
            bm_b.to_mesh(m)
            bm_b.free()
            o = bpy.data.objects.new(name, m)
            bpy.context.scene.collection.objects.link(o)
            temp_objs.append(o)
            return o

        top_cut_box = _make_halfspace_box("AtlasCutTopBox", cut_z, max_v.z + span)
        bot_cut_box = _make_halfspace_box("AtlasCutBotBox", min_v.z - span, cut_z)
        _apply_manifold_boolean(lower_obj, top_cut_box, "DIFFERENCE")
        _apply_manifold_boolean(upper_obj, bot_cut_box, "DIFFERENCE")
        for tmp in list(temp_objs):
            _cleanup_obj(tmp)
        temp_objs.clear()

        peg_r = min((peg_diameter_mm * 0.5) / 1000.0, min(ext.x, ext.y) * 0.25)
        peg_h = min(peg_height_mm / 1000.0, ext.z * 0.22)
        clr_m = max(0.00010, clearance_mm / 1000.0)
        embed_m = min(peg_h * 0.4, (cut_z - min_v.z) * 0.35)

        bm_peg = bmesh.new()
        bmesh.ops.create_cone(
            bm_peg,
            cap_ends=True,
            cap_tris=False,
            segments=32,
            radius1=peg_r,
            radius2=peg_r * 0.90,
            depth=peg_h + embed_m,
            matrix=Matrix.Translation((center.x, center.y, cut_z + 0.5 * (peg_h - embed_m))),
        )
        bmesh.ops.recalc_face_normals(bm_peg, faces=bm_peg.faces[:])
        m_peg = bpy.data.meshes.new("AtlasKeyPegTmp")
        bm_peg.to_mesh(m_peg)
        bm_peg.free()
        o_peg = bpy.data.objects.new("AtlasKeyPegTmp", m_peg)
        bpy.context.scene.collection.objects.link(o_peg)
        temp_objs.append(o_peg)
        _apply_manifold_boolean(lower_obj, o_peg, "UNION")
        _cleanup_obj(o_peg)
        temp_objs.clear()

        bm_sock = bmesh.new()
        sock_r = peg_r + clr_m
        sock_depth = peg_h + clr_m + embed_m
        bmesh.ops.create_cone(
            bm_sock,
            cap_ends=True,
            cap_tris=False,
            segments=32,
            radius1=sock_r,
            radius2=sock_r * 0.92,
            depth=sock_depth,
            matrix=Matrix.Translation((center.x, center.y, cut_z + 0.5 * (peg_h + clr_m - embed_m))),
        )
        bmesh.ops.recalc_face_normals(bm_sock, faces=bm_sock.faces[:])
        m_sock = bpy.data.meshes.new("AtlasKeySocketTmp")
        bm_sock.to_mesh(m_sock)
        bm_sock.free()
        o_sock = bpy.data.objects.new("AtlasKeySocketTmp", m_sock)
        bpy.context.scene.collection.objects.link(o_sock)
        temp_objs.append(o_sock)
        _apply_manifold_boolean(upper_obj, o_sock, "DIFFERENCE")
        _cleanup_obj(o_sock)
        temp_objs.clear()
    except Exception as exc:
        for tmp in list(temp_objs):
            _cleanup_obj(tmp)
        _cleanup_obj(lower_obj)
        _cleanup_obj(upper_obj)
        _restore_mesh_backup(obj, backup)
        _restore_active_source()
        return SurgeryResult(
            ok=False,
            brush_kind="keyed_cut_peg",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=before,
            reason=f"keyed cut failed cleanly (source untouched): {exc}",
        )
    finally:
        _restore_active_source()

    audit_lower = audit_bmesh_object(lower_obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    audit_upper = audit_bmesh_object(upper_obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    both_ok = (
        bool(audit_lower["manifold"])
        and bool(audit_lower["watertight"])
        and int(audit_lower.get("floating_island_count", 0)) == 0
        and bool(audit_upper["manifold"])
        and bool(audit_upper["watertight"])
        and int(audit_upper.get("floating_island_count", 0)) == 0
    )
    mw_vals = [float(a["min_wall_mm"]) for a in (audit_lower, audit_upper) if a.get("min_wall_mm") is not None]
    combined_mw = round(min(mw_vals), 4) if len(mw_vals) == 2 else None
    metrics = {
        "cut_plane_z_mm": round(cut_z * 1000.0, 3),
        "peg_diameter_mm": round(peg_r * 2000.0, 3),
        "socket_diameter_mm": round(sock_r * 2000.0, 3),
        "radial_clearance_mm": round(clr_m * 1000.0, 3),
        "peg_height_mm": round(peg_h * 1000.0, 3),
        "min_wall_after_mm": combined_mw,
        "lower_audit": audit_lower,
        "upper_audit": audit_upper,
    }
    combined_after = {
        "manifold": both_ok,
        "watertight": both_ok,
        "floating_island_count": int(audit_lower.get("floating_island_count", 0)) + int(audit_upper.get("floating_island_count", 0)),
        "triangle_count": int(audit_lower["triangle_count"]) + int(audit_upper["triangle_count"]),
        "geometry_sha256": before["geometry_sha256"],
        "min_wall_mm": combined_mw,
        "score": round(0.5 * (audit_lower["score"] + audit_upper["score"]), 4),
    }
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"keyed cut z={cut_z*1000.0:.1f}mm ({clearance_mm:.2f}mm clearance)",
        before_audit=before,
        after_audit=combined_after,
        min_wall_floor_mm=HARD_MIN_WALL_FLOOR_MM,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        metrics=metrics,
        extra_report={"created_objects": [lower_obj.name, upper_obj.name], "source_object_name": obj.name},
    )
    if not ok:
        _cleanup_obj(lower_obj)
        _cleanup_obj(upper_obj)
        _restore_mesh_backup(obj, backup)
        _restore_active_source()
        return SurgeryResult(
            ok=False,
            brush_kind="keyed_cut_peg",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=combined_after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    _restore_active_source()
    obj["atlas_proposal_state"] = "proposing"
    lower_obj["atlas_proposal_state"] = "proposing"
    upper_obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="keyed_cut_peg",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=combined_after,
        metrics=metrics,
        created_objects=[lower_obj.name, upper_obj.name],
        reason="keyed cut + tolerance-matched peg & socket verified",
    )


def brush_support_scar_heal(
    obj: Any,
    *,
    scar_center_world: tuple[float, float, float],
    radius_mm: float = 5.0,
    iterations: int = 8,
    min_wall_floor_mm: float = HARD_MIN_WALL_FLOOR_MM,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Brush 3: Curvature-matched Taubin harmonic surface heal over support scars/pits (in-place, wall-guarded)."""
    import bmesh
    from mathutils import Vector

    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(min_wall_floor_mm))
    before = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    radius_m = max(0.0005, radius_mm / 1000.0)
    c_local = obj.matrix_world.inverted() @ Vector(scar_center_world)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.normal_update()
    closest_v = min(bm.verts, key=lambda vv: (vv.co - c_local).length) if bm.verts else None
    front_n = closest_v.normal.normalized() if (closest_v is not None and closest_v.normal.length > 1e-8) else None
    roi = [
        v for v in bm.verts
        if (v.co - c_local).length <= radius_m
        and (front_n is None or (v.normal.length > 1e-8 and v.normal.dot(front_n) > 0.15))
    ]
    if not roi:
        bm.free()
        _discard_mesh_backup(backup)
        return SurgeryResult(
            ok=False,
            brush_kind="scar_heal",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics={"healed_vertices": 0, "max_vertex_delta_mm": 0.0},
            reason=f"scar heal affected 0 vertices within radius {radius_mm:.1f}mm at target (no ledger checkpoint written)",
        )

    orig_co_roi: dict[int, Vector] = {v.index: v.co.copy() for v in roi}

    def _laplacian_roughness(verts: list[Any]) -> float:
        if not verts:
            return 0.0
        vals = []
        for v in verts:
            nbrs = [e.other_vert(v).co for e in v.link_edges]
            if nbrs:
                avg = sum(nbrs, Vector((0.0, 0.0, 0.0))) / len(nbrs)
                vals.append((v.co - avg).length)
        return (sum(vals) / len(vals)) * 1000.0 if vals else 0.0

    rough_before_mm = _laplacian_roughness(roi)
    lam, mu = 0.52, -0.34
    for _ in range(max(1, iterations)):
        for factor in (lam, mu):
            deltas: dict[int, Vector] = {}
            for v in roi:
                if v.is_boundary:
                    continue
                nbrs = [e.other_vert(v).co for e in v.link_edges]
                if not nbrs:
                    continue
                d = (v.co - c_local).length
                w = max(0.0, 1.0 - d / radius_m)
                w = w * w * (3.0 - 2.0 * w)
                avg = sum(nbrs, Vector((0.0, 0.0, 0.0))) / len(nbrs)
                deltas[v.index] = (avg - v.co) * (factor * w)
            for v in roi:
                if v.index in deltas:
                    v.co += deltas[v.index]

    rough_after_mm = _laplacian_roughness(roi)
    orig_co: dict[int, Vector] = {}
    target_delta: dict[int, Vector] = {}
    new_coords: dict[int, Vector] = {}
    max_move_mm = 0.0
    for v in roi:
        dv = v.co - orig_co_roi[v.index]
        d_mm = dv.length * 1000.0
        if d_mm > max_move_mm:
            max_move_mm = d_mm
        if dv.length > 1e-9:
            orig_co[v.index] = orig_co_roi[v.index]
            target_delta[v.index] = dv
            new_coords[v.index] = v.co.copy()
    bm.free()

    # No-op guard: a flat/smooth surface moves < 5 microns -> leave mesh 100% untouched & refuse verified receipt!
    if max_move_mm < 0.005 or not orig_co:
        _discard_mesh_backup(backup)
        return SurgeryResult(
            ok=False,
            brush_kind="scar_heal",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics={
                "healed_vertices": 0,
                "max_vertex_delta_mm": round(max_move_mm, 6),
                "roughness_before_mm": round(rough_before_mm, 5),
                "roughness_after_mm": round(rough_after_mm, 5),
            },
            reason=(
                f"scar heal produced no appreciable surface change (max_delta={max_move_mm:.5f}mm < 0.005mm; "
                f"surface already smooth; no ledger checkpoint written)"
            ),
        )

    _apply_vertex_coords_in_place(obj, new_coords)
    after, _clamped = _backoff_mesh_for_wall_floor(obj, orig_co, target_delta, eff_floor)

    final_max_mm = 0.0
    final_moved = 0
    for idx, oco in orig_co.items():
        d_mm = (obj.data.vertices[idx].co - oco).length * 1000.0
        if d_mm > 1e-5:
            final_moved += 1
            if d_mm > final_max_mm:
                final_max_mm = d_mm

    metrics = {
        "healed_vertices": final_moved,
        "max_vertex_delta_mm": round(final_max_mm, 5),
        "roughness_before_mm": round(rough_before_mm, 5),
        "roughness_after_mm": round(rough_after_mm, 5),
        "roughness_reduction_pct": round(100.0 * (rough_before_mm - rough_after_mm) / max(rough_before_mm, 1e-9), 2),
    }
    if final_max_mm < 0.005:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="scar_heal",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics=metrics,
            reason="scar heal backed off to zero appreciable change at wall floor (no ledger checkpoint written)",
        )

    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"heal support scars ({final_moved} verts)",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=eff_floor,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        metrics=metrics,
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="scar_heal",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="scar_heal",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason="harmonic support-scar surface heal verified",
    )


def brush_inspector_auto_repair(
    obj: Any,
    *,
    min_wall_floor_mm: float = HARD_MIN_WALL_FLOOR_MM,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Brush 4: Inspector / Auto-Repair Brush (floating islands + non-manifold tears + holes -> monotonic repair)."""
    import bmesh

    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(min_wall_floor_mm))
    before = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    # Step 1: prune detached floating islands ONLY if >1 component exists (never touch obj.data needlessly!)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    visited = [False] * len(bm.faces)
    comps: list[list[Any]] = []
    for idx, f in enumerate(bm.faces):
        if visited[idx]:
            continue
        q = deque([f])
        visited[idx] = True
        comp = []
        while q:
            cur = q.popleft()
            comp.append(cur)
            for e in cur.edges:
                for nf in e.link_faces:
                    if not visited[nf.index]:
                        visited[nf.index] = True
                        q.append(nf)
        comps.append(comp)
    removed_islands = 0
    if len(comps) > 1:
        comps.sort(key=len, reverse=True)
        bmesh.ops.delete(bm, geom=[f for c in comps[1:] for f in c], context="FACES")
        removed_islands = len(comps) - 1
        bm.to_mesh(obj.data)
        obj.data.update()
    bm.free()

    # Step 2: weld doubles, delete loose verts/edges, fill holes, recalc outward normals (leaves mesh untouched if clean)
    rep_stats = repair_bmesh_object(obj, merge_distance=1e-5)
    after = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    metrics = {"removed_islands": removed_islands, **rep_stats}
    no_changes = (
        removed_islands == 0
        and not bool(rep_stats.get("changed", False))
        and int(rep_stats.get("merged_verts", 0)) == 0
        and int(rep_stats.get("removed_loose_verts", 0)) == 0
        and int(rep_stats.get("removed_loose_edges", 0)) == 0
        and int(rep_stats.get("filled_boundary_edges", 0)) == 0
        and int(rep_stats.get("normals_flipped", 0)) == 0
        and after.get("geometry_sha256") == before.get("geometry_sha256")
    )
    if no_changes:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="inspector_repair",
            accepted=False,
            rolled_back=False,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics=metrics,
            reason="no defects repaired (0 changes made; no ledger checkpoint written)",
        )
    improved = (after["score"] >= before["score"]) and (after["manifold"] and after["watertight"])
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"inspector repair ({removed_islands} islands, {rep_stats['filled_boundary_edges']} edges)",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=eff_floor,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        extra_failures=([] if improved else [f"score regressed {before['score']}->{after['score']}"]),
        metrics=metrics,
        source_channel="repair",
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="inspector_repair",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="inspector_repair",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason="inspector auto-repair verified",
    )


def brush_kitbash_stamp_weld(
    obj: Any,
    *,
    stamp_location_world: tuple[float, float, float],
    stamp_normal_world: tuple[float, float, float] = (0.0, 0.0, 1.0),
    stamp_radius_mm: float = 4.0,
    stamp_primitive: str = "boss_rivet",
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Brush 5: Kitbash Stamp-Weld Brush (orient stamp part along normal -> exact Manifold boolean union)."""
    import bmesh
    import bpy
    from mathutils import Matrix, Vector

    before = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    sk_rej = _reject_if_shape_keys(obj, "kitbash_stamp", before)
    if sk_rej is not None:
        return sk_rej

    r_m = max(0.0006, stamp_radius_mm / 1000.0)
    target_w = Vector(stamp_location_world)
    # Fail closed BEFORE boolean if target point is not on/near the target mesh surface (prevents floating islands!)
    try:
        hit_ok, hit_loc_l, _hit_n_l, _hit_fi = obj.closest_point_on_mesh(obj.matrix_world.inverted() @ target_w)
        surf_dist_m = ((obj.matrix_world @ hit_loc_l) - target_w).length if hit_ok else float("inf")
    except Exception:
        surf_dist_m = float("inf")
    max_reach_m = max(r_m * 1.5, 0.004)
    if surf_dist_m > max_reach_m:
        return SurgeryResult(
            ok=False,
            brush_kind="kitbash_stamp",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics={"stamp_primitive": stamp_primitive, "stamp_radius_mm": stamp_radius_mm, "surface_distance_mm": round(surf_dist_m * 1000.0, 3)},
            reason=(
                f"kitbash stamp-weld target is {surf_dist_m*1000.0:.1f}mm from surface "
                f"(aim cursor onto mesh surface; no ledger checkpoint written)"
            ),
        )

    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    n_vec = Vector(stamp_normal_world).normalized()
    rot_q = Vector((0.0, 0.0, 1.0)).rotation_difference(n_vec)
    loc_v = target_w - n_vec * (r_m * 0.25)

    o_s = None
    m_s = None
    try:
        bm_s = bmesh.new()
        if stamp_primitive == "spike_stud":
            tip_r = min(r_m * 0.82, max(r_m * 0.28, 0.00075))
            bmesh.ops.create_cone(bm_s, cap_ends=True, cap_tris=False, segments=24, radius1=r_m, radius2=tip_r, depth=r_m * 2.2)
        elif stamp_primitive == "lug_bracket":
            bmesh.ops.create_cube(bm_s, size=r_m * 1.6)
            bmesh.ops.bevel(bm_s, geom=list(bm_s.edges), offset=r_m * 0.2, segments=2, affect="EDGES", clamp_overlap=True)
        else:
            bmesh.ops.create_cone(bm_s, cap_ends=True, cap_tris=False, segments=32, radius1=r_m, radius2=r_m * 0.82, depth=r_m * 1.1)
        bmesh.ops.recalc_face_normals(bm_s, faces=bm_s.faces[:])
        m_s = bpy.data.meshes.new("AtlasStampPartTmp")
        bm_s.to_mesh(m_s)
        bm_s.free()

        o_s = bpy.data.objects.new("AtlasStampPartTmp", m_s)
        bpy.context.scene.collection.objects.link(o_s)
        o_s.matrix_world = Matrix.Translation(loc_v + n_vec * (r_m * 0.5)) @ rot_q.to_matrix().to_4x4()

        _apply_manifold_boolean(obj, o_s, "UNION")
    except Exception as exc:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="kitbash_stamp",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=before,
            reason=f"kitbash stamp-weld failed cleanly (mesh restored): {exc}",
        )
    finally:
        if o_s is not None:
            try:
                bpy.data.objects.remove(o_s, do_unlink=True)
            except Exception:
                pass
        if m_s is not None:
            try:
                if m_s.users == 0:
                    bpy.data.meshes.remove(m_s, do_unlink=True)
            except Exception:
                pass
        try:
            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
        except Exception:
            pass

    after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    vol_delta = round(float(after["volume_cm3"]) - float(before["volume_cm3"]), 4)
    metrics = {
        "stamp_primitive": stamp_primitive,
        "stamp_radius_mm": stamp_radius_mm,
        "volume_delta_cm3": vol_delta,
    }
    if abs(vol_delta) < 1e-4 and int(after.get("triangle_count", 0)) == int(before.get("triangle_count", 0)):
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="kitbash_stamp",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics=metrics,
            reason=f"kitbash stamp-weld {stamp_primitive} produced 0 surface change at target (aim onto exterior surface; no ledger checkpoint written)",
        )
    extra_fail: list[str] = []
    if int(after.get("component_count", 1)) > int(before.get("component_count", 1)):
        extra_fail.append(
            f"stamp created disconnected shell (components {before.get('component_count')}->{after.get('component_count')})"
        )
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"kitbash stamp-weld {stamp_primitive}",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=HARD_MIN_WALL_FLOOR_MM,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        extra_failures=extra_fail,
        metrics=metrics,
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="kitbash_stamp",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="kitbash_stamp",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason="kitbash stamp-weld verified",
    )


def brush_local_masked_trellis_weld(
    obj: Any,
    *,
    region_center_world: tuple[float, float, float],
    region_height_mm: float,
    prompt: str,
    client: AtlasIngineClient,
    ledger: AtlasVerifiedLedger,
    work_dir: str | Path,
    discovery_path: str | Path | None = None,
    bearer_token: str | None = None,
    seed: int = 101,
    extra_worker_params: dict[str, Any] | None = None,
) -> SurgeryResult:
    """Brush 6: Local Masked TRELLIS Weld Brush (painted region + prompt -> TRELLIS.2 -> Manifold union + monotonic repair).

    Uses an isolated internal slot sub-ledger so candidate generation attempts never pollute the user
    ledger or hijack its head, cleans up all AtlasTrellisCandidate_* objects unconditionally, restores
    the full mesh datablock atomically on any failure/exception, and labels dry-run strictly from the
    worker's reported backend field.
    """
    import bpy
    from mathutils import Vector

    before = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    sk_rej = _reject_if_shape_keys(obj, "masked_trellis_weld", before)
    if sk_rej is not None:
        return sk_rej

    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)
    before_scene_objs = set(bpy.data.objects.keys())
    slot_work = Path(work_dir) / "masked_weld_slot"

    try:
        plan = TrellisBuildPlan(
            prompt=prompt,
            target_height_mm=max(4.0, float(region_height_mm)),
            require_manifold=True,
            require_watertight=True,
            min_wall_mm=0.6,
            flat_base=True,
            seed=seed,
            max_regen=2,
            extra_worker_params=dict(extra_worker_params or {}),
        )
        with AtlasVerifiedLedger(slot_work / ".slot_ledger") as slot_ledger:
            slot = AtlasTrellisSlot(
                client=client,
                ledger=slot_ledger,
                adapter=BlenderMeshAdapter(ingine_client=client),
                work_dir=slot_work,
                discovery_path=discovery_path,
                bearer_token=bearer_token,
            )
            outcome = slot.run_closed_loop(plan)

        if not outcome.ok or not outcome.winning_asset_path:
            _restore_mesh_backup(obj, backup)
            return SurgeryResult(
                ok=False,
                brush_kind="masked_trellis_weld",
                accepted=False,
                rolled_back=True,
                checkpoint_id=None,
                proposal_state="rolled_back",
                before_audit=before,
                after_audit=before,
                metrics={"trellis_outcome": outcome.to_dict()},
                reason=f"TRELLIS generation failed: {outcome.reason}",
            )

        # Read worker-reported backend directly from the winning attempt (never from env var or prompt substrings!)
        worker_backend = ""
        if outcome.attempts and 0 <= outcome.winning_attempt < len(outcome.attempts):
            t_dict = outcome.attempts[outcome.winning_attempt].get("trellis_result") or {}
            worker_backend = str(t_dict.get("backend") or "")
        is_dry_run = (worker_backend == "trellis2-dry-run-cpu") or ("dry-run" in worker_backend.lower())

        # Import winning TRELLIS GLB and anchor it embedded into the target surface for clean Manifold union
        before_imp = set(bpy.data.objects.keys())
        bpy.ops.import_scene.gltf(filepath=outcome.winning_asset_path)
        part_objs = [o for o in bpy.data.objects if o.name not in before_imp and o.type == "MESH"]
        if not part_objs:
            _restore_mesh_backup(obj, backup)
            return SurgeryResult(
                ok=False,
                brush_kind="masked_trellis_weld",
                accepted=False,
                rolled_back=True,
                checkpoint_id=None,
                proposal_state="rolled_back",
                before_audit=before,
                after_audit=before,
                reason="Imported winning TRELLIS GLB contained zero mesh objects",
            )
        part = part_objs[0]
        bpy.ops.object.select_all(action="DESELECT")
        part.select_set(True)
        bpy.context.view_layer.objects.active = part
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

        p_coords = [part.matrix_world @ Vector(c) for c in part.bound_box]
        p_min_z = min(c.z for c in p_coords)
        p_cx = 0.5 * (min(c.x for c in p_coords) + max(c.x for c in p_coords))
        p_cy = 0.5 * (min(c.y for c in p_coords) + max(c.y for c in p_coords))
        anchor_world = Vector(region_center_world)
        try:
            hit_ok, hit_loc_l, _hit_n_l, _hit_fi = obj.closest_point_on_mesh(obj.matrix_world.inverted() @ anchor_world)
            if hit_ok:
                hit_w = obj.matrix_world @ hit_loc_l
                if (hit_w - anchor_world).length <= max(0.015, (region_height_mm / 1000.0) * 1.5):
                    anchor_world = hit_w
        except Exception:
            pass
        embed_m = max(0.0012, (region_height_mm / 1000.0) * 0.16)
        part.location = anchor_world - Vector((p_cx, p_cy, p_min_z + embed_m))
        bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
        repair_bmesh_object(part, merge_distance=1e-5)

        _apply_manifold_boolean(obj, part, "UNION")

        after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
        if not (after["manifold"] and after["watertight"]):
            repair_bmesh_object(obj)
            after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)

        metrics = {
            "trellis_checkpoint_id": outcome.winning_checkpoint_id,
            "trellis_asset_sha256": outcome.winning_asset_sha256,
            "trellis_attempts": outcome.total_attempts,
            "worker_backend": worker_backend,
            "dry_run": is_dry_run,
            "volume_delta_cm3": round(float(after["volume_cm3"]) - float(before["volume_cm3"]), 4),
        }
        extra_fail: list[str] = []
        if int(after.get("component_count", 1)) > int(before.get("component_count", 1)):
            extra_fail.append(
                f"TRELLIS weld created disconnected shell (components {before.get('component_count')}->{after.get('component_count')})"
            )
        ok, ckpt_id, reason = _commit_surgery_ledger(
            ledger,
            label=f"trellis {'(dry-run) ' if is_dry_run else ''}weld ({prompt[:22]})",
            before_audit=before,
            after_audit=after,
            min_wall_floor_mm=HARD_MIN_WALL_FLOOR_MM,
            obj=obj,
            pre_snapshot=snap,
            pre_backup=backup,
            extra_failures=extra_fail,
            metrics=metrics,
            source_channel="trellis",
        )
        if not ok:
            _restore_mesh_backup(obj, backup)
            return SurgeryResult(
                ok=False,
                brush_kind="masked_trellis_weld",
                accepted=False,
                rolled_back=True,
                checkpoint_id=ckpt_id,
                proposal_state="rolled_back",
                before_audit=before,
                after_audit=after,
                metrics=metrics,
                reason=reason,
            )
        _discard_mesh_backup(backup)
        obj["atlas_proposal_state"] = "proposing"
        return SurgeryResult(
            ok=True,
            brush_kind="masked_trellis_weld",
            accepted=True,
            rolled_back=False,
            checkpoint_id=ckpt_id,
            proposal_state="proposing",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason="TRELLIS (dry-run) weld verified" if is_dry_run else "TRELLIS weld verified",
        )
    except Exception as exc:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="masked_trellis_weld",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=before,
            reason=f"TRELLIS weld failed cleanly (mesh restored): {exc}",
        )
    finally:
        # Unconditionally remove ALL temporary objects created during slot & import (AtlasTrellisCandidate_a*, part, etc.)
        for o in list(bpy.data.objects):
            if o.name not in before_scene_objs:
                try:
                    m = o.data if o.type == "MESH" else None
                    bpy.data.objects.remove(o, do_unlink=True)
                    if m is not None and m.users == 0:
                        bpy.data.meshes.remove(m, do_unlink=True)
                except Exception:
                    pass
        try:
            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 3. Live Diagnostic Overlays (overhangs, thin walls, trapped pockets, CoM stability)
# ---------------------------------------------------------------------------

def _convex_hull_2d(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in points))
    if len(pts) <= 2:
        return pts

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _point_in_convex_polygon_margin(pt: tuple[float, float], hull: list[tuple[float, float]]) -> tuple[bool, float]:
    """Return (inside, signed_margin_to_nearest_edge) for a CCW 2D convex hull."""
    if len(hull) < 3:
        return False, -1.0
    px, py = pt
    min_signed = float("inf")
    n = len(hull)
    for i in range(n):
        x1, y1 = hull[i]
        x2, y2 = hull[(i + 1) % n]
        ex, ey = x2 - x1, y2 - y1
        elen = math.hypot(ex, ey)
        if elen < 1e-9:
            continue
        # Signed distance to the left (interior) of CCW edge (x1,y1)->(x2,y2)
        sd = ((px - x1) * (-ey) + (py - y1) * ex) / elen  # wait: left normal of (ex,ey) is (-ey, ex)
        # Check orientation: cross((ex,ey), (px-x1, py-y1)) = ex*(py-y1) - ey*(px-x1)
        signed = (ex * (py - y1) - ey * (px - x1)) / elen
        min_signed = min(min_signed, signed)
    return (min_signed >= -1e-6), min_signed


def compute_mesh_diagnostics(
    obj: Any,
    *,
    min_wall_floor_mm: float = 1.2,
    overhang_deg: float = 45.0,
    max_wall_samples: int = 0,
) -> dict[str, Any]:
    """Compute live overhang, thin-wall (all triangles + all vertices), trapped-pocket, and CoM stability diagnostics."""
    import bmesh
    import bpy
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)
    mesh = eval_obj.to_mesh()
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.transform(eval_obj.matrix_world)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        bm.normal_update()

        z_min = min((v.co.z for v in bm.verts), default=0.0)
        bvh = BVHTree.FromBMesh(bm)

        overhang_cos = -math.cos(math.radians(overhang_deg))
        overhang_indices: list[int] = []
        thin_wall_indices: list[int] = []
        min_wall_mm: float | None = None
        step = (
            max(1, len(bm.faces) // max(1, max_wall_samples))
            if (max_wall_samples > 0 and len(bm.faces) > max_wall_samples)
            else 1
        )
        eps = 1e-5
        v_eps = 2e-5

        boundary_edges = sum(1 for e in bm.edges if len(e.link_faces) == 1)
        watertight = boundary_edges == 0 and len(bm.faces) >= 4
        vol_signed = bm.calc_volume(signed=True)
        inverted_closed_shell = bool(watertight and vol_signed <= 0.0)

        # Exact 3D signed-tetrahedron volume & Center of Mass
        total_vol6 = 0.0
        com_acc = Vector((0.0, 0.0, 0.0))

        for i, f in enumerate(bm.faces):
            n = f.normal
            c = f.calc_center_median()
            if n.z < overhang_cos and (c.z - z_min) * 1000.0 > 0.25:
                overhang_indices.append(i)
            if not inverted_closed_shell and i % step == 0 and f.calc_area() > 1e-12:
                hit_loc, hn, _hi, hit_dist = bvh.ray_cast(c - n * eps, -n)
                if hit_loc is not None and hit_dist is not None and (hn is None or hn.dot(n) < -0.25):
                    w_mm = (hit_dist + eps) * 1000.0
                    if min_wall_mm is None or w_mm < min_wall_mm:
                        min_wall_mm = w_mm
                    if w_mm < min_wall_floor_mm:
                        thin_wall_indices.append(i)
            if len(f.verts) == 3:
                v0, v1, v2 = f.verts[0].co, f.verts[1].co, f.verts[2].co
                v6 = v0.dot(v1.cross(v2))
                total_vol6 += v6
                com_acc += (v0 + v1 + v2) * (v6 / 4.0)

        if not inverted_closed_shell:
            for vi, v in enumerate(bm.verts):
                vn = v.normal
                if vn.length < 0.5:
                    continue
                hit_loc, hn, _hi, hit_dist = bvh.ray_cast(v.co - vn * v_eps, -vn)
                if hit_loc is not None and hit_dist is not None and (hn is None or hn.dot(vn) < -0.25):
                    w_mm = (hit_dist + v_eps) * 1000.0
                    if min_wall_mm is None or w_mm < min_wall_mm:
                        min_wall_mm = w_mm
                    if w_mm < min_wall_floor_mm:
                        thin_wall_indices.append(-(vi + 1))

        # Trapped interior pockets: disconnected closed shells whose signed volume is negative (inward cavity)
        visited = [False] * len(bm.faces)
        trapped_cavities = 0
        for idx in range(len(bm.faces)):
            if visited[idx]:
                continue
            q = deque([bm.faces[idx]])
            visited[idx] = True
            comp_vol6 = 0.0
            while q:
                cf = q.popleft()
                if len(cf.verts) == 3:
                    v0, v1, v2 = cf.verts[0].co, cf.verts[1].co, cf.verts[2].co
                    comp_vol6 += v0.dot(v1.cross(v2))
                for e in cf.edges:
                    for nf in e.link_faces:
                        if not visited[nf.index]:
                            visited[nf.index] = True
                            q.append(nf)
            if comp_vol6 < -1e-12:
                trapped_cavities += 1

        if abs(total_vol6) > 1e-15:
            com = com_acc / total_vol6
        elif bm.verts:
            com = sum((v.co for v in bm.verts), Vector((0.0, 0.0, 0.0))) / len(bm.verts)
        else:
            com = Vector((0.0, 0.0, 0.0))

        base_pts = [(v.co.x, v.co.y) for v in bm.verts if (v.co.z - z_min) * 1000.0 <= 0.5]
        hull = _convex_hull_2d(base_pts)
        stable, margin_m = _point_in_convex_polygon_margin((com.x, com.y), hull)

        return {
            "object_name": obj.name,
            "overhangs": {
                "threshold_deg": overhang_deg,
                "face_count": len(overhang_indices),
                "ratio": round(len(overhang_indices) / max(1, len(bm.faces)), 5),
            },
            "thin_walls": {
                "floor_mm": min_wall_floor_mm,
                "flagged_samples": len(thin_wall_indices),
                "min_wall_mm": round(min_wall_mm, 4) if min_wall_mm is not None else None,
                "ok": (min_wall_mm is not None and min_wall_mm >= min_wall_floor_mm),
            },
            "trapped_pockets": {
                "count": trapped_cavities,
                "ok": (trapped_cavities == 0),
            },
            "center_of_mass": {
                "com_mm": [round(com.x * 1000.0, 3), round(com.y * 1000.0, 3), round(com.z * 1000.0, 3)],
                "base_hull_vertices": len(hull),
                "stable": bool(stable),
                "stability_margin_mm": round(margin_m * 1000.0, 3),
            },
        }
    finally:
        bm.free()
        eval_obj.to_mesh_clear()


# ---------------------------------------------------------------------------
# 4. On-the-Fly Synthesized & Photo-to-Sculpt-Alpha Binding + Wall-Guarded Stamp
# ---------------------------------------------------------------------------

def synthesize_or_convert_sculpt_alpha(
    *,
    prompt: str,
    alpha_library_dir: str | Path,
    mode: str = "stamp",
    midlevel: float = 0.0,
    photo_path: str | Path | None = None,
    client: AtlasIngineClient | None = None,
    prefer_neural_ipc: bool = True,
    size: int = 128,
    seed: int = 42,
    ledger: AtlasVerifiedLedger | None = None,
) -> tuple[ProcessedSculptAlpha, dict[str, Any]]:
    """Produce a 16-bit sculpt alpha from either a prompt (IPC/procedural) OR a real photo (de-lit/IPC)."""
    lib_dir = Path(alpha_library_dir).resolve()
    raw_dir = lib_dir / "_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    provenance: dict[str, Any] = {"source_kind": "photo" if photo_path else "prompt"}

    input_png: Path | None = None
    raw_grid: list[list[float]] | None = None
    delight_cpu = False

    if client is not None and prefer_neural_ipc:
        ipc_res = client.request_sculpt_alpha(
            prompt=prompt,
            output_dir=raw_dir,
            reference_image_path=photo_path,
            size=size,
            mode=mode,
            seed=seed,
        )
        if ipc_res.ok and ipc_res.image_path:
            input_png = Path(ipc_res.image_path)
            provenance["pipeline"] = "neural_loopback_ipc"
            provenance["endpoint"] = ipc_res.endpoint_used
            provenance["ipc_sha256"] = ipc_res.sha256
        else:
            provenance["ipc_fallback_reason"] = ipc_res.error

    if input_png is None:
        if photo_path is not None:
            input_png = Path(photo_path).resolve()
            delight_cpu = True
            provenance["pipeline"] = "cpu_photo_highpass_delight"
            provenance["photo_path"] = str(input_png)
        else:
            raw_grid = synthesize_procedural_alpha_heightfield(prompt, size=size, seed=seed)
            provenance["pipeline"] = "cpu_procedural_heightfield"

    alpha = postprocess_sculpt_alpha(
        input_png_path=input_png,
        raw_grid=raw_grid,
        prompt=prompt,
        alpha_library_dir=lib_dir,
        mode=mode,
        midlevel=midlevel,
        seed=seed,
        delight_photo=delight_cpu,
    )
    if ledger is not None:
        ckpt = ledger.append_checkpoint(
            label=f"sculpt alpha {alpha.mode}: {prompt[:26]}",
            scene_sha256=alpha.png16_sha256,
            source_channel="reference" if photo_path else "text",
            verification="verified",
            verification_report={"alpha": alpha.to_dict(), "provenance": provenance},
            advance_head=False,
        )
        provenance["checkpoint_id"] = ckpt["id"]
    return alpha, provenance


def bind_sculpt_alpha_to_blender_brush(
    alpha: ProcessedSculptAlpha,
    *,
    brush_name: str = "AtlasOmniAlphaBrush",
    mapping: str | None = None,
) -> dict[str, Any]:
    """Bind a 16-bit Non-Color sculpt alpha PNG directly onto a Blender 5.2.5 LTS Sculpt Brush."""
    import bpy

    img = bpy.data.images.load(alpha.png16_path, check_existing=True)
    img.colorspace_settings.name = "Non-Color"

    tex_name = f"AtlasAlphaTex_{alpha.alpha_id[:24]}"
    tex = bpy.data.textures.get(tex_name) or bpy.data.textures.new(name=tex_name, type="IMAGE")
    tex.image = img
    tex.extension = "REPEAT" if alpha.mode == "rake" else "CLIP"

    brush = bpy.data.brushes.get(brush_name)
    if brush is None:
        # Clone existing SculptDraw or create a new sculpt brush cleanly
        src = bpy.data.brushes.get("SculptDraw") or next((b for b in bpy.data.brushes if getattr(b, "use_paint_sculpt", False)), None)
        if src is not None:
            brush = src.copy()
            brush.name = brush_name
        else:
            brush = bpy.data.brushes.new(name=brush_name, mode="SCULPT")

    brush.texture = tex
    map_mode = mapping or ("TILED" if alpha.mode == "rake" else "VIEW_PLANE")
    if map_mode == "ANCHORED":
        brush.texture_slot.map_mode = "VIEW_PLANE"
        brush.stroke_method = "ANCHORED"
        brush.texture_slot.use_rake = False
    elif map_mode in ("TILED", "RAKE") or alpha.mode == "rake":
        brush.texture_slot.map_mode = "TILED"
        brush.stroke_method = "SPACE"
        brush.texture_slot.use_rake = True
    else:
        brush.texture_slot.map_mode = "VIEW_PLANE"
        brush.stroke_method = "ANCHORED"
        brush.texture_slot.use_rake = False
    if hasattr(brush, "texture_sample_bias"):
        brush.texture_sample_bias = -float(alpha.midlevel)
    brush["atlas_alpha_id"] = alpha.alpha_id
    brush["atlas_alpha_sha256"] = alpha.png16_sha256

    return {
        "brush_name": brush.name,
        "texture_name": tex.name,
        "image_name": img.name,
        "colorspace": img.colorspace_settings.name,
        "bit_depth": alpha.bit_depth,
        "map_mode": brush.texture_slot.map_mode,
        "stroke_method": brush.stroke_method,
        "use_rake": bool(brush.texture_slot.use_rake),
        "sample_bias": round(float(getattr(brush, "texture_sample_bias", 0.0)), 4),
    }


def apply_sculpt_alpha_stamp(
    obj: Any,
    *,
    alpha: ProcessedSculptAlpha,
    center_world: tuple[float, float, float],
    radius_mm: float = 8.0,
    amplitude_mm: float = 1.5,
    min_wall_floor_mm: float = 1.2,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Stamp a 16-bit sculpt alpha onto a Blender mesh in-place with EXACT 0.0 border and wall-thickness floor guard."""
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(min_wall_floor_mm))
    before = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    _w, _h, _bd, _ct, grid = decode_png_luminance(Path(alpha.png16_path).read_bytes())
    radius_m = max(0.0005, radius_mm / 1000.0)
    amp_m = amplitude_mm / 1000.0
    floor_m = max(0.0002, (eff_floor + 0.005) / 1000.0)

    inv_mat = obj.matrix_world.inverted()
    c_local = inv_mat @ Vector(center_world)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.verts.index_update()
    bm.normal_update()
    bvh = BVHTree.FromBMesh(bm)

    closest_v = min(bm.verts, key=lambda vv: (vv.co - c_local).length) if bm.verts else None
    front_n = closest_v.normal.normalized() if (closest_v is not None and closest_v.normal.length > 1e-8) else Vector((0.0, 0.0, 1.0))
    ref_up = Vector((1.0, 0.0, 0.0)) if abs(front_n.z) > 0.9 else Vector((0.0, 0.0, 1.0))
    tangent = front_n.cross(ref_up).normalized()
    bitangent = front_n.cross(tangent).normalized()

    clamped = 0
    border_verts_checked = 0
    max_border_disp_mm = 0.0
    eps = 1e-5
    orig_co: dict[int, Vector] = {}
    target_delta: dict[int, Vector] = {}
    new_coords: dict[int, Vector] = {}

    for v in bm.verts:
        n = v.normal
        if n.length < 1e-8 or n.dot(front_n) <= 0.15:
            continue
        rel = v.co - c_local
        if abs(rel.dot(front_n)) > radius_m * 0.65 or rel.length > radius_m * 1.35:
            continue
        u_off = rel.dot(tangent) / radius_m
        v_off = rel.dot(bitangent) / radius_m
        radial = math.hypot(u_off, v_off)
        if radial >= 0.999 or abs(u_off) >= 1.0 or abs(v_off) >= 1.0:
            if radial <= 1.25:
                border_verts_checked += 1
            continue
        u = 0.5 + 0.5 * u_off
        vv_coord = 0.5 + 0.5 * v_off
        h_val = sample_heightfield_bilinear(grid, u, vv_coord, tile=(alpha.mode == "rake"))
        signed_h = h_val - alpha.midlevel
        disp = amp_m * signed_h

        if disp < 0.0:
            hit_loc, _hn, _hi, hit_dist = bvh.ray_cast(v.co - n * eps, -n)
            if hit_loc is not None and hit_dist is not None:
                local_wall = hit_dist + eps
                max_inward = max(0.0, local_wall - floor_m)
                if -disp > max_inward:
                    disp = -max_inward
                    clamped += 1
        delta = front_n * disp
        if delta.length > 1e-9:
            orig_co[v.index] = v.co.copy()
            target_delta[v.index] = delta
            new_coords[v.index] = v.co + delta
    bm.free()

    if not orig_co:
        _discard_mesh_backup(backup)
        return SurgeryResult(
            ok=False,
            brush_kind="sculpt_alpha",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics={
                "alpha_id": alpha.alpha_id,
                "alpha_sha256": alpha.png16_sha256,
                "alpha_mode": alpha.mode,
                "alpha_midlevel": alpha.midlevel,
                "affected_verts": 0,
                "clamped_verts": clamped,
                "border_verts_checked": border_verts_checked,
                "max_border_displacement_mm": 0.0,
                "max_interior_displacement_mm": 0.0,
                "min_wall_floor_mm": eff_floor,
                "min_wall_after_mm": before.get("min_wall_mm"),
            },
            reason=f"alpha stamp moved 0 vertices within radius {radius_mm:.1f}mm at target (no ledger checkpoint written)",
        )

    _apply_vertex_coords_in_place(obj, new_coords)
    after, backoff_clamped = _backoff_mesh_for_wall_floor(obj, orig_co, target_delta, eff_floor)
    clamped = max(clamped, backoff_clamped)

    affected = 0
    max_interior_disp_mm = 0.0
    verts_now = obj.data.vertices
    for idx, oco in orig_co.items():
        d_mm = (verts_now[idx].co - oco).length * 1000.0
        if d_mm > 1e-4:
            affected += 1
            max_interior_disp_mm = max(max_interior_disp_mm, d_mm)

    metrics = {
        "alpha_id": alpha.alpha_id,
        "alpha_sha256": alpha.png16_sha256,
        "alpha_mode": alpha.mode,
        "alpha_midlevel": alpha.midlevel,
        "affected_verts": affected,
        "clamped_verts": clamped,
        "border_verts_checked": border_verts_checked,
        "max_border_displacement_mm": round(max_border_disp_mm, 6),
        "max_interior_displacement_mm": round(max_interior_disp_mm, 4),
        "min_wall_floor_mm": eff_floor,
        "min_wall_after_mm": after.get("min_wall_mm"),
    }
    if affected == 0:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="sculpt_alpha",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics=metrics,
            reason=f"alpha stamp moved 0 vertices within radius {radius_mm:.1f}mm at target (no ledger checkpoint written)",
        )
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"alpha stamp {alpha.alpha_id[:20]}",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=eff_floor,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        metrics=metrics,
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="sculpt_alpha",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="sculpt_alpha",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason="16-bit sculpt alpha stamp verified with zero-border & wall-floor guard",
    )


def apply_sculpt_alpha_rake_stroke(
    obj: Any,
    *,
    alpha: ProcessedSculptAlpha,
    stroke_points_world: list[tuple[float, float, float]],
    radius_mm: float = 7.0,
    tile_pitch_mm: float = 8.0,
    amplitude_mm: float = 1.4,
    min_wall_floor_mm: float = 1.2,
    ledger: AtlasVerifiedLedger | None = None,
) -> SurgeryResult:
    """Drag a Mode B seamless 16-bit sculpt alpha along a multi-point rake curve in-place with wall-floor guard."""
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    if len(stroke_points_world) < 2:
        raise ValueError("Rake stroke requires at least 2 stroke points")

    eff_floor = max(HARD_MIN_WALL_FLOOR_MM, float(min_wall_floor_mm))
    before = audit_bmesh_object(obj, min_wall_threshold_mm=eff_floor)
    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    _w, _h, _bd, _ct, grid = decode_png_luminance(Path(alpha.png16_path).read_bytes())
    radius_m = max(0.0005, radius_mm / 1000.0)
    pitch_m = max(0.001, tile_pitch_mm / 1000.0)
    amp_m = amplitude_mm / 1000.0
    floor_m = max(0.0002, (eff_floor + 0.005) / 1000.0)

    inv_mat = obj.matrix_world.inverted()
    poly = [inv_mat @ Vector(p) for p in stroke_points_world]
    cum_s: list[float] = [0.0]
    for i in range(len(poly) - 1):
        cum_s.append(cum_s[-1] + (poly[i + 1] - poly[i]).length)
    total_len = max(cum_s[-1], 1e-6)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.verts.index_update()
    bm.normal_update()
    bvh = BVHTree.FromBMesh(bm)

    acc_n = Vector((0.0, 0.0, 0.0))
    for p in poly:
        cv = min(bm.verts, key=lambda vv: (vv.co - p).length)
        if cv.normal.length > 1e-8:
            acc_n += cv.normal.normalized()
    front_n = acc_n.normalized() if acc_n.length > 1e-8 else Vector((0.0, 0.0, 1.0))

    clamped = 0
    eps = 1e-5
    orig_co: dict[int, Vector] = {}
    target_delta: dict[int, Vector] = {}
    new_coords: dict[int, Vector] = {}

    for v in bm.verts:
        n = v.normal
        if n.length < 1e-8 or n.dot(front_n) <= 0.15:
            continue
        best_d = float("inf")
        best_s = 0.0
        best_q = poly[0]
        best_tan = Vector((1.0, 0.0, 0.0))
        for i in range(len(poly) - 1):
            a, b = poly[i], poly[i + 1]
            ab = b - a
            seg_len2 = ab.length_squared
            if seg_len2 < 1e-12:
                t = 0.0
                q = a
                tan = best_tan
            else:
                t = max(0.0, min(1.0, (v.co - a).dot(ab) / seg_len2))
                q = a + ab * t
                tan = ab.normalized()
            d = (v.co - q).length
            if d < best_d:
                best_d = d
                best_q = q
                best_s = cum_s[i] + t * math.sqrt(max(0.0, seg_len2))
                best_tan = tan
        if best_d >= radius_m:
            continue
        bitan = front_n.cross(best_tan)
        bitan = bitan.normalized() if bitan.length > 1e-8 else Vector((0.0, 1.0, 0.0))
        rel = v.co - best_q
        trans = rel.dot(bitan)
        w_trans = _brush_falloff_weight(best_d, radius_m, "SMOOTH")
        u_tile = (best_s / pitch_m) % 1.0
        v_tile = (0.5 + 0.5 * (trans / radius_m)) % 1.0
        h_val = sample_heightfield_bilinear(grid, u_tile, v_tile, tile=True)
        signed_h = h_val - alpha.midlevel
        disp = amp_m * signed_h * w_trans

        if disp < 0.0:
            hit_loc, _hn, _hi, hit_dist = bvh.ray_cast(v.co - n * eps, -n)
            if hit_loc is not None and hit_dist is not None:
                local_wall = hit_dist + eps
                max_inward = max(0.0, local_wall - floor_m)
                if -disp > max_inward:
                    disp = -max_inward
                    clamped += 1

        delta = n * disp
        if delta.length > 1e-9:
            orig_co[v.index] = v.co.copy()
            target_delta[v.index] = delta
            new_coords[v.index] = v.co + delta
    bm.free()

    if not orig_co:
        _discard_mesh_backup(backup)
        return SurgeryResult(
            ok=False,
            brush_kind="sculpt_alpha_rake",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics={
                "alpha_id": alpha.alpha_id,
                "alpha_sha256": alpha.png16_sha256,
                "alpha_mode": alpha.mode,
                "stroke_length_mm": round(total_len * 1000.0, 3),
                "tile_repeats": round(total_len / pitch_m, 2),
                "affected_verts": 0,
                "clamped_verts": clamped,
                "max_displacement_mm": 0.0,
                "seam_max_diff": alpha.seam_max_diff,
                "min_wall_floor_mm": eff_floor,
                "min_wall_after_mm": before.get("min_wall_mm"),
            },
            reason=f"alpha rake moved 0 vertices within radius {radius_mm:.1f}mm along stroke (no ledger checkpoint written)",
        )

    _apply_vertex_coords_in_place(obj, new_coords)
    after, backoff_clamped = _backoff_mesh_for_wall_floor(obj, orig_co, target_delta, eff_floor)
    clamped = max(clamped, backoff_clamped)

    affected = 0
    max_disp_mm = 0.0
    verts_now = obj.data.vertices
    for idx, oco in orig_co.items():
        d_mm = (verts_now[idx].co - oco).length * 1000.0
        if d_mm > 1e-4:
            affected += 1
            max_disp_mm = max(max_disp_mm, d_mm)

    metrics = {
        "alpha_id": alpha.alpha_id,
        "alpha_sha256": alpha.png16_sha256,
        "alpha_mode": alpha.mode,
        "stroke_length_mm": round(total_len * 1000.0, 3),
        "tile_repeats": round(total_len / pitch_m, 2),
        "affected_verts": affected,
        "clamped_verts": clamped,
        "max_displacement_mm": round(max_disp_mm, 4),
        "seam_max_diff": alpha.seam_max_diff,
        "min_wall_floor_mm": eff_floor,
        "min_wall_after_mm": after.get("min_wall_mm"),
    }
    if affected == 0:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="sculpt_alpha_rake",
            accepted=False,
            rolled_back=True,
            checkpoint_id=None,
            proposal_state="no_op",
            before_audit=before,
            after_audit=before,
            metrics=metrics,
            reason=f"alpha rake moved 0 vertices within radius {radius_mm:.1f}mm along stroke (no ledger checkpoint written)",
        )
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"alpha rake {alpha.alpha_id[:20]}",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=eff_floor,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        metrics=metrics,
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        return SurgeryResult(
            ok=False,
            brush_kind="sculpt_alpha_rake",
            accepted=False,
            rolled_back=True,
            checkpoint_id=ckpt_id,
            proposal_state="rolled_back",
            before_audit=before,
            after_audit=after,
            metrics=metrics,
            reason=reason,
        )
    _discard_mesh_backup(backup)
    obj["atlas_proposal_state"] = "proposing"
    return SurgeryResult(
        ok=True,
        brush_kind="sculpt_alpha_rake",
        accepted=True,
        rolled_back=False,
        checkpoint_id=ckpt_id,
        proposal_state="proposing",
        before_audit=before,
        after_audit=after,
        metrics=metrics,
        reason="16-bit seamless alpha rake stroke verified with wall-floor guard",
    )


# ---------------------------------------------------------------------------
# 5. Uncertainty-Gated Multi-Candidate Forking (Weird / Ambiguous Prompts)
# ---------------------------------------------------------------------------

_EXPLICIT_TOOL_KEYWORDS: tuple[str, ...] = (
    "hollow",
    "drain",
    "keyed cut",
    "plane cut",
    "peg",
    "socket",
    "scar",
    "inspector",
    "auto-repair",
    "auto repair",
    "kitbash",
    "boss_rivet",
    "spike_stud",
    "lug_bracket",
    "alpha stamp",
    "alpha rake",
    "seamless rake",
    "clay",
    "crease",
    "pinch",
    "inflate",
    "flatten",
    "scrape",
    "smooth",
    "grab",
    "mask_thicken",
    "mask and thicken",
)

_POETIC_OR_AMBIGUOUS_CUES: tuple[str, ...] = (
    "melted",
    "gothic",
    "wax",
    "dripping",
    "rusty",
    "chunky",
    "cyber",
    "organic",
    "beat up",
    "dramatically",
    "squish",
    "crispy",
    "eldritch",
    "barnacle",
    "creeping",
    "ancient",
    "corrupted",
    "weathered",
    "gnarled",
    "molten",
    "weird",
    "vibe",
    "ethereal",
    "fossil",
    "grungy",
    "decayed",
    "baroque",
    "grotesque",
    "slime",
    "crusty",
)

_CONTRADICTION_MARKERS: tuple[str, ...] = (
    " but ",
    " yet ",
    " while keeping ",
    " while ",
    " mixed with ",
    " dripping off ",
    " creeping over ",
    "cyber-organic",
    "soft yet hard",
)


@dataclass(frozen=True)
class PromptAmbiguityAssessment:
    """Confidence and ambiguity signals deciding 1-candidate fast path vs multi-candidate fork."""

    prompt: str
    confidence: float
    should_fork: bool
    threshold: float
    explicit_cues: tuple[str, ...]
    ambiguous_cues: tuple[str, ...]
    contradiction_cues: tuple[str, ...]
    numeric_param_count: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["explicit_cues"] = list(self.explicit_cues)
        d["ambiguous_cues"] = list(self.ambiguous_cues)
        d["contradiction_cues"] = list(self.contradiction_cues)
        return d


@dataclass(frozen=True)
class OmniBrushCandidate:
    """One mechanically distinct candidate interpretation in a forked brush proposal."""

    slot: str  # "A" | "B" | "C"
    label: str
    mechanism_family: str  # "geometry_sculpt" | "sculpt_alpha" | "surgery_or_trellis"
    rationale: str
    program: OmniBrushProgram
    secondary_program: OmniBrushProgram | None = None
    inward: bool = False
    depth_mm: float = 2.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "label": self.label,
            "mechanism_family": self.mechanism_family,
            "rationale": self.rationale,
            "program": self.program.to_dict(),
            "secondary_program": self.secondary_program.to_dict() if self.secondary_program else None,
            "inward": self.inward,
            "depth_mm": self.depth_mm,
        }


@dataclass(frozen=True)
class OmniBrushForkProposal:
    """Result of uncertainty-gated brush compilation: 1 direct program OR 2-3 distinct candidates."""

    assessment: PromptAmbiguityAssessment
    forked: bool
    candidates: tuple[OmniBrushCandidate, ...]
    selector_actions: tuple[str, ...] = ("pick_A", "pick_B", "pick_C", "blend_AB", "discard")

    def to_dict(self) -> dict[str, Any]:
        return {
            "assessment": self.assessment.to_dict(),
            "forked": self.forked,
            "candidate_count": len(self.candidates),
            "candidates": [c.to_dict() for c in self.candidates],
            "selector_actions": list(self.selector_actions),
        }


def assess_brush_prompt_confidence(
    prompt: str,
    *,
    confidence_threshold: float = 0.85,
) -> PromptAmbiguityAssessment:
    """Score prompt clarity in [0, 1]; explicit technical commands >=0.85, weird/ambiguous <0.85."""
    raw = prompt.strip()
    low = f" {raw.lower()} "

    explicit = tuple(k for k in _EXPLICIT_TOOL_KEYWORDS if k in low)
    ambiguous = tuple(k for k in _POETIC_OR_AMBIGUOUS_CUES if k in low)
    contradictions = tuple(k.strip() for k in _CONTRADICTION_MARKERS if k in low)
    num_params = len(re.findall(r"[0-9]+(?:\.[0-9]+)?\s*(?:mm|%|deg)", low))

    # Start neutral and update deterministically from concrete structural cues
    score = 0.56
    if explicit:
        score += 0.30
    if num_params >= 1:
        score += 0.08
    if num_params >= 2:
        score += 0.04
    if re.search(r"\b(?:brush|radius|clearance|wall|floor|drain|cut|heal|repair|stamp|rake|symmetry)\b", low):
        score += 0.05

    # Smooth diminishing decay for poetic/metaphoric cues, contradictions, and vague verbs so
    # ambiguous prompts spread truthfully across ~0.16..0.58 rather than collapsing to a single floor.
    if ambiguous:
        score *= 0.77 ** len(ambiguous)
    if contradictions:
        score *= 0.76 ** len(contradictions)
    if not explicit and len(raw.split()) >= 3:
        score *= 0.82
    if any(p in low for p in (" make it ", " beat up ", " mess up ", " give it ", " look like ", " turn into ")):
        score *= 0.78

    confidence = round(max(0.10, min(0.99, score)), 4)
    should_fork = confidence < confidence_threshold
    if not should_fork:
        reason = f"high-confidence explicit tool command ({confidence:.2f} >= {confidence_threshold:.2f})"
    else:
        parts = []
        if ambiguous:
            parts.append(f"poetic/material cues={list(ambiguous[:4])}")
        if contradictions:
            parts.append(f"tension/contradiction={list(contradictions[:2])}")
        if not explicit:
            parts.append("no single explicit Blender operator named")
        reason = f"ambiguous/weird prompt ({confidence:.2f} < {confidence_threshold:.2f}): " + "; ".join(parts or ["under-specified intent"])

    return PromptAmbiguityAssessment(
        prompt=raw,
        confidence=confidence,
        should_fork=should_fork,
        threshold=confidence_threshold,
        explicit_cues=explicit,
        ambiguous_cues=ambiguous,
        contradiction_cues=contradictions,
        numeric_param_count=num_params,
        reason=reason,
    )


def compile_omni_brush_candidates(
    prompt: str,
    *,
    default_min_wall_mm: float = 1.2,
    confidence_threshold: float = 0.85,
    force_fork: bool = False,
) -> OmniBrushForkProposal:
    """Uncertainty-gated Omni-Brush compiler: 1 program on high confidence, 3 distinct forks when unsure or force_fork=True."""
    assessment = assess_brush_prompt_confidence(prompt, confidence_threshold=confidence_threshold)
    base_prog = compile_omni_brush_prompt(prompt, default_min_wall_mm=default_min_wall_mm)
    min_wall = max(1.2, base_prog.min_wall_floor_mm)

    if not force_fork and not assessment.should_fork:
        fam = (
            "sculpt_alpha"
            if base_prog.brush_kind == "sculpt_alpha"
            else (
                "surgery_or_trellis"
                if base_prog.brush_kind in ("hollow_drain", "keyed_cut_peg", "scar_heal", "inspector_repair", "kitbash_stamp", "masked_trellis_weld")
                else "geometry_sculpt"
            )
        )
        cand = OmniBrushCandidate(
            slot="A",
            label=f"Direct: {base_prog.brush_kind}",
            mechanism_family=fam,
            rationale=assessment.reason,
            program=base_prog,
            inward=base_prog.brush_kind in ("crease", "flatten", "scrape", "sculpt"),
            depth_mm=2.0,
        )
        return OmniBrushForkProposal(
            assessment=assessment,
            forked=False,
            candidates=(cand,),
            selector_actions=("pick_A", "discard"),
        )

    low = prompt.lower()
    # Candidate A: Mechanically grounded Sculpt / Geometry Brush Combo
    if any(w in low for w in ("squish", "clay", "crispy", "armor")):
        prog_a1 = OmniBrushProgram(
            brush_kind="clay", raw_prompt=prompt, radius_mm=8.5, strength=0.65, falloff="SMOOTH", min_wall_floor_mm=min_wall
        )
        prog_a2 = OmniBrushProgram(
            brush_kind="pinch", raw_prompt=prompt, radius_mm=5.5, strength=0.75, falloff="SHARP", min_wall_floor_mm=min_wall
        )
        a_label = "A: Sculpt Combo (Clay + Pinch Edge)"
        a_rat = "Soft organic clay volume build paired with sharp pinch ridge to keep armor edges crisp"
        a_inward, a_depth = False, 2.2
    elif any(w in low for w in ("beat up", "cape", "battle", "slash", "tear", "scar")):
        prog_a1 = OmniBrushProgram(
            brush_kind="crease", raw_prompt=prompt, radius_mm=6.5, strength=0.80, falloff="SHARP", min_wall_floor_mm=min_wall
        )
        prog_a2 = OmniBrushProgram(
            brush_kind="grab", raw_prompt=prompt, radius_mm=8.0, strength=0.60, falloff="SMOOTH", min_wall_floor_mm=min_wall
        )
        a_label = "A: Sculpt Combo (Crease + Tattered Grab)"
        a_rat = "Deep battle-damage creases plus directional cloth tatter pull (wall-guarded >=1.2mm)"
        a_inward, a_depth = True, 2.0
    elif any(w in low for w in ("melted", "wax", "dripping", "molten")):
        prog_a1 = OmniBrushProgram(
            brush_kind="inflate", raw_prompt=prompt, radius_mm=7.5, strength=0.70, falloff="SPHERE", min_wall_floor_mm=min_wall
        )
        prog_a2 = OmniBrushProgram(
            brush_kind="grab", raw_prompt=prompt, radius_mm=6.5, strength=0.65, falloff="SMOOTH", min_wall_floor_mm=min_wall
        )
        a_label = "A: Sculpt Combo (Inflate Bulge + Drip Drag)"
        a_rat = "Swollen wax pool buildup dragged downward into molten drip lobes"
        a_inward, a_depth = False, 2.2
    elif any(w in low for w in ("chunky", "cyber", "28mm")):
        prog_a1 = OmniBrushProgram(
            brush_kind="mask_thicken", raw_prompt=prompt, radius_mm=8.5, strength=0.75, falloff="SMOOTH", min_wall_floor_mm=max(1.4, min_wall)
        )
        prog_a2 = OmniBrushProgram(
            brush_kind="flatten", raw_prompt=prompt, radius_mm=7.0, strength=0.65, falloff="SHARP", min_wall_floor_mm=max(1.4, min_wall)
        )
        a_label = "A: Sculpt Combo (Mask+Thicken + Bevel Flatten)"
        a_rat = "Heroic 28mm chunky armor plate extrusion with crisply planed cyber facets"
        a_inward, a_depth = False, 2.4
    else:
        prog_a1 = OmniBrushProgram(
            brush_kind="inflate", raw_prompt=prompt, radius_mm=7.0, strength=0.65, falloff="SMOOTH", min_wall_floor_mm=min_wall
        )
        prog_a2 = OmniBrushProgram(
            brush_kind="crease", raw_prompt=prompt, radius_mm=5.0, strength=0.70, falloff="SHARP", min_wall_floor_mm=min_wall
        )
        a_label = "A: Sculpt Combo (Inflate + Crease Relief)"
        a_rat = "Organic swollen volume accented by sharp carved relief seams"
        a_inward, a_depth = False, 2.0

    cand_a = OmniBrushCandidate(
        slot="A",
        label=a_label,
        mechanism_family="geometry_sculpt",
        rationale=a_rat,
        program=prog_a1,
        secondary_program=prog_a2,
        inward=a_inward,
        depth_mm=a_depth,
    )

    # Candidate B: 16-bit Synthesized Sculpt Alpha (Mode B Rake for continuous/creeping/dripping, Mode A Stamp otherwise)
    use_rake = any(w in low for w in ("dripping", "creeping", "cape", "cyber", "rusty", "barnacle", "chain"))
    alpha_mode = "rake" if use_rake else "stamp"
    alpha_mid = 0.5 if any(w in low for w in ("beat up", "rusty", "cracked", "gothic", "ancient", "crispy")) else 0.0
    prog_b = OmniBrushProgram(
        brush_kind="sculpt_alpha",
        raw_prompt=prompt,
        radius_mm=12.5,
        strength=0.80,
        falloff="SMOOTH",
        min_wall_floor_mm=min_wall,
        alpha_prompt=prompt,
        alpha_mode=alpha_mode,
        alpha_midlevel=alpha_mid,
        alpha_mapping="TILED" if use_rake else "ANCHORED",
    )
    cand_b = OmniBrushCandidate(
        slot="B",
        label=f"B: 16-bit Alpha ({'Seamless Rake' if use_rake else 'Zero-Border Stamp'})",
        mechanism_family="sculpt_alpha",
        rationale=f"Synthesizes 16-bit {alpha_mode} surface relief heightfield (midlevel={alpha_mid}) with wall guard >={min_wall}mm",
        program=prog_b,
        inward=False,
        depth_mm=2.4,
    )

    # Candidate C: Structural Surgery / Kitbash Stamp-Weld / Masked TRELLIS Weld
    if any(w in low for w in ("barnacle", "spike", "gothic", "eldritch", "rusty")):
        stamp_prim = "spike_stud"
        c_label = "C: Kitbash Weld (Manifold Spike/Barnacle Cluster)"
    elif any(w in low for w in ("cyber", "armor", "crispy", "chunky")):
        stamp_prim = "lug_bracket"
        c_label = "C: Kitbash Weld (Manifold Cyber Armor Lugs)"
    else:
        stamp_prim = "boss_rivet"
        c_label = "C: Kitbash Weld (Manifold Relief Studs)"

    prog_c = OmniBrushProgram(
        brush_kind="kitbash_stamp",
        raw_prompt=prompt,
        radius_mm=3.6,
        strength=0.80,
        falloff="CONSTANT",
        min_wall_floor_mm=min_wall,
        stamp_primitive=stamp_prim,
        trellis_prompt=prompt,
    )
    cand_c = OmniBrushCandidate(
        slot="C",
        label=c_label,
        mechanism_family="surgery_or_trellis",
        rationale=f"Exact Manifold boolean-welded 3D {stamp_prim} structural geometry (also swappable with Local TRELLIS Weld)",
        program=prog_c,
        inward=False,
        depth_mm=2.5,
    )

    return OmniBrushForkProposal(
        assessment=assessment,
        forked=True,
        candidates=(cand_a, cand_b, cand_c),
        selector_actions=("pick_A", "pick_B", "pick_C", "blend_AB", "discard"),
    )


def apply_fork_candidate_to_patch(
    obj: Any,
    candidate: OmniBrushCandidate,
    *,
    stroke_points_world: list[tuple[float, float, float]],
    alpha_library_dir: str | Path,
    seed: int = 42,
    ledger: AtlasVerifiedLedger | None = None,
) -> dict[str, Any]:
    """Execute one forked candidate (A/B/C) live on a Blender mesh patch and return verified metrics."""
    center = stroke_points_world[len(stroke_points_world) // 2]
    if candidate.mechanism_family == "geometry_sculpt":
        r1 = apply_wall_guarded_sculpt_stroke(
            obj,
            stroke_points_world=stroke_points_world,
            program=candidate.program,
            inward=candidate.inward,
            depth_mm=candidate.depth_mm,
            ledger=ledger,
        )
        r2 = None
        if candidate.secondary_program is not None:
            sec_pts = stroke_points_world
            drag_vec = None
            if candidate.secondary_program.brush_kind == "grab":
                drag_vec = (0.0, -0.0045, 0.0020)
            r2 = apply_wall_guarded_sculpt_stroke(
                obj,
                stroke_points_world=sec_pts,
                program=candidate.secondary_program,
                inward=(candidate.secondary_program.brush_kind in ("crease", "flatten", "scrape")),
                depth_mm=max(1.2, candidate.depth_mm * 0.75),
                drag_vector_world=drag_vec,
                ledger=ledger,
            )
        final_res = r2 or r1
        return {
            "slot": candidate.slot,
            "label": candidate.label,
            "mechanism_family": candidate.mechanism_family,
            "ok": bool(r1.ok and (r2.ok if r2 else True)),
            "primary_metrics": r1.metrics,
            "secondary_metrics": r2.metrics if r2 else None,
            "after_audit": final_res.after_audit,
            "checkpoint_id": final_res.checkpoint_id,
        }

    if candidate.mechanism_family == "sculpt_alpha":
        alpha, prov = synthesize_or_convert_sculpt_alpha(
            prompt=candidate.program.alpha_prompt or candidate.program.raw_prompt,
            alpha_library_dir=alpha_library_dir,
            mode=candidate.program.alpha_mode,
            midlevel=candidate.program.alpha_midlevel,
            client=None,
            prefer_neural_ipc=False,
            size=128,
            seed=seed,
            ledger=ledger,
        )
        bind_sculpt_alpha_to_blender_brush(alpha, brush_name=f"AtlasFork_{candidate.slot}")
        if alpha.mode == "rake" and len(stroke_points_world) >= 2:
            res = apply_sculpt_alpha_rake_stroke(
                obj,
                alpha=alpha,
                stroke_points_world=stroke_points_world,
                radius_mm=candidate.program.radius_mm,
                tile_pitch_mm=11.0,
                amplitude_mm=candidate.depth_mm,
                min_wall_floor_mm=candidate.program.min_wall_floor_mm,
                ledger=ledger,
            )
        else:
            res = apply_sculpt_alpha_stamp(
                obj,
                alpha=alpha,
                center_world=center,
                radius_mm=candidate.program.radius_mm,
                amplitude_mm=candidate.depth_mm,
                min_wall_floor_mm=candidate.program.min_wall_floor_mm,
                ledger=ledger,
            )
        return {
            "slot": candidate.slot,
            "label": candidate.label,
            "mechanism_family": candidate.mechanism_family,
            "ok": bool(res.ok),
            "alpha_id": alpha.alpha_id,
            "alpha_mode": alpha.mode,
            "metrics": res.metrics,
            "after_audit": res.after_audit,
            "checkpoint_id": res.checkpoint_id,
        }

    # Candidate C: Structural Kitbash Stamp-Weld with prompt-specific 3D cluster layout & orientations
    low_c = candidate.program.raw_prompt.lower()
    cx, cy, cz = center
    if any(w in low_c for w in ("barnacle", "eldritch", "coral")):
        # Dense asymmetric creeping cluster of 6 varied-radius tapered spikes/calices
        stamps = [
            ((cx - 0.011, cy - 0.005, cz), (-0.18, -0.10, 0.98), 3.6, "spike_stud"),
            ((cx - 0.005, cy + 0.002, cz), (0.08, 0.12, 0.99), 4.2, "spike_stud"),
            ((cx + 0.002, cy - 0.004, cz), (-0.12, 0.16, 0.98), 3.0, "spike_stud"),
            ((cx + 0.007, cy + 0.004, cz), (0.20, -0.08, 0.97), 3.8, "spike_stud"),
            ((cx + 0.012, cy + 0.001, cz), (0.24, 0.12, 0.96), 2.5, "spike_stud"),
            ((cx - 0.001, cy + 0.007, cz), (-0.06, 0.22, 0.97), 2.8, "boss_rivet"),
        ]
    elif any(w in low_c for w in ("cyber", "chunky", "28mm")):
        # Heroic stepped cyber-armor rib lugs + countersunk flanking rivets
        stamps = [
            ((cx - 0.009, cy, cz), (0.0, 0.0, 1.0), 4.5, "lug_bracket"),
            ((cx, cy + 0.002, cz), (0.0, 0.0, 1.0), 5.2, "lug_bracket"),
            ((cx + 0.009, cy, cz), (0.0, 0.0, 1.0), 4.5, "lug_bracket"),
            ((cx - 0.009, cy - 0.008, cz), (0.0, -0.12, 0.99), 2.4, "boss_rivet"),
            ((cx + 0.009, cy - 0.008, cz), (0.0, -0.12, 0.99), 2.4, "boss_rivet"),
        ]
    elif any(w in low_c for w in ("wax", "drip", "melted")):
        # Dripping asymmetric molten wax bead cascade running down -Y
        stamps = [
            ((cx - 0.008, cy + 0.006, cz), (0.0, -0.15, 0.99), 3.8, "boss_rivet"),
            ((cx - 0.006, cy - 0.002, cz), (0.0, -0.25, 0.97), 3.0, "boss_rivet"),
            ((cx + 0.001, cy + 0.004, cz), (0.0, -0.18, 0.98), 4.4, "boss_rivet"),
            ((cx + 0.002, cy - 0.006, cz), (0.0, -0.30, 0.95), 2.6, "spike_stud"),
            ((cx + 0.009, cy + 0.002, cz), (0.10, -0.20, 0.97), 3.4, "boss_rivet"),
        ]
    elif any(w in low_c for w in ("squish", "crispy", "armor")):
        # Crisp paired diagonal armored shoulder plates + corner rivets
        stamps = [
            ((cx - 0.007, cy + 0.003, cz), (-0.15, 0.0, 0.99), 4.8, "lug_bracket"),
            ((cx + 0.007, cy - 0.003, cz), (0.15, 0.0, 0.99), 4.8, "lug_bracket"),
            ((cx, cy, cz), (0.0, 0.0, 1.0), 3.2, "boss_rivet"),
        ]
    else:
        # Battle-repaired cape clasps + staggered spiked studs
        stamps = [
            ((cx - 0.010, cy + 0.004, cz), (-0.12, 0.0, 0.99), 3.8, "boss_rivet"),
            ((cx, cy - 0.003, cz), (0.0, -0.10, 0.99), 4.4, "lug_bracket"),
            ((cx + 0.010, cy + 0.004, cz), (0.12, 0.0, 0.99), 3.8, "boss_rivet"),
            ((cx - 0.004, cy + 0.007, cz), (0.0, 0.14, 0.99), 2.6, "spike_stud"),
        ]
    last_res = None
    for pt, norm_w, r_mm, prim in stamps:
        last_res = brush_kitbash_stamp_weld(
            obj,
            stamp_location_world=pt,
            stamp_normal_world=norm_w,
            stamp_radius_mm=r_mm,
            stamp_primitive=prim,
            ledger=ledger,
        )
    assert last_res is not None
    return {
        "slot": candidate.slot,
        "label": candidate.label,
        "mechanism_family": candidate.mechanism_family,
        "ok": bool(last_res.ok),
        "stamp_count": len(stamps),
        "metrics": last_res.metrics,
        "after_audit": last_res.after_audit,
        "checkpoint_id": last_res.checkpoint_id,
    }


def apply_fork_selection(
    obj: Any,
    proposal: OmniBrushForkProposal,
    *,
    action: str,  # "pick_A" | "pick_B" | "pick_C" | "blend_AB" | "discard"
    stroke_points_world: list[tuple[float, float, float]],
    alpha_library_dir: str | Path,
    seed: int = 42,
    ledger: AtlasVerifiedLedger | None = None,
) -> dict[str, Any]:
    """Commit Pick A/B/C, Blend A+B, or non-destructive Discard on a target mesh with Verified Ledger."""
    before = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    by_slot = {c.slot: c for c in proposal.candidates}

    if action == "discard":
        # Original target mesh is never mutated during /fork previews; leave geometry & ALL attributes 100% untouched
        # and write ZERO ledger checkpoints for a non-mutating discard!
        after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
        restored_exact = after["geometry_sha256"] == before["geometry_sha256"]
        obj["atlas_proposal_state"] = "rolled_back"
        return {
            "action": "discard",
            "ok": restored_exact,
            "restored_exact": restored_exact,
            "mesh_untouched": True,
            "before_sha256": before["geometry_sha256"],
            "after_sha256": after["geometry_sha256"],
            "after_audit": after,
        }

    snap = _snapshot_mesh(obj)
    backup = _clone_mesh_backup(obj)

    if action == "blend_AB":
        assert "A" in by_slot and "B" in by_slot, "blend_AB requires candidates A and B"
        res_a = apply_fork_candidate_to_patch(
            obj, by_slot["A"], stroke_points_world=stroke_points_world, alpha_library_dir=alpha_library_dir, seed=seed, ledger=None
        )
        res_b = apply_fork_candidate_to_patch(
            obj, by_slot["B"], stroke_points_world=stroke_points_world, alpha_library_dir=alpha_library_dir, seed=seed, ledger=None
        )
        after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
        extra_fail: list[str] = []
        if not res_a["ok"]:
            extra_fail.append("candidate A failed")
        if not res_b["ok"]:
            extra_fail.append("candidate B failed")
        if after["geometry_sha256"] == before["geometry_sha256"]:
            extra_fail.append("blend_AB produced zero geometry change")
        ok, ckpt_id, reason = _commit_surgery_ledger(
            ledger,
            label=f"fork blend A+B ({proposal.assessment.prompt[:26]})",
            before_audit=before,
            after_audit=after,
            min_wall_floor_mm=HARD_MIN_WALL_FLOOR_MM,
            obj=obj,
            pre_snapshot=snap,
            pre_backup=backup,
            extra_failures=extra_fail,
            metrics={"composition_mode": "sequential_A_then_B_patch_application", "part_A": res_a.get("primary_metrics"), "part_B": res_b.get("metrics")},
        )
        if not ok:
            _restore_mesh_backup(obj, backup)
        else:
            _discard_mesh_backup(backup)
        return {
            "action": "blend_AB",
            "composition_mode": "sequential_A_then_B_patch_application",
            "ok": ok,
            "checkpoint_id": ckpt_id,
            "reason": reason,
            "part_A": res_a,
            "part_B": res_b,
            "after_audit": after,
        }

    slot = action.replace("pick_", "").strip().upper()
    assert slot in by_slot, f"Unknown selection action {action!r}"
    res = apply_fork_candidate_to_patch(
        obj, by_slot[slot], stroke_points_world=stroke_points_world, alpha_library_dir=alpha_library_dir, seed=seed, ledger=None
    )
    after = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
    extra_fail = [] if res["ok"] else [f"candidate {slot} failed"]
    ok, ckpt_id, reason = _commit_surgery_ledger(
        ledger,
        label=f"fork keep {slot} ({proposal.assessment.prompt[:26]})",
        before_audit=before,
        after_audit=after,
        min_wall_floor_mm=HARD_MIN_WALL_FLOOR_MM,
        obj=obj,
        pre_snapshot=snap,
        pre_backup=backup,
        extra_failures=extra_fail,
        metrics={"slot": slot, "candidate_label": by_slot[slot].label},
    )
    if not ok:
        _restore_mesh_backup(obj, backup)
        res["ok"] = False
    else:
        _discard_mesh_backup(backup)
    return {"action": action, "slot": slot, "ok": bool(ok), "checkpoint_id": ckpt_id, "reason": reason, "result": res, "after_audit": after}
