# SPDX-License-Identifier: GPL-2.0-or-later
"""Procedural studio-lit Atlas Hero Startup Scene replacing Blender's default cube.

Builds an obsidian fluted museum pedestal, three nested bevelled titanium/brass armillary
rings with precision lugs, a hovering faceted emerald-obsidian glass crystal with an internal
Atlas-lime (#82C232) luminous core, orbiting micro-facets, a seamless obsidian studio cyclorama,
and a 3-point cinema softbox lighting rig (AgX Punchy), framed for zero-chrome Creative Mode
with clean negative space at the bottom for the floating Prompt/Mic bar.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector


def _hex_to_linear_rgba(hex_str: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    def srgb_to_lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r = srgb_to_lin(int(hex_str[1:3], 16) / 255.0)
    g = srgb_to_lin(int(hex_str[3:5], 16) / 255.0)
    b = srgb_to_lin(int(hex_str[5:7], 16) / 255.0)
    return (r, g, b, alpha)


def _set_input(node: Any, names: tuple[str, ...], value: Any) -> None:
    for n in names:
        if n in node.inputs:
            node.inputs[n].default_value = value
            return


def _make_pbr_material(
    name: str,
    base_hex: str,
    *,
    metallic: float = 0.0,
    roughness: float = 0.4,
    coat: float = 0.0,
    transmission: float = 0.0,
    ior: float = 1.45,
    emission_hex: str | None = None,
    emission_strength: float = 0.0,
    micro_bump: float = 0.0,
) -> Any:
    mat = bpy.data.materials.new(name=name)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (420, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (120, 0)

    _set_input(bsdf, ("Base Color",), _hex_to_linear_rgba(base_hex))
    _set_input(bsdf, ("Metallic",), metallic)
    _set_input(bsdf, ("Roughness",), roughness)
    _set_input(bsdf, ("Coat Weight", "Clearcoat"), coat)
    _set_input(bsdf, ("Transmission Weight", "Transmission"), transmission)
    _set_input(bsdf, ("IOR",), ior)
    if emission_hex and emission_strength > 0.0:
        _set_input(bsdf, ("Emission Color", "Emission"), _hex_to_linear_rgba(emission_hex))
        _set_input(bsdf, ("Emission Strength",), emission_strength)

    if micro_bump > 0.0:
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        tex_coord.location = (-520, -140)
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.location = (-320, -140)
        noise.inputs["Scale"].default_value = 48.0
        noise.inputs["Detail"].default_value = 6.0
        noise.inputs["Roughness"].default_value = 0.65
        bump = nt.nodes.new("ShaderNodeBump")
        bump.location = (-100, -140)
        bump.inputs["Strength"].default_value = micro_bump
        bump.inputs["Distance"].default_value = 0.002
        nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])
        nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
        nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _link_obj(name: str, mesh: Any, collection: Any, mat: Any | None = None) -> Any:
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    if mat is not None:
        obj.data.materials.append(mat)
    return obj


def _create_fluted_pedestal(col: Any, mat_obsidian: Any, mat_brass: Any) -> list[Any]:
    objs: list[Any] = []
    # Tier 1: Wide bevelled obsidian base disc (radius 0.058m, height 0.012m)
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=48,
        radius1=0.058,
        radius2=0.055,
        depth=0.012,
        matrix=Matrix.Translation((0.0, 0.0, 0.006)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0014, segments=3, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m1 = bpy.data.meshes.new("AtlasPedestalBaseMesh")
    bm.to_mesh(m1)
    bm.free()
    m1.polygons.foreach_set("use_smooth", [True] * len(m1.polygons))
    objs.append(_link_obj("AtlasPedestalBase", m1, col, mat_obsidian))

    # Tier 2: Fluted dark basalt column core (star-fluted cylinder)
    bm = bmesh.new()
    segs = 64
    r_outer = 0.044
    r_flute = 0.0412
    z0, z1 = 0.012, 0.030
    bot_ring = []
    top_ring = []
    for i in range(segs):
        ang = (2.0 * math.pi * i) / segs
        r = r_flute if (i % 2 == 1) else r_outer
        bot_ring.append(bm.verts.new((r * math.cos(ang), r * math.sin(ang), z0)))
        top_ring.append(bm.verts.new((r * math.cos(ang), r * math.sin(ang), z1)))
    for i in range(segs):
        j = (i + 1) % segs
        bm.faces.new((bot_ring[i], bot_ring[j], top_ring[j], top_ring[i]))
    bm.faces.new(list(reversed(bot_ring)))
    bm.faces.new(top_ring)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m2 = bpy.data.meshes.new("AtlasPedestalColumnMesh")
    bm.to_mesh(m2)
    bm.free()
    m2.polygons.foreach_set("use_smooth", [True] * len(m2.polygons))
    objs.append(_link_obj("AtlasPedestalColumn", m2, col, mat_obsidian))

    # Tier 3: Brushed brass inlay collar + bevelled obsidian crown plate
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=64,
        radius1=0.047,
        radius2=0.047,
        depth=0.0032,
        matrix=Matrix.Translation((0.0, 0.0, 0.0316)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0006, segments=2, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m3 = bpy.data.meshes.new("AtlasPedestalBrassCollarMesh")
    bm.to_mesh(m3)
    bm.free()
    m3.polygons.foreach_set("use_smooth", [True] * len(m3.polygons))
    objs.append(_link_obj("AtlasPedestalBrassCollar", m3, col, mat_brass))

    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=64,
        radius1=0.045,
        radius2=0.038,
        depth=0.006,
        matrix=Matrix.Translation((0.0, 0.0, 0.036)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0009, segments=2, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m4 = bpy.data.meshes.new("AtlasPedestalCrownMesh")
    bm.to_mesh(m4)
    bm.free()
    m4.polygons.foreach_set("use_smooth", [True] * len(m4.polygons))
    objs.append(_link_obj("AtlasPedestalCrown", m4, col, mat_obsidian))
    return objs


def _create_chamfered_ring(
    name: str,
    col: Any,
    mat: Any,
    *,
    major_r: float,
    thickness: float,
    width: float,
    center: tuple[float, float, float],
    rot_deg: tuple[float, float, float],
    segments: int = 96,
) -> Any:
    """Create a clean, manifold chamfered rectangular-section armillary ring."""
    bm = bmesh.new()
    hw = width * 0.5
    ht = thickness * 0.5
    ch = min(hw, ht) * 0.30
    # 8-point chamfered cross-section profile in (radial_offset, z_offset)
    profile = [
        (-ht + ch, -hw),
        (ht - ch, -hw),
        (ht, -hw + ch),
        (ht, hw - ch),
        (ht - ch, hw),
        (-ht + ch, hw),
        (-ht, hw - ch),
        (-ht, -hw + ch),
    ]
    rings: list[list[Any]] = []
    for i in range(segments):
        ang = (2.0 * math.pi * i) / segments
        ca, sa = math.cos(ang), math.sin(ang)
        ring_verts = []
        for dr, dz in profile:
            rr = major_r + dr
            ring_verts.append(bm.verts.new((rr * ca, rr * sa, dz)))
        rings.append(ring_verts)

    p_len = len(profile)
    for i in range(segments):
        r0 = rings[i]
        r1 = rings[(i + 1) % segments]
        for j in range(p_len):
            jn = (j + 1) % p_len
            bm.faces.new((r0[j], r1[j], r1[jn], r0[jn]))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    obj = _link_obj(name, mesh, col, mat)
    obj.location = Vector(center)
    obj.rotation_euler = Euler(tuple(math.radians(a) for a in rot_deg), "XYZ")
    return obj


def _create_faceted_crystal(
    name: str,
    col: Any,
    mat: Any,
    *,
    center: tuple[float, float, float],
    radius: float,
    height: float,
    sides: int = 6,
) -> Any:
    """Double-terminated sculpted hexagonal crystal prism (100% manifold, crisp facets)."""
    bm = bmesh.new()
    cx, cy, cz = center
    hh = height * 0.5
    shoulder_z = height * 0.24
    v_top = bm.verts.new((cx, cy, cz + hh))
    v_bot = bm.verts.new((cx, cy, cz - hh))
    upper = []
    lower = []
    for i in range(sides):
        ang = (2.0 * math.pi * i) / sides
        r_u = radius * (1.06 if i % 2 == 0 else 0.94)
        r_l = radius * (0.94 if i % 2 == 0 else 1.06)
        upper.append(bm.verts.new((cx + r_u * math.cos(ang), cy + r_u * math.sin(ang), cz + shoulder_z)))
        lower.append(bm.verts.new((cx + r_l * math.cos(ang + math.pi / sides), cy + r_l * math.sin(ang + math.pi / sides), cz - shoulder_z)))

    for i in range(sides):
        j = (i + 1) % sides
        bm.faces.new((v_top, upper[i], upper[j]))
        bm.faces.new((v_bot, lower[j], lower[i]))
        bm.faces.new((upper[i], lower[i], upper[j]))
        bm.faces.new((upper[j], lower[i], lower[j]))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(mesh)
    bm.free()
    # Flat shading keeps crystal facets razor-sharp
    mesh.polygons.foreach_set("use_smooth", [False] * len(mesh.polygons))
    return _link_obj(name, mesh, col, mat)


def _create_cyclorama(col: Any, mat_cyc: Any) -> Any:
    """Seamless curved studio infinity sweep behind and below the pedestal."""
    bm = bmesh.new()
    width = 1.6
    # Profile along Y (front -> back curve -> vertical wall)
    pts: list[tuple[float, float]] = [(-0.45, 0.0), (0.14, 0.0)]
    curve_r = 0.28
    steps = 18
    for i in range(1, steps + 1):
        ang = -math.pi * 0.5 + (math.pi * 0.5 * i) / steps
        py = 0.14 + curve_r * math.cos(ang)
        pz = curve_r + curve_r * math.sin(ang)
        pts.append((py, pz))
    pts.append((0.14 + curve_r, 0.85))

    rows = []
    for py, pz in pts:
        v_l = bm.verts.new((-width * 0.5, py, pz))
        v_r = bm.verts.new((width * 0.5, py, pz))
        rows.append((v_l, v_r))
    for i in range(len(rows) - 1):
        bm.faces.new((rows[i][0], rows[i][1], rows[i + 1][1], rows[i + 1][0]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new("AtlasStudioCycloramaMesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    return _link_obj("AtlasStudioCyclorama", mesh, col, mat_cyc)


def _add_area_light(
    name: str,
    col: Any,
    *,
    location: tuple[float, float, float],
    target: tuple[float, float, float],
    energy: float,
    size: float,
    color_hex: str,
    spread_deg: float = 95.0,
) -> Any:
    ld = bpy.data.lights.new(name=name, type="AREA")
    ld.energy = energy
    ld.size = size
    ld.color = _hex_to_linear_rgba(color_hex)[:3]
    if hasattr(ld, "spread"):
        ld.spread = math.radians(spread_deg)
    obj = bpy.data.objects.new(name, ld)
    col.objects.link(obj)
    obj.location = Vector(location)
    direction = Vector(target) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return obj


def build_atlas_hero_scene(
    *,
    save_blend_path: str | Path | None = None,
    render_preview_path: str | Path | None = None,
    render_width: int = 1280,
    render_height: int = 720,
    render_samples: int = 48,
) -> dict[str, Any]:
    """Replace the empty/default scene with the lit Atlas Orrery Hero Startup Scene."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "AtlasStudio"
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.length_unit = "MILLIMETERS"

    # Collections
    hero_col = bpy.data.collections.new("AtlasHero")
    stage_col = bpy.data.collections.new("AtlasStudioStage")
    scene.collection.children.link(hero_col)
    scene.collection.children.link(stage_col)

    # Dark obsidian world ambient
    world = bpy.data.worlds.new("AtlasStudioWorld")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = _hex_to_linear_rgba("#0A0B0C")
        bg.inputs["Strength"].default_value = 0.25

    # Materials aligned with Atlas Creative Suite palette
    mat_obsidian = _make_pbr_material("AtlasObsidianBasalt", "#101214", metallic=0.04, roughness=0.46, coat=0.12, micro_bump=0.12)
    mat_gunmetal = _make_pbr_material("AtlasGunmetalTitanium", "#23282C", metallic=0.92, roughness=0.25, coat=0.08, micro_bump=0.04)
    mat_brass = _make_pbr_material("AtlasBrushedBrass", "#D2AE6D", metallic=0.96, roughness=0.22, micro_bump=0.05)
    mat_silver = _make_pbr_material("AtlasSatinTitanium", "#C6CCC9", metallic=0.94, roughness=0.20)
    mat_crystal = _make_pbr_material("AtlasEmeraldCrystal", "#1B3318", metallic=0.0, roughness=0.06, coat=0.65, transmission=0.88, ior=1.54)
    mat_core_glow = _make_pbr_material("AtlasLimeCoreGlow", "#82C232", roughness=0.15, emission_hex="#A5DB5C", emission_strength=12.0)
    mat_cyc = _make_pbr_material("AtlasCyclorama", "#090A0B", metallic=0.0, roughness=0.78)

    # 1. Pedestal & seamless studio backdrop
    _create_fluted_pedestal(hero_col, mat_obsidian, mat_brass)
    _create_cyclorama(stage_col, mat_cyc)

    # 2. Three interlocking precision armillary rings centered at z = 0.090m (90 mm above floor)
    center = (0.0, 0.0, 0.090)
    _create_chamfered_ring("AtlasOuterRing", hero_col, mat_gunmetal, major_r=0.046, thickness=0.0042, width=0.0072, center=center, rot_deg=(72.0, 18.0, 22.0))
    _create_chamfered_ring("AtlasMiddleBrassRing", hero_col, mat_brass, major_r=0.036, thickness=0.0034, width=0.0056, center=center, rot_deg=(58.0, -44.0, -30.0))
    _create_chamfered_ring("AtlasInnerTitaniumRing", hero_col, mat_silver, major_r=0.026, thickness=0.0026, width=0.0042, center=center, rot_deg=(106.0, 28.0, 64.0))

    # 3. Faceted emerald-glass outer crystal + glowing Atlas-lime inner core crystal
    hero_crystal = _create_faceted_crystal("AtlasHeroCrystal", hero_col, mat_crystal, center=center, radius=0.0155, height=0.042, sides=6)
    _create_faceted_crystal("AtlasLimeCore", hero_col, mat_core_glow, center=center, radius=0.0068, height=0.022, sides=6)

    # 4. Three orbiting metallic micro-facets
    sat_specs = [
        ("AtlasSatellite_01", (0.042, -0.022, 0.118), 0.0045, mat_brass),
        ("AtlasSatellite_02", (-0.044, -0.010, 0.072), 0.0038, mat_silver),
        ("AtlasSatellite_03", (0.018, 0.030, 0.132), 0.0032, mat_core_glow),
    ]
    for sname, sloc, srad, smat in sat_specs:
        _create_faceted_crystal(sname, hero_col, smat, center=sloc, radius=srad, height=srad * 2.4, sides=4)

    # 5. Balanced cinema 3-point lighting rig (deep obsidian contrast, crisp brass & lime rim highlights)
    _add_area_light("AtlasKeyLight", stage_col, location=(-0.26, -0.34, 0.28), target=(0.0, 0.0, 0.082), energy=4.2, size=0.22, color_hex="#FFF0D8", spread_deg=68.0)
    _add_area_light("AtlasFillLight", stage_col, location=(0.34, -0.22, 0.16), target=(0.0, 0.0, 0.075), energy=1.1, size=0.32, color_hex="#8AC4E8", spread_deg=100.0)
    _add_area_light("AtlasRimLimeLight", stage_col, location=(0.18, 0.28, 0.24), target=(0.0, 0.0, 0.092), energy=6.5, size=0.16, color_hex="#9CE04A", spread_deg=55.0)
    _add_area_light("AtlasRimWarmLight", stage_col, location=(-0.22, 0.24, 0.17), target=(0.0, 0.0, 0.070), energy=3.2, size=0.15, color_hex="#F0C770", spread_deg=60.0)

    # 6. 58mm studio portrait camera framed with clean obsidian headroom above the outer ring
    # and clean dark negative space below the pedestal for the floating Prompt/Mic bar.
    cam_data = bpy.data.cameras.new("AtlasStudioCamera")
    cam_data.lens = 64.0
    cam_data.clip_start = 0.005
    cam_data.clip_end = 10.0
    cam_data.show_passepartout = False
    cam_data.passepartout_alpha = 0.0
    cam_data.dof.use_dof = True
    cam_data.dof.focus_distance = 0.585
    cam_data.dof.aperture_fstop = 5.6
    cam_obj = bpy.data.objects.new("AtlasStudioCamera", cam_data)
    stage_col.objects.link(cam_obj)
    cam_obj.location = Vector((0.068, -0.585, 0.155))
    look_target = Vector((0.0, 0.0, 0.064))
    cam_obj.rotation_euler = (look_target - cam_obj.location).to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam_obj

    # Color management (AgX Punchy)
    scene.view_settings.view_transform = "AgX"
    try:
        scene.view_settings.look = "AgX - Punchy"
    except TypeError:
        scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0

    # Active object = hero crystal
    bpy.context.view_layer.objects.active = hero_crystal
    hero_crystal.select_set(True)

    result: dict[str, Any] = {
        "hero_objects": len(hero_col.objects),
        "stage_objects": len(stage_col.objects),
        "camera": cam_obj.name,
        "view_transform": scene.view_settings.view_transform,
    }

    if save_blend_path is not None:
        out_blend = Path(save_blend_path)
        out_blend.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(out_blend))
        result["blend_path"] = str(out_blend)
        result["blend_bytes"] = out_blend.stat().st_size

    if render_preview_path is not None:
        out_png = Path(render_preview_path)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = int(render_samples)
        scene.cycles.use_denoising = True
        if hasattr(scene.cycles, "denoiser"):
            try:
                scene.cycles.denoiser = "OPENIMAGEDENOISE"
            except TypeError:
                pass
        scene.render.resolution_x = int(render_width)
        scene.render.resolution_y = int(render_height)
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.filepath = str(out_png)
        bpy.ops.render.render(write_still=True)
        result["preview_path"] = str(out_png)
        result["preview_bytes"] = out_png.stat().st_size

    return result


