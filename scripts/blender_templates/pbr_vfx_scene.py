"""Blender 5.3 Headless Template: pbr_vfx_scene (Cycles Metal PBR, gritty weathered steel, multi-pass EXR).

Generic, configurable photorealistic 3D VFX template for tracked live-action night/outdoor plates:
- Cycles Apple Silicon Metal GPU + OpenImageDenoise + Cycles Motion Blur.
- Massive architectural 3D typography with subtle rolled-plate surface imperfection (Displace) +
  physical micro-bevels so edges catch realistic, non-CG grazing light.
- Gritty, weathered outdoor steel Principled BSDF:
    * Dark raw brushed/rolled steel with mottled oxidation & ambient occlusion in crevices
    * Vertical rain streaks & dark road-splash/grime patina on the lower 0.65 m
    * Realistic scuff & scratch marks concentrated at bicycle handlebar/pedal height (0.55-1.15 m)
- Plate-derived equirectangular night environment reflection map (sampled directly from the live
  plate's sky, trees, buildings, and wet road) + realistic downward-aimed diffuse streetlamp cones
  (never harsh studio spotlight hotspots).
- Dedicated physical ground contact-AO + directional Shadow Catcher pass so objects sit heavy and
  firmly grounded on damp asphalt, plus light-linked object-only wet road reflection pass.
- Exports 4 separate single-layer 32-bit float linear EXR passes via Blender 5.3 compositing_node_group:
    * passes/beauty/frame_%04d.exr      (RGBA linear float32)
    * passes/shadow/frame_%04d.exr      (Combined Shadow Catcher + Contact AO linear float32)
    * passes/reflection/frame_%04d.exr  (Object-only wet road reflection RGBA linear float32)
    * passes/mist/frame_%04d.exr        (Normalized Mist depth linear float32)
"""

from __future__ import annotations

import json
import math
import shutil
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


def _kelvin_to_linear_rgb(kelvin: float) -> tuple[float, float, float]:
    """Approximate blackbody color temperature (K) -> linear RGB."""
    t = max(1000.0, min(12000.0, float(kelvin))) / 100.0
    if t <= 66.0:
        r = 1.0
        g = max(0.0, min(1.0, (99.4708025861 * math.log(t) - 161.1195681661) / 255.0))
        b = 0.0 if t <= 19.0 else max(0.0, min(1.0, (138.5177312231 * math.log(t - 10.0) - 305.0447927307) / 255.0))
    else:
        r = max(0.0, min(1.0, (329.698727446 * ((t - 60.0) ** -0.1332047592)) / 255.0))
        g = max(0.0, min(1.0, (288.1221695283 * ((t - 60.0) ** -0.0755148492)) / 255.0))
        b = 1.0
    return (pow(r, 2.2), pow(g, 2.2), pow(b, 2.2))


def _resolve_font(font_hint: str, fonts_dir: str):
    cands = []
    if font_hint:
        p = Path(font_hint).expanduser()
        if p.is_file():
            cands.append(p)
    for d in (
        Path(fonts_dir) if fonts_dir else None,
        Path("/System/Library/Fonts/Supplemental"),
        Path("/Library/Fonts"),
        Path.home() / "Library" / "Fonts",
    ):
        if d is None or not d.is_dir():
            continue
        if font_hint:
            for fp in sorted(d.iterdir()):
                if fp.suffix.lower() in (".ttf", ".otf") and font_hint.lower() in fp.stem.lower():
                    cands.append(fp)
        for pref in ("DIN Alternate Bold.ttf", "Arial Black.ttf", "DIN Condensed Bold.ttf", "Impact.ttf"):
            pf = d / pref
            if pf.is_file():
                cands.append(pf)
    for fp in cands:
        try:
            return bpy.data.fonts.load(str(fp))
        except Exception:
            continue
    return None


def _configure_cycles(sc, device_pref: str, samples: int, use_motion_blur: bool, shutter: float):
    sc.render.engine = "CYCLES"
    prefs = bpy.context.preferences.addons["cycles"].preferences
    if device_pref == "METAL":
        try:
            prefs.compute_device_type = "METAL"
            prefs.refresh_devices()
            metal_used = False
            for d in prefs.devices:
                use_it = (d.type == "METAL")
                d.use = use_it
                if use_it:
                    metal_used = True
            sc.cycles.device = "GPU" if metal_used else "CPU"
        except Exception:
            sc.cycles.device = "CPU"
    else:
        sc.cycles.device = "CPU"

    sc.cycles.samples = max(4, int(samples))
    sc.cycles.use_adaptive_sampling = True
    sc.cycles.adaptive_threshold = 0.025
    sc.cycles.use_denoising = True
    if hasattr(sc.cycles, "denoiser"):
        sc.cycles.denoiser = "OPENIMAGEDENOISE"
    sc.cycles.max_bounces = 6
    sc.cycles.diffuse_bounces = 2
    sc.cycles.glossy_bounces = 4
    sc.cycles.transmission_bounces = 2
    sc.cycles.transparent_max_bounces = 4
    sc.cycles.sample_clamp_direct = 4.5
    sc.cycles.sample_clamp_indirect = 3.0
    sc.render.use_motion_blur = bool(use_motion_blur)
    sc.render.motion_blur_shutter = float(shutter)
    if hasattr(sc.render, "motion_blur_position"):
        sc.render.motion_blur_position = "CENTER"


