"""Blender 5.3 Headless Template: photo_montage_3d (3D Polaroid wall / floating postcards).

Supports proxy (BLENDER_WORKBENCH) and master (BLENDER_EEVEE / CYCLES Metal), optional
transparent RGBA background (`film_transparent`), and 60-frame batch ranges via
`frame_start` / `frame_end` from the bridge job JSON.
"""

import json
import math
import sys
from pathlib import Path

import bpy


def _hex_lin(val, default=(0.08, 0.09, 0.11)):
    s = str(val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return tuple(pow(int(s[i : i + 2], 16) / 255.0, 2.2) for i in (0, 2, 4))
        except ValueError:
            pass
    return default


def _make_image_mat(name: str, img_path: Path):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.55
    tex = nt.nodes.new("ShaderNodeTexImage")
    img = bpy.data.images.load(str(img_path), check_existing=True)
    tex.image = img
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _make_frame_mat(name: str, color_rgb=(0.95, 0.93, 0.89)):
    mat = bpy.data.materials.new(name=name)
    mat.diffuse_color = (*color_rgb, 1.0)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*color_rgb, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.72
    return mat


def _configure_cycles_metal(sc, samples: int) -> None:
    sc.render.engine = "CYCLES"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.refresh_devices()
        metal_used = False
        for d in prefs.devices:
            use_it = d.type == "METAL"
            d.use = use_it
            if use_it:
                metal_used = True
        sc.cycles.device = "GPU" if metal_used else "CPU"
    except Exception:
        sc.cycles.device = "CPU"
    sc.cycles.samples = max(8, min(64, int(samples)))
    sc.cycles.use_denoising = False


def main() -> None:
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

    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    render_engine = str(job.get("render_engine") or "BLENDER_EEVEE")
    sc.render.engine = render_engine
    if render_engine == "BLENDER_WORKBENCH":
        sc.display.shading.light = "STUDIO"
        sc.display.shading.color_type = "MATERIAL"
    elif render_engine == "CYCLES":
        _configure_cycles_metal(sc, int(params.get("samples", 24)))
    else:
        sc.eevee.taa_render_samples = max(4, min(32, int(params.get("samples", 12))))
        sc.eevee.use_raytracing = False

    sc.render.resolution_x = W
    sc.render.resolution_y = H
    sc.render.resolution_percentage = 100
    sc.render.fps = fps
    sc.render.film_transparent = bool(job.get("transparent_rgba", False))
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA" if sc.render.film_transparent else "RGB"
    sc.view_settings.view_transform = "Standard"

    world = bpy.data.worlds.new("MontageWorld")
    sc.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes.get("Background")
    if bg_node:
        bg_node.inputs[0].default_value = (*_hex_lin(params.get("bg_color", "#141820")), 1.0)
        bg_node.inputs[1].default_value = 0.85

    # Lighting
    bpy.ops.object.light_add(type="AREA", location=(2.2, -3.4, 3.0))
    key = bpy.context.active_object
    key.data.energy = 180.0
    key.data.size = 3.0
    key.rotation_euler = (math.radians(52), 0.0, math.radians(28))

    bpy.ops.object.light_add(type="AREA", location=(-2.4, -2.5, 1.4))
    fill = bpy.context.active_object
    fill.data.energy = 70.0
    fill.data.color = (0.86, 0.92, 1.0)
    fill.rotation_euler = (math.radians(70), 0.0, math.radians(-35))

    photo_paths = [Path(p) for p in (params.get("photo_paths") or []) if Path(p).is_file()]
    frame_mat = _make_frame_mat("PolaroidFrame", _hex_lin(params.get("frame_color", "#F6F2EA")))

    cards = []
    n_cards = max(1, len(photo_paths))
    spacing = float(params.get("spacing", 1.85))
    for idx, p_path in enumerate(photo_paths):
        x_pos = (idx - (n_cards - 1) * 0.5) * spacing
        z_pos = math.sin(idx * 1.7) * 0.22
        y_pos = -abs(math.cos(idx * 1.1)) * 0.35
        tilt_z = math.radians(((idx % 3) - 1) * 5.0)
        tilt_x = math.radians(90.0 + ((idx % 2) * 2 - 1) * 3.0)

        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(x_pos, y_pos, z_pos))
        card = bpy.context.active_object
        card.scale = (1.35, 1.65, 0.03)
        card.rotation_euler = (tilt_x, 0.0, tilt_z)
        card.data.materials.append(frame_mat)

        bpy.ops.mesh.primitive_plane_add(size=1.0, location=(x_pos, y_pos - 0.025, z_pos + 0.12))
        photo_plane = bpy.context.active_object
        photo_plane.scale = (1.16, 1.18, 1.0)
        photo_plane.rotation_euler = (tilt_x, 0.0, tilt_z)
        photo_plane.data.materials.append(_make_image_mat(f"Photo_{idx}", p_path))
        cards.append((x_pos, y_pos, z_pos))

    bpy.ops.object.camera_add(location=(0.0, -4.6, 0.15))
    cam = bpy.context.active_object
    cam.data.lens = float(params.get("lens_mm", 38.0))
    sc.camera = cam

    target = bpy.data.objects.new("CamTarget", None)
    sc.collection.objects.link(target)
    cst = cam.constraints.new(type="TRACK_TO")
    cst.target = target
    cst.track_axis = "TRACK_NEGATIVE_Z"
    cst.up_axis = "UP_Y"

    start_x = cards[0][0] if cards else 0.0
    end_x = cards[-1][0] if cards else 0.0

    out_dir.mkdir(parents=True, exist_ok=True)
    for fi in range(f_start, f_end + 1):
        u = (fi - 1) / max(1, total_frames - 1)
        u_ease = u * u * (3.0 - 2.0 * u)
        cx = start_x + (end_x - start_x) * u_ease
        cy = -4.2 + 0.9 * math.sin(u_ease * math.pi)
        cz = 0.15 + 0.18 * math.sin(u_ease * math.pi * 2.0)
        cam.location = (cx, cy, cz)
        target.location = (cx * 0.95, 0.0, 0.05)
        sc.frame_set(fi)
        sc.render.filepath = str(out_dir / f"frame_{fi:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