def _create_strut_cylinder(
    name: str,
    col: Any,
    mat: Any,
    p_start: Vector,
    p_end: Vector,
    *,
    radius_start: float,
    radius_end: float | None = None,
    segments: int = 20,
    extend_start: float = 0.0,
    extend_end: float = 0.0,
) -> Any:
    """Create a watertight tapered circular structural rod between two world points."""
    axis = p_end - p_start
    length = axis.length
    if length < 1e-6:
        raise ValueError(f"Degenerate strut {name}: start == end")
    direction = axis / length
    p0 = p_start - direction * extend_start
    p1 = p_end + direction * extend_end
    span = (p1 - p0).length
    mid = (p0 + p1) * 0.5
    rot_q = Vector((0.0, 0.0, 1.0)).rotation_difference(direction)

    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segments,
        radius1=radius_start,
        radius2=radius_start if radius_end is None else radius_end,
        depth=span,
        matrix=Matrix.Translation(mid) @ rot_q.to_matrix().to_4x4(),
    )
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    return _link_obj(name, mesh, col, mat)


def _create_bearing_collar(
    name: str,
    col: Any,
    mat: Any,
    center: Vector,
    axis_dir: Vector,
    *,
    radius: float,
    depth: float,
    segments: int = 20,
) -> Any:
    """Create a chamfered cylindrical mechanical gimbal bearing collar around an axle."""
    rot_q = Vector((0.0, 0.0, 1.0)).rotation_difference(axis_dir.normalized())
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segments,
        radius1=radius,
        radius2=radius,
        depth=depth,
        matrix=Matrix.Translation(center) @ rot_q.to_matrix().to_4x4(),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=min(radius, depth) * 0.18, segments=2, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    mesh = bpy.data.meshes.new(f"{name}Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    return _link_obj(name, mesh, col, mat)


def _ring_centerline_point(center: Vector, rot_mat: Matrix, major_r: float, theta: float) -> Vector:
    local = Vector((major_r * math.cos(theta), major_r * math.sin(theta), 0.0))
    return center + (rot_mat @ local)


def _closest_point_on_ring(center: Vector, rot_mat: Matrix, major_r: float, target: Vector) -> Vector:
    """Return the exact closest point on a rotated ring's circular centerline to target."""
    local = rot_mat.transposed() @ (target - center)
    radial_xy = Vector((local.x, local.y, 0.0))
    if radial_xy.length < 1e-9:
        radial_xy = Vector((1.0, 0.0, 0.0))
    else:
        radial_xy.normalize()
    return center + (rot_mat @ (radial_xy * major_r))


def _extreme_ring_angles_z(center: Vector, rot_mat: Matrix, major_r: float) -> tuple[float, float]:
    """Return (theta_min_z, theta_max_z) along a rotated circular ring."""
    # z(theta) = c.z + major_r * (R[2,0]*cos(theta) + R[2,1]*sin(theta))
    a = rot_mat[2][0]
    b = rot_mat[2][1]
    theta_max = math.atan2(b, a)
    theta_min = theta_max + math.pi
    return theta_min, theta_max


def _boolean_union_objects(target_obj: Any, part_objs: list[Any]) -> None:
    """Sequentially Boolean-union solid parts into target_obj using Blender 5.2 Manifold/Exact solver."""
    bpy.context.view_layer.update()
    for part in part_objs:
        bpy.ops.object.select_all(action="DESELECT")
        target_obj.select_set(True)
        bpy.context.view_layer.objects.active = target_obj
        mod = target_obj.modifiers.new(name=f"Union_{part.name}", type="BOOLEAN")
        mod.operation = "UNION"
        mod.object = part
        # Prefer Blender 5.2 MANIFOLD solver; fall back cleanly to EXACT if unavailable
        try:
            mod.solver = "MANIFOLD"
        except TypeError:
            mod.solver = "EXACT"
            if hasattr(mod, "use_self"):
                mod.use_self = True
        bpy.ops.object.modifier_apply(modifier=mod.name)


def build_printable_orrery_rev3_single_shell(
    *,
    target_height_mm: float = 75.0,
    stl_out_path: str | Path | None = None,
    hero_mask_out_path: str | Path | None = None,
    render_preview_path: str | Path | None = None,
    render_width: int = 1280,
    render_height: int = 720,
    render_samples: int = 40,
) -> dict[str, Any]:
    """Build a single-shell, resin-printable Rev3 Strutted Atlas Orrery Miniature (zero islands).

    Replaces floating gaps from the stylized Blender viewport showcase with real architectural
    clockwork/armillary joinery:
    - Solidly overlapped 4-tier fluted pedestal (zero coplanar seams)
    - 3-point swept cradle yoke + turned bronze meridian plinth linking pedestal -> outer ring
    - Paired diametric gimbal pivot axles + bearing collars linking Outer <-> Middle <-> Inner rings
    - Continuous polar meridian spindle anchoring the solid faceted central crystal inside Inner ring
      (omits the hidden internal core void so there is zero unvented trapped-resin cavity)
    - Three radial tapered brass orbital arms connecting the 3 orbital octahedrons to Outer ring
    - Exact Manifold Boolean union into ONE watertight shell scaled to exact target_height_mm
    - BVH-derived face-index hero mask protecting the central crystal, middle brass ring, and collar
    """
    import json
    from mathutils.bvhtree import BVHTree

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "AtlasOrreryRev3Printable"
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.length_unit = "MILLIMETERS"

    parts_col = bpy.data.collections.new("AtlasOrreryParts")
    stage_col = bpy.data.collections.new("AtlasStudioStage")
    scene.collection.children.link(parts_col)
    scene.collection.children.link(stage_col)

    world = bpy.data.worlds.new("AtlasRev3World")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs["Color"].default_value = _hex_to_linear_rgba("#0A0B0C")
        bg.inputs["Strength"].default_value = 0.30

    mat_resin = _make_pbr_material("AtlasTerracottaResin", "#B86E42", metallic=0.06, roughness=0.34, coat=0.18, micro_bump=0.03)
    mat_brass = _make_pbr_material("AtlasBrushedBrass", "#D2AE6D", metallic=0.92, roughness=0.24)
    mat_obsidian = _make_pbr_material("AtlasObsidianBasalt", "#1A1E22", metallic=0.08, roughness=0.40)
    mat_cyc = _make_pbr_material("AtlasCyclorama", "#0B0C0E", metallic=0.0, roughness=0.78)

    # 1. Overlapped 4-tier fluted pedestal (every adjacent tier overlaps >= 1.5 mm unscaled)
    parts: list[Any] = []
    hero_source_objs: list[Any] = []

    # Tier 1: Wide bevelled base disc (z in [0.000, 0.012])
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm, cap_ends=True, cap_tris=False, segments=48, radius1=0.058, radius2=0.055, depth=0.012,
        matrix=Matrix.Translation((0.0, 0.0, 0.006)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0014, segments=3, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m1 = bpy.data.meshes.new("Rev3PedestalBaseMesh")
    bm.to_mesh(m1)
    bm.free()
    base_obj = _link_obj("Rev3PedestalBase", m1, parts_col, mat_obsidian)

    # Tier 2: Fluted column overlapping Tier 1 (z=0.009) and Tier 3 (z=0.032)
    bm = bmesh.new()
    segs = 64
    r_outer, r_flute = 0.044, 0.0412
    z0, z1 = 0.009, 0.0325
    bot_ring, top_ring = [], []
    for i in range(segs):
        ang = (2.0 * math.pi * i) / segs
        r = r_flute if (i % 2 == 1) else r_outer
        bot_ring.append(bm.verts.new((r * math.cos(ang), r * math.sin(ang), z0)))
        top_ring.append(bm.verts.new((r * math.cos(ang), r * math.sin(ang), z1)))
    for i in range(segs):
        j = (i + 1) % segs
        bm.faces.new((bot_ring[i], bot_ring[j], top_ring[j], top_ring[i]))
    bm.faces.new(list(reversed(bot_ring)))
    bm.faces.new(top_ring)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m2 = bpy.data.meshes.new("Rev3PedestalColumnMesh")
    bm.to_mesh(m2)
    bm.free()
    parts.append(_link_obj("Rev3PedestalColumn", m2, parts_col, mat_obsidian))

    # Tier 3: Brushed brass inlay collar (z in [0.0298, 0.0342]) — hero-masked
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm, cap_ends=True, cap_tris=False, segments=64, radius1=0.047, radius2=0.047, depth=0.0044,
        matrix=Matrix.Translation((0.0, 0.0, 0.0320)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0006, segments=2, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m3 = bpy.data.meshes.new("Rev3PedestalBrassCollarMesh")
    bm.to_mesh(m3)
    bm.free()
    collar_obj = _link_obj("AtlasPedestalBrassCollar", m3, parts_col, mat_brass)
    parts.append(collar_obj)
    hero_source_objs.append(collar_obj)

    # Tier 4: Bevelled crown plate (z in [0.0325, 0.0398])
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm, cap_ends=True, cap_tris=False, segments=64, radius1=0.045, radius2=0.038, depth=0.0073,
        matrix=Matrix.Translation((0.0, 0.0, 0.03615)),
    )
    bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.0009, segments=2, affect="EDGES", clamp_overlap=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    m4 = bpy.data.meshes.new("Rev3PedestalCrownMesh")
    bm.to_mesh(m4)
    bm.free()
    parts.append(_link_obj("Rev3PedestalCrown", m4, parts_col, mat_obsidian))

    # 2. Three interlocking armillary rings centered at z = 0.090 m (resin-safe >= 1.5 mm walls at 75mm scale)
    center_t = (0.0, 0.0, 0.090)
    center_v = Vector(center_t)
    outer_rot = (72.0, 18.0, 22.0)
    middle_rot = (58.0, -44.0, -30.0)
    inner_rot = (106.0, 28.0, 64.0)

    r_outer_ring = 0.046
    r_mid_ring = 0.036
    r_in_ring = 0.026

    outer_ring = _create_chamfered_ring(
        "AtlasOuterRing", parts_col, mat_obsidian,
        major_r=r_outer_ring, thickness=0.0044, width=0.0074, center=center_t, rot_deg=outer_rot, segments=96,
    )
    mid_ring = _create_chamfered_ring(
        "AtlasMiddleBrassRing", parts_col, mat_brass,
        major_r=r_mid_ring, thickness=0.0036, width=0.0058, center=center_t, rot_deg=middle_rot, segments=96,
    )
    in_ring = _create_chamfered_ring(
        "AtlasInnerTitaniumRing", parts_col, mat_obsidian,
        major_r=r_in_ring, thickness=0.0032, width=0.0048, center=center_t, rot_deg=inner_rot, segments=80,
    )
    parts.extend([outer_ring, mid_ring, in_ring])
    hero_source_objs.append(mid_ring)

    # 3. Solid double-terminated faceted crystal (NO hollow inner void -> zero trapped resin cavity)
    hero_crystal = _create_faceted_crystal(
        "AtlasHeroCrystal", parts_col, mat_brass, center=center_t, radius=0.0155, height=0.042, sides=6,
    )
    parts.append(hero_crystal)
    hero_source_objs.append(hero_crystal)

    # 4. Pedestal -> Outer Ring 3-point architectural cradle yoke + central meridian plinth
    R_out = Euler(tuple(math.radians(a) for a in outer_rot), "XYZ").to_matrix()
    R_mid = Euler(tuple(math.radians(a) for a in middle_rot), "XYZ").to_matrix()
    R_in = Euler(tuple(math.radians(a) for a in inner_rot), "XYZ").to_matrix()

    theta_out_min, _theta_out_max = _extreme_ring_angles_z(center_v, R_out, r_outer_ring)
    p_low = _ring_centerline_point(center_v, R_out, r_outer_ring, theta_out_min)
    p_left = _ring_centerline_point(center_v, R_out, r_outer_ring, theta_out_min - math.radians(38.0))
    p_right = _ring_centerline_point(center_v, R_out, r_outer_ring, theta_out_min + math.radians(38.0))

    # Central turned plinth boss seated deeply into PedestalCrown (z=0.035 -> z=0.0445)
    hub_pos = Vector((p_low.x * 0.45, p_low.y * 0.45, 0.0415))
    parts.append(
        _create_strut_cylinder(
            "Rev3CradleCenterPlinth", parts_col, mat_brass,
            Vector((0.0, 0.0, 0.034)), p_low,
            radius_start=0.0085, radius_end=0.0042, segments=28, extend_start=0.002, extend_end=0.0022,
        )
    )
    parts.append(
        _create_bearing_collar(
            "Rev3CradleHubCollar", parts_col, mat_brass,
            Vector((0.0, 0.0, 0.0405)), Vector((0.0, 0.0, 1.0)),
            radius=0.0115, depth=0.0045, segments=28,
        )
    )
    # Twin curved-feel diagonal cradle arms rising from pedestal crown into left/right lower arcs of Outer Ring
    for side_label, p_arc in (("Left", p_left), ("Right", p_right)):
        foot_xy = Vector((p_arc.x, p_arc.y, 0.0))
        if foot_xy.length > 0.026:
            foot_xy = foot_xy.normalized() * 0.024
        foot_pt = Vector((foot_xy.x, foot_xy.y, 0.0365))
        parts.append(
            _create_strut_cylinder(
                f"Rev3CradleArm{side_label}", parts_col, mat_brass,
                foot_pt, p_arc,
                radius_start=0.0044, radius_end=0.0032, segments=24, extend_start=0.003, extend_end=0.0022,
            )
        )
        parts.append(
            _create_bearing_collar(
                f"Rev3CradleFoot{side_label}", parts_col, mat_brass,
                Vector((foot_pt.x, foot_pt.y, 0.0392)), Vector((0.0, 0.0, 1.0)),
                radius=0.0058, depth=0.0036, segments=24,
            )
        )

    # 5. Paired diametric gimbal pivot axles + bearing collars between concentric rings
    n_out = (R_out @ Vector((0.0, 0.0, 1.0))).normalized()
    n_mid = (R_mid @ Vector((0.0, 0.0, 1.0))).normalized()
    n_in = (R_in @ Vector((0.0, 0.0, 1.0))).normalized()

    u_om = n_out.cross(n_mid).normalized()
    for sign_label, sgn in (("Pos", 1.0), ("Neg", -1.0)):
        p_a = center_v + u_om * (sgn * (r_mid_ring - 0.0012))
        p_b = center_v + u_om * (sgn * (r_outer_ring + 0.0012))
        parts.append(
            _create_strut_cylinder(
                f"Rev3GimbalOuterMid_{sign_label}", parts_col, mat_brass,
                p_a, p_b, radius_start=0.0028, radius_end=0.0028, segments=20,
            )
        )
        parts.append(
            _create_bearing_collar(
                f"Rev3GimbalOuterMidCollar_{sign_label}", parts_col, mat_brass,
                center_v + u_om * (sgn * 0.5 * (r_mid_ring + r_outer_ring)), u_om,
                radius=0.0040, depth=0.0034, segments=20,
            )
        )

    u_mi = n_mid.cross(n_in).normalized()
    for sign_label, sgn in (("Pos", 1.0), ("Neg", -1.0)):
        p_a = center_v + u_mi * (sgn * (r_in_ring - 0.0012))
        p_b = center_v + u_mi * (sgn * (r_mid_ring + 0.0012))
        parts.append(
            _create_strut_cylinder(
                f"Rev3GimbalMidInner_{sign_label}", parts_col, mat_brass,
                p_a, p_b, radius_start=0.0026, radius_end=0.0026, segments=20,
            )
        )
        parts.append(
            _create_bearing_collar(
                f"Rev3GimbalMidInnerCollar_{sign_label}", parts_col, mat_brass,
                center_v + u_mi * (sgn * 0.5 * (r_in_ring + r_mid_ring)), u_mi,
                radius=0.0037, depth=0.0032, segments=20,
            )
        )

    # 6. Inner Ring <-> Central Crystal polar meridian spindle
    theta_in_min, theta_in_max = _extreme_ring_angles_z(center_v, R_in, r_in_ring)
    p_in_bot = _ring_centerline_point(center_v, R_in, r_in_ring, theta_in_min)
    p_in_top = _ring_centerline_point(center_v, R_in, r_in_ring, theta_in_max)
    parts.append(
        _create_strut_cylinder(
            "Rev3CrystalPolarSpindle", parts_col, mat_brass,
            p_in_bot, p_in_top,
            radius_start=0.0026, radius_end=0.0026, segments=20, extend_start=0.0012, extend_end=0.0012,
        )
    )

    # 7. Three orbiting metallic satellites physically mounted via tapered radial brass orbital arms
    sat_specs = [
        ("AtlasSatellite_01", Vector((0.042, -0.022, 0.118)), 0.0046),
        ("AtlasSatellite_02", Vector((-0.044, -0.010, 0.072)), 0.0040),
        ("AtlasSatellite_03", Vector((0.018, 0.030, 0.132)), 0.0038),
    ]
    for idx, (sname, sloc, srad) in enumerate(sat_specs, start=1):
        sat_obj = _create_faceted_crystal(sname, parts_col, mat_brass, center=tuple(sloc), radius=srad, height=srad * 2.4, sides=4)
        parts.append(sat_obj)
        anchor_on_ring = _closest_point_on_ring(center_v, R_out, r_outer_ring, sloc)
        parts.append(
            _create_strut_cylinder(
                f"Rev3OrbitalArm_{idx:02d}", parts_col, mat_brass,
                anchor_on_ring, sloc,
                radius_start=0.0027, radius_end=0.0021, segments=20, extend_start=0.0018, extend_end=0.0,
            )
        )
        arm_dir = (sloc - anchor_on_ring).normalized()
        parts.append(
            _create_bearing_collar(
                f"Rev3OrbitalArmCollar_{idx:02d}", parts_col, mat_brass,
                anchor_on_ring + arm_dir * 0.0028, arm_dir,
                radius=0.0036, depth=0.0028, segments=20,
            )
        )

    # Snapshot BVHs of the hero source surfaces BEFORE union & scaling (in unscaled world meters)
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    hero_bvhs: list[BVHTree] = []
    for hobj in hero_source_objs:
        ev = hobj.evaluated_get(dg)
        tmesh = ev.to_mesh()
        hbm = bmesh.new()
        hbm.from_mesh(tmesh)
        hbm.transform(ev.matrix_world)
        bmesh.ops.triangulate(hbm, faces=hbm.faces[:])
        hero_bvhs.append(BVHTree.FromBMesh(hbm))
        hbm.free()
        ev.to_mesh_clear()

    # 8. Exact Boolean Union of all parts into a single watertight manifold solid
    _boolean_union_objects(base_obj, parts)
    base_obj.name = "AtlasOrreryHeroRev3"
    base_obj.data.materials.clear()
    base_obj.data.materials.append(mat_resin)

    # Remove donor part objects after Boolean union
    for p in parts:
        pdata = p.data
        bpy.data.objects.remove(p, do_unlink=True)
        if pdata.users == 0:
            bpy.data.meshes.remove(pdata)

    # Clean topology, triangulate, compute hero mask via unscaled BVH proximity, then scale to exact target_height_mm
    bm = bmesh.new()
    bm.from_mesh(base_obj.data)
    bm.transform(base_obj.matrix_world)
    base_obj.matrix_world = Matrix.Identity(4)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-6)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.faces.ensure_lookup_table()

    # Tag faces lying on the hero source meshes (within 0.25 mm unscaled) before scaling
    protected_face_indices: list[int] = []
    for f in bm.faces:
        fc = f.calc_center_median()
        for hbvh in hero_bvhs:
            loc, _n, _idx, dist = hbvh.find_nearest(fc)
            if loc is not None and dist is not None and dist <= 0.00025:
                protected_face_indices.append(f.index)
                break

    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    cur_h = max(max(zs) - min(zs), 1e-6)
    scale = (float(target_height_mm) / 1000.0) / cur_h
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    z0 = min(zs)
    for v in bm.verts:
        v.co = Vector(((v.co.x - cx) * scale, (v.co.y - cy) * scale, (v.co.z - z0) * scale))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    total_tris = len(bm.faces)
    bm.to_mesh(base_obj.data)
    base_obj.data.update()
    bm.free()

    # Flat/auto-smooth crisp bevel normals
    base_obj.data.polygons.foreach_set("use_smooth", [False] * len(base_obj.data.polygons))

    from .geometry_audit import audit_bmesh_object

    audit = audit_bmesh_object(base_obj, min_wall_threshold_mm=1.0)

    result: dict[str, Any] = {
        "asset_name": "atlas_orrery_hero_rev3_75mm",
        "target_height_mm": float(target_height_mm),
        "uniform_scale_factor": round(scale, 6),
        "audit": audit,
        "protected_face_count": len(protected_face_indices),
        "total_triangle_count": total_tris,
    }

    if stl_out_path is not None:
        out_stl = Path(stl_out_path).resolve()
        out_stl.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.object.select_all(action="DESELECT")
        base_obj.select_set(True)
        bpy.context.view_layer.objects.active = base_obj
        bpy.ops.wm.stl_export(filepath=str(out_stl), export_selected_objects=True, global_scale=1000.0)
        result["stl_path"] = str(out_stl)
        result["stl_bytes"] = out_stl.stat().st_size

    hero_mask = {
        "schema": "atlas-hero-mask/v1",
        "asset_name": "atlas_orrery_hero_rev3_75mm",
        "units": "mm",
        "up_axis": "Z",
        "protected_objects": ["AtlasHeroCrystal", "AtlasMiddleBrassRing", "AtlasPedestalBrassCollar"],
        "protected_face_indices": protected_face_indices,
        "protected_face_count": len(protected_face_indices),
        "total_triangle_count": total_tris,
        "rule": "zero_support_contacts_on_protected_faces",
    }
    result["hero_mask"] = hero_mask

    if hero_mask_out_path is not None:
        hm_out = Path(hero_mask_out_path).resolve()
        hm_out.parent.mkdir(parents=True, exist_ok=True)
        hm_out.write_text(json.dumps(hero_mask, indent=2) + "\n", encoding="utf-8")
        result["hero_mask_path"] = str(hm_out)

    if render_preview_path is not None:
        _create_cyclorama(stage_col, mat_cyc)
        _add_area_light("Rev3Key", stage_col, location=(-0.18, -0.22, 0.18), target=(0.0, 0.0, 0.040), energy=3.8, size=0.16, color_hex="#FFF0D8", spread_deg=70.0)
        _add_area_light("Rev3Fill", stage_col, location=(0.22, -0.14, 0.11), target=(0.0, 0.0, 0.036), energy=1.3, size=0.22, color_hex="#9AC6E8", spread_deg=100.0)
        _add_area_light("Rev3Rim", stage_col, location=(0.12, 0.20, 0.15), target=(0.0, 0.0, 0.044), energy=3.2, size=0.14, color_hex="#F0C770", spread_deg=65.0)

        cam_data = bpy.data.cameras.new("Rev3Camera")
        cam_data.lens = 68.0
        cam_data.clip_start = 0.002
        cam_data.clip_end = 5.0
        cam_obj = bpy.data.objects.new("Rev3Camera", cam_data)
        stage_col.objects.link(cam_obj)
        cam_obj.location = Vector((0.085, -0.255, 0.082))
        look_target = Vector((0.0, 0.0, 0.038))
        cam_obj.rotation_euler = (look_target - cam_obj.location).to_track_quat("-Z", "Y").to_euler()
        scene.camera = cam_obj

        scene.view_settings.view_transform = "AgX"
        try:
            scene.view_settings.look = "AgX - Punchy"
        except TypeError:
            scene.view_settings.look = "None"
        out_png = Path(render_preview_path).resolve()
        out_png.parent.mkdir(parents=True, exist_ok=True)
        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = int(render_samples)
        scene.cycles.use_denoising = True
        if hasattr(scene.cycles, "denoiser"):
            try:
                scene.cycles.denoiser = "OPENIMAGEDENOISE"
            except TypeError:
                pass
        scene.render.resolution_x = int(render_width)
        scene.render.resolution_y = int(render_height)
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.filepath = str(out_png)
        bpy.ops.render.render(write_still=True)
        result["preview_path"] = str(out_png)
        result["preview_bytes"] = out_png.stat().st_size

    return result