def _build_night_street_world(sc, params: dict):
    """Build naturalistic outdoor night environment from actual plate-derived equirectangular panorama (or palette fallback).

    Provides 75-80% of the diffuse overcast Danish night sky + road bounce illumination so the steel
    never looks lit by artificial studio spotlights. Includes a Ray-Depth gate for Pass 2 so the wet
    road reflection pass captures ONLY the 3D object, never sky/street glare.
    """
    world = bpy.data.worlds.new("NightStreetEnv")
    sc.world = world
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")

    env_path = str(params.get("plate_env_path") or "").strip()
    if env_path and Path(env_path).is_file():
        tc = nt.nodes.new("ShaderNodeTexCoord")
        mapping = nt.nodes.new("ShaderNodeMapping")
        mapping.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(float(params.get("env_rot_z_deg", -90.0))))
        nt.links.new(tc.outputs["Generated"], mapping.inputs["Vector"])

        env_tex = nt.nodes.new("ShaderNodeTexEnvironment")
        env_img = bpy.data.images.load(env_path)
        env_tex.image = env_img
        nt.links.new(mapping.outputs["Vector"], env_tex.inputs["Vector"])

        # Gentle desaturation / luminance control so reflections stay grounded and gritty
        hsv = nt.nodes.new("ShaderNodeHueSaturation")
        hsv.inputs["Saturation"].default_value = float(params.get("env_saturation", 0.78))
        hsv.inputs["Value"].default_value = float(params.get("env_value", 0.95))
        nt.links.new(env_tex.outputs["Color"], hsv.inputs["Color"])
        color_socket = hsv.outputs["Color"]
    else:
        tc = nt.nodes.new("ShaderNodeTexCoord")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(tc.outputs["Generated"], sep.inputs["Vector"])

        sky_rgb = tuple(params.get("sky_haze_linear", [0.068, 0.058, 0.046]))
        horizon_rgb = tuple(params.get("horizon_glow_linear", [0.085, 0.072, 0.055]))
        ground_rgb = tuple(params.get("ground_bounce_linear", [0.018, 0.016, 0.014]))

        z_map = nt.nodes.new("ShaderNodeMapRange")
        z_map.inputs["From Min"].default_value = -0.35
        z_map.inputs["From Max"].default_value = 0.65
        nt.links.new(sep.outputs["Z"], z_map.inputs["Value"])

        ramp_v = nt.nodes.new("ShaderNodeValToRGB")
        ramp_v.color_ramp.elements[0].position = 0.0
        ramp_v.color_ramp.elements[0].color = (*ground_rgb, 1.0)
        e_mid = ramp_v.color_ramp.elements.new(0.45)
        e_mid.color = (*horizon_rgb, 1.0)
        ramp_v.color_ramp.elements[-1].position = 1.0
        ramp_v.color_ramp.elements[-1].color = (*sky_rgb, 1.0)
        nt.links.new(z_map.outputs["Result"], ramp_v.inputs["Fac"])
        color_socket = ramp_v.outputs["Color"]

    # Reflection-pass gate: when gate==1.0, suppress 1st-bounce (Ray Depth <= 1) world reflections
    lp = nt.nodes.new("ShaderNodeLightPath")
    gt_depth = nt.nodes.new("ShaderNodeMath")
    gt_depth.operation = "GREATER_THAN"
    gt_depth.inputs[1].default_value = 1.5
    nt.links.new(lp.outputs["Ray Depth"], gt_depth.inputs[0])

    gate_val = nt.nodes.new("ShaderNodeValue")
    gate_val.name = "ReflPassWorldGate"
    gate_val.outputs[0].default_value = 0.0

    mix_gate = nt.nodes.new("ShaderNodeMix")
    mix_gate.data_type = "FLOAT"
    mix_gate.inputs[2].default_value = 1.0
    nt.links.new(gate_val.outputs[0], mix_gate.inputs[0])
    nt.links.new(gt_depth.outputs["Value"], mix_gate.inputs[3])

    str_mul = nt.nodes.new("ShaderNodeMath")
    str_mul.operation = "MULTIPLY"
    str_mul.inputs[0].default_value = float(params.get("env_strength", 1.15))
    nt.links.new(mix_gate.outputs[0], str_mul.inputs[1])

    nt.links.new(color_socket, bg.inputs["Color"])
    nt.links.new(str_mul.outputs["Value"], bg.inputs["Strength"])
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    return gate_val


