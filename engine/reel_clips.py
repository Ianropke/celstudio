"""CelStudio reusable 9:16 Beat-Synced Reel Clip Generator (consistent themes + >=0.5s handles)."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from engine.blueprints import ASPECT_DIMS, IMG_EXTS, scout_media_folder
from engine.blender_bridge import render_blender_clip
from engine.direction import (
    MASTER_DIMENSIONS,
    normalize_render_profile,
    resolve_render_target,
    resolve_shot_plan,
    validate_direction,
)
from engine.layouts import compile_shot_layers
from engine.neural_depth import estimate_depth_map
from engine.preview import render_film_mp4
from engine.studio_fabric import atomic_write_json, validate_fps
from engine.subject_planes import extract_subject_planes_batch

THEME_PRESETS: dict[str, dict[str, Any]] = {
    "miami_vice": {
        "name": "miami_vice",
        "styleMode": "classic",
        "filmGrade": {
            "preset": "miami_vice",
            "shadowTint": [0.70, 1.06, 1.26],
            "highlightTint": [1.28, 0.84, 1.18],
            "splitStrength": 0.65,
            "contrast": 1.16,
            "saturation": 1.22,
            "vignette": 0.24,
            "grain": 0.030,
            "bloom": 0.18,
        },
        "ambient": {"enabled": True, "preset": "rain", "count": 28, "opacity": 0.28, "color": [180, 235, 255]},
        "handheld": {"enabled": True, "ampPx": 3.0, "freqHz": 0.30, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.90, "shiftY": 0.22, "focusDepth": 0.58, "maxShiftPx": 24.0},
    },
    "neon_noir": {
        "name": "neon_noir",
        "styleMode": "classic",
        "filmGrade": {
            "preset": "neon_noir",
            "shadowTint": [0.74, 0.98, 1.24],
            "highlightTint": [1.20, 0.90, 1.18],
            "splitStrength": 0.60,
            "contrast": 1.18,
            "saturation": 1.16,
            "vignette": 0.28,
            "grain": 0.028,
            "bloom": 0.16,
        },
        "ambient": {"enabled": True, "preset": "dust", "count": 18, "opacity": 0.22},
        "handheld": {"enabled": True, "ampPx": 2.6, "freqHz": 0.28, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.85, "shiftY": 0.20, "focusDepth": 0.58, "maxShiftPx": 22.0},
    },
    "golden_hour": {
        "name": "golden_hour",
        "styleMode": "classic",
        "filmGrade": {
            "preset": "golden_hour",
            "shadowTint": [1.04, 0.94, 0.84],
            "highlightTint": [1.18, 1.05, 0.82],
            "splitStrength": 0.55,
            "contrast": 1.08,
            "saturation": 1.14,
            "vignette": 0.16,
            "grain": 0.022,
            "bloom": 0.12,
        },
        "ambient": {"enabled": True, "preset": "dust", "count": 20, "opacity": 0.34},
        "handheld": {"enabled": True, "ampPx": 2.4, "freqHz": 0.24, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.80, "shiftY": 0.22, "focusDepth": 0.58, "maxShiftPx": 22.0},
    },
    "moody_cinema": {
        "name": "moody_cinema",
        "styleMode": "classic",
        "filmGrade": {
            "preset": "moody_cinema",
            "shadowTint": [0.82, 0.98, 1.12],
            "highlightTint": [1.12, 1.01, 0.88],
            "splitStrength": 0.50,
            "contrast": 1.14,
            "saturation": 0.94,
            "vignette": 0.22,
            "grain": 0.026,
            "bloom": 0.06,
        },
        "ambient": None,
        "handheld": {"enabled": True, "ampPx": 2.2, "freqHz": 0.22, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.80, "shiftY": 0.20, "focusDepth": 0.60, "maxShiftPx": 20.0},
    },
    "warm_cinema": {
        "name": "warm_cinema",
        "styleMode": "classic",
        "filmGrade": {"preset": "warm_cinema", "vignette": 0.14, "grain": 0.018},
        "ambient": {"enabled": True, "preset": "dust", "count": 14, "opacity": 0.28},
        "handheld": {"enabled": True, "ampPx": 2.4, "freqHz": 0.24, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.80, "shiftY": 0.20, "focusDepth": 0.58, "maxShiftPx": 20.0},
    },
    "sunlit_comic": {
        "name": "sunlit_comic",
        "styleMode": "spiderverse",
        "filmGrade": {"preset": "sunlit_comic", "vignette": 0.12, "grain": 0.020},
        "ambient": None,
        "handheld": {"enabled": True, "ampPx": 3.0, "freqHz": 0.32, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.85, "shiftY": 0.22, "focusDepth": 0.58, "maxShiftPx": 22.0},
    },
    "nordic_noir": {
        "name": "nordic_noir",
        "styleMode": "classic",
        "filmGrade": {"preset": "nordic_noir", "vignette": 0.20, "grain": 0.024},
        "ambient": {"enabled": True, "preset": "rain", "count": 20, "opacity": 0.22},
        "handheld": {"enabled": True, "ampPx": 2.2, "freqHz": 0.22, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.78, "shiftY": 0.18, "focusDepth": 0.60, "maxShiftPx": 18.0},
    },
    "eastman_70s": {
        "name": "eastman_70s",
        "styleMode": "classic",
        "filmGrade": {
            "preset": "eastman_70s",
            "shadowTint": [0.84, 1.01, 1.05],
            "highlightTint": [1.18, 1.04, 0.80],
            "splitStrength": 0.55,
            "shadowLift": 0.060,
            "contrast": 1.09,
            "saturation": 0.82,
            "vignette": 0.22,
            "grain": 0.028,
            "bloom": 0.14,
        },
        "ambient": None,
        "handheld": {"enabled": True, "ampPx": 2.2, "freqHz": 0.20, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.65, "shiftY": 0.16, "focusDepth": 0.56, "maxShiftPx": 18.0},
        "depthDof": {"enabled": False},
    },
    "high_contrast_bw": {
        "name": "high_contrast_bw",
        "styleMode": "classic",
        "filmGrade": {"preset": "high_contrast_bw", "contrast": 1.24, "saturation": 0.0, "vignette": 0.24, "grain": 0.032},
        "ambient": None,
        "handheld": {"enabled": True, "ampPx": 2.2, "freqHz": 0.25, "rotDeg": 0.0},
        "depthParallax": {"shiftX": 0.80, "shiftY": 0.20, "focusDepth": 0.58, "maxShiftPx": 20.0},
    },
}


def _slug(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "").strip()).strip("_").lower() or "reel"


def resolve_theme_config(theme: str | dict[str, Any] | None) -> dict[str, Any]:
    """Resolve a theme preset name, free-text mood description, or explicit override dict."""
    if isinstance(theme, dict):
        base_name = str(theme.get("preset") or theme.get("name") or "neon_noir").lower()
        base = copy.deepcopy(THEME_PRESETS.get(base_name, THEME_PRESETS["neon_noir"]))
        for k, v in theme.items():
            if k == "filmGrade" and isinstance(v, dict):
                base["filmGrade"] = {**base.get("filmGrade", {}), **v}
            elif k in ("ambient", "handheld", "depthParallax") and isinstance(v, dict):
                base[k] = {**(base.get(k) or {}), **v}
            elif k in ("ambient", "handheld", "depthParallax") and v is None:
                base[k] = None
            else:
                base[k] = v
        return base

    raw = str(theme or "neon_noir").strip().lower()
    if raw in THEME_PRESETS:
        return copy.deepcopy(THEME_PRESETS[raw])

    if "miami" in raw or ("cyan" in raw and ("magenta" in raw or "pink" in raw or "neon" in raw)) or "synthwave" in raw or "80" in raw:
        chosen = "miami_vice"
    elif "neon" in raw or "noir" in raw or "night" in raw or "aften" in raw or "nat" in raw:
        chosen = "neon_noir"
    elif "70" in raw or "eastman" in raw or "16mm" in raw or "expedition" in raw or "ekspedition" in raw:
        chosen = "eastman_70s"
    elif "golden" in raw or "sunset" in raw or "solnedgang" in raw or "amber" in raw:
        chosen = "golden_hour"
    elif "comic" in raw or "spider" in raw or "tegneserie" in raw:
        chosen = "sunlit_comic"
    elif "nordic" in raw or "regn" in raw or "scandi" in raw:
        chosen = "nordic_noir"
    elif "black and white" in raw or "sort/hvid" in raw or "b&w" in raw or "monochrome" in raw:
        chosen = "high_contrast_bw"
    elif "warm" in raw or "varm" in raw or "cinema" in raw:
        chosen = "warm_cinema"
    elif "moody" in raw or "dark" in raw:
        chosen = "moody_cinema"
    else:
        chosen = "neon_noir"
    cfg = copy.deepcopy(THEME_PRESETS[chosen])
    cfg["sourceDescription"] = str(theme)
    return cfg


def _load_image_list(
    root: str,
    media_paths: list[str] | None,
    media_dir: str | None,
) -> list[str]:
    if media_paths:
        out: list[str] = []
        for raw in media_paths:
            p = raw if os.path.isabs(raw) else os.path.join(root, raw)
            if not os.path.isfile(p):
                raise FileNotFoundError(f"Media file not found: {raw}")
            out.append(os.path.abspath(p))
        return out
    if media_dir:
        abs_dir = media_dir if os.path.isabs(media_dir) else os.path.join(root, media_dir)
        scouted = scout_media_folder(abs_dir, max_items=64)
        imgs = [it["path"] for it in scouted if it["kind"] == "image" and os.path.splitext(it["path"])[1].lower() in IMG_EXTS]
        if imgs:
            return imgs
        return [it["path"] for it in scouted]
    raise ValueError("Provide either media_paths or media_dir")


def _copy_exif_upright(src_path: str, dst_path: Path) -> tuple[int, int]:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as im:
        up = ImageOps.exif_transpose(im).convert("RGB")
        up.save(dst_path, format="PNG")
        return up.size


def _motion_keyframes(
    W: int,
    H: int,
    total_dur_ms: int,
    energy_tier: str,
    idx: int,
    *,
    anchor_x: float = 0.5,
    anchor_y: float = 0.5,
    scale_start: float | None = None,
    scale_end: float | None = None,
    pan_x: float | None = None,
    pan_y: float | None = None,
) -> list[dict[str, Any]]:
    """Generate continuous linear motion keyframes across full handle-padded duration (zero frozen handles)."""
    ax = max(0.25, min(0.75, float(anchor_x)))
    ay = max(0.25, min(0.75, float(anchor_y)))
    if energy_tier == "peak":
        def_s0, def_s1 = (1.15, 1.25) if idx % 2 == 0 else (1.24, 1.15)
        def_dx = 20.0 if idx % 2 == 0 else -20.0
        def_dy = -8.0 if idx % 3 == 0 else 8.0
    elif energy_tier == "rising":
        def_s0, def_s1 = 1.15, 1.23
        def_dx = 14.0 if idx % 2 == 0 else -14.0
        def_dy = -6.0
    else:
        def_s0, def_s1 = 1.15, 1.21
        def_dx = 8.0 if idx % 2 == 0 else -8.0
        def_dy = -4.0

    s0 = max(1.15, float(scale_start)) if scale_start is not None else def_s0
    s1 = max(1.15, float(scale_end)) if scale_end is not None else def_s1
    dx = float(pan_x) if pan_x is not None else def_dx
    dy = float(pan_y) if pan_y is not None else def_dy

    # Asymmetric framing offset kept safely inside overscan margin so cover-fit never exposes borders
    min_s = min(s0, s1)
    max_off_x = max(0.0, (W * (min_s - 1.0)) * 0.42 - abs(dx) * 0.5 - 12.0)
    max_off_y = max(0.0, (H * (min_s - 1.0)) * 0.42 - abs(dy) * 0.5 - 12.0)
    off_x = max(-max_off_x, min(max_off_x, (0.5 - ax) * W * 0.35))
    off_y = max(-max_off_y, min(max_off_y, (0.5 - ay) * H * 0.35))
    cx, cy = W / 2.0 + off_x, H / 2.0 + off_y

    # Linear ease across [0, total_dur_ms] guarantees measurable motion throughout pre- and post-handles.
    return [
        {"t": 0, "x": round(cx - dx * 0.5, 2), "y": round(cy - dy * 0.5, 2), "scale": round(s0, 4), "ease": "linear"},
        {"t": int(total_dur_ms), "x": round(cx + dx * 0.5, 2), "y": round(cy + dy * 0.5, 2), "scale": round(s1, 4), "ease": "linear"},
    ]


def build_reel_clips(
    root: str,
    film_id: str,
    *,
    media_paths: list[str] | None = None,
    media_dir: str | None = None,
    beat_map_path: str | Path | None = None,
    beat_map: dict[str, Any] | None = None,
    segment_specs: list[dict[str, Any]] | None = None,
    theme: str | dict[str, Any] | None = "neon_noir",
    aspect: str = "9:16",
    fps: int = 30,
    handle_pre_ms: int = 250,
    handle_post_ms: int = 500,
    enable_neural_depth: bool = True,
    render_clips: bool = True,
    out_dir: str | Path | None = None,
    hw_accel: bool = True,
    gpu_accel: bool = True,
    workers: int | None = None,
    render_profile: str | None = None,
) -> dict[str, Any]:
    """Create consistently themed 9:16 CelStudio scenes + handle-padded MP4 clips ready for CutStudio."""
    eff_profile = normalize_render_profile(render_profile)
    is_proxy = eff_profile == "proxy"
    fps_val = validate_fps(fps, default=30)
    if aspect not in ASPECT_DIMS:
        raise ValueError(f"Unknown aspect '{aspect}' (use 9:16, 4:5, 1:1, or 16:9)")
    W, H = ASPECT_DIMS[aspect]
    eff_w, eff_h, eff_fps = resolve_render_target(aspect, fps_val, eff_profile, master_dims=(W, H))
    fid = _slug(film_id)

    pre_ms = max(0, int(handle_pre_ms))
    post_ms = max(0, int(handle_post_ms))
    if pre_ms + post_ms < 500:
        post_ms = 500 - pre_ms

    images = _load_image_list(root, media_paths, media_dir)
    if not images:
        raise ValueError("No valid images found for build_reel_clips")

    bmap: dict[str, Any] | None = beat_map
    if bmap is None and beat_map_path is not None:
        bp = Path(beat_map_path)
        if not bp.is_absolute():
            bp = Path(root) / bp
        bmap = json.loads(bp.read_text(encoding="utf-8"))

    resolved_specs: list[dict[str, Any]] = []
    beats_sec: list[float] = list((bmap or {}).get("beats_sec") or [])
    if segment_specs:
        for i, sp in enumerate(segment_specs):
            src_img = sp.get("source_image") or sp.get("imagePath") or images[i % len(images)]
            if not os.path.isabs(src_img):
                src_img = os.path.join(root, src_img)
            resolved_specs.append({
                "index": i,
                "source_image": os.path.abspath(src_img),
                "active_duration_ms": max(300, int(sp.get("active_duration_ms") or sp.get("durationMs") or 2000)),
                "energy_tier": str(sp.get("energy_tier") or "rising"),
                "beat_start_sec": float(sp.get("beat_start_sec") or 0.0),
                "beat_end_sec": float(sp.get("beat_end_sec") or 0.0),
                "anchor_x": float(sp.get("anchor_x", 0.5)),
                "anchor_y": float(sp.get("anchor_y", 0.5)),
                "scale_start": sp.get("scale_start"),
                "scale_end": sp.get("scale_end"),
                "pan_x": sp.get("pan_x"),
                "pan_y": sp.get("pan_y"),
                "enable_depth": sp.get("enable_depth"),
                "enable_depth_dof": sp.get("enable_depth_dof"),
                "focus_depth": sp.get("focus_depth"),
                "max_shift_px": sp.get("max_shift_px"),
                "fit_center": sp.get("fit_center"),
            })
    elif bmap and bmap.get("segments"):
        for i, bseg in enumerate(bmap["segments"]):
            s0 = float(bseg.get("start_sec", 0.0))
            s1 = float(bseg.get("end_sec", s0 + 2.0))
            dur_ms = max(300, int(round(max(0.3, s1 - s0) * 1000.0)))
            resolved_specs.append({
                "index": i,
                "source_image": images[i % len(images)],
                "active_duration_ms": dur_ms,
                "energy_tier": str(bseg.get("energy_tier") or "rising"),
                "beat_start_sec": round(s0, 4),
                "beat_end_sec": round(s1, 4),
            })
    else:
        cursor = 0.0
        for i, img in enumerate(images):
            dur_ms = 2400
            s0, s1 = cursor, cursor + dur_ms / 1000.0
            resolved_specs.append({
                "index": i,
                "source_image": img,
                "active_duration_ms": dur_ms,
                "energy_tier": "rising",
                "beat_start_sec": round(s0, 4),
                "beat_end_sec": round(s1, 4),
            })
            cursor = s1

    theme_cfg = resolve_theme_config(theme)
    root_p = Path(root)
    exports_dir = Path(out_dir) if out_dir else (root_p / "exports" / f"{fid}_clips")
    if not exports_dir.is_absolute():
        exports_dir = root_p / exports_dir
    if render_clips:
        exports_dir.mkdir(parents=True, exist_ok=True)

    film_clips: list[dict[str, Any]] = []
    manifest_clips: list[dict[str, Any]] = []
    scene_ids: list[str] = []
    scene_docs: list[dict[str, Any]] = []

    for spec in resolved_specs:
        idx = int(spec["index"])
        sid = f"{fid}_r{idx + 1:02d}"
        sdir = root_p / "scenes" / sid
        assets_dir = sdir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)

        img_name = "plate.png"
        plate_path = assets_dir / img_name
        _copy_exif_upright(spec["source_image"], plate_path)

        active_ms = int(spec["active_duration_ms"])
        total_ms = active_ms + pre_ms + post_ms
        tier = spec["energy_tier"]

        base_layer: dict[str, Any] = {
            "id": "reel_bg",
            "name": os.path.basename(spec["source_image"]),
            "type": "image",
            "file": img_name,
            "fit": "cover",
            "fitCenter": spec.get("fit_center") or [0.5, 0.5],
            "parallax": 1.0,
            "visible": True,
            "opacity": 1.0,
            "inMs": 0,
            "outMs": total_ms,
            "keyframes": _motion_keyframes(
                W, H, total_ms, tier, idx,
                anchor_x=float(spec.get("anchor_x", 0.5)),
                anchor_y=float(spec.get("anchor_y", 0.5)),
                scale_start=spec.get("scale_start"),
                scale_end=spec.get("scale_end"),
                pan_x=spec.get("pan_x"),
                pan_y=spec.get("pan_y"),
            ),
        }

        fx: dict[str, Any] = {
            "renderProfile": eff_profile,
            "filmGrade": copy.deepcopy(theme_cfg["filmGrade"]),
        }
        if is_proxy:
            fx["proxySkippedMl"] = True
        if theme_cfg.get("handheld"):
            hh = copy.deepcopy(theme_cfg["handheld"])
            hh["rotDeg"] = 0.0
            if tier == "peak":
                hh["ampPx"] = round(float(hh.get("ampPx", 2.5)) * 1.35, 2)
            fx["handheld"] = hh
        if theme_cfg.get("ambient"):
            fx["ambient"] = copy.deepcopy(theme_cfg["ambient"])

        use_depth_for_clip = False if is_proxy else (enable_neural_depth if spec.get("enable_depth") is None else bool(spec.get("enable_depth")))
        theme_dof_cfg = theme_cfg.get("depthDof")
        default_dof = True if theme_dof_cfg is None else bool(theme_dof_cfg.get("enabled", True))
        use_dof_for_clip = default_dof if spec.get("enable_depth_dof") is None else bool(spec.get("enable_depth_dof"))
        if use_depth_for_clip:
            d_rel = "reel_depth.png"
            d_abs = str(assets_dir / d_rel)
            try:
                estimate_depth_map(str(plate_path), d_abs, root=root)
                if os.path.exists(d_abs):
                    dp = copy.deepcopy(theme_cfg.get("depthParallax") or {"shiftX": 0.85, "shiftY": 0.22, "focusDepth": 0.58, "maxShiftPx": 22.0})
                    if idx % 2 == 1:
                        dp["shiftX"] = -abs(float(dp.get("shiftX", 0.85)))
                    if spec.get("focus_depth") is not None:
                        dp["focusDepth"] = float(spec["focus_depth"])
                    if spec.get("max_shift_px") is not None:
                        dp["maxShiftPx"] = float(spec["max_shift_px"])
                    base_layer["depthMap"] = d_rel
                    base_layer["depthParallax"] = dp
                    if use_dof_for_clip:
                        fx["depthDof"] = {"depthMap": d_rel, "focusDepth": dp.get("focusDepth", 0.58), "blurRadius": 4.5, "focusBand": 0.20}
            except Exception:
                pass

        # Beat-shifted accents inside handles when spiderverse styleMode is active
        local_beats_ms = [
            int(round((b - spec["beat_start_sec"]) * 1000.0)) + pre_ms
            for b in beats_sec
            if spec["beat_start_sec"] - 0.02 <= b <= spec["beat_end_sec"] + 0.02
        ]
        if theme_cfg.get("styleMode") == "spiderverse" and tier == "peak" and local_beats_ms:
            fx["bassPulse"] = 0.07
            fx["beatHitMs"] = local_beats_ms
            fx["cmykHitMs"] = local_beats_ms[:4]
            fx["speedLines"] = 0.30

        scene_doc: dict[str, Any] = {
            "id": sid,
            "name": f"{fid} · Clip {idx + 1:02d} ({tier})",
            "aspect": aspect,
            "width": W,
            "height": H,
            "fps": fps_val,
            "durationMs": total_ms,
            "activeDurationMs": active_ms,
            "handlePreMs": pre_ms,
            "handlePostMs": post_ms,
            "styleMode": theme_cfg.get("styleMode", "classic"),
            "locked": False,
            "fx": fx,
            "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0, "ease": "linear"}]},
            "layers": [base_layer],
            "comments": [],
            "meta": {"render_profile": eff_profile, "proxy_skipped_ml": bool(is_proxy)},
        }
        atomic_write_json(sdir / "scene.json", scene_doc)
        scene_ids.append(sid)
        scene_docs.append(scene_doc)
        film_clips.append({
            "id": f"c_{idx + 1:02d}",
            "sceneId": sid,
            "durationMs": total_ms,
            "transition": "cut",
            "transitionMs": 0,
        })

        mp4_path: str | None = None
        if render_clips:
            target_mp4 = exports_dir / f"clip_{idx + 1:02d}.mp4"
            film_stub = {
                "id": fid,
                "name": fid,
                "aspect": aspect,
                "width": W,
                "height": H,
                "fps": fps_val,
                "clips": [film_clips[-1]],
                "audio": {},
                "sfxTracks": [],
            }
            render_film_mp4(
                root,
                film_stub,
                str(target_mp4),
                scene_id=sid,
                hw_accel=hw_accel,
                gpu_accel=gpu_accel,
                workers=workers,
                strip_audio=True,
                fps=fps_val,
                render_profile=eff_profile,
            )
            mp4_path = str(target_mp4.resolve())

        manifest_clips.append({
            "clip_index": idx,
            "scene_id": sid,
            "source_image": spec["source_image"],
            "mp4_path": mp4_path,
            "fps": eff_fps,
            "width": eff_w,
            "height": eff_h,
            "render_profile": eff_profile,
            "proxy_skipped_ml": bool(is_proxy),
            "active_duration_ms": active_ms,
            "handle_pre_ms": pre_ms,
            "handle_post_ms": post_ms,
            "total_duration_ms": total_ms,
            "energy_tier": tier,
            "beat_start_sec": spec["beat_start_sec"],
            "beat_end_sec": spec["beat_end_sec"],
            "local_beats_ms": local_beats_ms,
        })

    film_doc = {
        "id": fid,
        "name": fid,
        "aspect": aspect,
        "width": W,
        "height": H,
        "fps": fps_val,
        "render_profile": eff_profile,
        "theme": theme_cfg,
        "clips": film_clips,
        "audio": {},
        "sfxTracks": [],
    }
    film_json = root_p / "films" / fid / "film.json"
    atomic_write_json(film_json, film_doc)

    manifest = {
        "manifest_version": "1.0",
        "film_id": fid,
        "aspect": aspect,
        "width": eff_w,
        "height": eff_h,
        "fps": eff_fps,
        "render_profile": eff_profile,
        "proxy_skipped_ml": bool(is_proxy),
        "theme": theme_cfg.get("name"),
        "handle_pre_ms": pre_ms,
        "handle_post_ms": post_ms,
        "clip_count": len(manifest_clips),
        "clips": manifest_clips,
    }
    manifest_path = exports_dir / "cel_clips_manifest.json"
    atomic_write_json(manifest_path, manifest)

    return {
        "ok": True,
        "filmId": fid,
        "aspect": aspect,
        "width": eff_w,
        "height": eff_h,
        "fps": eff_fps,
        "renderProfile": eff_profile,
        "render_profile": eff_profile,
        "proxySkippedMl": bool(is_proxy),
        "proxy_skipped_ml": bool(is_proxy),
        "theme": theme_cfg.get("name"),
        "handlePreMs": pre_ms,
        "handlePostMs": post_ms,
        "clipCount": len(manifest_clips),
        "sceneIds": scene_ids,
        "filmJsonPath": str(film_json),
        "manifestPath": str(manifest_path),
        "clips": manifest_clips,
    }


def build_music_video_clips(
    root: str,
    direction: dict[str, Any] | str | Path,
    *,
    beat_map_path: str | Path | None = None,
    beat_map: dict[str, Any] | None = None,
    media_paths: list[str] | None = None,
    media_dir: str | None = None,
    hero_resolved_map: dict[str, str] | None = None,
    render_clips: bool = True,
    out_dir: str | Path | None = None,
    hw_accel: bool = True,
    gpu_accel: bool = True,
    workers: int | None = None,
    render_profile: str | None = None,
) -> dict[str, Any]:
    """Compile a MusicVideoDirection (direction.json) + beat_map into multi-layer graphic shots + handle-padded MP4s."""
    dir_doc = validate_direction(direction)
    eff_profile = normalize_render_profile(render_profile or dir_doc.get("render_profile"))
    is_proxy = eff_profile == "proxy"
    fid = _slug(dir_doc["film_id"])
    aspect = dir_doc["aspect"]
    fps_val = validate_fps(dir_doc["fps"], default=30)
    W, H = MASTER_DIMENSIONS.get(aspect, ASPECT_DIMS[aspect])
    eff_w, eff_h, eff_fps = resolve_render_target(aspect, fps_val, eff_profile, master_dims=(W, H))
    pre_ms = max(0, int(dir_doc.get("handle_pre_ms", 0 if dir_doc.get("pacing_mode") == "scene_timed" else 250)))
    post_ms = max(0, int(dir_doc.get("handle_post_ms", 0 if dir_doc.get("pacing_mode") == "scene_timed" else 500)))
    if dir_doc.get("pacing_mode", "beat_synced") != "scene_timed" and (pre_ms + post_ms < 500):
        post_ms = 500 - pre_ms

    bmap: dict[str, Any] | None = beat_map
    if bmap is None and beat_map_path is not None:
        bp = Path(beat_map_path)
        if not bp.is_absolute():
            bp = Path(root) / bp
        bmap = json.loads(bp.read_text(encoding="utf-8"))
    if bmap is None:
        has_shot_durs = any(
            sh.get("duration_sec") is not None or sh.get("duration_ms") is not None
            for sh in (dir_doc.get("shots") or [])
        )
        if dir_doc.get("pacing_mode", "beat_synced") == "beat_synced" and not has_shot_durs:
            raise ValueError("build_music_video_clips kræver enten beat_map eller beat_map_path når pacing_mode='beat_synced'.")
        bmap = {}

    fallback_imgs: list[str] = []
    if media_paths or media_dir:
        fallback_imgs = _load_image_list(root, media_paths, media_dir)

    shot_plan = resolve_shot_plan(dir_doc, bmap, fallback_images=fallback_imgs)
    hero_map = dict(hero_resolved_map or {})
    if dir_doc.get("hero_transforms") and not hero_map:
        # Resolve hero images lazily via pluggable hero_transform if module is present
        try:
            from engine.hero_transform import resolve_hero_transforms
            hres = resolve_hero_transforms(dir_doc["hero_transforms"], root=root, max_transforms=dir_doc["max_hero_transforms"])
            hero_map = {item["id"]: item["outputPath"] for item in hres.get("results") or [] if item.get("outputPath")}
        except ImportError:
            pass

    root_p = Path(root)
    exports_dir = Path(out_dir) if out_dir else (root_p / "exports" / f"{fid}_clips")
    if not exports_dir.is_absolute():
        exports_dir = root_p / exports_dir
    if render_clips:
        exports_dir.mkdir(parents=True, exist_ok=True)

    # Compact beat_map snapshot embedded in scene.json for beat-aware web overlays
    compact_bmap = {
        "bpm": bmap.get("bpm"),
        "beats_sec": bmap.get("beats_sec") or [],
        "downbeats_sec": bmap.get("downbeats_sec") or [],
        "kick_hits_sec": bmap.get("kick_hits_sec") or [],
        "snare_hits_sec": bmap.get("snare_hits_sec") or [],
        "energy_curve": bmap.get("energy_curve") or [],
        "band_energy_curve": bmap.get("band_energy_curve") or [],
    }

    film_clips: list[dict[str, Any]] = []
    manifest_clips: list[dict[str, Any]] = []
    scene_ids: list[str] = []
    scene_docs: list[dict[str, Any]] = []

    # Pre-warm all unique subject_planes in two isolated neural subprocess phases (BiRefNet -> LaMa)
    # so zero ONNX sessions remain alive before Chrome CDP / Metal / FFmpeg start.
    # Skipped entirely when render_profile == "proxy".
    if not is_proxy:
        plane_imgs: list[str] = []
        for spec in shot_plan:
            if not spec.get("needs_subject_planes"):
                continue
            href = spec.get("hero_ref")
            imgs_s = ([hero_map[href]] + list(spec.get("images") or [])[1:]) if (href and href in hero_map) else list(spec.get("images") or [])
            if imgs_s:
                p0 = imgs_s[0] if os.path.isabs(imgs_s[0]) else os.path.join(root, imgs_s[0])
                if os.path.isfile(p0) and os.path.abspath(p0) not in plane_imgs:
                    plane_imgs.append(os.path.abspath(p0))
        if plane_imgs:
            extract_subject_planes_batch(plane_imgs, root=root, mode="person", quality="high", enable_depth=False)

    # Phase 0b: Headless Blender 5.3 phase for blender_3d shots & overlay_layers (exits completely before render)
    for spec in shot_plan:
        active_ms_b = int(spec["active_duration_ms"])
        total_ms_b = active_ms_b + pre_ms + post_ms
        dur_s_b = total_ms_b / 1000.0
        if str(spec.get("source_type") or "") == "blender_3d" and isinstance(spec.get("blender_3d"), dict):
            b3 = spec["blender_3d"]
            is_rgba_clip = str(b3.get("z_band") or "") in ("under_subject", "over_subject", "hud") or b3.get("template") == "cel_3d_typography"
            b_res = render_blender_clip(
                b3["template"],
                params=b3.get("params"),
                width=eff_w,
                height=eff_h,
                fps=eff_fps,
                duration_sec=dur_s_b,
                transparent_rgba=is_rgba_clip,
                beat_map=bmap,
                start_sec=float(spec.get("beat_start_sec", 0.0)),
                root=root,
                encode_video=False,
                keep_rgba_frames=True,
                max_batch_frames=int(b3.get("max_batch_frames", 60)),
                render_profile=eff_profile,
            )
            spec["_blender_resolved"] = b_res
        for ov in spec.get("overlay_layers") or []:
            if not isinstance(ov, dict):
                continue
            if str(ov.get("source_type") or "") == "blender_3d" and isinstance(ov.get("blender_3d"), dict) and not ov.get("path") and not ov.get("file"):
                b3 = ov["blender_3d"]
                t_s = float(ov.get("t_start", 0.0) or 0.0)
                t_e = float(ov["t_end"]) if ov.get("t_end") is not None else dur_s_b
                ov_dur = max(1.0 / max(1, eff_fps), t_e - t_s)
                b_res = render_blender_clip(
                    b3["template"],
                    params=b3.get("params"),
                    width=eff_w,
                    height=eff_h,
                    fps=eff_fps,
                    duration_sec=ov_dur,
                    transparent_rgba=True,
                    beat_map=bmap,
                    start_sec=float(spec.get("beat_start_sec", 0.0)) + t_s,
                    root=root,
                    encode_video=False,
                    keep_rgba_frames=True,
                    max_batch_frames=int(b3.get("max_batch_frames", 60)),
                    render_profile=eff_profile,
                )
                ov["_resolved_frames_dir"] = b_res.get("framesDir")
                ov["fps"] = eff_fps

    for spec in shot_plan:
        idx = int(spec["index"])
        sid = f"{fid}_mv{idx + 1:02d}"
        sdir = root_p / "scenes" / sid
        assets_dir = sdir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)

        # Substitute resolved hero image if hero_ref is specified
        spec_eff = copy.deepcopy(spec)
        href = spec_eff.get("hero_ref")
        if href and href in hero_map:
            spec_eff["images"] = [hero_map[href]] + list(spec_eff.get("images") or [])[1:]

        active_ms = int(spec_eff["active_duration_ms"])
        total_ms = active_ms + pre_ms + post_ms
        layers, fx = compile_shot_layers(
            spec_eff,
            W,
            H,
            total_ms,
            assets_dir=assets_dir,
            root=root,
            beat_map=bmap,
            handle_pre_ms=pre_ms,
            handle_post_ms=post_ms,
            fps=fps_val,
            render_profile=eff_profile,
        )
        if dir_doc.get("visual_glue"):
            fx["visualGlue"] = copy.deepcopy(dir_doc["visual_glue"])

        amix_cfg = dir_doc.get("audio_mix") if isinstance(dir_doc.get("audio_mix"), dict) else None
        keep_clip_amb = bool(amix_cfg.get("keep_clip_ambient", False)) if amix_cfg else False
        amb_gain_db = float(amix_cfg.get("ambient_gain_db", -8.0)) if amix_cfg else -8.0
        keep_clip_aud = bool(spec_eff.get("keep_source_audio") or keep_clip_amb)

        scene_audio_cfg: dict[str, Any] | None = None
        if keep_clip_aud and spec_eff.get("source_video"):
            raw_v = str(spec_eff["source_video"])
            abs_v = raw_v if os.path.isabs(raw_v) else os.path.join(root, raw_v)
            scene_audio_cfg = {
                "file": os.path.abspath(abs_v) if os.path.exists(abs_v) else raw_v,
                "inMs": max(0, int(round(float(spec_eff.get("trim_start_sec", 0.0) or 0.0) * 1000.0))),
                "gainDb": 0.0 if spec_eff.get("keep_source_audio") else amb_gain_db,
                "keepSourceAudio": True,
            }

        scene_doc: dict[str, Any] = {
            "id": sid,
            "name": f"{fid} · Shot {idx + 1:02d} ({spec_eff['act_id']} / {spec_eff['layout'].get('type', 'full')})",
            "aspect": aspect,
            "width": W,
            "height": H,
            "fps": fps_val,
            "durationMs": total_ms,
            "activeDurationMs": active_ms,
            "handlePreMs": pre_ms,
            "handlePostMs": post_ms,
            "beatStartMs": round(float(spec_eff["beat_start_sec"]) * 1000.0, 2),
            "beatContextMap": compact_bmap,
            "styleMode": "classic",
            "locked": False,
            "fx": fx,
            "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0, "ease": "linear"}]},
            "layers": layers,
            "comments": [],
            "meta": {"render_profile": eff_profile, "proxy_skipped_ml": bool(is_proxy)},
        }
        if scene_audio_cfg is not None:
            scene_doc["audio"] = scene_audio_cfg
        atomic_write_json(sdir / "scene.json", scene_doc)
        scene_ids.append(sid)
        scene_docs.append(scene_doc)
        film_clip_entry: dict[str, Any] = {
            "id": f"c_{idx + 1:02d}",
            "sceneId": sid,
            "durationMs": total_ms,
            "transition": "cut",
            "transitionMs": 0,
        }
        if scene_audio_cfg is not None:
            film_clip_entry["sceneAudioFile"] = scene_audio_cfg["file"]
            film_clip_entry["sceneAudioOffsetMs"] = scene_audio_cfg["inMs"]
            film_clip_entry["sceneAudioGainDb"] = scene_audio_cfg["gainDb"]
            film_clip_entry["keepSourceAudio"] = True
        film_clips.append(film_clip_entry)

        mp4_path: str | None = None
        if render_clips:
            target_mp4 = exports_dir / f"clip_{idx + 1:02d}.mp4"
            film_stub = {
                "id": fid,
                "name": fid,
                "aspect": aspect,
                "width": W,
                "height": H,
                "fps": fps_val,
                "clips": [film_clips[-1]],
                "audio": {},
                "sfxTracks": [],
            }
            render_film_mp4(
                root,
                film_stub,
                str(target_mp4),
                scene_id=sid,
                hw_accel=hw_accel,
                gpu_accel=gpu_accel,
                workers=workers,
                strip_audio=not keep_clip_aud,
                fps=fps_val,
                render_profile=eff_profile,
            )
            mp4_path = str(target_mp4.resolve())

        manifest_clips.append({
            "clip_index": idx,
            "scene_id": sid,
            "act_id": spec_eff["act_id"],
            "layout_type": spec_eff["layout"].get("type", "full"),
            "source_type": spec_eff.get("source_type", "photo"),
            "source_image": (spec_eff.get("images") or [None])[0],
            "source_video": spec_eff.get("source_video"),
            "trim_start_sec": spec_eff.get("trim_start_sec", 0.0),
            "trim_end_sec": spec_eff.get("trim_end_sec"),
            "keep_source_audio": bool(spec_eff.get("keep_source_audio", False)),
            "mp4_path": mp4_path,
            "fps": eff_fps,
            "width": eff_w,
            "height": eff_h,
            "render_profile": eff_profile,
            "proxy_skipped_ml": bool(is_proxy),
            "active_duration_ms": active_ms,
            "handle_pre_ms": pre_ms,
            "handle_post_ms": post_ms,
            "total_duration_ms": total_ms,
            "energy_tier": spec_eff["energy_tier"],
            "beat_start_sec": spec_eff["beat_start_sec"],
            "beat_end_sec": spec_eff["beat_end_sec"],
            "cut_fx": spec_eff.get("cut_fx") or {},
        })

    dir_out = root_p / "films" / fid / "direction.json"
    atomic_write_json(dir_out, dir_doc)
    film_doc = {
        "id": fid,
        "name": dir_doc.get("title") or fid,
        "aspect": aspect,
        "width": W,
        "height": H,
        "fps": fps_val,
        "render_profile": eff_profile,
        "pacing_mode": dir_doc.get("pacing_mode", "beat_synced"),
        "directionPath": str(dir_out),
        "clips": film_clips,
        "audio": {},
        "sfxTracks": [],
    }
    if isinstance(dir_doc.get("audio_mix"), dict):
        film_doc["audio_mix"] = copy.deepcopy(dir_doc["audio_mix"])
    film_json = root_p / "films" / fid / "film.json"
    atomic_write_json(film_json, film_doc)

    manifest = {
        "manifest_version": "1.0",
        "manifest_schema_revision": "1.1",
        "film_id": fid,
        "aspect": aspect,
        "width": eff_w,
        "height": eff_h,
        "fps": eff_fps,
        "render_profile": eff_profile,
        "pacing_mode": dir_doc.get("pacing_mode", "beat_synced"),
        "proxy_skipped_ml": bool(is_proxy),
        "direction_path": str(dir_out),
        "handle_pre_ms": pre_ms,
        "handle_post_ms": post_ms,
        "clip_count": len(manifest_clips),
        "clips": manifest_clips,
    }
    manifest_path = exports_dir / "cel_clips_manifest.json"
    atomic_write_json(manifest_path, manifest)

    return {
        "ok": True,
        "filmId": fid,
        "aspect": aspect,
        "width": eff_w,
        "height": eff_h,
        "fps": eff_fps,
        "renderProfile": eff_profile,
        "render_profile": eff_profile,
        "pacingMode": dir_doc.get("pacing_mode", "beat_synced"),
        "pacing_mode": dir_doc.get("pacing_mode", "beat_synced"),
        "proxySkippedMl": bool(is_proxy),
        "proxy_skipped_ml": bool(is_proxy),
        "clipCount": len(manifest_clips),
        "sceneIds": scene_ids,
        "scenes": scene_docs,
        "directionPath": str(dir_out),
        "filmJsonPath": str(film_json),
        "manifestPath": str(manifest_path),
        "clips": manifest_clips,
    }
