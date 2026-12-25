"""CelStudio v8 compositor effects: contact shadows, multiplane DOF, handheld drift, ambient particles & global film grade."""

import math
import random
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter


_VIGNETTE_CACHE: dict[tuple[int, int, float], np.ndarray] = {}

SPLIT_TONE_PRESETS: dict[str, dict] = {
    "miami_vice": {
        "shadowTint": [0.70, 1.06, 1.26],
        "highlightTint": [1.28, 0.84, 1.18],
        "splitStrength": 0.65,
        "contrast": 1.16,
        "saturation": 1.22,
        "vignette": 0.24,
        "grain": 0.030,
        "bloom": 0.18,
    },
    "neon_noir": {
        "shadowTint": [0.74, 0.98, 1.24],
        "highlightTint": [1.20, 0.90, 1.18],
        "splitStrength": 0.60,
        "contrast": 1.18,
        "saturation": 1.16,
        "vignette": 0.28,
        "grain": 0.028,
        "bloom": 0.16,
    },
    "golden_hour": {
        "shadowTint": [1.04, 0.94, 0.84],
        "highlightTint": [1.18, 1.05, 0.82],
        "splitStrength": 0.55,
        "contrast": 1.08,
        "saturation": 1.14,
        "vignette": 0.16,
        "grain": 0.022,
        "bloom": 0.12,
    },
    "moody_cinema": {
        "shadowTint": [0.82, 0.98, 1.12],
        "highlightTint": [1.12, 1.01, 0.88],
        "splitStrength": 0.50,
        "contrast": 1.14,
        "saturation": 0.94,
        "vignette": 0.22,
        "grain": 0.026,
        "bloom": 0.06,
    },
    "eastman_70s": {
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
    "high_contrast_bw": {
        "contrast": 1.24,
        "saturation": 0.0,
        "vignette": 0.24,
        "grain": 0.032,
        "bloom": 0.0,
    },
}


def _parse_rgb_multiplier(val) -> np.ndarray | None:
    """Parse [r, g, b] tint multipliers or '#RRGGBB' hex into a float32 RGB multiplier around 1.0."""
    if val is None:
        return None
    if isinstance(val, str):
        h = val.strip().lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            try:
                rgb = np.array(
                    [int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0],
                    dtype=np.float32,
                )
                mean_c = max(0.05, float(np.mean(rgb)))
                return np.clip(rgb / mean_c, 0.55, 1.45).astype(np.float32)
            except ValueError:
                return None
        return None
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        try:
            return np.clip(np.array([float(val[0]), float(val[1]), float(val[2])], dtype=np.float32), 0.3, 1.8)
        except (TypeError, ValueError):
            return None
    return None


def apply_depth_of_field(sprite: Image.Image, parallax: float, dof_cfg: dict | None) -> Image.Image:
    """Apply subtle Multiplane Gaussian blur to background/foreground planes away from focal depth."""
    if not isinstance(dof_cfg, dict) or not dof_cfg.get("enabled", True):
        return sprite
    focus = float(dof_cfg.get("focusParallax", 1.0))
    strength = float(dof_cfg.get("strength", 6.0))
    deadzone = float(dof_cfg.get("deadzone", 0.07))
    max_blur = float(dof_cfg.get("maxBlur", 8.0))
    dist = abs(float(parallax) - focus) - deadzone
    if dist <= 0.0 or strength <= 0.0:
        return sprite
    radius = min(max_blur, dist * strength)
    if radius < 0.35:
        return sprite
    w, h = sprite.size
    if radius >= 1.4 and max(w, h) >= 640:
        half = sprite.resize((max(2, w // 2), max(2, h // 2)), Image.Resampling.BILINEAR)
        half = half.filter(ImageFilter.GaussianBlur(radius=radius * 0.5))
        return half.resize((w, h), Image.Resampling.BILINEAR)
    return sprite.filter(ImageFilter.GaussianBlur(radius=radius))


def draw_contact_shadow(
    canvas: Image.Image,
    screen_x: float,
    ground_screen_y: float,
    width_px: float,
    height_lift_px: float = 0.0,
    cfg: dict | bool | None = None,
) -> None:
    """Draw a soft grounded elliptical contact shadow underneath a character/prop in screen space."""
    if not cfg:
        return
    if isinstance(cfg, bool):
        opacity = 0.34
        blur_r = 12.0
        tilt = 0.22
        color = (18, 16, 24)
    else:
        if cfg.get("enabled", True) is False:
            return
        opacity = float(cfg.get("opacity", 0.34))
        blur_r = float(cfg.get("blur", 12.0))
        tilt = float(cfg.get("flatness", 0.22))
        col_cfg = cfg.get("color")
        color = tuple(col_cfg[:3]) if isinstance(col_cfg, (list, tuple)) and len(col_cfg) >= 3 else (18, 16, 24)

    lift_factor = max(0.32, 1.0 - max(0.0, float(height_lift_px)) / 360.0)
    rx = max(14.0, (float(width_px) * 0.42) * lift_factor)
    ry = max(5.0, rx * tilt)
    alpha = int(max(12, min(220, round(255.0 * opacity * (lift_factor ** 1.2)))))

    pad = int(math.ceil(blur_r * 2.5 + 8))
    bw = int(math.ceil(rx * 2 + pad * 2))
    bh = int(math.ceil(ry * 2 + pad * 2))
    patch = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    pd = ImageDraw.Draw(patch)
    pd.ellipse((pad, pad, bw - pad, bh - pad), fill=(color[0], color[1], color[2], alpha))
    if blur_r >= 0.5:
        patch = patch.filter(ImageFilter.GaussianBlur(radius=blur_r))

    px = int(round(screen_x - bw / 2.0))
    py = int(round(ground_screen_y - bh / 2.0))
    canvas.alpha_composite(patch, (px, py))


def compute_handheld_drift(t_ms: float, cfg: dict | bool | None) -> tuple[float, float, float]:
    """Return smooth organic (dx_px, dy_px, rot_deg) handheld camera drift."""
    if not cfg:
        return 0.0, 0.0, 0.0
    if isinstance(cfg, bool):
        amp_px, freq_hz, rot_deg = 6.0, 0.35, 0.35
    else:
        if cfg.get("enabled", True) is False:
            return 0.0, 0.0, 0.0
        amp_px = float(cfg.get("ampPx", cfg.get("amp", 6.0)))
        freq_hz = float(cfg.get("freqHz", cfg.get("freq", 0.35)))
        rot_deg = float(cfg.get("rotDeg", 0.35))
    t = float(t_ms) / 1000.0
    w = freq_hz * 2.0 * math.pi
    dx = amp_px * (0.65 * math.sin(t * w) + 0.35 * math.cos(t * w * 1.73 + 1.1))
    dy = amp_px * (0.70 * math.cos(t * w * 0.89 + 0.4) + 0.30 * math.sin(t * w * 2.13))
    rot = rot_deg * math.sin(t * w * 0.67 + 0.9)
    return dx, dy, rot


def render_ambient_particles(
    W: int,
    H: int,
    t_ms: float,
    cfg: dict | None,
    cam_x: float = 0.0,
    cam_y: float = 0.0,
) -> Image.Image:
    """Render deterministic RGBA atmospheric particles (dust, embers, rain, snow, steam)."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if not cfg or cfg.get("enabled", True) is False:
        return ov
    preset = str(cfg.get("preset", "dust")).lower()
    count = max(1, min(180, int(cfg.get("count", 36))))
    opacity = max(0.05, min(1.0, float(cfg.get("opacity", 0.72))))
    seed = int(cfg.get("seed", 2026))
    rng = random.Random(seed)
    t_s = float(t_ms) / 1000.0
    d = ImageDraw.Draw(ov)

    if preset == "rain":
        col = cfg.get("color") or (210, 232, 255)
        speed = float(cfg.get("speed", 1150.0))
        angle_dx = float(cfg.get("windX", -140.0))
        for _ in range(count):
            bx = rng.uniform(0, W * 1.2)
            by = rng.uniform(0, H)
            spd_m = rng.uniform(0.8, 1.35)
            ln = rng.uniform(28, 64)
            a = int(round(rng.uniform(75, 165) * opacity))
            y = (by + t_s * speed * spd_m) % (H + 80) - 40
            x = (bx + t_s * angle_dx * spd_m - cam_x * 0.15) % (W + 120) - 60
            d.line((x, y, x + angle_dx * 0.035, y + ln), fill=(col[0], col[1], col[2], a), width=2)
        return ov

    if preset == "embers":
        for _ in range(count):
            bx = rng.uniform(0, W)
            by = rng.uniform(0, H)
            r = rng.uniform(2.0, 5.5)
            spd = rng.uniform(90.0, 220.0)
            wob = rng.uniform(14.0, 40.0)
            ph = rng.uniform(0, 6.28)
            y = (by - t_s * spd) % (H + 40) - 20
            x = (bx + math.sin(t_s * 2.2 + ph) * wob - cam_x * 0.25) % W
            a = int(round(rng.uniform(110, 225) * opacity))
            fill = (255, rng.randint(120, 215), 45, a)
            d.ellipse((x - r, y - r, x + r, y + r), fill=fill)
        return ov

    if preset == "steam":
        ex = float(cfg.get("emitterX", W * 0.5))
        ey = float(cfg.get("emitterY", H * 0.62))
        spread = float(cfg.get("spreadX", W * 0.08))
        rise_h = float(cfg.get("risePx", H * 0.28))
        for _ in range(count):
            life_off = rng.uniform(0, 1.0)
            cycle = (t_s * rng.uniform(0.35, 0.55) + life_off) % 1.0
            ph = rng.uniform(0, 6.28)
            x = ex + rng.uniform(-spread * 0.5, spread * 0.5) + math.sin(cycle * 6.0 + ph) * (12.0 + cycle * 26.0)
            y = ey - cycle * rise_h
            rad = 10.0 + cycle * 26.0
            fade = math.sin(cycle * math.pi)
            a = int(round(95 * fade * opacity))
            if a > 3:
                d.ellipse((x - rad, y - rad, x + rad, y + rad), fill=(255, 248, 236, a))
        return ov.filter(ImageFilter.GaussianBlur(radius=6.0))

    if preset == "snow":
        for _ in range(count):
            bx = rng.uniform(0, W)
            by = rng.uniform(0, H)
            r = rng.uniform(2.0, 6.0)
            spd = rng.uniform(55.0, 130.0)
            ph = rng.uniform(0, 6.28)
            y = (by + t_s * spd) % (H + 30) - 15
            x = (bx + math.sin(t_s * 1.4 + ph) * 28.0 - cam_x * 0.2) % W
            a = int(round(rng.uniform(110, 210) * opacity))
            d.ellipse((x - r, y - r, x + r, y + r), fill=(248, 250, 255, a))
        return ov

    # Default: warm sunlit dust motes
    for _ in range(count):
        bx = rng.uniform(0, W)
        by = rng.uniform(0, H)
        r = rng.uniform(1.8, 5.2)
        vx = rng.uniform(-18.0, 22.0)
        vy = rng.uniform(-28.0, 12.0)
        ph = rng.uniform(0, 6.28)
        x = (bx + t_s * vx + math.sin(t_s * 0.9 + ph) * 18.0 - cam_x * 0.15) % W
        y = (by + t_s * vy + math.cos(t_s * 0.8 + ph) * 14.0 - cam_y * 0.15) % H
        pulse = 0.55 + 0.45 * math.sin(t_s * 2.1 + ph)
        a = int(round(135 * pulse * opacity))
        d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 238, 175, a))
    return ov


def apply_global_film_grade(img: Image.Image, t_ms: float, cfg: dict | bool | None) -> Image.Image:
    """Apply unifying post-composite color grade, split-tone, bloom, vignette, and living film grain."""
    if not cfg:
        return img
    if isinstance(cfg, bool):
        preset, grain_amt, vig_amt = "sunlit_comic", 0.028, 0.14
        cfg_d: dict = {}
    else:
        if cfg.get("enabled", True) is False:
            return img
        cfg_d = cfg
        preset = str(cfg.get("preset", "sunlit_comic")).lower()
        st_preset = SPLIT_TONE_PRESETS.get(preset)
        if st_preset:
            def_grain = float(st_preset.get("grain", 0.028))
            def_vig = float(st_preset.get("vignette", 0.18))
        else:
            def_grain = 0.016 if preset == "nordic_editorial" else 0.028
            def_vig = 0.08 if preset == "nordic_editorial" else 0.14
        grain_amt = float(cfg.get("grain", def_grain))
        vig_amt = float(cfg.get("vignette", def_vig))

    st_p = SPLIT_TONE_PRESETS.get(preset) or {}
    bloom_amt = max(0.0, min(0.5, float(cfg_d.get("bloom", st_p.get("bloom", 0.0)))))
    has_custom_grade = any(
        cfg_d.get(k) is not None for k in ("shadowTint", "highlightTint", "tint", "brightness", "contrast", "saturation", "shadowLift")
    )
    if preset == "clean" and grain_amt <= 0.001 and vig_amt <= 0.001 and bloom_amt <= 0.001 and not has_custom_grade:
        return img

    rgb = img.convert("RGB")
    tint = np.array([1.0, 1.0, 1.0], dtype=np.float32)
    def_contrast = 1.0
    def_sat = 1.0

    if st_p:
        def_contrast = float(st_p.get("contrast", 1.0))
        def_sat = float(st_p.get("saturation", 1.0))
    elif preset == "sunlit_comic":
        def_contrast, def_sat = 1.06, 1.08
        tint = np.array([1.03, 1.01, 0.95], dtype=np.float32)
    elif preset == "warm_cinema":
        def_contrast, def_sat = 1.09, 1.04
        tint = np.array([1.06, 1.00, 0.91], dtype=np.float32)
    elif preset == "nordic_noir":
        def_contrast, def_sat = 1.12, 0.84
        tint = np.array([0.94, 0.98, 1.06], dtype=np.float32)
    elif preset == "nordic_editorial":
        def_contrast, def_sat = 1.03, 0.98
        tint = np.array([0.97, 0.99, 1.02], dtype=np.float32)
    elif preset == "cool_night":
        def_contrast, def_sat = 1.08, 0.96
        tint = np.array([0.92, 0.98, 1.08], dtype=np.float32)
    elif preset == "vintage_16mm":
        def_contrast, def_sat = 1.04, 0.92
        tint = np.array([1.05, 1.02, 0.92], dtype=np.float32)

    brightness = float(cfg_d.get("brightness", 1.0)) if cfg_d else 1.0
    contrast = float(cfg_d.get("contrast", def_contrast)) if cfg_d else def_contrast
    saturation = float(cfg_d.get("saturation", def_sat)) if cfg_d else def_sat

    if abs(brightness - 1.0) > 0.005:
        rgb = ImageEnhance.Brightness(rgb).enhance(max(0.2, min(2.0, brightness)))
    if abs(contrast - 1.0) > 0.005:
        rgb = ImageEnhance.Contrast(rgb).enhance(max(0.2, min(2.5, contrast)))
    if abs(saturation - 1.0) > 0.005:
        rgb = ImageEnhance.Color(rgb).enhance(max(0.0, min(2.5, saturation)))

    arr = np.asarray(rgb, dtype=np.float32)

    # Optional uniform tint override
    custom_tint = _parse_rgb_multiplier(cfg_d.get("tint")) if cfg_d else None
    if custom_tint is not None:
        tint = custom_tint
    arr = arr * tint[None, None, :]

    # Split-toning (cyan shadows / magenta highlights for Miami Vice & Neon Noir, etc.)
    sh_raw = cfg_d.get("shadowTint", st_p.get("shadowTint")) if (cfg_d or st_p) else None
    hi_raw = cfg_d.get("highlightTint", st_p.get("highlightTint")) if (cfg_d or st_p) else None
    sh_tint = _parse_rgb_multiplier(sh_raw)
    hi_tint = _parse_rgb_multiplier(hi_raw)
    split_strength = max(0.0, min(1.0, float(cfg_d.get("splitStrength", st_p.get("splitStrength", 0.6)))))
    if (sh_tint is not None or hi_tint is not None) and split_strength > 0.005:
        sh_t = sh_tint if sh_tint is not None else np.array([1.0, 1.0, 1.0], dtype=np.float32)
        hi_t = hi_tint if hi_tint is not None else np.array([1.0, 1.0, 1.0], dtype=np.float32)
        luma = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]) / 255.0
        w_sh = np.clip((0.55 - luma) / 0.55, 0.0, 1.0)[:, :, None]
        w_hi = np.clip((luma - 0.45) / 0.55, 0.0, 1.0)[:, :, None]
        tint_map = 1.0 + split_strength * (w_sh * (sh_t[None, None, :] - 1.0) + w_hi * (hi_t[None, None, :] - 1.0))
        arr = arr * tint_map

    # Optional 16mm / Eastmancolor lifted shadows (matte black floor with soft toe)
    shadow_lift = max(0.0, min(0.20, float(cfg_d.get("shadowLift", st_p.get("shadowLift", 0.0)))))
    if shadow_lift > 0.001:
        lift_px = shadow_lift * 255.0
        norm = np.clip(arr / 255.0, 0.0, 1.0)
        # Soft shadow toe: lifts deep shadows most, preserves highlight roll-off
        arr = arr + lift_px * ((1.0 - norm) ** 2.2)

    # Optional neon/16mm bloom (threshold > 175, downsample 1/4, blur r=8, upsample, additive blend)
    h, w, _ = arr.shape
    if bloom_amt > 0.005:
        bright = np.clip((arr - 175.0) / 80.0, 0.0, 1.0) * arr
        bw, bh = max(2, w // 4), max(2, h // 4)
        glow_im = Image.fromarray(np.clip(bright, 0, 255).astype(np.uint8), mode="RGB")
        glow_im = glow_im.resize((bw, bh), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=8.0))
        glow_im = glow_im.resize((w, h), Image.Resampling.BILINEAR)
        arr = arr + bloom_amt * np.asarray(glow_im, dtype=np.float32)

    if vig_amt > 0.005:
        vkey = (w, h, round(vig_amt, 3))
        mask = _VIGNETTE_CACHE.get(vkey)
        if mask is None:
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            nx = (xx / max(1.0, w - 1.0)) * 2.0 - 1.0
            ny = (yy / max(1.0, h - 1.0)) * 2.0 - 1.0
            r2 = np.clip((nx * nx + ny * ny) * 0.5, 0.0, 1.4)
            mask = np.clip(1.0 - vig_amt * np.maximum(0.0, r2 - 0.25), 0.45, 1.0)[:, :, None]
            if len(_VIGNETTE_CACHE) < 16:
                _VIGNETTE_CACHE[vkey] = mask
        arr = arr * mask

    if grain_amt > 0.002:
        seed = int(math.floor(float(t_ms) / 42.0)) % 997
        rng = np.random.default_rng(seed)
        # Coarse 2x2 film grain is faster and looks authentic at 1080p
        gh, gw = max(2, h // 2), max(2, w // 2)
        noise_half = rng.normal(0.0, 255.0 * grain_amt, size=(gh, gw, 1)).astype(np.float32)
        noise = np.repeat(np.repeat(noise_half, 2, axis=0), 2, axis=1)[:h, :w, :]
        arr = arr + noise

    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")


def apply_visual_glue(
    img: Image.Image,
    t_ms: float,
    vg_cfg: dict | None,
    *,
    proxy_fast: bool = False,
) -> Image.Image:
    """Apply unifying global visual_glue grade ('none'|'film_warm'|'cool_slate'|'mono_soft') & temporal grain."""
    if not isinstance(vg_cfg, dict) or vg_cfg.get("enabled", True) is False:
        return img
    grade = str(vg_cfg.get("grade_preset") or "none").strip().lower()
    grain_amt = max(0.0, min(1.0, float(vg_cfg.get("grain_amount", 0.0) or 0.0)))
    if grade == "none" and (proxy_fast or grain_amt <= 0.001):
        return img

    has_alpha = img.mode == "RGBA"
    alpha_ch = img.getchannel("A") if has_alpha else None
    rgb = img.convert("RGB")

    if grade == "film_warm":
        rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
        rgb = ImageEnhance.Color(rgb).enhance(1.06)
        tint = np.array([1.07, 1.01, 0.90], dtype=np.float32)
    elif grade == "cool_slate":
        rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
        rgb = ImageEnhance.Color(rgb).enhance(0.90)
        tint = np.array([0.92, 0.98, 1.08], dtype=np.float32)
    elif grade == "mono_soft":
        rgb = ImageEnhance.Color(rgb).enhance(0.0)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
        tint = np.array([1.01, 1.00, 0.98], dtype=np.float32)
    else:
        tint = np.array([1.0, 1.0, 1.0], dtype=np.float32)

    arr = np.asarray(rgb, dtype=np.float32) * tint[None, None, :]

    if grade == "mono_soft":
        norm = np.clip(arr / 255.0, 0.0, 1.0)
        arr = arr + 10.0 * ((1.0 - norm) ** 2.0)

    if (not proxy_fast) and grain_amt > 0.001:
        h, w, _ = arr.shape
        seed = int(math.floor(float(t_ms) / 40.0)) % 997
        rng = np.random.default_rng(seed)
        std = grain_amt * 18.0
        gh, gw = max(2, h // 2), max(2, w // 2)
        noise_half = rng.normal(0.0, std, size=(gh, gw, 1)).astype(np.float32)
        noise = np.repeat(np.repeat(noise_half, 2, axis=0), 2, axis=1)[:h, :w, :]
        arr = arr + noise

    out_rgb = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
    if has_alpha and alpha_ch is not None:
        out_rgba = out_rgb.convert("RGBA")
        out_rgba.putalpha(alpha_ch)
        return out_rgba
    return out_rgb