def _make_gritty_weathered_steel_material(params: dict):
    """Build naturalistic, gritty outdoor brushed/rolled Danish street steel Principled BSDF.

    Features:
      - Mottled dark raw brushed steel base (never uniform chrome/brass)
      - Crevice Ambient Occlusion grime darkening
      - Heavy lower road-splash/mud/salt grime zone (Z = 0.0..0.68 m) with reduced metallic & higher roughness
      - Vertical rain drip streaks running down the faces
      - Concentrated bicycle-leaning scuff marks & scratches at handlebar/pedal height (Z = 0.55..1.18 m)
      - Subtle worn micro-bevel edge highlights + damp rain coat
    """
    mat = bpy.data.materials.new("GrittyWeatheredSteel")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Anisotropic"].default_value = float(params.get("steel_anisotropic", 0.55))
    bsdf.inputs["Anisotropic Rotation"].default_value = float(params.get("steel_aniso_rot", 0.0))

    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep_obj = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Object"], sep_obj.inputs["Vector"])

    # 1. Directional brushed/rolled steel grain
    map_brush = nt.nodes.new("ShaderNodeMapping")
    map_brush.inputs["Scale"].default_value = (6.0, 6.0, 95.0)
    nt.links.new(tc.outputs["Object"], map_brush.inputs["Vector"])

    noise_brush = nt.nodes.new("ShaderNodeTexNoise")
    noise_brush.inputs["Scale"].default_value = 5.0
    noise_brush.inputs["Detail"].default_value = 12.0
    noise_brush.inputs["Roughness"].default_value = 0.70
    nt.links.new(map_brush.outputs["Vector"], noise_brush.inputs["Vector"])

    # 2. Macro blotchy oxidation / weathering (kills uniform CG look completely!)
    noise_ox = nt.nodes.new("ShaderNodeTexNoise")
    noise_ox.inputs["Scale"].default_value = 1.8
    noise_ox.inputs["Detail"].default_value = 10.0
    noise_ox.inputs["Roughness"].default_value = 0.68
    noise_ox.inputs["Distortion"].default_value = 0.45
    nt.links.new(tc.outputs["Object"], noise_ox.inputs["Vector"])

    # 3. Vertical rain & grime drip streaks
    map_rain = nt.nodes.new("ShaderNodeMapping")
    map_rain.inputs["Scale"].default_value = (14.0, 14.0, 1.1)
    nt.links.new(tc.outputs["Object"], map_rain.inputs["Vector"])

    noise_rain = nt.nodes.new("ShaderNodeTexNoise")
    noise_rain.inputs["Scale"].default_value = 3.5
    noise_rain.inputs["Detail"].default_value = 8.0
    noise_rain.inputs["Roughness"].default_value = 0.62
    nt.links.new(map_rain.outputs["Vector"], noise_rain.inputs["Vector"])

    rain_fac = nt.nodes.new("ShaderNodeMapRange")
    rain_fac.inputs["From Min"].default_value = 0.48
    rain_fac.inputs["From Max"].default_value = 0.78
    rain_fac.inputs["To Min"].default_value = 0.0
    rain_fac.inputs["To Max"].default_value = 1.0
    nt.links.new(noise_rain.outputs["Fac"], rain_fac.inputs["Value"])

    # 4. Road-splash / wet mud / winter salt grime on lower 0.0..0.72 m (broken up by noise!)
    noise_splash = nt.nodes.new("ShaderNodeTexNoise")
    noise_splash.inputs["Scale"].default_value = 4.5
    noise_splash.inputs["Detail"].default_value = 9.0
    noise_splash.inputs["Roughness"].default_value = 0.72
    nt.links.new(tc.outputs["Object"], noise_splash.inputs["Vector"])

    splash_disp = nt.nodes.new("ShaderNodeMath")
    splash_disp.operation = "MULTIPLY_ADD"
    splash_disp.inputs[1].default_value = 0.35
    splash_disp.inputs[2].default_value = -0.15
    nt.links.new(noise_splash.outputs["Fac"], splash_disp.inputs[0])

    z_noisy = nt.nodes.new("ShaderNodeMath")
    z_noisy.operation = "ADD"
    nt.links.new(sep_obj.outputs["Z"], z_noisy.inputs[0])
    nt.links.new(splash_disp.outputs["Value"], z_noisy.inputs[1])

    bottom_grime = nt.nodes.new("ShaderNodeMapRange")
    bottom_grime.inputs["From Min"].default_value = 0.04
    bottom_grime.inputs["From Max"].default_value = 0.72
    bottom_grime.inputs["To Min"].default_value = 1.0
    bottom_grime.inputs["To Max"].default_value = 0.0
    nt.links.new(z_noisy.outputs["Value"], bottom_grime.inputs["Value"])

    # 5. Bicycle leaning scuffs & diagonal metal scratches concentrated at Z = 0.50..1.20 m
    #    (handlebar rubber scuffs + pedal/rack bare-metal scratches)
    z_bike_lo = nt.nodes.new("ShaderNodeMapRange")
    z_bike_lo.inputs["From Min"].default_value = 0.42
    z_bike_lo.inputs["From Max"].default_value = 0.62
    nt.links.new(sep_obj.outputs["Z"], z_bike_lo.inputs["Value"])

    z_bike_hi = nt.nodes.new("ShaderNodeMapRange")
    z_bike_hi.inputs["From Min"].default_value = 1.05
    z_bike_hi.inputs["From Max"].default_value = 1.32
    z_bike_hi.inputs["To Min"].default_value = 1.0
    z_bike_hi.inputs["To Max"].default_value = 0.0
    nt.links.new(sep_obj.outputs["Z"], z_bike_hi.inputs["Value"])

    bike_band = nt.nodes.new("ShaderNodeMath")
    bike_band.operation = "MULTIPLY"
    nt.links.new(z_bike_lo.outputs["Result"], bike_band.inputs[0])
    nt.links.new(z_bike_hi.outputs["Result"], bike_band.inputs[1])

    # Diagonal bicycle-leaning scuff & scratch clusters (visible at 15.5m camera distance!)
    map_scr = nt.nodes.new("ShaderNodeMapping")
    map_scr.inputs["Rotation"].default_value = (0.0, math.radians(24.0), math.radians(12.0))
    map_scr.inputs["Scale"].default_value = (1.6, 1.6, 26.0)
    nt.links.new(tc.outputs["Object"], map_scr.inputs["Vector"])

    noise_scr = nt.nodes.new("ShaderNodeTexNoise")
    noise_scr.inputs["Scale"].default_value = 5.2
    noise_scr.inputs["Detail"].default_value = 9.0
    noise_scr.inputs["Roughness"].default_value = 0.65
    nt.links.new(map_scr.outputs["Vector"], noise_scr.inputs["Vector"])

    scr_sharp = nt.nodes.new("ShaderNodeMapRange")
    scr_sharp.inputs["From Min"].default_value = 0.60
    scr_sharp.inputs["From Max"].default_value = 0.72
    nt.links.new(noise_scr.outputs["Fac"], scr_sharp.inputs["Value"])

    # Patchy localization so bicycle scuffs appear in realistic clusters, not everywhere evenly
    noise_patch = nt.nodes.new("ShaderNodeTexNoise")
    noise_patch.inputs["Scale"].default_value = 1.15
    noise_patch.inputs["Detail"].default_value = 4.0
    nt.links.new(tc.outputs["Object"], noise_patch.inputs["Vector"])

    patch_mask = nt.nodes.new("ShaderNodeMapRange")
    patch_mask.inputs["From Min"].default_value = 0.44
    patch_mask.inputs["From Max"].default_value = 0.66
    nt.links.new(noise_patch.outputs["Fac"], patch_mask.inputs["Value"])

    scuff_zone = nt.nodes.new("ShaderNodeMath")
    scuff_zone.operation = "MULTIPLY"
    nt.links.new(bike_band.outputs["Value"], scuff_zone.inputs[0])
    nt.links.new(patch_mask.outputs["Result"], scuff_zone.inputs[1])

    scratch_mask = nt.nodes.new("ShaderNodeMath")
    scratch_mask.operation = "MULTIPLY"
    nt.links.new(scuff_zone.outputs["Value"], scratch_mask.inputs[0])
    nt.links.new(scr_sharp.outputs["Result"], scratch_mask.inputs[1])

    # Dark rubber tire/grip rub marks inside scuff clusters
    rub_noise = nt.nodes.new("ShaderNodeTexNoise")
    rub_noise.inputs["Scale"].default_value = 4.2
    rub_noise.inputs["Detail"].default_value = 6.0
    nt.links.new(tc.outputs["Object"], rub_noise.inputs["Vector"])
    rub_sharp = nt.nodes.new("ShaderNodeMapRange")
    rub_sharp.inputs["From Min"].default_value = 0.54
    rub_sharp.inputs["From Max"].default_value = 0.70
    nt.links.new(rub_noise.outputs["Fac"], rub_sharp.inputs["Value"])
    rub_mask = nt.nodes.new("ShaderNodeMath")
    rub_mask.operation = "MULTIPLY"
    nt.links.new(scuff_zone.outputs["Value"], rub_mask.inputs[0])
    nt.links.new(rub_sharp.outputs["Result"], rub_mask.inputs[1])

    # 6. Shader Ambient Occlusion (4 samples — fast on M1 Metal + clean with OIDN)
    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.samples = 4
    ao.inputs["Distance"].default_value = 0.55
    ao_ramp = nt.nodes.new("ShaderNodeMapRange")
    ao_ramp.inputs["From Min"].default_value = 0.25
    ao_ramp.inputs["From Max"].default_value = 0.92
    ao_ramp.inputs["To Min"].default_value = 0.36
    ao_ramp.inputs["To Max"].default_value = 1.0
    nt.links.new(ao.outputs["AO"], ao_ramp.inputs["Value"])

    # --- BASE COLOR ASSEMBLY ---
    # Raw dark weathered street steel mottled between cold dark iron and brushed steel
    base_dark = tuple(params.get("steel_dark_linear", [0.095, 0.105, 0.118]))
    base_mid = tuple(params.get("steel_base_linear", [0.225, 0.242, 0.262]))
    grime_col = (0.032, 0.030, 0.026, 1.0)      # Dark wet Danish asphalt/mud splash
    scratch_col = (0.44, 0.46, 0.49, 1.0)       # Exposed brighter raw steel inside bicycle scratches
    rub_col = (0.018, 0.018, 0.020, 1.0)        # Black rubber handlebar/tire scuff

    col_mottle = nt.nodes.new("ShaderNodeMix")
    col_mottle.data_type = "RGBA"
    col_mottle.inputs[6].default_value = (*base_dark, 1.0)
    col_mottle.inputs[7].default_value = (*base_mid, 1.0)
    nt.links.new(noise_ox.outputs["Fac"], col_mottle.inputs["Factor"])

    # Mix rain streaks (slightly darker damp oxidation)
    col_rain = nt.nodes.new("ShaderNodeMix")
    col_rain.data_type = "RGBA"
    col_rain.inputs[7].default_value = (base_dark[0] * 0.72, base_dark[1] * 0.70, base_dark[2] * 0.68, 1.0)
    rain_col_w = nt.nodes.new("ShaderNodeMath")
    rain_col_w.operation = "MULTIPLY"
    rain_col_w.inputs[1].default_value = 0.42
    nt.links.new(rain_fac.outputs["Result"], rain_col_w.inputs[0])
    nt.links.new(rain_col_w.outputs["Value"], col_rain.inputs["Factor"])
    nt.links.new(col_mottle.outputs[2], col_rain.inputs[6])

    # Mix lower road splash grime
    col_grime = nt.nodes.new("ShaderNodeMix")
    col_grime.data_type = "RGBA"
    col_grime.inputs[7].default_value = grime_col
    grime_w = nt.nodes.new("ShaderNodeMath")
    grime_w.operation = "MULTIPLY"
    grime_w.inputs[1].default_value = 0.78
    nt.links.new(bottom_grime.outputs["Result"], grime_w.inputs[0])
    nt.links.new(grime_w.outputs["Value"], col_grime.inputs["Factor"])
    nt.links.new(col_rain.outputs[2], col_grime.inputs[6])

    # Mix rubber scuffs (dark matte)
    col_rub = nt.nodes.new("ShaderNodeMix")
    col_rub.data_type = "RGBA"
    col_rub.inputs[7].default_value = rub_col
    rub_w = nt.nodes.new("ShaderNodeMath")
    rub_w.operation = "MULTIPLY"
    rub_w.inputs[1].default_value = 0.75
    nt.links.new(rub_mask.outputs["Value"], rub_w.inputs[0])
    nt.links.new(rub_w.outputs["Value"], col_rub.inputs["Factor"])
    nt.links.new(col_grime.outputs[2], col_rub.inputs[6])

    # Mix bare-metal bicycle scratches (brighter exposed steel streaks)
    col_scr = nt.nodes.new("ShaderNodeMix")
    col_scr.data_type = "RGBA"
    col_scr.inputs[7].default_value = scratch_col
    nt.links.new(scratch_mask.outputs["Value"], col_scr.inputs["Factor"])
    nt.links.new(col_rub.outputs[2], col_scr.inputs[6])

    # Multiply crevice AO
    col_ao = nt.nodes.new("ShaderNodeMix")
    col_ao.data_type = "RGBA"
    col_ao.blend_type = "MULTIPLY"
    col_ao.inputs["Factor"].default_value = 1.0
    nt.links.new(col_scr.outputs[2], col_ao.inputs[6])
    nt.links.new(ao_ramp.outputs["Result"], col_ao.inputs[7])
    nt.links.new(col_ao.outputs[2], bsdf.inputs["Base Color"])

    # --- METALLIC ASSEMBLY (grime & rubber reduce metallic; raw steel/scratches stay metallic) ---
    dirty_nonmetal = nt.nodes.new("ShaderNodeMath")
    dirty_nonmetal.operation = "MAXIMUM"
    nt.links.new(bottom_grime.outputs["Result"], dirty_nonmetal.inputs[0])
    nt.links.new(rub_mask.outputs["Value"], dirty_nonmetal.inputs[1])

    met_map = nt.nodes.new("ShaderNodeMapRange")
    met_map.inputs["From Min"].default_value = 0.0
    met_map.inputs["From Max"].default_value = 1.0
    met_map.inputs["To Min"].default_value = 0.94
    met_map.inputs["To Max"].default_value = 0.35
    nt.links.new(dirty_nonmetal.outputs["Value"], met_map.inputs["Value"])
    nt.links.new(met_map.outputs["Result"], bsdf.inputs["Metallic"])

    # --- ROUGHNESS ASSEMBLY (0.28..0.58 gritty brushed + oxidized + rougher grime, shinier rain & scratches) ---
    r_min = float(params.get("steel_roughness_min", 0.28))
    r_max = float(params.get("steel_roughness_max", 0.56))
    r_base = nt.nodes.new("ShaderNodeMapRange")
    r_base.inputs["From Min"].default_value = 0.25
    r_base.inputs["From Max"].default_value = 0.78
    r_base.inputs["To Min"].default_value = r_min
    r_base.inputs["To Max"].default_value = r_max
    nt.links.new(noise_ox.outputs["Fac"], r_base.inputs["Value"])

    # Add brushed micro-variation
    r_b_var = nt.nodes.new("ShaderNodeMapRange")
    r_b_var.inputs["From Min"].default_value = 0.2
    r_b_var.inputs["From Max"].default_value = 0.8
    r_b_var.inputs["To Min"].default_value = -0.06
    r_b_var.inputs["To Max"].default_value = 0.08
    nt.links.new(noise_brush.outputs["Fac"], r_b_var.inputs["Value"])

    r_sum1 = nt.nodes.new("ShaderNodeMath")
    r_sum1.operation = "ADD"
    nt.links.new(r_base.outputs["Result"], r_sum1.inputs[0])
    nt.links.new(r_b_var.outputs["Result"], r_sum1.inputs[1])

    # Lower grime & rubber scuffs are matte/rougher (+0.22)
    r_grime = nt.nodes.new("ShaderNodeMath")
    r_grime.operation = "MULTIPLY_ADD"
    r_grime.inputs[1].default_value = 0.24
    nt.links.new(dirty_nonmetal.outputs["Value"], r_grime.inputs[0])
    nt.links.new(r_sum1.outputs["Value"], r_grime.inputs[2])

    # Damp rain streaks lower roughness slightly (-0.12)
    r_rain = nt.nodes.new("ShaderNodeMath")
    r_rain.operation = "MULTIPLY_ADD"
    r_rain.inputs[1].default_value = -0.11
    nt.links.new(rain_fac.outputs["Result"], r_rain.inputs[0])
    nt.links.new(r_grime.outputs["Value"], r_rain.inputs[2])

    # Bare metal bicycle scratches are sharper/shinier (0.16)
    r_final = nt.nodes.new("ShaderNodeMix")
    r_final.data_type = "FLOAT"
    r_final.inputs[3].default_value = 0.16
    nt.links.new(scratch_mask.outputs["Value"], r_final.inputs[0])
    nt.links.new(r_rain.outputs["Value"], r_final.inputs[2])

    r_clamp = nt.nodes.new("ShaderNodeClamp")
    r_clamp.inputs["Min"].default_value = 0.14
    r_clamp.inputs["Max"].default_value = 0.82
    nt.links.new(r_final.outputs[0], r_clamp.inputs["Value"])
    nt.links.new(r_clamp.outputs["Result"], bsdf.inputs["Roughness"])

    # Subtle damp rain sheen coat (suppressed in muddy grime & rubber areas)
    if "Coat Weight" in bsdf.inputs:
        coat_w = nt.nodes.new("ShaderNodeMapRange")
        coat_w.inputs["From Min"].default_value = 0.0
        coat_w.inputs["From Max"].default_value = 1.0
        coat_w.inputs["To Min"].default_value = float(params.get("rain_coat_weight", 0.16))
        coat_w.inputs["To Max"].default_value = 0.04
        nt.links.new(dirty_nonmetal.outputs["Value"], coat_w.inputs["Value"])
        nt.links.new(coat_w.outputs["Result"], bsdf.inputs["Coat Weight"])
        bsdf.inputs["Coat Roughness"].default_value = float(params.get("rain_coat_roughness", 0.11))
        bsdf.inputs["Coat IOR"].default_value = 1.333

    # --- MULTI-SCALE BUMP (brushed grain + oxidation pits + carved bicycle scratches) ---
    bump_grain = nt.nodes.new("ShaderNodeBump")
    bump_grain.inputs["Strength"].default_value = float(params.get("steel_bump_strength", 0.085))
    bump_grain.inputs["Distance"].default_value = 0.003
    nt.links.new(noise_brush.outputs["Fac"], bump_grain.inputs["Height"])

    bump_ox = nt.nodes.new("ShaderNodeBump")
    bump_ox.inputs["Strength"].default_value = 0.09
    bump_ox.inputs["Distance"].default_value = 0.006
    nt.links.new(noise_ox.outputs["Fac"], bump_ox.inputs["Height"])
    nt.links.new(bump_grain.outputs["Normal"], bump_ox.inputs["Normal"])

    bump_scr = nt.nodes.new("ShaderNodeBump")
    bump_scr.invert = True  # Scratches indent INTO the metal
    bump_scr.inputs["Strength"].default_value = 0.22
    bump_scr.inputs["Distance"].default_value = 0.004
    nt.links.new(scratch_mask.outputs["Value"], bump_scr.inputs["Height"])
    nt.links.new(bump_ox.outputs["Normal"], bump_scr.inputs["Normal"])
    nt.links.new(bump_scr.outputs["Normal"], bsdf.inputs["Normal"])

    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _make_wet_road_reflection_material(params: dict):
    """Dark rough-wet Danish asphalt reflector for isolated ground_reflection pass."""
    mat = bpy.data.materials.new("WetRoadReflector")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["IOR"].default_value = 1.42
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = float(params.get("road_specular_level", 0.95))
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = float(params.get("road_coat_weight", 0.85))
        bsdf.inputs["Coat Roughness"].default_value = float(params.get("road_coat_roughness", max(0.06, float(params.get("road_roughness", 0.12)) * 0.72)))

    tc = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 55.0
    noise.inputs["Detail"].default_value = 10.0
    noise.inputs["Roughness"].default_value = 0.72
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

    r_base = float(params.get("road_roughness", 0.16))
    r_map = nt.nodes.new("ShaderNodeMapRange")
    r_map.inputs["From Min"].default_value = 0.25
    r_map.inputs["From Max"].default_value = 0.75
    r_map.inputs["To Min"].default_value = max(0.06, r_base * 0.70)
    r_map.inputs["To Max"].default_value = min(0.42, r_base * 1.95)
    nt.links.new(noise.outputs["Fac"], r_map.inputs["Value"])
    nt.links.new(r_map.outputs["Result"], bsdf.inputs["Roughness"])

    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = float(params.get("road_bump_strength", 0.14))
    bump.inputs["Distance"].default_value = 0.010
    nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def _build_monumental_3d_text(sc, params: dict, fonts_dir: str, mat_steel):
    """Create heavy architectural 3D steel text planted firmly into Z=0 with subtle plate-warp & micro-bevels."""
    title_text = str(params.get("title_text") or "2026")
    target_width = float(params.get("width_m", 4.3))
    target_height = float(params.get("height_m", 2.75))
    target_depth = float(params.get("depth_m", 0.80))
    center_x = float(params.get("center_x_m", 2.85))
    dist_y = float(params.get("distance_y_m", 15.5))
    yaw_deg = float(params.get("yaw_deg", 0.0))
    sink_m = float(params.get("ground_sink_m", 0.025))  # Plant 2.5 cm into asphalt so zero gap ever shows!

    curve = bpy.data.curves.new("MonumentTitleCurve", type="FONT")
    curve.body = title_text
    curve.align_x = "CENTER"
    curve.align_y = "BOTTOM"
    curve.space_character = float(params.get("letter_spacing", 1.06))
    curve.size = 1.0
    curve.extrude = 0.14
    curve.bevel_depth = 0.0028
    curve.bevel_resolution = 4
    curve.resolution_u = 20

    font_obj = _resolve_font(str(params.get("font_family") or "DIN Alternate Bold"), fonts_dir)
    if font_obj is not None:
        curve.font = font_obj

    txt_obj = bpy.data.objects.new("MonumentTitle", curve)
    sc.collection.objects.link(txt_obj)
    txt_obj.rotation_euler = (math.radians(90.0), 0.0, math.radians(yaw_deg))

    bpy.context.view_layer.objects.active = txt_obj
    txt_obj.select_set(True)
    bpy.ops.object.convert(target="MESH")
    txt_obj = bpy.context.active_object
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

    verts = [v.co for v in txt_obj.data.vertices]
    raw_w = max(1e-4, max(v.x for v in verts) - min(v.x for v in verts))
    raw_d = max(1e-4, max(v.y for v in verts) - min(v.y for v in verts))
    raw_h = max(1e-4, max(v.z for v in verts) - min(v.z for v in verts))

    txt_obj.scale = (target_width / raw_w, target_depth / raw_d, target_height / raw_h)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    # Center X/Y and seat bottom firmly at Z = -sink_m (slightly embedded into asphalt, zero floating gap!)
    verts2 = [v.co for v in txt_obj.data.vertices]
    cx0 = 0.5 * (min(v.x for v in verts2) + max(v.x for v in verts2))
    cy0 = 0.5 * (min(v.y for v in verts2) + max(v.y for v in verts2))
    zmin = min(v.z for v in verts2)
    for v in txt_obj.data.vertices:
        v.co.x -= cx0
        v.co.y -= cy0
        v.co.z -= (zmin + sink_m)
    txt_obj.data.update()

    # Subtle physical steel-plate waviness / slight edge dents (3-4 mm) so flat faces aren't sterile CG planes
    try:
        disp_tex = bpy.data.textures.new("PlateWarpTex", type="CLOUDS")
        disp_tex.noise_scale = 0.45
        disp_tex.noise_depth = 3
        disp = txt_obj.modifiers.new("RolledPlateWarp", type="DISPLACE")
        disp.texture = disp_tex
        disp.strength = float(params.get("plate_warp_m", 0.005))
        disp.mid_level = 0.5
    except Exception:
        pass

    for p in txt_obj.data.polygons:
        p.use_smooth = True
    try:
        edge_split = txt_obj.modifiers.new("RimBevelNormals", type="EDGE_SPLIT")
        edge_split.split_angle = math.radians(34.0)
    except Exception:
        pass

    txt_obj.location = (center_x, dist_y, 0.0)
    txt_obj.rotation_euler = (0.0, 0.0, math.radians(yaw_deg))
    txt_obj.data.materials.clear()
    txt_obj.data.materials.append(mat_steel)
    return txt_obj


