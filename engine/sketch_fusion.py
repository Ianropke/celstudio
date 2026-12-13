"""CelStudio v8.2 Photo-Sketch Fusion: Blend modes, watercolor bleed masks, paper texture, geometry-locked stylization, animated ink paths & scrapbook frames."""

import math
import os
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from engine.depth_matte import extract_ink_contours

_BLEED_NOISE_CACHE: dict[tuple[int, int, int], np.ndarray] = {}
_RADIAL_FIELD_CACHE: dict[tuple[int, int, int], np.ndarray] = {}
_TORN_MASK_CACHE: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}
_PAPER_ARR_CACHE: dict[tuple[str, int, int], np.ndarray] = {}
_PAPER_IMG_CACHE: dict[tuple[str, int, int], Image.Image] = {}


def _hex_rgb(val: str | tuple, default=(184, 59, 42)) -> tuple[int, int, int]:
    if isinstance(val, (tuple, list)) and len(val) >= 3:
        return (int(val[0]), int(val[1]), int(val[2]))
    s = str(val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def _load_serif_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    cands = (
        [
            "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
            "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
            "/Library/Fonts/Arial Bold.ttf",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Georgia.ttf",
            "/System/Library/Fonts/Supplemental/Georgia Italic.ttf",
            "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    )
    for fp in cands:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, max(10, int(size)))
            except Exception:
                pass
    return ImageFont.load_default()


def blend_rgba(base_rgba: Image.Image, top_rgba: Image.Image, mode: str = "normal") -> Image.Image:
    """Composite top_rgba over base_rgba supporting normal, multiply, soft_light, overlay, screen."""
    mode = (mode or "normal").strip().lower()
    base = base_rgba.convert("RGBA")
    top = top_rgba.convert("RGBA")
    if top.size != base.size:
        top = top.resize(base.size, Image.Resampling.BILINEAR)

    if mode == "normal":
        out = base.copy()
        out.alpha_composite(top)
        return out

    bbox = top.getbbox()
    if not bbox:
        return base.copy()

    x0, y0, x1, y1 = bbox
    # Native C-level Pillow fast path for multiply/screen over opaque canvas (10x faster than float32 NumPy)
    if mode in ("multiply", "screen"):
        b_reg = base.crop((x0, y0, x1, y1))
        b_ext = b_reg.getchannel("A").getextrema()
        if b_ext and b_ext[0] >= 250:
            s_reg = top.crop((x0, y0, x1, y1))
            b_rgb = b_reg.convert("RGB")
            s_rgb = s_reg.convert("RGB")
            blended_rgb = ImageChops.multiply(b_rgb, s_rgb) if mode == "multiply" else ImageChops.screen(b_rgb, s_rgb)
            comp_rgb = Image.composite(blended_rgb, b_rgb, s_reg.getchannel("A"))
            out = base.copy()
            out.paste(comp_rgb.convert("RGBA"), (x0, y0))
            return out

    b_crop = np.asarray(base.crop((x0, y0, x1, y1)), dtype=np.float32) / 255.0
    s_crop = np.asarray(top.crop((x0, y0, x1, y1)), dtype=np.float32) / 255.0

    B = b_crop[:, :, :3]
    a_b = b_crop[:, :, 3:4]
    S = s_crop[:, :, :3]
    a_s = s_crop[:, :, 3:4]

    if mode == "multiply":
        blended = B * S
    elif mode == "screen":
        blended = 1.0 - (1.0 - B) * (1.0 - S)
    elif mode == "overlay":
        blended = np.where(B < 0.5, 2.0 * B * S, 1.0 - 2.0 * (1.0 - B) * (1.0 - S))
    elif mode == "soft_light":
        blended = (1.0 - 2.0 * S) * (B ** 2) + 2.0 * S * B
    else:
        blended = S

    # Porter-Duff src-over with custom separable blend term when backdrop exists
    out_a = a_s + a_b * (1.0 - a_s)
    num_rgb = (1.0 - a_s) * a_b * B + a_s * ((1.0 - a_b) * S + a_b * blended)
    out_rgb = np.where(out_a > 1e-5, num_rgb / np.maximum(1e-5, out_a), 0.0)
    comp = np.dstack([np.clip(out_rgb * 255.0, 0, 255), np.clip(out_a * 255.0, 0, 255)]).astype(np.uint8)

    out = base.copy()
    out.paste(Image.fromarray(comp, mode="RGBA"), (x0, y0))
    return out


def get_watercolor_bleed_noise(w: int, h: int, seed: int = 17) -> np.ndarray:
    """Cached multi-octave smooth watercolor granulation field in [0.0, 1.0]."""
    key = (int(w), int(h), int(seed))
    cached = _BLEED_NOISE_CACHE.get(key)
    if cached is not None:
        return cached

    rng = np.random.default_rng(int(seed) & 0xFFFFFFFF)
    acc = np.zeros((h, w), dtype=np.float32)
    weights = [(0.55, 22, 38), (0.30, 52, 92), (0.15, 110, 190)]
    for wt, ow, oh in weights:
        sw = max(8, min(w, ow))
        sh = max(8, min(h, oh))
        grid = (rng.random((sh, sw), dtype=np.float32) * 255.0).astype(np.uint8)
        up = Image.fromarray(grid, mode="L").resize((w, h), Image.Resampling.BILINEAR)
        acc += (np.asarray(up, dtype=np.float32) / 255.0) * wt

    lo, hi = float(acc.min()), float(acc.max())
    norm = np.clip((acc - lo) / max(1e-4, hi - lo), 0.0, 1.0).astype(np.float32)
    if len(_BLEED_NOISE_CACHE) > 24:
        _BLEED_NOISE_CACHE.clear()
    _BLEED_NOISE_CACHE[key] = norm
    return norm


def apply_watercolor_bleed_mask(
    im_rgba: Image.Image,
    progress: float = 1.0,
    mode: str = "torn",
    edge_softness: float = 0.14,
    water_bloom: float = 0.24,
    seed: int = 17,
    border_inset: float = 0.045,
) -> Image.Image:
    """Apply organic torn-paper edges or blooming watercolor reveal mask with wet-pigment rim darkening."""
    im = im_rgba.convert("RGBA")
    w, h = im.size
    noise = get_watercolor_bleed_noise(w, h, seed=seed)
    soft = max(0.03, float(edge_softness))

    if mode == "reveal":
        u = max(0.0, min(1.0, float(progress)))
        if u >= 0.999:
            return im
        r_key = (w, h, int(seed))
        field = _RADIAL_FIELD_CACHE.get(r_key)
        if field is None:
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            dx = (xx / max(1, w) - 0.5) * 1.45
            dy = (yy / max(1, h) - 0.5) * 1.45
            field = (np.sqrt(dx * dx + dy * dy) * 0.55 + noise * 0.52).astype(np.float32)
            if len(_RADIAL_FIELD_CACHE) > 16:
                _RADIAL_FIELD_CACHE.clear()
            _RADIAL_FIELD_CACHE[r_key] = field
        threshold = -0.08 + u * 1.18
        alpha_f = np.clip((threshold - field) / soft + 0.5, 0.0, 1.0)
        bloom_band = np.clip(1.0 - np.abs(alpha_f - 0.55) / 0.40, 0.0, 1.0) * (alpha_f > 0.04)
        darken = 1.0 - float(water_bloom) * bloom_band
    else:
        # "torn": cached per geometry/seed/inset/bloom so per-frame overhead is ~8ms
        t_key = (w, h, round(soft, 3), round(float(water_bloom), 3), int(seed), round(float(border_inset), 4))
        cached_t = _TORN_MASK_CACHE.get(t_key)
        if cached_t is None:
            inset = max(0.01, min(0.20, float(border_inset)))
            xs = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
            ys = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
            d_edge = np.minimum(np.minimum(xs, 1.0 - xs), np.minimum(ys, 1.0 - ys))
            jitter = (noise - 0.5) * (inset * 1.35)
            alpha_f = np.clip((d_edge - inset + jitter) / max(0.008, soft * inset * 2.2) + 0.5, 0.0, 1.0).astype(np.float32)
            bloom_band = np.clip(1.0 - np.abs(alpha_f - 0.55) / 0.40, 0.0, 1.0) * (alpha_f > 0.04)
            darken = (1.0 - float(water_bloom) * bloom_band).astype(np.float32)
            if len(_TORN_MASK_CACHE) > 24:
                _TORN_MASK_CACHE.clear()
            _TORN_MASK_CACHE[t_key] = (alpha_f, darken)
        else:
            alpha_f, darken = cached_t

    arr = np.asarray(im, dtype=np.float32)
    orig_a = arr[:, :, 3] / 255.0
    final_a = orig_a * alpha_f
    rgb = np.where((final_a > 0.005)[:, :, None], np.clip(arr[:, :, :3] * darken[:, :, None], 0.0, 255.0), 0.0)
    out = np.dstack([rgb.astype(np.uint8), np.clip(final_a * 255.0, 0.0, 255.0).astype(np.uint8)])
    return Image.fromarray(out, mode="RGBA")


def get_paper_tile_rgb(w: int, h: int, paper_path: str | None = None) -> Image.Image:
    """Return cached physical or procedural RGB paper texture resized to (w, h)."""
    cache_id = os.path.abspath(paper_path) if (paper_path and os.path.exists(paper_path)) else "__procedural_paper__"
    key = (cache_id, int(w), int(h))
    p_im = _PAPER_IMG_CACHE.get(key)
    if p_im is not None:
        return p_im
    paper_norm = _PAPER_ARR_CACHE.get(key)
    if paper_norm is None:
        if paper_path and os.path.exists(paper_path):
            with Image.open(paper_path) as pim:
                p_rgb = ImageOps.fit(ImageOps.exif_transpose(pim).convert("RGB"), (w, h), method=Image.Resampling.BILINEAR)
            arr = np.asarray(p_rgb, dtype=np.float32) / 255.0
            mean_v = max(0.2, float(arr.mean()))
            paper_norm = np.clip(arr / mean_v * 0.96, 0.65, 1.05).astype(np.float32)
        else:
            grain = get_watercolor_bleed_noise(w, h, seed=91)
            finer = get_watercolor_bleed_noise(w, h, seed=203)
            val = 0.91 + (grain * 0.6 + finer * 0.4) * 0.11
            paper_norm = np.dstack([val * 1.00, val * 0.99, val * 0.95]).astype(np.float32)
        if len(_PAPER_ARR_CACHE) > 8:
            _PAPER_ARR_CACHE.clear()
        _PAPER_ARR_CACHE[key] = paper_norm
    p_im = Image.fromarray(np.clip(paper_norm * 255.0, 0, 255).astype(np.uint8), mode="RGB")
    if len(_PAPER_IMG_CACHE) > 8:
        _PAPER_IMG_CACHE.clear()
    _PAPER_IMG_CACHE[key] = p_im
    return p_im


def apply_paper_texture_overlay(
    canvas_rgba: Image.Image,
    paper_path: str | None = None,
    strength: float = 0.20,
    mode: str = "multiply",
) -> Image.Image:
    """Apply cached physical rice/watercolor paper grain globally across photos and drawings."""
    s = max(0.0, min(1.0, float(strength)))
    if s <= 0.005:
        return canvas_rgba
    w, h = canvas_rgba.size
    cache_id = os.path.abspath(paper_path) if (paper_path and os.path.exists(paper_path)) else "__procedural_paper__"
    key = (cache_id, int(w), int(h))
    paper_norm = _PAPER_ARR_CACHE.get(key)

    if paper_norm is None:
        if paper_path and os.path.exists(paper_path):
            with Image.open(paper_path) as pim:
                p_rgb = ImageOps.fit(ImageOps.exif_transpose(pim).convert("RGB"), (w, h), method=Image.Resampling.BILINEAR)
            arr = np.asarray(p_rgb, dtype=np.float32) / 255.0
            # Center brightness around ~0.95 so multiply grain adds tooth without muddying whites
            mean_v = max(0.2, float(arr.mean()))
            paper_norm = np.clip(arr / mean_v * 0.96, 0.65, 1.05).astype(np.float32)
        else:
            grain = get_watercolor_bleed_noise(w, h, seed=91)
            finer = get_watercolor_bleed_noise(w, h, seed=203)
            val = 0.91 + (grain * 0.6 + finer * 0.4) * 0.11
            paper_norm = np.dstack([val * 1.00, val * 0.99, val * 0.95]).astype(np.float32)
        if len(_PAPER_ARR_CACHE) > 8:
            _PAPER_ARR_CACHE.clear()
        _PAPER_ARR_CACHE[key] = paper_norm

    mode_l = (mode or "multiply").lower()
    if mode_l == "multiply":
        p_im = _PAPER_IMG_CACHE.get(key)
        if p_im is None:
            p_im = Image.fromarray(np.clip(paper_norm * 255.0, 0, 255).astype(np.uint8), mode="RGB")
            if len(_PAPER_IMG_CACHE) > 8:
                _PAPER_IMG_CACHE.clear()
            _PAPER_IMG_CACHE[key] = p_im
        b_rgb = canvas_rgba.convert("RGB")
        mult = ImageChops.multiply(b_rgb, p_im)
        blended_rgb = Image.blend(b_rgb, mult, s).convert("RGBA")
        if canvas_rgba.mode == "RGBA":
            blended_rgb.putalpha(canvas_rgba.getchannel("A"))
        return blended_rgb

    base = np.asarray(canvas_rgba.convert("RGBA"), dtype=np.float32)
    b_rgb = base[:, :, :3] / 255.0
    if mode_l == "soft_light":
        blended = (1.0 - 2.0 * paper_norm) * (b_rgb ** 2) + 2.0 * paper_norm * b_rgb
    else:
        blended = b_rgb * paper_norm
    out_rgb = np.clip((b_rgb * (1.0 - s) + blended * s) * 255.0, 0.0, 255.0).astype(np.uint8)
    out = np.dstack([out_rgb, base[:, :, 3].astype(np.uint8)])
    return Image.fromarray(out, mode="RGBA")


def stylize_photo_watercolor(
    im_or_rgba: Image.Image,
    ink_strength: float = 0.65,
    warmth: float = 0.16,
) -> Image.Image:
    """Create a 100%-stylized watercolor + ink version sharing exact pixel geometry with input image."""
    rgba = im_or_rgba.convert("RGBA")
    w, h = rgba.size
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")

    # Downscale 0.5x for painterly watercolor wash clustering, then restore crisp resolution
    pw, ph = max(32, w // 2), max(32, h // 2)
    paint = rgb.resize((pw, ph), Image.Resampling.BILINEAR)
    paint = paint.filter(ImageFilter.MedianFilter(size=5)).filter(ImageFilter.SMOOTH_MORE)
    paint = ImageEnhance.Color(paint).enhance(1.16)
    paint_up = paint.resize((w, h), Image.Resampling.BICUBIC)

    # Warm cream paper pigment wash
    w_amt = max(0.0, min(0.5, float(warmth)))
    if w_amt > 0.01:
        p_arr = np.asarray(paint_up, dtype=np.float32)
        cream = np.array([250.0, 241.0, 224.0], dtype=np.float32)
        p_arr = p_arr * (1.0 - w_amt) + cream[None, None, :] * w_amt
        paint_up = Image.fromarray(np.clip(p_arr, 0, 255).astype(np.uint8), mode="RGB")

    out_rgba = paint_up.convert("RGBA")
    if float(ink_strength) > 0.02:
        ink = extract_ink_contours(rgb, strength=float(ink_strength), transparent_bg=True)
        out_rgba = blend_rgba(out_rgba, ink, mode="multiply")

    out_rgba.putalpha(alpha)
    return out_rgba


def _catmull_rom_chain(pts: list[tuple[float, float]], samples_per_seg: int = 16) -> list[tuple[float, float]]:
    if len(pts) < 3:
        return pts
    ext = [pts[0]] + list(pts) + [pts[-1]]
    out: list[tuple[float, float]] = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for s in range(samples_per_seg):
            t = s / samples_per_seg
            t2, t3 = t * t, t * t * t
            x = 0.5 * (
                (2 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3
            )
            out.append((x, y))
    out.append(pts[-1])
    return out


def draw_ink_path_layer(W: int, H: int, layer: dict, t_ms: float) -> Image.Image:
    """Render an animated progressive trim-path hand-inked stroke, arrow, and pinned station labels."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    raw_pts = layer.get("points") or []
    if len(raw_pts) < 2:
        return ov

    # Convert normalized <= 1.0 coordinates or pixel coordinates seamlessly
    pts: list[tuple[float, float]] = []
    is_norm = all(0.0 <= float(p[0]) <= 1.5 and 0.0 <= float(p[1]) <= 1.5 for p in raw_pts)
    for p in raw_pts:
        px = float(p[0]) * W if is_norm else float(p[0])
        py = float(p[1]) * H if is_norm else float(p[1])
        pts.append((px, py))

    dense = _catmull_rom_chain(pts, 18) if layer.get("curved", True) else pts
    # Line boil on stroke vertices at 8 fps
    if layer.get("lineBoil", True):
        step = int(max(0, t_ms) // 125)
        seed = int(layer.get("seed") or 19)
        dense = [
            (
                x + math.sin(step * 2.1 + idx * 0.9 + seed) * 1.4,
                y + math.cos(step * 1.7 + idx * 1.1 + seed) * 1.4,
            )
            for idx, (x, y) in enumerate(dense)
        ]

    # Cumulative arc lengths
    cum = [0.0]
    for i in range(1, len(dense)):
        cum.append(cum[-1] + math.hypot(dense[i][0] - dense[i - 1][0], dense[i][1] - dense[i - 1][1]))
    total_len = max(1e-3, cum[-1])

    start_ms = float(layer.get("drawStartMs") if layer.get("drawStartMs") is not None else (layer.get("inMs") or 0.0))
    end_ms = float(layer.get("drawEndMs") if layer.get("drawEndMs") is not None else (start_ms + 1600.0))
    if end_ms <= start_ms:
        prog = 1.0 if t_ms >= start_ms else 0.0
    else:
        u = max(0.0, min(1.0, (t_ms - start_ms) / (end_ms - start_ms)))
        # Smooth cubic easeInOut
        prog = u * u * (3.0 - 2.0 * u)

    if prog <= 0.01:
        return ov

    target_len = total_len * prog
    drawn: list[tuple[float, float]] = [dense[0]]
    for i in range(1, len(dense)):
        if cum[i] <= target_len:
            drawn.append(dense[i])
        else:
            seg = max(1e-4, cum[i] - cum[i - 1])
            frac = (target_len - cum[i - 1]) / seg
            drawn.append((
                dense[i - 1][0] + (dense[i][0] - dense[i - 1][0]) * frac,
                dense[i - 1][1] + (dense[i][1] - dense[i - 1][1]) * frac,
            ))
            break

    if len(drawn) < 2:
        return ov

    col = _hex_rgb(layer.get("color", "#B83B2A"), default=(184, 59, 42))
    ink_dark = (30, 26, 22)
    width = max(2, int(round(float(layer.get("width") or 8))))
    d = ImageDraw.Draw(ov)

    # Soft cream paper halo under stroke so routes/callouts pop cleanly over dark rocks or photos
    halo_col = (252, 246, 234, 150)
    if layer.get("halo", True):
        for i in range(len(drawn) - 1):
            d.line([drawn[i], drawn[i + 1]], fill=halo_col, width=width + 6)

    if layer.get("dashed"):
        for i in range(0, len(drawn) - 1, 2):
            d.line([drawn[i], drawn[i + 1]], fill=(*col, 240), width=width)
    else:
        for i in range(len(drawn) - 1):
            d.line([drawn[i], drawn[i + 1]], fill=(*col, 245), width=width)
        # Subtle dry-brush double edge
        d.line([(p[0] + 1.5, p[1] - 1.0) for p in drawn[::2]], fill=(*ink_dark, 85), width=max(1, width // 3))

    # Moving tip dot / arrow head
    tip = drawn[-1]
    prev = drawn[-2]
    if layer.get("arrowEnd") and prog > 0.12:
        ang = math.atan2(tip[1] - prev[1], tip[0] - prev[0])
        head_len = max(16, width * 2.6)
        p_l = (tip[0] - head_len * math.cos(ang - 0.52), tip[1] - head_len * math.sin(ang - 0.52))
        p_r = (tip[0] - head_len * math.cos(ang + 0.52), tip[1] - head_len * math.sin(ang + 0.52))
        d.line([p_l, tip, p_r], fill=(*col, 250), width=max(3, width))
    elif prog < 0.99:
        r = max(5, width * 0.75)
        d.ellipse((tip[0] - r, tip[1] - r, tip[0] + r, tip[1] + r), fill=(*col, 255), outline=(252, 246, 234, 240), width=2)

    # Station markers & handwritten labels revealed as path passes them
    font = _load_serif_font(int(layer.get("fontSize") or round(W * 0.030)), bold=True)
    for mk in layer.get("markers") or []:
        at = max(0.0, min(1.0, float(mk.get("at", 0.0))))
        if prog + 0.02 < at:
            continue
        tgt = at * total_len
        mx, my = dense[-1]
        for i in range(1, len(dense)):
            if cum[i] >= tgt:
                mx, my = dense[i]
                break
        mr = max(6, int(width * 0.9))
        d.ellipse((mx - mr - 3, my - mr - 3, mx + mr + 3, my + mr + 3), fill=(252, 246, 234, 235))
        d.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(*col, 255), outline=(30, 26, 22, 230), width=2)
        lbl = str(mk.get("label") or "").strip()
        if lbl:
            ox, oy = (mk.get("offset") or [16, -24])
            lx, ly = mx + float(ox), my + float(oy)
            tb = d.textbbox((lx, ly), lbl, font=font)
            pad = 8
            d.rounded_rectangle((tb[0] - pad, tb[1] - pad // 2, tb[2] + pad, tb[3] + pad // 2), radius=8, fill=(252, 246, 234, 215), outline=(*col, 150), width=2)
            d.text((lx, ly), lbl, font=font, fill=(28, 24, 20, 250))

    # Main single callout label
    main_lbl = str(layer.get("label") or "").strip()
    if main_lbl and prog >= float(layer.get("labelAt", 0.55)):
        fade = min(1.0, (prog - float(layer.get("labelAt", 0.55))) / 0.25 + 0.35)
        lx, ly = drawn[-1]
        ox, oy = layer.get("labelOffset") or [18, -42]
        tx = max(40.0, min(W - 340.0, lx + float(ox)))
        ty = max(170.0, min(H - 360.0, ly + float(oy)))
        tb = d.textbbox((tx, ty), main_lbl, font=font)
        a_fill = int(round(235 * fade))
        d.rounded_rectangle((tb[0] - 10, tb[1] - 6, tb[2] + 10, tb[3] + 6), radius=10, fill=(252, 246, 234, int(round(220 * fade))), outline=(*col, a_fill), width=2)
        d.text((tx, ty), main_lbl, font=font, fill=(28, 24, 20, a_fill))

    return ov


def apply_scrapbook_frame(im_rgba: Image.Image, cfg: dict | bool | None) -> Image.Image:
    """Apply torn watercolor edge, soft paper drop-shadow, and translucent washi tape strips (no rigid rects)."""
    if not cfg:
        return im_rgba
    c = {} if isinstance(cfg, bool) else dict(cfg)
    if c.get("enabled") is False:
        return im_rgba

    w, h = im_rgba.size
    pad = max(18, int(round(min(w, h) * 0.045)))
    torn = apply_watercolor_bleed_mask(
        im_rgba,
        mode="torn",
        edge_softness=float(c.get("edgeSoftness", 0.14)),
        water_bloom=float(c.get("waterBloom", 0.24)),
        seed=int(c.get("seed", 42)),
        border_inset=float(c.get("borderInset", 0.042)),
    )

    out = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    if c.get("shadow", True):
        sh_a = torn.getchannel("A").point(lambda v: int(v * 0.34))
        sh = Image.new("RGBA", torn.size, (34, 26, 18, 0))
        sh.putalpha(sh_a)
        sh = sh.filter(ImageFilter.GaussianBlur(radius=max(6.0, pad * 0.42)))
        out.alpha_composite(sh, (pad + int(pad * 0.30), pad + int(pad * 0.42)))

    out.alpha_composite(torn, (pad, pad))

    if c.get("tape", True):
        t_col = _hex_rgb(c.get("tapeColor", "#E6D2A2"), default=(230, 210, 162))
        tw = max(48, int(round(w * 0.22)))
        th = max(16, int(round(h * 0.036)))
        tape = Image.new("RGBA", (tw, th), (*t_col, 175))
        td = ImageDraw.Draw(tape)
        td.line([(0, 0), (tw, 0)], fill=(255, 252, 240, 140), width=2)
        td.line([(0, th - 1), (tw, th - 1)], fill=(120, 100, 70, 90), width=1)
        tape_l = tape.rotate(18, expand=True, resample=Image.Resampling.BILINEAR)
        out.alpha_composite(tape_l, (pad + int(w * 0.06), max(0, pad - th // 3)))
        if c.get("doubleTape", False):
            tape_r = tape.rotate(-16, expand=True, resample=Image.Resampling.BILINEAR)
            out.alpha_composite(tape_r, (pad + w - tape_r.width - int(w * 0.05), max(0, pad - th // 3)))

    return out


def draw_editorial_title_card(W: int, H: int, layer: dict, t_ms: float) -> Image.Image:
    """Render crisp editorial serif title/subtitle/seal inside Instagram 9:16 safe zones."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    title = str(layer.get("title") or "").strip()
    subtitle = str(layer.get("subtitle") or "").strip()
    seal = str(layer.get("sealLabel") or "").strip()
    caption = str(layer.get("caption") or "").strip()
    if not any([title, subtitle, caption]):
        return ov

    d = ImageDraw.Draw(ov)
    pos = (layer.get("textPosition") or "bottom").lower()
    ink = (30, 26, 22)
    red = _hex_rgb(layer.get("sealColor", "#B83B2A"), default=(184, 59, 42))

    # Simple fade envelope at layer in/out
    in_ms = float(layer.get("inMs") or 0.0)
    out_ms = float(layer.get("outMs") if layer.get("outMs") is not None else 999999.0)
    if in_ms <= 1.0:
        fade_in = 1.0 if t_ms >= 0.0 else 0.0
    else:
        fade_in = min(1.0, max(0.0, (t_ms - in_ms) / 200.0)) if t_ms >= in_ms else 0.0
    fade_out = min(1.0, max(0.0, (out_ms - t_ms) / 260.0)) if out_ms < 900000 else 1.0
    a_mul = min(fade_in, fade_out)
    if a_mul <= 0.02:
        return ov

    if caption and not title:
        cfont = _load_serif_font(int(round(W * 0.036)), bold=False)
        tb = d.textbbox((0, 0), caption, font=cfont)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        cx = (W - tw) // 2
        cy = H - 395 if pos != "top" else 175
        px, py = 28, 12
        d.rounded_rectangle(
            (cx - px, cy - py, cx + tw + px, cy + th + py),
            radius=16,
            fill=(252, 246, 234, int(round(218 * a_mul))),
            outline=(184, 59, 42, int(round(110 * a_mul))),
            width=2,
        )
        d.text((cx, cy - tb[1]), caption, font=cfont, fill=(*ink, int(round(248 * a_mul))))
        return ov

    tfont = _load_serif_font(int(round(W * 0.068)), bold=True)
    sfont = _load_serif_font(int(round(W * 0.034)), bold=False)
    tb = d.textbbox((0, 0), title, font=tfont)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    sb = d.textbbox((0, 0), subtitle, font=sfont) if subtitle else (0, 0, 0, 0)
    sw, sh = sb[2] - sb[0], sb[3] - sb[1]

    box_w = max(tw, sw) + 84
    box_h = th + (sh + 24 if subtitle else 0) + (54 if seal else 0) + 52
    bx = (W - box_w) // 2
    by = 165 if pos == "top" else (H - 365 - box_h)

    d.rounded_rectangle(
        (bx, by, bx + box_w, by + box_h),
        radius=20,
        fill=(252, 246, 234, int(round(238 * a_mul))),
        outline=(*red, int(round(145 * a_mul))),
        width=2,
    )
    y_cur = by + 24
    if seal:
        elfont = _load_serif_font(int(round(W * 0.022)), bold=True)
        eb = d.textbbox((0, 0), seal, font=elfont)
        ew, eh = eb[2] - eb[0], eb[3] - eb[1]
        sx = (W - ew) // 2
        d.rounded_rectangle((sx - 16, y_cur, sx + ew + 16, y_cur + eh + 14), radius=6, fill=(*red, int(round(235 * a_mul))))
        d.text((sx, y_cur + 5 - eb[1]), seal, font=elfont, fill=(252, 246, 234, int(round(250 * a_mul))))
        y_cur += eh + 28

    d.text(((W - tw) // 2, y_cur - tb[1]), title, font=tfont, fill=(*ink, int(round(250 * a_mul))))
    y_cur += th + 18
    if subtitle:
        d.text(((W - sw) // 2, y_cur - sb[1]), subtitle, font=sfont, fill=(65, 58, 50, int(round(235 * a_mul))))

    return ov
