"""Shared MusicVideoDirection contract (direction.json v1.0) & BeatContext evaluator.

Pure Python stdlib (zero third-party dependencies). Mirrored byte-identically across
CelStudio (engine/direction.py) and CutStudio (cutstudio/direction.py).
"""

from __future__ import annotations

import bisect
import copy
import json
from pathlib import Path
from typing import Any, Literal

DIRECTION_VERSION = "1.0"
DIRECTION_VERSION_V2 = "2.0"
SUPPORTED_DIRECTION_VERSIONS = {"1.0", "1.1", "2.0"}
SUPPORTED_RENDER_PROFILES = {"proxy", "master"}
SUPPORTED_PACING_MODES = {"beat_synced", "scene_timed"}
PROXY_FPS = 15
PROXY_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (540, 960),
    "16:9": (960, 540),
    "4:5": (540, 676),
    "1:1": (540, 540),
}
MASTER_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
}
SUPPORTED_TARGET_LAYERS = {"all", "fg_only", "inpainted_bg_only"}
SUPPORTED_LYRIC_MODES = {"kinetic_line", "word_pop", "karaoke_fill"}

SUPPORTED_ASPECTS = {"9:16", "4:5", "1:1", "16:9"}

SUPPORTED_LAYOUT_TYPES = {
    "full",
    "framed_4x3",
    "split_2h",
    "split_2v",
    "split_3",
    "grid_2x2",
    "collage_zine",
    "filmstrip",
    "pip_stack",
    "cutout_world",
    "interlude_card",
}

SUPPORTED_MATERIAL_OPS = {
    "photo",
    "pencil_sketch",
    "xerox",
    "halftone_mono",
    "duotone_accent",
    "vhs_pal",
    "film_16mm",
    "fisheye",
    "cutout_sticker",
    "graphic_backdrop",
    "watercolor",
    "spiderverse",
    "silhouette",
    "digital_glitch",
    "pixel_sort",
    "hsv_color_key",
    "thermal_flir",
    "night_vision_ir",
}

SUPPORTED_SHAPE_MASKS = {
    "iris_circle",
    "diagonal_wipe",
    "keyhole",
    "blinds_bars",
    "custom_svg_mask",
}

SUPPORTED_TRIGGER_EVENTS = {"beat", "downbeat", "kick", "snare", "accent", "onset", "drop"}

SUPPORTED_TRIGGER_FX = {
    "scale_pop",
    "rgb_shift",
    "invert_flash",
    "shake",
    "material_swap",
    "material_toggle",
    "pip_push",
    "bg_color_cycle",
    "speed_lines",
    "interlude_flash",
    "digital_glitch",
    "mask_pulse",
    "mask_toggle",
}

SUPPORTED_ECHO_BLEND_MODES = {"alpha", "screen", "lighten"}

SUPPORTED_Z_BANDS = {"under_subject", "over_subject", "hud"}
SUPPORTED_BLENDER_TEMPLATES = {"cel_3d_typography", "style_atome_stage", "splat_camera_pass"}
SUPPORTED_BLENDER_Z_BANDS = {"under_subject", "over_subject", "hud", "full_clip"}

SUPPORTED_HERO_PROVIDERS = {"auto", "local", "flow", "gemini"}

SUPPORTED_SOURCE_TYPES = {"photo", "video", "blender_3d"}
SUPPORTED_OVERLAY_SOURCE_TYPES = {
    "blender_3d",
    "prores_4444",
    "png_sequence",
    "grease_pencil",
    "rgba_cutout",
}
SUPPORTED_OVERLAY_EASINGS = {"linear", "ease_out", "easeOut", "ease_in_out", "easeInOut"}
SUPPORTED_OVERLAY_BLEND_MODES = {"normal", "screen", "multiply", "overlay", "lighten"}
SUPPORTED_VISUAL_GLUE_GRADES = {"none", "film_warm", "cool_slate", "mono_soft"}
IG26_X_MIN, IG26_X_MAX = 0.056, 0.880
IG26_Y_MIN, IG26_Y_MAX = 0.148, 0.781


def normalize_render_profile(val: Any) -> Literal["proxy", "master"]:
    """Normalize optional render_profile ('proxy' | 'master', default 'master')."""
    if val is None:
        return "master"
    s = str(val).strip().lower()
    if not s:
        return "master"
    if s not in SUPPORTED_RENDER_PROFILES:
        raise ValueError(f"Ukendt render_profile '{val}' (brug 'proxy' eller 'master').")
    return s  # type: ignore[return-value]


def resolve_render_target(
    aspect: str,
    master_fps: int | float,
    render_profile: Any = None,
    *,
    master_dims: tuple[int, int] | None = None,
) -> tuple[int, int, int]:
    """Return effective (width, height, fps) for the requested render_profile without mutating authoring schema."""
    prof = normalize_render_profile(render_profile)
    asp = str(aspect or "9:16").strip()
    if prof == "proxy":
        pw, ph = PROXY_DIMENSIONS.get(asp, (540, 960))
        return pw, ph, PROXY_FPS
    if master_dims is not None:
        mw, mh = int(master_dims[0]), int(master_dims[1])
    else:
        mw, mh = MASTER_DIMENSIONS.get(asp, (1080, 1920))
    return mw, mh, max(1, int(round(float(master_fps or 30))))


def _ensure_list_of_dicts(val: Any, field_name: str, errors: list[str]) -> list[dict[str, Any]]:
    if val is None:
        return []
    if not isinstance(val, list):
        errors.append(f"'{field_name}' skal være en liste.")
        return []
    out: list[dict[str, Any]] = []
    for i, item in enumerate(val):
        if not isinstance(item, dict):
            errors.append(f"'{field_name}[{i}]' skal være et objekt.")
        else:
            out.append(item)
    return out


def _validate_material_stack(stack: Any, ctx_label: str, errors: list[str]) -> list[dict[str, Any]]:
    items = _ensure_list_of_dicts(stack, ctx_label, errors)
    out: list[dict[str, Any]] = []
    for i, op_cfg in enumerate(items):
        op = str(op_cfg.get("op") or "").strip().lower()
        if not op:
            errors.append(f"{ctx_label}[{i}] mangler feltet 'op'.")
        elif op not in SUPPORTED_MATERIAL_OPS:
            errors.append(f"{ctx_label}[{i}] har ukendt materiale-op '{op}'.")
        else:
            norm = copy.deepcopy(op_cfg)
            norm["op"] = op
            tl = norm.get("target_layer")
            if tl is not None:
                tl_s = str(tl).strip().lower()
                if tl_s not in SUPPORTED_TARGET_LAYERS:
                    errors.append(
                        f"{ctx_label}[{i}].target_layer ukendt: '{tl_s}' (brug en af {sorted(SUPPORTED_TARGET_LAYERS)})."
                    )
                else:
                    norm["target_layer"] = tl_s
            out.append(norm)
    return out


def _validate_triggers(triggers: Any, ctx_label: str, errors: list[str]) -> list[dict[str, Any]]:
    items = _ensure_list_of_dicts(triggers, ctx_label, errors)
    out: list[dict[str, Any]] = []
    for i, trig in enumerate(items):
        ev = str(trig.get("on") or "beat").strip().lower()
        fx = str(trig.get("fx") or "").strip().lower()
        if ev not in SUPPORTED_TRIGGER_EVENTS:
            errors.append(f"{ctx_label}[{i}] har ukendt trigger-event '{ev}'.")
        if fx not in SUPPORTED_TRIGGER_FX:
            errors.append(f"{ctx_label}[{i}] har ukendt trigger-fx '{fx}'.")
        norm = copy.deepcopy(trig)
        norm["on"] = ev
        norm["fx"] = fx
        if "alt_materials" in norm and norm["alt_materials"] is not None:
            norm["alt_materials"] = _validate_material_stack(norm["alt_materials"], f"{ctx_label}[{i}].alt_materials", errors)
        out.append(norm)
    return out


