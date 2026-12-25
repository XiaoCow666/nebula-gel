"""
Nebula Gel (星云捏捏) v5 — Real Blender 5.3 Headless PBR Soft-Body Skin Baker
Generates:
  - blender-assets/nebula_gel_skins.blend (editable master 3D scene)
  - blender-assets/renders/<id>.png (14x 256x256 RGBA transparent renders)
"""
import math
import os
import random
import bpy

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
RENDERS_DIR = os.path.join(OUT_DIR, "renders")
os.makedirs(RENDERS_DIR, exist_ok=True)


def set_input(bsdf, names, value):
    for n in (names if isinstance(names, (list, tuple)) else [names]):
        if n in bsdf.inputs:
            bsdf.inputs[n].default_value = value
            return


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def setup_render(scene):
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 256
    scene.render.resolution_y = 256
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.compression = 8

    # Eevee samples / shadows safe guards for Blender 5.x
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 16
    if hasattr(scene.eevee, "use_raytracing"):
        scene.eevee.use_raytracing = False

    # Color management (AgX if available, else Filmic)
    for vt in ("AgX", "Filmic", "Standard"):
        try:
            scene.view_settings.view_transform = vt
            break
        except Exception:
            pass
    scene.view_settings.exposure = -0.55

    # Deep dark studio world so rich PBR reflections and Fresnel rim pop dramatically
    world = bpy.data.worlds.new("StudioWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.008, 0.012, 0.024, 1.0)
        bg.inputs["Strength"].default_value = 0.35


def setup_camera_and_lights(scene):
    # Camera
    cam_data = bpy.data.cameras.new("MainCam")
    cam_data.lens = 58
    cam_obj = bpy.data.objects.new("MainCam", cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = (0.0, -4.45, 0.05)
    cam_obj.rotation_euler = (math.pi * 0.5, 0.0, 0.0)
    scene.camera = cam_obj

    def add_area(name, loc, target, energy, color, size):
        ld = bpy.data.lights.new(name, type="AREA")
        ld.energy = energy
        ld.color = color
        ld.size = size
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        lo.location = loc
        direction = (
            target[0] - loc[0],
            target[1] - loc[1],
            target[2] - loc[2],
        )
        from mathutils import Vector
        rot_quat = Vector(direction).to_track_quat("-Z", "Y")
        lo.rotation_euler = rot_quat.to_euler()
        return lo

    # High-contrast Apple-keynote studio softbox lighting (sculpted specular + deep shadows)
    add_area("KeyLight", (-2.7, -2.5, 2.8), (0, 0, 0), 120.0, (1.0, 0.98, 0.96), 2.1)
    add_area("FillLight", (3.0, -2.2, -0.4), (0, 0, 0), 22.0, (0.65, 0.85, 1.0), 3.0)
    add_area("RimLight", (1.6, 2.4, 2.2), (0, 0, 0), 230.0, (0.94, 0.98, 1.0), 1.8)
    add_area("BounceLight", (0.2, -1.8, -2.9), (0, 0, 0), 18.0, (0.72, 0.86, 1.0), 2.4)


def build_gel_geometry(scene):
    # Main organic soft-body jelly orb (smooth subdivided + gentle noise displace)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=5, radius=1.0, location=(0, 0, 0))
    orb = bpy.context.active_object
    orb.name = "NebulaGelOrb"
    bpy.ops.object.shade_smooth()

    tex = bpy.data.textures.new("SoftGelNoise", type="CLOUDS")
    tex.noise_scale = 1.65
    tex.noise_depth = 2
    disp = orb.modifiers.new("OrganicWobble", type="DISPLACE")
    disp.texture = tex
    disp.strength = 0.045
    disp.mid_level = 0.5

    # Inner glowing faceted star-core (smaller & richer so it reads as deep internal luminescence)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=0.30, location=(0.06, 0.08, -0.04))
    core = bpy.context.active_object
    core.name = "StarCore"
    bpy.ops.object.shade_smooth()

    # 12 internal suspended micro-bubbles for authentic translucent depth
    rng = random.Random(42)
    bubbles = []
    bubble_mat = bpy.data.materials.new("MicroBubbleMat")
    bubble_mat.use_nodes = True
    bbsdf = bubble_mat.node_tree.nodes.get("Principled BSDF")
    set_input(bbsdf, "Base Color", (1.0, 1.0, 1.0, 1.0))
    set_input(bbsdf, "Roughness", 0.05)
    set_input(bbsdf, "Alpha", 0.38)
    set_input(bbsdf, "Emission Color", (0.95, 0.99, 1.0, 1.0))
    set_input(bbsdf, "Emission Strength", 0.65)
    for i in range(12):
        ang = rng.uniform(0, math.pi * 2)
        elev = rng.uniform(-0.75, 0.75)
        dist = rng.uniform(0.32, 0.72)
        bx = math.cos(ang) * math.cos(elev) * dist
        by = -abs(math.sin(ang) * math.cos(elev) * dist) * 0.75
        bz = math.sin(elev) * dist
        br = rng.uniform(0.032, 0.072)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=br, location=(bx, by, bz))
        b = bpy.context.active_object
        b.name = f"Bubble_{i}"
        bpy.ops.object.shade_smooth()
        b.data.materials.append(bubble_mat)
        bubbles.append(b)

    return orb, core, bubbles


def make_skin_material(spec):
    mat = bpy.data.materials.new(f"Mat_{spec['id']}")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    # Coordinate + Layer Weight + 3D Noise for rich multi-tone PBR shading
    tc = nt.nodes.new("ShaderNodeTexCoord")
    lw = nt.nodes.new("ShaderNodeLayerWeight")
    lw.inputs["Blend"].default_value = spec.get("fresnel", 0.38)

    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = spec.get("noise_scale", 3.2)
    noise.inputs["Detail"].default_value = 4.0
    noise.inputs["Roughness"].default_value = 0.55
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

    # Color ramp blending deep & mid colors driven by 3D noise
    ramp_body = nt.nodes.new("ShaderNodeValToRGB")
    ramp_body.color_ramp.elements[0].position = 0.25
    ramp_body.color_ramp.elements[0].color = (*spec["deep"], 1.0)
    ramp_body.color_ramp.elements[1].position = 0.78
    ramp_body.color_ramp.elements[1].color = (*spec["mid"], 1.0)
    nt.links.new(noise.outputs["Fac"], ramp_body.inputs["Fac"])

    # Mix rim/core highlight via Fresnel Facing
    mix_fres = nt.nodes.new("ShaderNodeMix")
    mix_fres.data_type = "RGBA"
    nt.links.new(lw.outputs["Facing"], mix_fres.inputs["Factor"])
    nt.links.new(ramp_body.outputs["Color"], mix_fres.inputs["A"])
    mix_fres.inputs["B"].default_value = (*spec["rim"], 1.0)
    nt.links.new(mix_fres.outputs["Result"], bsdf.inputs["Base Color"])

    # Subtle organic micro-bump
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = spec.get("bump", 0.08)
    bump.inputs["Distance"].default_value = 0.02
    nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    # Core Principled BSDF properties
    set_input(bsdf, "Metallic", spec.get("metallic", 0.0))
    set_input(bsdf, "Roughness", spec.get("roughness", 0.14))
    set_input(bsdf, ["Specular IOR Level", "Specular"], spec.get("spec", 0.85))
    set_input(bsdf, ["Coat Weight", "Clearcoat"], spec.get("coat", 1.0))
    set_input(bsdf, ["Coat Roughness", "Clearcoat Roughness"], spec.get("coat_rough", 0.03))
    set_input(bsdf, ["Subsurface Weight", "Subsurface"], spec.get("sss", 0.18))
    set_input(bsdf, "Subsurface Scale", 0.12)
    set_input(bsdf, ["Sheen Weight", "Sheen"], spec.get("sheen", 0.0))
    set_input(bsdf, "Alpha", spec.get("alpha", 0.94))

    # Rich jewel inner glow
    set_input(bsdf, ["Emission Color", "Emission"], (*spec["emit"], 1.0))
    set_input(bsdf, "Emission Strength", spec.get("emit_str", 0.18))

    return mat


def make_core_material(spec):
    mat = bpy.data.materials.new(f"Core_{spec['id']}")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    set_input(bsdf, "Base Color", (*spec["core"], 1.0))
    set_input(bsdf, ["Emission Color", "Emission"], (*spec["core"], 1.0))
    set_input(bsdf, "Emission Strength", 2.4)
    return mat


SKINS = [
    {"id": "moon_glass",        "deep": (0.02, 0.14, 0.32), "mid": (0.12, 0.66, 0.98), "rim": (0.68, 0.95, 1.00), "core": (0.85, 0.98, 1.00), "emit": (0.14, 0.72, 1.00), "emit_str": 0.24, "roughness": 0.08, "coat": 1.0, "sss": 0.22, "alpha": 0.93, "fresnel": 0.44},
    {"id": "sakura_mist",       "deep": (0.36, 0.05, 0.22), "mid": (0.98, 0.32, 0.62), "rim": (1.00, 0.78, 0.88), "core": (1.00, 0.88, 0.94), "emit": (0.98, 0.32, 0.60), "emit_str": 0.20, "roughness": 0.14, "coat": 0.95, "sss": 0.28, "sheen": 0.35, "alpha": 0.95, "fresnel": 0.40},
    {"id": "abyss_aqua",        "deep": (0.01, 0.04, 0.24), "mid": (0.06, 0.38, 1.00), "rim": (0.48, 0.82, 1.00), "core": (0.78, 0.94, 1.00), "emit": (0.10, 0.46, 1.00), "emit_str": 0.28, "roughness": 0.06, "coat": 1.0, "sss": 0.18, "alpha": 0.94, "fresnel": 0.46},
    {"id": "amber_gold",        "deep": (0.28, 0.10, 0.01), "mid": (0.92, 0.56, 0.08), "rim": (1.00, 0.86, 0.42), "core": (1.00, 0.92, 0.62), "emit": (0.96, 0.60, 0.12), "emit_str": 0.26, "roughness": 0.09, "coat": 1.0, "metallic": 0.42, "sss": 0.12, "alpha": 0.96, "fresnel": 0.42},
    {"id": "aurora_jade",       "deep": (0.01, 0.18, 0.14), "mid": (0.06, 0.78, 0.52), "rim": (0.58, 1.00, 0.86), "core": (0.82, 1.00, 0.92), "emit": (0.08, 0.80, 0.52), "emit_str": 0.24, "roughness": 0.09, "coat": 1.0, "sss": 0.24, "alpha": 0.94, "fresnel": 0.42},
    {"id": "dusk_violet",       "deep": (0.12, 0.02, 0.34), "mid": (0.54, 0.20, 1.00), "rim": (0.84, 0.68, 1.00), "core": (0.94, 0.84, 1.00), "emit": (0.56, 0.24, 1.00), "emit_str": 0.28, "roughness": 0.08, "coat": 1.0, "sss": 0.18, "alpha": 0.94, "fresnel": 0.45},
    {"id": "obsidian_lav",      "deep": (0.04, 0.01, 0.02), "mid": (0.92, 0.18, 0.04), "rim": (1.00, 0.56, 0.22), "core": (1.00, 0.72, 0.28), "emit": (1.00, 0.26, 0.04), "emit_str": 0.46, "roughness": 0.12, "coat": 1.0, "metallic": 0.25, "sss": 0.06, "noise_scale": 4.2, "bump": 0.18, "alpha": 0.98, "fresnel": 0.38},
    {"id": "prism_dust",        "deep": (0.18, 0.12, 0.46), "mid": (0.28, 0.86, 1.00), "rim": (1.00, 0.84, 0.52), "core": (1.00, 0.98, 1.00), "emit": (0.58, 0.78, 1.00), "emit_str": 0.32, "roughness": 0.05, "coat": 1.0, "metallic": 0.34, "sss": 0.18, "alpha": 0.93, "fresnel": 0.48},
    # --- 6 NEW v5 Blender 3D Skins ---
    {"id": "matcha_cream",      "deep": (0.08, 0.22, 0.06), "mid": (0.38, 0.68, 0.24), "rim": (0.86, 0.95, 0.72), "core": (0.92, 1.00, 0.82), "emit": (0.38, 0.68, 0.22), "emit_str": 0.14, "roughness": 0.24, "coat": 0.68, "sss": 0.34, "sheen": 0.55, "bump": 0.08, "alpha": 0.97, "fresnel": 0.34},
    {"id": "strawberry_milk",   "deep": (0.68, 0.16, 0.32), "mid": (1.00, 0.52, 0.64), "rim": (1.00, 0.90, 0.92), "core": (1.00, 0.92, 0.95), "emit": (1.00, 0.46, 0.60), "emit_str": 0.18, "roughness": 0.16, "coat": 0.88, "sss": 0.36, "sheen": 0.42, "noise_scale": 2.4, "alpha": 0.96, "fresnel": 0.32},
    {"id": "cyber_neon",        "deep": (0.01, 0.02, 0.06), "mid": (0.88, 0.04, 0.62), "rim": (0.04, 0.94, 1.00), "core": (0.12, 1.00, 1.00), "emit": (0.10, 0.88, 1.00), "emit_str": 0.52, "roughness": 0.07, "coat": 1.0, "metallic": 0.58, "sss": 0.05, "noise_scale": 4.8, "alpha": 0.98, "fresnel": 0.52},
    {"id": "porcelain_celadon", "deep": (0.08, 0.30, 0.34), "mid": (0.34, 0.72, 0.70), "rim": (0.84, 0.96, 0.95), "core": (0.90, 1.00, 0.98), "emit": (0.32, 0.68, 0.66), "emit_str": 0.12, "roughness": 0.04, "coat": 1.0, "coat_rough": 0.015, "sss": 0.16, "bump": 0.03, "alpha": 0.98, "fresnel": 0.40},
    {"id": "cosmic_opal",       "deep": (0.01, 0.03, 0.12), "mid": (0.02, 0.72, 0.68), "rim": (1.00, 0.68, 0.14), "core": (0.92, 0.86, 1.00), "emit": (0.06, 0.78, 0.78), "emit_str": 0.38, "roughness": 0.06, "coat": 1.0, "metallic": 0.48, "sss": 0.10, "noise_scale": 5.5, "bump": 0.12, "alpha": 0.97, "fresnel": 0.50},
    {"id": "royal_velvet",      "deep": (0.01, 0.01, 0.02), "mid": (0.08, 0.04, 0.12), "rim": (1.00, 0.74, 0.18), "core": (1.00, 0.84, 0.30), "emit": (0.96, 0.68, 0.16), "emit_str": 0.36, "roughness": 0.22, "coat": 0.96, "metallic": 0.68, "sheen": 0.85, "sss": 0.02, "bump": 0.14, "alpha": 0.99, "fresnel": 0.50},
]


def main():
    clear_scene()
    scene = bpy.context.scene
    setup_render(scene)
    setup_camera_and_lights(scene)
    orb, core, _ = build_gel_geometry(scene)

    for idx, spec in enumerate(SKINS):
        orb.data.materials.clear()
        orb.data.materials.append(make_skin_material(spec))
        core.data.materials.clear()
        core.data.materials.append(make_core_material(spec))
        out_path = os.path.join(RENDERS_DIR, f"{spec['id']}.png")
        scene.render.filepath = out_path
        bpy.ops.render.render(write_still=True)
        print(f"[BLENDER] Rendered {idx + 1}/{len(SKINS)}: {spec['id']} -> {out_path}")

    # Leave moon_glass active and save editable master .blend scene
    orb.data.materials.clear()
    orb.data.materials.append(bpy.data.materials["Mat_moon_glass"])
    core.data.materials.clear()
    core.data.materials.append(bpy.data.materials["Core_moon_glass"])
    blend_path = os.path.join(OUT_DIR, "nebula_gel_skins.blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)
    print(f"[BLENDER] Saved master scene: {blend_path}")


if __name__ == "__main__":
    main()