def _build_streetlamp_rig(sc, params: dict) -> list:
    """Place physically calibrated, equal-wattage Danish park/streetlamp fixtures at measured 3D pole positions.

    Uses true inverse-square (1/r^2) falloff from identical fixtures along the measured pole line:
      - Lamp #1 (beside & slightly in front-left of "2"): closest (~2.2m) -> strongest warm-neutral grazing
        light on left side & front of "2", falling off naturally across "0", "2", "6".
      - Lamp #2 (further down path behind left): identical fixture (~5.2m) -> naturally ~4x weaker rear-left rim.
      - Lamp #0 (inferred fixture behind/above camera): identical fixture (~14.5m in front) -> gentle, realistic
        weak front illumination across the face of all digits so they are readable without spotlight hotspots.

    Each fixture models a flat-hooded Danish streetlamp (wide 166 deg downward-biased diffuse lantern cone
    from a soft 0.35m frosted diffuser) calibrated to the exact linear RGB tint sampled from the real pavement.
    """
    if params.get("lamp_color_linear"):
        lamp_col = tuple(float(c) for c in params["lamp_color_linear"][:3])
    else:
        lamp_col = _kelvin_to_linear_rgb(float(params.get("lamp_kelvin", 3000.0)))

    lamp_energy = float(params.get("lamp_wattage", 140.0))
    lamp_radius = float(params.get("lamp_diffuser_radius_m", 0.38))
    dist_y = float(params.get("distance_y_m", 15.5))

    # Accept explicit measured 3D pole coordinates from config, or derive from default spacing
    default_poles = [
        ("StreetLamp0_BehindCam", [0.0, 1.5, 2.80], 1.0),
        ("StreetLamp1_BesideLeft", [-0.10, 13.45, 2.55], 1.0),
        ("StreetLamp2_FurtherBack", [0.0, 20.51, 2.45], 1.0),
    ]
    poles = params.get("lamp_poles") or default_poles

    lights: list = []
    for entry in poles:
        if isinstance(entry, dict):
            name = str(entry.get("name", "StreetLamp"))
            loc = tuple(float(v) for v in entry["pos"])
            mult = float(entry.get("energy_mult", 1.0))
        else:
            name, loc_raw, mult = entry[0], entry[1], float(entry[2]) if len(entry) > 2 else 1.0
            loc = tuple(float(v) for v in loc_raw)

        # Real Danish park/streetlamp frosted glass lantern: omnidirectional 360-deg POINT source
        # with realistic 0.30m diffuser radius so light naturally radiates sideways & down at exact 1/r^2!
        pt_d = bpy.data.lights.new(name, type="POINT")
        pt_d.color = lamp_col
        pt_d.energy = lamp_energy * mult
        pt_d.shadow_soft_size = lamp_radius
        pt_o = bpy.data.objects.new(name, pt_d)
        pt_o.location = loc
        sc.collection.objects.link(pt_o)
        lights.append(pt_o)

    # Very subtle overcast Danish night-fog overhead dome fill (broad, soft sky ambient)
    sky_d = bpy.data.lights.new("OvercastNightDome", type="AREA")
    sky_d.color = (0.80, 0.77, 0.72)
    sky_d.energy = float(params.get("sky_fill_energy", 180.0))
    sky_d.size = 20.0
    sky_o = bpy.data.objects.new("OvercastNightDome", sky_d)
    sky_o.location = (float(params.get("center_x_m", 2.85)), dist_y - 1.5, 14.0)
    sky_o.rotation_euler = (math.radians(-8.0), 0.0, 0.0)
    sc.collection.objects.link(sky_o)
    lights.append(sky_o)
    return lights


