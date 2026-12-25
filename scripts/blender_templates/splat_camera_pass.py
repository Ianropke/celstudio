"""Blender 5.3 Headless Template: splat_camera_pass (3D Gaussian Splat native import + beat camera).

Imports a local .ply / .spz / .glb / .gltf Gaussian Splat natively in Blender 5.3 with an explicit
8 GB RAM file-size guard, NEVER calls Apply Transform on imported splats, and renders a clean BT.709 pass.
"""

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

MAX_SPLAT_MB_WARN = 250.0
MAX_SPLAT_MB_HARD = 500.0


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

    splat_raw = str(params.get("splat_path") or "").strip()
    if not splat_raw:
        raise ValueError("splat_camera_pass kræver params.splat_path (.ply, .spz, .glb eller .gltf).")
    splat_p = Path(splat_raw).expanduser().resolve()
    if not splat_p.is_file():
        raise FileNotFoundError(f"Splat-fil ikke fundet: {splat_p}")

    size_mb = splat_p.stat().st_size / (1024.0 * 1024.0)
    if size_mb > MAX_SPLAT_MB_HARD:
        raise MemoryError(
            f"Splat-fil ({size_mb:.1f} MB) overstiger 8 GB M1 RAM-grænsen ({MAX_SPLAT_MB_HARD:.0f} MB)."
        )
    if size_mb > MAX_SPLAT_MB_WARN:
        print(f"[splat_camera_pass] ADVARSEL: stor splat ({size_mb:.1f} MB > {MAX_SPLAT_MB_WARN:.0f} MB) på 8 GB RAM.", file=sys.stderr)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    render_engine = str(job.get("render_engine") or "BLENDER_EEVEE")
    sc.render.engine = render_engine
    if render_engine == "BLENDER_WORKBENCH":
        sc.display.shading.light = "STUDIO"
        sc.display.shading.color_type = "MATERIAL"
        sc.display.shading.show_backface_culling = True
    else:
        sc.eevee.taa_render_samples = max(4, min(24, int(params.get("samples", 12))))
        sc.eevee.use_raytracing = False
    sc.render.resolution_x = W
    sc.render.resolution_y = H
    sc.render.resolution_percentage = 100
    sc.render.fps = fps
    sc.render.film_transparent = bool(job.get("transparent_rgba", False))
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA" if sc.render.film_transparent else "RGB"
    sc.view_settings.view_transform = "Standard"

    ext = splat_p.suffix.lower()
    if ext == ".spz":
        bpy.ops.wm.spz_import(filepath=str(splat_p))
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=str(splat_p))
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(splat_p))
    else:
        raise ValueError(f"Ikke-understøttet splat-format '{ext}' (brug .ply, .spz, .glb eller .gltf).")

    # IMPORTANT Blender 5.3 rule: NEVER call bpy.ops.object.transform_apply on imported splats!
    imported = [o for o in sc.objects if o.type in ("MESH", "POINTCLOUD", "EMPTY")]
    if imported:
        pts = [o.matrix_world @ Vector(c) for o in imported for c in o.bound_box]
        center = sum(pts, Vector((0.0, 0.0, 0.0))) / max(1, len(pts))
        radius_est = max(1.5, max((p - center).length for p in pts))
    else:
        center = Vector((0.0, 0.0, 0.0))
        radius_est = 3.0

    target = bpy.data.objects.new("SplatTarget", None)
    target.location = center
    sc.collection.objects.link(target)

    cam_d = bpy.data.cameras.new("SplatCam")
    cam_d.lens = float(params.get("lens_mm", 35.0))
    cam_o = bpy.data.objects.new("SplatCam", cam_d)
    sc.collection.objects.link(cam_o)
    trk = cam_o.constraints.new(type="TRACK_TO")
    trk.target = target
    trk.track_axis = "TRACK_NEGATIVE_Z"
    trk.up_axis = "UP_Y"
    sc.camera = cam_o

    sun_d = bpy.data.lights.new("SplatLight", type="SUN")
    sun_d.energy = 2.0
    sun_o = bpy.data.objects.new("SplatLight", sun_d)
    sc.collection.objects.link(sun_o)
    sun_o.rotation_euler = (math.radians(45.0), 0.0, math.radians(30.0))

    arc_deg = float(params.get("orbit_deg", 42.0))
    dist_mult = float(params.get("distance_mult", 2.4))
    kicks = list(beat_map.get("kick_hits_sec") or [])

    for f in range(f_start, f_end + 1):
        u = (f - 1) / float(max(1, total_frames - 1))
        t_sec = (f - 1) / float(fps)
        k_imp = 0.0
        for h in kicks:
            dt = t_sec - float(h)
            if 0.0 <= dt < 0.20:
                k_imp = max(k_imp, (1.0 - dt / 0.20) ** 2.0)
        ang = math.radians(-arc_deg * 0.5 + u * arc_deg)
        dist = radius_est * dist_mult * (1.0 - 0.14 * u - 0.06 * k_imp)
        cam_o.location = (
            center.x + math.sin(ang) * dist,
            center.y - math.cos(ang) * dist,
            center.z + radius_est * (0.25 + 0.12 * math.sin(u * math.pi)),
        )
        sc.frame_set(f)
        sc.render.filepath = str(out_dir / f"frame_{f:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
