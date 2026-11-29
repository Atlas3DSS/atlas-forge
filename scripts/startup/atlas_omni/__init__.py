# SPDX-License-Identifier: GPL-2.0-or-later
"""Built-in Atlas Forge (Built on Blender) startup package — v1.1 Zero-Chrome Creative Mode,
Interactive Prompt/Mic & Sketch HUD, Lit Hero Startup Scene, Omni IPC, Verified Ledger, Bridges.

Auto-loaded by Blender from scripts/startup/atlas_omni/.
Consumes the shared atlas-creative-ui/v1.1 schema with 100% user-customizable overrides via
atlas_ui.user.json. At rest in Creative Mode, every pixel outside the floating Prompt/Mic Omni
Input bar is the user's 3D viewport. Pressing Ctrl+F10 restores 100% of classic Blender untouched.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import time
import uuid

import bpy

from . import atlas_tokens
from .cross_app_bridges import deliver_to_dragonfruit_handoff, deliver_to_godot_bridge
from .free_camera import (
    apply_free_camera_state,
    bootstrap_free_camera_from_prefs,
    level_view3d_horizon,
    load_free_camera_prefs,
    remove_meshmixer_keymaps,
)
from .geometry_audit import audit_bmesh_object, compute_turntable_poses, repair_bmesh_object, score_geometry_audit
from .hero_scene import build_atlas_hero_scene
from .ipc_client import AtlasIngineClient, IngineHealth, TrellisResult
from .omni_brush import (
    HARD_MIN_WALL_FLOOR_MM,
    OmniBrushProgram,
    _clone_mesh_backup,
    _commit_surgery_ledger,
    _discard_mesh_backup,
    _ensure_object_uuid,
    _restore_mesh,
    _restore_mesh_backup,
    _save_full_snapshot_to_ledger,
    _snapshot_mesh,
    apply_fork_candidate_to_patch,
    apply_fork_selection,
    apply_sculpt_alpha_rake_stroke,
    apply_sculpt_alpha_stamp,
    apply_wall_guarded_sculpt_stroke,
    bind_sculpt_alpha_to_blender_brush,
    brush_hollow_and_drain,
    brush_inspector_auto_repair,
    brush_keyed_cut_and_peg,
    brush_kitbash_stamp_weld,
    brush_local_masked_trellis_weld,
    brush_support_scar_heal,
    compile_omni_brush_candidates,
    compile_omni_brush_prompt,
    compute_mesh_diagnostics,
    ensure_baseline_checkpoint,
    restore_mesh_from_checkpoint,
    synthesize_or_convert_sculpt_alpha,
)
from .trellis_slot import AtlasTrellisSlot, BlenderMeshAdapter, TrellisBuildPlan
from .verified_ledger import AtlasVerifiedLedger

PKG_DIR = Path(__file__).resolve().parent
BUNDLED_SCHEMA = PKG_DIR / "data" / "atlas_ui_schema.json"
HIDE_VIEW3D_PROPS = (
    "show_region_header",
    "show_region_tool_header",
    "show_region_toolbar",
    "show_region_ui",
    "show_region_hud",
    "show_region_asset_shelf",
)

_TOK: dict = {}
_DRAW_HANDLE = None
_KEYMAPS: list = []
_FONTS = {"ui": 0, "mono": 0}
_ENGINE_STATUS = "offline"

# Live interactive Omni Input state (zero chrome at rest)
_OMNI_STATE: dict = {
    "mode": "idle",  # idle | focused | listening | working | proposing | failed
    "draft": "",
    "working_label": "",
    "receipt": None,  # {"seq": int, "label": str, "state": str, "until": float}
    "error_msg": "",
    "sketch_strokes": [],  # list[list[tuple[float, float]]]
    "sketch_strokes_world": [],  # optional pre-projected 3D world strokes list[tuple[float, float, float]]
    "active_fork": None,  # {"object_name": str, "proposal": OmniBrushForkProposal, "stroke_points_world": ..., "preview_objects": list[str], "snapshot": dict}
    "last_cut": None,  # {"source_name": str, "created_objects": list[str], "cut_checkpoint_id": str}
    "last_op_ok": True,
    "last_op_reason": "",
    "last_checkpoint_id": None,
    "last_omni_rect": (0.0, 0.0, 0.0, 0.0),  # (x, y, w, h)
    "last_mic_rect": (0.0, 0.0, 0.0, 0.0),
    "async_queue": queue.Queue(),
    "cancel_flag": False,
}

_UNTITLED_SESSION_ID: str = uuid.uuid4().hex[:8]
_LAST_UNTITLED_LEDGER_DIR: Path | None = None


def _resolve_schema_path() -> Path:
    env_root = os.environ.get("ATLAS_UI_ROOT")
    if env_root:
        candidate = Path(env_root) / "atlas_ui_schema.json"
        if candidate.is_file():
            return candidate
    if BUNDLED_SCHEMA.is_file():
        return BUNDLED_SCHEMA
    return BUNDLED_SCHEMA


def _load_fonts() -> None:
    """Load Noto UI/mono fonts into BLF (safe to re-call after ThemeStyle XML reloads)."""
    if bpy.app.background:
        return
    import blf

    font_dirs = [
        PKG_DIR / "fonts",
        Path.home() / ".local/share/atlas/fonts",
        Path.home() / ".local/share/fonts/noto-core",
        Path("/usr/share/fonts/truetype/noto"),
    ]
    for key, fname in (("ui", "NotoSans-Regular.ttf"), ("mono", "NotoSansMono-Regular.ttf")):
        loaded = 0
        for d in font_dirs:
            fp = d / fname
            if fp.is_file():
                fid = blf.load(str(fp))
                if fid >= 0:
                    loaded = fid
                    break
        _FONTS[key] = loaded


def load_tokens() -> tuple[dict, list[str]]:
    global _TOK
    schema_path = _resolve_schema_path()
    atlas_tokens.SCHEMA = str(schema_path)

    user_file_name = "atlas_ui.user.json"
    user_cfg_dir = bpy.utils.user_resource("CONFIG")
    user_override = Path(user_cfg_dir) / "atlas" / user_file_name if user_cfg_dir else None
    blend_fp = getattr(bpy.data, "filepath", "")
    proj_override = (Path(blend_fp).parent / user_file_name) if blend_fp else None

    _TOK, problems = atlas_tokens.resolve(
        user=str(user_override) if user_override and user_override.is_file() else None,
        project=str(proj_override) if proj_override and proj_override.is_file() else None,
        surface="blender",
    )
    for p in problems:
        print("Atlas UI:", p)

    _load_fonts()
    return _TOK, problems


def apply_atlas_theme() -> bool:
    """Apply shipped native Blender 5.2.5 LTS Atlas_Dark.xml theme preset."""
    try:
        import _rna_xml as rna_xml
    except ImportError:
        import rna_xml  # type: ignore[no-redef]

    candidates = [
        Path(bpy.utils.resource_path("LOCAL")) / "scripts/presets/interface_theme/Atlas_Dark.xml",
        PKG_DIR.parent.parent / "presets/interface_theme/Atlas_Dark.xml",
        Path.home() / ".local/share/atlas/themes/Atlas_Dark.xml",
    ]
    for xml_path in candidates:
        if xml_path.is_file():
            try:
                rna_xml.xml_file_run(
                    bpy.context,
                    str(xml_path),
                    (("preferences.themes[0]", "Theme"), ("preferences.ui_styles[0]", "ThemeStyle")),
                )
                # Loading ThemeStyle triggers Blender font re-init which unloads custom BLF IDs.
                _load_fonts()
                return True
            except Exception as exc:
                print(f"Atlas UI: failed applying {xml_path}: {exc}")
    return False


def _project_ledger_dir() -> Path:
    """Resolve per-file Verified Ledger directory (isolated per .blend file stem; migrates on first save)."""
    global _LAST_UNTITLED_LEDGER_DIR
    env_dir = os.environ.get("ATLAS_LEDGER_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    fp = getattr(bpy.data, "filepath", "")
    if fp:
        p = Path(fp).resolve()
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", p.stem).strip("._-") or "blend"
        return p.parent / f".atlas_ledger_{safe_stem}"
    d = Path(bpy.app.tempdir or "/tmp") / f"atlas_untitled_ledger_{_UNTITLED_SESSION_ID}"
    _LAST_UNTITLED_LEDGER_DIR = d
    return d


@bpy.app.handlers.persistent
def _on_save_post(_dummy=None) -> None:
    """Migrate unsaved-session temp ledger into the newly saved .blend file's per-file ledger on first save."""
    global _LAST_UNTITLED_LEDGER_DIR
    if os.environ.get("ATLAS_LEDGER_DIR", "").strip():
        return
    fp = getattr(bpy.data, "filepath", "")
    if not fp or _LAST_UNTITLED_LEDGER_DIR is None:
        return
    src = _LAST_UNTITLED_LEDGER_DIR
    if not (src / "ledger.sqlite").is_file():
        return
    dest = _project_ledger_dir()
    if dest == src:
        return
    if not (dest / "ledger.sqlite").is_file():
        try:
            shutil.copytree(src, dest, dirs_exist_ok=True)
        except Exception as exc:
            print(f"Atlas UI: failed migrating untitled ledger to {dest}: {exc}")
            return
    _LAST_UNTITLED_LEDGER_DIR = None


@bpy.app.handlers.persistent
def _sync_ledger_head_on_undo_redo(_dummy=None) -> None:
    """Keep Verified Ledger head consistent with the active mesh after Blender Ctrl+Z / Ctrl+Shift+Z."""
    ldir = _project_ledger_dir()
    if not (ldir / "ledger.sqlite").is_file():
        return
    ctx = getattr(bpy, "context", None)
    obj = getattr(ctx, "active_object", None) if ctx is not None else None
    if obj is None or obj.type != "MESH":
        obj = next((o for o in bpy.data.objects if o.type == "MESH" and o.get("atlas_object_uuid")), None)
    if obj is None or obj.type != "MESH":
        return
    try:
        cur_audit = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
        cur_sha = str(cur_audit.get("geometry_sha256") or "")
        cur_uid = str(obj.get("atlas_object_uuid") or "").strip()
        if len(cur_sha) != 64:
            return
        with AtlasVerifiedLedger(ldir) as ledger:
            head = ledger.get_head()
            if head is not None and head.get("scene_sha256") == cur_sha:
                return
            candidates = []
            for ck in ledger.list_checkpoints():
                if ck.get("verification") not in ("verified", "unverified"):
                    continue
                if ck.get("scene_sha256") != cur_sha:
                    continue
                vr = ck.get("verification_report") or {}
                c_uid = str(vr.get("object_uuid") or "").strip()
                c_name = str(vr.get("object_name") or "").strip()
                if cur_uid and c_uid and c_uid != cur_uid:
                    continue
                if not cur_uid and c_name and c_name != obj.name:
                    continue
                candidates.append(ck)
            if candidates:
                head_seq = int(head["sequence"]) if head is not None else 999999999
                earlier = [c for c in candidates if int(c["sequence"]) < head_seq]
                chosen = earlier[-1] if earlier else candidates[-1]
                ledger.move_head(chosen["id"])
                _OMNI_STATE["last_checkpoint_id"] = chosen["id"]
                _OMNI_STATE["mode"] = "idle"
                _OMNI_STATE["active_fork"] = None
                _OMNI_STATE["last_cut"] = None
    except Exception:
        pass


def _project_uuid() -> str:
    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return "default"
    if not scene.get("atlas_project_uuid"):
        scene["atlas_project_uuid"] = str(uuid.uuid4())
    return str(scene["atlas_project_uuid"])


def _ledger_checkpoints_for_hud(limit: int = 8) -> list[tuple[int, str, str, bool]]:
    ldir = _project_ledger_dir()
    db = ldir / "ledger.sqlite"
    if not db.is_file():
        return []
    try:
        with AtlasVerifiedLedger(ldir) as ledger:
            head = ledger.get_head()
            head_seq = head["sequence"] if head else -1
            rows = ledger.list_checkpoints()[-limit:]
            return [(r["sequence"], r["label"], r["verification"], r["sequence"] == head_seq) for r in rows]
    except Exception:
        return []