def _validate_shape_mask(mask_cfg: Any, ctx_label: str, errors: list[str]) -> dict[str, Any] | None:
    if mask_cfg is None:
        return None
    if not isinstance(mask_cfg, dict):
        errors.append(f"{ctx_label} skal være et objekt.")
        return None
    norm = copy.deepcopy(mask_cfg)
    mtype = str(norm.get("type") or norm.get("shape") or "iris_circle").strip().lower()
    if mtype not in SUPPORTED_SHAPE_MASKS:
        errors.append(f"{ctx_label}.type ukendt: '{mtype}' (brug en af {sorted(SUPPORTED_SHAPE_MASKS)}).")
    norm["type"] = mtype
    return norm


def _validate_frame_echo(echo_cfg: Any, ctx_label: str, errors: list[str]) -> dict[str, Any] | None:
    if echo_cfg is None:
        return None
    if not isinstance(echo_cfg, dict):
        errors.append(f"{ctx_label} skal være et objekt.")
        return None
    norm = copy.deepcopy(echo_cfg)
    frames = int(norm.get("frames", 4))
    if frames < 2 or frames > 6:
        errors.append(f"{ctx_label}.frames ({frames}) skal ligge i 2..6 (8 GB RAM-grænse).")
    decay = float(norm.get("decay", 0.65))
    if decay <= 0.0 or decay >= 1.0:
        errors.append(f"{ctx_label}.decay ({decay}) skal ligge i (0, 1).")
    bm = str(norm.get("blend_mode", norm.get("blendMode", "screen"))).strip().lower()
    if bm not in SUPPORTED_ECHO_BLEND_MODES:
        errors.append(f"{ctx_label}.blend_mode ukendt: '{bm}'.")
    norm["frames"] = frames
    norm["decay"] = decay
    norm["blend_mode"] = bm
    return norm


def _validate_blender_3d(cfg: Any, ctx_label: str, errors: list[str]) -> dict[str, Any] | None:
    if cfg is None:
        return None
    if not isinstance(cfg, dict):
        errors.append(f"{ctx_label} skal være et objekt.")
        return None
    norm = copy.deepcopy(cfg)
    tpl = str(norm.get("template") or "").strip()
    if not tpl:
        errors.append(f"{ctx_label}.template er påkrævet.")
    elif tpl not in SUPPORTED_BLENDER_TEMPLATES and not tpl.endswith(".py"):
        errors.append(
            f"{ctx_label}.template ukendt: '{tpl}' (brug en af {sorted(SUPPORTED_BLENDER_TEMPLATES)} eller en .py-sti)."
        )
    zb = str(norm.get("z_band") or ("under_subject" if tpl == "cel_3d_typography" else "full_clip")).strip().lower()
    if zb not in SUPPORTED_BLENDER_Z_BANDS:
        errors.append(f"{ctx_label}.z_band ukendt: '{zb}'.")
    mbf = int(norm.get("max_batch_frames", 60))
    if mbf < 1 or mbf > 60:
        errors.append(f"{ctx_label}.max_batch_frames ({mbf}) skal ligge i 1..60 (8 GB M1 RAM-grænse).")
    norm["template"] = tpl
    norm["z_band"] = zb
    norm["max_batch_frames"] = mbf
    if norm.get("params") is not None and not isinstance(norm["params"], dict):
        errors.append(f"{ctx_label}.params skal være et objekt.")
    return norm


def _validate_lyrics_cfg(lyrics_cfg: Any, errors: list[str]) -> dict[str, Any] | None:
    if lyrics_cfg is None:
        return None
    if not isinstance(lyrics_cfg, dict):
        errors.append("'lyrics' skal være et objekt.")
        return None
    norm = copy.deepcopy(lyrics_cfg)
    mode = str(norm.get("mode") or "kinetic_line").strip().lower()
    if mode not in SUPPORTED_LYRIC_MODES:
        errors.append(f"lyrics.mode ukendt: '{mode}' (brug en af {sorted(SUPPORTED_LYRIC_MODES)}).")
    zb = str(norm.get("z_band") or "over_subject").strip().lower()
    if zb not in SUPPORTED_Z_BANDS:
        errors.append(f"lyrics.z_band ukendt: '{zb}'.")
    rs = int(norm.get("render_scale", 2))
    if rs not in (1, 2):
        errors.append(f"lyrics.render_scale ({rs}) skal være 1 eller 2.")
    norm["mode"] = mode
    norm["z_band"] = zb
    norm["render_scale"] = rs
    return norm


def _validate_visual_glue(vg_cfg: Any, errors: list[str]) -> dict[str, Any] | None:
    if vg_cfg is None:
        return None
    if not isinstance(vg_cfg, dict):
        errors.append("'visual_glue' skal være et objekt.")
        return None
    norm = copy.deepcopy(vg_cfg)
    if norm.get("target_fps") is not None:
        tfps = float(norm["target_fps"])
        if tfps <= 0.0 or tfps > 30.0:
            errors.append(f"visual_glue.target_fps ({tfps}) skal ligge i (0, 30].")
        norm["target_fps"] = tfps
    grain = float(norm.get("grain_amount", 0.0) or 0.0)
    if grain < 0.0 or grain > 1.0:
        errors.append(f"visual_glue.grain_amount ({grain}) skal ligge i [0.0, 1.0].")
    norm["grain_amount"] = grain
    grade = str(norm.get("grade_preset") or "none").strip().lower()
    if grade not in SUPPORTED_VISUAL_GLUE_GRADES:
        errors.append(
            f"visual_glue.grade_preset ukendt: '{grade}' (brug en af {sorted(SUPPORTED_VISUAL_GLUE_GRADES)})."
        )
    norm["grade_preset"] = grade
    return norm


