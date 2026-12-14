"""CelStudio v8.2 Apple Vision Depth-Slicing & Geometry-Locked Ink Contour Extraction."""

import os
import shutil
import subprocess
import sys
import tempfile
import numpy as np
from PIL import Image, ImageFilter, ImageOps

from engine.studio_fabric import heavy_compute_guard

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VISION_BIN = os.path.join(ROOT_DIR, "bin", "vision_segment")
VISION_SWIFT = os.path.join(ROOT_DIR, "scripts", "vision_segment.swift")
_VISION_BUILD_TRIED = False


def ensure_vision_binary() -> str | None:
    """Return compiled vision_segment path on macOS, auto-compiling from Swift source if missing."""
    global _VISION_BUILD_TRIED
    if os.path.exists(VISION_BIN) and os.access(VISION_BIN, os.X_OK):
        return VISION_BIN
    if _VISION_BUILD_TRIED or sys.platform != "darwin":
        return None
    _VISION_BUILD_TRIED = True
    swiftc = shutil.which("swiftc")
    if swiftc and os.path.exists(VISION_SWIFT):
        try:
            os.makedirs(os.path.dirname(VISION_BIN), exist_ok=True)
            proc = subprocess.run(
                [swiftc, "-O", VISION_SWIFT, "-o", VISION_BIN, "-framework", "Vision", "-framework", "CoreImage", "-framework", "AppKit"],
                capture_output=True, text=True, timeout=60,
            )
            if proc.returncode == 0 and os.path.exists(VISION_BIN):
                return VISION_BIN
        except Exception:
            pass
    return None


def _load_transposed_rgb(im_or_path) -> Image.Image:
    if isinstance(im_or_path, Image.Image):
        return ImageOps.exif_transpose(im_or_path).convert("RGB")
    with Image.open(im_or_path) as im:
        return ImageOps.exif_transpose(im).convert("RGB")


def _fallback_saliency_mask(im_rgb: Image.Image) -> Image.Image:
    """Deterministic border-color distance + edge saliency foreground estimator when Vision CLI has no hit."""
    w, h = im_rgb.size
    sw = min(240, max(32, w // 4))
    sh = max(32, int(round(h * (sw / max(1, w)))))
    small = im_rgb.resize((sw, sh), Image.Resampling.BILINEAR)
    arr = np.asarray(small, dtype=np.float32)

    # Sample perimeter pixels as likely background reference (sky / walls)
    border = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]], axis=0)
    bg_med = np.median(border, axis=0)
    dist = np.linalg.norm(arr - bg_med[None, None, :], axis=2)

    # Local high-frequency detail favors foreground objects over smooth sky/backdrops
    blur = np.asarray(small.filter(ImageFilter.GaussianBlur(radius=3.0)), dtype=np.float32)
    detail = np.abs(arr - blur).mean(axis=2)

    # Center-bottom prior
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    cx = np.exp(-((xx / max(1, sw) - 0.5) ** 2) / (2 * 0.34 ** 2))
    cy = np.clip((yy / max(1, sh) - 0.12) / 0.88, 0.0, 1.0)

    score = (dist / max(20.0, np.percentile(dist, 92))) * 0.65 + (detail / max(8.0, np.percentile(detail, 92))) * 0.35
    score = score * (0.45 + 0.55 * cx * cy)
    lo, hi = float(np.percentile(score, 25)), float(np.percentile(score, 95))
    norm = np.clip((score - lo) / max(1e-4, hi - lo), 0.0, 1.0)
    matte_small = Image.fromarray((norm * 255.0).astype(np.uint8), mode="L").filter(ImageFilter.GaussianBlur(radius=2.5))
    return matte_small.resize((w, h), Image.Resampling.BILINEAR)