def _col(hex_str: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    return tuple(int(hex_str[i : i + 2], 16) / 255.0 for i in (1, 3, 5)) + (alpha,)


_SHADOW_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)(?:px)?\s+(-?\d+(?:\.\d+)?)(?:px)?\s+(\d+(?:\.\d+)?)(?:px)?"
    r"\s+rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9.]+)\s*\)\s*$",
    re.IGNORECASE,
)


def _parse_css_shadow(spec: str | None) -> tuple[float, float, float, tuple[float, float, float, float]] | None:
    """Parse CSS box-shadow ('0 8px 32px rgba(0,0,0,0.55)') into (dx, dy, blur, rgba)."""
    if not spec or str(spec).strip().lower() == "none":
        return None
    m = _SHADOW_RE.match(str(spec))
    if not m:
        return None
    dx, dy, blur = float(m.group(1)), float(m.group(2)), float(m.group(3))
    r, g, b, a = int(m.group(4)) / 255.0, int(m.group(5)) / 255.0, int(m.group(6)) / 255.0, float(m.group(7))
    if blur <= 0.0 or a <= 0.0:
        return None
    return (dx, dy, blur, (r, g, b, a))


def _tag_all_redraws() -> None:
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            area.tag_redraw()


def _resolve_omni_target(context, obj) -> tuple[tuple[float, float, float], list[tuple[float, float, float]] | None, str]:
    """Resolve world-space target coordinates for typed Omni Input commands.

    Priority:
      1. Explicit 3D world sketch strokes (`_OMNI_STATE["sketch_strokes_world"]`).
      2. Active 2D D-sketch viewport stroke raycast onto `obj` via the active VIEW_3D.
      3. Blender 3D Cursor (`context.scene.cursor.location`) — NEVER silently forced to obj.location!
    """
    from mathutils import Vector

    world_pts = _OMNI_STATE.get("sketch_strokes_world") or []
    if world_pts:
        pts = [tuple(float(c) for c in p) for p in world_pts]
        _OMNI_STATE["sketch_strokes_world"] = []
        return pts[len(pts) // 2], pts, "d_sketch_world"

    strokes_2d = _OMNI_STATE.get("sketch_strokes") or []
    if strokes_2d:
        last_stroke = list(strokes_2d[-1])
        # Clear consumed D-sketch strokes so subsequent commands never reuse a stale stroke
        _OMNI_STATE["sketch_strokes"] = []
        win = getattr(context, "window", None)
        v3d = _largest_view3d(win) if win is not None else None
        region = next((r for r in v3d.regions if r.type == "WINDOW"), None) if v3d is not None else None
        rv3d = v3d.spaces.active.region_3d if v3d is not None else None
        if region is not None and rv3d is not None:
            try:
                from bpy_extras import view3d_utils

                inv_m = obj.matrix_world.inverted()
                hit_pts: list[tuple[float, float, float]] = []
                for x2d, y2d in last_stroke:
                    ray_orig = view3d_utils.region_2d_to_origin_3d(region, rv3d, (x2d, y2d))
                    ray_dir = view3d_utils.region_2d_to_vector_3d(region, rv3d, (x2d, y2d))
                    orig_l = inv_m @ ray_orig
                    dir_l = (inv_m.to_3x3() @ ray_dir).normalized()
                    hit, loc_l, _norm_l, _idx = obj.ray_cast(orig_l, dir_l)
                    if hit:
                        w_loc = obj.matrix_world @ loc_l
                        hit_pts.append((float(w_loc.x), float(w_loc.y), float(w_loc.z)))
                if hit_pts:
                    return hit_pts[len(hit_pts) // 2], hit_pts, "d_sketch_raycast"
            except Exception:
                pass

    cur = getattr(getattr(context, "scene", None), "cursor", None)
    if cur is not None:
        loc = tuple(float(c) for c in cur.location)
        return loc, None, "3d_cursor"
    return tuple(float(c) for c in obj.location), None, "object_origin"


def _project_alpha_library_dir() -> Path:
    d = _project_ledger_dir() / "alphas"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cleanup_active_fork_previews() -> None:
    af = _OMNI_STATE.get("active_fork")
    if not af:
        return
    orig_name = af.get("object_name")
    for name in list(af.get("preview_objects") or []):
        pobj = bpy.data.objects.get(name)
        if pobj is not None:
            mesh = pobj.data if pobj.type == "MESH" else None
            bpy.data.objects.remove(pobj, do_unlink=True)
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh, do_unlink=True)
    if orig_name:
        orig = bpy.data.objects.get(orig_name)
        if orig is not None:
            try:
                orig.select_set(True)
                bpy.context.view_layer.objects.active = orig
            except Exception:
                pass


def _execute_local_prompt(prompt: str, context) -> tuple[bool, str]:
    """Handle instant built-in creative intents + slash commands without blocking on network."""
    text = prompt.strip()
    low = text.lower()
    if not text:
        return False, ""

    _OMNI_STATE["last_op_ok"] = True
    _OMNI_STATE["last_op_reason"] = ""

    if low in ("/power", "/all tools", "all tools", "power user", "show all tools"):
        bpy.ops.atlas.mode_toggle()
        return True, _OMNI_STATE.get("last_op_reason") or "switched to all tools"
    if low in ("/history", "show my history", "history", "ledger"):
        bpy.ops.atlas.ledger_toggle()
        return True, _OMNI_STATE.get("last_op_reason") or "toggled verified ledger"
    if low in ("/hero", "reset hero", "load hero"):
        bpy.ops.atlas.load_hero_scene()
        return True, _OMNI_STATE.get("last_op_reason") or "loaded hero scene"
    if low in ("/audit", "audit", "check mesh"):
        bpy.ops.atlas.audit_mesh()
        return True, _OMNI_STATE.get("last_op_reason") or "audited active mesh"
    if low in ("/repair", "repair", "fix mesh", "make manifold"):
        bpy.ops.atlas.repair_mesh("EXEC_DEFAULT", True)
        return True, _OMNI_STATE.get("last_op_reason") or "repaired mesh"
    if low == "/keep" or low.startswith("/keep ") or low == "keep":
        arg = text[5:].strip().upper() if low.startswith("/keep") else ""
        if arg and arg not in ("A", "B", "C"):
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = f"Invalid /keep slot {arg!r} (expected A, B, or C)"
            return True, _OMNI_STATE["last_op_reason"]
        slot = arg if arg in ("A", "B", "C") else "A"
        bpy.ops.atlas.proposal_keep("EXEC_DEFAULT", True, slot=slot)
        return True, _OMNI_STATE.get("last_op_reason") or f"kept proposal ({slot})"
    if low in ("/discard", "discard"):
        bpy.ops.atlas.proposal_discard("EXEC_DEFAULT", True)
        return True, _OMNI_STATE.get("last_op_reason") or "discarded proposal"
    if low == "/rollback" or low.startswith("/rollback "):
        ckpt_arg = text[9:].strip() if len(text) > 9 else ""
        bpy.ops.atlas.ledger_rollback("EXEC_DEFAULT", True, checkpoint_id=ckpt_arg)
        return True, _OMNI_STATE.get("last_op_reason") or f"rollback {ckpt_arg or 'previous'}"
    if low == "/fork" or low.startswith("/fork "):
        fork_prompt = text[5:].strip() or "make it feel ornate yet battle worn"
        bpy.ops.atlas.omni_fork(prompt=fork_prompt)
        return True, _OMNI_STATE.get("last_op_reason") or f"forked 3 candidates: {fork_prompt[:32]}"
    if low == "/blend" or low.startswith("/blend "):
        blend_prompt = text[6:].strip()
        bpy.ops.atlas.omni_blend("EXEC_DEFAULT", True, prompt=blend_prompt)
        return True, _OMNI_STATE.get("last_op_reason") or "blended fork A+B"
    if low in ("/freecam", "free camera", "free cam", "meshmixer camera", "toggle free camera"):
        bpy.ops.atlas.free_camera_toggle()
        st = "on" if getattr(context.window_manager, "atlas_free_camera", False) else "off"
        return True, f"free camera {st}"
    if low in ("/freecam on", "free camera on", "enable free camera"):
        bpy.ops.atlas.free_camera_toggle(action="ENABLE")
        return True, "free camera on (trackball + depth pivot)"
    if low in ("/freecam off", "free camera off", "disable free camera", "turntable camera"):
        bpy.ops.atlas.free_camera_toggle(action="DISABLE")
        return True, "free camera off (restored blender defaults)"
    if low in ("/level", "/horizon", "level horizon", "snap upright", "level camera"):
        bpy.ops.atlas.level_horizon()
        return True, _OMNI_STATE.get("last_op_reason") or "leveled horizon upright"
    if low in ("/meshmixer-mouse", "meshmixer mouse", "toggle meshmixer mouse"):
        bpy.ops.atlas.meshmixer_mouse_toggle()
        st = "on" if getattr(context.window_manager, "atlas_meshmixer_mouse", False) else "off"
        return True, f"meshmixer mouse {st}"
    if low in ("/meshmixer-mouse on", "meshmixer mouse on"):
        bpy.ops.atlas.meshmixer_mouse_toggle(action="ENABLE")
        return True, "meshmixer mouse on (RMB orbit / MMB pan)"
    if low in ("/meshmixer-mouse off", "meshmixer mouse off"):
        bpy.ops.atlas.meshmixer_mouse_toggle(action="DISABLE")
        return True, "meshmixer mouse off (blender keymap restored)"
    if any(low == p or low.startswith(p + " ") for p in ("/brush", "/hollow", "/cut", "/heal", "/inspect", "/stamp", "/diag", "/alpha", "/trellis")):
        bpy.ops.atlas.omni_brush_run("EXEC_DEFAULT", True, prompt=text)
        return True, _OMNI_STATE.get("last_op_reason") or f"omni-brush: {text[:42]}"

    # Quick local studio adjustments for immediate feedback when ingine-serve is offline
    if "bright" in low or "glow" in low:
        mat = bpy.data.materials.get("AtlasLimeCoreGlow")
        if mat and mat.use_nodes:
            for n in mat.node_tree.nodes:
                if n.type == "BSDF_PRINCIPLED" and "Emission Strength" in n.inputs:
                    n.inputs["Emission Strength"].default_value = min(40.0, n.inputs["Emission Strength"].default_value * 1.5)
                    return True, "boosted core glow"
    if "spin" in low or "rotate" in low:
        rotated = 0
        for name in ("AtlasOuterRing", "AtlasMiddleBrassRing", "AtlasInnerTitaniumRing"):
            obj = bpy.data.objects.get(name)
            if obj is not None:
                obj.rotation_euler.z += math.radians(24.0)
                rotated += 1
        if rotated:
            return True, "rotated armillary rings"
    return False, ""


def _submit_omni_prompt(prompt: str, context) -> None:
    """Route a prompt through instant local commands or background ingine-serve IPC."""
    text = prompt.strip()
    _OMNI_STATE["draft"] = ""
    if not text:
        _OMNI_STATE["mode"] = "idle"
        return

    handled, summary = _execute_local_prompt(text, context)
    if handled:
        ok_flag = bool(_OMNI_STATE.get("last_op_ok", True))
        if _OMNI_STATE.get("mode") != "proposing":
            _OMNI_STATE["mode"] = "idle" if ok_flag else "failed"
        _OMNI_STATE["draft"] = ""
        _OMNI_STATE["error_msg"] = "" if ok_flag else summary
        _OMNI_STATE["receipt"] = {
            "seq": len(_ledger_checkpoints_for_hud(limit=999)),
            "label": summary[:72],
            "state": "verified" if ok_flag else "failed",
            "until": time.monotonic() + 2.6,
        }
        _tag_all_redraws()
        return

    # Non-blocking background call to out-of-process ingine-serve (127.0.0.1:8003)
    _OMNI_STATE["mode"] = "working"
    _OMNI_STATE["working_label"] = text
    _OMNI_STATE["error_msg"] = ""
    _OMNI_STATE["cancel_flag"] = False
    proj_id = _project_uuid()

    def _worker() -> None:
        client = AtlasIngineClient(project_uuid=proj_id)
        h = client.health(timeout_s=1.5)
        if not h.online:
            _OMNI_STATE["async_queue"].put(("failed", f"Omni engine offline at {client.base_url} (start ingine-serve)"))
            return
        try:
            resp = client.chat_completions(
                model=h.model or "inkling-2-mini",
                messages=[
                    {
                        "role": "system",
                        "content": "You are Atlas Forge. Return concise JSON action plan summary.",
                    },
                    {"role": "user", "content": text},
                ],
                max_tokens=512,
                timeout_s=20.0,
            )
            content = resp.get("choices", [{}])[0].get("message", {}).get("content", "done")
            _OMNI_STATE["async_queue"].put(("done", str(content)[:80]))
        except Exception as exc:
            _OMNI_STATE["async_queue"].put(("failed", f"{type(exc).__name__}: {exc}"))

    threading.Thread(target=_worker, daemon=True).start()
    _tag_all_redraws()


def _drain_async_queue() -> float | None:
    """Poll background IPC completions cleanly on Blender's main thread."""
    changed = False
    while True:
        try:
            kind, payload = _OMNI_STATE["async_queue"].get_nowait()
        except queue.Empty:
            break
        changed = True
        _OMNI_STATE["draft"] = ""
        _OMNI_STATE["working_label"] = ""
        if kind == "done":
            _OMNI_STATE["mode"] = "idle"
            _OMNI_STATE["receipt"] = {
                "seq": len(_ledger_checkpoints_for_hud(limit=999)) + 1,
                "label": payload,
                "state": "verified",
                "until": time.monotonic() + 2.6,
            }
        else:
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["error_msg"] = payload
            _OMNI_STATE["receipt"] = {
                "seq": len(_ledger_checkpoints_for_hud(limit=999)),
                "label": payload[:72],
                "state": "failed",
                "until": time.monotonic() + 2.6,
            }
    rec = _OMNI_STATE.get("receipt")
    if rec and time.monotonic() > rec["until"]:
        _OMNI_STATE["receipt"] = None
        changed = True
    if changed:
        _tag_all_redraws()
    return 0.1


def _draw_hud() -> None:
    """v1.1 Zero-Chrome Creative Mode HUD: at rest, ONLY the floating Prompt/Mic bar is drawn."""
    if bpy.app.background or _OMNI_STATE.get("suppress_hud", False):
        return
    ctx = bpy.context
    wm = ctx.window_manager
    if not getattr(wm, "atlas_creative", False) or ctx.area is None or ctx.area.type != "VIEW_3D" or not _TOK:
        return

    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader

    def rrect(x, y, w, h, r, color, outline=None, line=1.5):
        r = min(r, w / 2.0, h / 2.0)
        pts = []
        for cx, cy, a0 in (
            (x + w - r, y + r, -90),
            (x + w - r, y + h - r, 0),
            (x + r, y + h - r, 90),
            (x + r, y + r, 180),
        ):
            pts += [
                (cx + r * math.cos(math.radians(a0 + i * 15)), cy + r * math.sin(math.radians(a0 + i * 15)))
                for i in range(7)
            ]
        sh = gpu.shader.from_builtin("UNIFORM_COLOR")
        sh.bind()
        if color is not None:
            sh.uniform_float("color", color)
            batch_for_shader(sh, "TRI_FAN", {"pos": [(x + w / 2.0, y + h / 2.0)] + pts + [pts[0]]}).draw(sh)
        if outline is not None:
            gpu.state.line_width_set(line)
            sh.uniform_float("color", outline)
            batch_for_shader(sh, "LINE_STRIP", {"pos": pts + [pts[0]]}).draw(sh)
            gpu.state.line_width_set(1.0)

    def draw_mic_icon(cx, cy, size, color):
        """1.5px stroke line microphone icon matching atlas-creative-ui/v1.1 icon rules."""
        sh = gpu.shader.from_builtin("UNIFORM_COLOR")
        sh.bind()
        sh.uniform_float("color", color)
        r = size * 0.20
        rrect(cx - r, cy - r * 0.2, r * 2.0, r * 2.8, r, None, color, 1.5)
        gpu.state.line_width_set(1.5)
        arc_r = size * 0.35
        arc_pts = [
            (cx + arc_r * math.cos(math.radians(a)), cy + r * 0.6 + arc_r * math.sin(math.radians(a)))
            for a in range(180, 361, 15)
        ]
        sh.bind()
        sh.uniform_float("color", color)
        batch_for_shader(sh, "LINE_STRIP", {"pos": arc_pts}).draw(sh)
        stem_top = cy + r * 0.6 - arc_r
        stem_bot = stem_top - size * 0.18
        batch_for_shader(
            sh,
            "LINES",
            {
                "pos": [
                    (cx, stem_top),
                    (cx, stem_bot),
                    (cx - size * 0.22, stem_bot),
                    (cx + size * 0.22, stem_bot),
                ]
            },
        ).draw(sh)
        gpu.state.line_width_set(1.0)

    def draw_text(x, y, s, size, color, font="ui", align="left"):
        f = _FONTS[font]
        blf.size(f, size)
        if f != 0 and s and blf.dimensions(f, "A")[0] == 0.0:
            _load_fonts()
            f = _FONTS[font]
            blf.size(f, size)
            if f != 0 and blf.dimensions(f, "A")[0] == 0.0:
                f = 0
                blf.size(f, size)
        blf.color(f, *color)
        w = blf.dimensions(f, s)[0]
        blf.position(f, x - (w if align == "right" else w / 2.0 if align == "center" else 0.0), y, 0)
        blf.draw(f, s)
        return w

    W, H = ctx.region.width, ctx.region.height
    k = ctx.preferences.system.ui_scale
    C = _TOK["color"]
    L = _TOK["layout"]
    T = _TOK["type"]["size_px"]

    gpu.state.blend_set("ALPHA")

    # Active sketch-over-viewport strokes (only drawn while user sketched)
    if _OMNI_STATE["sketch_strokes"]:
        sh = gpu.shader.from_builtin("UNIFORM_COLOR")
        sh.bind()
        sh.uniform_float("color", _col(C["accent"]["primary"]))
        gpu.state.line_width_set(float(_TOK["omni_input"]["channels"]["sketch"]["stroke_px"]) * k)
        for stroke in _OMNI_STATE["sketch_strokes"]:
            if len(stroke) >= 2:
                batch_for_shader(sh, "LINE_STRIP", {"pos": stroke}).draw(sh)
        gpu.state.line_width_set(1.0)

    # On-demand Verified Ledger strip (hidden at rest; shown only when atlas_reveal_ledger is True)
    ledger_h = 0.0
    if getattr(wm, "atlas_reveal_ledger", False):
        LS = _TOK["ledger_strip"]
        ledger_h = L["ledger_strip"]["height_px"] * k
        rrect(0, 0, W, ledger_h, 0, _col(LS["surface"]["background"]))
        rrect(0, ledger_h - 1, W, 1, 0, _col(LS["surface"]["border_top"]))
        x = 16 * k
        draw_text(x, ledger_h / 2 - 4 * k, LS["name"].upper(), T["xs"] * k, _col(C["text"]["muted"]))
        x += 126 * k
        entries = _ledger_checkpoints_for_hud()
        if not entries:
            draw_text(x, ledger_h / 2 - 4 * k, "no checkpoints yet", T["sm"] * k, _col(C["text"]["muted"]))
        else:
            for seq, label, state, is_head in entries:
                sq = 12 * k
                cy = ledger_h / 2 - sq / 2
                st_col = _col(LS["verification_states"][state]["color"])
                if state == "verified":
                    rrect(x, cy, sq, sq, 2 * k, st_col)
                else:
                    rrect(x, cy, sq, sq, 2 * k, None, st_col, 2.0)
                w = draw_text(x + sq + 6 * k, ledger_h / 2 - 4 * k, f"{seq:02d}", T["xs"] * k, _col(C["text"]["muted"]), "mono")
                w += draw_text(
                    x + sq + 12 * k + w,
                    ledger_h / 2 - 4 * k,
                    label,
                    T["sm"] * k,
                    _col(C["text"]["primary"] if is_head else C["text"]["secondary"]),
                )
                if is_head:
                    rrect(x - 4 * k, 3 * k, sq + 22 * k + w, 2 * k, 0, _col(LS["surface"]["head_marker"]))
                x += sq + 34 * k + w

    # Floating Prompt/Mic Omni Input bar (the ONLY visible UI at rest in Creative Mode)
    O = _TOK["omni_input"]
    LO = L["omni_input"]
    ow = min(LO["max_width_px"] * k, max(LO["min_width_px"] * k, W - 96 * k))
    oh = LO["height_collapsed_px"] * k
    ox = (W - ow) / 2.0
    oy = LO["bottom_offset_px"] * k + ledger_h
    _OMNI_STATE["last_omni_rect"] = (ox, oy, ow, oh)
    _OMNI_STATE["last_mic_rect"] = (ox + ow - 44 * k, oy + 6 * k, 36 * k, oh - 12 * k)

    st = _OMNI_STATE["mode"]
    border_hex = O["states"].get(st, O["states"]["idle"])["border"]
    border_w = 2.0 if st in ("focused", "listening", "working", "failed") else 1.0
    rad = O["surface"]["radius_px"] * k

    # Soft overlay drop shadow from omni_input.surface.shadow ({elevation.overlay_shadow})
    shadow_spec = _parse_css_shadow(O["surface"].get("shadow"))
    if shadow_spec is not None:
        sdx, sdy, sblur, (sr, sg, sb, sa) = shadow_spec
        # Keep blurred spread strictly within <= 24px (plus <= 8px vertical offset <= 32px total <= 40px mask cap)
        max_spread = min(sblur * 0.72, 24.0) * k
        off_x = sdx * k
        off_y = -sdy * k  # CSS +Y is downward; Blender region +Y is upward
        steps = 8
        for i in range(steps):
            t = (steps - i) / float(steps)  # 1.0 outermost -> 1/steps innermost
            pad = max_spread * t
            # Smooth falloff calibrated for Blender linear-light POST_PIXEL blending (~61% linear -> ~35% sRGB at 2px)
            layer_alpha = min(0.95, sa * 0.42 * ((1.0 - t) + 1.0 / steps) ** 1.5)
            rrect(
                ox + off_x - pad,
                oy + off_y - pad,
                ow + 2.0 * pad,
                oh + 2.0 * pad,
                rad + pad * 0.7,
                (sr, sg, sb, layer_alpha),
            )

    rrect(
        ox,
        oy,
        ow,
        oh,
        rad,
        _col(O["surface"]["background"], O["surface"]["background_alpha"]),
        _col(border_hex),
        border_w,
    )

    # Display active draft, listening state, working state, failure, receipt, or quiet placeholder
    tx = ox + 20 * k
    ty = oy + oh / 2 - 5 * k
    fsize = O["surface"]["font_size_px"] * k
    if st == "listening":
        label = _OMNI_STATE["draft"] or "listening..."
        draw_text(tx, ty, label, fsize, _col(C["state"]["listening"]))
    elif st == "working":
        draw_text(tx, ty, f"working: {_OMNI_STATE.get('working_label') or _OMNI_STATE['draft']}", fsize, _col(C["state"]["active"]))
    elif st == "failed" and _OMNI_STATE["error_msg"]:
        draw_text(tx, ty, _OMNI_STATE["error_msg"][:72], T["sm"] * k, _col(C["state"]["error"]))
    elif _OMNI_STATE["draft"] or st == "focused":
        cursor = "|" if st == "focused" and int(time.monotonic() * 2) % 2 == 0 else ""
        shown = (_OMNI_STATE["draft"] + cursor) or "|"
        draw_text(tx, ty, shown, fsize, _col(O["surface"]["text"]))
    elif _OMNI_STATE["receipt"] is not None:
        rec = _OMNI_STATE["receipt"]
        sq = 10 * k
        rrect(tx, oy + oh / 2 - sq / 2, sq, sq, 2 * k, _col(C["state"]["verified"]))
        w = draw_text(tx + sq + 8 * k, ty, f"{rec['seq']:02d}", T["xs"] * k, _col(C["text"]["muted"]), "mono")
        draw_text(tx + sq + 16 * k + w, ty, rec["label"], T["sm"] * k, _col(C["text"]["primary"]))
    else:
        draw_text(tx, ty, O["placeholder"], fsize, _col(O["surface"]["placeholder_color"]))

    # Right-end microphone icon (no key hints or idle state word per v1.1 zero-chrome rules)
    mic_col = _col(C["state"]["listening"]) if st == "listening" else _col(C["text"]["secondary"])
    draw_mic_icon(ox + ow - 26 * k, oy + oh / 2, 18 * k, mic_col)

    # On-demand top-right mode toggle + Free Camera status pill (hidden at rest; shown only on corner dwell / reveal)
    if getattr(wm, "atlas_reveal_toggle", False):
        ch = L["mode_toggle"]["height_px"] * k
        m = L["mode_toggle"]["margin_px"] * k
        lab = _TOK["modes"]["toggle"]["label"]["creative"]
        key = _TOK["keybinds"]["mode_toggle"]
        def _pill_width(label_s: str, key_s: str) -> float:
            blf.size(_FONTS["ui"], T["sm"] * k)
            lw = blf.dimensions(_FONTS["ui"], label_s)[0]
            blf.size(_FONTS["mono"], T["xs"] * k)
            kw = blf.dimensions(_FONTS["mono"], key_s)[0]
            return lw + kw + 44 * k

        tw = _pill_width(lab, key)
        rrect(W - m - tw, H - m - ch, tw, ch, ch / 2, _col(C["surface"]["overlay"], C["surface"]["overlay_alpha"]), _col(C["border"]["strong"]))
        draw_text(W - m - tw + 12 * k, H - m - ch / 2 - 4 * k, lab, T["sm"] * k, _col(C["text"]["primary"]))
        draw_text(W - m - 12 * k, H - m - ch / 2 - 4 * k, key, T["xs"] * k, _col(C["text"]["muted"]), "mono", "right")
        fc_on = bool(getattr(wm, "atlas_free_camera", False))
        fc_lab = "free cam: on" if fc_on else "free cam: off"
        fc_key = "Ctrl+Shift+F10"
        fc_w = _pill_width(fc_lab, fc_key)
        fc_x = W - m - tw - 8 * k - fc_w
        fc_border = C["accent"]["primary"] if fc_on else C["border"]["subtle"]
        rrect(fc_x, H - m - ch, fc_w, ch, ch / 2, _col(C["surface"]["overlay"], C["surface"]["overlay_alpha"]), _col(fc_border))
        draw_text(fc_x + 12 * k, H - m - ch / 2 - 4 * k, fc_lab, T["sm"] * k, _col(C["accent"]["primary"] if fc_on else C["text"]["secondary"]))
        draw_text(fc_x + fc_w - 12 * k, H - m - ch / 2 - 4 * k, fc_key, T["xs"] * k, _col(C["text"]["muted"]), "mono", "right")
        if fc_on:
            lv_lab = "level horizon"
            lv_key = "Ctrl+Alt+H"
            lv_w = _pill_width(lv_lab, lv_key)
            lv_x = fc_x - 8 * k - lv_w
            rrect(lv_x, H - m - ch, lv_w, ch, ch / 2, _col(C["surface"]["overlay"], C["surface"]["overlay_alpha"]), _col(C["border"]["strong"]))
            draw_text(lv_x + 12 * k, H - m - ch / 2 - 4 * k, lv_lab, T["sm"] * k, _col(C["text"]["primary"]))
            draw_text(lv_x + lv_w - 12 * k, H - m - ch / 2 - 4 * k, lv_key, T["xs"] * k, _col(C["text"]["muted"]), "mono", "right")

    gpu.state.blend_set("NONE")


_TOPBAR_HOOKED = False
_TOPBAR_ORIG_MENUS_DRAW = None
_VIEW3D_HEADER_HOOKED = False
_USERPREF_NAV_HOOKED = False


def _draw_atlas_editor_menus(self, context) -> None:
    """Power User topbar menu bar without upstream Blender Foundation logo icon (TRADEMARK_NOTICE.txt)."""
    layout = self.layout
    if getattr(context.area, "show_menus", False):
        layout.menu("TOPBAR_MT_blender", text="", icon="MOD_BUILD")
    else:
        layout.menu("TOPBAR_MT_blender", text="Forge")
    layout.menu("TOPBAR_MT_file")
    layout.menu("TOPBAR_MT_edit")
    layout.menu("TOPBAR_MT_render")
    layout.menu("TOPBAR_MT_window")
    layout.menu("TOPBAR_MT_help")


def _ensure_topbar_hook(*_args) -> None:
    """Attach Power User top-bar toggle, trademark-clean app menu, Viewport Free Camera, and Nav Prefs UI."""
    global _TOPBAR_HOOKED, _TOPBAR_ORIG_MENUS_DRAW, _VIEW3D_HEADER_HOOKED, _USERPREF_NAV_HOOKED
    if not _TOPBAR_HOOKED and hasattr(bpy.types, "TOPBAR_HT_upper_bar"):
        bpy.types.TOPBAR_HT_upper_bar.prepend(_draw_topbar_just_create)
        _TOPBAR_HOOKED = True
    if _TOPBAR_ORIG_MENUS_DRAW is None and hasattr(bpy.types, "TOPBAR_MT_editor_menus"):
        _TOPBAR_ORIG_MENUS_DRAW = bpy.types.TOPBAR_MT_editor_menus.draw
        bpy.types.TOPBAR_MT_editor_menus.draw = _draw_atlas_editor_menus
        if hasattr(bpy.types, "TOPBAR_MT_blender"):
            bpy.types.TOPBAR_MT_blender.bl_label = "Atlas Forge"
    if not _VIEW3D_HEADER_HOOKED and hasattr(bpy.types, "VIEW3D_HT_header"):
        bpy.types.VIEW3D_HT_header.append(_draw_view3d_header_free_camera)
        _VIEW3D_HEADER_HOOKED = True
    if not _USERPREF_NAV_HOOKED and hasattr(bpy.types, "USERPREF_PT_navigation_orbit"):
        bpy.types.USERPREF_PT_navigation_orbit.append(_draw_userpref_free_camera)
        _USERPREF_NAV_HOOKED = True


_FREE_CAM_BOOTSTRAPPED = False


def _ensure_free_camera_hotkeys() -> None:
    """Idempotently register Free Camera toggle (Ctrl+Shift+F10) and Level Horizon (Ctrl+Alt+H)."""
    wm = getattr(bpy.context, "window_manager", None)
    kc = wm.keyconfigs.addon if wm and wm.keyconfigs else None
    if kc is None:
        return
    km_win = kc.keymaps.get("Window") or kc.keymaps.new(name="Window", space_type="EMPTY")
    existing = {k.idname for k in km_win.keymap_items}
    if "atlas.free_camera_toggle" not in existing:
        _KEYMAPS.append((km_win, km_win.keymap_items.new("atlas.free_camera_toggle", "F10", "PRESS", ctrl=True, shift=True)))
    if "atlas.level_horizon" not in existing:
        _KEYMAPS.append((km_win, km_win.keymap_items.new("atlas.level_horizon", "H", "PRESS", ctrl=True, alt=True)))


@bpy.app.handlers.persistent
def _on_post_startup_or_load(_dummy=None) -> None:
    """Runs after bl_ui and keyconfigs finish initializing in both GUI and --background startup."""
    global _FREE_CAM_BOOTSTRAPPED, _UNTITLED_SESSION_ID, _LAST_UNTITLED_LEDGER_DIR
    _UNTITLED_SESSION_ID = uuid.uuid4().hex[:8]
    _LAST_UNTITLED_LEDGER_DIR = None
    _OMNI_STATE["active_fork"] = None
    _OMNI_STATE["last_cut"] = None
    _ensure_topbar_hook()
    _ensure_free_camera_hotkeys()
    if not _FREE_CAM_BOOTSTRAPPED:
        _FREE_CAM_BOOTSTRAPPED = True
        bootstrap_free_camera_from_prefs()


def _draw_view3d_header_free_camera(self, context) -> None:
    """Optional Free Camera (Meshmixer Style) controls in the 3D Viewport header."""
    wm = context.window_manager
    if getattr(wm, "atlas_creative", False):
        return
    layout = self.layout
    row = layout.row(align=True)
    fc_on = bool(getattr(wm, "atlas_free_camera", False))
    row.prop(wm, "atlas_free_camera", text="Free Cam", icon="ORIENTATION_GIMBAL", toggle=True)
    if fc_on:
        row.operator("atlas.level_horizon", text="Level", icon="AXIS_TOP")
    row.popover(panel="ATLAS_PT_free_camera_popover", text="", icon="DOWNARROW_HLT")


def _draw_userpref_free_camera(self, context) -> None:
    """Atlas Forge Free Camera (Meshmixer Style) controls inside Blender Navigation Preferences."""
    wm = context.window_manager
    layout = self.layout
    box = layout.box()
    box.label(text="Atlas Forge — Free Camera (Meshmixer Style)", icon="ORIENTATION_GIMBAL")
    box.prop(wm, "atlas_free_camera", text="Enable Free Camera (Pole-less Trackball + Surface Depth Pivot)")
    sub = box.row()
    sub.enabled = bool(getattr(wm, "atlas_free_camera", False))
    sub.prop(wm, "atlas_meshmixer_mouse", text="Meshmixer Mouse Bindings (RMB Orbit / MMB Pan / Wheel Zoom)")
    row = box.row(align=True)
    row.operator("atlas.level_horizon", text="Level Horizon (Ctrl+Alt+H)", icon="AXIS_TOP")


def _draw_topbar_just_create(self, context) -> None:
    """Power User Mode inline top-bar toggle (right end; never floats over a panel)."""
    if context.region.alignment != "RIGHT":
        return
    wm = context.window_manager
    if getattr(wm, "atlas_creative", False):
        return
    layout = self.layout
    row = layout.row(align=True)
    lab = _TOK.get("modes", {}).get("toggle", {}).get("label", {}).get("power_user", "just create")
    row.operator("atlas.mode_toggle", text=lab, icon="FULLSCREEN_ENTER")
    layout.separator(factor=0.5)


def _largest_view3d(window):
    areas = [a for a in window.screen.areas if a.type == "VIEW_3D"]
    return max(areas, key=lambda a: a.width * a.height) if areas else None


class ATLAS_OT_mode_toggle(bpy.types.Operator):
    """Toggle between v1.1 Zero-Chrome Creative Mode and full Power User Mode (Ctrl+F10)."""

    bl_idname = "atlas.mode_toggle"
    bl_label = "Atlas: Switch Creative / Power User Mode"

    def execute(self, context):
        wm = context.window_manager
        win = context.window
        area = _largest_view3d(win) if win else None
        if area is None:
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Creative Mode requires a 3D viewport in this window"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            return {"CANCELLED"}
        entering = not wm.atlas_creative
        region = next(r for r in area.regions if r.type == "WINDOW")
        cam_data = context.scene.camera.data if (context.scene and context.scene.camera) else None
        if entering:
            space = area.spaces.active
            wm["atlas_saved"] = {
                "show_overlays": bool(space.overlay.show_overlays),
                "show_gizmo": bool(space.show_gizmo),
                "show_passepartout": bool(cam_data.show_passepartout) if cam_data else True,
            }
        with context.temp_override(window=win, screen=win.screen, area=area, region=region):
            # Handles TOPBAR/STATUSBAR (GLOBAL_AREA_IS_HIDDEN) and all side/header/tool regions cleanly;
            # never mutate show_region_* manually inside the fullscreen temp screen.
            bpy.ops.screen.screen_full_area(use_hide_panels=True)
        area = _largest_view3d(win)
        if area is not None:
            space = area.spaces.active
            if entering:
                space.overlay.show_overlays = False
                space.show_gizmo = False
                if cam_data is not None:
                    cam_data.show_passepartout = False
                    cam_data.passepartout_alpha = 0.0
                if context.scene and context.scene.camera and hasattr(space, "region_3d") and space.region_3d:
                    space.region_3d.view_perspective = "CAMERA"
                    space.region_3d.view_camera_zoom = 22.0
            else:
                saved = wm.get("atlas_saved")
                if saved:
                    if "show_overlays" in saved:
                        space.overlay.show_overlays = bool(saved["show_overlays"])
                    if "show_gizmo" in saved:
                        space.show_gizmo = bool(saved["show_gizmo"])
                    if cam_data is not None and "show_passepartout" in saved:
                        cam_data.show_passepartout = bool(saved["show_passepartout"])
        wm.atlas_creative = entering
        wm.atlas_reveal_ledger = False
        wm.atlas_reveal_toggle = False
        _OMNI_STATE["mode"] = "idle"
        _ensure_topbar_hook()
        for a in win.screen.areas:
            a.tag_redraw()
        return {"FINISHED"}


class ATLAS_OT_omni_focus(bpy.types.Operator):
    """Interactive Prompt/Mic text & voice input modal for Creative Mode (Space)."""

    bl_idname = "atlas.omni_focus"
    bl_label = "Atlas: Focus Omni Input"

    @classmethod
    def poll(cls, context):
        return bool(getattr(context.window_manager, "atlas_creative", False))

    def invoke(self, context, event):
        if not getattr(context.window_manager, "atlas_creative", False):
            return {"PASS_THROUGH"}
        if _OMNI_STATE.get("mode") == "failed":
            _OMNI_STATE["draft"] = ""
        _OMNI_STATE["mode"] = "focused"
        _OMNI_STATE["error_msg"] = ""
        context.window_manager.modal_handler_add(self)
        _tag_all_redraws()
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type in ("ESC", "RIGHTMOUSE") and event.value == "PRESS":
            _OMNI_STATE["mode"] = "idle"
            _OMNI_STATE["cancel_flag"] = True
            _tag_all_redraws()
            return {"CANCELLED"}
        if event.type in ("RET", "NUMPAD_ENTER") and event.value == "PRESS":
            if event.shift:
                _OMNI_STATE["draft"] += "\n"
            else:
                _submit_omni_prompt(_OMNI_STATE["draft"], context)
                return {"FINISHED"}
        elif event.type == "BACK_SPACE" and event.value in ("PRESS", "REPEAT"):
            _OMNI_STATE["draft"] = _OMNI_STATE["draft"][:-1]
        elif event.type == "V" and event.ctrl and event.value == "PRESS":
            clip = context.window_manager.clipboard or ""
            _OMNI_STATE["draft"] += clip.replace("\r", "")
        elif event.type == "LEFTMOUSE" and event.value == "PRESS":
            mx, my = event.mouse_region_x, event.mouse_region_y
            rx, ry, rw, rh = _OMNI_STATE["last_mic_rect"]
            ox, oy, ow, oh = _OMNI_STATE["last_omni_rect"]
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                _OMNI_STATE["mode"] = "idle" if _OMNI_STATE["mode"] == "listening" else "listening"
                _tag_all_redraws()
                return {"RUNNING_MODAL"}
            if not (ox <= mx <= ox + ow and oy <= my <= oy + oh):
                _OMNI_STATE["mode"] = "idle"
                _tag_all_redraws()
                return {"FINISHED"}
        elif event.value in ("PRESS", "REPEAT") and event.unicode and event.unicode.isprintable():
            _OMNI_STATE["draft"] += event.unicode
        _tag_all_redraws()
        return {"RUNNING_MODAL"}


class ATLAS_OT_omni_sketch(bpy.types.Operator):
    """Hold D and drag over the viewport to attach a freehand lime sketch to Omni Input."""

    bl_idname = "atlas.omni_sketch"
    bl_label = "Atlas: Sketch Over Viewport"

    @classmethod
    def poll(cls, context):
        return bool(getattr(context.window_manager, "atlas_creative", False))

    def invoke(self, context, event):
        if not getattr(context.window_manager, "atlas_creative", False):
            return {"PASS_THROUGH"}
        self._drawing = False
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            self._drawing = True
            _OMNI_STATE["sketch_strokes"].append([(float(event.mouse_region_x), float(event.mouse_region_y))])
        elif event.type == "MOUSEMOVE" and self._drawing and _OMNI_STATE["sketch_strokes"]:
            _OMNI_STATE["sketch_strokes"][-1].append((float(event.mouse_region_x), float(event.mouse_region_y)))
            _tag_all_redraws()
        elif event.type == "LEFTMOUSE" and event.value == "RELEASE":
            self._drawing = False
            return {"FINISHED"}
        elif event.type in ("D", "ESC") and event.value == "RELEASE":
            return {"FINISHED"}
        return {"RUNNING_MODAL"}


class ATLAS_OT_toggle_ledger(bpy.types.Operator):
    """Show or hide the on-demand Verified Ledger strip in Creative Mode (L)."""

    bl_idname = "atlas.ledger_toggle"
    bl_label = "Atlas: Toggle Verified Ledger Strip"

    @classmethod
    def poll(cls, context):
        return bool(getattr(context.window_manager, "atlas_creative", False))

    def execute(self, context):
        wm = context.window_manager
        wm.atlas_reveal_ledger = not wm.atlas_reveal_ledger
        _tag_all_redraws()
        return {"FINISHED"}


class ATLAS_OT_load_hero_scene(bpy.types.Operator):
    """Build the studio-lit Atlas Orrery Hero Startup Scene (replaces default cube)."""

    bl_idname = "atlas.load_hero_scene"
    bl_label = "Atlas: Load Hero Startup Scene"

    def execute(self, context):
        res = build_atlas_hero_scene()
        self.report({"INFO"}, f"Loaded Atlas Hero Studio Scene ({res['hero_objects']} hero objects, {res['view_transform']})")
        return {"FINISHED"}


class ATLAS_OT_audit_mesh(bpy.types.Operator):
    """Run deterministic BMesh/BVHTree Verified Ledger geometry audit on the active mesh."""

    bl_idname = "atlas.audit_mesh"
    bl_label = "Atlas: Audit Active Mesh"

    min_wall_mm: bpy.props.FloatProperty(name="Min Wall (mm)", default=1.2, min=1.2, max=50.0)

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Select a mesh object to audit"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            return {"CANCELLED"}
        eff_wall = max(HARD_MIN_WALL_FLOOR_MM, float(self.min_wall_mm))
        report = audit_bmesh_object(obj, min_wall_threshold_mm=eff_wall)
        obj["atlas_last_audit_json"] = json.dumps(report, sort_keys=True)
        msg = (
            f"Audit {obj.name}: manifold={report['manifold']} watertight={report['watertight']} "
            f"islands={report['floating_island_count']} min_wall_mm={report['min_wall_mm']} score={report['score']}"
        )
        _OMNI_STATE["last_op_ok"] = True
        _OMNI_STATE["last_op_reason"] = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class ATLAS_OT_repair_mesh(bpy.types.Operator):
    """Run deterministic manifold repair and commit monotonically to the Verified Ledger (wall>=1.2mm, lossless rollback)."""

    bl_idname = "atlas.repair_mesh"
    bl_label = "Atlas: Monotonic Mesh Repair"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Select a mesh object to repair"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            return {"CANCELLED"}
        pre_snap = _snapshot_mesh(obj)
        backup = _clone_mesh_backup(obj)
        before_report = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)
        rep_stats = repair_bmesh_object(obj)
        report = audit_bmesh_object(obj, min_wall_threshold_mm=HARD_MIN_WALL_FLOOR_MM)

        # Refuse verified receipt when 0 defects were actually repaired (mesh untouched, 0 checkpoints!)
        if not bool(rep_stats.get("changed", False)) and report.get("geometry_sha256") == before_report.get("geometry_sha256"):
            _restore_mesh_backup(obj, backup)
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = "No repairs performed (0 changes; no ledger checkpoint written)"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}

        with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
            ok, ckpt_id, reason = _commit_surgery_ledger(
                ledger,
                label=f"repair {obj.name}",
                before_audit=before_report,
                after_audit=report,
                require_manifold=True,
                require_watertight=True,
                min_wall_floor_mm=HARD_MIN_WALL_FLOOR_MM,
                obj=obj,
                pre_snapshot=pre_snap,
                pre_backup=backup,
                metrics=rep_stats,
                source_channel="repair",
            )
        if not ok:
            _restore_mesh_backup(obj, backup)
            obj["atlas_last_audit_json"] = json.dumps(before_report, sort_keys=True)
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = f"Repair rolled back ({ckpt_id}: {reason})"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}
        _discard_mesh_backup(backup)
        obj["atlas_last_audit_json"] = json.dumps(report, sort_keys=True)
        obj["atlas_proposal_state"] = "proposing"
        _OMNI_STATE["mode"] = "proposing"
        _OMNI_STATE["last_op_ok"] = True
        _OMNI_STATE["last_checkpoint_id"] = ckpt_id
        _OMNI_STATE["last_op_reason"] = f"Repaired {obj.name} ({ckpt_id})"
        self.report({"INFO"}, f"Ledger {ckpt_id}: {reason}")
        _tag_all_redraws()
        return {"FINISHED"}


