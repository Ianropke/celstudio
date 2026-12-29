"""CelStudio Universal MotionAnchor & Live-Action Occlusion Engine (motion_anchor/1.0).

Unifies:
- 2D point & 2-point planar NCC tracking (engine.mixed_media)
- Apple Vision person/foreground matte (with NumPy saliency fallback)
- CoreML Depth Anything V2 (with monocular gradient fallback)
- Local lighting/black-level match + optical light-wrap
- Foreground occlusion re-compositing so titles, hand-drawn strokes, stickers & 3D layers
  stick to tracked subjects and glide naturally behind live-action foregrounds.

All heavy ML calls execute under studio_fabric.heavy_compute_guard (8 GB M1 safe).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from engine.depth_matte import _fallback_saliency_mask, ensure_vision_binary
from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.mixed_media import match_layer_lighting, track_video_planar, track_video_point
from engine.neural_depth import estimate_depth_map
from engine.studio_fabric import (
    MOTION_ANCHOR_OCCLUSION_MODES,
    MOTION_ANCHOR_SCHEMA_VERSION,
    MOTION_ANCHOR_TRACK_MODES,
    MotionAnchorStore,
    heavy_compute_guard,
    interpolate_motion_anchor_pose,
    sha256_file,
    slugify_id,
)


def _probe_video_info(video_path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,duration:format=duration",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise StudioToolError("INVALID_MEDIA", f"Kunne ikke læse video-metadata: {video_path}")
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    if not streams:
        raise StudioToolError("INVALID_MEDIA", f"Ingen videostream i: {video_path}")
    st = streams[0]
    fmt = data.get("format") or {}
    rfr = str(st.get("r_frame_rate") or "25/1")
    if "/" in rfr:
        n_s, d_s = rfr.split("/", 1)
        fps = float(n_s) / max(1.0, float(d_s))
    else:
        fps = float(rfr)
    dur = float(st.get("duration") or fmt.get("duration") or 0.0)
    return {
        "width": int(st.get("width") or 1),
        "height": int(st.get("height") or 1),
        "fps": round(max(1.0, fps), 4),
        "durationSec": round(max(0.0, dur), 4),
    }


def _extract_sampled_frames(video_path: Path, out_dir: Path, fps: float, max_frames: int) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vf",
            f"fps={fps:.3f}",
            "-frames:v",
            str(max(1, int(max_frames))),
            str(out_dir / "frame_%04d.png"),
        ],
        check=True,
    )
    return sorted(out_dir.glob("frame_*.png"))


def _compute_person_matte_frame(frame_path: Path, out_mask_path: Path, vision_bin: str | None) -> str:
    if vision_bin:
        try:
            with heavy_compute_guard("motion_anchor_matte", studio="celstudio"):
                proc = subprocess.run(
                    [vision_bin, str(frame_path.resolve()), str(out_mask_path.resolve()), "person"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            if proc.returncode == 0 and out_mask_path.is_file():
                with Image.open(out_mask_path) as m_im:
                    cov = float((np.asarray(m_im.convert("L")) > 96).mean())
                if 0.004 <= cov <= 0.96:
                    return "apple_vision:person"
        except Exception:
            pass
    with Image.open(frame_path) as src:
        mask = _fallback_saliency_mask(src.convert("RGB"))
        mask.save(out_mask_path, optimize=True)
    return "numpy_saliency"


def _nearest_map_path(mapping: dict[str, str], t_sec: float, track_fps: float, anchor_dir: Path | None) -> Path | None:
    if not mapping:
        return None
    target_idx = int(round(max(0.0, float(t_sec)) * max(1.0, float(track_fps))))
    best_key = min(mapping.keys(), key=lambda k: abs(int(k) - target_idx) if str(k).isdigit() else 10**9)
    raw = mapping[best_key]
    p = Path(raw)
    if anchor_dir is not None:
        anchor_abs = anchor_dir.resolve()
        cand = p.resolve() if p.is_absolute() else (anchor_abs / raw).resolve()
        if not cand.is_relative_to(anchor_abs):
            return None
        return cand if cand.is_file() else None
    return p if p.is_file() else None


def _compute_occlusion_alpha(
    anchor_doc: dict[str, Any],
    t_sec: float,
    size_wh: tuple[int, int],
    anchor_dir: Path | None = None,
) -> tuple[np.ndarray | None, str]:
    occ = dict(anchor_doc.get("occlusion") or {})
    mode = str(occ.get("mode") or "none").strip().lower()
    if mode == "none":
        return None, "none"

    w, h = size_wh
    track_fps = float((anchor_doc.get("tracking") or {}).get("fps") or 12.0)
    fmap = dict(occ.get("resolvedFrameMap") or occ.get("frameMap") or {})
    dmap = dict(occ.get("resolvedDepthMap") or occ.get("depthMap") or {})

    matte_arr: np.ndarray | None = None
    depth_arr: np.ndarray | None = None

    if mode in ("person_matte", "person_and_depth"):
        mp = _nearest_map_path(fmap, t_sec, track_fps, anchor_dir)
        if mp is not None:
            with Image.open(mp) as mim:
                m_l = mim.convert("L")
                if m_l.size != (w, h):
                    m_l = m_l.resize((w, h), Image.Resampling.BILINEAR)
                matte_arr = np.asarray(m_l, dtype=np.float32) / 255.0

    if mode in ("depth", "person_and_depth"):
        dp = _nearest_map_path(dmap, t_sec, track_fps, anchor_dir)
        if dp is not None:
            with Image.open(dp) as dim:
                d_l = dim.convert("L")
                if d_l.size != (w, h):
                    d_l = d_l.resize((w, h), Image.Resampling.BILINEAR)
                d_norm = np.asarray(d_l, dtype=np.float32) / 255.0
            plane = float(occ.get("depthPlane", 0.55))
            soft = max(0.002, float(occ.get("depthSoftness", 0.08)))
            t_val = np.clip((d_norm - (plane - soft)) / max(1e-4, 2.0 * soft), 0.0, 1.0)
            depth_arr = t_val * t_val * (3.0 - 2.0 * t_val)

    if mode == "person_matte":
        comb = matte_arr
    elif mode == "depth":
        comb = depth_arr
    else:
        if matte_arr is not None and depth_arr is not None:
            comb = np.maximum(matte_arr, depth_arr)
        else:
            comb = matte_arr if matte_arr is not None else depth_arr

    if comb is None:
        return None, mode

    feather = float(occ.get("featherPx", 2.0) or 0.0)
    if feather > 0.1:
        im_m = Image.fromarray(np.clip(comb * 255.0, 0, 255).astype(np.uint8), mode="L")
        im_m = im_m.filter(ImageFilter.GaussianBlur(radius=feather))
        comb = np.asarray(im_m, dtype=np.float32) / 255.0

    if bool(occ.get("invert", False)):
        comb = 1.0 - comb
    return np.clip(comb, 0.0, 1.0), mode


def _apply_light_wrap_rgba(
    sprite_canvas: Image.Image,
    plate_rgb: Image.Image,
    strength: float,
    sigma_px: float,
) -> Image.Image:
    if strength <= 1e-4 or sigma_px <= 0.1:
        return sprite_canvas
    w, h = plate_rgb.size
    sp = np.asarray(sprite_canvas.convert("RGBA"), dtype=np.float32)
    alpha = sp[:, :, 3] / 255.0
    if float(alpha.max()) <= 0.02:
        return sprite_canvas

    blur_a_im = Image.fromarray(np.clip(alpha * 255.0, 0, 255).astype(np.uint8), mode="L").filter(
        ImageFilter.GaussianBlur(radius=max(1.0, sigma_px * 0.6))
    )
    blur_a = np.asarray(blur_a_im, dtype=np.float32) / 255.0
    edge_rim = np.clip(blur_a * (1.0 - alpha) * 2.2, 0.0, 1.0) * np.clip(alpha * 4.0, 0.0, 1.0)

    p_arr = np.asarray(plate_rgb.convert("RGB"), dtype=np.float32)
    luma = 0.2126 * p_arr[:, :, 0] + 0.7152 * p_arr[:, :, 1] + 0.0722 * p_arr[:, :, 2]
    bright = p_arr * np.clip((luma - 120.0) / 135.0, 0.0, 1.0)[:, :, None]
    glow_im = Image.fromarray(np.clip(bright, 0, 255).astype(np.uint8), mode="RGB").filter(
        ImageFilter.GaussianBlur(radius=max(1.0, sigma_px))
    )
    glow = np.asarray(glow_im, dtype=np.float32)
    if glow.shape[:2] != (h, w):
        return sprite_canvas

    sp[:, :, :3] = np.clip(sp[:, :, :3] + glow * edge_rim[:, :, None] * float(strength) * 1.6, 0.0, 255.0)
    return Image.fromarray(sp.astype(np.uint8), mode="RGBA")


def composite_anchored_layer(
    plate_rgb: Image.Image,
    overlay_rgba: Image.Image,
    anchor_doc: dict[str, Any],
    t_sec: float,
    *,
    offset_xy: tuple[float, float] = (0.0, 0.0),
    scale_mult: float = 1.0,
    rotation_offset_deg: float = 0.0,
    opacity: float = 1.0,
    anchor_dir: Path | None = None,
) -> tuple[Image.Image, dict[str, Any]]:
    """Composite overlay RGBA locked to a MotionAnchor pose with light-wrap and live-action occlusion."""
    base = plate_rgb.convert("RGB")
    bw, bh = base.size
    pose = interpolate_motion_anchor_pose(anchor_doc, t_sec)
    px = pose["x"] * bw + float(offset_xy[0])
    py = pose["y"] * bh + float(offset_xy[1])
    eff_scale = max(0.05, pose["scale"] * float(scale_mult))
    eff_rot = pose["rotationDeg"] + float(rotation_offset_deg)
    eff_op = max(0.0, min(1.0, float(opacity)))

    sp = overlay_rgba.convert("RGBA")
    if abs(eff_scale - 1.0) > 1e-3:
        nw = max(2, int(round(sp.size[0] * eff_scale)))
        nh = max(2, int(round(sp.size[1] * eff_scale)))
        sp = sp.resize((nw, nh), Image.Resampling.BILINEAR)
    if abs(eff_rot) > 0.05:
        sp = sp.rotate(-eff_rot, resample=Image.Resampling.BILINEAR, expand=True)

    lw_cfg = dict(anchor_doc.get("lightWrap") or {})
    if bool(lw_cfg.get("matchLighting", True)) and float(lw_cfg.get("lightingStrength", 0.35)) > 0.01:
        sp = match_layer_lighting(
            sp,
            base,
            (px, py),
            {"enabled": True, "strength": float(lw_cfg.get("lightingStrength", 0.35)), "blackMatch": 0.45},
        )

    if eff_op < 0.999:
        a_ch = sp.getchannel("A").point(lambda v: int(round(v * eff_op)))
        sp.putalpha(a_ch)

    layer_canvas = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    paste_x = int(round(px - sp.size[0] * 0.5))
    paste_y = int(round(py - sp.size[1] * 0.5))
    layer_canvas.alpha_composite(sp, (paste_x, paste_y))

    lw_applied = False
    if bool(lw_cfg.get("enabled", True)) and float(lw_cfg.get("strength", 0.14)) > 0.01:
        layer_canvas = _apply_light_wrap_rgba(
            layer_canvas,
            base,
            float(lw_cfg.get("strength", 0.14)),
            float(lw_cfg.get("sigmaPx", 10.0)),
        )
        lw_applied = True

    comp_with_ov = Image.alpha_composite(base.convert("RGBA"), layer_canvas)
    eff_adir = anchor_dir or (Path(anchor_doc["anchorDir"]) if anchor_doc.get("anchorDir") else None)
    occ_alpha, occ_mode = _compute_occlusion_alpha(anchor_doc, t_sec, (bw, bh), anchor_dir=eff_adir)
    ov_cov = np.asarray(layer_canvas.getchannel("A"), dtype=np.float32) > 16
    occluded_ratio = 0.0
    if occ_alpha is not None:
        occ_3 = occ_alpha[:, :, None]
        live_arr = np.asarray(base.convert("RGBA"), dtype=np.float32)
        comp_arr = np.asarray(comp_with_ov, dtype=np.float32)
        final_arr = live_arr * occ_3 + comp_arr * (1.0 - occ_3)
        if int(ov_cov.sum()) > 0:
            occluded_ratio = float((occ_alpha[ov_cov] > 0.5).mean())
        out_im = Image.fromarray(np.clip(final_arr, 0, 255).astype(np.uint8), mode="RGBA").convert("RGB")
    else:
        out_im = comp_with_ov.convert("RGB")

    return out_im, {
        "pose": {k: round(v, 4) for k, v in pose.items()},
        "pixelXY": [round(px, 1), round(py, 1)],
        "effectiveScale": round(eff_scale, 4),
        "effectiveRotationDeg": round(eff_rot, 3),
        "occlusionMode": occ_mode,
        "occludedPixelRatio": round(occluded_ratio, 4),
        "lightWrapApplied": lw_applied,
    }


def _make_text_badge_rgba(text: str, size_px: int = 44) -> Image.Image:
    candidates = [
        ("/System/Library/Fonts/Helvetica.ttc", 1),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
    ]
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.load_default()
    for fp, idx in candidates:
        if Path(fp).exists():
            try:
                font = ImageFont.truetype(fp, size=size_px, index=idx)
                break
            except Exception:
                continue
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
    bb = probe.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pad_x, pad_y = 26, 14
    im = Image.new("RGBA", (tw + pad_x * 2, th + pad_y * 2), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle([0, 0, im.size[0] - 1, im.size[1] - 1], radius=12, fill=(244, 239, 230, 235), outline=(181, 56, 42, 255), width=4)
    dr.text((pad_x - bb[0], pad_y - bb[1]), text, font=font, fill=(28, 28, 28, 255))
    return im


def _decode_single_frame(video_path: Path, t_sec: float) -> Image.Image:
    with tempfile.TemporaryDirectory(prefix="cel_ma_fr_") as td:
        out_p = Path(td) / "f.png"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{max(0.0, t_sec):.4f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                str(out_p),
            ],
            check=True,
        )
        if not out_p.is_file():
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    str(out_p),
                ],
                check=True,
            )
        with Image.open(out_p) as im:
            return im.convert("RGB").copy()


def render_anchor_preview_sheet(
    anchor_doc: dict[str, Any],
    *,
    overlay_path: str | Path | None = None,
    title_text: str | None = None,
    out_path: str | Path | None = None,
    cell_width: int = 360,
) -> tuple[Image.Image, dict[str, Any]]:
    """Render a 3-frame (start / mid / end) verification strip showing tracking + occlusion/light-wrap."""
    src_p = Path(str((anchor_doc.get("source") or {}).get("videoPath") or ""))
    if not src_p.is_file():
        raise StudioToolError("TARGET_NOT_FOUND", f"Kildevideo ikke fundet: {src_p}")
    dur = float((anchor_doc.get("source") or {}).get("durationSec") or 1.0)
    times = [0.0, round(max(0.0, dur * 0.5), 3), round(max(0.0, dur - 0.08), 3)]
    adir = Path(anchor_doc["anchorDir"]) if anchor_doc.get("anchorDir") else None

    overlay_im: Image.Image | None = None
    if overlay_path:
        op = Path(overlay_path)
        if op.is_file():
            with Image.open(op) as raw_ov:
                overlay_im = raw_ov.convert("RGBA").copy()
    elif title_text:
        overlay_im = _make_text_badge_rgba(str(title_text))

    cells: list[Image.Image] = []
    frame_metrics: list[dict[str, Any]] = []
    for lbl, t_s in zip(("START", "MID", "END"), times):
        plate = _decode_single_frame(src_p, t_s)
        pw, ph = plate.size
        if overlay_im is not None:
            comp, m = composite_anchored_layer(plate, overlay_im, anchor_doc, t_s, anchor_dir=adir)
            vis = comp.copy()
            frame_metrics.append({"label": lbl, "tSec": t_s, **m})
        else:
            vis = plate.copy()
            occ_a, occ_mode = _compute_occlusion_alpha(anchor_doc, t_s, (pw, ph), anchor_dir=adir)
            if occ_a is not None:
                tint = np.zeros((ph, pw, 3), dtype=np.float32)
                tint[:, :, 0] = 225.0
                tint[:, :, 1] = 80.0
                tint[:, :, 2] = 60.0
                base_arr = np.asarray(vis, dtype=np.float32)
                a_blend = (occ_a * 0.35)[:, :, None]
                vis = Image.fromarray(np.clip(base_arr * (1.0 - a_blend) + tint * a_blend, 0, 255).astype(np.uint8), mode="RGB")
            pose = interpolate_motion_anchor_pose(anchor_doc, t_s)
            frame_metrics.append({"label": lbl, "tSec": t_s, "pose": pose, "occlusionMode": occ_mode})

        pose = interpolate_motion_anchor_pose(anchor_doc, t_s)
        dr = ImageDraw.Draw(vis)
        cx, cy = pose["x"] * pw, pose["y"] * ph
        r = max(10, min(pw, ph) // 28)
        dr.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 220, 60), width=max(2, r // 5))
        dr.line([cx - r * 1.4, cy, cx + r * 1.4, cy], fill=(255, 220, 60), width=2)
        dr.line([cx, cy - r * 1.4, cx, cy + r * 1.4], fill=(255, 220, 60), width=2)

        ch = max(120, int(round(ph * (cell_width / max(1, pw)))))
        thumb = vis.resize((cell_width, ch), Image.Resampling.LANCZOS)
        tdr = ImageDraw.Draw(thumb)
        tdr.rectangle([0, 0, cell_width, 26], fill=(18, 20, 24))
        tdr.text((8, 7), f"{lbl} t={t_s:.2f}s  ({pose['x']:.2f},{pose['y']:.2f}) s={pose['scale']:.2f}", fill=(245, 240, 225))
        cells.append(thumb)

    pad = 8
    ch_max = max(c.size[1] for c in cells)
    sheet = Image.new("RGB", (cell_width * 3 + pad * 4, ch_max + pad * 2), (24, 24, 28))
    for i, c in enumerate(cells):
        sheet.paste(c, (pad + i * (cell_width + pad), pad))

    if out_path is not None:
        op = Path(out_path)
        op.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(op, format="PNG", optimize=True)

    return sheet, {"timesSec": times, "frames": frame_metrics}


def build_motion_anchor(
    video_path: str | Path,
    anchor_id: str,
    *,
    mode: str = "point",
    x_norm: float = 0.5,
    y_norm: float = 0.5,
    p1_norm: tuple[float, float] | None = None,
    p2_norm: tuple[float, float] | None = None,
    occlusion_mode: str = "person_matte",
    track_fps: int = 12,
    max_frames: int = 90,
    stride_frames: int = 2,
    depth_plane: float = 0.55,
    depth_softness: float = 0.08,
    feather_px: float = 2.0,
    invert_occlusion: bool = False,
    light_wrap_enabled: bool = True,
    light_wrap_strength: float = 0.14,
    light_wrap_sigma_px: float = 10.0,
    match_lighting: bool = True,
    lighting_strength: float = 0.35,
    name: str | None = None,
    description: str = "",
    library_root: str | Path | None = None,
    root: str | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Track video + compute cached Vision/Depth occlusion + persist motion_anchor/1.0 + 3-frame preview."""
    vp = Path(video_path).expanduser().resolve()
    if not vp.is_file():
        raise StudioToolError("TARGET_NOT_FOUND", f"Video ikke fundet: {vp}")
    t_mode = str(mode or "point").strip().lower()
    if t_mode not in MOTION_ANCHOR_TRACK_MODES:
        raise StudioToolError("INVALID_ARGUMENTS", f"Ugyldig tracking mode '{t_mode}' (brug {MOTION_ANCHOR_TRACK_MODES}).")
    o_mode = str(occlusion_mode or "person_matte").strip().lower()
    if o_mode not in MOTION_ANCHOR_OCCLUSION_MODES:
        raise StudioToolError("INVALID_ARGUMENTS", f"Ugyldig occlusion mode '{o_mode}' (brug {MOTION_ANCHOR_OCCLUSION_MODES}).")

    aid = slugify_id(anchor_id)
    vinfo = _probe_video_info(vp)
    src_w, src_h = vinfo["width"], vinfo["height"]
    track_fps = max(5, min(30, int(track_fps)))
    max_frames = max(2, min(150, int(max_frames)))
    stride_frames = max(1, min(12, int(stride_frames)))

    tw = 640 if src_w >= src_h else 360
    th = max(64, int(round(src_h * (tw / max(1, src_w)))))
    th = th - (th % 2)

    if t_mode == "planar":
        p1 = p1_norm or (max(0.1, x_norm - 0.12), max(0.1, y_norm))
        p2 = p2_norm or (min(0.9, x_norm + 0.12), min(0.9, y_norm))
        tr_res = track_video_planar(str(vp), p1, p2, target_w=tw, target_h=th, fps=track_fps, max_frames=max_frames)
    else:
        tr_res = track_video_point(str(vp), x_norm, y_norm, target_w=tw, target_h=th, fps=track_fps, max_frames=max_frames)

    mean_conf = float(tr_res.get("meanConfidence") or 0.0)
    kfs = [
        {
            "tSec": round(float(kf.get("t", 0.0)) / 1000.0, 4),
            "x": round(max(0.0, min(1.0, float(kf.get("x", tw * 0.5)) / max(1, tw))), 5),
            "y": round(max(0.0, min(1.0, float(kf.get("y", th * 0.5)) / max(1, th))), 5),
            "scale": round(float(kf.get("scale", 1.0)), 4),
            "rotationDeg": round(float(kf.get("rot", 0.0)), 3),
            "confidence": round(mean_conf, 4),
        }
        for kf in (tr_res.get("keyframes") or [])
    ]

    store = MotionAnchorStore(library_root)
    adir = store.anchor_dir(aid)
    matte_dir = adir / "mattes"
    depth_dir = adir / "depth"
    frame_map: dict[str, str] = {}
    depth_map: dict[str, str] = {}
    matte_backend = "none"
    depth_backend = "none"

    if o_mode != "none":
        with tempfile.TemporaryDirectory(prefix="cel_ma_frames_") as td:
            frames = _extract_sampled_frames(vp, Path(td), float(track_fps), max_frames)
            sampled_idxs = sorted({*range(0, len(frames), stride_frames), max(0, len(frames) - 1)}) if frames else []
            vision_bin = ensure_vision_binary() if o_mode in ("person_matte", "person_and_depth") else None
            if o_mode in ("person_matte", "person_and_depth"):
                matte_dir.mkdir(parents=True, exist_ok=True)
                for idx in sampled_idxs:
                    out_m = matte_dir / f"matte_{idx:04d}.png"
                    matte_backend = _compute_person_matte_frame(frames[idx], out_m, vision_bin)
                    frame_map[str(idx)] = str(out_m)
            if o_mode in ("depth", "person_and_depth"):
                depth_dir.mkdir(parents=True, exist_ok=True)
                for idx in sampled_idxs:
                    out_d = depth_dir / f"depth_{idx:04d}.png"
                    d_res = estimate_depth_map(str(frames[idx]), str(out_d), root=root)
                    depth_backend = str(d_res.get("backend") or "monocular_gradient_fallback")
                    depth_map[str(idx)] = str(out_d)

    preview_p = adir / "preview_3frame.png"
    raw_doc: dict[str, Any] = {
        "schemaVersion": MOTION_ANCHOR_SCHEMA_VERSION,
        "id": aid,
        "name": name or aid,
        "description": description,
        "source": {
            "videoPath": str(vp),
            "width": src_w,
            "height": src_h,
            "fps": vinfo["fps"],
            "durationSec": vinfo["durationSec"],
            "sha256": sha256_file(vp),
        },
        "tracking": {
            "mode": t_mode,
            "fps": float(track_fps),
            "meanConfidence": mean_conf,
            "keyframes": kfs,
        },
        "occlusion": {
            "mode": o_mode,
            "matteDir": str(matte_dir) if frame_map else "",
            "depthDir": str(depth_dir) if depth_map else "",
            "matteBackend": matte_backend,
            "depthBackend": depth_backend,
            "depthPlane": depth_plane,
            "depthSoftness": depth_softness,
            "featherPx": feather_px,
            "invert": invert_occlusion,
            "strideFrames": stride_frames,
            "frameMap": frame_map,
            "depthMap": depth_map,
        },
        "lightWrap": {
            "enabled": light_wrap_enabled,
            "strength": light_wrap_strength,
            "sigmaPx": light_wrap_sigma_px,
            "matchLighting": match_lighting,
            "lightingStrength": lighting_strength,
        },
        "previewSheetPath": str(preview_p),
    }
    sheet, preview_meta = render_anchor_preview_sheet(
        {**raw_doc, "anchorDir": str(adir), "resolvedFrameMap": {k: str((adir / v).resolve()) for k, v in frame_map.items()}, "resolvedDepthMap": {k: str((adir / v).resolve()) for k, v in depth_map.items()}},
        out_path=preview_p,
    )
    store.save(raw_doc)
    loaded = store.load(aid, resolve_paths=True)
    return {
        "anchor": loaded,
        "previewSheetPath": str(preview_p),
        "previewMeta": preview_meta,
    }, sheet