def segment_subject_mask(
    image_path: str,
    out_mask_path: str | None = None,
    mode: str = "foreground",
) -> tuple[Image.Image, str]:
    """Segment foreground subject using native macOS Apple Vision CLI, with deterministic NumPy fallback."""
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Image not found: {image_path}")

    im_rgb = _load_transposed_rgb(image_path)
    w, h = im_rgb.size
    mask_im: Image.Image | None = None
    backend = "numpy_saliency"

    vision_bin = ensure_vision_binary()
    if vision_bin:
        tmp_fd, tmp_out = tempfile.mkstemp(suffix=".png", prefix="cel_vmask_")
        os.close(tmp_fd)
        try:
            with heavy_compute_guard("vision_segment_image", studio="celstudio"):
                proc = subprocess.run(
                    [vision_bin, os.path.abspath(image_path), tmp_out, mode],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
            if proc.returncode == 0 and os.path.exists(tmp_out):
                with Image.open(tmp_out) as vm:
                    cand = vm.convert("L")
                    if cand.size != (w, h):
                        cand = cand.resize((w, h), Image.Resampling.BILINEAR)
                    ratio = float((np.asarray(cand) > 96).mean())
                    if 0.008 <= ratio <= 0.94:
                        mask_im = cand
                        backend = f"apple_vision:{mode}"
        except Exception:
            mask_im = None
        finally:
            if os.path.exists(tmp_out):
                try:
                    os.remove(tmp_out)
                except OSError:
                    pass

    if mask_im is None:
        mask_im = _fallback_saliency_mask(im_rgb)

    if out_mask_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_mask_path)), exist_ok=True)
        mask_im.save(out_mask_path, optimize=True)

    return mask_im, backend


def extract_ink_contours(
    im_or_path,
    strength: float = 1.0,
    ink_color: tuple[int, int, int] = (28, 24, 22),
    transparent_bg: bool = True,
) -> Image.Image:
    """Fast vectorized Sobel + Difference-of-Gaussians (XDoG) hand-inked linework matching exact photo geometry."""
    rgb = _load_transposed_rgb(im_or_path)
    gray_im = rgb.convert("L")
    w, h = gray_im.size

    g1 = np.asarray(gray_im.filter(ImageFilter.GaussianBlur(radius=0.8)), dtype=np.float32)
    g2 = np.asarray(gray_im.filter(ImageFilter.GaussianBlur(radius=2.4)), dtype=np.float32)

    # Difference-of-Gaussians valley response (finds fine pen lines & folds)
    dog = np.clip((g2 - g1) * 1.9, 0.0, 255.0)

    # Vectorized Sobel gradient magnitude (structural cliff/silhouette ink)
    gx = np.abs(np.roll(g1, -1, axis=1) - np.roll(g1, 1, axis=1))
    gy = np.abs(np.roll(g1, -1, axis=0) - np.roll(g1, 1, axis=0))
    grad = np.hypot(gx, gy)

    edge_raw = dog * 0.55 + grad * 0.65
    # Noise floor threshold so flat sky/walls stay clean paper instead of muddy speckles
    str_clamped = max(0.1, min(2.0, float(strength)))
    thresh = max(12.0, 28.0 - 8.0 * str_clamped)
    ink_alpha = np.clip((edge_raw - thresh) / 42.0, 0.0, 1.0) ** 1.15
    ink_alpha = np.clip(ink_alpha * str_clamped * 255.0, 0.0, 245.0).astype(np.uint8)

    if transparent_bg:
        out = np.zeros((h, w, 4), dtype=np.uint8)
        out[:, :, 0] = int(ink_color[0])
        out[:, :, 1] = int(ink_color[1])
        out[:, :, 2] = int(ink_color[2])
        out[:, :, 3] = ink_alpha
        return Image.fromarray(out, mode="RGBA")

    # Warm cream background with crisp ink strokes
    a_f = ink_alpha.astype(np.float32) / 255.0
    paper = np.array([252.0, 247.0, 236.0], dtype=np.float32)
    ink = np.array([float(ink_color[0]), float(ink_color[1]), float(ink_color[2])], dtype=np.float32)
    comp = paper[None, None, :] * (1.0 - a_f[:, :, None]) + ink[None, None, :] * a_f[:, :, None]
    out = np.dstack([np.clip(comp, 0, 255).astype(np.uint8), np.full((h, w), 255, dtype=np.uint8)])
    return Image.fromarray(out, mode="RGBA")


