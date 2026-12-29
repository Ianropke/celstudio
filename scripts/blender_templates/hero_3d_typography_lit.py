"""Blender 5.3 Headless Template: hero_3d_typography_lit (3D extruded text with live-action lighting match)."""

import json
import math
import sys
from pathlib import Path

import bpy


def _hex_lin(val, default=(0.95, 0.92, 0.86)):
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
    lighting = dict(params.get("lighting") or {})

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

    mean_rgb = lighting.get("meanRgb") or [225, 215, 198]
    light_rgb = tuple(max(0.05, min(1.0, float(c) / 255.0)) for c in mean_rgb[:3])
    az_deg = float(lighting.get("keyAzimuthDeg", 35.0))

    bpy.ops.object.light_add(type="AREA", location=(math.sin(math.radians(az_deg)) * 4.0, -3.5, 2.8))
    key = bpy.context.active_object
    key.data.energy = float(lighting.get("keyEnergy", 220.0))
    key.data.color = light_rgb
    key.rotation_euler = (math.radians(52), 0.0, math.radians(az_deg))

    bpy.ops.object.text_add(location=(0.0, 0.0, 0.0), rotation=(math.radians(90), 0.0, 0.0))
    txt = bpy.context.active_object
    txt.data.body = str(params.get("text") or "HERO 3D")
    txt.data.align_x = "CENTER"
    txt.data.align_y = "CENTER"
    txt.data.extrude = float(params.get("extrude", 0.14))
    txt.data.bevel_depth = float(params.get("bevelDepth", 0.02))
    txt.data.size = float(params.get("size", 0.95))

    mat = bpy.data.materials.new("HeroLitMat")
    base_col = _hex_lin(params.get("color", "#F4EFE2"))
    mat.diffuse_color = (*base_col, 1.0)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*base_col, 1.0)
        bsdf.inputs["Metallic"].default_value = float(params.get("metallic", 0.55))
        bsdf.inputs["Roughness"].default_value = float(params.get("roughness", 0.28))
    txt.data.materials.append(mat)

    bpy.ops.object.camera_add(location=(0.0, -5.2, 0.0), rotation=(math.radians(90), 0.0, 0.0))
    sc.camera = bpy.context.active_object

    out_dir.mkdir(parents=True, exist_ok=True)
    for fi in range(f_start, f_end + 1):
        u = (fi - 1) / max(1, total_frames - 1)
        txt.rotation_euler = (math.radians(90), 0.0, math.radians(math.sin(u * math.tau) * 14.0))
        txt.location = (0.0, 0.0, math.sin(u * math.tau) * 0.08)
        sc.frame_set(fi)
        sc.render.filepath = str(out_dir / f"frame_{fi:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