def mcp_motion_anchor(args: dict[str, Any], *, root: str | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    """Headless MCP handler returning standard (envelope, optional_preview_png)."""
    try:
        action = str(args.get("action") or "list").strip().lower()
        store = MotionAnchorStore(args.get("libraryRoot"))
        if action == "list":
            items = store.list_anchors(query=args.get("query"), resolve_paths=bool(args.get("resolvePaths", False)))
            return ok_envelope({"count": len(items), "anchors": items}), None
        if action == "get":
            aid = str(args.get("anchorId") or "")
            if not aid:
                raise StudioToolError("INVALID_ARGUMENTS", "anchorId er påkrævet til action='get'.")
            return ok_envelope({"anchor": store.load(aid, resolve_paths=True)}), None
        if action == "delete":
            aid = str(args.get("anchorId") or "")
            if not aid:
                raise StudioToolError("INVALID_ARGUMENTS", "anchorId er påkrævet til action='delete'.")
            return ok_envelope({"deleted": store.delete(aid), "anchorId": aid}), None
        if action == "preview":
            aid = str(args.get("anchorId") or "")
            if not aid:
                raise StudioToolError("INVALID_ARGUMENTS", "anchorId er påkrævet til action='preview'.")
            doc = store.load(aid, resolve_paths=True)
            out_p = args.get("outPath") or str(Path(doc["anchorDir"]) / "preview_3frame.png")
            sheet, meta = render_anchor_preview_sheet(
                doc,
                overlay_path=args.get("overlayPath"),
                title_text=args.get("titleText"),
                out_path=out_p,
            )
            return ok_envelope({"anchorId": doc["id"], "uri": doc["uri"], "previewSheetPath": str(out_p), "previewMeta": meta}), sheet
        if action == "create":
            vpath = str(args.get("videoPath") or "")
            aid = str(args.get("anchorId") or "")
            if not vpath or not aid:
                raise StudioToolError("INVALID_ARGUMENTS", "videoPath og anchorId er påkrævet til action='create'.")
            p1 = tuple(args["p1Norm"]) if isinstance(args.get("p1Norm"), (list, tuple)) and len(args["p1Norm"]) == 2 else None
            p2 = tuple(args["p2Norm"]) if isinstance(args.get("p2Norm"), (list, tuple)) and len(args["p2Norm"]) == 2 else None
            data, sheet = build_motion_anchor(
                vpath,
                aid,
                mode=str(args.get("mode") or "point"),
                x_norm=float(args.get("xNorm", 0.5)),
                y_norm=float(args.get("yNorm", 0.5)),
                p1_norm=(float(p1[0]), float(p1[1])) if p1 else None,
                p2_norm=(float(p2[0]), float(p2[1])) if p2 else None,
                occlusion_mode=str(args.get("occlusionMode") or "person_matte"),
                track_fps=int(args.get("trackFps", 12)),
                max_frames=int(args.get("maxFrames", 90)),
                stride_frames=int(args.get("strideFrames", 2)),
                depth_plane=float(args.get("depthPlane", 0.55)),
                depth_softness=float(args.get("depthSoftness", 0.08)),
                feather_px=float(args.get("featherPx", 2.0)),
                invert_occlusion=bool(args.get("invertOcclusion", False)),
                light_wrap_enabled=bool(args.get("lightWrapEnabled", True)),
                light_wrap_strength=float(args.get("lightWrapStrength", 0.14)),
                light_wrap_sigma_px=float(args.get("lightWrapSigmaPx", 10.0)),
                match_lighting=bool(args.get("matchLighting", True)),
                lighting_strength=float(args.get("lightingStrength", 0.35)),
                name=args.get("name"),
                description=str(args.get("description") or ""),
                library_root=args.get("libraryRoot"),
                root=root,
            )
            return ok_envelope(data), sheet
        raise StudioToolError("INVALID_ARGUMENTS", f"Ukendt motion_anchor action: '{action}'.")
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except FileNotFoundError as exc:
        return err_envelope("TARGET_NOT_FOUND", str(exc)), None
    except ValueError as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
    except Exception as exc:
        return err_envelope("INVALID_MEDIA", str(exc)), None