def slice_photo_depth_layers(
    image_path: str,
    out_dir: str,
    mode: str = "foreground",
    use_neural_depth: bool = False,
    depth_map_path: str | None = None,
) -> dict:
    """Split a real photo into 3 parallax depth planes (bg, mid, fg) + exact ink contour overlay."""
    os.makedirs(out_dir, exist_ok=True)
    rgb = _load_transposed_rgb(image_path)
    w, h = rgb.size

    mask_path = os.path.join(out_dir, "subject_mask.png")
    subj_mask, backend = segment_subject_mask(image_path, out_mask_path=mask_path, mode=mode)
    subj_soft = subj_mask.filter(ImageFilter.GaussianBlur(radius=max(2.0, min(w, h) * 0.004)))
    subj_arr = np.asarray(subj_soft, dtype=np.float32) / 255.0
    fg_ratio = float((subj_arr > 0.35).mean())

    depth_arr = None
    depth_backend = None
    if use_neural_depth or depth_map_path:
        from engine.neural_depth import estimate_depth_map
        dpath = depth_map_path or os.path.join(out_dir, "depth_map.png")
        if not os.path.exists(dpath):
            dres = estimate_depth_map(image_path, dpath)
            depth_backend = dres.get("backend")
        else:
            depth_backend = "cached"
        depth_map_path = dpath
        with Image.open(dpath) as dim:
            dl = dim.convert("L")
            if dl.size != (w, h):
                dl = dl.resize((w, h), Image.Resampling.BILINEAR)
            depth_arr = np.asarray(dl, dtype=np.float32) / 255.0

    rgb_arr = np.asarray(rgb, dtype=np.float32)

    # 1. Background layer (far mountains / sky with subtle aerial softness so mid/fg pop)
    bg_soft = np.asarray(rgb.filter(ImageFilter.GaussianBlur(radius=0.8)), dtype=np.float32)
    haze = np.array([248.0, 244.0, 236.0], dtype=np.float32)
    bg_arr = bg_soft * 0.94 + haze[None, None, :] * 0.06
    bg_im = Image.fromarray(np.clip(bg_arr, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    bg_path = os.path.join(out_dir, "layer_bg.png")
    bg_im.save(bg_path, optimize=True)

    # 2. Midground layer (true CoreML depth band or terrain/water below sky horizon)
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    if depth_arr is not None:
        mid_alpha = np.clip((depth_arr - 0.30) / 0.16, 0.0, 1.0) * (1.0 - np.clip((depth_arr - 0.62) / 0.14, 0.0, 1.0) * 0.65)
        mid_alpha = np.clip(mid_alpha * (1.0 - subj_arr * 0.85), 0.0, 1.0)
    else:
        horizon_alpha = np.clip((yy - 0.34) / 0.22, 0.0, 1.0)
        mid_alpha = np.broadcast_to(np.clip(horizon_alpha * (1.0 - subj_arr * 0.85), 0.0, 1.0), (h, w))
    mid_out = np.dstack([rgb_arr.astype(np.uint8), (mid_alpha * 255.0).astype(np.uint8)])
    mid_path = os.path.join(out_dir, "layer_mid.png")
    Image.fromarray(mid_out, mode="RGBA").save(mid_path, optimize=True)

    # 3. Foreground layer (CoreML near depth >= 0.62 or Vision subject + ground anchor)
    if depth_arr is not None:
        near_fg = np.clip((depth_arr - 0.62) / 0.14, 0.0, 1.0)
        fg_alpha = np.clip(np.maximum(subj_arr, near_fg), 0.0, 1.0)
    elif fg_ratio < 0.06:
        # Pure landscape photo: anchor near-camera ground/rocks + high saliency peaks into foreground
        ground_band = np.clip((yy - 0.66) / 0.16, 0.0, 1.0)
        fg_alpha = np.clip(np.maximum(subj_arr, ground_band * 0.92), 0.0, 1.0)
        if fg_alpha.ndim == 2 and fg_alpha.shape[1] == 1:
            fg_alpha = np.repeat(fg_alpha, w, axis=1)
    else:
        fg_alpha = subj_arr
    # Zero RGB on invisible pixels so scaling/parallax never leaks fringing
    fg_rgb = np.where((fg_alpha > 0.02)[:, :, None], rgb_arr, 0.0)
    fg_out = np.dstack([fg_rgb.astype(np.uint8), (np.clip(fg_alpha, 0.0, 1.0) * 255.0).astype(np.uint8)])
    fg_path = os.path.join(out_dir, "layer_fg.png")
    Image.fromarray(fg_out, mode="RGBA").save(fg_path, optimize=True)

    # 4. Geometry-locked Ink Contour Overlay (multiply-ready RGBA)
    ink_im = extract_ink_contours(rgb, strength=1.0, transparent_bg=True)
    ink_path = os.path.join(out_dir, "layer_ink.png")
    ink_im.save(ink_path, optimize=True)

    res = {
        "ok": True,
        "backend": backend,
        "width": w,
        "height": h,
        "fgRatio": round(fg_ratio, 4),
        "subjectMask": mask_path,
        "layerBg": bg_path,
        "layerMid": mid_path,
        "layerFg": fg_path,
        "layerInk": ink_path,
    }
    if depth_map_path:
        res["depthMap"] = depth_map_path
        res["depthBackend"] = depth_backend
    return res