class ATLAS_OT_omni_health(bpy.types.Operator):
    """Probe shared out-of-process ingine-serve health (127.0.0.1:8003)."""

    bl_idname = "atlas.omni_health"
    bl_label = "Atlas: Check Omni Engine Health"

    def execute(self, context):
        global _ENGINE_STATUS
        client = AtlasIngineClient(project_uuid=_project_uuid())
        h = client.health()
        _ENGINE_STATUS = f"online ({h.model})" if h.online else "offline"
        self.report({"INFO"}, f"Atlas Omni IPC ({client.base_url}): {_ENGINE_STATUS}")
        return {"FINISHED"}


class ATLAS_OT_omni_brush_run(bpy.types.Operator):
    """Compile natural-language Omni-Brush prompt and run aimed transactional surgery, alpha, or TRELLIS weld."""

    bl_idname = "atlas.omni_brush_run"
    bl_label = "Atlas: Run Omni-Brush Surgery"
    bl_options = {"REGISTER", "UNDO"}

    prompt: bpy.props.StringProperty(name="Omni-Brush Prompt", default="inspector auto-repair")

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Select a mesh object for Omni-Brush"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            return {"CANCELLED"}
        prog = compile_omni_brush_prompt(self.prompt)
        center_world, stroke_pts_world, aim_source = _resolve_omni_target(context, obj)
        obj["atlas_active_brush_json"] = json.dumps({**prog.to_dict(), "aim_source": aim_source, "aim_center_world": list(center_world)}, sort_keys=True)
        if prog.brush_kind == "diagnostic_overlay":
            diag = compute_mesh_diagnostics(obj, min_wall_floor_mm=prog.min_wall_floor_mm)
            obj["atlas_diagnostics_json"] = json.dumps(diag, sort_keys=True)
            _OMNI_STATE["last_op_ok"] = True
            _OMNI_STATE["last_op_reason"] = (
                f"Diagnostics: overhangs={diag['overhangs']['face_count']} "
                f"min_wall={diag['thin_walls']['min_wall_mm']}mm "
                f"trapped={diag['trapped_pockets']['count']} stable={diag['center_of_mass']['stable']}"
            )
            self.report({"INFO"}, _OMNI_STATE["last_op_reason"])
            return {"FINISHED"}

        with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
            if prog.brush_kind == "hollow_drain":
                res = brush_hollow_and_drain(
                    obj,
                    wall_mm=prog.wall_mm,
                    drain_hole_diameter_mm=prog.drain_hole_diameter_mm,
                    ledger=ledger,
                )
            elif prog.brush_kind == "keyed_cut_peg":
                res = brush_keyed_cut_and_peg(
                    obj,
                    cut_plane_z_mm=prog.cut_plane_z_mm,
                    peg_diameter_mm=prog.peg_diameter_mm,
                    peg_height_mm=prog.peg_height_mm,
                    clearance_mm=prog.clearance_mm,
                    ledger=ledger,
                )
            elif prog.brush_kind == "scar_heal":
                res = brush_support_scar_heal(
                    obj,
                    scar_center_world=center_world,
                    radius_mm=prog.radius_mm,
                    min_wall_floor_mm=prog.min_wall_floor_mm,
                    ledger=ledger,
                )
            elif prog.brush_kind == "kitbash_stamp":
                res = brush_kitbash_stamp_weld(
                    obj,
                    stamp_location_world=center_world,
                    stamp_radius_mm=prog.radius_mm,
                    stamp_primitive=prog.stamp_primitive,
                    ledger=ledger,
                )
            elif prog.brush_kind == "inspector_repair":
                res = brush_inspector_auto_repair(obj, min_wall_floor_mm=prog.min_wall_floor_mm, ledger=ledger)
            elif prog.brush_kind == "sculpt_alpha":
                photo_p: Path | None = None
                if prog.alpha_photo_requested or prog.alpha_photo_path:
                    raw_pp = prog.alpha_photo_path.strip()
                    if not raw_pp:
                        _OMNI_STATE["last_op_ok"] = False
                        _OMNI_STATE["mode"] = "failed"
                        _OMNI_STATE["last_op_reason"] = "Alpha photo path missing after 'from photo'"
                        self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
                        _tag_all_redraws()
                        return {"CANCELLED"}
                    cand_p = Path(raw_pp).expanduser()
                    if not cand_p.is_file() and not cand_p.is_absolute():
                        blend_fp = getattr(bpy.data, "filepath", "")
                        if blend_fp:
                            alt_p = Path(blend_fp).resolve().parent / cand_p
                            if alt_p.is_file():
                                cand_p = alt_p
                    if not cand_p.is_file():
                        _OMNI_STATE["last_op_ok"] = False
                        _OMNI_STATE["mode"] = "failed"
                        _OMNI_STATE["last_op_reason"] = f"Alpha photo file not found: {raw_pp}"
                        self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
                        _tag_all_redraws()
                        return {"CANCELLED"}
                    photo_p = cand_p
                # Wire neural loopback IPC route when ATLAS_INGINE_URL is explicitly configured; offline otherwise
                ingine_url = os.environ.get("ATLAS_INGINE_URL", "").strip()
                alpha_client = AtlasIngineClient(base_url=ingine_url, project_uuid=_project_uuid(), timeout_s=8.0) if ingine_url else None
                alpha, _prov = synthesize_or_convert_sculpt_alpha(
                    prompt=prog.alpha_prompt or prog.raw_prompt,
                    alpha_library_dir=_project_alpha_library_dir(),
                    mode=prog.alpha_mode,
                    midlevel=prog.alpha_midlevel,
                    photo_path=photo_p,
                    client=alpha_client,
                    prefer_neural_ipc=bool(alpha_client is not None),
                    size=128,
                    ledger=None,
                )
                bind_sculpt_alpha_to_blender_brush(alpha, brush_name=f"AtlasAlpha_{alpha.alpha_id[:16]}")
                if alpha.mode == "rake":
                    if stroke_pts_world and len(stroke_pts_world) >= 2:
                        r_pts = stroke_pts_world
                    else:
                        r_m = max(0.002, prog.radius_mm / 1000.0)
                        cx, cy, cz = center_world
                        r_pts = [(cx - r_m, cy, cz), (cx, cy, cz), (cx + r_m, cy, cz)]
                    res = apply_sculpt_alpha_rake_stroke(
                        obj,
                        alpha=alpha,
                        stroke_points_world=r_pts,
                        radius_mm=prog.radius_mm,
                        amplitude_mm=max(1.2, min(2.4, prog.radius_mm * 0.22)),
                        min_wall_floor_mm=prog.min_wall_floor_mm,
                        ledger=ledger,
                    )
                else:
                    res = apply_sculpt_alpha_stamp(
                        obj,
                        alpha=alpha,
                        center_world=center_world,
                        radius_mm=prog.radius_mm,
                        amplitude_mm=max(1.2, min(2.4, prog.radius_mm * 0.22)),
                        min_wall_floor_mm=prog.min_wall_floor_mm,
                        ledger=ledger,
                    )
            elif prog.brush_kind == "masked_trellis_weld":
                work_dir = _project_ledger_dir() / "trellis_weld_work"
                disc_env = os.environ.get("ATLAS_TRELLIS_DISCOVERY", "")
                disc_path = Path(disc_env) if disc_env else None
                client = AtlasIngineClient(project_uuid=_project_uuid())
                extra_params = {"dry_run_profile": "clean"} if os.environ.get("ATLAS_TRELLIS_DRY_RUN") == "1" else None
                try:
                    res = brush_local_masked_trellis_weld(
                        obj,
                        region_center_world=center_world,
                        region_height_mm=max(8.0, prog.radius_mm * 2.0),
                        prompt=prog.trellis_prompt or prog.raw_prompt,
                        client=client,
                        ledger=ledger,
                        work_dir=work_dir,
                        discovery_path=disc_path,
                        extra_worker_params=extra_params,
                    )
                except Exception as exc:
                    _OMNI_STATE["last_op_ok"] = False
                    _OMNI_STATE["mode"] = "failed"
                    _OMNI_STATE["last_op_reason"] = f"TRELLIS worker unavailable (fail-closed, no carve fallback): {exc}"
                    self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
                    _tag_all_redraws()
                    return {"CANCELLED"}
            else:
                res = apply_wall_guarded_sculpt_stroke(
                    obj,
                    center_world=None if stroke_pts_world else center_world,
                    stroke_points_world=stroke_pts_world,
                    program=prog,
                    ledger=ledger,
                )
        _OMNI_STATE["last_op_ok"] = bool(res.ok)
        _OMNI_STATE["last_checkpoint_id"] = res.checkpoint_id
        if res.ok:
            if prog.brush_kind == "keyed_cut_peg" and res.created_objects:
                _OMNI_STATE["last_cut"] = {
                    "source_name": obj.name,
                    "created_objects": list(res.created_objects),
                    "cut_checkpoint_id": res.checkpoint_id,
                }
            else:
                _OMNI_STATE["last_cut"] = None
            _OMNI_STATE["mode"] = "idle" if res.proposal_state == "no_op" else "proposing"
            ckpt_suffix = f" ({res.checkpoint_id})" if res.checkpoint_id else ""
            if prog.brush_kind == "masked_trellis_weld":
                # Keep '(dry-run)' near start so 72-char HUD receipt never clips it
                _OMNI_STATE["last_op_reason"] = f"{res.reason}{ckpt_suffix}"
            else:
                _OMNI_STATE["last_op_reason"] = f"Omni-Brush {prog.brush_kind} ({aim_source}): {res.reason}{ckpt_suffix}"
            self.report({"INFO"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"FINISHED"}
        _OMNI_STATE["mode"] = "failed"
        _OMNI_STATE["last_op_reason"] = f"Omni-Brush {prog.brush_kind} rejected ({aim_source}): {res.reason}"
        self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
        _tag_all_redraws()
        return {"CANCELLED"}


class ATLAS_OT_omni_fork(bpy.types.Operator):
    """Spawn 3 real multi-candidate fork previews (A/B/C) aimed at D-sketch or 3D cursor."""

    bl_idname = "atlas.omni_fork"
    bl_label = "Atlas: Multi-Candidate Fork"

    prompt: bpy.props.StringProperty(name="Fork Prompt", default="make it feel ornate yet battle worn")

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Select a mesh object for /fork"
            return {"CANCELLED"}
        _cleanup_active_fork_previews()
        center_world, stroke_pts_world, aim_source = _resolve_omni_target(context, obj)
        if stroke_pts_world and len(stroke_pts_world) >= 2:
            pts = stroke_pts_world
        else:
            cx, cy, cz = center_world
            pts = [(cx - 0.008, cy, cz), (cx, cy, cz), (cx + 0.008, cy, cz)]
        proposal = compile_omni_brush_candidates(self.prompt, force_fork=True)
        alpha_dir = _project_alpha_library_dir()
        preview_names: list[str] = []
        slot_results: dict[str, dict] = {}
        ext_x = max(0.03, float(getattr(obj, "dimensions", (0.04, 0.04, 0.04))[0]))
        for idx, cand in enumerate(proposal.candidates, start=1):
            p_mesh = obj.data.copy()
            p_obj = bpy.data.objects.new(f"{obj.name}_Fork_{cand.slot}", p_mesh)
            context.scene.collection.objects.link(p_obj)
            p_obj.matrix_world = obj.matrix_world.copy()
            cres = apply_fork_candidate_to_patch(
                p_obj,
                cand,
                stroke_points_world=pts,
                alpha_library_dir=alpha_dir,
                ledger=None,
            )
            p_obj.location.x += ext_x * 1.35 * idx
            p_obj["atlas_fork_slot"] = cand.slot
            preview_names.append(p_obj.name)
            slot_results[cand.slot] = cres
        # Restore original target as active object (Candidate C booleans temporarily activate preview objects)
        try:
            bpy.ops.object.select_all(action="DESELECT")
            obj.select_set(True)
            context.view_layer.objects.active = obj
        except Exception:
            pass
        failed_slots = [k for k, v in slot_results.items() if not v.get("ok")]
        if len(failed_slots) >= 2:
            _OMNI_STATE["active_fork"] = {"object_name": obj.name, "preview_objects": preview_names}
            _cleanup_active_fork_previews()
            _OMNI_STATE["active_fork"] = None
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = (
                f"fork aborted ({aim_source}): candidates {','.join(failed_slots)} affected 0 vertices or failed wall guard "
                f"(aim the 3D cursor or draw a D-sketch stroke on a subdivided mesh surface)"
            )
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}
        _OMNI_STATE["active_fork"] = {
            "object_name": obj.name,
            "proposal": proposal,
            "stroke_points_world": pts,
            "preview_objects": preview_names,
            "slot_results": slot_results,
            "aim_source": aim_source,
        }
        _OMNI_STATE["mode"] = "proposing"
        _OMNI_STATE["last_op_ok"] = True
        ok_slots = "/".join(k for k, v in slot_results.items() if v.get("ok"))
        _OMNI_STATE["last_op_reason"] = (
            f"forked candidates {ok_slots} ({aim_source}); use /keep A|B|C, /blend, or /discard"
        )
        obj["atlas_proposal_state"] = "proposing"
        self.report({"INFO"}, _OMNI_STATE["last_op_reason"])
        _tag_all_redraws()
        return {"FINISHED"}


