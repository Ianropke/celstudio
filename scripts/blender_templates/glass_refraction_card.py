"""Blender 5.3 Headless Template: glass_refraction_card (transmissive frosted glass panel)."""

import json
import math
import sys
from pathlib import Path

import bpy


def _hex_lin(val, default=(0.86, 0.94, 1.0)):
    s = str(val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return tuple(pow(int(s[i : i + 2], 16) / 255.0, 2.2) for i in (0, 2, 4))
        except ValueError:
            pass
    return default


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
    job = json.loads(Path(argv[argv.index("--") + 1]).read_text(encoding="utf-8"))
    W, H, fps = int(job["width"]), int(job["height"]), int(job["fps"])
    f_start, f_end = int(job["frame_start"]), int(job["frame_end"])
    total_frames = max(1, int(job["total_frames"]))
    out_dir = Path(job["output_dir"])
    params = dict(job.get("params") or {})

    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    eng = str(job.get("render_engine") or "BLENDER_EEVEE")
    sc.render.engine = eng
    if eng == "CYCLES":
        _configure_cycles_metal(sc, int(params.get("samples", 24)))
    elif eng == "BLENDER_EEVEE":
        sc.eevee.taa_render_samples = max(4, min(32, int(params.get("samples", 12))))
        sc.eevee.use_raytracing = False

    sc.render.resolution_x, sc.render.resolution_y, sc.render.fps = W, H, fps
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    sc.view_settings.view_transform = "Standard"

    bpy.ops.object.light_add(type="AREA", location=(2.4, -3.4, 2.8))
    bpy.context.active_object.data.energy = 240.0

    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
    card = bpy.context.active_object
    card.scale = (2.1, 0.08, 1.35)
    gmat = bpy.data.materials.new("GlassMat")
    tint = _hex_lin(params.get("tint", "#D8EEFF"))
    gmat.diffuse_color = (*tint, 0.55)
    gmat.use_nodes = True
    bsdf = gmat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*tint, 1.0)
        bsdf.inputs["Roughness"].default_value = float(params.get("roughness", 0.14))
        bsdf.inputs["Transmission Weight"].default_value = 0.85
        bsdf.inputs["IOR"].default_value = float(params.get("ior", 1.48))
        bsdf.inputs["Alpha"].default_value = 0.72
    card.data.materials.append(gmat)

    bpy.ops.object.text_add(location=(0.0, -0.1, 0.0), rotation=(math.radians(90), 0.0, 0.0))
    txt = bpy.context.active_object
    txt.data.body = str(params.get("text") or "GLASS CARD")
    txt.data.align_x = "CENTER"
    txt.data.align_y = "CENTER"
    txt.data.size = 0.42

    bpy.ops.object.camera_add(location=(0.0, -5.0, 0.0), rotation=(math.radians(90), 0.0, 0.0))
    sc.camera = bpy.context.active_object

    out_dir.mkdir(parents=True, exist_ok=True)
    for fi in range(f_start, f_end + 1):
        u = (fi - 1) / max(1, total_frames - 1)
        rot_z = math.radians(math.sin(u * math.tau) * 10.0)
        card.rotation_euler = (0.0, 0.0, rot_z)
        txt.rotation_euler = (math.radians(90), 0.0, rot_z)
        sc.frame_set(fi)
        sc.render.filepath = str(out_dir / f"frame_{fi:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
