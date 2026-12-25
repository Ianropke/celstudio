"""CelStudio Composable Material & Signal-Processing Engine (local-first, alpha-safe).

Every operator transforms an RGBA/RGB image deterministically on CPU (Pillow + vectorized NumPy),
preserving alpha channels so materials can be applied independently to FG cutouts, BG plates,
or full-frame compositions, and morphed or swapped on musical beats.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

from engine.depth_matte import extract_ink_contours
from engine.motion import apply_line_boil
from engine.sketch_fusion import (
    blend_rgba,
    get_watercolor_bleed_noise,
    stylize_photo_watercolor,
)
from engine.spiderverse import apply_spiderverse_grade

_FISHEYE_GRID_CACHE: dict[tuple[int, int, float], tuple[np.ndarray, np.ndarray]] = {}
_HATCH_CACHE: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray]] = {}
_HALFTONE_DIST_CACHE: dict[tuple[int, int, int, float], np.ndarray] = {}

TIME_VARYING_OPS = {"vhs_pal", "film_16mm", "graphic_backdrop", "digital_glitch", "night_vision_ir"}

_THERMAL_LUT_CACHE: dict[str, np.ndarray] = {}


def _parse_hex_rgb(val: Any, default: tuple[int, int, int] = (20, 20, 24)) -> tuple[int, int, int]:
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        return (int(val[0]), int(val[1]), int(val[2]))
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def _rgb_to_hue_sat(rgb_norm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized hue (0..360 deg) and saturation (0..1) from float32 RGB in [0, 1]."""
    r, g, b = rgb_norm[:, :, 0], rgb_norm[:, :, 1], rgb_norm[:, :, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-5, delta / np.maximum(1e-5, cmax), 0.0)

    hue = np.zeros_like(cmax)
    nz = delta > 1e-5
    r_m = nz & (cmax == r)
    g_m = nz & (cmax == g) & (~r_m)
    b_m = nz & (~r_m) & (~g_m)
    hue[r_m] = (60.0 * (((g[r_m] - b[r_m]) / delta[r_m]) % 6.0))
    hue[g_m] = (60.0 * (((b[g_m] - r[g_m]) / delta[g_m]) + 2.0))
    hue[b_m] = (60.0 * (((r[b_m] - g[b_m]) / delta[b_m]) + 4.0))
    return hue % 360.0, sat


def _get_hatch_fields(w: int, h: int, spacing: int = 7) -> tuple[np.ndarray, np.ndarray]:
    sp = max(4, min(20, int(spacing)))
    key = (w, h, sp)
    cached = _HATCH_CACHE.get(key)
    if cached is not None:
        return cached
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Two crossed hand-drawn graphite stroke angles (~42 deg & ~-34 deg) with gentle organic wave
    wob = np.sin(yy * 0.035 + xx * 0.015) * 1.4
    d1 = np.abs(np.sin((xx * 0.74 + yy * 0.67 + wob) * (math.pi / sp)))
    d2 = np.abs(np.sin((xx * 0.83 - yy * 0.56 - wob * 0.8) * (math.pi / (sp * 1.15))))
    stroke1 = np.clip((0.26 - d1) / 0.22, 0.0, 1.0).astype(np.float32)
    stroke2 = np.clip((0.22 - d2) / 0.20, 0.0, 1.0).astype(np.float32)
    if len(_HATCH_CACHE) > 8:
        _HATCH_CACHE.clear()
    _HATCH_CACHE[key] = (stroke1, stroke2)
    return stroke1, stroke2