class ATLAS_OT_omni_blend(bpy.types.Operator):
    """Apply sequential A-then-B patch composition from active fork (or new fork prompt) with Verified Ledger."""

    bl_idname = "atlas.omni_blend"
    bl_label = "Atlas: Blend Fork A+B"
    bl_options = {"REGISTER", "UNDO"}

    prompt: bpy.props.StringProperty(name="Blend Prompt", default="")

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Select a mesh object for /blend"
            return {"CANCELLED"}
        af = _OMNI_STATE.get("active_fork")
        if af is None or af.get("object_name") != obj.name:
            if not self.prompt.strip():
                _OMNI_STATE["last_op_ok"] = False
                _OMNI_STATE["last_op_reason"] = "No active fork to blend — run /fork <prompt> first or pass /blend <prompt>"
                return {"CANCELLED"}
            bpy.ops.atlas.omni_fork(prompt=self.prompt.strip())
            af = _OMNI_STATE.get("active_fork")
            if af is None:
                return {"CANCELLED"}
        with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
            res = apply_fork_selection(
                obj,
                af["proposal"],
                action="blend_AB",
                stroke_points_world=af["stroke_points_world"],
                alpha_library_dir=_project_alpha_library_dir(),
                ledger=ledger,
            )
        _cleanup_active_fork_previews()
        _OMNI_STATE["active_fork"] = None
        ok_flag = bool(res.get("ok", False))
        comp_mode = str(res.get("composition_mode", "sequential_A_then_B_patch_application"))
        obj["atlas_last_blend_mode"] = comp_mode
        _OMNI_STATE["last_op_ok"] = ok_flag
        _OMNI_STATE["last_checkpoint_id"] = res.get("checkpoint_id")
        _OMNI_STATE["mode"] = "idle" if ok_flag else "failed"
        _OMNI_STATE["last_op_reason"] = (
            f"blended fork A+B ({comp_mode}; verified)"
            if ok_flag
            else f"blend A+B rolled back ({res.get('reason', 'failed geometry/wall guard')})"
        )
        obj["atlas_proposal_state"] = "accepted" if ok_flag else "rolled_back"
        _tag_all_redraws()
        return {"FINISHED"} if ok_flag else {"CANCELLED"}


