"""Blender 5.3 Headless Template: cel_3d_typography (native RGBA, EEVEE cel-shading, beat + lyrics driven).

Renders true 3D extruded typography with flat cel-shading + dark silhouette outline and
`film_transparent = True`, anchored inside the `universal_ig_2026` safe zone.
"""

import json
import math
import os
import sys
from pathlib import Path

import bpy


def _hex_to_linear_rgb(val, default=(0.95, 0.93, 0.88)):
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            r, g, b = int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0
            return tuple(pow(c, 2.2) for c in (r, g, b))
        except ValueError:
            pass
    return default


def _load_local_font(font_name: str, fonts_dir: str):
    if not font_name:
        return None
    fdir = Path(fonts_dir)
    if fdir.is_dir():
        for fp in sorted(fdir.iterdir()):
            if fp.suffix.lower() in (".ttf", ".otf") and (
                fp.stem.lower() == font_name.lower() or font_name.lower() in fp.stem.lower()
            ):
                return bpy.data.fonts.load(str(fp))
    p = Path(font_name).expanduser()
    if p.is_file():
        return bpy.data.fonts.load(str(p))
    return None


def _make_cel_material(name: str, base_rgb, shadow_rgb):
    mat = bpy.data.materials.new(name=name)
    mat.diffuse_color = (*base_rgb, 1.0)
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
    ramp.color_ramp.elements[0].color = (*shadow_rgb, 1.0)
    ramp.color_ramp.elements[1].position = 0.38
    ramp.color_ramp.elements[1].color = (*base_rgb, 1.0)
    emis = nt.nodes.new("ShaderNodeEmission")
    emis.inputs["Strength"].default_value = 1.0
    nt.links.new(diff.outputs["BSDF"], s2r.inputs["Shader"])
    nt.links.new(s2r.outputs["Color"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], emis.inputs["Color"])
    nt.links.new(emis.outputs["Emission"], out.inputs["Surface"])
    return mat


def _make_outline_material(name: str, outline_rgb):
    mat = bpy.data.materials.new(name=name)
    mat.diffuse_color = (*outline_rgb, 1.0)
    mat.use_nodes = True
    mat.use_backface_culling = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emis = nt.nodes.new("ShaderNodeEmission")
    emis.inputs["Color"].default_value = (*outline_rgb, 1.0)
    emis.inputs["Strength"].default_value = 1.0
    nt.links.new(emis.outputs["Emission"], out.inputs["Surface"])
    return mat


def _active_word_at(t_sec: float, lyrics_map: dict, fallback_text: str, words_override: list):
    if isinstance(lyrics_map, dict) and lyrics_map.get("lines"):
        for ln in lyrics_map["lines"]:
            wlist = ln.get("words") or []
            for wi, w in enumerate(wlist):
                ws = float(w.get("start_sec", 0.0))
                we = float(w.get("end_sec", ws + 0.15))
                if ws - 0.03 <= t_sec <= we + 0.10:
                    tok = str(w.get("word") or fallback_text).strip()
                    if len(tok) <= 2 and wi + 1 < len(wlist):
                        tok = f"{tok} {str(wlist[wi + 1].get('word') or '').strip()}".strip()
                    return tok, True
        # Fallback to active line's first word or most recent word
        last_w = None
        for ln in lyrics_map["lines"]:
            for w in ln.get("words") or []:
                if float(w.get("start_sec", 0.0)) <= t_sec + 0.05:
                    last_w = str(w.get("word") or fallback_text)
        if last_w:
            return last_w, False
    if words_override:
        idx = int(t_sec * 2.0) % len(words_override)
        return str(words_override[idx]), True
    return fallback_text, False


