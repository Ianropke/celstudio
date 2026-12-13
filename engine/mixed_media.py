"""CelStudio v8.1 Real-Life Mixed Media: live-action lighting/color match, 2D video point tracker & foreground occlusion mattes."""

import math
import os
import shutil
import subprocess
import tempfile
import numpy as np
from PIL import Image, ImageFilter


def match_layer_lighting(
    sprite: Image.Image,
    bg_canvas: Image.Image,
    center_xy: tuple[float, float],
    cfg: dict | bool | None,
) -> Image.Image:
    """Harmonize 2D cutout black-level floor, brightness, and color temperature to match real-life photo/video plate."""
    if not cfg:
        return sprite
    if isinstance(cfg, bool):
        strength = 0.42
        black_match = 0.45
    else:
        if cfg.get("enabled", True) is False:
            return sprite
        strength = max(0.0, min(1.0, float(cfg.get("strength", 0.42))))
        black_match = max(0.0, min(1.0, float(cfg.get("blackMatch", 0.45))))

    if strength <= 0.01:
        return sprite

    bg = bg_canvas.convert("RGB")
    bw, bh = bg.size
    cx, cy = int(round(center_xy[0])), int(round(center_xy[1]))
    rad = max(60, min(bw, bh) // 4)
    x0, y0 = max(0, cx - rad), max(0, cy - rad)
    x1, y1 = min(bw, cx + rad), min(bh, cy + rad)
    if x1 <= x0 + 8 or y1 <= y0 + 8:
        x0, y0, x1, y1 = 0, 0, bw, bh

    patch = np.asarray(bg.crop((x0, y0, x1, y1)), dtype=np.float32)
    bg_mean = patch.mean(axis=(0, 1))
    bg_black = np.percentile(patch, 5, axis=(0, 1))

    sp_rgba = np.asarray(sprite.convert("RGBA"), dtype=np.float32)
    alpha = sp_rgba[:, :, 3]
    fg_mask = alpha > 32
    if int(fg_mask.sum()) < 16:
        return sprite

    fg_pixels = sp_rgba[:, :, :3][fg_mask]
    fg_mean = np.maximum(12.0, fg_pixels.mean(axis=0))

    # Ambient tint ratio + luma ratio clipped separately so dark night scenes preserve authentic color tint
    bg_luma = max(18.0, float(0.299 * bg_mean[0] + 0.587 * bg_mean[1] + 0.114 * bg_mean[2]))
    fg_luma = max(18.0, float(0.299 * fg_mean[0] + 0.587 * fg_mean[1] + 0.114 * fg_mean[2]))
    tint_ratio = np.clip(bg_mean / np.maximum(12.0, bg_luma), 0.72, 1.38)
    luma_ratio = float(np.clip((bg_luma / fg_luma) ** 0.55, 0.55, 1.25))
    target_gain = tint_ratio * luma_ratio
    blended_gain = 1.0 + (target_gain - 1.0) * strength

    # Lift dead pure-black shadows toward real camera black floor so characters don't look pasted over dim real footage
    rgb = sp_rgba[:, :, :3] * blended_gain[None, None, :]
    if black_match > 0.01:
        floor = bg_black * black_match * 0.55
        rgb = np.maximum(rgb, floor[None, None, :] * (rgb / 255.0 + 0.12))

    # Zero out RGB on completely transparent pixels so no edge halos bleed
    rgb = np.where((alpha > 0)[:, :, None], np.clip(rgb, 0.0, 255.0), 0.0)
    out = np.dstack([rgb.astype(np.uint8), alpha.astype(np.uint8)])
    return Image.fromarray(out, mode="RGBA")


def apply_occlusion_mask(
    warped_layer: Image.Image,
    mask_im: Image.Image,
    invert: bool = False,
) -> Image.Image:
    """Subtract real-life foreground occlusion matte from already-warped layer RGBA matching canvas size."""
    w, h = warped_layer.size
    m = mask_im
    if m.mode == "RGBA":
        # Use alpha channel if mask has transparency; otherwise grayscale luma
        a_ext = m.getchannel("A").getextrema()
        matte = m.getchannel("A") if a_ext[0] < 250 else m.convert("L")
    else:
        matte = m.convert("L")

    if matte.size != (w, h):
        matte = matte.resize((w, h), Image.Resampling.BILINEAR)

    m_arr = np.asarray(matte, dtype=np.float32) / 255.0
    if invert:
        m_arr = 1.0 - m_arr
    # Where foreground obstacle matte = 1.0, animated character behind obstacle becomes hidden (0.0)
    vis_factor = np.clip(1.0 - m_arr, 0.0, 1.0)

    arr = np.asarray(warped_layer.convert("RGBA"), dtype=np.float32)
    arr[:, :, 3] = np.clip(arr[:, :, 3] * vis_factor, 0.0, 255.0)
    return Image.fromarray(arr.astype(np.uint8), mode="RGBA")


def make_foreground_cutout(
    image_path: str,
    out_path: str,
    y_split_norm: float = 0.65,
    feather_px: int = 8,
) -> dict:
    """Slice a real-life photo's lower foreground plane (table/sofa/ledge) into a feathered RGBA overlay."""
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Image not found: {image_path}")
    im = Image.open(image_path).convert("RGBA")
    w, h = im.size
    split_y = max(1, min(h - 2, int(round(h * float(y_split_norm)))))

    matte = Image.new("L", (w, h), 0)
    matte_arr = np.asarray(matte, dtype=np.uint8).copy()
    matte_arr[split_y:, :] = 255
    matte = Image.fromarray(matte_arr, mode="L")
    if feather_px > 0:
        matte = matte.filter(ImageFilter.GaussianBlur(radius=float(feather_px)))

    im.putalpha(matte)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    im.save(out_path, optimize=True)
    return {"ok": True, "path": out_path, "width": w, "height": h, "ySplitPx": split_y}


def _crop_ncc_patch(arr: np.ndarray, cx: float, cy: float, r: int, target_w: int, target_h: int) -> np.ndarray:
    ix, iy = int(round(cx)), int(round(cy))
    x0, x1 = max(0, ix - r), min(target_w, ix + r + 1)
    y0, y1 = max(0, iy - r), min(target_h, iy + r + 1)
    sub = arr[y0:y1, x0:x1]
    if sub.shape != (2 * r + 1, 2 * r + 1):
        out = np.full((2 * r + 1, 2 * r + 1), float(sub.mean()) if sub.size else 128.0, dtype=np.float32)
        oy, ox = max(0, r - iy), max(0, r - ix)
        out[oy : oy + sub.shape[0], ox : ox + sub.shape[1]] = sub
        return out
    return sub


def _ncc_search_step(
    arr: np.ndarray,
    cur_x: float,
    cur_y: float,
    tmpl: np.ndarray,
    patch_r: int,
    search_r: int,
    target_w: int,
    target_h: int,
) -> tuple[float, float, float, np.ndarray]:
    """Coarse-to-fine 2D Normalized Cross-Correlation match + gentle template adaptation."""
    tmpl_zm = tmpl - tmpl.mean()
    tmpl_norm = max(1e-3, float(np.sqrt((tmpl_zm * tmpl_zm).sum())))
    pr2 = 2 * patch_r + 1

    ix, iy = int(round(cur_x)), int(round(cur_y))
    best_score = -2.0
    best_pos = (cur_x, cur_y)

    sx0, sx1 = max(patch_r, ix - search_r), min(target_w - patch_r - 1, ix + search_r)
    sy0, sy1 = max(patch_r, iy - search_r), min(target_h - patch_r - 1, iy + search_r)

    for cy in range(sy0, sy1 + 1, 2):
        for cx in range(sx0, sx1 + 1, 2):
            win = arr[cy - patch_r : cy - patch_r + pr2, cx - patch_r : cx - patch_r + pr2]
            w_zm = win - win.mean()
            denom = float(np.sqrt((w_zm * w_zm).sum()))
            if denom < 1e-3:
                continue
            ncc = float((w_zm * tmpl_zm).sum() / (denom * tmpl_norm))
            if ncc > best_score:
                best_score = ncc
                best_pos = (float(cx), float(cy))

    cx0, cy0 = int(best_pos[0]), int(best_pos[1])
    for cy in range(max(patch_r, cy0 - 2), min(target_h - patch_r, cy0 + 3)):
        for cx in range(max(patch_r, cx0 - 2), min(target_w - patch_r, cx0 + 3)):
            win = arr[cy - patch_r : cy - patch_r + pr2, cx - patch_r : cx - patch_r + pr2]
            w_zm = win - win.mean()
            denom = float(np.sqrt((w_zm * w_zm).sum()))
            if denom < 1e-3:
                continue
            ncc = float((w_zm * tmpl_zm).sum() / (denom * tmpl_norm))
            if ncc > best_score:
                best_score = ncc
                best_pos = (float(cx), float(cy))

    next_x, next_y = cur_x, cur_y
    next_tmpl = tmpl
    if best_score > 0.35:
        next_x, next_y = best_pos
        new_patch = _crop_ncc_patch(arr, next_x, next_y, patch_r, target_w, target_h)
        next_tmpl = tmpl * 0.80 + new_patch * 0.20

    return next_x, next_y, max(0.0, best_score), next_tmpl


def track_video_point(
    video_path: str,
    x_norm: float,
    y_norm: float,
    target_w: int = 1080,
    target_h: int = 1920,
    fps: int = 15,
    max_frames: int = 150,
    patch_r: int = 20,
    search_r: int = 28,
) -> dict:
    """Track an object/feature point across real video via FFmpeg + NumPy Normalized Cross-Correlation (NCC)."""
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")
    fps = max(5, min(30, int(fps)))
    target_w = max(64, int(target_w))
    target_h = max(64, int(target_h))

    tmp_dir = tempfile.mkdtemp(prefix="cel_track_")
    try:
        vf = f"fps={fps},scale={target_w}:{target_h}:force_original_aspect_ratio=increase,crop={target_w}:{target_h},format=gray"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-vf", vf, "-frames:v", str(max_frames), os.path.join(tmp_dir, "f_%04d.png")],
            check=True,
        )
        files = sorted(f for f in os.listdir(tmp_dir) if f.endswith(".png"))
        if not files:
            raise RuntimeError("No frames decoded from video for tracking")

        cur_x = float(np.clip(x_norm, 0.05, 0.95) * target_w)
        cur_y = float(np.clip(y_norm, 0.05, 0.95) * target_h)
        kfs = [{"t": 0, "x": round(cur_x, 1), "y": round(cur_y, 1), "ease": "linear"}]
        confs = []

        first_arr = np.asarray(Image.open(os.path.join(tmp_dir, files[0])).convert("L"), dtype=np.float32)
        tmpl = _crop_ncc_patch(first_arr, cur_x, cur_y, patch_r, target_w, target_h)

        for idx in range(1, len(files)):
            arr = np.asarray(Image.open(os.path.join(tmp_dir, files[idx])).convert("L"), dtype=np.float32)
            cur_x, cur_y, score, tmpl = _ncc_search_step(arr, cur_x, cur_y, tmpl, patch_r, search_r, target_w, target_h)
            confs.append(score)
            t_ms = int(round((idx * 1000.0) / fps))
            kfs.append({"t": t_ms, "x": round(cur_x, 1), "y": round(cur_y, 1), "ease": "linear"})
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "fps": fps,
        "framesTracked": len(kfs),
        "meanConfidence": round(float(sum(confs) / max(1, len(confs))), 3),
        "keyframes": kfs,
    }