class ATLAS_OT_ledger_rollback(bpy.types.Operator):
    """Restore actual mesh vertices/faces from a Verified Ledger checkpoint snapshot."""

    bl_idname = "atlas.ledger_rollback"
    bl_label = "Atlas: Rollback Mesh to Verified Ledger Checkpoint"
    bl_options = {"REGISTER", "UNDO"}

    checkpoint_id: bpy.props.StringProperty(name="Checkpoint ID", default="")

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = "Select a mesh object for /rollback"
            return {"CANCELLED"}
        _cleanup_active_fork_previews()
        _OMNI_STATE["active_fork"] = None
        _OMNI_STATE["last_cut"] = None
        with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
            res = restore_mesh_from_checkpoint(obj, ledger, self.checkpoint_id or None)
        _OMNI_STATE["last_op_ok"] = bool(res.ok)
        _OMNI_STATE["last_checkpoint_id"] = res.checkpoint_id
        _OMNI_STATE["last_op_reason"] = res.reason
        _OMNI_STATE["mode"] = "idle" if res.ok else "failed"
        self.report({"INFO" if res.ok else "WARNING"}, res.reason)
        _tag_all_redraws()
        return {"FINISHED"} if res.ok else {"CANCELLED"}


class ATLAS_OT_proposal_keep(bpy.types.Operator):
    """Accept current proposing candidate (or commit chosen fork slot A/B/C) and clear proposal banner."""

    bl_idname = "atlas.proposal_keep"
    bl_label = "Atlas: Keep Proposal"
    bl_options = {"REGISTER", "UNDO"}

    slot: bpy.props.StringProperty(name="Fork Slot", default="A")

    def execute(self, context):
        obj = context.active_object
        raw_slot = self.slot.strip().upper()
        if raw_slot and raw_slot not in ("A", "B", "C"):
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = f"Invalid /keep slot {raw_slot!r} (expected A, B, or C)"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}
        chosen = raw_slot or "A"
        af = _OMNI_STATE.get("active_fork")
        if af is not None:
            target = bpy.data.objects.get(af["object_name"]) or obj
            if target is not None and target.type == "MESH":
                with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
                    res = apply_fork_selection(
                        target,
                        af["proposal"],
                        action=f"pick_{chosen}",
                        stroke_points_world=af["stroke_points_world"],
                        alpha_library_dir=_project_alpha_library_dir(),
                        ledger=ledger,
                    )
                _cleanup_active_fork_previews()
                _OMNI_STATE["active_fork"] = None
                ok_flag = bool(res.get("ok", False))
                _OMNI_STATE["last_op_ok"] = ok_flag
                _OMNI_STATE["last_checkpoint_id"] = res.get("checkpoint_id")
                _OMNI_STATE["last_op_reason"] = (
                    f"kept fork candidate {chosen}" if ok_flag else f"fork {chosen} failed verification ({res.get('reason', '')})"
                )
                target["atlas_proposal_state"] = "accepted" if ok_flag else "rolled_back"
                _OMNI_STATE["mode"] = "idle" if ok_flag else "failed"
                _tag_all_redraws()
                return {"FINISHED"} if ok_flag else {"CANCELLED"}

        # Non-fork /keep MUST refuse when nothing is proposing (no verified receipt for nothing!)
        is_proposing = (
            _OMNI_STATE.get("mode") == "proposing"
            or _OMNI_STATE.get("last_cut") is not None
            or (obj is not None and obj.get("atlas_proposal_state") == "proposing")
        )
        if not is_proposing:
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = "Nothing proposing to keep (run a brush, surgery, or /fork first)"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}

        lc = _OMNI_STATE.get("last_cut")
        if lc is not None:
            for cname in lc.get("created_objects") or []:
                co = bpy.data.objects.get(cname)
                if co is not None:
                    co["atlas_proposal_state"] = "accepted"
            _OMNI_STATE["last_cut"] = None
        if obj is not None:
            obj["atlas_proposal_state"] = "accepted"
        _OMNI_STATE["last_op_ok"] = True
        _OMNI_STATE["last_op_reason"] = "kept proposal"
        _OMNI_STATE["mode"] = "idle"
        _tag_all_redraws()
        return {"FINISHED"}