def _validate_audio_mix(cfg: Any, errors: list[str]) -> dict[str, Any] | None:
    if cfg is None:
        return None
    if not isinstance(cfg, dict):
        errors.append("'audio_mix' skal være et objekt.")
        return None
    norm = copy.deepcopy(cfg)

    mt = norm.get("music_track")
    if mt is not None:
        if not isinstance(mt, dict):
            errors.append("audio_mix.music_track skal være et objekt.")
        else:
            m_norm = copy.deepcopy(mt)
            if not str(m_norm.get("path") or "").strip():
                errors.append("audio_mix.music_track.path er påkrævet.")
            m_norm["volume_db"] = float(m_norm.get("volume_db", -6.0) if m_norm.get("volume_db") is not None else -6.0)
            m_norm["fade_in_sec"] = max(0.0, float(m_norm.get("fade_in_sec", 0.5) if m_norm.get("fade_in_sec") is not None else 0.5))
            m_norm["fade_out_sec"] = max(0.0, float(m_norm.get("fade_out_sec", 1.0) if m_norm.get("fade_out_sec") is not None else 1.0))
            in_s = float(m_norm.get("in_sec", 0.0) if m_norm.get("in_sec") is not None else 0.0)
            if in_s < 0.0:
                errors.append(f"audio_mix.music_track.in_sec ({in_s}) skal være >= 0.0.")
            m_norm["in_sec"] = in_s
            norm["music_track"] = m_norm

    vo = norm.get("voiceover_track")
    if vo is not None:
        if not isinstance(vo, dict):
            errors.append("audio_mix.voiceover_track skal være et objekt.")
        else:
            v_norm = copy.deepcopy(vo)
            if not str(v_norm.get("path") or "").strip():
                errors.append("audio_mix.voiceover_track.path er påkrævet.")
            v_norm["volume_db"] = float(v_norm.get("volume_db", 0.0) if v_norm.get("volume_db") is not None else 0.0)
            st_s = float(v_norm.get("start_sec", 0.0) if v_norm.get("start_sec") is not None else 0.0)
            if st_s < 0.0:
                errors.append(f"audio_mix.voiceover_track.start_sec ({st_s}) skal være >= 0.0.")
            v_norm["start_sec"] = st_s
            v_norm["fade_in_sec"] = max(0.0, float(v_norm.get("fade_in_sec", 0.05) if v_norm.get("fade_in_sec") is not None else 0.05))
            v_norm["fade_out_sec"] = max(0.0, float(v_norm.get("fade_out_sec", 0.1) if v_norm.get("fade_out_sec") is not None else 0.1))
            norm["voiceover_track"] = v_norm

    norm["keep_clip_ambient"] = bool(norm.get("keep_clip_ambient", False))
    norm["ambient_gain_db"] = float(norm.get("ambient_gain_db", -8.0) if norm.get("ambient_gain_db") is not None else -8.0)

    duck = norm.get("ducking")
    if duck is None:
        norm["ducking"] = {
            "enabled": True,
            "threshold_db": -28.0,
            "reduction_db": -12.0,
            "attack_ms": 80,
            "release_ms": 450,
        }
    elif not isinstance(duck, dict):
        errors.append("audio_mix.ducking skal være et objekt.")
    else:
        d_norm = copy.deepcopy(duck)
        d_norm["enabled"] = bool(d_norm.get("enabled", True))
        thr = float(d_norm.get("threshold_db", -28.0) if d_norm.get("threshold_db") is not None else -28.0)
        if thr < -60.0 or thr > 0.0:
            errors.append(f"audio_mix.ducking.threshold_db ({thr}) skal ligge i [-60.0, 0.0].")
        red = float(d_norm.get("reduction_db", -12.0) if d_norm.get("reduction_db") is not None else -12.0)
        if red > 0.0:
            errors.append(f"audio_mix.ducking.reduction_db ({red}) skal være <= 0.0.")
        att = float(d_norm.get("attack_ms", 80) if d_norm.get("attack_ms") is not None else 80)
        rel = float(d_norm.get("release_ms", 450) if d_norm.get("release_ms") is not None else 450)
        if att <= 0.0:
            errors.append(f"audio_mix.ducking.attack_ms ({att}) skal være > 0.")
        if rel <= 0.0:
            errors.append(f"audio_mix.ducking.release_ms ({rel}) skal være > 0.")
        d_norm["threshold_db"] = thr
        d_norm["reduction_db"] = red
        d_norm["attack_ms"] = att
        d_norm["release_ms"] = rel
        norm["ducking"] = d_norm
    return norm


def _validate_overlay_transform(tr: Any, ctx_label: str, errors: list[str]) -> dict[str, Any] | None:
    if tr is None:
        return None
    if not isinstance(tr, dict):
        errors.append(f"{ctx_label} skal være et objekt.")
        return None
    norm = copy.deepcopy(tr)
    if norm.get("scale") is not None:
        sc = float(norm["scale"])
        if sc <= 0.0:
            errors.append(f"{ctx_label}.scale ({sc}) skal være > 0.0.")
        norm["scale"] = sc
    if norm.get("opacity") is not None:
        op = float(norm["opacity"])
        if op < 0.0 or op > 1.0:
            errors.append(f"{ctx_label}.opacity ({op}) skal ligge i [0.0, 1.0].")
        norm["opacity"] = op
    for k in ("x", "y", "rotation_deg"):
        if norm.get(k) is not None:
            norm[k] = float(norm[k])
    return norm


def _infer_overlay_source_type(ov: dict[str, Any]) -> str:
    if ov.get("blender_3d") is not None:
        return "blender_3d"
    raw_p = str(ov.get("path") or ov.get("file") or "").strip().lower()
    if raw_p.endswith(".mov"):
        return "prores_4444"
    if raw_p.endswith((".png", ".webp", ".jpg", ".jpeg")) and "%" not in raw_p:
        return "rgba_cutout"
    if raw_p:
        return "png_sequence"
    return "rgba_cutout"


def _validate_overlay_layers(layers: Any, ctx_label: str, errors: list[str]) -> list[dict[str, Any]]:
    items = _ensure_list_of_dicts(layers, ctx_label, errors)
    out: list[dict[str, Any]] = []
    for i, ov in enumerate(items):
        norm = copy.deepcopy(ov)
        sub_lbl = f"{ctx_label}[{i}]"
        raw_st = norm.get("source_type")
        if raw_st is not None and str(raw_st).strip():
            st = str(raw_st).strip().lower()
            if st not in SUPPORTED_OVERLAY_SOURCE_TYPES:
                errors.append(
                    f"{sub_lbl}.source_type ukendt: '{st}' (brug en af {sorted(SUPPORTED_OVERLAY_SOURCE_TYPES)})."
                )
        else:
            st = _infer_overlay_source_type(norm)
        norm["source_type"] = st

        has_ref = bool(norm.get("blender_3d") is not None or norm.get("template") or norm.get("path") or norm.get("file"))
        if not has_ref:
            errors.append(f"{sub_lbl} mangler en kilde ('blender_3d', 'template', 'path' eller 'file').")
        if norm.get("blender_3d") is not None:
            norm["blender_3d"] = _validate_blender_3d(norm["blender_3d"], f"{sub_lbl}.blender_3d", errors)

        zb = str(norm.get("z_band") or "over_subject").strip().lower()
        if zb not in SUPPORTED_Z_BANDS:
            errors.append(f"{sub_lbl}.z_band ukendt: '{zb}' (brug en af {sorted(SUPPORTED_Z_BANDS)}).")
        norm["z_band"] = zb

        bm = str(norm.get("blend_mode") or "normal").strip().lower()
        if bm not in SUPPORTED_OVERLAY_BLEND_MODES:
            errors.append(
                f"{sub_lbl}.blend_mode ukendt: '{bm}' (brug en af {sorted(SUPPORTED_OVERLAY_BLEND_MODES)})."
            )
        norm["blend_mode"] = bm

        ease_raw = str(norm.get("easing") or norm.get("ease") or "linear").strip()
        if ease_raw not in SUPPORTED_OVERLAY_EASINGS:
            errors.append(
                f"{sub_lbl}.easing ukendt: '{ease_raw}' (brug en af {sorted(SUPPORTED_OVERLAY_EASINGS)})."
            )
        norm["easing"] = ease_raw
        norm["full_canvas"] = bool(norm.get("full_canvas", False))

        if norm.get("t_start") is not None:
            ts = float(norm["t_start"])
            if ts < 0.0:
                errors.append(f"{sub_lbl}.t_start ({ts}) skal være >= 0.0.")
            norm["t_start"] = ts
        if norm.get("t_end") is not None:
            te = float(norm["t_end"])
            ts_cmp = float(norm.get("t_start") or 0.0)
            if te < ts_cmp:
                errors.append(f"{sub_lbl}.t_end ({te}) skal være >= t_start ({ts_cmp}).")
            norm["t_end"] = te

        if norm.get("transform_start") is not None:
            norm["transform_start"] = _validate_overlay_transform(
                norm["transform_start"], f"{sub_lbl}.transform_start", errors
            )
        if norm.get("transform_end") is not None:
            norm["transform_end"] = _validate_overlay_transform(
                norm["transform_end"], f"{sub_lbl}.transform_end", errors
            )
        if norm.get("keyframes") is not None:
            kfs_out: list[dict[str, Any]] = []
            for ki, kf in enumerate(_ensure_list_of_dicts(norm["keyframes"], f"{sub_lbl}.keyframes", errors)):
                nkf = _validate_overlay_transform(kf, f"{sub_lbl}.keyframes[{ki}]", errors)
                if nkf is not None:
                    if nkf.get("ease") is not None:
                        ke = str(nkf["ease"]).strip()
                        if ke not in SUPPORTED_OVERLAY_EASINGS:
                            errors.append(f"{sub_lbl}.keyframes[{ki}].ease ukendt: '{ke}'.")
                        nkf["ease"] = ke
                    kfs_out.append(nkf)
            norm["keyframes"] = kfs_out

        out.append(norm)
    return out


