"""CelStudio v9.0 Neural Depth Engine: CoreML Depth Anything V2 + 3D Depth Parallax & Bokeh."""

import os
import subprocess
import sys
import numpy as np
from PIL import Image, ImageFilter

from pathlib import Path

from engine.studio_fabric import heavy_compute_guard

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _candidate_roots(root: str | None = None) -> list[str]:
    """Return deduplicated candidate runtime roots in lookup priority order."""
    raw: list[str] = []
    if root:
        raw.append(str(root))
    raw.append(ENGINE_ROOT)
    lib_dir = os.environ.get("STUDIO_LIBRARY_DIR", "").strip()
    if lib_dir:
        raw.append(str(Path(lib_dir).expanduser().resolve().parent))
    raw.append(os.path.expanduser("~/CelStudio"))
    seen: set[str] = set()
    out: list[str] = []
    for entry in raw:
        norm = os.path.abspath(os.path.expanduser(entry))
        if norm not in seen and os.path.isdir(norm):
            seen.add(norm)
            out.append(norm)
    return out


def ensure_depth_binary(root: str | None = None) -> str | None:
    """Return compiled bin/depth_anything path, compiling scripts/depth_anything.swift on macOS if missing/stale."""
    bases = _candidate_roots(root)
    for b in bases:
        bin_p = os.path.join(b, "bin", "depth_anything")
        swift_p = os.path.join(b, "scripts", "depth_anything.swift")
        if os.path.exists(bin_p) and os.access(bin_p, os.X_OK):
            if not os.path.exists(swift_p) or os.path.getmtime(bin_p) >= os.path.getmtime(swift_p):
                return bin_p
    if sys.platform != "darwin":
        return None
    for b in bases:
        swift_p = os.path.join(b, "scripts", "depth_anything.swift")
        if os.path.exists(swift_p):
            bin_p = os.path.join(b, "bin", "depth_anything")
            os.makedirs(os.path.dirname(bin_p), exist_ok=True)
            proc = subprocess.run(
                [
                    "swiftc", "-O", swift_p, "-o", bin_p,
                    "-framework", "CoreML", "-framework", "Vision",
                    "-framework", "CoreImage", "-framework", "AppKit",
                ],
                capture_output=True, text=True, timeout=120,
            )
            if proc.returncode == 0 and os.path.exists(bin_p):
                os.chmod(bin_p, 0o755)
                return bin_p
    return None


def find_depth_model(root: str | None = None) -> str | None:
    """Locate compiled CoreML DepthAnythingV2SmallF16 (.mlmodelc or .mlpackage)."""
    env_dir = os.environ.get("CELSTUDIO_MODELS_DIR")
    if env_dir and os.path.isdir(env_dir):
        for name in ("DepthAnythingV2SmallF16.mlmodelc", "DepthAnythingV2SmallF16.mlpackage"):
            cand = os.path.join(env_dir, name)
            if os.path.exists(cand):
                return cand
    for b in _candidate_roots(root):
        for name in ("DepthAnythingV2SmallF16.mlmodelc", "DepthAnythingV2SmallF16.mlpackage"):
            cand = os.path.join(b, "models", name)
            if os.path.exists(cand):
                return cand
    return None


def _monocular_gradient_fallback(rgb_im: Image.Image) -> Image.Image:
    """Deterministic fallback depth estimate (bottom-near + local luminance contrast) when CoreML is absent."""
    w, h = rgb_im.size
    arr = np.asarray(rgb_im.convert("L"), dtype=np.float32) / 255.0
    yy = np.linspace(0.05, 0.92, h, dtype=np.float32)[:, None]
    edges = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :])) + np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
    depth = np.clip(yy * 0.78 + np.clip(edges * 1.8, 0.0, 0.22), 0.0, 1.0)
    u8 = np.clip(depth * 255.0, 0, 255).astype(np.uint8)
    return Image.fromarray(u8, mode="L").filter(ImageFilter.GaussianBlur(radius=max(2.0, min(w, h) * 0.01)))


def estimate_depth_map(image_path: str, out_path: str, root: str | None = None) -> dict:
    """Run CoreML Depth Anything V2 (or clean fallback) to generate an 8-bit 255=near..0=far depth PNG."""
    if not image_path or not os.path.exists(image_path):
        raise FileNotFoundError(f"Input image not found: {image_path}")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    bin_p = ensure_depth_binary(root)
    model_p = find_depth_model(root)
    backend = "monocular_gradient_fallback"

    if bin_p and model_p:
        with heavy_compute_guard("depth_anything_v2", studio="celstudio"):
            proc = subprocess.run(
                [bin_p, image_path, out_path, model_p],
                capture_output=True, text=True, timeout=60,
            )
            if proc.returncode == 0 and os.path.exists(out_path):
                backend = "coreml_depth_anything_v2"

    if backend != "coreml_depth_anything_v2":
        with Image.open(image_path) as src:
            fb = _monocular_gradient_fallback(src.convert("RGB"))
            fb.save(out_path, optimize=True)

    with Image.open(out_path) as dim:
        d_arr = np.asarray(dim.convert("L"), dtype=np.uint8)
        w, h = dim.size
    return {
        "ok": True,
        "depthPath": out_path,
        "backend": backend,
        "width": w,
        "height": h,
        "minDepth": int(d_arr.min()),
        "maxDepth": int(d_arr.max()),
        "nearRatio": round(float((d_arr >= 160).mean()), 4),
    }