def apply_pencil_sketch(
    im: Image.Image,
    *,
    ink_strength: float = 1.15,
    hatch: float = 0.65,
    paper_color: Any = "#F9F5EC",
    ink_color: Any = "#22201E",
    color_bleed: float = 0.0,
    hatch_spacing: int = 7,
    line_boil: dict[str, Any] | bool | None = None,
    t_ms: float = 0.0,
    seed: int = 17,
) -> Image.Image:
    """Take On Me style hand-drawn graphite/pencil rotoscoping with cross-hatching & optional line-boil."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    w, h = rgb.size

    gray = np.asarray(rgb.convert("L"), dtype=np.float32) / 255.0
    paper = np.array(_parse_hex_rgb(paper_color, (249, 245, 236)), dtype=np.float32)
    ink = np.array(_parse_hex_rgb(ink_color, (34, 32, 30)), dtype=np.float32)

    # Subtle paper tooth
    tooth = get_watercolor_bleed_noise(w, h, seed=seed + 31)
    paper_field = paper[None, None, :] * (0.94 + 0.08 * tooth[:, :, None])

    # Cross-hatched graphite shading driven by shadow depth
    h_amt = max(0.0, min(1.0, float(hatch)))
    if h_amt > 0.01:
        s1, s2 = _get_hatch_fields(w, h, spacing=hatch_spacing)
        mid_shadow = np.clip((0.70 - gray) / 0.45, 0.0, 1.0)
        deep_shadow = np.clip((0.40 - gray) / 0.35, 0.0, 1.0)
        graphite = np.clip((s1 * mid_shadow * 0.72 + s2 * deep_shadow * 0.68 + deep_shadow * 0.28) * h_amt, 0.0, 0.92)
    else:
        graphite = np.zeros((h, w), dtype=np.float32)

    # XDoG + Sobel pencil contour lines
    contours = extract_ink_contours(rgb, strength=max(0.2, min(2.0, float(ink_strength))), ink_color=tuple(int(c) for c in ink), transparent_bg=True)
    contour_a = np.asarray(contours.getchannel("A"), dtype=np.float32) / 255.0

    stroke_total = np.clip(np.maximum(contour_a, graphite * 0.85) + contour_a * graphite * 0.2, 0.0, 0.98)
    comp = paper_field * (1.0 - stroke_total[:, :, None]) + ink[None, None, :] * stroke_total[:, :, None]

    # Optional subtle colored-pencil bleed
    cb = max(0.0, min(1.0, float(color_bleed)))
    if cb > 0.01:
        src_arr = np.asarray(rgb, dtype=np.float32)
        comp = comp * (1.0 - cb) + (comp * (src_arr / 255.0 * 0.85 + 0.20)) * cb

    out = Image.fromarray(np.clip(comp, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)

    if line_boil:
        if isinstance(line_boil, bool):
            out = apply_line_boil(out, t_ms, amp=1.8, fps=10.0, seed=seed)
        else:
            out = apply_line_boil(
                out,
                t_ms,
                amp=float(line_boil.get("amp", 1.8)),
                fps=float(line_boil.get("fps", 10.0)),
                seed=int(line_boil.get("seed", seed)),
            )
    return out


def apply_xerox(
    im: Image.Image,
    *,
    threshold: float = 0.50,
    contrast: float = 2.6,
    speckle: float = 0.14,
    dark_color: Any = "#101012",
    light_color: Any = "#EFECE4",
    seed: int = 19,
) -> Image.Image:
    """1980s Post-Punk / Zine high-contrast photocopy look with toner speckle."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    gray = np.asarray(rgba.convert("L"), dtype=np.float32) / 255.0
    h, w = gray.shape

    # Local adaptive contrast lift so faces stay readable under crushed Xerox blacks
    local_mean = np.asarray(rgba.convert("L").filter(ImageFilter.GaussianBlur(radius=max(6.0, min(w, h) * 0.025))), dtype=np.float32) / 255.0
    detail = gray + (gray - local_mean) * 0.55

    # Sharp S-curve around threshold
    k = max(1.0, float(contrast)) * 6.0
    th = max(0.1, min(0.9, float(threshold)))
    toned = 1.0 / (1.0 + np.exp(-k * (detail - th)))

    if float(speckle) > 0.005:
        rng = np.random.default_rng(int(seed) & 0xFFFFFFFF)
        sp = rng.normal(0.0, float(speckle), size=(h, w)).astype(np.float32)
        toned = np.clip(toned + sp, 0.0, 1.0)

    dark = np.array(_parse_hex_rgb(dark_color, (16, 16, 18)), dtype=np.float32)
    light = np.array(_parse_hex_rgb(light_color, (239, 236, 228)), dtype=np.float32)
    rgb = dark[None, None, :] * (1.0 - toned[:, :, None]) + light[None, None, :] * toned[:, :, None]
    out = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def apply_halftone_mono(
    im: Image.Image,
    *,
    dot_size: int = 8,
    angle_deg: float = 45.0,
    strength: float = 0.85,
    paper_color: Any = "#F2EDE2",
    ink_color: Any = "#141416",
    preserve_color: bool = False,
) -> Image.Image:
    """Monochrome newspaper / zine rotated halftone dot screen."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    w, h = rgb.size
    step = max(4, min(28, int(dot_size)))
    ang = float(angle_deg)

    key = (w, h, step, round(ang, 1))
    dist = _HALFTONE_DIST_CACHE.get(key)
    if dist is None:
        rad = math.radians(ang)
        ca, sa = math.cos(rad), math.sin(rad)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        rx = xx * ca + yy * sa
        ry = -xx * sa + yy * ca
        u = ((rx % step) / float(step)) - 0.5
        v = ((ry % step) / float(step)) - 0.5
        dist = np.sqrt(u * u + v * v).astype(np.float32)
        if len(_HALFTONE_DIST_CACHE) > 8:
            _HALFTONE_DIST_CACHE.clear()
        _HALFTONE_DIST_CACHE[key] = dist

    lum = np.asarray(rgb.convert("L"), dtype=np.float32) / 255.0
    # Soft anti-aliased dot threshold: darker luma => larger ink dot
    dot_rad = np.clip((1.0 - lum) * 0.68, 0.0, 0.68)
    dot_ink = np.clip((dot_rad - dist) / 0.10 + 0.5, 0.0, 1.0)
    st = max(0.0, min(1.0, float(strength)))

    if preserve_color:
        arr = np.asarray(rgb, dtype=np.float32)
        ink = np.array(_parse_hex_rgb(ink_color, (20, 20, 22)), dtype=np.float32)
        comp = arr * (1.0 - st * 0.65 * dot_ink[:, :, None]) + ink[None, None, :] * (st * 0.65 * dot_ink[:, :, None])
    else:
        paper = np.array(_parse_hex_rgb(paper_color, (242, 237, 226)), dtype=np.float32)
        ink = np.array(_parse_hex_rgb(ink_color, (20, 20, 22)), dtype=np.float32)
        screen_rgb = paper[None, None, :] * (1.0 - dot_ink[:, :, None]) + ink[None, None, :] * dot_ink[:, :, None]
        gray_rgb = np.repeat((lum * 255.0)[:, :, None], 3, axis=2)
        comp = gray_rgb * (1.0 - st) + screen_rgb * st

    out = Image.fromarray(np.clip(comp, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def apply_duotone_accent(
    im: Image.Image,
    *,
    shadow_color: Any = "#121216",
    highlight_color: Any = "#F3EFE6",
    accent_color: Any = "#E61E3C",
    accent_mode: str = "highlights",
    accent_hue_deg: float = 0.0,
    accent_tolerance: float = 35.0,
    accent_strength: float = 0.85,
    contrast: float = 1.25,
) -> Image.Image:
    """High-contrast B&W / duotone with one sharp graphic accent color (80s UK Post-Punk / Sin City style)."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    rgb = ImageEnhance.Contrast(rgba.convert("RGB")).enhance(max(0.5, min(2.5, float(contrast))))
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    lum = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2])[:, :, None]

    sh = np.array(_parse_hex_rgb(shadow_color, (18, 18, 22)), dtype=np.float32)
    hi = np.array(_parse_hex_rgb(highlight_color, (243, 239, 230)), dtype=np.float32)
    acc = np.array(_parse_hex_rgb(accent_color, (230, 30, 60)), dtype=np.float32)

    base = sh[None, None, :] * (1.0 - lum) + hi[None, None, :] * lum
    mode = str(accent_mode or "highlights").strip().lower()
    st = max(0.0, min(1.0, float(accent_strength)))

    if mode == "preserve_hue":
        hue, sat = _rgb_to_hue_sat(arr)
        target_h = float(accent_hue_deg) % 360.0
        dh = np.minimum(np.abs(hue - target_h), 360.0 - np.abs(hue - target_h))
        tol = max(8.0, float(accent_tolerance))
        h_mask = np.clip(1.0 - dh / tol, 0.0, 1.0) * np.clip((sat - 0.18) / 0.30, 0.0, 1.0)
        # Boost preserved hue strongly toward vivid accent
        vivid = arr * 255.0 * 0.45 + acc[None, None, :] * 0.55
        comp = base * (1.0 - h_mask[:, :, None] * st) + vivid * (h_mask[:, :, None] * st)
    elif mode == "tint_edges":
        edges = np.asarray(extract_ink_contours(rgb, strength=1.2, transparent_bg=True).getchannel("A"), dtype=np.float32) / 255.0
        comp = base * (1.0 - edges[:, :, None] * st) + acc[None, None, :] * (edges[:, :, None] * st)
    else:
        # "highlights" / "midtones": inject bold accent tint into upper-mid tones
        band = np.clip(1.0 - np.abs(lum[:, :, 0] - 0.65) / 0.30, 0.0, 1.0)
        comp = base * (1.0 - band[:, :, None] * st * 0.72) + acc[None, None, :] * (band[:, :, None] * st * 0.72)

    out = Image.fromarray(np.clip(comp, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def apply_vhs_pal(
    im: Image.Image,
    *,
    t_ms: float = 0.0,
    scanlines: float = 0.26,
    chroma_shift_px: int = 5,
    jitter_px: float = 3.0,
    noise: float = 0.06,
    head_switch: float = 0.045,
    seed: int = 1984,
) -> Image.Image:
    """Analog 1980s PAL/VHS signal treatment: scanlines, chroma bleed/shift, line jitter & head-switching band."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    arr = np.asarray(rgba.convert("RGB"), dtype=np.float32)
    h, w, _ = arr.shape
    frame_seed = (int(seed) + int(math.floor(float(t_ms) / 33.333))) & 0xFFFFFFFF
    rng = np.random.default_rng(frame_seed)

    # 1. PAL chroma horizontal bleed & delay (blur R-Y and B-Y, shift chroma right)
    luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    cb = arr[:, :, 2] - luma
    cr = arr[:, :, 0] - luma
    cs = int(chroma_shift_px)
    if cs != 0:
        # Subsample chroma horizontally (classic PAL/VHS bandwidth loss) + shift
        cw = max(16, w // 4)
        cb_im = Image.fromarray(np.clip(cb + 128.0, 0, 255).astype(np.uint8), mode="L").resize((cw, h), Image.Resampling.BILINEAR).resize((w, h), Image.Resampling.BILINEAR)
        cr_im = Image.fromarray(np.clip(cr + 128.0, 0, 255).astype(np.uint8), mode="L").resize((cw, h), Image.Resampling.BILINEAR).resize((w, h), Image.Resampling.BILINEAR)
        cb_s = np.roll(np.asarray(cb_im, dtype=np.float32) - 128.0, shift=cs, axis=1)
        cr_s = np.roll(np.asarray(cr_im, dtype=np.float32) - 128.0, shift=-cs, axis=1)
        r = luma + cr_s
        b = luma + cb_s
        g = (luma - 0.299 * r - 0.114 * b) / 0.587
        arr = np.stack([r, g, b], axis=2)

    # 2. Horizontal tape tracking jitter (occasional glitch bands)
    if float(jitter_px) > 0.2:
        n_bands = rng.integers(2, 6)
        for _ in range(int(n_bands)):
            y0 = int(rng.integers(0, max(1, h - 16)))
            bh = int(rng.integers(3, max(6, h // 45)))
            dx = int(round(rng.uniform(-float(jitter_px) * 2.2, float(jitter_px) * 2.2)))
            if dx != 0:
                arr[y0 : min(h, y0 + bh)] = np.roll(arr[y0 : min(h, y0 + bh)], shift=dx, axis=1)

    # 3. Bottom VHS head-switching noise strip
    hs = max(0.0, min(0.12, float(head_switch)))
    if hs > 0.005:
        hs_rows = max(4, int(round(h * hs)))
        y_hs = h - hs_rows
        for r_idx in range(y_hs, h):
            dx = int(rng.integers(-18, 19))
            arr[r_idx] = np.roll(arr[r_idx], shift=dx, axis=0)
        arr[y_hs:h] += rng.normal(0.0, 32.0, size=(hs_rows, w, 1)).astype(np.float32)

    # 4. Scanlines (alternating dark rows)
    sl = max(0.0, min(0.75, float(scanlines)))
    if sl > 0.01:
        row_mask = np.ones((h, 1, 1), dtype=np.float32)
        row_mask[1::3] = 1.0 - sl
        row_mask[2::3] = 1.0 - sl * 0.45
        arr = arr * row_mask

    # 5. Analog tape snow/grain
    ns = max(0.0, min(0.25, float(noise)))
    if ns > 0.002:
        gh, gw = max(2, h // 2), max(2, w // 2)
        g_half = rng.normal(0.0, 255.0 * ns, size=(gh, gw, 1)).astype(np.float32)
        arr = arr + np.repeat(np.repeat(g_half, 2, axis=0), 2, axis=1)[:h, :w, :]

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def apply_film_16mm(
    im: Image.Image,
    *,
    t_ms: float = 0.0,
    grain: float = 0.065,
    shadow_lift: float = 0.075,
    halation: float = 0.22,
    contrast: float = 1.18,
    saturation: float = 0.78,
    scratches: float = 0.35,
    weave_px: float = 2.0,
    seed: int = 1993,
) -> Image.Image:
    """Gritty 1990s 16mm celluloid look (Wu-Tang / dark hip-hop): heavy grain, halation, scratches & gate-weave."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    rgb = ImageEnhance.Contrast(rgb).enhance(max(0.5, min(2.2, float(contrast))))
    rgb = ImageEnhance.Color(rgb).enhance(max(0.0, min(2.0, float(saturation))))
    arr = np.asarray(rgb, dtype=np.float32)
    h, w, _ = arr.shape
    frame_idx = int(math.floor(float(t_ms) / 41.667))  # 24fps film cadence
    rng = np.random.default_rng((int(seed) + frame_idx * 131) & 0xFFFFFFFF)

    # Gritty olive-amber dark 16mm split-tone
    luma = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]) / 255.0
    w_sh = np.clip((0.52 - luma) / 0.52, 0.0, 1.0)[:, :, None]
    w_hi = np.clip((luma - 0.50) / 0.50, 0.0, 1.0)[:, :, None]
    sh_t = np.array([0.88, 0.94, 0.84], dtype=np.float32)
    hi_t = np.array([1.14, 1.03, 0.86], dtype=np.float32)
    arr = arr * (1.0 + 0.55 * (w_sh * (sh_t - 1.0) + w_hi * (hi_t - 1.0)))

    # Matte lifted black floor
    sl = max(0.0, min(0.22, float(shadow_lift)))
    if sl > 0.002:
        norm = np.clip(arr / 255.0, 0.0, 1.0)
        arr = arr + (sl * 255.0) * ((1.0 - norm) ** 2.2)

    # Red-amber film halation on bright highlights
    hal = max(0.0, min(0.6, float(halation)))
    if hal > 0.01:
        bright = np.clip((arr - 180.0) / 75.0, 0.0, 1.0) * arr
        bw, bh = max(2, w // 4), max(2, h // 4)
        gl = Image.fromarray(np.clip(bright, 0, 255).astype(np.uint8), mode="RGB")
        gl = gl.resize((bw, bh), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=7.0)).resize((w, h), Image.Resampling.BILINEAR)
        gl_arr = np.asarray(gl, dtype=np.float32)
        gl_arr[:, :, 0] *= 1.35
        gl_arr[:, :, 1] *= 0.80
        gl_arr[:, :, 2] *= 0.55
        arr = arr + hal * gl_arr

    # Heavy coarse 16mm grain
    gr = max(0.0, min(0.22, float(grain)))
    if gr > 0.002:
        gh, gw = max(2, h // 2), max(2, w // 2)
        gn = rng.normal(0.0, 255.0 * gr, size=(gh, gw, 1)).astype(np.float32)
        arr = arr + np.repeat(np.repeat(gn, 2, axis=0), 2, axis=1)[:h, :w, :]

    # Gate weave (1-2px organic film gate shift)
    wv = float(weave_px)
    if wv > 0.2:
        dx = int(round(rng.uniform(-wv, wv)))
        dy = int(round(rng.uniform(-wv * 0.7, wv * 0.7)))
        if dx != 0:
            arr = np.roll(arr, shift=dx, axis=1)
        if dy != 0:
            arr = np.roll(arr, shift=dy, axis=0)

    out_im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")

    # Vertical hairline scratches & dust specks
    sc = max(0.0, min(1.0, float(scratches)))
    if sc > 0.05:
        d = ImageDraw.Draw(out_im)
        if rng.random() < sc * 0.85:
            sx = int(rng.integers(int(w * 0.08), int(w * 0.92)))
            col = (235, 228, 210, int(65 + 75 * sc)) if rng.random() < 0.6 else (18, 16, 14, int(90 * sc))
            d.line([(sx, 0), (sx + int(rng.integers(-3, 4)), h)], fill=col, width=1)
        n_dust = int(round(sc * 8))
        for _ in range(n_dust):
            dx = int(rng.integers(0, w))
            dy = int(rng.integers(0, h))
            r = int(rng.integers(1, 4))
            d.ellipse((dx - r, dy - r, dx + r, dy + r), fill=(240, 232, 214, int(110 * sc)))

    out_im.putalpha(alpha)
    return out_im


def apply_fisheye(
    im: Image.Image,
    *,
    strength: float = 0.45,
    vignette_ring: bool = False,
) -> Image.Image:
    """Fast cached radial barrel / fisheye distortion (1990s hip-hop / skate-cam lens)."""
    st = max(-0.5, min(1.2, float(strength)))
    if abs(st) < 0.01:
        return im
    rgba = im.convert("RGBA")
    w, h = rgba.size
    key = (w, h, round(st, 3))
    grid = _FISHEYE_GRID_CACHE.get(key)
    if grid is None:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = (w - 1.0) * 0.5, (h - 1.0) * 0.5
        rad_norm = max(1.0, math.hypot(cx, cy))
        nx = (xx - cx) / rad_norm
        ny = (yy - cy) / rad_norm
        r2 = nx * nx + ny * ny
        # Barrel distortion mapping dst -> src with automatic overscan zoom to keep full coverage
        zoom = 1.0 + max(0.0, st) * 0.48
        factor = (1.0 + st * r2) / zoom
        sx = np.clip(cx + nx * factor * rad_norm, 0.0, w - 1.001)
        sy = np.clip(cy + ny * factor * rad_norm, 0.0, h - 1.001)
        if len(_FISHEYE_GRID_CACHE) > 8:
            _FISHEYE_GRID_CACHE.clear()
        _FISHEYE_GRID_CACHE[key] = (sx, sy)
        grid = (sx, sy)

    sx, sy = grid
    x0 = np.floor(sx).astype(np.int32)
    y0 = np.floor(sy).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = (sx - x0)[:, :, None]
    fy = (sy - y0)[:, :, None]

    arr = np.asarray(rgba, dtype=np.float32)
    top = arr[y0, x0] * (1.0 - fx) + arr[y0, x1] * fx
    bot = arr[y1, x0] * (1.0 - fx) + arr[y1, x1] * fx
    warped = top * (1.0 - fy) + bot * fy

    if vignette_ring:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        nx = (xx / max(1.0, w - 1.0)) * 2.0 - 1.0
        ny = (yy / max(1.0, h - 1.0)) * 2.0 - 1.0
        r = np.sqrt(nx * nx + ny * ny)
        ring = np.clip((1.28 - r) / 0.25, 0.0, 1.0)[:, :, None]
        warped[:, :, :3] *= ring

    return Image.fromarray(np.clip(warped, 0, 255).astype(np.uint8), mode="RGBA")


def apply_cutout_sticker(
    im: Image.Image,
    *,
    stroke_px: int = 12,
    stroke_color: Any = "#FFFFFF",
    shadow_dx: int = 14,
    shadow_dy: int = 14,
    shadow_color: Any = "#141418",
    shadow_opacity: float = 0.75,
) -> Image.Image:
    """Add crisp graphic sticker outline + offset pop shadow around an RGBA subject cutout."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    ext = alpha.getextrema()
    if not ext or ext[0] >= 250:
        return rgba  # Opaque full-frame image; nothing to outline

    w, h = rgba.size
    sp = max(0, min(40, int(stroke_px)))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    # Optional hard pop drop-shadow
    if abs(int(shadow_dx)) > 0 or abs(int(shadow_dy)) > 0:
        sc = _parse_hex_rgb(shadow_color, (20, 20, 24))
        sh_a = alpha.point(lambda v: int(v * max(0.0, min(1.0, float(shadow_opacity)))))
        sh = Image.new("RGBA", (w, h), (*sc, 0))
        sh.putalpha(sh_a)
        out.alpha_composite(sh, (int(shadow_dx), int(shadow_dy)))

    # Dilated crisp sticker stroke
    if sp > 0:
        k = sp * 2 + 1
        dil = alpha.filter(ImageFilter.MaxFilter(size=min(41, k if k % 2 == 1 else k + 1)))
        col = _parse_hex_rgb(stroke_color, (255, 255, 255))
        stroke_im = Image.new("RGBA", (w, h), (*col, 0))
        stroke_im.putalpha(dil)
        out.alpha_composite(stroke_im)

    out.alpha_composite(rgba)
    return out


def render_graphic_backdrop(
    w: int,
    h: int,
    *,
    mode: str = "sunburst",
    colors: list[Any] | None = None,
    t_ms: float = 0.0,
    speed: float = 1.0,
    beat_ctx: dict[str, Any] | None = None,
    cycle_on_beat: bool = True,
) -> Image.Image:
    """Procedural high-energy graphic world backdrop (maximalist pop, zine, psychedelic, kinetic)."""
    palette_raw = colors or ["#FF2E93", "#FFD84D", "#00E5FF", "#6B2BFF"]
    palette = [_parse_hex_rgb(c) for c in palette_raw]
    if len(palette) < 2:
        palette.append((255, 216, 77))

    b_idx = int((beat_ctx or {}).get("beatIndex", -1))
    b_phase = float((beat_ctx or {}).get("beatPhase", 0.0))
    shift = (b_idx % len(palette)) if (cycle_on_beat and b_idx >= 0) else 0
    c0 = np.array(palette[shift % len(palette)], dtype=np.float32)
    c1 = np.array(palette[(shift + 1) % len(palette)], dtype=np.float32)
    c2 = np.array(palette[(shift + 2) % len(palette)], dtype=np.float32)

    t_s = (float(t_ms) / 1000.0) * float(speed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = (xx / max(1.0, w - 1.0)) * 2.0 - 1.0
    ny = (yy / max(1.0, h - 1.0)) * 2.0 - 1.0
    m = str(mode or "sunburst").strip().lower()

    if m == "solid":
        arr = np.broadcast_to(c0[None, None, :], (h, w, 3)).copy()
    elif m == "gradient":
        ang = t_s * 0.8
        u = np.clip((nx * math.cos(ang) + ny * math.sin(ang)) * 0.5 + 0.5, 0.0, 1.0)[:, :, None]
        arr = c0[None, None, :] * (1.0 - u) + c1[None, None, :] * u
    elif m == "stripes":
        stripe = np.sin((nx * 6.0 + ny * 3.0 + t_s * 3.2) * math.pi)
        w0 = (stripe > 0).astype(np.float32)[:, :, None]
        arr = c0[None, None, :] * w0 + c1[None, None, :] * (1.0 - w0)
    elif m == "checker":
        cell = max(32, min(w, h) // 10)
        ox = int(round(t_s * 90.0))
        oy = int(round(t_s * 45.0))
        chk = (((xx.astype(np.int32) + ox) // cell) + ((yy.astype(np.int32) + oy) // cell)) & 1
        w0 = chk.astype(np.float32)[:, :, None]
        arr = c0[None, None, :] * w0 + c1[None, None, :] * (1.0 - w0)
    elif m == "rings":
        r = np.sqrt(nx * nx + ny * ny)
        wave = np.sin((r * 7.0 - t_s * 3.5 - b_phase * 0.8) * math.pi)
        w0 = (wave > 0).astype(np.float32)[:, :, None]
        arr = c0[None, None, :] * w0 + c1[None, None, :] * (1.0 - w0)
    else:
        # "sunburst": rotating comic/pop radial rays with subtle center glow
        ang = np.arctan2(ny, nx) + t_s * 0.55
        rays = (np.sin(ang * 14.0) > 0).astype(np.float32)[:, :, None]
        r = np.sqrt(nx * nx + ny * ny)[:, :, None]
        glow = np.clip(1.0 - r * 0.85, 0.0, 1.0)
        arr = (c0[None, None, :] * rays + c1[None, None, :] * (1.0 - rays)) * (1.0 - 0.35 * glow) + c2[None, None, :] * (0.35 * glow)

    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")


def apply_silhouette(
    im: Image.Image,
    *,
    color: Any = "#000000",
    alpha_threshold: float = 0.15,
    luma_threshold: float = 0.55,
    edge_glow_px: int = 0,
    edge_glow_color: Any = "#FFFFFF",
) -> Image.Image:
    """Convert a cutout (or opaque photo via luma threshold) into a razor-sharp graphic silhouette."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    col = _parse_hex_rgb(color, (0, 0, 0))
    alpha = rgba.getchannel("A")
    ext = alpha.getextrema()

    if ext and ext[0] < 245:
        # Cutout layer: crisp solid fill preserving anti-aliased alpha silhouette
        a_arr = np.asarray(alpha, dtype=np.float32) / 255.0
        th = max(0.02, min(0.85, float(alpha_threshold)))
        crisp_a = np.clip((a_arr - th) / max(0.08, 0.30 - th * 0.2), 0.0, 1.0)
        sil_a = Image.fromarray(np.clip(crisp_a * 255.0, 0, 255).astype(np.uint8), mode="L")
    else:
        # Opaque fallback: dark-subject silhouette from luminance threshold
        lum = np.asarray(rgba.convert("L"), dtype=np.float32) / 255.0
        mask_f = np.clip((float(luma_threshold) - lum) / 0.12 + 0.5, 0.0, 1.0)
        sil_a = Image.fromarray(np.clip(mask_f * 255.0, 0, 255).astype(np.uint8), mode="L")

    sil = Image.new("RGBA", (w, h), (*col, 0))
    sil.putalpha(sil_a)

    glow_px = max(0, min(36, int(edge_glow_px)))
    if glow_px > 0:
        g_col = _parse_hex_rgb(edge_glow_color, (255, 255, 255))
        g_a = sil_a.filter(ImageFilter.GaussianBlur(radius=float(glow_px)))
        out = Image.new("RGBA", (w, h), (*g_col, 0))
        out.putalpha(g_a)
        out.alpha_composite(sil)
        return out
    return sil


def apply_digital_glitch(
    im: Image.Image,
    *,
    t_ms: float = 0.0,
    strength: float = 0.80,
    slices: int = 14,
    max_shift_px: int = 48,
    block_size: int = 28,
    corrupt_blocks: int = 10,
    rgb_tear_px: int = 16,
    seed: int = 2001,
) -> Image.Image:
    """Hard-edged Y2K/Hyperpop digital glitch: horizontal slice shifts, macroblock corruption & RGB scan-tears."""
    st = max(0.0, min(1.0, float(strength)))
    if st <= 0.01:
        return im
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    arr = np.asarray(rgba.convert("RGB"), dtype=np.uint8).copy()
    h, w, _ = arr.shape
    frame_seed = (int(seed) + int(math.floor(float(t_ms) / 33.333)) * 97) & 0xFFFFFFFF
    rng = np.random.default_rng(frame_seed)

    # 1. Sharp horizontal slice shifts
    n_slices = max(2, int(round(int(slices) * st)))
    max_dx = max(4, int(round(int(max_shift_px) * st)))
    for _ in range(n_slices):
        y0 = int(rng.integers(0, max(1, h - 8)))
        sh = int(rng.integers(4, max(8, int(h * 0.06))))
        y1 = min(h, y0 + sh)
        dx = int(rng.integers(-max_dx, max_dx + 1))
        if dx != 0:
            arr[y0:y1] = np.roll(arr[y0:y1], shift=dx, axis=1)

    # 2. Quantized macroblock corruption (copy / posterize / channel-swap blocks)
    bs = max(8, min(96, int(block_size)))
    n_blocks = max(1, int(round(int(corrupt_blocks) * st)))
    for _ in range(n_blocks):
        bx = int(rng.integers(0, max(1, (w - bs) // bs + 1))) * bs
        by = int(rng.integers(0, max(1, (h - bs) // bs + 1))) * bs
        bw = min(w - bx, bs * int(rng.integers(1, 4)))
        bh = min(h - by, bs * int(rng.integers(1, 3)))
        if bw <= 1 or bh <= 1:
            continue
        mode = int(rng.integers(0, 3))
        if mode == 0:
            # Quantize to harsh 2-bit macroblock
            arr[by : by + bh, bx : bx + bw] = (arr[by : by + bh, bx : bx + bw] // 85) * 85
        elif mode == 1:
            # Channel swap (R<->B) inside digital artifact block
            blk = arr[by : by + bh, bx : bx + bw]
            arr[by : by + bh, bx : bx + bw] = blk[:, :, [2, 1, 0]]
        else:
            # Horizontal smear of single column inside block
            arr[by : by + bh, bx : bx + bw] = arr[by : by + bh, bx : bx + 1]

    # 3. Sharp RGB scan-tears on selective bands
    tear = max(0, int(round(int(rgb_tear_px) * st)))
    if tear >= 2:
        n_tears = max(2, n_slices // 2)
        for _ in range(n_tears):
            y0 = int(rng.integers(0, max(1, h - 10)))
            th = int(rng.integers(6, max(12, int(h * 0.08))))
            y1 = min(h, y0 + th)
            arr[y0:y1, :, 0] = np.roll(arr[y0:y1, :, 0], shift=tear, axis=1)
            arr[y0:y1, :, 2] = np.roll(arr[y0:y1, :, 2], shift=-tear, axis=1)

    out = Image.fromarray(arr, mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def apply_pixel_sort(
    im: Image.Image,
    *,
    threshold_low: float = 0.25,
    threshold_high: float = 0.85,
    axis: str = "x",
    strength: float = 1.0,
    reverse: bool = False,
    edge_randomness_pct: float = 0.0,
    seed: int = 17,
) -> Image.Image:
    """Vectorized pure-NumPy masked contiguous-run luminance pixel-sorting (zero Python pixel loops).

    `edge_randomness_pct` (0..100, default 0) organically jitters per-row/column sort-run boundaries
    so bright/dark edges break up instead of producing flat barcode artifacts.
    """
    st = max(0.0, min(1.0, float(strength)))
    if st <= 0.01:
        return im
    rgba = im.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.uint8)
    ax = str(axis or "x").strip().lower()
    work = np.transpose(arr, (1, 0, 2)) if ax == "y" else arr
    h, w, _ = work.shape

    luma = (
        0.299 * work[:, :, 0].astype(np.float32)
        + 0.587 * work[:, :, 1].astype(np.float32)
        + 0.114 * work[:, :, 2].astype(np.float32)
    ) / 255.0
    lo = max(0.0, min(1.0, float(threshold_low)))
    hi = max(lo + 0.01, min(1.0, float(threshold_high)))
    er = max(0.0, min(100.0, float(edge_randomness_pct)))
    if er > 0.1:
        rng = np.random.default_rng(int(seed) & 0xFFFFFFFF)
        amp = (er / 100.0) * 0.18
        lo_row = np.clip(lo + rng.uniform(-amp, amp, size=(h, 1)).astype(np.float32), 0.0, 0.98)
        hi_row = np.clip(hi + rng.uniform(-amp, amp, size=(h, 1)).astype(np.float32), lo_row + 0.02, 1.0)
        mask = (luma >= lo_row) & (luma <= hi_row)
        # Deterministic organic run-breaks proportional to edge_randomness_pct
        break_prob = (er / 100.0) * 0.035
        breaks = rng.random((h, w)) < break_prob
        mask = mask & (~breaks)
    else:
        mask = (luma >= lo) & (luma <= hi)
    if not np.any(mask):
        return rgba

    # Assign unique monotonically increasing run_id to each contiguous masked or unmasked span per row
    transitions = np.zeros((h, w), dtype=np.int32)
    transitions[:, 1:] = (mask[:, 1:] != mask[:, :-1]).astype(np.int32)
    run_id = np.cumsum(transitions, axis=1).astype(np.float64)

    col_frac = (np.arange(w, dtype=np.float64) / float(w + 1))[None, :]
    luma_key = (1.0 - luma.astype(np.float64)) if reverse else luma.astype(np.float64)
    # Unmasked pixels keep exact column order; masked pixels sort by luma strictly inside their own span
    sort_key = run_id * 2.0 + np.where(mask, luma_key * 0.999, col_frac)
    order = np.argsort(sort_key, axis=1, kind="mergesort")
    sorted_work = np.take_along_axis(work, order[:, :, None], axis=1)

    if ax == "y":
        sorted_arr = np.transpose(sorted_work, (1, 0, 2))
    else:
        sorted_arr = sorted_work

    if st < 0.995:
        blended = arr.astype(np.float32) * (1.0 - st) + sorted_arr.astype(np.float32) * st
        out_arr = np.clip(blended, 0, 255).astype(np.uint8)
    else:
        out_arr = sorted_arr
    return Image.fromarray(out_arr, mode="RGBA")


def apply_hsv_color_key(
    im: Image.Image,
    *,
    target_hue_deg: float = 0.0,
    hue_tolerance_deg: float = 24.0,
    min_sat: float = 0.22,
    softness: float = 0.25,
    bw_contrast: float = 1.35,
    sat_boost: float = 1.30,
) -> Image.Image:
    """Sin City selective color isolation: preserve one narrow hue band in vivid color, rest high-contrast B&W."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    arr = np.asarray(rgb, dtype=np.float32) / 255.0

    hue, sat = _rgb_to_hue_sat(arr)
    target = float(target_hue_deg) % 360.0
    tol = max(4.0, min(180.0, float(hue_tolerance_deg)))
    dh = np.minimum(np.abs(hue - target), 360.0 - np.abs(hue - target))

    soft_w = max(2.0, tol * max(0.05, float(softness)))
    h_keep = np.clip((tol + soft_w - dh) / (2.0 * soft_w), 0.0, 1.0)
    ms = max(0.02, min(0.95, float(min_sat)))
    s_keep = np.clip((sat - ms) / max(0.08, 0.22), 0.0, 1.0)
    keep_mask = (h_keep * s_keep)[:, :, None]

    # High-contrast noir B&W base
    bw_im = ImageEnhance.Contrast(rgb.convert("L")).enhance(max(0.6, min(2.6, float(bw_contrast))))
    bw_arr = np.repeat(np.asarray(bw_im, dtype=np.float32)[:, :, None], 3, axis=2)

    # Boosted vivid keyed color
    vivid_im = ImageEnhance.Color(rgb).enhance(max(0.8, min(2.4, float(sat_boost))))
    vivid_arr = np.asarray(vivid_im, dtype=np.float32)

    comp = bw_arr * (1.0 - keep_mask) + vivid_arr * keep_mask
    out = Image.fromarray(np.clip(comp, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def _get_thermal_lut(palette: str = "ironbow") -> np.ndarray:
    pal = str(palette or "ironbow").strip().lower()
    cached = _THERMAL_LUT_CACHE.get(pal)
    if cached is not None:
        return cached
    if pal == "rainbow":
        stops = [
            (0.00, (12, 8, 64)),
            (0.25, (0, 120, 255)),
            (0.50, (24, 225, 110)),
            (0.75, (255, 215, 20)),
            (1.00, (255, 35, 35)),
        ]
    elif pal == "white_hot":
        stops = [
            (0.00, (8, 10, 16)),
            (0.45, (72, 82, 96)),
            (0.80, (210, 222, 232)),
            (1.00, (255, 255, 255)),
        ]
    else:
        # Classic FLIR Ironbow thermal heat palette
        stops = [
            (0.00, (10, 6, 36)),
            (0.22, (74, 14, 122)),
            (0.46, (176, 30, 108)),
            (0.68, (238, 92, 24)),
            (0.88, (255, 216, 46)),
            (1.00, (255, 255, 248)),
        ]
    xs = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    lut = np.zeros((256, 3), dtype=np.uint8)
    s_pos = np.array([s[0] for s in stops], dtype=np.float32)
    for c in range(3):
        s_val = np.array([s[1][c] for s in stops], dtype=np.float32)
        lut[:, c] = np.clip(np.interp(xs, s_pos, s_val), 0, 255).astype(np.uint8)
    _THERMAL_LUT_CACHE[pal] = lut
    return lut


def apply_thermal_flir(
    im: Image.Image,
    *,
    palette: str = "ironbow",
    contrast: float = 1.22,
    glow: float = 0.16,
) -> Image.Image:
    """False-color FLIR thermal imaging LUT mapping from luminance with optional heat bloom."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    gray = ImageEnhance.Contrast(rgba.convert("L")).enhance(max(0.6, min(2.4, float(contrast))))
    g_arr = np.asarray(gray, dtype=np.uint8)
    lut = _get_thermal_lut(palette)
    mapped = lut[g_arr].astype(np.float32)

    gl = max(0.0, min(0.5, float(glow)))
    if gl > 0.01:
        h, w, _ = mapped.shape
        hot = np.clip((g_arr.astype(np.float32) - 185.0) / 70.0, 0.0, 1.0)[:, :, None] * mapped
        bw, bh = max(2, w // 4), max(2, h // 4)
        gl_im = Image.fromarray(np.clip(hot, 0, 255).astype(np.uint8), mode="RGB")
        gl_im = gl_im.resize((bw, bh), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=6.0)).resize((w, h), Image.Resampling.BILINEAR)
        mapped = mapped + gl * np.asarray(gl_im, dtype=np.float32)

    out = Image.fromarray(np.clip(mapped, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def apply_night_vision_ir(
    im: Image.Image,
    *,
    t_ms: float = 0.0,
    grain: float = 0.065,
    scanlines: float = 0.18,
    vignette: float = 0.42,
    gain: float = 1.18,
    seed: int = 2009,
) -> Image.Image:
    """Found-footage green phosphor IR night-vision look with living sensor grain, scanlines & optic vignette."""
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    lum = np.asarray(rgba.convert("L"), dtype=np.float32) / 255.0
    lum = np.clip((lum ** 0.85) * float(gain), 0.0, 1.0)
    h, w = lum.shape

    # Phosphor green curve (deep pine blacks -> vivid green mids -> hot pale green highlights)
    r = np.clip((lum ** 2.2) * 195.0, 0, 255)
    g = np.clip((lum ** 0.82) * 255.0 + 10.0, 0, 255)
    b = np.clip((lum ** 2.0) * 170.0, 0, 255)
    arr = np.stack([r, g, b], axis=2).astype(np.float32)

    # Living IR sensor noise
    gr = max(0.0, min(0.22, float(grain)))
    if gr > 0.002:
        rng = np.random.default_rng((int(seed) + int(math.floor(float(t_ms) / 33.333)) * 53) & 0xFFFFFFFF)
        gh, gw = max(2, h // 2), max(2, w // 2)
        n_half = rng.normal(0.0, 255.0 * gr, size=(gh, gw, 1)).astype(np.float32)
        arr = arr + np.repeat(np.repeat(n_half, 2, axis=0), 2, axis=1)[:h, :w, :]

    # Faint CRT/IR scanlines
    sl = max(0.0, min(0.6, float(scanlines)))
    if sl > 0.01:
        rmask = np.ones((h, 1, 1), dtype=np.float32)
        rmask[1::2] = 1.0 - sl
        arr = arr * rmask

    # Dark optic tube vignette
    vig = max(0.0, min(0.95, float(vignette)))
    if vig > 0.01:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        nx = (xx / max(1.0, w - 1.0)) * 2.0 - 1.0
        ny = (yy / max(1.0, h - 1.0)) * 2.0 - 1.0
        r2 = (nx * nx + ny * ny) * 0.65
        vmask = np.clip(1.0 - vig * np.maximum(0.0, r2 - 0.18), 0.12, 1.0)[:, :, None]
        arr = arr * vmask

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    out.putalpha(alpha)
    return out


def stack_is_time_varying(stack: list[dict[str, Any]] | None) -> bool:
    if not stack:
        return False
    for op_cfg in stack:
        op = str(op_cfg.get("op") or "").strip().lower()
        if op in TIME_VARYING_OPS:
            return True
        if op == "pencil_sketch" and op_cfg.get("line_boil"):
            return True
    return False


def apply_material_stack(
    im: Image.Image,
    stack: list[dict[str, Any]] | None,
    *,
    t_ms: float = 0.0,
    seed: int = 17,
    beat_ctx: dict[str, Any] | None = None,
    layer_role: str | None = None,
) -> Image.Image:
    """Apply an ordered list of composable material operators to an image (alpha-preserving).

    When `layer_role` is 'fg' or 'bg', ops with an incompatible `target_layer` ('fg_only' or
    'inpainted_bg_only') are skipped automatically.
    """
    if not stack:
        return im
    cur = im.convert("RGBA")
    role_norm = str(layer_role or "").strip().lower()
    for idx, op_cfg in enumerate(stack):
        if not isinstance(op_cfg, dict) or op_cfg.get("enabled", True) is False:
            continue
        tl = str(op_cfg.get("target_layer") or "all").strip().lower()
        if role_norm == "fg" and tl == "inpainted_bg_only":
            continue
        if role_norm == "bg" and tl == "fg_only":
            continue
        op = str(op_cfg.get("op") or "photo").strip().lower()
        op_seed = int(op_cfg.get("seed", seed + idx * 13))
        if op == "photo":
            if op_cfg.get("contrast") is not None or op_cfg.get("saturation") is not None or op_cfg.get("brightness") is not None:
                a = cur.getchannel("A")
                rgb = cur.convert("RGB")
                if op_cfg.get("brightness") is not None:
                    rgb = ImageEnhance.Brightness(rgb).enhance(float(op_cfg["brightness"]))
                if op_cfg.get("contrast") is not None:
                    rgb = ImageEnhance.Contrast(rgb).enhance(float(op_cfg["contrast"]))
                if op_cfg.get("saturation") is not None:
                    rgb = ImageEnhance.Color(rgb).enhance(float(op_cfg["saturation"]))
                cur = rgb.convert("RGBA")
                cur.putalpha(a)
        elif op == "pencil_sketch":
            cur = apply_pencil_sketch(
                cur,
                ink_strength=float(op_cfg.get("ink_strength", 1.15)),
                hatch=float(op_cfg.get("hatch", 0.65)),
                paper_color=op_cfg.get("paper_color", "#F9F5EC"),
                ink_color=op_cfg.get("ink_color", "#22201E"),
                color_bleed=float(op_cfg.get("color_bleed", 0.0)),
                hatch_spacing=int(op_cfg.get("hatch_spacing", 7)),
                line_boil=op_cfg.get("line_boil"),
                t_ms=t_ms,
                seed=op_seed,
            )
        elif op == "xerox":
            cur = apply_xerox(
                cur,
                threshold=float(op_cfg.get("threshold", 0.50)),
                contrast=float(op_cfg.get("contrast", 2.6)),
                speckle=float(op_cfg.get("speckle", 0.14)),
                dark_color=op_cfg.get("dark_color", "#101012"),
                light_color=op_cfg.get("light_color", "#EFECE4"),
                seed=op_seed,
            )
        elif op == "halftone_mono":
            cur = apply_halftone_mono(
                cur,
                dot_size=int(op_cfg.get("dot_size", 8)),
                angle_deg=float(op_cfg.get("angle_deg", 45.0)),
                strength=float(op_cfg.get("strength", 0.85)),
                paper_color=op_cfg.get("paper_color", "#F2EDE2"),
                ink_color=op_cfg.get("ink_color", "#141416"),
                preserve_color=bool(op_cfg.get("preserve_color", False)),
            )
        elif op == "duotone_accent":
            cur = apply_duotone_accent(
                cur,
                shadow_color=op_cfg.get("shadow_color", "#121216"),
                highlight_color=op_cfg.get("highlight_color", "#F3EFE6"),
                accent_color=op_cfg.get("accent_color", "#E61E3C"),
                accent_mode=str(op_cfg.get("accent_mode", "highlights")),
                accent_hue_deg=float(op_cfg.get("accent_hue_deg", 0.0)),
                accent_tolerance=float(op_cfg.get("accent_tolerance", 35.0)),
                accent_strength=float(op_cfg.get("accent_strength", 0.85)),
                contrast=float(op_cfg.get("contrast", 1.25)),
            )
        elif op == "vhs_pal":
            cur = apply_vhs_pal(
                cur,
                t_ms=t_ms,
                scanlines=float(op_cfg.get("scanlines", 0.26)),
                chroma_shift_px=int(op_cfg.get("chroma_shift_px", 5)),
                jitter_px=float(op_cfg.get("jitter_px", 3.0)),
                noise=float(op_cfg.get("noise", 0.06)),
                head_switch=float(op_cfg.get("head_switch", 0.045)),
                seed=op_seed,
            )
        elif op == "film_16mm":
            cur = apply_film_16mm(
                cur,
                t_ms=t_ms,
                grain=float(op_cfg.get("grain", 0.065)),
                shadow_lift=float(op_cfg.get("shadow_lift", 0.075)),
                halation=float(op_cfg.get("halation", 0.22)),
                contrast=float(op_cfg.get("contrast", 1.18)),
                saturation=float(op_cfg.get("saturation", 0.78)),
                scratches=float(op_cfg.get("scratches", 0.35)),
                weave_px=float(op_cfg.get("weave_px", 2.0)),
                seed=op_seed,
            )
        elif op == "fisheye":
            cur = apply_fisheye(
                cur,
                strength=float(op_cfg.get("strength", 0.45)),
                vignette_ring=bool(op_cfg.get("vignette_ring", False)),
            )
        elif op == "cutout_sticker":
            cur = apply_cutout_sticker(
                cur,
                stroke_px=int(op_cfg.get("stroke_px", 12)),
                stroke_color=op_cfg.get("stroke_color", "#FFFFFF"),
                shadow_dx=int(op_cfg.get("shadow_dx", 14)),
                shadow_dy=int(op_cfg.get("shadow_dy", 14)),
                shadow_color=op_cfg.get("shadow_color", "#141418"),
                shadow_opacity=float(op_cfg.get("shadow_opacity", 0.75)),
            )
        elif op == "graphic_backdrop":
            bg = render_graphic_backdrop(
                cur.size[0],
                cur.size[1],
                mode=str(op_cfg.get("mode", "sunburst")),
                colors=op_cfg.get("colors"),
                t_ms=t_ms,
                speed=float(op_cfg.get("speed", 1.0)),
                beat_ctx=beat_ctx,
                cycle_on_beat=bool(op_cfg.get("cycle_on_beat", True)),
            )
            blend_m = str(op_cfg.get("blend_mode", "replace")).strip().lower()
            if blend_m == "replace":
                bg.putalpha(cur.getchannel("A"))
                cur = bg
            else:
                cur = blend_rgba(cur, bg, mode=blend_m)
        elif op == "watercolor":
            cur = stylize_photo_watercolor(
                cur,
                ink_strength=float(op_cfg.get("ink_strength", 0.65)),
                warmth=float(op_cfg.get("warmth", 0.16)),
            )
        elif op == "spiderverse":
            cur = apply_spiderverse_grade(
                cur,
                halftone=float(op_cfg.get("halftone", 0.22)),
                grain=float(op_cfg.get("grain", 0.05)),
                warm_boost=float(op_cfg.get("warm_boost", 1.10)),
            )
        elif op == "silhouette":
            cur = apply_silhouette(
                cur,
                color=op_cfg.get("color", "#000000"),
                alpha_threshold=float(op_cfg.get("alpha_threshold", 0.15)),
                luma_threshold=float(op_cfg.get("luma_threshold", 0.55)),
                edge_glow_px=int(op_cfg.get("edge_glow_px", 0)),
                edge_glow_color=op_cfg.get("edge_glow_color", "#FFFFFF"),
            )
        elif op == "digital_glitch":
            cur = apply_digital_glitch(
                cur,
                t_ms=t_ms,
                strength=float(op_cfg.get("strength", 0.80)),
                slices=int(op_cfg.get("slices", 14)),
                max_shift_px=int(op_cfg.get("max_shift_px", 48)),
                block_size=int(op_cfg.get("block_size", 28)),
                corrupt_blocks=int(op_cfg.get("corrupt_blocks", 10)),
                rgb_tear_px=int(op_cfg.get("rgb_tear_px", 16)),
                seed=op_seed,
            )
        elif op == "pixel_sort":
            cur = apply_pixel_sort(
                cur,
                threshold_low=float(op_cfg.get("threshold_low", 0.25)),
                threshold_high=float(op_cfg.get("threshold_high", 0.85)),
                axis=str(op_cfg.get("axis", "x")),
                strength=float(op_cfg.get("strength", 1.0)),
                reverse=bool(op_cfg.get("reverse", False)),
                edge_randomness_pct=float(op_cfg.get("edge_randomness_pct", 0.0)),
                seed=op_seed,
            )
        elif op == "hsv_color_key":
            cur = apply_hsv_color_key(
                cur,
                target_hue_deg=float(op_cfg.get("target_hue_deg", 0.0)),
                hue_tolerance_deg=float(op_cfg.get("hue_tolerance_deg", 24.0)),
                min_sat=float(op_cfg.get("min_sat", 0.22)),
                softness=float(op_cfg.get("softness", 0.25)),
                bw_contrast=float(op_cfg.get("bw_contrast", 1.35)),
                sat_boost=float(op_cfg.get("sat_boost", 1.30)),
            )
        elif op == "thermal_flir":
            cur = apply_thermal_flir(
                cur,
                palette=str(op_cfg.get("palette", "ironbow")),
                contrast=float(op_cfg.get("contrast", 1.22)),
                glow=float(op_cfg.get("glow", 0.16)),
            )
        elif op == "night_vision_ir":
            cur = apply_night_vision_ir(
                cur,
                t_ms=t_ms,
                grain=float(op_cfg.get("grain", 0.065)),
                scanlines=float(op_cfg.get("scanlines", 0.18)),
                vignette=float(op_cfg.get("vignette", 0.42)),
                gain=float(op_cfg.get("gain", 1.18)),
                seed=op_seed,
            )
    return cur


def apply_material_morph(
    im_a: Image.Image,
    im_b: Image.Image,
    progress: float,
    *,
    mode: str = "blend",
    seed: int = 17,
) -> Image.Image:
    """Morph cleanly between two identically-sized material renditions (im_a -> im_b)."""
    u = max(0.0, min(1.0, float(progress)))
    if u <= 0.005:
        return im_a
    if u >= 0.995:
        return im_b

    a = im_a.convert("RGBA")
    b = im_b.convert("RGBA")
    if b.size != a.size:
        b = b.resize(a.size, Image.Resampling.BILINEAR)

    m = str(mode or "blend").strip().lower()
    if m == "snap":
        return b if u >= 0.5 else a
    if m == "blend":
        return Image.blend(a, b, u)

    w, h = a.size
    if m == "wipe_h":
        xs = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
        mask = np.broadcast_to(np.clip((u - xs) / 0.08 + 0.5, 0.0, 1.0), (h, w))
    elif m == "wipe_v":
        ys = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        mask = np.broadcast_to(np.clip((u - ys) / 0.08 + 0.5, 0.0, 1.0), (h, w))
    elif m == "radial":
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        dx = (xx / max(1, w) - 0.5) * 2.0
        dy = (yy / max(1, h) - 0.5) * 2.0
        r = np.sqrt(dx * dx + dy * dy) / 1.42
        mask = np.clip((u - r) / 0.12 + 0.5, 0.0, 1.0)
    else:
        # "torn_bleed": organic sketchbook wipe between sketch and photo
        noise = get_watercolor_bleed_noise(w, h, seed=seed)
        mask = np.clip((u * 1.15 - noise) / 0.14 + 0.5, 0.0, 1.0)

    arr_a = np.asarray(a, dtype=np.float32)
    arr_b = np.asarray(b, dtype=np.float32)
    out = arr_a * (1.0 - mask[:, :, None]) + arr_b * mask[:, :, None]
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGBA")
