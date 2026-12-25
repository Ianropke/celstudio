"""Blender 5.3 Headless Template: style_atome_stage (EEVEE cel-shading + Grease Pencil line art + beat camera).

Renders a stylized graphic 3D architectural stage with flat 2-tone cel shading, crisp Grease Pencil
v3 Line Art contours, and a beat-synchronized camera path in 1080x1920 (or 16:9).
"""

import json
import math
import sys
from pathlib import Path

import bpy


def _hex_lin(val, default=(0.9, 0.2, 0.2)):
    s = str(val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return tuple(pow(int(s[i : i + 2], 16) / 255.0, 2.2) for i in (0, 2, 4))
        except ValueError:
            pass
    return default


def _cel_mat(name: str, lit_rgb, sh_rgb):
    mat = bpy.data.materials.new(name=name)
    mat.diffuse_color = (*lit_rgb, 1.0)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    diff = nt.nodes.new("ShaderNodeBsdfDiffuse")
    diff.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    s2r = nt.nodes.new("ShaderNodeShaderToRGB")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "CONSTANT"
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (*sh_rgb, 1.0)
    ramp.color_ramp.elements[1].position = 0.36
    ramp.color_ramp.elements[1].color = (*lit_rgb, 1.0)
    emis = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(diff.outputs["BSDF"], s2r.inputs["Shader"])
    nt.links.new(s2r.outputs["Color"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], emis.inputs["Color"])
    nt.links.new(emis.outputs["Emission"], out.inputs["Surface"])
    return mat


def _since_last(t_sec: float, hits: list) -> float | None:
    best = None
    for h in hits or []:
        dt = t_sec - float(h)
        if 0.0 <= dt <= 0.30 and (best is None or dt < best):
            best = dt
    return best


def main():
    argv = sys.argv
    job_path = argv[argv.index("--") + 1]
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))

    W, H = int(job["width"]), int(job["height"])
    fps = int(job["fps"])
    f_start = int(job["frame_start"])
    f_end = int(job["frame_end"])
    total_frames = max(1, int(job["total_frames"]))
    out_dir = Path(job["output_dir"])
    params = dict(job.get("params") or {})
    beat_map = job.get("beat_map") or {}

    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    render_engine = str(job.get("render_engine") or "BLENDER_EEVEE")
    sc.render.engine = render_engine
    if render_engine == "BLENDER_WORKBENCH":
        sc.display.shading.light = "STUDIO"
        sc.display.shading.color_type = "MATERIAL"
        sc.display.shading.show_backface_culling = True
    else:
        sc.eevee.taa_render_samples = max(4, min(32, int(params.get("samples", 12))))
        sc.eevee.use_raytracing = False
    sc.render.resolution_x = W
    sc.render.resolution_y = H
    sc.render.resolution_percentage = 100
    sc.render.fps = fps
    sc.render.film_transparent = bool(job.get("transparent_rgba", False)) or bool(params.get("hide_floor", False))
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA" if sc.render.film_transparent else "RGB"
    sc.view_settings.view_transform = "Standard"

    # Styled sky world
    world = bpy.data.worlds.new("AtomeWorld")
    sc.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes.get("Background")
    if bg_node:
        bg_node.inputs[0].default_value = (*_hex_lin(params.get("sky_color", "#F2EDE2")), 1.0)
        bg_node.inputs[1].default_value = 1.0

    # Palette (Style Atome / Ligne Claire bold graphic colors)
    mat_floor = _cel_mat("Floor", _hex_lin(params.get("floor_color", "#202430")), _hex_lin("#12151D"))
    mat_wall = _cel_mat("Wall", _hex_lin(params.get("primary_color", "#E63946")), _hex_lin("#8F1D28"))
    mat_accent = _cel_mat("Accent", _hex_lin(params.get("accent_color", "#FFD166")), _hex_lin("#B58922"))
    mat_teal = _cel_mat("Teal", _hex_lin(params.get("secondary_color", "#00B4D8")), _hex_lin("#00647A"))

    stage_col = bpy.data.collections.new("StageGeo")
    sc.collection.children.link(stage_col)

    def _add_box(name, loc, scale, mat, rot_z=0.0):
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        obj = bpy.context.active_object
        obj.name = name
        obj.scale = scale
        obj.rotation_euler = (0.0, 0.0, rot_z)
        obj.data.materials.append(mat)
        for c in list(obj.users_collection):
            c.objects.unlink(obj)
        stage_col.objects.link(obj)
        return obj

    # Architectural floor & graphic monoliths
    if not bool(params.get("hide_floor", False)):
        _add_box("StageFloor", (0.0, 0.0, -0.25), (28.0, 28.0, 0.5), mat_floor)
    _add_box("HeroMonolith", (0.0, 0.0, 2.2), (2.2, 2.2, 4.4), mat_wall, rot_z=math.radians(18.0))
    _add_box("LeftPillar", (-3.6, 2.4, 3.0), (1.6, 1.6, 6.0), mat_teal, rot_z=math.radians(-12.0))
    _add_box("RightPillar", (3.8, 1.8, 2.6), (1.8, 1.4, 5.2), mat_accent, rot_z=math.radians(8.0))
    _add_box("BackArch", (0.0, 5.8, 4.4), (9.0, 1.2, 1.4), mat_wall)
    _add_box("Step1", (0.0, -2.6, 0.25), (6.5, 1.8, 0.5), mat_teal)

    # Floating graphic icosphere that pulses on kick hits
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=0.95, location=(0.0, -0.8, 5.4))
    orb = bpy.context.active_object
    orb.name = "BeatOrb"
    orb.data.materials.append(mat_accent)
    for c in list(orb.users_collection):
        c.objects.unlink(orb)
    stage_col.objects.link(orb)

    # Sun light
    sun_d = bpy.data.lights.new("AtomeSun", type="SUN")
    sun_d.energy = 3.5
    sun_o = bpy.data.objects.new("AtomeSun", sun_d)
    sc.collection.objects.link(sun_o)
    sun_o.rotation_euler = (math.radians(52.0), math.radians(-25.0), math.radians(32.0))

    # Camera + Track-To target
    target = bpy.data.objects.new("CamTarget", None)
    target.location = (0.0, 0.4, 2.7)
    sc.collection.objects.link(target)

    cam_d = bpy.data.cameras.new("StageCam")
    cam_d.lens = float(params.get("lens_mm", 32.0))
    cam_o = bpy.data.objects.new("StageCam", cam_d)
    sc.collection.objects.link(cam_o)
    trk = cam_o.constraints.new(type="TRACK_TO")
    trk.target = target
    trk.track_axis = "TRACK_NEGATIVE_Z"
    trk.up_axis = "UP_Y"
    sc.camera = cam_o

    # Grease Pencil v3 Scene Line Art for crisp graphic ink outlines
    try:
        bpy.ops.object.grease_pencil_add(type="LRT_SCENE")
        gp = bpy.context.active_object
        if gp and gp.modifiers:
            for mod in gp.modifiers:
                if mod.type == "LINEART":
                    mod.thickness = int(params.get("line_thickness", 14))
                    mod.crease_threshold = math.radians(135.0)
    except Exception:
        pass

    kicks = list(beat_map.get("kick_hits_sec") or [])
    for f in range(f_start, f_end + 1):
        u = (f - 1) / float(max(1, total_frames - 1))
        t_sec = (f - 1) / float(fps)
        dt_k = _since_last(t_sec, kicks)
        k_imp = ((1.0 - dt_k / 0.22) ** 2.0) if (dt_k is not None and dt_k < 0.22) else 0.0

        # Smooth orbital dolly-in camera path with beat-synced zoom impulse
        ang = math.radians(-38.0 + u * 76.0)
        radius = 12.8 - u * 3.0 - k_imp * 0.65
        cam_o.location = (math.sin(ang) * radius, -math.cos(ang) * radius, 2.6 + math.sin(u * math.pi) * 1.4)

        orb_s = 1.0 + k_imp * 0.28
        orb.scale = (orb_s, orb_s, orb_s)
        orb.rotation_euler = (0.0, 0.0, t_sec * 1.4)

        sc.frame_set(f)
        sc.render.filepath = str(out_dir / f"frame_{f:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