def _setup_compositor_exr_outputs(sc, tmp_dir: Path):
    """Configure Blender 5.3 compositing_node_group to write beauty, shadow, mist & ground AO 32-bit EXRs."""
    ng = bpy.data.node_groups.new("VFXPassOut", "CompositorNodeTree")
    sc.compositing_node_group = ng
    rl = ng.nodes.new("CompositorNodeRLayers")
    fo = ng.nodes.new("CompositorNodeOutputFile")
    fo.directory = str(tmp_dir)
    fo.file_name = ""
    fo.format.media_type = "IMAGE"
    fo.format.file_format = "OPEN_EXR"
    fo.format.color_mode = "RGBA"
    fo.format.color_depth = "32"
    fo.format.exr_codec = "ZIP"
    fo.file_output_items.clear()
    fo.file_output_items.new("RGBA", "beauty")
    fo.file_output_items.new("RGBA", "shadow")
    fo.file_output_items.new("FLOAT", "mist")
    ng.links.new(rl.outputs["Image"], fo.inputs["beauty"])
    ng.links.new(rl.outputs["Shadow Catcher"], fo.inputs["shadow"])
    ng.links.new(rl.outputs["Mist"], fo.inputs["mist"])
    return fo


def _make_contact_ao_material(params: dict):
    """Dedicated contact-AO ground shader so Pass 3 renders tight, dark grounding shadows right under every digit."""
    mat = bpy.data.materials.new("GroundContactAO")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emis = nt.nodes.new("ShaderNodeEmission")
    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.samples = 6
    ao.inputs["Distance"].default_value = float(params.get("contact_ao_dist_m", 0.95))
    # Steep power curve so the immediate 0-18 cm base contact under every steel foot is genuinely dark & anchored
    pw = nt.nodes.new("ShaderNodeMath")
    pw.operation = "POWER"
    pw.inputs[1].default_value = float(params.get("contact_ao_power", 2.4))
    nt.links.new(ao.outputs["AO"], pw.inputs[0])
    nt.links.new(pw.outputs["Value"], emis.inputs["Color"])
    emis.inputs["Strength"].default_value = 1.0
    nt.links.new(emis.outputs["Emission"], out.inputs["Surface"])
    return mat