def check_overlay_layers_universal_ig_2026(direction: dict[str, Any]) -> list[str]:
    """Validate 9:16 non-full-canvas overlay_layers bounds against universal_ig_2026."""
    if str(direction.get("aspect") or "9:16") != "9:16":
        return []
    errors: list[str] = []
    shot_items: list[tuple[str, dict[str, Any]]] = []
    if isinstance(direction.get("events"), dict):
        for eid, ev in direction["events"].items():
            if isinstance(ev, dict):
                shot_items.append((f"events.{eid}", ev))
    elif isinstance(direction.get("shots"), list):
        for i, sh in enumerate(direction["shots"]):
            if isinstance(sh, dict):
                shot_items.append((f"shots[{i}]", sh))

    def _chk_xy(container: Any, ctx: str) -> None:
        if not isinstance(container, dict):
            return
        xv = container.get("x") if container.get("x") is not None else (container.get("x_ratio") if container.get("x_ratio") is not None else container.get("xRatio"))
        yv = container.get("y") if container.get("y") is not None else (container.get("y_ratio") if container.get("y_ratio") is not None else container.get("yRatio"))
        if xv is not None:
            x = float(xv)
            if x < IG26_X_MIN - 0.004 or x > IG26_X_MAX + 0.004:
                errors.append(f"{ctx}.x={x:.3f} uden for universal_ig_2026 [{IG26_X_MIN}, {IG26_X_MAX}].")
        if yv is not None:
            y = float(yv)
            if y < IG26_Y_MIN - 0.004 or y > IG26_Y_MAX + 0.004:
                errors.append(f"{ctx}.y={y:.3f} uden for universal_ig_2026 [{IG26_Y_MIN}, {IG26_Y_MAX}].")

    for lbl, sh in shot_items:
        for oi, ov in enumerate(sh.get("overlay_layers") or []):
            if not isinstance(ov, dict) or bool(ov.get("full_canvas", False)):
                continue
            _chk_xy(ov.get("transform_start"), f"{lbl}.overlay_layers[{oi}].transform_start")
            _chk_xy(ov.get("transform_end"), f"{lbl}.overlay_layers[{oi}].transform_end")
            for ki, kf in enumerate(ov.get("keyframes") or []):
                _chk_xy(kf, f"{lbl}.overlay_layers[{oi}].keyframes[{ki}]")
            if isinstance(ov.get("blender_3d"), dict):
                _chk_xy(ov["blender_3d"].get("params"), f"{lbl}.overlay_layers[{oi}].blender_3d.params")
    return errors


def upgrade_direction_to_v2(direction: dict[str, Any]) -> dict[str, Any]:
    """Convert a v1.0/v1.1 array-based direction dict to v2.0 EASE (events map + event_order)."""
    doc = copy.deepcopy(direction)
    if isinstance(doc.get("events"), dict) and isinstance(doc.get("event_order"), list):
        doc["direction_version"] = DIRECTION_VERSION_V2
        return doc
    events: dict[str, dict[str, Any]] = {}
    event_order: list[str] = []
    for i, sh in enumerate(doc.get("shots") or []):
        if not isinstance(sh, dict):
            continue
        eid = str(sh.get("id") or f"s{i + 1:02d}").strip()
        while eid in events:
            eid = f"{eid}_{i + 1}"
        ev = copy.deepcopy(sh)
        ev["id"] = eid
        events[eid] = ev
        event_order.append(eid)
    doc["direction_version"] = DIRECTION_VERSION_V2
    doc["events"] = events
    doc["event_order"] = event_order
    doc.pop("shots", None)
    return doc


