"""Live windowed screenshot capture harness for Atlas Forge 5.2.5 LTS (Desktop GUI).

Run under virtual display with CPU Vulkan Lavapipe (0 GPUs):
  xvfb-run -a -s "-screen 0 1440x900x24" env CUDA_VISIBLE_DEVICES="" \
    VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json ATLAS_NO_AUTO_CREATIVE=1 \
    <blender_bin> --factory-startup --gpu-backend vulkan --window-geometry 0 0 1440 900 \
    --python tools/capture_windowed_screenshots.py -- \
    --out-dir ./screenshots
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import bpy
import atlas_omni


def _parse_out_dir() -> Path:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    for i, a in enumerate(argv):
        if a == "--out-dir" and i + 1 < len(argv):
            return Path(argv[i + 1])
    return Path(__file__).resolve().parent.parent / "screenshots"


OUT_DIR = _parse_out_dir()
OUT_DIR.mkdir(parents=True, exist_ok=True)
SHADING_MODE = os.environ.get("ATLAS_CAPTURE_SHADING", "MATERIAL")
STATE = {"step": 0, "report": {}}


def _find_view3d(win):
    areas = [a for a in win.screen.areas if a.type == "VIEW_3D"]
    return max(areas, key=lambda a: a.width * a.height) if areas else None


def _tag_redraw(win) -> None:
    # Avoid bpy.ops.wm.redraw_timer(DRAW_WIN_SWAP), which can segfault under Vulkan Lavapipe
    # after screen transitions; normal timer ticks flush swaps safely via Blender's event loop.
    for a in win.screen.areas:
        a.tag_redraw()


def _capture(win, path: Path) -> None:
    area = _find_view3d(win) or win.screen.areas[0]
    region = next((r for r in area.regions if r.type == "WINDOW"), area.regions[0])
    with bpy.context.temp_override(window=win, screen=win.screen, area=area, region=region):
        bpy.ops.screen.screenshot(filepath=str(path))


def _tick() -> float | None:
    wm = bpy.context.window_manager
    if not wm.windows:
        return 0.2
    win = wm.windows[0]
    step = STATE["step"]

    try:
        if step == 0:
            STATE["report"]["version"] = bpy.app.version_string
            STATE["report"]["initial_areas"] = len(win.screen.areas)
            try:
                bpy.context.preferences.view.show_splash = False
            except Exception:
                pass
            theme_ok = atlas_omni.apply_atlas_theme()
            STATE["report"]["theme_applied"] = theme_ok
            STATE["report"]["blf_fonts_after_theme"] = dict(atlas_omni._FONTS)

            # Build lit Atlas Orrery Hero Scene directly in the active window (preserving workspace)
            bpy.ops.object.select_all(action="SELECT")
            bpy.ops.object.delete(use_global=False)
            hero_res = _build_hero_preserving_layout()
            STATE["report"]["hero_objects"] = hero_res

            v3d = _find_view3d(win)
            if v3d is not None:
                sp = v3d.spaces.active
                sp.shading.type = SHADING_MODE
                if SHADING_MODE == "MATERIAL":
                    sp.shading.use_scene_lights = True
                    sp.shading.use_scene_world = False
                    sp.shading.studiolight_intensity = 0.45
                    sp.shading.studiolight_background_alpha = 0.0
                elif SHADING_MODE == "SOLID":
                    sp.shading.light = "STUDIO"
                    sp.shading.color_type = "MATERIAL"
                if sp.region_3d:
                    sp.region_3d.view_perspective = "CAMERA"
                    sp.region_3d.view_camera_zoom = 22.0
            _tag_redraw(win)
            STATE["step"] = 1
            return 1.5

        if step == 1:
            # Enter v1.1 Zero-Chrome Creative Mode
            v3d = _find_view3d(win)
            reg = next(r for r in v3d.regions if r.type == "WINDOW")
            with bpy.context.temp_override(window=win, screen=win.screen, area=v3d, region=reg):
                bpy.ops.atlas.mode_toggle()
            STATE["report"]["creative_mode_active"] = bool(wm.atlas_creative)
            STATE["report"]["creative_areas"] = len(win.screen.areas)
            _tag_redraw(win)
            STATE["step"] = 2
            return 1.5

        if step == 2:
            # Capture ZERO-CHROME Creative Mode at rest (viewport + floating Prompt/Mic bar ONLY)
            p_creative = OUT_DIR / "blender_creative_mode.png"
            _capture(win, p_creative)
            STATE["report"]["creative_png"] = str(p_creative)
            STATE["report"]["creative_bytes"] = p_creative.stat().st_size if p_creative.is_file() else 0
            STATE["report"]["omni_rect_px"] = list(atlas_omni._OMNI_STATE["last_omni_rect"])

            # Suppress ONLY the Omni Input HUD for atlas-creative-ui/v1.1 modes.creative.zero_chrome_test
            atlas_omni._OMNI_STATE["suppress_hud"] = True
            _tag_redraw(win)
            STATE["step"] = 3
            return 0.8

        if step == 3:
            p_no_hud = OUT_DIR / "blender_creative_no_hud_ref.png"
            _capture(win, p_no_hud)
            atlas_omni._OMNI_STATE["suppress_hud"] = False
            STATE["report"]["no_hud_ref_png"] = str(p_no_hud)
            STATE["report"]["no_hud_ref_bytes"] = p_no_hud.stat().st_size if p_no_hud.is_file() else 0

            # Exercise on-demand reveals (corner mode toggle + bottom-edge Verified Ledger strip)
            wm.atlas_reveal_toggle = True
            wm.atlas_reveal_ledger = True
            _tag_redraw(win)
            STATE["step"] = 4
            return 0.7

        if step == 4:
            p_rev = OUT_DIR / "blender_creative_revealed.png"
            _capture(win, p_rev)
            STATE["report"]["revealed_png"] = str(p_rev)
            STATE["report"]["revealed_bytes"] = p_rev.stat().st_size if p_rev.is_file() else 0
            STATE["report"]["revealed_omni_rect_px"] = list(atlas_omni._OMNI_STATE["last_omni_rect"])

            # Dismiss both reveals and return to rest state for post-reveal zero_chrome_test
            wm.atlas_reveal_toggle = False
            wm.atlas_reveal_ledger = False
            _tag_redraw(win)
            STATE["step"] = 5
            return 0.7

        if step == 5:
            p_after_rev = OUT_DIR / "blender_creative_after_reveal.png"
            _capture(win, p_after_rev)
            STATE["report"]["after_reveal_png"] = str(p_after_rev)
            STATE["report"]["after_reveal_bytes"] = p_after_rev.stat().st_size if p_after_rev.is_file() else 0

            # Show interactive Prompt/Mic focused state with live typed prompt
            atlas_omni._OMNI_STATE["mode"] = "focused"
            atlas_omni._OMNI_STATE["draft"] = "make the emerald core glow brighter and bevel the plinth"
            _tag_redraw(win)
            STATE["step"] = 6
            return 0.7

        if step == 6:
            p_prompt = OUT_DIR / "blender_creative_prompt_active.png"
            _capture(win, p_prompt)
            STATE["report"]["prompt_active_png"] = str(p_prompt)
            STATE["report"]["prompt_active_bytes"] = p_prompt.stat().st_size if p_prompt.is_file() else 0

            # Reset draft & toggle Ctrl+F10 -> Power User Mode
            atlas_omni._OMNI_STATE["mode"] = "idle"
            atlas_omni._OMNI_STATE["draft"] = ""
            v3d = _find_view3d(win)
            reg = next(r for r in v3d.regions if r.type == "WINDOW")
            with bpy.context.temp_override(window=win, screen=win.screen, area=v3d, region=reg):
                bpy.ops.atlas.mode_toggle()
            STATE["report"]["power_user_active"] = not bool(wm.atlas_creative)
            STATE["report"]["power_user_areas"] = len(win.screen.areas)
            _tag_redraw(win)
            STATE["step"] = 7
            return 1.2

        if step == 7:
            p_power = OUT_DIR / "blender_power_user_mode.png"
            _capture(win, p_power)
            STATE["report"]["power_user_png"] = str(p_power)
            STATE["report"]["power_user_bytes"] = p_power.stat().st_size if p_power.is_file() else 0

            # Full Ctrl+F10 round-trip back into Creative Mode for post-roundtrip zero_chrome_test
            v3d = _find_view3d(win)
            reg = next(r for r in v3d.regions if r.type == "WINDOW")
            with bpy.context.temp_override(window=win, screen=win.screen, area=v3d, region=reg):
                bpy.ops.atlas.mode_toggle()
            STATE["report"]["roundtrip_creative_active"] = bool(wm.atlas_creative)
            STATE["report"]["roundtrip_creative_areas"] = len(win.screen.areas)
            _tag_redraw(win)
            STATE["step"] = 8
            return 1.0

        if step == 8:
            p_after_rt = OUT_DIR / "blender_creative_after_roundtrip.png"
            _capture(win, p_after_rt)
            STATE["report"]["after_roundtrip_png"] = str(p_after_rt)
            STATE["report"]["after_roundtrip_bytes"] = p_after_rt.stat().st_size if p_after_rt.is_file() else 0

            rep_path = OUT_DIR / "capture_report.json"
            rep_path.write_text(json.dumps(STATE["report"], indent=2), encoding="utf-8")
            print("ATLAS_WINDOWED_CAPTURE_PASS:", json.dumps(STATE["report"]))
            bpy.ops.wm.quit_blender()
            return None
    except Exception as exc:
        import traceback

        traceback.print_exc()
        STATE["report"]["error"] = f"{type(exc).__name__}: {exc}"
        (OUT_DIR / "capture_report.json").write_text(json.dumps(STATE["report"], indent=2), encoding="utf-8")
        bpy.ops.wm.quit_blender()
        return None
    return None


def _build_hero_preserving_layout() -> int:
    """Build the Atlas Orrery Hero Scene objects/world/camera while preserving the UI workspace."""
    from atlas_omni import hero_scene
    from mathutils import Vector

    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.length_unit = "MILLIMETERS"
    scene.render.resolution_x = 1440
    scene.render.resolution_y = 900
    # Keep viewport EEVEE deterministic across HUD-on vs HUD-off captures for pixel-exact zero_chrome_test
    if hasattr(scene, "eevee"):
        if hasattr(scene.eevee, "taa_samples"):
            scene.eevee.taa_samples = 1
        if hasattr(scene.eevee, "use_taa_reprojection"):
            scene.eevee.use_taa_reprojection = False
        if hasattr(scene.eevee, "use_shadow_jitter_viewport"):
            scene.eevee.use_shadow_jitter_viewport = False

    hero_col = bpy.data.collections.new("AtlasHero")
    stage_col = bpy.data.collections.new("AtlasStudioStage")
    scene.collection.children.link(hero_col)
    scene.collection.children.link(stage_col)

    world = bpy.data.worlds.new("AtlasStudioWorld")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = hero_scene._hex_to_linear_rgba("#090A0B")
        bg.inputs["Strength"].default_value = 0.15

    mat_obsidian = hero_scene._make_pbr_material(
        "AtlasObsidianBasalt", "#101214", metallic=0.06, roughness=0.40, coat=0.18, micro_bump=0.08
    )
    mat_gunmetal = hero_scene._make_pbr_material(
        "AtlasGunmetalTitanium", "#23282C", metallic=0.92, roughness=0.22, coat=0.10, micro_bump=0.03
    )
    mat_brass = hero_scene._make_pbr_material(
        "AtlasBrushedBrass", "#D2AE6D", metallic=0.96, roughness=0.20, micro_bump=0.04
    )
    mat_silver = hero_scene._make_pbr_material("AtlasSatinTitanium", "#C6CCC9", metallic=0.94, roughness=0.18)
    mat_crystal = hero_scene._make_pbr_material(
        "AtlasEmeraldCrystal",
        "#1A4B16",
        metallic=0.0,
        roughness=0.06,
        coat=0.80,
        transmission=0.82,
        ior=1.54,
        emission_hex="#468B22",
        emission_strength=0.40,
    )
    # Smooth blended emerald glass so the luminous Atlas-lime inner core shines cleanly without dither stipple
    for n in mat_crystal.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED" and "Alpha" in n.inputs:
            n.inputs["Alpha"].default_value = 0.42
    if hasattr(mat_crystal, "surface_render_method"):
        mat_crystal.surface_render_method = "BLENDED"

    mat_core_glow = hero_scene._make_pbr_material(
        "AtlasLimeCoreGlow", "#82C232", roughness=0.12, emission_hex="#A5DB5C", emission_strength=16.0
    )
    # Deep obsidian gallery cyclorama (low albedo keeps the studio backdrop velvety dark under EEVEE lights)
    mat_cyc = hero_scene._make_pbr_material("AtlasCyclorama", "#030405", metallic=0.0, roughness=0.58)

    hero_scene._create_fluted_pedestal(hero_col, mat_obsidian, mat_brass)
    hero_scene._create_cyclorama(stage_col, mat_cyc)

    center = (0.0, 0.0, 0.090)
    hero_scene._create_chamfered_ring(
        "AtlasOuterRing", hero_col, mat_gunmetal, major_r=0.046, thickness=0.0042, width=0.0072, center=center, rot_deg=(72.0, 18.0, 22.0)
    )
    hero_scene._create_chamfered_ring(
        "AtlasMiddleBrassRing", hero_col, mat_brass, major_r=0.036, thickness=0.0034, width=0.0056, center=center, rot_deg=(58.0, -44.0, -30.0)
    )
    hero_scene._create_chamfered_ring(
        "AtlasInnerTitaniumRing", hero_col, mat_silver, major_r=0.026, thickness=0.0026, width=0.0042, center=center, rot_deg=(106.0, 28.0, 64.0)
    )

    hero_crystal = hero_scene._create_faceted_crystal(
        "AtlasHeroCrystal", hero_col, mat_crystal, center=center, radius=0.0155, height=0.042, sides=6
    )
    hero_scene._create_faceted_crystal(
        "AtlasLimeCore", hero_col, mat_core_glow, center=center, radius=0.0072, height=0.024, sides=6
    )

    for sname, sloc, srad, smat in (
        ("AtlasSatellite_01", (0.042, -0.022, 0.118), 0.0045, mat_brass),
        ("AtlasSatellite_02", (-0.044, -0.010, 0.072), 0.0038, mat_silver),
        ("AtlasSatellite_03", (0.018, 0.030, 0.132), 0.0032, mat_core_glow),
    ):
        hero_scene._create_faceted_crystal(sname, hero_col, smat, center=sloc, radius=srad, height=srad * 2.4, sides=4)

    hero_scene._add_area_light(
        "AtlasKeyLight", stage_col, location=(-0.24, -0.32, 0.27), target=(0.0, 0.0, 0.082), energy=1.6, size=0.18, color_hex="#FFF0D8", spread_deg=48.0
    )
    hero_scene._add_area_light(
        "AtlasFillLight", stage_col, location=(0.32, -0.22, 0.16), target=(0.0, 0.0, 0.075), energy=0.45, size=0.26, color_hex="#8AC4E8", spread_deg=65.0
    )
    hero_scene._add_area_light(
        "AtlasRimLimeLight", stage_col, location=(0.16, 0.24, 0.22), target=(0.0, 0.0, 0.092), energy=2.8, size=0.14, color_hex="#9CE04A", spread_deg=36.0
    )
    hero_scene._add_area_light(
        "AtlasRimWarmLight", stage_col, location=(-0.20, 0.22, 0.17), target=(0.0, 0.0, 0.070), energy=1.3, size=0.14, color_hex="#F0C770", spread_deg=40.0
    )

    cam_data = bpy.data.cameras.new("AtlasStudioCamera")
    cam_data.lens = 64.0
    cam_data.clip_start = 0.005
    cam_data.clip_end = 10.0
    cam_data.show_passepartout = False
    cam_data.passepartout_alpha = 0.0
    cam_obj = bpy.data.objects.new("AtlasStudioCamera", cam_data)
    stage_col.objects.link(cam_obj)
    cam_obj.location = Vector((0.068, -0.585, 0.155))
    cam_obj.rotation_euler = (Vector((0.0, 0.0, 0.064)) - cam_obj.location).to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam_obj

    scene.view_settings.view_transform = "AgX"
    try:
        scene.view_settings.look = "AgX - Punchy"
    except TypeError:
        scene.view_settings.look = "None"
    bpy.context.view_layer.objects.active = hero_crystal
    hero_crystal.select_set(True)
    return len(hero_col.objects)


bpy.app.timers.register(_tick, first_interval=0.6)
