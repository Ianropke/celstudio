"""Blender 5.3 Headless Template: transition_3d_prism (rotating louver/prism alpha wipe)."""

import json
import math
import sys
from pathlib import Path

import bpy


def _hex_lin(val, default=(0.95, 0.78, 0.32)):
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
        _configure_cycles_metal(sc, int(params.get("samples", 16)))
    elif eng == "BLENDER_EEVEE":
        sc.eevee.taa_render_samples = max(4, min(24, int(params.get("samples", 10))))
        sc.eevee.use_raytracing = False

    sc.render.resolution_x, sc.render.resolution_y, sc.render.fps = W, H, fps
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    sc.view_settings.view_transform = "Standard"

    bpy.ops.object.light_add(type="AREA", location=(2.2, -3.5, 2.2))
    bpy.context.active_object.data.energy = 210.0

    mat = bpy.data.materials.new("PrismMat")
    col = _hex_lin(params.get("color", "#F2C14E"))
    mat.diffuse_color = (*col, 1.0)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*col, 1.0)
        bsdf.inputs["Metallic"].default_value = 0.72
        bsdf.inputs["Roughness"].default_value = 0.22

    n_slats = max(3, min(12, int(params.get("slats", 6))))
    slats = []
    for i in range(n_slats):
        x = (i - (n_slats - 1) * 0.5) * 0.62
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(x, 0.0, 0.0))
        obj = bpy.context.active_object
        obj.scale = (0.28, 0.14, 2.8)
        obj.data.materials.append(mat)
        slats.append((obj, i))

    bpy.ops.object.camera_add(location=(0.0, -5.0, 0.0), rotation=(math.radians(90), 0.0, 0.0))
    sc.camera = bpy.context.active_object

    out_dir.mkdir(parents=True, exist_ok=True)
    for fi in range(f_start, f_end + 1):
        u = (fi - 1) / max(1, total_frames - 1)
        for obj, i in slats:
            phase = max(0.0, min(1.0, (u * 1.45) - i * 0.08))
            ang = math.sin(phase * math.pi) * math.radians(160.0)
            obj.rotation_euler = (0.0, 0.0, ang)
            obj.scale = (0.28 * math.sin(phase * math.pi) + 0.02, 0.14, 2.8)
        sc.frame_set(fi)
        sc.render.filepath = str(out_dir / f"frame_{fi:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