def main():
    argv = sys.argv
    job_path = argv[argv.index("--") + 1]
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))

    W, H = int(job["width"]), int(job["height"])
    fps = int(job["fps"])
    params = dict(job.get("params") or {})
    passes_dir = Path(job["passes_dir"])
    for sub in ("beauty", "shadow", "contact_ao", "reflection", "mist"):
        (passes_dir / sub).mkdir(parents=True, exist_ok=True)
    tmp_comp_dir = passes_dir / "_tmp_comp"
    tmp_comp_dir.mkdir(parents=True, exist_ok=True)

    cam_solve_path = Path(str(params["camera_solve_path"])).expanduser().resolve()
    cam_solve = json.loads(cam_solve_path.read_text(encoding="utf-8"))
    poses = cam_solve["poses"]
    focal_mm_eq = float(cam_solve["focalMmEq"])
    sensor_long_mm = float(cam_solve.get("sensorLongMm", 36.0))

    if job.get("frame_list"):
        frames_to_render = [int(f) for f in job["frame_list"]]
    else:
        frames_to_render = list(range(int(job["frame_start"]), int(job["frame_end"]) + 1))

    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    _configure_cycles(
        sc,
        device_pref=str(job.get("cycles_device", "METAL")).upper(),
        samples=int(params.get("samples", 48)),
        use_motion_blur=bool(params.get("use_motion_blur", True)),
        shutter=float(params.get("motion_blur_shutter", 0.45)),
    )
    sc.render.resolution_x = W
    sc.render.resolution_y = H
    sc.render.resolution_percentage = 100
    sc.render.fps = fps
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = "OPEN_EXR"
    sc.render.image_settings.color_mode = "RGBA"
    sc.render.image_settings.color_depth = "32"
    sc.render.image_settings.exr_codec = "ZIP"

    vl = sc.view_layers[0]
    vl.use_pass_mist = True
    vl.cycles.use_pass_shadow_catcher = True
    sc.world = None
    world_refl_gate = _build_night_street_world(sc, params)
    sc.world.mist_settings.start = float(params.get("mist_start_m", 4.0))
    sc.world.mist_settings.depth = float(params.get("mist_depth_m", 32.0))
    sc.world.mist_settings.falloff = "QUADRATIC"

    cam_d = bpy.data.cameras.new("VFXCam")
    cam_d.sensor_fit = "AUTO"
    cam_d.sensor_width = sensor_long_mm
    cam_d.sensor_height = sensor_long_mm * (min(W, H) / float(max(W, H)))
    cam_d.lens = focal_mm_eq
    cam_d.clip_start = 0.05
    cam_d.clip_end = 250.0
    cam_o = bpy.data.objects.new("VFXCam", cam_d)
    sc.collection.objects.link(cam_o)
    sc.camera = cam_o

    for f_str, pinfo in poses.items():
        if not pinfo.get("active"):
            continue
        f_idx = int(f_str)
        M = Matrix(pinfo["blenderMatrixWorld"])
        loc, rot_q, _ = M.decompose()
        cam_o.location = loc
        cam_o.rotation_mode = "QUATERNION"
        cam_o.rotation_quaternion = rot_q
        cam_o.keyframe_insert(data_path="location", frame=f_idx)
        cam_o.keyframe_insert(data_path="rotation_quaternion", frame=f_idx)

    if cam_o.animation_data and cam_o.animation_data.action:
        for fc in getattr(cam_o.animation_data.action, "fcurves", []):
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR"

    mat_steel = _make_gritty_weathered_steel_material(params)
    txt_obj = _build_monumental_3d_text(sc, params, job.get("fonts_dir", ""), mat_steel)
    light_objs = _build_streetlamp_rig(sc, params)

    title_only_col = bpy.data.collections.new("TitleOnlyReceivers")
    title_only_col.objects.link(txt_obj)

    cx_m = float(params.get("center_x_m", 2.85))
    dy_m = float(params.get("distance_y_m", 15.5))

    # Ground Shadow Catcher plane (Z = 0)
    bpy.ops.mesh.primitive_plane_add(size=80.0, location=(cx_m, dy_m, 0.0))
    ground_shadow_obj = bpy.context.active_object
    ground_shadow_obj.name = "GroundShadowCatcher"
    ground_shadow_obj.is_shadow_catcher = True

    # Dedicated Ground Contact AO plane (Z = 0, used in fast 8-sample Pass 3 for razor-accurate base grounding)
    bpy.ops.mesh.primitive_plane_add(size=80.0, location=(cx_m, dy_m, 0.0))
    ground_ao_obj = bpy.context.active_object
    ground_ao_obj.name = "GroundContactAO"
    ground_ao_obj.data.materials.append(_make_contact_ao_material(params))

    # Separate Wet Road Reflection plane (Z = -0.001)
    bpy.ops.mesh.primitive_plane_add(size=80.0, location=(cx_m, dy_m, -0.001))
    ground_refl_obj = bpy.context.active_object
    ground_refl_obj.name = "GroundWetReflector"
    ground_refl_obj.data.materials.append(_make_wet_road_reflection_material(params))

    fo = _setup_compositor_exr_outputs(sc, tmp_comp_dir)
    beauty_samples = max(8, int(params.get("samples", 48)))
    refl_samples = max(8, int(params.get("reflection_samples", max(12, beauty_samples // 2))))

    for f in frames_to_render:
        pinfo = poses.get(str(f))
        if not pinfo or not pinfo.get("active"):
            continue

        # Resume safety: skip frame if all 5 EXR passes already exist and are non-empty
        pass_targets = [passes_dir / sub / f"frame_{f:04d}.exr" for sub in ("beauty", "shadow", "contact_ao", "reflection", "mist")]
        if bool(params.get("resume_skip_existing", True)) and all(p.is_file() and p.stat().st_size > 256 for p in pass_targets):
            continue

        sc.frame_set(f)
        M = Matrix(pinfo["blenderMatrixWorld"])
        loc, rot_q, _ = M.decompose()
        cam_o.location = loc
        cam_o.rotation_quaternion = rot_q

        # --- PASS 1: Beauty + Directional Shadow Catcher + Mist ---
        sc.cycles.samples = beauty_samples
        world_refl_gate.outputs[0].default_value = 0.0
        for lo in light_objs:
            lo.light_linking.receiver_collection = None
        txt_obj.visible_camera = True
        txt_obj.hide_render = False
        ground_shadow_obj.hide_render = False
        ground_ao_obj.hide_render = True
        ground_refl_obj.hide_render = True
        sc.compositing_node_group.nodes[fo.name].mute = False
        fo.file_name = f"f{f:04d}_"
        sc.render.filepath = str(tmp_comp_dir / f"main_{f:04d}.exr")
        bpy.ops.render.render(write_still=False)

        for pass_key, sub_dir in (("beauty", "beauty"), ("shadow", "shadow"), ("mist", "mist")):
            cands = [
                tmp_comp_dir / f"f{f:04d}_{pass_key}.exr",
                tmp_comp_dir / f"f{f:04d}_{pass_key}{f:04d}.exr",
            ]
            src_f = next((c for c in cands if c.is_file()), None)
            if src_f is None:
                matches = sorted(tmp_comp_dir.glob(f"f{f:04d}_{pass_key}*.exr"))
                src_f = matches[0] if matches else None
            if src_f is None:
                raise RuntimeError(f"Mangler Blender EXR pass '{pass_key}' for frame {f} i {tmp_comp_dir}")
            shutil.move(str(src_f), str(passes_dir / sub_dir / f"frame_{f:04d}.exr"))

        # --- PASS 2: Isolated Wet Road Reflection (3D Title ONLY — zero virtual lamp/sky glare) ---
        sc.cycles.samples = refl_samples
        world_refl_gate.outputs[0].default_value = 1.0
        for lo in light_objs:
            lo.light_linking.receiver_collection = title_only_col
        txt_obj.visible_camera = False
        ground_shadow_obj.hide_render = True
        ground_ao_obj.hide_render = True
        ground_refl_obj.hide_render = False
        sc.compositing_node_group.nodes[fo.name].mute = True
        sc.render.filepath = str(passes_dir / "reflection" / f"frame_{f:04d}.exr")
        bpy.ops.render.render(write_still=True)

        # --- PASS 3: Fast Ground Contact AO (4 samples x 6 AO rays + OIDN -> crisp grounding shadows) ---
        sc.cycles.samples = 4
        world_refl_gate.outputs[0].default_value = 0.0
        txt_obj.visible_camera = False
        ground_shadow_obj.hide_render = True
        ground_refl_obj.hide_render = True
        ground_ao_obj.hide_render = False
        sc.render.filepath = str(passes_dir / "contact_ao" / f"frame_{f:04d}.exr")
        bpy.ops.render.render(write_still=True)

    shutil.rmtree(tmp_comp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
