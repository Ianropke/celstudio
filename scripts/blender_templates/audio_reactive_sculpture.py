"""Blender 5.3 Headless Template: audio_reactive_sculpture (beat-reactive 3D crystal/ring array)."""

import json
import math
import sys
from pathlib import Path

import bpy


def _hex_lin(val, default=(0.0, 0.78, 0.96)):
    s = str(val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return tuple(pow(int(s[i : i + 2], 16) / 255.0, 2.2) for i in (0, 2, 4))
        except ValueError:
            pass
    return default


def _pulse_at(t_sec: float, beat_map: dict) -> float:
    hits = beat_map.get("kick_hits_sec") or beat_map.get("beats_sec") or []
    best = 0.0
    for h in hits:
        dt = t_sec - float(h)
        if 0.0 <= dt <= 0.45:
            best = max(best, math.exp(-dt * 9.0))
    return best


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
    beat_map = dict(job.get("beat_map") or {})

    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    eng = str(job.get("render_engine") or "BLENDER_EEVEE")
    sc.render.engine = eng
    if eng == "BLENDER_EEVEE":
        sc.eevee.taa_render_samples = max(4, min(32, int(params.get("samples", 12))))
        sc.eevee.use_raytracing = False
    elif eng == "CYCLES":
        _configure_cycles_metal(sc, int(params.get("samples", 20)))

    sc.render.resolution_x, sc.render.resolution_y, sc.render.fps = W, H, fps
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    sc.view_settings.view_transform = "Standard"

    bpy.ops.object.light_add(type="AREA", location=(2.6, -3.2, 2.8))
    bpy.context.active_object.data.energy = 200.0

    mat = bpy.data.materials.new("SculptMat")
    col = _hex_lin(params.get("color", "#00D4FF"))
    mat.diffuse_color = (*col, 1.0)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*col, 1.0)
        bsdf.inputs["Metallic"].default_value = 0.85
        bsdf.inputs["Roughness"].default_value = 0.18

    count = max(4, min(24, int(params.get("count", 12))))
    radius = float(params.get("radius", 1.25))
    bars = []
    for i in range(count):
        ang = (i / float(count)) * math.tau
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(math.cos(ang) * radius, 0.0, math.sin(ang) * radius))
        obj = bpy.context.active_object
        obj.scale = (0.16, 0.16, 0.45)
        obj.rotation_euler = (0.0, ang, 0.0)
        obj.data.materials.append(mat)
        bars.append((obj, i, ang))

    bpy.ops.object.camera_add(location=(0.0, -5.6, 0.35), rotation=(math.radians(86), 0.0, 0.0))
    sc.camera = bpy.context.active_object

    out_dir.mkdir(parents=True, exist_ok=True)
    for fi in range(f_start, f_end + 1):
        t_sec = (fi - 1) / max(1.0, float(fps))
        u = (fi - 1) / max(1, total_frames - 1)
        pulse = _pulse_at(t_sec, beat_map)
        for obj, i, ang in bars:
            wave = 0.5 + 0.5 * math.sin(u * math.tau * 2.0 + i * 0.55)
            amp = 0.32 + 0.48 * wave + 0.65 * pulse
            obj.scale = (0.16, 0.16, amp)
            r_dyn = radius * (1.0 + 0.12 * pulse)
            obj.location = (math.cos(ang + u * math.tau * 0.25) * r_dyn, 0.0, math.sin(ang + u * math.tau * 0.25) * r_dyn)
        sc.frame_set(fi)
        sc.render.filepath = str(out_dir / f"frame_{fi:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