def track_video_planar(
    video_path: str,
    p1_norm: tuple[float, float],
    p2_norm: tuple[float, float],
    target_w: int = 1080,
    target_h: int = 1920,
    fps: int = 15,
    max_frames: int = 120,
    patch_r: int = 16,
    search_r: int = 24,
) -> dict:
    """2-point planar video tracker computing translation (x,y), relative scale, and rotation (deg) keyframes."""
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")
    fps = max(5, min(30, int(fps)))
    target_w = max(64, int(target_w))
    target_h = max(64, int(target_h))

    tmp_dir = tempfile.mkdtemp(prefix="cel_planar_")
    try:
        vf = f"fps={fps},scale={target_w}:{target_h}:force_original_aspect_ratio=increase,crop={target_w}:{target_h},format=gray"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-vf", vf, "-frames:v", str(max_frames), os.path.join(tmp_dir, "f_%04d.png")],
            check=True,
        )
        files = sorted(f for f in os.listdir(tmp_dir) if f.endswith(".png"))
        if not files:
            raise RuntimeError("No frames decoded from video for planar tracking")

        x1 = float(np.clip(p1_norm[0], 0.05, 0.95) * target_w)
        y1 = float(np.clip(p1_norm[1], 0.05, 0.95) * target_h)
        x2 = float(np.clip(p2_norm[0], 0.05, 0.95) * target_w)
        y2 = float(np.clip(p2_norm[1], 0.05, 0.95) * target_h)

        d0 = max(12.0, math.hypot(x2 - x1, y2 - y1))
        a0 = math.atan2(y2 - y1, x2 - x1)
        cx, cy, cur_scale, cur_rot = (x1 + x2) * 0.5, (y1 + y2) * 0.5, 1.0, 0.0

        kfs = [{"t": 0, "x": round(cx, 1), "y": round(cy, 1), "scale": 1.0, "rot": 0.0, "ease": "linear"}]
        confs = []

        first_arr = np.asarray(Image.open(os.path.join(tmp_dir, files[0])).convert("L"), dtype=np.float32)
        t1 = _crop_ncc_patch(first_arr, x1, y1, patch_r, target_w, target_h)
        t2 = _crop_ncc_patch(first_arr, x2, y2, patch_r, target_w, target_h)

        for idx in range(1, len(files)):
            arr = np.asarray(Image.open(os.path.join(tmp_dir, files[idx])).convert("L"), dtype=np.float32)
            x1, y1, s1, t1 = _ncc_search_step(arr, x1, y1, t1, patch_r, search_r, target_w, target_h)
            x2, y2, s2, t2 = _ncc_search_step(arr, x2, y2, t2, patch_r, search_r, target_w, target_h)
            confs.append(0.5 * (s1 + s2))

            raw_cx, raw_cy = (x1 + x2) * 0.5, (y1 + y2) * 0.5
            d = max(12.0, math.hypot(x2 - x1, y2 - y1))
            raw_scale = max(0.5, min(2.0, d / d0))
            da = math.degrees(math.atan2(y2 - y1, x2 - x1) - a0)
            # Wrap angle delta to [-180, 180] and clamp realistic rotation range
            da = ((da + 180.0) % 360.0) - 180.0
            raw_rot = max(-45.0, min(45.0, da))

            # Light exponential smoothing to prevent 1px grid jitter
            cx = cx * 0.25 + raw_cx * 0.75
            cy = cy * 0.25 + raw_cy * 0.75
            cur_scale = cur_scale * 0.35 + raw_scale * 0.65
            cur_rot = cur_rot * 0.35 + raw_rot * 0.65

            t_ms = int(round((idx * 1000.0) / fps))
            kfs.append({
                "t": t_ms,
                "x": round(cx, 1),
                "y": round(cy, 1),
                "scale": round(cur_scale, 3),
                "rot": round(cur_rot, 2),
                "ease": "linear",
            })
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "fps": fps,
        "framesTracked": len(kfs),
        "meanConfidence": round(float(sum(confs) / max(1, len(confs))), 3),
        "keyframes": kfs,
    }