def downgrade_direction_to_v1_shots(direction: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract ordered shot dicts from either v2.0 EASE (events + event_order) or v1.0/v1.1 shots."""
    if isinstance(direction.get("events"), dict) and isinstance(direction.get("event_order"), list):
        evs = direction["events"]
        out: list[dict[str, Any]] = []
        for eid in direction["event_order"]:
            if eid in evs and isinstance(evs[eid], dict):
                item = copy.deepcopy(evs[eid])
                item.setdefault("id", eid)
                out.append(item)
        return out
    return [copy.deepcopy(s) for s in (direction.get("shots") or []) if isinstance(s, dict)]


def _unescape_ptr_token(tok: str) -> str:
    return tok.replace("~1", "/").replace("~0", "~")


def _parse_json_pointer(ptr: str) -> list[str]:
    if ptr == "":
        return []
    if not ptr.startswith("/"):
        raise ValueError(f"Ugyldig RFC 6901 JSON Pointer (skal starte med '/'): {ptr!r}")
    return [_unescape_ptr_token(t) for t in ptr.split("/")[1:]]


def _resolve_parent(doc: Any, tokens: list[str]) -> tuple[Any, str]:
    cur = doc
    for tok in tokens[:-1]:
        if isinstance(cur, dict):
            if tok not in cur:
                raise KeyError(f"JSON Pointer-sti findes ikke: nøgle '{tok}' mangler.")
            cur = cur[tok]
        elif isinstance(cur, list):
            idx = int(tok)
            cur = cur[idx]
        else:
            raise TypeError(f"Kan ikke traversere gennem {type(cur).__name__} ved '{tok}'.")
    return cur, tokens[-1]


def _ptr_get(doc: Any, ptr: str) -> Any:
    cur = doc
    for tok in _parse_json_pointer(ptr):
        if isinstance(cur, dict):
            cur = cur[tok]
        elif isinstance(cur, list):
            cur = cur[int(tok)]
        else:
            raise TypeError(f"Kan ikke læse '{tok}' i {type(cur).__name__}.")
    return cur


def _ptr_add(doc: Any, ptr: str, val: Any) -> Any:
    tokens = _parse_json_pointer(ptr)
    if not tokens:
        return copy.deepcopy(val)
    parent, key = _resolve_parent(doc, tokens)
    if isinstance(parent, dict):
        parent[key] = copy.deepcopy(val)
    elif isinstance(parent, list):
        if key == "-":
            parent.append(copy.deepcopy(val))
        else:
            idx = int(key)
            if idx < 0 or idx > len(parent):
                raise IndexError(f"Liste-indeks ude af område ved add: {idx}")
            parent.insert(idx, copy.deepcopy(val))
    else:
        raise TypeError(f"Kan ikke udføre 'add' på {type(parent).__name__}.")
    return doc


def _ptr_remove(doc: Any, ptr: str) -> tuple[Any, Any]:
    tokens = _parse_json_pointer(ptr)
    if not tokens:
        raise ValueError("Kan ikke fjerne hele rod-dokumentet.")
    parent, key = _resolve_parent(doc, tokens)
    if isinstance(parent, dict):
        if key not in parent:
            raise KeyError(f"Nøgle '{key}' findes ikke ved remove ({ptr}).")
        old = parent.pop(key)
    elif isinstance(parent, list):
        idx = int(key)
        old = parent.pop(idx)
    else:
        raise TypeError(f"Kan ikke udføre 'remove' på {type(parent).__name__}.")
    return doc, old


def _ptr_replace(doc: Any, ptr: str, val: Any) -> Any:
    tokens = _parse_json_pointer(ptr)
    if not tokens:
        return copy.deepcopy(val)
    parent, key = _resolve_parent(doc, tokens)
    if isinstance(parent, dict):
        if key not in parent:
            raise KeyError(f"Nøgle '{key}' findes ikke ved replace ({ptr}).")
        parent[key] = copy.deepcopy(val)
    elif isinstance(parent, list):
        idx = int(key)
        parent[idx] = copy.deepcopy(val)
    else:
        raise TypeError(f"Kan ikke udføre 'replace' på {type(parent).__name__}.")
    return doc


def apply_direction_patch(
    direction_or_path: dict[str, Any] | str | Path,
    patch_ops: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    validate: bool = True,
) -> dict[str, Any]:
    """Apply an RFC 6902 JSON Patch sequence to a direction.json document (v1.0 or v2.0 EASE).

    Supports: add, remove, replace, move, copy, test. Validates the resulting document via
    `validate_direction` when `validate=True`. Never mutates the input dict or file on dry_run=True.
    """
    src_path: Path | None = None
    if isinstance(direction_or_path, (str, Path)):
        src_path = Path(direction_or_path)
        if not src_path.exists():
            raise FileNotFoundError(f"direction.json ikke fundet: {src_path}")
        doc = json.loads(src_path.read_text(encoding="utf-8"))
    elif isinstance(direction_or_path, dict):
        doc = copy.deepcopy(direction_or_path)
    else:
        raise TypeError("direction_or_path skal være dict eller filsti.")

    if not isinstance(patch_ops, list):
        raise TypeError("patch_ops skal være en liste af RFC 6902 operationer.")

    summary: list[str] = []
    for i, op_obj in enumerate(patch_ops):
        if not isinstance(op_obj, dict):
            raise ValueError(f"Patch[{i}] skal være et objekt.")
        op = str(op_obj.get("op") or "").strip().lower()
        path = str(op_obj.get("path") or "")
        if op == "add":
            if "value" not in op_obj:
                raise ValueError(f"Patch[{i}] 'add' mangler 'value'.")
            doc = _ptr_add(doc, path, op_obj["value"])
        elif op == "remove":
            doc, _ = _ptr_remove(doc, path)
        elif op == "replace":
            if "value" not in op_obj:
                raise ValueError(f"Patch[{i}] 'replace' mangler 'value'.")
            doc = _ptr_replace(doc, path, op_obj["value"])
        elif op == "move":
            frm = str(op_obj.get("from") or "")
            doc, moved = _ptr_remove(doc, frm)
            doc = _ptr_add(doc, path, moved)
        elif op == "copy":
            frm = str(op_obj.get("from") or "")
            copied = copy.deepcopy(_ptr_get(doc, frm))
            doc = _ptr_add(doc, path, copied)
        elif op == "test":
            if "value" not in op_obj:
                raise ValueError(f"Patch[{i}] 'test' mangler 'value'.")
            actual = _ptr_get(doc, path)
            if actual != op_obj["value"]:
                raise ValueError(f"Patch[{i}] 'test' fejlede på '{path}': forventede {op_obj['value']!r}, fik {actual!r}.")
        else:
            raise ValueError(f"Patch[{i}] har ukendt RFC 6902 op '{op}'.")
        summary.append(f"{op} {path}")

    validated = validate_direction(doc) if validate else doc
    if not dry_run and src_path is not None:
        tmp = src_path.with_name(f"{src_path.name}.patch.tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(src_path)

    return {
        "ok": True,
        "dryRun": bool(dry_run),
        "appliedOps": len(patch_ops),
        "diffSummary": summary,
        "rawDocument": doc,
        "direction": validated,
    }


def validate_direction(direction_or_path: dict[str, Any] | str | Path) -> dict[str, Any]:
    """Load, normalize, and validate a MusicVideoDirection (direction.json v1.0 / v1.1 / v2.0 EASE) document."""
    if isinstance(direction_or_path, (str, Path)):
        p = Path(direction_or_path)
        if not p.exists():
            raise FileNotFoundError(f"direction.json ikke fundet: {p}")
        raw = json.loads(p.read_text(encoding="utf-8"))
    elif isinstance(direction_or_path, dict):
        raw = copy.deepcopy(direction_or_path)
    else:
        raise TypeError("direction skal være en dict eller filsti.")

    errors: list[str] = []
    version = str(raw.get("direction_version") or DIRECTION_VERSION)
    if version not in SUPPORTED_DIRECTION_VERSIONS:
        errors.append(
            f"Ikke-understøttet direction_version '{version}' (understøtter {sorted(SUPPORTED_DIRECTION_VERSIONS)})."
        )

    aspect = str(raw.get("aspect") or "9:16")
    if aspect not in SUPPORTED_ASPECTS:
        errors.append(f"Ukendt aspect '{aspect}' (brug en af {sorted(SUPPORTED_ASPECTS)}).")

    fps = int(raw.get("fps") or 30)
    if fps not in (24, 25, 30):
        errors.append(f"Ugyldig fps={fps} (brug 24, 25 eller 30).")

    try:
        render_profile = normalize_render_profile(raw.get("render_profile"))
    except ValueError as exc:
        errors.append(str(exc))
        render_profile = "master"

    pacing_mode = str(raw.get("pacing_mode") or "beat_synced").strip().lower()
    if pacing_mode not in SUPPORTED_PACING_MODES:
        errors.append(
            f"Ukendt pacing_mode '{pacing_mode}' (brug en af {sorted(SUPPORTED_PACING_MODES)})."
        )

    max_hero = int(raw.get("max_hero_transforms", 6))
    if max_hero < 0 or max_hero > 32:
        errors.append("max_hero_transforms skal ligge i intervallet 0..32.")

    hero_transforms: list[dict[str, Any]] = []
    seen_hero_ids: set[str] = set()
    for i, h in enumerate(_ensure_list_of_dicts(raw.get("hero_transforms"), "hero_transforms", errors)):
        hid = str(h.get("id") or f"hero_{i + 1:02d}").strip()
        if hid in seen_hero_ids:
            errors.append(f"Duplikeret hero_transforms id '{hid}'.")
        seen_hero_ids.add(hid)
        prov = str(h.get("provider") or "auto").strip().lower()
        if prov not in SUPPORTED_HERO_PROVIDERS:
            errors.append(f"hero_transforms[{i}] har ukendt provider '{prov}'.")
        if not h.get("source_image"):
            errors.append(f"hero_transforms[{i}] mangler 'source_image'.")
        norm_h = copy.deepcopy(h)
        norm_h["id"] = hid
        norm_h["provider"] = prov
        norm_h.setdefault("preserve_subject", True)
        norm_h.setdefault("fallback", "local")
        hero_transforms.append(norm_h)

    if len(hero_transforms) > max_hero:
        errors.append(
            f"hero_transforms ({len(hero_transforms)}) overstiger max_hero_transforms ({max_hero})."
        )

    acts: list[dict[str, Any]] = []
    act_ids: set[str] = set()
    for i, act in enumerate(_ensure_list_of_dicts(raw.get("acts"), "acts", errors)):
        aid = str(act.get("id") or f"act_{i + 1:02d}").strip()
        if aid in act_ids:
            errors.append(f"Duplikeret act id '{aid}'.")
        act_ids.add(aid)
        norm_a = copy.deepcopy(act)
        norm_a["id"] = aid
        if isinstance(norm_a.get("layout_defaults"), dict):
            lt = str(norm_a["layout_defaults"].get("type") or "full").strip().lower()
            if lt not in SUPPORTED_LAYOUT_TYPES:
                errors.append(f"acts[{i}].layout_defaults.type ukendt: '{lt}'.")
            norm_a["layout_defaults"]["type"] = lt
        for mkey in ("fg_materials", "bg_materials", "global_materials"):
            if norm_a.get(mkey) is not None:
                norm_a[mkey] = _validate_material_stack(norm_a[mkey], f"acts[{i}].{mkey}", errors)
        if norm_a.get("beat_triggers") is not None:
            norm_a["beat_triggers"] = _validate_triggers(norm_a["beat_triggers"], f"acts[{i}].beat_triggers", errors)
        if norm_a.get("stepped_fps") is not None:
            sf = float(norm_a["stepped_fps"])
            if sf <= 0 or sf > fps:
                errors.append(f"acts[{i}].stepped_fps ({sf}) skal være i (0, {fps}].")
        if norm_a.get("shape_mask") is not None:
            norm_a["shape_mask"] = _validate_shape_mask(norm_a["shape_mask"], f"acts[{i}].shape_mask", errors)
        if norm_a.get("frame_echo") is not None:
            norm_a["frame_echo"] = _validate_frame_echo(norm_a["frame_echo"], f"acts[{i}].frame_echo", errors)
        if norm_a.get("blender_3d") is not None:
            norm_a["blender_3d"] = _validate_blender_3d(norm_a["blender_3d"], f"acts[{i}].blender_3d", errors)
        acts.append(norm_a)

    is_ease_v2 = (version == DIRECTION_VERSION_V2) or (
        isinstance(raw.get("events"), dict) and raw.get("event_order") is not None
    )
    raw_shots_list: list[dict[str, Any]]
    events_out: dict[str, dict[str, Any]] | None = None
    event_order_out: list[str] | None = None

    if is_ease_v2:
        raw_events = raw.get("events")
        raw_order = raw.get("event_order")
        if not isinstance(raw_events, dict):
            errors.append("direction v2.0 EASE kræver 'events' som et objekt ({event_id: shot}).")
            raw_events = {}
        if raw_order is None:
            raw_order = list(raw_events.keys())
        if not isinstance(raw_order, list):
            errors.append("direction v2.0 EASE kræver 'event_order' som en liste af event-ID'er.")
            raw_order = []
        seen_eids: set[str] = set()
        raw_shots_list = []
        event_order_out = []
        for oi, eid in enumerate(raw_order):
            eid_s = str(eid).strip()
            if not eid_s:
                errors.append(f"event_order[{oi}] er tom.")
                continue
            if eid_s in seen_eids:
                errors.append(f"Duplikeret event_id '{eid_s}' i event_order.")
                continue
            if eid_s not in raw_events or not isinstance(raw_events[eid_s], dict):
                errors.append(f"event_order[{oi}] refererer til ukendt event '{eid_s}' i events.")
                continue
            seen_eids.add(eid_s)
            event_order_out.append(eid_s)
            sh_copy = copy.deepcopy(raw_events[eid_s])
            sh_copy["id"] = eid_s
            raw_shots_list.append(sh_copy)
        events_out = {}
    else:
        raw_shots_list = _ensure_list_of_dicts(raw.get("shots"), "shots", errors)

    shots: list[dict[str, Any]] = []
    for i, sh in enumerate(raw_shots_list):
        norm_s = copy.deepcopy(sh)
        if norm_s.get("act_id") and act_ids and str(norm_s["act_id"]) not in act_ids:
            errors.append(f"shots[{i}] refererer til ukendt act_id '{norm_s['act_id']}'.")
        if norm_s.get("hero_ref") and str(norm_s["hero_ref"]) not in seen_hero_ids:
            errors.append(f"shots[{i}] refererer til ukendt hero_ref '{norm_s['hero_ref']}'.")
        if isinstance(norm_s.get("layout"), dict):
            lt = str(norm_s["layout"].get("type") or "full").strip().lower()
            if lt not in SUPPORTED_LAYOUT_TYPES:
                errors.append(f"shots[{i}].layout.type ukendt: '{lt}'.")
            norm_s["layout"]["type"] = lt
        for mkey in ("fg_materials", "bg_materials", "global_materials"):
            if norm_s.get(mkey) is not None:
                norm_s[mkey] = _validate_material_stack(norm_s[mkey], f"shots[{i}].{mkey}", errors)
        if norm_s.get("beat_triggers") is not None:
            norm_s["beat_triggers"] = _validate_triggers(norm_s["beat_triggers"], f"shots[{i}].beat_triggers", errors)
        for ti, tcfg in enumerate(_ensure_list_of_dicts(norm_s.get("typography"), f"shots[{i}].typography", errors)):
            zb = str(tcfg.get("z_band") or "over_subject").strip().lower()
            if zb not in SUPPORTED_Z_BANDS:
                errors.append(f"shots[{i}].typography[{ti}].z_band ukendt: '{zb}'.")
            tcfg["z_band"] = zb
        if norm_s.get("stepped_fps") is not None:
            sf = float(norm_s["stepped_fps"])
            if sf <= 0 or sf > fps:
                errors.append(f"shots[{i}].stepped_fps ({sf}) skal være i (0, {fps}].")
        if norm_s.get("shape_mask") is not None:
            norm_s["shape_mask"] = _validate_shape_mask(norm_s["shape_mask"], f"shots[{i}].shape_mask", errors)
        if norm_s.get("frame_echo") is not None:
            norm_s["frame_echo"] = _validate_frame_echo(norm_s["frame_echo"], f"shots[{i}].frame_echo", errors)
        if norm_s.get("blender_3d") is not None:
            norm_s["blender_3d"] = _validate_blender_3d(norm_s["blender_3d"], f"shots[{i}].blender_3d", errors)

        raw_st = norm_s.get("source_type")
        if raw_st is not None and str(raw_st).strip():
            st = str(raw_st).strip().lower()
            if st not in SUPPORTED_SOURCE_TYPES:
                errors.append(
                    f"shots[{i}].source_type ukendt: '{st}' (brug en af {sorted(SUPPORTED_SOURCE_TYPES)})."
                )
        elif norm_s.get("source_video") or norm_s.get("video_path"):
            st = "video"
        elif (
            norm_s.get("blender_3d") is not None
            and not norm_s.get("images")
            and not norm_s.get("source_image")
            and str((norm_s.get("blender_3d") or {}).get("z_band") or "").strip().lower() == "full_clip"
        ):
            st = "blender_3d"
        else:
            st = "photo"
        norm_s["source_type"] = st
        if norm_s.get("video_path") and not norm_s.get("source_video"):
            norm_s["source_video"] = norm_s["video_path"]
        ts_sec = float(norm_s.get("trim_start_sec", 0.0) or 0.0)
        if ts_sec < 0.0:
            errors.append(f"shots[{i}].trim_start_sec ({ts_sec}) skal være >= 0.0.")
        norm_s["trim_start_sec"] = ts_sec
        if norm_s.get("trim_end_sec") is not None:
            te_sec = float(norm_s["trim_end_sec"])
            if te_sec <= ts_sec:
                errors.append(f"shots[{i}].trim_end_sec ({te_sec}) skal være > trim_start_sec ({ts_sec}).")
            norm_s["trim_end_sec"] = te_sec
        norm_s["keep_source_audio"] = bool(norm_s.get("keep_source_audio", False))
        if norm_s.get("duration_sec") is not None and float(norm_s["duration_sec"]) <= 0.0:
            errors.append(f"shots[{i}].duration_sec skal være > 0.")
        if norm_s.get("duration_ms") is not None and int(norm_s["duration_ms"]) <= 0:
            errors.append(f"shots[{i}].duration_ms skal være > 0.")
        if norm_s.get("overlay_layers") is not None:
            norm_s["overlay_layers"] = _validate_overlay_layers(
                norm_s["overlay_layers"], f"shots[{i}].overlay_layers", errors
            )

        shots.append(norm_s)
        if events_out is not None and norm_s.get("id"):
            events_out[str(norm_s["id"])] = norm_s

    lyrics_norm = _validate_lyrics_cfg(raw.get("lyrics"), errors)
    visual_glue_norm = _validate_visual_glue(raw.get("visual_glue"), errors)
    audio_mix_norm = _validate_audio_mix(raw.get("audio_mix"), errors)

    if errors:
        raise ValueError("Ugyldig MusicVideoDirection:\n - " + "\n - ".join(errors))

    out_doc: dict[str, Any] = {
        "direction_version": version,
        "film_id": str(raw.get("film_id") or "music_video").strip(),
        "title": str(raw.get("title") or "").strip(),
        "aspect": aspect,
        "fps": fps,
        "render_profile": render_profile,
        "pacing_mode": pacing_mode,
        "handle_pre_ms": max(0, int(raw.get("handle_pre_ms", 250))),
        "handle_post_ms": max(0, int(raw.get("handle_post_ms", 500))),
        "max_hero_transforms": max_hero,
        "hero_transforms": hero_transforms,
        "acts": acts,
        "shots": shots,
        "global_overlays": _ensure_list_of_dicts(raw.get("global_overlays"), "global_overlays", []),
    }
    if events_out is not None and event_order_out is not None:
        out_doc["events"] = events_out
        out_doc["event_order"] = event_order_out
    if lyrics_norm is not None:
        out_doc["lyrics"] = lyrics_norm
    if visual_glue_norm is not None:
        out_doc["visual_glue"] = visual_glue_norm
    if audio_mix_norm is not None:
        out_doc["audio_mix"] = audio_mix_norm
    return out_doc


def _match_act_for_segment(
    acts: list[dict[str, Any]],
    seg_idx: int,
    section_idx: int,
    section_label: str,
    energy_tier: str,
) -> dict[str, Any] | None:
    for act in acts:
        sr = act.get("segment_range")
        if isinstance(sr, (list, tuple)) and len(sr) == 2:
            if int(sr[0]) <= seg_idx <= int(sr[1]):
                return act
        sec_r = act.get("section_range")
        if isinstance(sec_r, (list, tuple)) and len(sec_r) == 2:
            if int(sec_r[0]) <= section_idx <= int(sec_r[1]):
                return act
        lbls = act.get("section_labels")
        if isinstance(lbls, list) and section_label in lbls:
            return act
        tiers = act.get("energy_tiers")
        if isinstance(tiers, list) and energy_tier in tiers:
            return act
    return acts[0] if acts else None


def resolve_shot_plan(
    direction: dict[str, Any],
    beat_map: dict[str, Any] | None = None,
    fallback_images: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Merge beat_map.segments (optional under scene_timed/explicit durations) + acts defaults + shot overrides."""
    d = validate_direction(direction)
    acts = d["acts"]
    acts_by_id = {a["id"]: a for a in acts}
    shots_by_idx = {
        int(sh["segment_index"]): sh
        for sh in d["shots"]
        if sh.get("segment_index") is not None
    }
    bmap = beat_map if isinstance(beat_map, dict) else {}
    sections = list(bmap.get("sections") or [])
    bsegs = list(bmap.get("segments") or [])
    imgs = list(fallback_images or [])

    if not bsegs:
        has_explicit_durs = any(
            sh.get("duration_sec") is not None or sh.get("duration_ms") is not None
            for sh in d["shots"]
        )
        if d.get("pacing_mode", "beat_synced") == "beat_synced" and not has_explicit_durs:
            raise ValueError(
                "resolve_shot_plan kræver beat_map med segments når pacing_mode='beat_synced' "
                "og ingen shots angiver duration_sec/duration_ms."
            )
        cursor_s = 0.0
        n_shots = max(1, len(d["shots"]))
        synthesized: list[dict[str, Any]] = []
        for si in range(n_shots):
            sh = d["shots"][si] if si < len(d["shots"]) else {}
            if sh.get("duration_sec") is not None:
                dur_s = max(0.3, float(sh["duration_sec"]))
            elif sh.get("duration_ms") is not None:
                dur_s = max(0.3, float(sh["duration_ms"]) / 1000.0)
            elif sh.get("trim_end_sec") is not None:
                dur_s = max(0.3, float(sh["trim_end_sec"]) - float(sh.get("trim_start_sec", 0.0) or 0.0))
            else:
                dur_s = 3.0
            synthesized.append({
                "start_sec": round(cursor_s, 4),
                "end_sec": round(cursor_s + dur_s, 4),
                "energy_tier": str(sh.get("energy_tier") or "rising"),
                "section_label": str(sh.get("section_label") or sh.get("act_id") or "scene"),
            })
            cursor_s += dur_s
        bsegs = synthesized

    def _section_index_at(t_sec: float) -> int:
        for si, sec in enumerate(sections):
            if float(sec.get("start_sec", 0.0)) - 0.05 <= t_sec < float(sec.get("end_sec", 0.0)):
                return si
        return max(0, len(sections) - 1)

    resolved: list[dict[str, Any]] = []
    for idx, bseg in enumerate(bsegs):
        s0 = float(bseg.get("start_sec", 0.0))
        s1 = float(bseg.get("end_sec", s0 + 2.0))
        dur_ms = max(300, int(round(max(0.3, s1 - s0) * 1000.0)))
        tier = str(bseg.get("energy_tier") or "rising")
        sec_lbl = str(bseg.get("section_label") or "buildup")
        sec_idx = _section_index_at(s0)

        explicit = shots_by_idx.get(idx) or (d["shots"][idx] if idx < len(d["shots"]) and d["shots"][idx].get("segment_index") is None else {})
        if d.get("pacing_mode") == "scene_timed":
            if explicit.get("duration_sec") is not None:
                dur_ms = max(300, int(round(float(explicit["duration_sec"]) * 1000.0)))
                s1 = s0 + dur_ms / 1000.0
            elif explicit.get("duration_ms") is not None:
                dur_ms = max(300, int(round(float(explicit["duration_ms"]))))
                s1 = s0 + dur_ms / 1000.0
            elif explicit.get("trim_end_sec") is not None and not bmap.get("segments"):
                dur_ms = max(300, int(round(max(0.3, float(explicit["trim_end_sec"]) - float(explicit.get("trim_start_sec", 0.0) or 0.0)) * 1000.0)))
                s1 = s0 + dur_ms / 1000.0
        act = (
            acts_by_id.get(str(explicit["act_id"]))
            if explicit.get("act_id")
            else _match_act_for_segment(acts, idx, sec_idx, sec_lbl, tier)
        ) or {}

        layout = copy.deepcopy(act.get("layout_defaults") or {"type": "full"})
        if isinstance(explicit.get("layout"), dict):
            layout.update(copy.deepcopy(explicit["layout"]))

        fg_mats = copy.deepcopy(explicit.get("fg_materials") if explicit.get("fg_materials") is not None else (act.get("fg_materials") or []))
        bg_mats = copy.deepcopy(explicit.get("bg_materials") if explicit.get("bg_materials") is not None else (act.get("bg_materials") or []))
        glob_mats = copy.deepcopy(explicit.get("global_materials") if explicit.get("global_materials") is not None else (act.get("global_materials") or []))
        triggers = copy.deepcopy(explicit.get("beat_triggers") if explicit.get("beat_triggers") is not None else (act.get("beat_triggers") or []))
        typography = copy.deepcopy(explicit.get("typography") if explicit.get("typography") is not None else (act.get("typography_defaults") or []))

        cut_fx = copy.deepcopy(act.get("cut_fx_defaults") or {})
        if isinstance(explicit.get("cut_fx"), dict):
            cut_fx.update(copy.deepcopy(explicit["cut_fx"]))

        shot_imgs = list(explicit.get("images") or [])
        if not shot_imgs and explicit.get("source_image"):
            shot_imgs = [str(explicit["source_image"])]
        b3d_cfg = explicit.get("blender_3d") if explicit.get("blender_3d") is not None else act.get("blender_3d")
        b3d_zb = str(b3d_cfg.get("z_band") or "").strip().lower() if isinstance(b3d_cfg, dict) else ""
        src_type = str(
            explicit.get("source_type")
            or (
                "video"
                if (explicit.get("source_video") or explicit.get("video_path"))
                else ("blender_3d" if isinstance(b3d_cfg, dict) and b3d_zb == "full_clip" and not shot_imgs else "photo")
            )
        ).strip().lower()
        src_video = explicit.get("source_video") or explicit.get("video_path")
        if not shot_imgs and src_type == "photo" and imgs:
            shot_imgs = [imgs[idx % len(imgs)]]

        stepped_fps = explicit.get("stepped_fps") if explicit.get("stepped_fps") is not None else act.get("stepped_fps")
        film_grade = copy.deepcopy(explicit.get("film_grade") if explicit.get("film_grade") is not None else act.get("film_grade"))
        material_morph = copy.deepcopy(explicit.get("material_morph") if explicit.get("material_morph") is not None else act.get("material_morph"))
        shape_mask = copy.deepcopy(explicit.get("shape_mask") if explicit.get("shape_mask") is not None else act.get("shape_mask"))
        frame_echo = copy.deepcopy(explicit.get("frame_echo") if explicit.get("frame_echo") is not None else act.get("frame_echo"))
        blender_3d = copy.deepcopy(explicit.get("blender_3d") if explicit.get("blender_3d") is not None else act.get("blender_3d"))
        overlay_layers = copy.deepcopy(explicit.get("overlay_layers") or [])

        resolved.append({
            "index": idx,
            "act_id": act.get("id") or "default",
            "section_index": sec_idx,
            "section_label": sec_lbl,
            "energy_tier": tier,
            "beat_start_sec": round(s0, 4),
            "beat_end_sec": round(s1, 4),
            "active_duration_ms": dur_ms,
            "duration_sec": float(explicit["duration_sec"]) if explicit.get("duration_sec") is not None else round(dur_ms / 1000.0, 4),
            "duration_ms": int(explicit["duration_ms"]) if explicit.get("duration_ms") is not None else int(dur_ms),
            "source_type": src_type,
            "source_video": src_video,
            "trim_start_sec": float(explicit.get("trim_start_sec", 0.0) or 0.0),
            "trim_end_sec": float(explicit["trim_end_sec"]) if explicit.get("trim_end_sec") is not None else None,
            "keep_source_audio": bool(explicit.get("keep_source_audio", False)),
            "images": shot_imgs,
            "hero_ref": explicit.get("hero_ref"),
            "layout": layout,
            "stepped_fps": stepped_fps,
            "fg_materials": fg_mats,
            "bg_materials": bg_mats,
            "global_materials": glob_mats,
            "material_morph": material_morph,
            "shape_mask": shape_mask,
            "frame_echo": frame_echo,
            "blender_3d": blender_3d,
            "overlay_layers": overlay_layers,
            "film_grade": film_grade,
            "beat_triggers": triggers,
            "typography": typography,
            "web_overlays": copy.deepcopy(explicit.get("web_overlays") or []),
            "motion": copy.deepcopy(explicit.get("motion") or act.get("motion_defaults") or {}),
            "cut_fx": cut_fx,
            "interlude": copy.deepcopy(explicit.get("interlude")),
            "enable_depth": explicit.get("enable_depth") if explicit.get("enable_depth") is not None else act.get("enable_depth"),
            "needs_subject_planes": bool(
                src_type == "photo"
                and (
                    fg_mats
                    or bg_mats
                    or any(str(m.get("target_layer") or "all") in ("fg_only", "inpainted_bg_only") for m in glob_mats)
                    or layout.get("breakout")
                    or layout.get("type") == "cutout_world"
                    or (isinstance(blender_3d, dict) and str(blender_3d.get("z_band") or "") == "under_subject")
                    or any(str(ov.get("z_band") or "") == "under_subject" for ov in overlay_layers)
                    or any(str(t.get("z_band") or "") == "under_subject" for t in typography)
                    or any(str(tr.get("target") or "") in ("fg", "bg") for tr in triggers)
                )
            ),
        })

    return resolved


def _since_last_ms(events_sec: list[float], t_sec: float) -> float | None:
    if not events_sec:
        return None
    pos = bisect.bisect_right(events_sec, t_sec + 1e-6) - 1
    if pos < 0:
        return None
    return round(max(0.0, (t_sec - float(events_sec[pos])) * 1000.0), 2)


def evaluate_beat_context(beat_map: dict[str, Any] | None, t_sec: float, hit_window_ms: float = 65.0) -> dict[str, Any]:
    """Evaluate deterministic beat, kick, snare, phase & 3-band energy context at `t_sec`."""
    t = max(0.0, float(t_sec))
    if not isinstance(beat_map, dict):
        return {
            "bpm": 120.0,
            "beatIndex": -1,
            "beatPhase": 0.0,
            "sinceLastBeatMs": None,
            "sinceLastKickMs": None,
            "sinceLastSnareMs": None,
            "isBeatHit": False,
            "isKickHit": False,
            "isSnareHit": False,
            "energy": 0.5,
            "bands": {"low": 0.5, "mid": 0.5, "high": 0.5},
        }

    bpm = float(beat_map.get("bpm") or 120.0)
    beat_period = 60.0 / max(30.0, bpm)
    beats = [float(x) for x in (beat_map.get("beats_sec") or [])]
    kicks = [float(x) for x in (beat_map.get("kick_hits_sec") or [])]
    snares = [float(x) for x in (beat_map.get("snare_hits_sec") or [])]

    beat_idx = bisect.bisect_right(beats, t + 1e-6) - 1 if beats else -1
    if beat_idx >= 0 and beats:
        b0 = beats[beat_idx]
        b1 = beats[beat_idx + 1] if beat_idx + 1 < len(beats) else (b0 + beat_period)
        span = max(0.05, b1 - b0)
        beat_phase = max(0.0, min(1.0, (t - b0) / span))
        since_beat_ms: float | None = round(max(0.0, (t - b0) * 1000.0), 2)
    else:
        beat_phase = (t % beat_period) / beat_period
        since_beat_ms = None

    since_kick_ms = _since_last_ms(kicks, t)
    since_snare_ms = _since_last_ms(snares, t)

    # Energy lookup
    energy = 0.5
    ec = beat_map.get("energy_curve") or []
    if ec:
        ec_times = [float(c.get("time_sec", 0.0)) for c in ec]
        epos = max(0, bisect.bisect_right(ec_times, t + 1e-6) - 1)
        energy = float(ec[epos].get("energy", 0.5))

    bands = {"low": energy, "mid": energy, "high": energy}
    bc = beat_map.get("band_energy_curve") or []
    if bc:
        bc_times = [float(c.get("time_sec", 0.0)) for c in bc]
        bpos = max(0, bisect.bisect_right(bc_times, t + 1e-6) - 1)
        bands = {
            "low": round(float(bc[bpos].get("low", energy)), 3),
            "mid": round(float(bc[bpos].get("mid", energy)), 3),
            "high": round(float(bc[bpos].get("high", energy)), 3),
        }

    return {
        "bpm": round(bpm, 2),
        "beatIndex": int(beat_idx),
        "beatPhase": round(float(beat_phase), 4),
        "sinceLastBeatMs": since_beat_ms,
        "sinceLastKickMs": since_kick_ms,
        "sinceLastSnareMs": since_snare_ms,
        "isBeatHit": (since_beat_ms is not None and since_beat_ms <= hit_window_ms),
        "isKickHit": (since_kick_ms is not None and since_kick_ms <= hit_window_ms),
        "isSnareHit": (since_snare_ms is not None and since_snare_ms <= hit_window_ms),
        "energy": round(float(energy), 3),
        "bands": bands,
    }
