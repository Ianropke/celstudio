"""Sunlit Spider-Verse / Pop Comic visual engine, comic bubbles, SFX, and vector TIME cover overlay.

Color palette (strictly warm, sunlit, high-contrast — zero dark blue backdrops):
  - Sunlit yellow: #FFD84D
  - Warm paper cream: #FFF6E5
  - Pale peach: #FFE0B5
  - Coral red: #FF4D5A
  - Mango orange: #FF8C24
  - Hot magenta: #FF3B8D
  - Crisp cyan: #38D9F5
  - Deep ink black: #141418
  - FCK Royal Blue: #0B3C83
"""

import math
import os
import random
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

PALETTE = {
    "yellow": "#FFD84D",
    "cream": "#FFF6E5",
    "peach": "#FFE0B5",
    "coral": "#FF4D5A",
    "mango": "#FF8C24",
    "magenta": "#FF3B8D",
    "cyan": "#38D9F5",
    "ink": "#141418",
    "fckBlue": "#0B3C83",
    "timeRed": "#D71920",
}

_FONT_MAP = {
    "comic": [
        "/System/Library/Fonts/Supplemental/ChalkboardSE.ttc",
        "/System/Library/Fonts/Supplemental/Comic Sans MS Bold.ttf",
        "/System/Library/Fonts/MarkerFelt.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ],
    "sfx": [
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "/System/Library/Fonts/Supplemental/Arial Black.ttf",
        "/System/Library/Fonts/Supplemental/Futura.ttc",
    ],
    "serif": [
        "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
        "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
        "/System/Library/Fonts/Times.ttc",
    ],
    "sans": [
        "/System/Library/Fonts/Supplemental/Arial Black.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ],
    "mono": [
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Courier.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
}


def get_font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_MAP.get(kind, _FONT_MAP["sans"]):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, max(8, int(size)))
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=max(8, int(size)))
    except TypeError:
        return ImageFont.load_default()


def apply_spiderverse_grade(
    im: Image.Image,
    halftone: float = 0.22,
    grain: float = 0.05,
    warm_boost: float = 1.10,
) -> Image.Image:
    """Apply warm sunlit Pop-Comic grade, Ben-Day halftone dots, and tactile paper grain."""
    has_alpha = im.mode == "RGBA"
    alpha = im.getchannel("A") if has_alpha else None
    rgb = im.convert("RGB")

    # Contrast & warm sunlit push
    rgb = ImageEnhance.Contrast(rgb).enhance(1.16)
    rgb = ImageEnhance.Color(rgb).enhance(1.22)
    arr = np.asarray(rgb, dtype=np.float32)

    # Lift shadows slightly out of dead mud and warm up highlights toward cream/sun yellow
    arr[:, :, 0] = np.clip(arr[:, :, 0] * warm_boost + 6.0, 0, 255)
    arr[:, :, 1] = np.clip(arr[:, :, 1] * (1.0 + (warm_boost - 1.0) * 0.65) + 3.0, 0, 255)
    arr[:, :, 2] = np.clip(arr[:, :, 2] * 0.94, 0, 255)

    h, w, _ = arr.shape
    if halftone > 0:
        # Coarse Ben-Day screen-print dot grid at 45-degree feel
        step = max(6, int(round(min(w, h) / 135)))
        yy, xx = np.mgrid[0:h, 0:w]
        u = ((xx + yy) % step) / float(step) - 0.5
        v = ((xx - yy) % step) / float(step) - 0.5
        dist = np.sqrt(u * u + v * v)
        lum = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]) / 255.0
        # Larger dots in midtones/shadows, clean highlights
        dot_radius = np.clip((0.82 - lum) * 0.48, 0.04, 0.42)
        dot_mask = (dist < dot_radius).astype(np.float32)[:, :, None]
        arr = arr * (1.0 - halftone * 0.45 * dot_mask)

    if grain > 0:
        rng = np.random.default_rng(42)
        noise = rng.normal(0.0, 255.0 * grain, size=(h, w, 1)).astype(np.float32)
        arr = np.clip(arr + noise, 0, 255)

    out = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    if has_alpha and alpha is not None:
        out = out.convert("RGBA")
        out.putalpha(alpha)
    return out