def _since_last_hit(t_sec: float, hits: list) -> float | None:
    best = None
    for h in hits or []:
        dt = t_sec - float(h)
        if 0.0 <= dt <= 0.35:
            if best is None or dt < best:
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
    out_dir = Path(job["output_dir"])
    params = dict(job.get("params") or {})
    beat_map = job.get("beat_map") or {}
    lyrics_map = job.get("lyrics_map") or {}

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
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    sc.render.image_settings.color_depth = "8"
    sc.view_settings.view_transform = "Standard"

    # Orthographic camera gives exact universal_ig_2026 safe-zone framing (width = 10.0 units)
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.type = "ORTHO"
    ortho_w = 10.0
    cam_data.ortho_scale = ortho_w if W >= H else ortho_w * (H / float(W))
    cam_obj = bpy.data.objects.new("Cam", cam_data)
    sc.collection.objects.link(cam_obj)
    cam_obj.location = (0.0, -12.0, 0.0)
    cam_obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    sc.camera = cam_obj

    # Key directional sun light for crisp 2-tone cel shading
    sun_d = bpy.data.lights.new("SunKey", type="SUN")
    sun_d.energy = 3.2
    sun_obj = bpy.data.objects.new("SunKey", sun_d)
    sc.collection.objects.link(sun_obj)
    sun_obj.rotation_euler = (math.radians(48.0), math.radians(-18.0), math.radians(24.0))

    # Materials: base cel + accent cel + crisp dark outline
    base_rgb = _hex_to_linear_rgb(params.get("color", "#F7F5EE"))
    shadow_rgb = _hex_to_linear_rgb(params.get("shadow_color", "#B8B0A0"))
    acc_rgb = _hex_to_linear_rgb(params.get("accent_color", "#FF3B30"))
    acc_sh_rgb = _hex_to_linear_rgb(params.get("accent_shadow_color", "#9A1410"))
    outline_rgb = _hex_to_linear_rgb(params.get("outline_color", "#0D0D12"))

    mat_base = _make_cel_material("CelBase", base_rgb, shadow_rgb)
    mat_acc = _make_cel_material("CelAccent", acc_rgb, acc_sh_rgb)
    mat_out = _make_outline_material("CelOutline", outline_rgb)

    # 3D Text curve object anchored strictly inside universal_ig_2026 (x in [0.056, 0.880], y in [0.148, 0.781])
    curve = bpy.data.curves.new(name="CelTextCurve", type="FONT")
    curve.align_x = "CENTER"
    curve.align_y = "CENTER"
    curve.extrude = float(params.get("extrude", 0.22))
    curve.bevel_depth = float(params.get("bevel", 0.025))
    curve.bevel_resolution = 2
    curve.size = float(params.get("font_size", 2.55))
    loaded_font = _load_local_font(str(params.get("font_family") or "DIN Condensed Bold"), job.get("fonts_dir", ""))
    if loaded_font is not None:
        curve.font = loaded_font

    txt_obj = bpy.data.objects.new("Cel3DText", curve)
    sc.collection.objects.link(txt_obj)
    txt_obj.data.materials.append(mat_base)
    txt_obj.data.materials.append(mat_out)

    # Solidify outline modifier for bold comic/cel-shaded contour
    sol = txt_obj.modifiers.new("CelOutlineMod", type="SOLIDIFY")
    sol.thickness = float(params.get("outline_thickness", 0.055))
    sol.offset = 1.0
    sol.use_flip_normals = True
    sol.material_offset = 1

    # Map normalized universal_ig_2026 anchor (x_ratio=0.468 center of [0.056..0.880], y_ratio in [0.22..0.68])
    view_h = ortho_w * (H / float(W))
    x_ratio = max(0.28, min(0.66, float(params.get("x_ratio", 0.468))))
    y_ratio = max(0.20, min(0.70, float(params.get("y_ratio", 0.36))))
    base_x = (x_ratio - 0.5) * ortho_w
    base_z = (0.5 - y_ratio) * view_h

    fallback_text = str(params.get("text") or "SABOTAGE").upper()
    words_override = [str(w).upper() for w in (params.get("words") or [])]
    uppercase = bool(params.get("uppercase", True))
    kicks = list(beat_map.get("kick_hits_sec") or [])
    snares = list(beat_map.get("snare_hits_sec") or [])

    # Render frames [f_start..f_end] explicitly with deterministic beat + lyrics evaluation
    for f in range(f_start, f_end + 1):
        t_sec = (f - 1) / float(fps)
        word, is_active = _active_word_at(t_sec, lyrics_map, fallback_text, words_override)
        word_disp = word.upper() if uppercase else word
        curve.body = word_disp

        # Auto-fit width inside universal_ig_2026 safe band (<= 7.4 world units out of 10.0)
        max_w_units = 7.4
        char_est = max(2.2, len(word_disp) * 0.56)
        fit_scale = min(1.25, max_w_units / max(1.0, char_est * curve.size))

        dt_k = _since_last_hit(t_sec, kicks)
        dt_s = _since_last_hit(t_sec, snares)
        k_pop = ((1.0 - dt_k / 0.22) ** 2.0) * 0.22 if (dt_k is not None and dt_k < 0.22) else 0.0
        s_tilt = ((1.0 - dt_s / 0.20) ** 1.6) * 9.0 if (dt_s is not None and dt_s < 0.20) else 0.0

        use_accent = bool(is_active or (dt_s is not None and dt_s < 0.14))
        txt_obj.data.materials[0] = mat_acc if use_accent else mat_base

        sc_val = fit_scale * (1.0 + k_pop)
        txt_obj.scale = (sc_val, sc_val, sc_val)
        txt_obj.location = (base_x, 0.0, base_z)
        sway = math.sin(t_sec * 2.6) * 6.0
        txt_obj.rotation_euler = (math.radians(90.0 - 8.0), math.radians(s_tilt), math.radians(sway))

        sc.frame_set(f)
        sc.render.filepath = str(out_dir / f"frame_{f:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