class ATLAS_OT_proposal_discard(bpy.types.Operator):
    """Discard an active unkept fork, keyed cut, or proposal (refuses to undo already-kept work; use /rollback for kept work)."""

    bl_idname = "atlas.proposal_discard"
    bl_label = "Atlas: Discard Proposal"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        af = _OMNI_STATE.get("active_fork")
        if af is not None:
            target = bpy.data.objects.get(af["object_name"]) or obj
            _cleanup_active_fork_previews()
            _OMNI_STATE["active_fork"] = None
            if target is not None and target.type == "MESH":
                res = apply_fork_selection(
                    target,
                    af["proposal"],
                    action="discard",
                    stroke_points_world=af["stroke_points_world"],
                    alpha_library_dir=_project_alpha_library_dir(),
                    ledger=None,
                )
                _OMNI_STATE["last_op_ok"] = bool(res.get("ok", False))
                _OMNI_STATE["last_op_reason"] = "discarded fork candidates (original mesh untouched)"
                _OMNI_STATE["mode"] = "idle"
                _tag_all_redraws()
                return {"FINISHED"}

        # Discard an unkept /cut cleanly: remove created halves, re-activate source object, move ledger head to parent
        lc = _OMNI_STATE.get("last_cut")
        if lc is not None:
            src_name = str(lc.get("source_name") or "")
            src_obj = bpy.data.objects.get(src_name) or obj
            for cname in list(lc.get("created_objects") or []):
                if cname != src_name:
                    co = bpy.data.objects.get(cname)
                    if co is not None:
                        cm = co.data if co.type == "MESH" else None
                        bpy.data.objects.remove(co, do_unlink=True)
                        if cm is not None and cm.users == 0:
                            bpy.data.meshes.remove(cm, do_unlink=True)
            _OMNI_STATE["last_cut"] = None
            if src_obj is not None and src_obj.type == "MESH":
                try:
                    bpy.ops.object.select_all(action="DESELECT")
                    src_obj.select_set(True)
                    context.view_layer.objects.active = src_obj
                except Exception:
                    pass
                with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
                    rb = restore_mesh_from_checkpoint(src_obj, ledger, None)
                src_obj["atlas_proposal_state"] = "rolled_back"
                _OMNI_STATE["last_op_ok"] = True
                _OMNI_STATE["last_checkpoint_id"] = rb.checkpoint_id
                _OMNI_STATE["last_op_reason"] = "discarded keyed cut halves (source restored)"
                _OMNI_STATE["mode"] = "idle"
                _tag_all_redraws()
                return {"FINISHED"}

        # Non-fork discard ONLY acts on an active unkept proposal; NEVER silently undo already-kept work!
        is_proposing = (
            _OMNI_STATE.get("mode") == "proposing"
            or (obj is not None and obj.get("atlas_proposal_state") == "proposing")
        )
        if not is_proposing:
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = (
                "Nothing proposing to discard — use /rollback <checkpoint_id> to revert kept work"
            )
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}
        if obj is not None and obj.type == "MESH":
            with AtlasVerifiedLedger(_project_ledger_dir()) as ledger:
                rb = restore_mesh_from_checkpoint(obj, ledger, None)
            if rb.ok:
                obj["atlas_proposal_state"] = "rolled_back"
                _OMNI_STATE["last_op_ok"] = True
                _OMNI_STATE["last_checkpoint_id"] = rb.checkpoint_id
                _OMNI_STATE["last_op_reason"] = f"discarded proposal ({rb.reason})"
                _OMNI_STATE["mode"] = "idle"
                _tag_all_redraws()
                return {"FINISHED"}
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["mode"] = "failed"
            _OMNI_STATE["last_op_reason"] = f"discard rollback failed: {rb.reason}"
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            _tag_all_redraws()
            return {"CANCELLED"}
        _OMNI_STATE["last_op_ok"] = False
        _OMNI_STATE["mode"] = "failed"
        _OMNI_STATE["last_op_reason"] = "Select a mesh object to discard proposal"
        _tag_all_redraws()
        return {"CANCELLED"}