def apply_cmyk_split(im: Image.Image, offset_px: int = 10) -> Image.Image:
    """3-frame coral-red (#FF4D5A) / light-cyan (#38D9F5) CMYK print misregistration hit."""
    if offset_px == 0:
        return im
    has_alpha = im.mode == "RGBA"
    alpha = im.getchannel("A") if has_alpha else None
    arr = np.asarray(im.convert("RGB"), dtype=np.uint8)
    out = arr.copy()
    # Shift red/coral channel right+up, shift blue/cyan left+down
    out[:, :, 0] = np.roll(arr[:, :, 0], shift=offset_px, axis=1)
    out[:, :, 2] = np.roll(arr[:, :, 2], shift=-offset_px, axis=1)
    out[:, :, 1] = np.roll(arr[:, :, 1], shift=offset_px // 3, axis=0)
    res = Image.fromarray(out, mode="RGB")
    if has_alpha and alpha is not None:
        res = res.convert("RGBA")
        res.putalpha(alpha)
    return res


def draw_ink_speed_lines(
    im: Image.Image,
    intensity: float = 0.4,
    seed: int = 0,
    focal_x: float = 0.5,
    focal_y: float = 0.5,
) -> Image.Image:
    """Draw aggressive dip-pen ink speed lines around frame edges radiating from focal point."""
    if intensity <= 0.01:
        return im
    W, H = im.size
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    rng = random.Random(1009 + seed)
    cx, cy = W * focal_x, H * focal_y
    n_lines = int(round(24 + intensity * 46))
    min_r = min(W, H) * (0.44 - min(0.18, intensity * 0.16))
    max_r = math.hypot(W, H) * 0.72
    colors = [
        (20, 20, 24, int(175 * min(1.0, intensity + 0.3))),
        (20, 20, 24, int(145 * min(1.0, intensity + 0.3))),
        (56, 217, 245, int(125 * min(1.0, intensity + 0.2))),
        (255, 77, 90, int(115 * min(1.0, intensity + 0.2))),
    ]
    for i in range(n_lines):
        ang = (i / n_lines) * math.pi * 2 + rng.uniform(-0.04, 0.04)
        r0 = min_r + rng.uniform(0, min(W, H) * 0.14)
        r1 = max_r
        x0, y0 = cx + math.cos(ang) * r0, cy + math.sin(ang) * r0
        x1, y1 = cx + math.cos(ang) * r1, cy + math.sin(ang) * r1
        col = colors[0] if i % 5 != 0 else colors[i % len(colors)]
        perp_x, perp_y = -math.sin(ang), math.cos(ang)
        thick = rng.uniform(2.0, 5.5 + intensity * 4.0)
        poly = [
            (x0, y0),
            (x1 + perp_x * thick, y1 + perp_y * thick),
            (x1 - perp_x * thick, y1 - perp_y * thick),
        ]
        d.polygon(poly, fill=col)
    base = im.convert("RGBA")
    base.alpha_composite(overlay)
    return base if im.mode == "RGBA" else base.convert("RGB")


def _wrap_lines(probe: ImageDraw.ImageDraw, text: str, font, max_w: int, pad_x: int) -> list[str]:
    lines = []
    for para in text.replace("\r", "").split("\n"):
        cur = ""
        for w in para.split(" "):
            test = (cur + " " + w) if cur else w
            if probe.textlength(test, font=font) > max_w - pad_x * 2 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = test
        lines.append(cur)
    return lines


def draw_comic_bubble(layer: dict, t_ms: float) -> Image.Image:
    """Render gritty pop-comic speech, thought, shout, banner, comicSfx, factBox, or badge layer."""
    text = str(layer.get("text") or "Hey!")
    style = layer.get("bubbleStyle") or "speech"
    fs = int(layer.get("fontSize") or (58 if style == "comicSfx" else 34))
    max_w = int(layer.get("maxWidth") or (720 if style in ("factBox", "banner", "comicSfx") else 520))

    if style == "comicSfx":
        font = get_font("sfx", fs)
        probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        lines = _wrap_lines(probe, text.upper(), font, max_w, 20)
        lh = fs * 1.05
        tw = max([probe.textlength(l, font=font) for l in lines] + [80])
        th = len(lines) * lh
        pad = 44
        img = Image.new("RGBA", (int(tw + pad * 2), int(th + pad * 2)), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        cx, cy = img.size[0] / 2, img.size[1] / 2
        fill_col = layer.get("bgColor") or PALETTE["yellow"]
        accent_col = layer.get("accentColor") or PALETTE["coral"]
        ink = layer.get("strokeColor") or PALETTE["ink"]
        y0 = cy - (len(lines) - 1) * lh / 2
        for i, ln in enumerate(lines):
            yy = y0 + i * lh
            # Hard offset comic ink drop + cyan/coral pop
            d.text((cx + 7, yy + 7), ln, font=font, fill=ink, anchor="mm")
            d.text((cx - 4, yy - 3), ln, font=font, fill=accent_col, anchor="mm")
            d.text((cx, yy), ln, font=font, fill=fill_col, stroke_width=4, stroke_fill=ink, anchor="mm")
        rot_deg = float(layer.get("sfxTilt", -7.0))
        if abs(rot_deg) > 0.1:
            img = img.rotate(rot_deg, resample=Image.Resampling.BICUBIC, expand=True)
        return _apply_pop_anim(img, layer, t_ms)

    if style == "badge":
        font = get_font("mono", int(layer.get("fontSize") or 20))
        probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        tw = probe.textlength(text, font=font)
        bw = int(tw + 28)
        bh = int(font.size + 16)
        img = Image.new("RGBA", (bw + 16, bh + 16), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        bg = layer.get("bgColor") or PALETTE["ink"]
        fg = layer.get("textColor") or PALETTE["yellow"]
        d.rounded_rectangle((8, 8, 8 + bw, 8 + bh), radius=6, fill=bg, outline=PALETTE["cream"], width=2)
        d.text((8 + bw / 2, 8 + bh / 2), text, font=font, fill=fg, anchor="mm")
        return img

    if style == "comicTitle":
        title_txt = text.upper()
        eyebrow = str(layer.get("eyebrow") or "").strip().upper()
        tfont = get_font("comic", int(layer.get("fontSize") or 38))
        efont = get_font("mono", max(14, int(round(tfont.size * 0.44))))
        probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        tw = probe.textlength(title_txt, font=tfont)
        ew = probe.textlength(eyebrow, font=efont) if eyebrow else 0
        bw = min(int(layer.get("maxWidth") or 860), int(max(tw, ew) + 64))
        eh = (efont.size + 10) if eyebrow else 0
        bh = int(tfont.size * 1.45 + eh + 24)
        pad = 36
        img = Image.new("RGBA", (bw + pad * 2, bh + pad * 2), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        cx, cy = img.size[0] / 2, img.size[1] / 2
        accent = layer.get("accentColor") or PALETTE["yellow"]
        accent2 = layer.get("accentColor2") or PALETTE["coral"]
        ink = layer.get("strokeColor") or PALETTE["ink"]
        fg = layer.get("textColor") or "#FFFFFF"
        skew = 16
        pts_sh = [
            (cx - bw / 2 + skew + 8, cy - bh / 2 + 8),
            (cx + bw / 2 + skew + 8, cy - bh / 2 + 8),
            (cx + bw / 2 - skew + 8, cy + bh / 2 + 8),
            (cx - bw / 2 - skew + 8, cy + bh / 2 + 8),
        ]
        pts_bg = [
            (cx - bw / 2 + skew, cy - bh / 2),
            (cx + bw / 2 + skew, cy - bh / 2),
            (cx + bw / 2 - skew, cy + bh / 2),
            (cx - bw / 2 - skew, cy + bh / 2),
        ]
        d.polygon(pts_sh, fill=accent2)
        d.polygon(pts_bg, fill=ink, outline=accent, width=5)
        bar = [
            (cx - bw / 2 + skew, cy - bh / 2),
            (cx - bw / 2 + skew + 18, cy - bh / 2),
            (cx - bw / 2 - skew + 18, cy + bh / 2),
            (cx - bw / 2 - skew, cy + bh / 2),
        ]
        d.polygon(bar, fill=accent)
        if eyebrow:
            d.text((cx + 8, cy - tfont.size * 0.45), eyebrow, font=efont, fill=PALETTE["cyan"], anchor="mm")
            d.text((cx + 6, cy + eh * 0.45), title_txt, font=tfont, fill=fg, anchor="mm")
        else:
            d.text((cx + 6, cy), title_txt, font=tfont, fill=fg, anchor="mm")
        tilt = float(layer.get("titleTilt", -2.5))
        if abs(tilt) > 0.1:
            img = img.rotate(tilt, resample=Image.Resampling.BICUBIC, expand=True)
        return _apply_pop_anim(img, layer, t_ms)

    if style == "factBox":
        font = get_font("sans", int(layer.get("fontSize") or 30))
        padx, pady = 26, 18
        probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        lines = _wrap_lines(probe, text, font, max_w, padx)
        lh = font.size * 1.28
        mlw = max([probe.textlength(l, font=font) for l in lines] + [120])
        bw = min(max_w, max(180, mlw + padx * 2))
        bh = max(font.size * 2.0, len(lines) * lh + pady * 2)
        pad = 24
        img = Image.new("RGBA", (int(bw + pad * 2), int(bh + pad * 2)), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        cx, cy = img.size[0] / 2, img.size[1] / 2
        bg = layer.get("bgColor") or PALETTE["cream"]
        fg = layer.get("textColor") or PALETTE["ink"]
        stroke = layer.get("strokeColor") or PALETTE["ink"]
        # Hard comic drop shadow
        d.rectangle((cx - bw / 2 + 8, cy - bh / 2 + 8, cx + bw / 2 + 8, cy + bh / 2 + 8), fill=stroke)
        d.rectangle((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), fill=bg, outline=stroke, width=5)
        y0 = cy - (len(lines) - 1) * lh / 2
        for i, ln in enumerate(lines):
            d.text((cx, y0 + i * lh), ln, font=font, fill=fg, anchor="mm")
        return _apply_pop_anim(img, layer, t_ms)

    # speech / thought / shout / banner
    font_kind = "serif" if style == "banner" else "comic"
    font = get_font(font_kind, fs)
    padx, pady = round(fs * 0.85), round(fs * 0.58)
    bg = layer.get("bgColor") or (PALETTE["yellow"] if style == "shout" else (PALETTE["timeRed"] if style == "banner" else PALETTE["cream"]))
    fg = layer.get("textColor") or ("#FFFFFF" if style == "banner" else PALETTE["ink"])
    stroke = layer.get("strokeColor") or PALETTE["ink"]

    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    lines = _wrap_lines(probe, text, font, max_w, padx)
    lh = fs * 1.24
    mlw = max([probe.textlength(l, font=font) for l in lines] + [40])
    bw = min(max_w, max(120, mlw + padx * 2))
    bh = max(fs * 1.9, len(lines) * lh + pady * 2)
    pad = 64
    img = Image.new("RGBA", (int(bw + pad * 2), int(bh + pad * 2)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = img.size[0] / 2, img.size[1] / 2
    td = layer.get("tailDir") or ("none" if style == "banner" else "bl")

    if style == "shout":
        pts = []
        pts_shadow = []
        for i in range(32):
            ang = i / 32 * math.pi * 2
            mult = 1.18 if i % 2 == 0 else 0.90
            px = cx + math.cos(ang) * bw * 0.56 * mult
            py = cy + math.sin(ang) * bh * 0.62 * mult
            pts.append((px, py))
            pts_shadow.append((px + 6, py + 6))
        d.polygon(pts_shadow, fill=stroke)
        d.polygon(pts, fill=bg, outline=stroke, width=5)
    else:
        rad = 6 if style == "banner" else int(min(44 if style == "thought" else 28, bh * 0.44))
        # Hard Spider-Verse offset ink shadow
        d.rounded_rectangle((cx - bw / 2 + 6, cy - bh / 2 + 6, cx + bw / 2 + 6, cy + bh / 2 + 6), radius=rad, fill=stroke)
        d.rounded_rectangle((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), radius=rad, fill=bg, outline=stroke, width=5)
        sx = 1 if "r" in td else -1
        sy = -1 if "t" in td else 1
        if style == "speech" and td != "none":
            tri = [
                (cx + sx * bw * 0.14, cy + sy * (bh * 0.5 - 3)),
                (cx + sx * bw * 0.36, cy + sy * (bh * 0.5 + 30)),
                (cx + sx * bw * 0.30, cy + sy * (bh * 0.5 - 3)),
            ]
            d.polygon([(p[0] + 5, p[1] + 5) for p in tri], fill=stroke)
            d.polygon(tri, fill=bg)
            d.line([tri[0], tri[1], tri[2]], fill=stroke, width=5)
        if style == "thought" and td != "none":
            for (ox, oy, r) in ((0.24, 14, 11), (0.34, 32, 6.5)):
                px, py = cx + sx * bw * ox, cy + sy * (bh * 0.5 + oy)
                d.ellipse((px - r + 3, py - r + 3, px + r + 3, py + r + 3), fill=stroke)
                d.ellipse((px - r, py - r, px + r, py + r), fill=bg, outline=stroke, width=4)

    y0 = cy - (len(lines) - 1) * lh / 2
    for i, ln in enumerate(lines):
        d.text((cx, y0 + i * lh), ln, font=font, fill=fg, anchor="mm")
    return _apply_pop_anim(img, layer, t_ms)


def _apply_pop_anim(img: Image.Image, layer: dict, t_ms: float) -> Image.Image:
    if layer.get("popAnim") is False:
        return img
    dt = t_ms - float(layer.get("inMs") or 0)
    if 0 <= dt < 240:
        u = dt / 240.0
        k = (u / 0.65) * 1.14 if u < 0.65 else 1.14 - ((u - 0.65) / 0.35) * 0.14
        nw, nh = max(1, int(img.size[0] * k)), max(1, int(img.size[1] * k))
        return img.resize((nw, nh), Image.Resampling.BILINEAR)
    out_ms = layer.get("outMs")
    if out_ms is not None:
        dt_out = float(out_ms) - t_ms
        if 0 <= dt_out < 140:
            k = max(0.05, dt_out / 140.0)
            nw, nh = max(1, int(img.size[0] * k)), max(1, int(img.size[1] * k))
            return img.resize((nw, nh), Image.Resampling.BILINEAR)
    return img


def render_time_cover_overlay(W: int, H: int, t_ms: float, cfg: dict | None = None) -> Image.Image:
    """Code-rendered crisp vector-style TIME 'Man of the Year 2026' cover frame overlay.

    Supports cfg['part']: 'all' (default), 'back' (border + header + TIME masthead),
    or 'front' (side callouts + MAN OF THE YEAR banner + barcode) so an animated
    character can leap OUT IN FRONT of the TIME masthead and red border!
    """
    cfg = cfg or {}
    part = cfg.get("part", "all")
    slam_in = float(cfg.get("slamInMs", 0))
    dt = t_ms - slam_in
    if dt < 0:
        return Image.new("RGBA", (W, H), (0, 0, 0, 0))

    layer_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer_img)

    border = max(24, int(round(W * 0.044)))
    red = PALETTE["timeRed"]
    ink = PALETTE["ink"]
    cream = PALETTE["cream"]

    if part in ("all", "back"):
        # Classic TIME Red Frame (top, bottom, left, right) + crisp white inner border
        d.rectangle((0, 0, W, border), fill=red)
        d.rectangle((0, H - border, W, H), fill=red)
        d.rectangle((0, 0, border, H), fill=red)
        d.rectangle((W - border, 0, W, H), fill=red)
        d.rectangle((border, border, W - border, H - border), outline="#FFFFFF", width=max(3, border // 10))
        d.rectangle((border + 5, border + 5, W - border - 5, H - border - 5), outline=ink, width=2)

        # Top header bar inside frame
        hdr_text = cfg.get("header", "DECEMBER 2026  ·  THE FREDERIKSBERG EDITION  ·  VOL. 50")
        hdr_font = get_font("sans", int(W * 0.021))
        hdr_y = border + int(H * 0.018)
        d.rectangle((border + 18, hdr_y - 6, W - border - 18, hdr_y + int(W * 0.036)), fill=ink)
        d.text((W / 2, hdr_y + int(W * 0.014)), hdr_text, font=hdr_font, fill=PALETTE["yellow"], anchor="mm")

        # Giant TIME Masthead
        time_font = get_font("serif", int(W * 0.23))
        mast_y = border + int(H * 0.135)
        d.text((W / 2 + 4, mast_y + 4), "TIME", font=time_font, fill=ink, anchor="mm")
        d.text((W / 2, mast_y), "TIME", font=time_font, fill=red, stroke_width=3, stroke_fill="#FFFFFF", anchor="mm")

    if part in ("all", "front"):
        # Side callouts (right edge)
        callouts = cfg.get("callouts") or [
            "50 YEARS IN BETA",
            "Pooja: The real CEO.",
            "Coco declined to comment.",
        ]
        c_font = get_font("sans", int(W * 0.025))
        cy_start = int(H * 0.34)
        for idx, txt in enumerate(callouts):
            by = cy_start + idx * int(H * 0.062)
            tw = d.textlength(txt, font=c_font)
            bx2 = W - border - 26
            bx1 = bx2 - tw - 28
            d.rectangle((bx1 + 4, by + 4, bx2 + 4, by + 40), fill=ink)
            d.rectangle((bx1, by, bx2, by + 40), fill=cream, outline=ink, width=3)
            d.text(((bx1 + bx2) / 2, by + 20), txt, font=c_font, fill=ink, anchor="mm")

        # Main bottom banner above IG bottom safe zone
        ban_y2 = H - border - int(H * 0.175)
        ban_h = int(H * 0.105)
        ban_y1 = ban_y2 - ban_h
        d.rectangle((border + 22, ban_y1 + 6, W - border - 16, ban_y2 + 6), fill=ink)
        d.rectangle((border + 18, ban_y1, W - border - 22, ban_y2), fill=red, outline=ink, width=5)
        title_font = get_font("sfx", int(W * 0.072))
        sub_font = get_font("sans", int(W * 0.029))
        d.text((W / 2, ban_y1 + ban_h * 0.40), cfg.get("banner", "MAN OF THE YEAR 2026"), font=title_font, fill="#FFFFFF", stroke_width=3, stroke_fill=ink, anchor="mm")
        d.text((W / 2, ban_y1 + ban_h * 0.78), cfg.get("subline", "Still optimising everything."), font=sub_font, fill=PALETTE["yellow"], anchor="mm")

        # Bottom-left vector barcode (18-02-1976) + Tuscany next issue strip (NO FCK mug!)
        bc_x1 = border + 26
        bc_y1 = ban_y2 + 18
        bc_w, bc_h = int(W * 0.24), int(H * 0.058)
        d.rectangle((bc_x1, bc_y1, bc_x1 + bc_w, bc_y1 + bc_h), fill="#FFFFFF", outline=ink, width=3)
        rng = random.Random(19760218)
        bx = bc_x1 + 10
        while bx < bc_x1 + bc_w - 14:
            bw_bar = rng.choice([2, 3, 5, 2, 4])
            d.rectangle((bx, bc_y1 + 8, bx + bw_bar, bc_y1 + bc_h - 22), fill=ink)
            bx += bw_bar + rng.choice([2, 3, 5])
        bc_font = get_font("mono", int(W * 0.018))
        d.text((bc_x1 + bc_w / 2, bc_y1 + bc_h - 11), "18-02-1976", font=bc_font, fill=ink, anchor="mm")

        next_x = bc_x1 + bc_w + 22
        next_font = get_font("mono", int(W * 0.021))
        next_txt = cfg.get("nextIssue", "NEXT ISSUE: TUSCANY · MAY 16, 2027")
        ntw = d.textlength(next_txt, font=next_font)
        d.rectangle((next_x, bc_y1 + 12, next_x + ntw + 22, bc_y1 + 52), fill=ink, outline="#FFFFFF", width=2)
        d.text((next_x + 11, bc_y1 + 32), next_txt, font=next_font, fill=cream, anchor="lm")

    # Slam-down animation (scale 1.24 -> 1.0 over 180ms)
    if 0 <= dt < 180:
        u = dt / 180.0
        sc = 1.24 - 0.24 * (1 - (1 - u) ** 2)
        nw, nh = int(W * sc), int(H * sc)
        scaled = layer_img.resize((nw, nh), Image.Resampling.BILINEAR)
        flash_a = int(95 * (1 - u)) if part in ("all", "back") else 0
        out = Image.new("RGBA", (W, H), (255, 255, 255, flash_a))
        out.alpha_composite(scaled, ((W - nw) // 2, (H - nh) // 2))
        return out
    return layer_img