def render_depth_parallax_frame(
    rgb_im: Image.Image,
    depth_im: Image.Image,
    shift_x: float = 0.0,
    shift_y: float = 0.0,
    focus_depth: float = 0.55,
    max_shift_px: float = 28.0,
) -> Image.Image:
    """Fast vectorized 2.5D neural depth warp with automatic overscan so zero black borders appear."""
    w, h = rgb_im.size
    if (abs(shift_x) < 1e-4 and abs(shift_y) < 1e-4) or max_shift_px <= 0.1:
        return rgb_im

    sx = max(-1.0, min(1.0, float(shift_x))) * float(max_shift_px)
    sy = max(-1.0, min(1.0, float(shift_y))) * float(max_shift_px)

    if depth_im.size != (w, h):
        depth_im = depth_im.resize((w, h), Image.Resampling.BILINEAR)

    # Smooth sharp depth discontinuities slightly to avoid jagged edge-tearing on silhouettes
    blur_r = max(1.5, min(6.0, min(w, h) * 0.004))
    depth_smooth = depth_im.convert("L").filter(ImageFilter.GaussianBlur(radius=blur_r))

    d = (np.asarray(depth_smooth, dtype=np.float32) / 255.0) - float(focus_depth)
    d = np.clip(d * 1.45, -1.0, 1.0)

    # Mild overscan zoom around image center to hide opposite-direction edge reveals cleanly
    pad_frac = min(0.14, (abs(sx) / max(1, w) + abs(sy) / max(1, h)) * 0.90 + 0.015)
    zoom = 1.0 / max(0.84, 1.0 - pad_frac)

    gx = np.linspace(0.0, w - 1.0, w, dtype=np.float32)[None, :]
    gy = np.linspace(0.0, h - 1.0, h, dtype=np.float32)[:, None]

    cx, cy = (w - 1.0) * 0.5, (h - 1.0) * 0.5
    src_xf = np.clip(cx + (gx - cx) / zoom - sx * d, 0.0, w - 1.001)
    src_yf = np.clip(cy + (gy - cy) / zoom - sy * d, 0.0, h - 1.001)

    # Vectorized bilinear interpolation for sub-pixel smooth 2.5D motion (zero nearest-neighbor stair-stepping)
    x0 = np.floor(src_xf).astype(np.int32)
    y0 = np.floor(src_yf).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = (src_xf - x0)[:, :, None]
    fy = (src_yf - y0)[:, :, None]

    arr = np.asarray(rgb_im, dtype=np.float32)
    c00 = arr[y0, x0]
    c10 = arr[y0, x1]
    c01 = arr[y1, x0]
    c11 = arr[y1, x1]
    top = c00 * (1.0 - fx) + c10 * fx
    bot = c01 * (1.0 - fx) + c11 * fx
    warped = np.clip(top * (1.0 - fy) + bot * fy, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(warped, mode=rgb_im.mode)


def apply_depth_aware_bokeh(
    rgb_im: Image.Image,
    depth_im: Image.Image,
    focus_depth: float = 0.65,
    blur_radius: float = 8.0,
    focus_band: float = 0.16,
) -> Image.Image:
    """CPU fallback depth-of-field bokeh (3-band smooth Gaussian blend centered at focus_depth)."""
    rad = max(0.0, float(blur_radius))
    if rad < 0.35:
        return rgb_im
    w, h = rgb_im.size
    if depth_im.size != (w, h):
        depth_im = depth_im.resize((w, h), Image.Resampling.BILINEAR)

    d = np.asarray(depth_im.convert("L"), dtype=np.float32) / 255.0
    dist = np.clip((np.abs(d - float(focus_depth)) - float(focus_band)) / max(0.1, 1.0 - float(focus_band)), 0.0, 1.0)
    alpha = (dist[:, :, None] ** 1.15)

    has_alpha = (rgb_im.mode == "RGBA")
    rgb_src = rgb_im.convert("RGB")
    blurred = rgb_src.filter(ImageFilter.GaussianBlur(radius=rad))

    arr_sharp = np.asarray(rgb_src, dtype=np.float32)
    arr_blur = np.asarray(blurred, dtype=np.float32)
    out_rgb = np.clip(arr_sharp * (1.0 - alpha) + arr_blur * alpha, 0, 255).astype(np.uint8)
    out_im = Image.fromarray(out_rgb, mode="RGB")
    if has_alpha:
        out_im = out_im.convert("RGBA")
        out_im.putalpha(rgb_im.getchannel("A"))
    return out_im