class ATLAS_OT_reload_ui_tokens(bpy.types.Operator):
    """Reload atlas_ui_schema.json and atlas_ui.user.json overrides."""

    bl_idname = "atlas.reload_ui_tokens"
    bl_label = "Atlas: Reload UI Tokens"

    def execute(self, context):
        _tok, problems = load_tokens()
        self.report({"INFO"}, f"Reloaded {_tok.get('schema', 'atlas-creative-ui')} ({len(problems)} notes)")
        return {"FINISHED"}


def _on_free_camera_prop_update(wm, context) -> None:
    if wm.get("atlas_free_camera_syncing"):
        return
    apply_free_camera_state(
        enabled=bool(wm.atlas_free_camera),
        meshmixer_mouse=bool(wm.atlas_meshmixer_mouse),
        persist=True,
        context=context,
    )
    _tag_all_redraws()


def _on_meshmixer_mouse_prop_update(wm, context) -> None:
    if wm.get("atlas_free_camera_syncing"):
        return
    # Enabling Meshmixer mouse bindings activates Free Camera if currently OFF; disabling keeps Free Camera state
    want_mm = bool(wm.atlas_meshmixer_mouse)
    want_fc = True if want_mm else bool(wm.atlas_free_camera)
    apply_free_camera_state(
        enabled=want_fc,
        meshmixer_mouse=want_mm,
        persist=True,
        context=context,
    )
    _tag_all_redraws()


class ATLAS_OT_free_camera_toggle(bpy.types.Operator):
    """Toggle Optional Free Camera (Meshmixer Style: pole-less Trackball + surface auto-depth pivot)."""

    bl_idname = "atlas.free_camera_toggle"
    bl_label = "Atlas: Toggle Free Camera (Meshmixer Style)"

    action: bpy.props.EnumProperty(
        name="Action",
        items=(
            ("TOGGLE", "Toggle", "Toggle Free Camera state"),
            ("ENABLE", "Enable", "Enable Free Camera (Trackball + Depth Pivot)"),
            ("DISABLE", "Disable", "Disable Free Camera and restore prior Blender defaults"),
        ),
        default="TOGGLE",
    )

    def execute(self, context):
        wm = context.window_manager
        cur = bool(getattr(wm, "atlas_free_camera", False))
        target = (not cur) if self.action == "TOGGLE" else (self.action == "ENABLE")
        state = apply_free_camera_state(enabled=target, persist=True, context=context)
        self.report(
            {"INFO"},
            f"Free Camera {'ON' if state['free_camera_enabled'] else 'OFF'} "
            f"(orbit={state['view_rotate_method']}, depth_pivot={state['use_mouse_depth_navigate']}, "
            f"meshmixer_mouse={state['meshmixer_mouse_bindings']})",
        )
        _tag_all_redraws()
        return {"FINISHED"}


class ATLAS_OT_meshmixer_mouse_toggle(bpy.types.Operator):
    """Toggle optional Meshmixer mouse bindings (RMB orbit / MMB pan / wheel zoom; cleanly reverts when OFF)."""

    bl_idname = "atlas.meshmixer_mouse_toggle"
    bl_label = "Atlas: Toggle Meshmixer Mouse Bindings"

    action: bpy.props.EnumProperty(
        name="Action",
        items=(
            ("TOGGLE", "Toggle", "Toggle Meshmixer mouse bindings"),
            ("ENABLE", "Enable", "Enable Meshmixer mouse bindings (RMB orbit / MMB pan)"),
            ("DISABLE", "Disable", "Disable Meshmixer mouse bindings and restore Blender keymap"),
        ),
        default="TOGGLE",
    )

    def execute(self, context):
        wm = context.window_manager
        cur_mm = bool(getattr(wm, "atlas_meshmixer_mouse", False))
        target_mm = (not cur_mm) if self.action == "TOGGLE" else (self.action == "ENABLE")
        target_fc = True if target_mm else bool(getattr(wm, "atlas_free_camera", False))
        state = apply_free_camera_state(
            enabled=target_fc,
            meshmixer_mouse=target_mm,
            persist=True,
            context=context,
        )
        self.report(
            {"INFO"},
            f"Meshmixer Mouse {'ON' if state['meshmixer_mouse_bindings'] else 'OFF'} "
            f"(active_bindings={state['meshmixer_keymaps_active']})",
        )
        _tag_all_redraws()
        return {"FINISHED"}


class ATLAS_OT_level_horizon(bpy.types.Operator):
    """Snap the 3D viewport horizon upright (world +Z up) while preserving viewing direction."""

    bl_idname = "atlas.level_horizon"
    bl_label = "Atlas: Level Horizon"

    def execute(self, context):
        res = level_view3d_horizon(context=context)
        if not res.get("ok"):
            _OMNI_STATE["last_op_ok"] = False
            _OMNI_STATE["last_op_reason"] = res.get("error", "No 3D viewport found to level")
            self.report({"WARNING"}, _OMNI_STATE["last_op_reason"])
            return {"CANCELLED"}
        _OMNI_STATE["last_op_ok"] = True
        _OMNI_STATE["last_op_reason"] = f"Leveled horizon (right_z={res['right_z_after']}, up_z={res['up_z_after']})"
        _tag_all_redraws()
        self.report({"INFO"}, _OMNI_STATE["last_op_reason"])
        return {"FINISHED"}


class ATLAS_PT_free_camera_popover(bpy.types.Panel):
    """Viewport header popover for Free Camera (Meshmixer Style) options & Level Horizon."""

    bl_label = "Free Camera (Meshmixer Style)"
    bl_idname = "ATLAS_PT_free_camera_popover"
    bl_space_type = "VIEW_3D"
    bl_region_type = "HEADER"

    def draw(self, context):
        wm = context.window_manager
        layout = self.layout
        layout.ui_units_x = 13
        layout.label(text="Free Camera (Meshmixer Style)", icon="ORIENTATION_GIMBAL")
        layout.prop(wm, "atlas_free_camera", text="Trackball + Surface Depth Pivot")
        sub = layout.row()
        sub.enabled = bool(getattr(wm, "atlas_free_camera", False))
        sub.prop(wm, "atlas_meshmixer_mouse", text="Meshmixer Mouse (RMB Orbit / MMB Pan)")
        layout.separator()
        layout.operator("atlas.level_horizon", text="Level Horizon (Ctrl+Alt+H)", icon="AXIS_TOP")
        if bool(getattr(wm, "atlas_free_camera", False)):
            op = layout.operator("atlas.free_camera_toggle", text="Restore Blender Turntable", icon="LOOP_BACK")
            op.action = "DISABLE"


def _deferred_gui_bootstrap() -> float | None:
    """Apply Atlas_Dark theme and enter v1.1 Zero-Chrome Creative Mode once GUI window is live."""
    if bpy.app.background:
        return None
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None or not wm.windows:
        return 0.1
    try:
        bpy.context.preferences.view.show_splash = False
    except Exception:
        pass
    apply_atlas_theme()
    _ensure_topbar_hook()
    start_mode = os.environ.get("ATLAS_START_MODE") or _TOK.get("modes", {}).get("default", "creative")
    if start_mode == "creative" and not getattr(wm, "atlas_creative", False):
        win = wm.windows[0]
        area = _largest_view3d(win)
        if area is not None:
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if region is not None:
                with bpy.context.temp_override(window=win, area=area, region=region):
                    bpy.ops.atlas.mode_toggle()
    return None


_CLASSES = (
    ATLAS_OT_mode_toggle,
    ATLAS_OT_omni_focus,
    ATLAS_OT_omni_sketch,
    ATLAS_OT_toggle_ledger,
    ATLAS_OT_load_hero_scene,
    ATLAS_OT_audit_mesh,
    ATLAS_OT_repair_mesh,
    ATLAS_OT_omni_health,
    ATLAS_OT_omni_brush_run,
    ATLAS_OT_omni_fork,
    ATLAS_OT_omni_blend,
    ATLAS_OT_ledger_rollback,
    ATLAS_OT_proposal_keep,
    ATLAS_OT_proposal_discard,
    ATLAS_OT_reload_ui_tokens,
    ATLAS_OT_free_camera_toggle,
    ATLAS_OT_meshmixer_mouse_toggle,
    ATLAS_OT_level_horizon,
    ATLAS_PT_free_camera_popover,
)


def register() -> None:
    global _DRAW_HANDLE
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.atlas_creative = bpy.props.BoolProperty(name="Atlas Creative Mode", default=False)
    bpy.types.WindowManager.atlas_reveal_ledger = bpy.props.BoolProperty(name="Atlas Reveal Ledger", default=False)
    bpy.types.WindowManager.atlas_reveal_toggle = bpy.props.BoolProperty(name="Atlas Reveal Mode Toggle", default=False)
    bpy.types.WindowManager.atlas_free_camera = bpy.props.BoolProperty(
        name="Free Camera (Meshmixer Style)",
        description="Pole-less Trackball spherical tumble + cursor-surface auto-depth pivot (OFF preserves stock Blender Turntable)",
        default=False,
        update=_on_free_camera_prop_update,
    )
    bpy.types.WindowManager.atlas_meshmixer_mouse = bpy.props.BoolProperty(
        name="Meshmixer Mouse Bindings",
        description="Optional RMB orbit / MMB pan / wheel zoom bindings (cleanly reverts to Blender keymap when OFF)",
        default=False,
        update=_on_meshmixer_mouse_prop_update,
    )
    load_tokens()
    _ensure_topbar_hook()
    _ensure_free_camera_hotkeys()
    for hlist in (bpy.app.handlers.load_post, bpy.app.handlers.load_factory_startup_post):
        if _on_post_startup_or_load not in hlist:
            hlist.append(_on_post_startup_or_load)
    if _on_save_post not in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.append(_on_save_post)
    for ulist in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _sync_ledger_head_on_undo_redo not in ulist:
            ulist.append(_sync_ledger_head_on_undo_redo)

    wm = getattr(bpy.context, "window_manager", None)
    kc = wm.keyconfigs.addon if wm and wm.keyconfigs else None
    if not bpy.app.background:
        _DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(_draw_hud, (), "WINDOW", "POST_PIXEL")
        if kc is not None:
            km = kc.keymaps.new(name="Window", space_type="EMPTY")
            raw_key = str(_TOK.get("keybinds", {}).get("mode_toggle", "Ctrl+F10")).strip()
            parts = [p for p in raw_key.upper().split("+") if p] or ["CTRL", "F10"]
            mods = {m.lower(): True for m in parts[:-1] if m in ("CTRL", "SHIFT", "ALT")}
            try:
                kmi = km.keymap_items.new("atlas.mode_toggle", parts[-1], "PRESS", **mods)
            except TypeError:
                print(f"Atlas UI: keybinds.mode_toggle {raw_key!r} is not a Blender key, Ctrl+F10 used")
                kmi = km.keymap_items.new("atlas.mode_toggle", "F10", "PRESS", ctrl=True)
            _KEYMAPS.append((km, kmi))
            km_fr = kc.keymaps.new(name="Frames", space_type="EMPTY"); _KEYMAPS.append((km_fr, km_fr.keymap_items.new("atlas.omni_focus", "SPACE", "PRESS", head=True)))
            km_v3d = kc.keymaps.new(name="3D View", space_type="VIEW_3D"); _KEYMAPS.append((km_v3d, km_v3d.keymap_items.new("atlas.omni_sketch", "D", "PRESS", head=True)))
            _KEYMAPS.append((km_v3d, km_v3d.keymap_items.new("atlas.ledger_toggle", "L", "PRESS", head=True)))
        bpy.app.timers.register(_drain_async_queue, first_interval=0.2, persistent=True)
        if os.environ.get("ATLAS_NO_AUTO_CREATIVE") != "1":
            bpy.app.timers.register(_deferred_gui_bootstrap, first_interval=0.25)


def unregister() -> None:
    global _DRAW_HANDLE, _TOPBAR_HOOKED, _TOPBAR_ORIG_MENUS_DRAW, _VIEW3D_HEADER_HOOKED, _USERPREF_NAV_HOOKED, _FREE_CAM_BOOTSTRAPPED
    _FREE_CAM_BOOTSTRAPPED = False
    remove_meshmixer_keymaps()
    for hlist in (bpy.app.handlers.load_post, bpy.app.handlers.load_factory_startup_post):
        while _on_post_startup_or_load in hlist:
            hlist.remove(_on_post_startup_or_load)
    while _on_save_post in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.remove(_on_save_post)
    for ulist in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        while _sync_ledger_head_on_undo_redo in ulist:
            ulist.remove(_sync_ledger_head_on_undo_redo)
    if _TOPBAR_HOOKED and hasattr(bpy.types, "TOPBAR_HT_upper_bar"):
        try:
            bpy.types.TOPBAR_HT_upper_bar.remove(_draw_topbar_just_create)
        except ValueError:
            pass
    _TOPBAR_HOOKED = False
    if _TOPBAR_ORIG_MENUS_DRAW is not None and hasattr(bpy.types, "TOPBAR_MT_editor_menus"):
        bpy.types.TOPBAR_MT_editor_menus.draw = _TOPBAR_ORIG_MENUS_DRAW
        _TOPBAR_ORIG_MENUS_DRAW = None
    if _VIEW3D_HEADER_HOOKED and hasattr(bpy.types, "VIEW3D_HT_header"):
        try:
            bpy.types.VIEW3D_HT_header.remove(_draw_view3d_header_free_camera)
        except ValueError:
            pass
    _VIEW3D_HEADER_HOOKED = False
    if _USERPREF_NAV_HOOKED and hasattr(bpy.types, "USERPREF_PT_navigation_orbit"):
        try:
            bpy.types.USERPREF_PT_navigation_orbit.remove(_draw_userpref_free_camera)
        except ValueError:
            pass
    _USERPREF_NAV_HOOKED = False
    for km, kmi in _KEYMAPS:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _KEYMAPS.clear()
    if _DRAW_HANDLE is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLE, "WINDOW")
        _DRAW_HANDLE = None
    for prop in ("atlas_creative", "atlas_reveal_ledger", "atlas_reveal_toggle", "atlas_free_camera", "atlas_meshmixer_mouse"):
        if hasattr(bpy.types.WindowManager, prop):
            delattr(bpy.types.WindowManager, prop)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
