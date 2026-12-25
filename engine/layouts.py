"""CelStudio Composable Canvas Layout Engine & Graphic Frame / Interlude Renderers.

Compiles multi-photo layouts, split-screens, 4:3 gates, filmstrips, PiP beat-stacks,
cutout worlds, frame-breakouts, and depth-sandwiched typography into CelStudio scene layers.
"""

from __future__ import annotations

import copy
import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from engine.beat_fx import extract_shot_events_ms
from engine.direction import normalize_render_profile
from engine.motion import eval_ease
from engine.subject_planes import extract_subject_planes


def _hex_rgba(val: Any, default: tuple[int, int, int, int] = (16, 16, 18, 255)) -> tuple[int, int, int, int]:
    if isinstance(val, (list, tuple)):
        if len(val) >= 4:
            return (int(val[0]), int(val[1]), int(val[2]), int(val[3]))
        if len(val) >= 3:
            return (int(val[0]), int(val[1]), int(val[2]), 255)
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), 255)
        except ValueError:
            pass
    return default


def _load_display_font(size: int, style: str = "brutalist") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    st = str(style or "brutalist").lower()
    if st == "martial_arts":
        cands = [
            "/System/Library/Fonts/Supplemental/Impact.ttf",
            "/System/Library/Fonts/Supplemental/Futura.ttc",
            "/System/Library/Fonts/Supplemental/Arial Black.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    elif st == "pop_flash":
        cands = [
            "/System/Library/Fonts/Supplemental/Arial Black.ttf",
            "/System/Library/Fonts/Supplemental/Futura.ttc",
            "/System/Library/Fonts/HelveticaNeue.ttc",
        ]
    else:
        cands = [
            "/System/Library/Fonts/HelveticaNeue.ttc",
            "/System/Library/Fonts/Supplemental/Arial Black.ttf",
            "/System/Library/Fonts/Supplemental/Futura.ttc",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    for fp in cands:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, max(12, int(size)))
            except Exception:
                continue
    return ImageFont.load_default()


def draw_graphic_frame(W: int, H: int, layer: dict[str, Any], t_ms: float) -> Image.Image:
    """Render graphic matte / 4:3 film gate / split gutters / comic panel / animated filmstrip rails."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    style = str(layer.get("frameStyle") or "framed_4x3").strip().lower()
    frame_col = _hex_rgba(layer.get("frameColor"), (12, 12, 14, 255))
    border_col = _hex_rgba(layer.get("borderColor"), (242, 236, 224, 255))
    border_px = max(0, int(layer.get("borderPx", 4)))

    if style in ("framed_4x3", "comic_panel"):
        ap = layer.get("apertureRect") or [int(W * 0.06), int(H * 0.22), int(W * 0.94), int(H * 0.78)]
        x0, y0, x1, y1 = [int(round(v)) for v in ap]
        # Draw outer matte around aperture
        d.rectangle((0, 0, W, y0), fill=frame_col)
        d.rectangle((0, y1, W, H), fill=frame_col)
        d.rectangle((0, y0, x0, y1), fill=frame_col)
        d.rectangle((x1, y0, W, y1), fill=frame_col)
        if border_px > 0:
            d.rectangle((x0, y0, x1, y1), outline=border_col, width=border_px)
        # Optional 16mm sprocket perforations on matte sides
        if layer.get("sprockets"):
            sp_col = _hex_rgba(layer.get("sprocketColor"), (232, 226, 212, 195))
            pitch = max(44, int(H * 0.055))
            sw, sh = max(14, int(W * 0.028)), max(22, int(pitch * 0.48))
            scroll = int(round((t_ms / 1000.0) * float(layer.get("sprocketSpeedPx", 0.0)))) % pitch
            for yy in range(-pitch + scroll, H + pitch, pitch):
                d.rounded_rectangle((12, yy, 12 + sw, yy + sh), radius=4, fill=sp_col)
                d.rounded_rectangle((W - 12 - sw, yy, W - 12, yy + sh), radius=4, fill=sp_col)
        return ov

    if style == "split_gutters":
        gutter_px = max(2, int(layer.get("gutterPx", 10)))
        for line in layer.get("gutterLines") or []:
            if len(line) == 4:
                d.line([(line[0], line[1]), (line[2], line[3])], fill=frame_col, width=gutter_px)
        if border_px > 0:
            d.rectangle((0, 0, W - 1, H - 1), outline=border_col, width=border_px)
        return ov

    if style == "filmstrip_rails":
        rail_w = max(48, int(round(W * float(layer.get("railRatio", 0.11)))))
        d.rectangle((0, 0, rail_w, H), fill=frame_col)
        d.rectangle((W - rail_w, 0, W, H), fill=frame_col)
        pitch = max(56, int(H * 0.058))
        sw = max(20, int(rail_w * 0.50))
        sh = max(28, int(pitch * 0.52))
        speed = float(layer.get("scrollPxPerSec", 220.0))
        scroll = int(round((t_ms / 1000.0) * speed)) % pitch
        hole_col = _hex_rgba(layer.get("sprocketColor"), (242, 237, 226, 225))
        lx = (rail_w - sw) // 2
        rx = W - rail_w + (rail_w - sw) // 2
        for yy in range(-pitch + scroll, H + pitch, pitch):
            d.rounded_rectangle((lx, yy, lx + sw, yy + sh), radius=6, fill=hole_col)
            d.rounded_rectangle((rx, yy, rx + sw, yy + sh), radius=6, fill=hole_col)
        # Subtle frame divider bars moving with strip
        frame_h = max(240, int(H * 0.44))
        f_scroll = int(round((t_ms / 1000.0) * speed)) % frame_h
        for fy in range(-frame_h + f_scroll, H + frame_h, frame_h):
            d.rectangle((rail_w, fy - 7, W - rail_w, fy + 7), fill=frame_col)
        return ov

    return ov


def draw_interlude_card(W: int, H: int, cfg: dict[str, Any], t_ms: float = 0.0) -> Image.Image:
    """Render bold graphic typography interlude card (brutalist zine / martial arts / pop flash)."""
    text = str(cfg.get("text") or "").strip()
    subtext = str(cfg.get("subtext") or "").strip()
    style = str(cfg.get("style") or "brutalist").strip().lower()
    transparent = bool(cfg.get("transparent", False))

    bg = _hex_rgba(cfg.get("bg_color", cfg.get("bgColor")), (14, 14, 16, 0 if transparent else 255))
    fg = _hex_rgba(cfg.get("text_color", cfg.get("textColor")), (244, 240, 230, 255))
    acc = _hex_rgba(cfg.get("accent_color", cfg.get("accentColor")), (230, 30, 60, 255))

    ov = Image.new("RGBA", (W, H), bg if not transparent else (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    if not text and not subtext:
        return ov

    # Safe zone for 9:16 Reels (avoid top 12% and bottom 20%)
    safe_y_center = int(round(H * float(cfg.get("y_ratio", 0.46))))
    fs = int(cfg.get("font_size") or round(W * (0.125 if len(text) <= 10 else 0.088)))
    font = _load_display_font(fs, style=style)
    sub_font = _load_display_font(max(24, int(fs * 0.36)), style=style)

    # Word wrap cleanly inside 84% width
    max_w = int(W * 0.84)
    lines: list[str] = []
    for raw_line in text.upper().split("\n"):
        cur = ""
        for w_tok in raw_line.split(" "):
            cand = f"{cur} {w_tok}".strip()
            if cur and d.textlength(cand, font=font) > max_w:
                lines.append(cur)
                cur = w_tok
            else:
                cur = cand
        if cur:
            lines.append(cur)

    lh = int(round(fs * 1.06))
    block_h = len(lines) * lh
    y0 = safe_y_center - block_h // 2

    if style == "martial_arts":
        # 1990s Shaw Brothers / Wu-Tang golden/crimson graphic emblem frame
        pad_x, pad_y = 48, 36
        bx0, by0 = int(W * 0.08), max(int(H * 0.14), y0 - pad_y)
        bx1, by1 = int(W * 0.92), min(int(H * 0.78), y0 + block_h + pad_y + (56 if subtext else 0))
        d.rectangle((bx0, by0, bx1, by1), outline=acc, width=8)
        d.rectangle((bx0 + 14, by0 + 14, bx1 - 14, by1 - 14), outline=fg, width=3)
        for i, ln in enumerate(lines):
            yy = y0 + i * lh + lh // 2
            d.text((W // 2 + 5, yy + 5), ln, font=font, fill=(0, 0, 0, 220), anchor="mm")
            d.text((W // 2, yy), ln, font=font, fill=fg, stroke_width=3, stroke_fill=acc, anchor="mm")
        if subtext:
            d.text((W // 2, by1 - 36), subtext.upper(), font=sub_font, fill=acc, anchor="mm")
    elif style == "pop_flash":
        # Maximalist stacked offset drop-shadow typography
        for i, ln in enumerate(lines):
            yy = y0 + i * lh + lh // 2
            d.text((W // 2 + 10, yy + 10), ln, font=font, fill=acc, anchor="mm")
            d.text((W // 2 - 5, yy - 5), ln, font=font, fill=(0, 229, 255, 255), anchor="mm")
            d.text((W // 2, yy), ln, font=font, fill=fg, stroke_width=5, stroke_fill=(16, 16, 20, 255), anchor="mm")
        if subtext:
            d.text((W // 2, y0 + block_h + 44), subtext.upper(), font=sub_font, fill=acc, anchor="mm")
    else:
        # "brutalist": 1980s UK Post-Punk / Factory Records / Zine tape-bar typography
        for i, ln in enumerate(lines):
            yy = y0 + i * lh + lh // 2
            tw = d.textlength(ln, font=font)
            pad = 22
            bar_col = acc if i % 2 == 1 else fg
            txt_col = fg if i % 2 == 1 else (14, 14, 16, 255)
            d.rectangle((W // 2 - tw / 2 - pad, yy - fs * 0.56, W // 2 + tw / 2 + pad, yy + fs * 0.54), fill=bar_col)
            d.text((W // 2, yy), ln, font=font, fill=txt_col, anchor="mm")
        if subtext:
            sw = d.textlength(subtext.upper(), font=sub_font)
            sy = y0 + block_h + 42
            d.rectangle((W // 2 - sw / 2 - 16, sy - 24, W // 2 + sw / 2 + 16, sy + 24), fill=(14, 14, 16, 235), outline=acc, width=3)
            d.text((W // 2, sy), subtext.upper(), font=sub_font, fill=fg, anchor="mm")

    return ov


def _eval_mask_progress(mask_cfg: dict[str, Any], t_ms: float, duration_ms: float, beat_progress: float | None = None) -> float:
    """Resolve normalized [0.0..1.0] mask progression from beat trigger, keyframes, or start_ms..end_ms."""
    if beat_progress is not None:
        u = max(0.0, min(1.0, float(beat_progress)))
    elif mask_cfg.get("progress") is not None and not mask_cfg.get("keyframes") and mask_cfg.get("end_ms") is None:
        u = max(0.0, min(1.0, float(mask_cfg["progress"])))
    elif isinstance(mask_cfg.get("keyframes"), list) and mask_cfg["keyframes"]:
        kfs = sorted(mask_cfg["keyframes"], key=lambda k: float(k.get("t", 0.0)))
        if t_ms <= float(kfs[0].get("t", 0.0)):
            u = float(kfs[0].get("progress", 0.0))
        elif t_ms >= float(kfs[-1].get("t", 0.0)):
            u = float(kfs[-1].get("progress", 1.0))
        else:
            u = float(kfs[-1].get("progress", 1.0))
            for a, b in zip(kfs, kfs[1:]):
                ta, tb = float(a.get("t", 0.0)), float(b.get("t", 0.0))
                if ta <= t_ms <= tb:
                    raw = (t_ms - ta) / max(1.0, tb - ta)
                    eu = eval_ease(raw, b.get("ease") or a.get("ease") or "easeInOut")
                    pa, pb = float(a.get("progress", 0.0)), float(b.get("progress", 1.0))
                    u = pa + (pb - pa) * eu
                    break
    else:
        t0 = float(mask_cfg.get("start_ms", 0.0))
        t1 = float(mask_cfg.get("end_ms", max(t0 + 1.0, float(duration_ms or 2000.0))))
        raw = 1.0 if t1 <= t0 else max(0.0, min(1.0, (float(t_ms) - t0) / (t1 - t0)))
        u = eval_ease(raw, mask_cfg.get("ease") or "easeInOut")

    u = max(0.0, min(1.0, float(u)))
    if mask_cfg.get("reverse"):
        u = 1.0 - u
    return u


def _rasterize_svg_path_points(d_str: str) -> list[list[tuple[float, float]]]:
    """Lightweight pure-Python SVG path parser (M/m/L/l/H/h/V/v/Q/q/C/c/Z/z) returning closed polygons."""
    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", str(d_str or ""))
    polys: list[list[tuple[float, float]]] = []
    cur_poly: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    cmd = ""
    i = 0

    def _num() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            if cmd in ("Z", "z"):
                if len(cur_poly) >= 3:
                    polys.append(cur_poly)
                cur_poly = []
                cx, cy = sx, sy
            continue
        if cmd in ("M", "m"):
            if len(cur_poly) >= 3:
                polys.append(cur_poly)
            x, y = _num(), _num()
            cx, cy = (cx + x, cy + y) if cmd == "m" else (x, y)
            sx, sy = cx, cy
            cur_poly = [(cx, cy)]
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l"):
            x, y = _num(), _num()
            cx, cy = (cx + x, cy + y) if cmd == "l" else (x, y)
            cur_poly.append((cx, cy))
        elif cmd in ("H", "h"):
            x = _num()
            cx = (cx + x) if cmd == "h" else x
            cur_poly.append((cx, cy))
        elif cmd in ("V", "v"):
            y = _num()
            cy = (cy + y) if cmd == "v" else y
            cur_poly.append((cx, cy))
        elif cmd in ("Q", "q"):
            x1, y1, x2, y2 = _num(), _num(), _num(), _num()
            if cmd == "q":
                x1, y1, x2, y2 = cx + x1, cy + y1, cx + x2, cy + y2
            for s in range(1, 9):
                t = s / 8.0
                mt = 1.0 - t
                px = mt * mt * cx + 2 * mt * t * x1 + t * t * x2
                py = mt * mt * cy + 2 * mt * t * y1 + t * t * y2
                cur_poly.append((px, py))
            cx, cy = x2, y2
        elif cmd in ("C", "c"):
            x1, y1, x2, y2, x3, y3 = _num(), _num(), _num(), _num(), _num(), _num()
            if cmd == "c":
                x1, y1, x2, y2, x3, y3 = cx + x1, cy + y1, cx + x2, cy + y2, cx + x3, cy + y3
            for s in range(1, 11):
                t = s / 10.0
                mt = 1.0 - t
                px = mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3
                py = mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3
                cur_poly.append((px, py))
            cx, cy = x3, y3
        else:
            i += 1
    if len(cur_poly) >= 3:
        polys.append(cur_poly)
    return polys


def render_shape_mask(
    W: int,
    H: int,
    mask_cfg: dict[str, Any],
    t_ms: float,
    *,
    duration_ms: float = 2000.0,
    beat_progress: float | None = None,
    root: str | Path | None = None,
) -> Image.Image:
    """Render an animated 8-bit L geometric/SVG reveal mask (255 = visible, 0 = hidden).

    Supported shapes: iris_circle, diagonal_wipe, keyhole, blinds_bars, custom_svg_mask.
    """
    mtype = str(mask_cfg.get("type") or mask_cfg.get("shape") or "iris_circle").strip().lower()
    u = _eval_mask_progress(mask_cfg, t_ms, duration_ms, beat_progress=beat_progress)
    cx = float(mask_cfg.get("cx", 0.5)) * W
    cy = float(mask_cfg.get("cy", 0.48)) * H
    mask = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(mask)

    if mtype == "iris_circle":
        max_r = max(
            math.hypot(cx, cy),
            math.hypot(W - cx, cy),
            math.hypot(cx, H - cy),
            math.hypot(W - cx, H - cy),
        ) * 1.04
        r = max_r * u
        if r >= 1.0:
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)

    elif mtype == "diagonal_wipe":
        ang = math.radians(float(mask_cfg.get("angle_deg", 35.0)))
        nx_v, ny_v = math.cos(ang), math.sin(ang)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        proj = xx * nx_v + yy * ny_v
        p_min, p_max = float(proj.min()), float(proj.max())
        span = max(1.0, p_max - p_min)
        thresh = p_min + u * span
        soft = max(2.0, float(mask_cfg.get("feather_px", 0.0)) * 2.0 + 2.0)
        alpha = np.clip((thresh - proj) / soft + 0.5, 0.0, 1.0)
        mask = Image.fromarray(np.clip(alpha * 255.0, 0, 255).astype(np.uint8), mode="L")

    elif mtype == "keyhole":
        scale_k = max(0.01, u * float(mask_cfg.get("max_scale", 1.35)))
        base_r = min(W, H) * 0.24 * scale_k
        head_cy = cy - base_r * 0.65
        if base_r >= 2.0:
            d.ellipse((cx - base_r, head_cy - base_r, cx + base_r, head_cy + base_r), fill=255)
            top_w = base_r * 0.55
            bot_w = base_r * 1.18
            bot_y = head_cy + base_r * 3.1
            d.polygon(
                [
                    (cx - top_w, head_cy + base_r * 0.45),
                    (cx + top_w, head_cy + base_r * 0.45),
                    (cx + bot_w, bot_y),
                    (cx - bot_w, bot_y),
                ],
                fill=255,
            )

    elif mtype == "blinds_bars":
        count = max(2, min(24, int(mask_cfg.get("count", 8))))
        axis = str(mask_cfg.get("axis", "y")).strip().lower()
        if axis == "x":
            bar_w = W / float(count)
            open_w = bar_w * u
            for i in range(count):
                x0 = int(round(i * bar_w))
                x1 = int(round(x0 + open_w))
                if x1 > x0:
                    d.rectangle((x0, 0, x1, H), fill=255)
        else:
            bar_h = H / float(count)
            open_h = bar_h * u
            for i in range(count):
                y0 = int(round(i * bar_h))
                y1 = int(round(y0 + open_h))
                if y1 > y0:
                    d.rectangle((0, y0, W, y1), fill=255)

    elif mtype == "custom_svg_mask":
        svg_raw = str(mask_cfg.get("svg") or mask_cfg.get("svg_markup") or "").strip()
        if not svg_raw and mask_cfg.get("svg_path"):
            sp = Path(str(mask_cfg["svg_path"]))
            if not sp.is_absolute() and root is not None:
                sp = Path(root) / sp
            if sp.is_file():
                svg_raw = sp.read_text(encoding="utf-8", errors="ignore")
        if svg_raw:
            try:
                elem = ET.fromstring(svg_raw)
                vb = str(elem.attrib.get("viewBox") or "").replace(",", " ").split()
                if len(vb) == 4:
                    vx, vy, vw, vh = [float(v) for v in vb]
                else:
                    vx, vy = 0.0, 0.0
                    vw = float(re.sub(r"[^0-9.]", "", str(elem.attrib.get("width") or W)) or W)
                    vh = float(re.sub(r"[^0-9.]", "", str(elem.attrib.get("height") or H)) or H)
                sx_base = W / max(1.0, vw)
                sy_base = H / max(1.0, vh)
                sc = max(0.01, u * float(mask_cfg.get("max_scale", 1.15)))

                def _pt(x: float, y: float) -> tuple[float, float]:
                    px = (x - vx) * sx_base
                    py = (y - vy) * sy_base
                    return (cx + (px - cx) * sc, cy + (py - cy) * sc)

                for node in elem.iter():
                    tag = node.tag.split("}")[-1].lower()
                    if tag == "circle":
                        rcx, rcy = float(node.attrib.get("cx", 0)), float(node.attrib.get("cy", 0))
                        rr = float(node.attrib.get("r", 0))
                        p0 = _pt(rcx - rr, rcy - rr)
                        p1 = _pt(rcx + rr, rcy + rr)
                        d.ellipse((p0[0], p0[1], p1[0], p1[1]), fill=255)
                    elif tag == "ellipse":
                        rcx, rcy = float(node.attrib.get("cx", 0)), float(node.attrib.get("cy", 0))
                        rx, ry = float(node.attrib.get("rx", 0)), float(node.attrib.get("ry", 0))
                        p0 = _pt(rcx - rx, rcy - ry)
                        p1 = _pt(rcx + rx, rcy + ry)
                        d.ellipse((p0[0], p0[1], p1[0], p1[1]), fill=255)
                    elif tag == "rect":
                        rx, ry = float(node.attrib.get("x", 0)), float(node.attrib.get("y", 0))
                        rw, rh = float(node.attrib.get("width", 0)), float(node.attrib.get("height", 0))
                        p0 = _pt(rx, ry)
                        p1 = _pt(rx + rw, ry + rh)
                        d.rectangle((p0[0], p0[1], p1[0], p1[1]), fill=255)
                    elif tag in ("polygon", "polyline"):
                        nums = [float(n) for n in re.findall(r"[-+]?(?:\d*\.\d+|\d+)", node.attrib.get("points", ""))]
                        pts = [_pt(nums[j], nums[j + 1]) for j in range(0, len(nums) - 1, 2)]
                        if len(pts) >= 3:
                            d.polygon(pts, fill=255)
                    elif tag == "path":
                        for poly in _rasterize_svg_path_points(node.attrib.get("d", "")):
                            tpts = [_pt(px, py) for px, py in poly]
                            if len(tpts) >= 3:
                                d.polygon(tpts, fill=255)
            except Exception:
                r = min(W, H) * 0.5 * u
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)

    feather = float(mask_cfg.get("feather_px", 0.0))
    if feather > 0.2 and mtype != "diagonal_wipe":
        mask = mask.filter(ImageFilter.GaussianBlur(radius=min(40.0, feather)))
    if mask_cfg.get("invert"):
        mask = ImageOps.invert(mask)
    return mask


def apply_shape_mask(
    im_rgba: Image.Image,
    mask_l: Image.Image,
    *,
    matte_color: Any = None,
    border_px: int = 0,
    border_color: Any = "#F4F0E6",
) -> Image.Image:
    """Apply an 8-bit L geometric/SVG mask to an RGBA canvas or layer, with optional matte fill & rim border."""
    src = im_rgba.convert("RGBA")
    w, h = src.size
    m = mask_l.convert("L")
    if m.size != (w, h):
        m = m.resize((w, h), Image.Resampling.BILINEAR)

    m_arr = np.asarray(m, dtype=np.float32) / 255.0
    s_arr = np.asarray(src, dtype=np.float32)

    if matte_color is not None:
        mc = np.array(_hex_rgba(matte_color, (12, 12, 14, 255)), dtype=np.float32)
        out_rgb = s_arr[:, :, :3] * m_arr[:, :, None] + mc[:3][None, None, :] * (1.0 - m_arr[:, :, None])
        out_a = np.full((h, w), 255.0, dtype=np.float32)
        out = Image.fromarray(np.dstack([np.clip(out_rgb, 0, 255), out_a]).astype(np.uint8), mode="RGBA")
    else:
        out_a = np.clip(s_arr[:, :, 3] * m_arr, 0.0, 255.0)
        out = Image.fromarray(np.dstack([s_arr[:, :, :3], out_a]).astype(np.uint8), mode="RGBA")

    bp = max(0, min(24, int(border_px)))
    if bp > 0:
        k = bp * 2 + 1
        dil = np.asarray(m.filter(ImageFilter.MaxFilter(size=min(31, k))), dtype=np.float32)
        ero = np.asarray(m.filter(ImageFilter.MinFilter(size=min(31, k))), dtype=np.float32)
        rim = np.clip((dil - ero) / 255.0, 0.0, 1.0)
        bc = _hex_rgba(border_color, (244, 240, 230, 255))
        rim_im = Image.fromarray(
            np.dstack([
                np.broadcast_to(np.array(bc[:3], dtype=np.uint8)[None, None, :], (h, w, 3)),
                np.clip(rim * bc[3], 0, 255).astype(np.uint8),
            ]),
            mode="RGBA",
        )
        out.alpha_composite(rim_im)
    return out


def _copy_upright_asset(src_path: str, dst_path: Path) -> str:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as im:
        up = ImageOps.exif_transpose(im)
        if up.mode not in ("RGB", "RGBA"):
            up = up.convert("RGB")
        up.save(dst_path, format="PNG")
    return dst_path.name


def _linear_motion_kfs(
    cx: float,
    cy: float,
    total_ms: int,
    energy_tier: str,
    idx: int,
    motion_cfg: dict[str, Any] | None = None,
    min_scale: float = 1.08,
) -> list[dict[str, Any]]:
    mc = motion_cfg or {}
    if energy_tier == "peak":
        s0, s1 = (1.14, 1.24) if idx % 2 == 0 else (1.23, 1.14)
        dx, dy = (18.0 if idx % 2 == 0 else -18.0), (-8.0 if idx % 3 == 0 else 8.0)
    elif energy_tier == "rising":
        s0, s1 = 1.12, 1.20
        dx, dy = (12.0 if idx % 2 == 0 else -12.0), -6.0
    else:
        s0, s1 = 1.08, 1.15
        dx, dy = (8.0 if idx % 2 == 0 else -8.0), -4.0

    s0 = max(0.25, float(mc["scale_start"])) if mc.get("scale_start") is not None else max(min_scale, s0)
    s1 = max(0.25, float(mc["scale_end"])) if mc.get("scale_end") is not None else max(min_scale, s1)
    dx = float(mc["pan_x"]) if mc.get("pan_x") is not None else dx
    dy = float(mc["pan_y"]) if mc.get("pan_y") is not None else dy
    rot0 = float(mc.get("rot_start", 0.0))
    rot1 = float(mc.get("rot_end", 0.0))

    return [
        {"t": 0, "x": round(cx - dx * 0.5, 2), "y": round(cy - dy * 0.5, 2), "scale": round(s0, 4), "rot": rot0, "ease": "linear"},
        {"t": int(total_ms), "x": round(cx + dx * 0.5, 2), "y": round(cy + dy * 0.5, 2), "scale": round(s1, 4), "rot": rot1, "ease": "linear"},
    ]


def _make_rgba_cutout_layers(
    cutout_specs: list[dict[str, Any]],
    assets_dir: Path,
    root: str | Path,
    W: int,
    H: int,
    total_ms: int,
    stepped_fps: float | None = None,
    *,
    z_band_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Build direct transparent RGBA cutout layers (Gemini nano-banana-3 or Blender 5.3 RGBA) inside universal_ig_2026."""
    out: list[dict[str, Any]] = []
    for i, cspec in enumerate(cutout_specs):
        if not isinstance(cspec, dict):
            continue
        zb = str(cspec.get("z_band") or "midground").strip().lower()
        if z_band_filter == "under_subject" and zb != "under_subject":
            continue
        if z_band_filter == "over_subject" and zb == "under_subject":
            continue
        raw_p = str(cspec.get("path") or cspec.get("file") or "").strip()
        if not raw_p:
            continue
        abs_p = raw_p if os.path.isabs(raw_p) else os.path.join(str(root), raw_p)
        if not os.path.isfile(abs_p):
            continue
        dst = assets_dir / f"rgba_cutout_{zb}_{i:02d}.png"
        with Image.open(abs_p) as im:
            ImageOps.exif_transpose(im).convert("RGBA").save(dst, format="PNG")
        full_canvas = bool(cspec.get("full_canvas", False))
        if full_canvas:
            out.append({
                "id": str(cspec.get("id") or f"rgba_plane_{i:02d}"),
                "type": "image",
                "file": dst.name,
                "fit": "cover",
                "parallax": max(0.92, min(1.22, float(cspec.get("parallax", 1.0)))),
                "zBand": zb,
                "inMs": int(cspec.get("in_ms", 0)),
                "outMs": int(cspec.get("out_ms", total_ms)),
                "steppedFps": cspec.get("stepped_fps", stepped_fps),
                "visible": True,
                "opacity": max(0.0, min(1.0, float(cspec.get("opacity", 1.0)))),
                "keyframes": [
                    {"t": 0, "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "ease": "linear"},
                    {"t": int(total_ms), "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "ease": "linear"},
                ],
            })
            continue
        # Clamp default anchor inside universal_ig_2026 safe zone (x in [0.18..0.78], y in [0.24..0.70])
        rx = max(0.16, min(0.80, float(cspec.get("x_ratio", 0.46 if i % 2 == 0 else 0.54))))
        ry = max(0.22, min(0.72, float(cspec.get("y_ratio", 0.46))))
        # Clamp lateral parallax drift to 10-20% safe envelope
        pan_x = max(-W * 0.18, min(W * 0.18, float(cspec.get("pan_x", 48.0 if i % 2 == 0 else -48.0))))
        parallax = max(0.92, min(1.22, float(cspec.get("parallax", 1.06))))
        scale_r = max(0.25, min(1.4, float(cspec.get("scale", 0.62))))
        out.append({
            "id": str(cspec.get("id") or f"rgba_plane_{i:02d}"),
            "type": "image",
            "file": dst.name,
            "fit": "contain",
            "fitSize": [int(round(W * scale_r)), int(round(H * scale_r * 0.65))],
            "parallax": parallax,
            "zBand": zb,
            "inMs": int(cspec.get("in_ms", 0)),
            "outMs": int(cspec.get("out_ms", total_ms)),
            "steppedFps": cspec.get("stepped_fps", stepped_fps),
            "visible": True,
            "opacity": max(0.0, min(1.0, float(cspec.get("opacity", 1.0)))),
            "keyframes": [
                {"t": 0, "x": round(W * rx - pan_x * 0.5, 1), "y": round(H * ry, 1), "scale": 1.0, "rot": float(cspec.get("rot_start", 0.0)), "ease": "linear"},
                {"t": int(total_ms), "x": round(W * rx + pan_x * 0.5, 1), "y": round(H * ry, 1), "scale": 1.04, "rot": float(cspec.get("rot_end", 0.0)), "ease": "linear"},
            ],
        })
    return out


def _normalize_overlay_ease(raw: Any) -> str:
    s = str(raw or "linear").strip()
    low = s.lower()
    if low in ("ease_out", "easeout"):
        return "easeOut"
    if low in ("ease_in_out", "easeinout"):
        return "easeInOut"
    if low in ("ease_in", "easein"):
        return "easeIn"
    return "linear"


def _coord_to_px(val: Any, dim: int, default_norm: float) -> float:
    if val is None:
        return round(default_norm * dim, 2)
    f = float(val)
    if -2.0 <= f <= 2.0:
        return round(f * dim, 2)
    return round(f, 2)


def _make_hybrid_overlay_layers(
    overlay_specs: list[dict[str, Any]],
    assets_dir: Path,
    root: str | Path,
    W: int,
    H: int,
    total_ms: int,
    stepped_fps: float | None = None,
    *,
    z_band_filter: str | None = None,
    render_profile: str = "master",
) -> list[dict[str, Any]]:
    """Compile hybrid overlay_layers (Blender RGBA, ProRes 4444, PNG sequence, Grease Pencil, RGBA cutout)."""
    eff_profile = normalize_render_profile(render_profile)
    out: list[dict[str, Any]] = []
    for i, ov in enumerate(overlay_specs):
        if not isinstance(ov, dict):
            continue
        zb = str(ov.get("z_band") or "over_subject").strip().lower()
        if z_band_filter is not None and zb != z_band_filter:
            continue

        in_ms = max(0, int(ov["in_ms"]) if ov.get("in_ms") is not None else int(round(float(ov.get("t_start", 0.0) or 0.0) * 1000.0)))
        if ov.get("out_ms") is not None:
            out_ms = min(total_ms, max(in_ms + 1, int(ov["out_ms"])))
        elif ov.get("t_end") is not None:
            out_ms = min(total_ms, max(in_ms + 1, int(round(float(ov["t_end"]) * 1000.0))))
        else:
            out_ms = total_ms

        bm = str(ov.get("blend_mode") or "normal").strip().lower()
        full_canvas = bool(ov.get("full_canvas", False))
        ov_ease = _normalize_overlay_ease(ov.get("easing") or ov.get("ease") or "linear")

        kfs_out: list[dict[str, Any]] = []
        raw_kfs = ov.get("keyframes")
        if isinstance(raw_kfs, list) and raw_kfs:
            for kf in raw_kfs:
                if not isinstance(kf, dict):
                    continue
                if kf.get("t_sec") is not None:
                    t_kf = int(round(float(kf["t_sec"]) * 1000.0))
                else:
                    t_kf = int(round(float(kf.get("t", in_ms))))
                kfs_out.append({
                    "t": max(0, t_kf),
                    "x": _coord_to_px(kf.get("x"), W, 0.5),
                    "y": _coord_to_px(kf.get("y"), H, 0.5),
                    "scale": float(kf.get("scale", 1.0) or 1.0),
                    "rot": float(kf.get("rotation_deg", kf.get("rot", 0.0)) or 0.0),
                    "opacity": max(0.0, min(1.0, float(kf.get("opacity", 1.0) if kf.get("opacity") is not None else 1.0))),
                    "ease": _normalize_overlay_ease(kf.get("ease") or ov_ease),
                })
        if not kfs_out:
            ts = dict(ov.get("transform_start") or {})
            te = dict(ov.get("transform_end") or ts)
            kfs_out = [
                {
                    "t": in_ms,
                    "x": _coord_to_px(ts.get("x"), W, 0.5),
                    "y": _coord_to_px(ts.get("y"), H, 0.5),
                    "scale": float(ts.get("scale", 1.0) or 1.0),
                    "rot": float(ts.get("rotation_deg", ts.get("rot", 0.0)) or 0.0),
                    "opacity": max(0.0, min(1.0, float(ts.get("opacity", 1.0) if ts.get("opacity") is not None else 1.0))),
                    "ease": "linear",
                },
                {
                    "t": out_ms,
                    "x": _coord_to_px(te.get("x"), W, 0.5),
                    "y": _coord_to_px(te.get("y"), H, 0.5),
                    "scale": float(te.get("scale", 1.0) or 1.0),
                    "rot": float(te.get("rotation_deg", te.get("rot", 0.0)) or 0.0),
                    "opacity": max(0.0, min(1.0, float(te.get("opacity", 1.0) if te.get("opacity") is not None else 1.0))),
                    "ease": ov_ease,
                },
            ]

        if ov.get("template"):
            rs_ov = 1 if eff_profile == "proxy" else max(1, min(2, int(ov.get("render_scale", ov.get("renderScale", 2)) or 2)))
            out.append({
                "id": str(ov.get("id") or f"hybrid_webov_{zb}_{i:02d}"),
                "type": "webOverlay",
                "template": str(ov["template"]),
                "props": copy.deepcopy(ov.get("props") or {}),
                "opacity": 1.0,
                "zBand": zb,
                "postGrade": zb == "hud",
                "blendMode": bm,
                "inMs": in_ms,
                "outMs": out_ms,
                "steppedFps": ov.get("stepped_fps", stepped_fps),
                "renderScale": rs_ov,
                "visible": True,
            })
            continue

        raw_src = str(ov.get("_resolved_frames_dir") or ov.get("path") or ov.get("file") or "").strip()
        if not raw_src:
            continue
        abs_src = raw_src if os.path.isabs(raw_src) else os.path.join(str(root), raw_src)
        ov_st = str(ov.get("source_type") or "").strip().lower()

        if ov_st == "rgba_cutout" and os.path.isfile(abs_src) and abs_src.lower().endswith((".png", ".webp", ".jpg", ".jpeg")):
            dst = assets_dir / f"hybrid_cutout_{zb}_{i:02d}.png"
            with Image.open(abs_src) as im:
                ImageOps.exif_transpose(im).convert("RGBA").save(dst, format="PNG")
            out.append({
                "id": str(ov.get("id") or f"hybrid_cutout_{zb}_{i:02d}"),
                "type": "image",
                "file": dst.name,
                "fit": "cover" if full_canvas else "contain",
                "zBand": zb,
                "postGrade": zb == "hud",
                "blendMode": bm,
                "inMs": in_ms,
                "outMs": out_ms,
                "steppedFps": ov.get("stepped_fps", stepped_fps),
                "visible": True,
                "opacity": 1.0,
                "keyframes": kfs_out,
            })
        else:
            out.append({
                "id": str(ov.get("id") or f"hybrid_seq_{zb}_{i:02d}"),
                "type": "rgbaSequence",
                "file": abs_src,
                "path": abs_src,
                "sourceType": ov_st or "png_sequence",
                "fullCanvas": full_canvas,
                "fitToAuthoring": True,
                "targetW": W,
                "targetH": H,
                "fps": int(ov.get("fps") or 30),
                "loop": bool(ov.get("loop", True)),
                "zBand": zb,
                "postGrade": zb == "hud",
                "blendMode": bm,
                "inMs": in_ms,
                "outMs": out_ms,
                "steppedFps": ov.get("stepped_fps", stepped_fps),
                "visible": True,
                "opacity": 1.0,
                "keyframes": kfs_out,
            })
    return out


def _make_typography_layers(
    typography_specs: list[dict[str, Any]],
    z_band: str,
    W: int,
    H: int,
    total_ms: int,
    stepped_fps: float | None = None,
    *,
    render_profile: str = "master",
) -> list[dict[str, Any]]:
    eff_profile = normalize_render_profile(render_profile)
    out: list[dict[str, Any]] = []
    for i, tspec in enumerate(typography_specs):
        zb = str(tspec.get("z_band") or "over_subject").strip().lower()
        if zb != z_band:
            continue
        in_ms = int(tspec.get("in_ms", 0))
        out_ms = int(tspec.get("out_ms", total_ms))
        rs_val = 1 if eff_profile == "proxy" else max(1, min(2, int(tspec.get("render_scale", tspec.get("renderScale", 2)) or 2)))
        if tspec.get("template"):
            out.append({
                "id": f"typo_{z_band}_{i:02d}",
                "type": "webOverlay",
                "template": str(tspec["template"]),
                "props": copy.deepcopy(tspec.get("props") or {}),
                "opacity": float(tspec.get("opacity", 1.0)),
                "zBand": zb,
                "postGrade": zb == "hud",
                "inMs": in_ms,
                "outMs": out_ms,
                "steppedFps": tspec.get("stepped_fps", stepped_fps),
                "renderScale": rs_val,
                "visible": True,
            })
        else:
            out.append({
                "id": f"typo_card_{z_band}_{i:02d}",
                "type": "interludeCard",
                "text": str(tspec.get("text") or ""),
                "subtext": str(tspec.get("subtext") or ""),
                "style": str(tspec.get("style") or "brutalist"),
                "transparent": bool(tspec.get("transparent", True)),
                "bg_color": tspec.get("bg_color", "#101012"),
                "text_color": tspec.get("text_color", "#F4F0E6"),
                "accent_color": tspec.get("accent_color", "#E61E3C"),
                "y_ratio": float(tspec.get("y_ratio", 0.44)),
                "font_size": tspec.get("font_size"),
                "opacity": float(tspec.get("opacity", 1.0)),
                "zBand": zb,
                "postGrade": zb == "hud",
                "inMs": in_ms,
                "outMs": out_ms,
                "steppedFps": tspec.get("stepped_fps", stepped_fps),
                "renderScale": rs_val,
                "visible": True,
            })
    return out


def evaluate_parallax_safety(
    motion_cfg: dict[str, Any] | None,
    *,
    has_subject_planes: bool = False,
    depth_parallax_cfg: dict[str, Any] | None = None,
    scene_tags: list[str] | None = None,
    W: int = 1080,
) -> dict[str, Any]:
    """Return 2.5D parallax safety metadata & warnings for shots with separated FG/BG planes.

    Recommended behind-cutout envelope: 10-20% lateral shift with 10-15% overscan crop margin;
    emits explicit warning on sharp perspective grids / architectural corridors.
    """
    mc = motion_cfg or {}
    warnings: list[str] = []
    pan_x = abs(float(mc.get("pan_x") or 0.0))
    shift_pct = round((pan_x / max(1.0, float(W))) * 100.0, 2)
    s0 = float(mc.get("scale_start") or 1.10)
    s1 = float(mc.get("scale_end") or 1.15)
    min_scale = min(s0, s1)
    crop_margin_pct = round(max(0.0, (min_scale - 1.0) * 100.0), 2)

    if has_subject_planes:
        if shift_pct > 20.0:
            warnings.append(
                f"2.5D-parallax forskydning ({shift_pct:.1f}%) overstiger anbefalet 10–20% bag fritlagt FG "
                "(risiko for synlig baggrunds-søm)."
            )
        if crop_margin_pct < 10.0:
            warnings.append(
                f"Crop-margin ({crop_margin_pct:.1f}%) under anbefalet 10–15% overscan bag fritlagt FG "
                "(risiko for sorte kanter ved 2.5D-parallax)."
            )
        tags_low = {str(t).strip().lower() for t in (scene_tags or [])}
        if tags_low & {"perspective_grid", "architecture", "corridor", "tiles", "lines", "bridge"}:
            warnings.append(
                "Skarpt perspektivgitter detekteret bag fritlagt FG: hold 2.5D-parallax <= 12% for at undgå synlig bøjning."
            )

    return {
        "hasSubjectPlanes": bool(has_subject_planes),
        "shiftPct": shift_pct,
        "cropMarginPct": crop_margin_pct,
        "recommendedShiftPct": [10, 20],
        "recommendedCropMarginPct": [10, 15],
        "warnings": warnings,
    }


def _panel_rects_for_layout(
    layout_type: str,
    W: int,
    H: int,
    gutter: int = 12,
    *,
    orientation: str = "stacked",
    safe_zone_inset: bool = False,
) -> tuple[list[list[int]], list[list[int]]]:
    """Return (panel_rects, gutter_lines) for multi-panel layouts."""
    eff_type = layout_type
    if layout_type == "split_2v" and str(orientation or "stacked").strip().lower() == "side_by_side":
        eff_type = "split_2h"
    if eff_type == "split_2h":
        mx = W // 2
        g2 = gutter // 2
        return [[0, 0, mx - g2, H], [mx + g2, 0, W, H]], [[mx, 0, mx, H]]
    if eff_type == "split_2v":
        y_top = int(round(H * 0.148)) if safe_zone_inset else 0
        y_bot = int(round(H * 0.781)) if safe_zone_inset else H
        my = (y_top + y_bot) // 2
        g2 = gutter // 2
        return [[0, y_top, W, my - g2], [0, my + g2, W, y_bot]], [[0, my, W, my]]
    if layout_type == "split_3":
        h3 = H // 3
        g2 = gutter // 2
        return (
            [[0, 0, W, h3 - g2], [0, h3 + g2, W, 2 * h3 - g2], [0, 2 * h3 + g2, W, H]],
            [[0, h3, W, h3], [0, 2 * h3, W, 2 * h3]],
        )
    if layout_type == "grid_2x2":
        mx, my = W // 2, H // 2
        g2 = gutter // 2
        return (
            [
                [0, 0, mx - g2, my - g2],
                [mx + g2, 0, W, my - g2],
                [0, my + g2, mx - g2, H],
                [mx + g2, my + g2, W, H],
            ],
            [[mx, 0, mx, H], [0, my, W, my]],
        )
    return [[0, 0, W, H]], []


def compile_shot_layers(
    shot_spec: dict[str, Any],
    W: int,
    H: int,
    total_ms: int,
    *,
    assets_dir: Path,
    root: str | Path,
    beat_map: dict[str, Any] | None = None,
    handle_pre_ms: int = 250,
    handle_post_ms: int = 500,
    fps: int = 30,
    render_profile: str = "master",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Compile a resolved shot spec into CelStudio layers + scene fx dict."""
    eff_profile = normalize_render_profile(render_profile)
    is_proxy = eff_profile == "proxy"
    assets_dir.mkdir(parents=True, exist_ok=True)
    idx = int(shot_spec.get("index", 0))
    tier = str(shot_spec.get("energy_tier") or "rising")
    layout = dict(shot_spec.get("layout") or {"type": "full"})
    ltype = str(layout.get("type") or "full").strip().lower()
    stepped_fps = shot_spec.get("stepped_fps")
    fg_mats = list(shot_spec.get("fg_materials") or [])
    bg_mats = list(shot_spec.get("bg_materials") or [])
    raw_glob_mats = list(shot_spec.get("global_materials") or [])
    glob_mats: list[dict[str, Any]] = []
    # Route layer-targeted material ops (v11.0): fg_only -> fg_mats, inpainted_bg_only -> bg_mats
    for op_cfg in raw_glob_mats:
        tl = str((op_cfg or {}).get("target_layer") or "all").strip().lower()
        if tl == "fg_only":
            fg_mats.append(copy.deepcopy(op_cfg))
        elif tl == "inpainted_bg_only":
            bg_mats.append(copy.deepcopy(op_cfg))
        else:
            glob_mats.append(copy.deepcopy(op_cfg))
    triggers = list(shot_spec.get("beat_triggers") or [])
    typography = list(shot_spec.get("typography") or [])
    motion_cfg = dict(shot_spec.get("motion") or {})
    morph_cfg = shot_spec.get("material_morph")
    raw_images = [str(p) for p in (shot_spec.get("images") or [])]

    # Resolve image paths cleanly
    abs_images: list[str] = []
    for p in raw_images:
        abs_p = p if os.path.isabs(p) else os.path.join(str(root), p)
        if os.path.isfile(abs_p):
            abs_images.append(os.path.abspath(abs_p))

    layers: list[dict[str, Any]] = []
    events_ms = extract_shot_events_ms(
        beat_map,
        float(shot_spec.get("beat_start_sec", 0.0)),
        float(shot_spec.get("beat_end_sec", total_ms / 1000.0)),
        handle_pre_ms=handle_pre_ms,
        handle_post_ms=handle_post_ms,
    )

    fx: dict[str, Any] = {"renderProfile": eff_profile}
    if is_proxy:
        fx["proxySkippedMl"] = True
    if shot_spec.get("film_grade"):
        fx["filmGrade"] = copy.deepcopy(shot_spec["film_grade"])
    if glob_mats:
        fx["globalMaterials"] = copy.deepcopy(glob_mats)
    if shot_spec.get("shape_mask"):
        fx["shapeMask"] = copy.deepcopy(shot_spec["shape_mask"])
    if shot_spec.get("frame_echo"):
        fx["frameEcho"] = copy.deepcopy(shot_spec["frame_echo"])
    if triggers:
        fx["beatTriggers"] = copy.deepcopy(triggers)
        fx["beatEventsMs"] = events_ms

    # 2.5D parallax safety metadata & 9:16 split_2v orientation warning
    fx["parallaxSafety"] = evaluate_parallax_safety(
        motion_cfg,
        has_subject_planes=bool(shot_spec.get("needs_subject_planes")),
        scene_tags=shot_spec.get("scene_tags") or layout.get("scene_tags"),
        W=W,
    )
    if ltype in ("split_2v", "split_2h") and H > W:
        orient = str(layout.get("orientation") or ("side_by_side" if ltype == "split_2h" else "stacked")).strip().lower()
        if orient == "side_by_side":
            fx["layoutSafety"] = {
                "orientation": "side_by_side",
                "warnings": [
                    "50/50 lodret split i 9:16 kan klippe motiver ved midterlinjen og kollidere med højre 130 px IG-knapkolonne; anbefal orientation='stacked'."
                ],
            }
        else:
            fx["layoutSafety"] = {"orientation": "stacked", "warnings": []}

    # --- Case 1: Pure Interlude Typography Card ---
    if ltype == "interlude_card":
        icfg = dict(shot_spec.get("interlude") or layout)
        layers.append({
            "id": "interlude_main",
            "type": "interludeCard",
            "text": str(icfg.get("text") or "BEAT"),
            "subtext": str(icfg.get("subtext") or ""),
            "style": str(icfg.get("style") or "brutalist"),
            "transparent": False,
            "bg_color": icfg.get("bg_color", "#101012"),
            "text_color": icfg.get("text_color", "#F4F0E6"),
            "accent_color": icfg.get("accent_color", "#E61E3C"),
            "y_ratio": float(icfg.get("y_ratio", 0.46)),
            "font_size": icfg.get("font_size"),
            "inMs": 0,
            "outMs": total_ms,
            "steppedFps": stepped_fps,
            "renderScale": 1 if is_proxy else 2,
            "visible": True,
        })
        layers.extend(_make_typography_layers(typography, "over_subject", W, H, total_ms, stepped_fps, render_profile=eff_profile))
        layers.extend(_make_typography_layers(typography, "hud", W, H, total_ms, stepped_fps, render_profile=eff_profile))
        for oi, wov in enumerate(shot_spec.get("web_overlays") or []):
            if not isinstance(wov, dict) or not wov.get("template"):
                continue
            zb = str(wov.get("z_band") or "hud").strip().lower()
            rs_ov = 1 if eff_profile == "proxy" else max(1, min(2, int(wov.get("render_scale", wov.get("renderScale", 2)) or 2)))
            layers.append({
                "id": str(wov.get("id") or f"shot_webov_{oi:02d}"),
                "type": "webOverlay",
                "template": str(wov["template"]),
                "props": copy.deepcopy(wov.get("props") or {}),
                "opacity": float(wov.get("opacity", 1.0)),
                "zBand": zb,
                "postGrade": bool(wov.get("post_grade", True)),
                "inMs": int(wov.get("in_ms", 0)),
                "outMs": int(wov.get("out_ms", total_ms)),
                "steppedFps": wov.get("stepped_fps", stepped_fps),
                "renderScale": rs_ov,
                "requireNonEmpty": bool(wov.get("require_non_empty", True)),
                "visible": True,
            })
        return layers, fx

    src_type = str(shot_spec.get("source_type") or "photo").strip().lower()
    if not abs_images and src_type not in ("video", "blender_3d"):
        raise ValueError(f"Shot {idx} mangler gyldige billeder til layout '{ltype}'.")

    # Helper to copy or extract planes for primary image
    use_planes = bool(shot_spec.get("needs_subject_planes")) and (not is_proxy) and bool(abs_images)
    primary_planes: dict[str, Any] | None = None
    if use_planes:
        primary_planes = extract_subject_planes(
            abs_images[0],
            root=root,
            mode=str(layout.get("segment_mode", "person")),
            enable_depth=bool(shot_spec.get("enable_depth", False)),
        )

    def _add_under_typo():
        rgba_specs = list(shot_spec.get("rgba_cutouts") or layout.get("rgba_cutouts") or [])
        if rgba_specs:
            layers.extend(
                _make_rgba_cutout_layers(
                    rgba_specs, assets_dir, root, W, H, total_ms, stepped_fps, z_band_filter="under_subject"
                )
            )
        ov_specs = list(shot_spec.get("overlay_layers") or [])
        if ov_specs:
            layers.extend(
                _make_hybrid_overlay_layers(
                    ov_specs, assets_dir, root, W, H, total_ms, stepped_fps, z_band_filter="under_subject", render_profile=eff_profile
                )
            )
        layers.extend(_make_typography_layers(typography, "under_subject", W, H, total_ms, stepped_fps, render_profile=eff_profile))

    def _add_over_typo():
        rgba_specs = list(shot_spec.get("rgba_cutouts") or layout.get("rgba_cutouts") or [])
        if rgba_specs:
            layers.extend(
                _make_rgba_cutout_layers(
                    rgba_specs, assets_dir, root, W, H, total_ms, stepped_fps, z_band_filter="over_subject"
                )
            )
        ov_specs = list(shot_spec.get("overlay_layers") or [])
        if ov_specs:
            layers.extend(
                _make_hybrid_overlay_layers(
                    ov_specs, assets_dir, root, W, H, total_ms, stepped_fps, z_band_filter="over_subject", render_profile=eff_profile
                )
            )
            layers.extend(
                _make_hybrid_overlay_layers(
                    ov_specs, assets_dir, root, W, H, total_ms, stepped_fps, z_band_filter="hud", render_profile=eff_profile
                )
            )
        layers.extend(_make_typography_layers(typography, "over_subject", W, H, total_ms, stepped_fps, render_profile=eff_profile))
        layers.extend(_make_typography_layers(typography, "hud", W, H, total_ms, stepped_fps, render_profile=eff_profile))
        for oi, wov in enumerate(shot_spec.get("web_overlays") or []):
            if not isinstance(wov, dict) or not wov.get("template"):
                continue
            zb = str(wov.get("z_band") or "hud").strip().lower()
            rs_ov = 1 if eff_profile == "proxy" else max(1, min(2, int(wov.get("render_scale", wov.get("renderScale", 2)) or 2)))
            layers.append({
                "id": str(wov.get("id") or f"shot_webov_{oi:02d}"),
                "type": "webOverlay",
                "template": str(wov["template"]),
                "props": copy.deepcopy(wov.get("props") or {}),
                "opacity": float(wov.get("opacity", 1.0)),
                "zBand": zb,
                "postGrade": bool(wov.get("post_grade", True)),
                "inMs": int(wov.get("in_ms", 0)),
                "outMs": int(wov.get("out_ms", total_ms)),
                "steppedFps": wov.get("stepped_fps", stepped_fps),
                "renderScale": rs_ov,
                "requireNonEmpty": bool(wov.get("require_non_empty", True)),
                "visible": True,
            })

    if src_type == "video":
        raw_vid = str(shot_spec.get("source_video") or shot_spec.get("video_path") or (shot_spec.get("images") or [""])[0] or "").strip()
        if raw_vid:
            abs_vid = raw_vid if os.path.isabs(raw_vid) else os.path.join(str(root), raw_vid)
            trim_start_ms = max(0.0, float(shot_spec.get("trim_start_sec", 0.0) or 0.0) * 1000.0)
            trim_end_raw = shot_spec.get("trim_end_sec")
            trim_end_ms = (float(trim_end_raw) * 1000.0) if trim_end_raw is not None else None
            _add_under_typo()
            layers.append({
                "id": "shot_video",
                "type": "video",
                "file": os.path.abspath(abs_vid) if os.path.exists(abs_vid) else raw_vid,
                "fit": "cover",
                "trimStartMs": trim_start_ms,
                "trimEndMs": trim_end_ms,
                "keepSourceAudio": bool(shot_spec.get("keep_source_audio", False)),
                "targetW": W,
                "targetH": H,
                "videoFps": int(fps),
                "loop": bool(layout.get("loop", True)),
                "materials": copy.deepcopy(bg_mats or fg_mats),
                "materialTarget": "bg",
                "inMs": 0,
                "outMs": total_ms,
                "steppedFps": stepped_fps,
                "visible": True,
                "opacity": 1.0,
                "keyframes": (
                    _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.0)
                    if motion_cfg
                    else [
                        {"t": 0, "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "ease": "linear"},
                        {"t": int(total_ms), "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "ease": "linear"},
                    ]
                ),
            })
            _add_over_typo()
            return layers, fx

    if src_type == "blender_3d":
        bres = shot_spec.get("_blender_resolved") or {}
        _add_under_typo()
        if bres.get("framesDir"):
            layers.append({
                "id": "shot_blender_3d",
                "type": "rgbaSequence",
                "file": str(bres["framesDir"]),
                "path": str(bres["framesDir"]),
                "sourceType": "blender_3d",
                "fullCanvas": True,
                "fitToAuthoring": True,
                "targetW": W,
                "targetH": H,
                "fps": int(bres.get("fps") or fps),
                "loop": True,
                "inMs": 0,
                "outMs": total_ms,
                "steppedFps": stepped_fps,
                "visible": True,
                "opacity": 1.0,
                "keyframes": [
                    {"t": 0, "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "opacity": 1.0, "ease": "linear"},
                    {"t": int(total_ms), "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "opacity": 1.0, "ease": "linear"},
                ],
            })
        elif bres.get("videoPath") or shot_spec.get("source_video"):
            vpath = str(bres.get("videoPath") or shot_spec.get("source_video"))
            layers.append({
                "id": "shot_blender_3d",
                "type": "video",
                "file": vpath,
                "fit": "cover",
                "targetW": W,
                "targetH": H,
                "videoFps": int(bres.get("fps") or fps),
                "loop": True,
                "inMs": 0,
                "outMs": total_ms,
                "steppedFps": stepped_fps,
                "visible": True,
                "opacity": 1.0,
                "keyframes": [
                    {"t": 0, "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "ease": "linear"},
                    {"t": int(total_ms), "x": W / 2.0, "y": H / 2.0, "scale": 1.0, "rot": 0.0, "ease": "linear"},
                ],
            })
        _add_over_typo()
        return layers, fx

    if not abs_images and src_type in ("video", "blender_3d"):
        _add_under_typo()
        _add_over_typo()
        return layers, fx

    # --- Case 2: Cutout World (Cardi B maximalist pop / surreal color worlds) ---
    if ltype == "cutout_world":
        if not is_proxy and primary_planes is None:
            primary_planes = extract_subject_planes(abs_images[0], root=root, mode="person", enable_depth=False)
        layers.append({
            "id": "world_bg",
            "type": "graphicBackdrop",
            "mode": str(layout.get("backdrop_mode", "sunburst")),
            "colors": layout.get("colors") or ["#FF2E93", "#FFD84D", "#00E5FF", "#6B2BFF"],
            "speed": float(layout.get("backdrop_speed", 1.2)),
            "cycleOnBeat": bool(layout.get("cycle_on_beat", True)),
            "materials": copy.deepcopy(bg_mats),
            "materialTarget": "bg",
            "inMs": 0,
            "outMs": total_ms,
            "steppedFps": stepped_fps,
            "visible": True,
        })
        _add_under_typo()
        if is_proxy or primary_planes is None:
            fg_file = _copy_upright_asset(abs_images[0], assets_dir / "fg_proxy_plate.png")
            fg_layer: dict[str, Any] = {
                "id": "subject_fg",
                "type": "image",
                "file": fg_file,
                "fit": "contain",
                "fitSize": [int(round(W * 0.72)), int(round(H * 0.64))],
                "parallax": 1.12,
                "materials": copy.deepcopy(fg_mats),
                "materialTarget": "fg",
                "materialMorph": copy.deepcopy(morph_cfg) if morph_cfg else None,
                "steppedFps": layout.get("fg_stepped_fps", stepped_fps),
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.0),
            }
        else:
            fg_file = _copy_upright_asset(primary_planes["fgCutoutPath"], assets_dir / "fg_cutout.png")
            fg_layer = {
                "id": "subject_fg",
                "type": "image",
                "file": fg_file,
                "fit": "cover",
                "parallax": 1.12,
                "materials": copy.deepcopy(fg_mats),
                "materialTarget": "fg",
                "materialMorph": copy.deepcopy(morph_cfg) if morph_cfg else None,
                "steppedFps": layout.get("fg_stepped_fps", stepped_fps),
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.04),
            }
        layers.append(fg_layer)
        _add_over_typo()
        return layers, fx

    # --- Case 3: Framed 4:3 (Wu-Tang raw 4:3 in 9:16 OR Take On Me comic-frame breakout) ---
    if ltype == "framed_4x3":
        # Compute 4:3 aperture centered cleanly inside 9:16 safe zone
        ap_w = int(round(W * float(layout.get("width_ratio", 0.88))))
        ap_h = int(round(ap_w * 0.75)) if layout.get("orientation", "landscape") == "landscape" else int(round(ap_w * 1.333))
        ap_h = min(int(H * 0.72), ap_h)
        cx, cy = W // 2, int(round(H * float(layout.get("center_y_ratio", 0.47))))
        ap_rect = [cx - ap_w // 2, cy - ap_h // 2, cx + ap_w // 2, cy + ap_h // 2]
        breakout = bool(layout.get("breakout", False))

        if use_planes and primary_planes is not None:
            bg_file = _copy_upright_asset(primary_planes["bgCleanPath"], assets_dir / "bg_clean.png")
            fg_file = _copy_upright_asset(primary_planes["fgCutoutPath"], assets_dir / "fg_cutout.png")
            layers.append({
                "id": "framed_bg",
                "type": "image",
                "file": bg_file,
                "fit": "cover",
                "clipRect": ap_rect,
                "parallax": 0.92,
                "materials": copy.deepcopy(bg_mats),
                "materialTarget": "bg",
                "steppedFps": layout.get("bg_stepped_fps", stepped_fps),
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": _linear_motion_kfs(cx, cy, total_ms, tier, idx, motion_cfg, min_scale=1.06),
            })
            _add_under_typo()
            if not breakout:
                layers.append({
                    "id": "framed_fg",
                    "type": "image",
                    "file": fg_file,
                    "fit": "cover",
                    "clipRect": ap_rect,
                    "parallax": 1.08,
                    "materials": copy.deepcopy(fg_mats),
                    "materialTarget": "fg",
                    "materialMorph": copy.deepcopy(morph_cfg) if morph_cfg else None,
                    "steppedFps": layout.get("fg_stepped_fps", stepped_fps),
                    "inMs": 0,
                    "outMs": total_ms,
                    "visible": True,
                    "opacity": 1.0,
                    "keyframes": _linear_motion_kfs(cx, cy, total_ms, tier, idx, motion_cfg, min_scale=1.08),
                })
            layers.append({
                "id": "frame_gate",
                "type": "graphicFrame",
                "frameStyle": "comic_panel" if breakout else "framed_4x3",
                "apertureRect": ap_rect,
                "frameColor": layout.get("frame_color", "#0D0D0F"),
                "borderColor": layout.get("border_color", "#F2ECE0"),
                "borderPx": int(layout.get("border_px", 5)),
                "sprockets": bool(layout.get("sprockets", False)),
                "sprocketSpeedPx": float(layout.get("sprocket_speed_px", 0.0)),
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
            })
            if breakout:
                # Subject breaks RIGHT OUT over the frame border!
                layers.append({
                    "id": "breakout_fg",
                    "type": "image",
                    "file": fg_file,
                    "fit": "cover",
                    "parallax": 1.14,
                    "materials": copy.deepcopy(fg_mats),
                    "materialTarget": "fg",
                    "materialMorph": copy.deepcopy(morph_cfg) if morph_cfg else None,
                    "steppedFps": layout.get("fg_stepped_fps", stepped_fps),
                    "inMs": 0,
                    "outMs": total_ms,
                    "visible": True,
                    "opacity": 1.0,
                    "keyframes": _linear_motion_kfs(cx, cy - int(H * 0.015), total_ms, tier, idx, motion_cfg, min_scale=1.10),
                })
        else:
            plate_file = _copy_upright_asset(abs_images[0], assets_dir / "plate.png")
            layers.append({
                "id": "framed_plate",
                "type": "image",
                "file": plate_file,
                "fit": "cover",
                "clipRect": ap_rect,
                "parallax": 1.0,
                "materials": copy.deepcopy(bg_mats or fg_mats),
                "materialTarget": "bg",
                "steppedFps": stepped_fps,
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": _linear_motion_kfs(cx, cy, total_ms, tier, idx, motion_cfg, min_scale=1.06),
            })
            layers.append({
                "id": "frame_gate",
                "type": "graphicFrame",
                "frameStyle": "framed_4x3",
                "apertureRect": ap_rect,
                "frameColor": layout.get("frame_color", "#0D0D0F"),
                "borderColor": layout.get("border_color", "#F2ECE0"),
                "borderPx": int(layout.get("border_px", 4)),
                "sprockets": bool(layout.get("sprockets", False)),
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
            })
        _add_over_typo()
        return layers, fx

    # --- Case 4: Multi-panel Split Screens (split_2h, split_2v, split_3, grid_2x2) ---
    if ltype in ("split_2h", "split_2v", "split_3", "grid_2x2"):
        gutter = int(layout.get("gutter_px", 12))
        rects, g_lines = _panel_rects_for_layout(
            ltype,
            W,
            H,
            gutter=gutter,
            orientation=str(layout.get("orientation") or "stacked"),
            safe_zone_inset=bool(layout.get("safe_zone_inset", False)),
        )
        panel_mats_list = layout.get("panel_materials") or []
        for p_i, rect in enumerate(rects):
            src_img = abs_images[p_i % len(abs_images)]
            pf = _copy_upright_asset(src_img, assets_dir / f"panel_{p_i:02d}.png")
            pw, ph = rect[2] - rect[0], rect[3] - rect[1]
            pcx, pcy = (rect[0] + rect[2]) * 0.5, (rect[1] + rect[3]) * 0.5
            pmats = panel_mats_list[p_i] if p_i < len(panel_mats_list) else (bg_mats or fg_mats)
            layers.append({
                "id": f"split_p{p_i}",
                "type": "image",
                "file": pf,
                "fit": "cover",
                "fitSize": [max(2, pw), max(2, ph)],
                "clipRect": rect,
                "parallax": 1.0,
                "materials": copy.deepcopy(pmats),
                "materialTarget": "bg",
                "steppedFps": stepped_fps,
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": _linear_motion_kfs(pcx, pcy, total_ms, tier, idx + p_i, motion_cfg, min_scale=1.08),
            })
        layers.append({
            "id": "split_gutters",
            "type": "graphicFrame",
            "frameStyle": "split_gutters",
            "gutterLines": g_lines,
            "gutterPx": gutter,
            "frameColor": layout.get("gutter_color", "#101012"),
            "borderColor": layout.get("border_color", "#F2ECE0"),
            "borderPx": int(layout.get("border_px", 0)),
            "inMs": 0,
            "outMs": total_ms,
            "visible": True,
        })
        if layout.get("breakout") and primary_planes is not None:
            _add_under_typo()
            fg_file = _copy_upright_asset(primary_planes["fgCutoutPath"], assets_dir / "fg_cutout.png")
            layers.append({
                "id": "split_breakout_fg",
                "type": "image",
                "file": fg_file,
                "fit": "cover",
                "parallax": 1.15,
                "materials": copy.deepcopy(fg_mats),
                "materialTarget": "fg",
                "steppedFps": stepped_fps,
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.06),
            })
        else:
            _add_under_typo()
        _add_over_typo()
        return layers, fx

    # --- Case 5: Rolling Analog Filmstrip ---
    if ltype == "filmstrip":
        rail_ratio = float(layout.get("rail_ratio", 0.11))
        inner_x0 = int(round(W * rail_ratio))
        inner_x1 = W - inner_x0
        inner_w = inner_x1 - inner_x0
        frame_h = int(round(H * 0.44))
        speed = float(layout.get("scroll_px_per_sec", 220.0))
        n_frames_strip = max(4, len(abs_images) + 2)
        for fi in range(n_frames_strip):
            pf = _copy_upright_asset(abs_images[fi % len(abs_images)], assets_dir / f"strip_{fi:02d}.png")
            y_start = fi * frame_h - frame_h // 2
            y_end = y_start + (total_ms / 1000.0) * speed
            layers.append({
                "id": f"strip_f{fi:02d}",
                "type": "image",
                "file": pf,
                "fit": "cover",
                "fitSize": [inner_w, frame_h - 14],
                "clipRect": [inner_x0, 0, inner_x1, H],
                "parallax": 1.0,
                "materials": copy.deepcopy(bg_mats or fg_mats),
                "steppedFps": stepped_fps,
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": [
                    {"t": 0, "x": W / 2.0, "y": round(y_start, 1), "scale": 1.0, "ease": "linear"},
                    {"t": int(total_ms), "x": W / 2.0, "y": round(y_end, 1), "scale": 1.0, "ease": "linear"},
                ],
            })
        layers.append({
            "id": "filmstrip_rails",
            "type": "graphicFrame",
            "frameStyle": "filmstrip_rails",
            "railRatio": rail_ratio,
            "scrollPxPerSec": speed,
            "frameColor": layout.get("frame_color", "#121214"),
            "sprocketColor": layout.get("sprocket_color", "#F2EDE2"),
            "inMs": 0,
            "outMs": total_ms,
            "steppedFps": stepped_fps,
            "visible": True,
        })
        _add_under_typo()
        _add_over_typo()
        return layers, fx

    # --- Case 6: Collage Zine (torn paper cutouts + tape + optional FG cutout) ---
    if ltype == "collage_zine":
        bg_file = _copy_upright_asset(abs_images[0], assets_dir / "collage_bg.png")
        layers.append({
            "id": "collage_base",
            "type": "image",
            "file": bg_file,
            "fit": "cover",
            "parallax": 0.90,
            "materials": copy.deepcopy(bg_mats or [{"op": "halftone_mono", "dot_size": 9}]),
            "materialTarget": "bg",
            "steppedFps": stepped_fps,
            "inMs": 0,
            "outMs": total_ms,
            "visible": True,
            "opacity": 1.0,
            "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.08),
        })
        _add_under_typo()
        card_slots = [
            (0.32, 0.34, -7.5, 0.52),
            (0.68, 0.56, 6.0, 0.50),
            (0.46, 0.72, -3.5, 0.46),
        ]
        n_cards = min(len(card_slots), max(2, len(abs_images)))
        for ci in range(n_cards):
            src_c = abs_images[(ci + 1) % len(abs_images)] if len(abs_images) > 1 else abs_images[0]
            cf = _copy_upright_asset(src_c, assets_dir / f"zine_card_{ci:02d}.png")
            rx, ry, rot_deg, scale_r = card_slots[ci]
            cw, ch = int(W * scale_r), int(W * scale_r * 1.15)
            layers.append({
                "id": f"zine_card_{ci:02d}",
                "type": "image",
                "file": cf,
                "fit": "cover",
                "fitSize": [cw, ch],
                "scrapbookFrame": {"enabled": True, "tape": True, "shadow": True, "seed": 31 + ci * 17},
                "materials": copy.deepcopy(fg_mats or [{"op": "xerox", "contrast": 2.4}]),
                "steppedFps": stepped_fps,
                "inMs": 0,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": [
                    {"t": 0, "x": round(W * rx, 1), "y": round(H * ry, 1), "scale": 0.96, "rot": rot_deg, "ease": "linear"},
                    {"t": int(total_ms), "x": round(W * rx + (10 if ci % 2 == 0 else -10), 1), "y": round(H * ry - 8, 1), "scale": 1.02, "rot": rot_deg * 0.85, "ease": "linear"},
                ],
            })
        _add_over_typo()
        return layers, fx

    # --- Case 7: Explosive Beat-Accumulating PiP Stack (Cardi B / Maximalist Pop) ---
    if ltype == "pip_stack":
        base_file = _copy_upright_asset(abs_images[0], assets_dir / "pip_base.png")
        layers.append({
            "id": "pip_base",
            "type": "image",
            "file": base_file,
            "fit": "cover",
            "parallax": 0.92,
            "materials": copy.deepcopy(bg_mats),
            "materialTarget": "bg",
            "steppedFps": stepped_fps,
            "inMs": 0,
            "outMs": total_ms,
            "visible": True,
            "opacity": 1.0,
            "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.08),
        })
        _add_under_typo()
        pip_beats = [b for b in (events_ms.get("beat") or []) if b >= handle_pre_ms - 10]
        max_cards = min(6, max(2, int(layout.get("max_cards", max(3, len(abs_images))))))
        if len(pip_beats) < max_cards:
            step_ms = max(180.0, (total_ms - handle_pre_ms - handle_post_ms) / max(1, max_cards))
            pip_beats = [handle_pre_ms + i * step_ms for i in range(max_cards)]

        card_positions = [
            (0.28, 0.30, -8.0),
            (0.72, 0.36, 7.5),
            (0.34, 0.60, 5.0),
            (0.68, 0.65, -6.5),
            (0.50, 0.48, 3.0),
            (0.48, 0.44, -4.0),
        ]
        card_w = int(round(W * float(layout.get("card_width_ratio", 0.56))))
        card_h = int(round(card_w * 1.15))
        for ci in range(max_cards):
            src_c = abs_images[(ci + 1) % len(abs_images)] if len(abs_images) > 1 else abs_images[0]
            pf = _copy_upright_asset(src_c, assets_dir / f"pip_{ci:02d}.png")
            t_in = int(round(pip_beats[ci]))
            rx, ry, rot_deg = card_positions[ci % len(card_positions)]
            layers.append({
                "id": f"pip_card_{ci:02d}",
                "type": "image",
                "file": pf,
                "fit": "cover",
                "fitSize": [card_w, card_h],
                "scrapbookFrame": {"enabled": True, "tape": False, "shadow": True, "borderInset": 0.015, "edgeSoftness": 0.04, "waterBloom": 0.0, "seed": 70 + ci},
                "materials": copy.deepcopy(fg_mats),
                "materialTarget": "fg",
                "steppedFps": stepped_fps,
                "inMs": t_in,
                "outMs": total_ms,
                "visible": True,
                "opacity": 1.0,
                "keyframes": [
                    {"t": t_in, "x": round(W * rx, 1), "y": round(H * ry, 1), "scale": 0.25, "rot": rot_deg * 1.6, "ease": "backOut"},
                    {"t": min(total_ms, t_in + 170), "x": round(W * rx, 1), "y": round(H * ry, 1), "scale": 1.02, "rot": rot_deg, "ease": "backOut"},
                    {"t": int(total_ms), "x": round(W * rx, 1), "y": round(H * ry, 1), "scale": 1.06, "rot": rot_deg, "ease": "linear"},
                ],
            })
        _add_over_typo()
        return layers, fx

    # --- Case 8: Full-Frame (with optional FG/BG split + behind-subject typography + hybrid materials) ---
    if use_planes and primary_planes is not None:
        bg_file = _copy_upright_asset(primary_planes["bgCleanPath"], assets_dir / "bg_clean.png")
        fg_file = _copy_upright_asset(primary_planes["fgCutoutPath"], assets_dir / "fg_cutout.png")
        bg_layer: dict[str, Any] = {
            "id": "shot_bg",
            "type": "image",
            "file": bg_file,
            "fit": "cover",
            "parallax": 0.90,
            "materials": copy.deepcopy(bg_mats),
            "materialTarget": "bg",
            "steppedFps": layout.get("bg_stepped_fps", stepped_fps),
            "inMs": 0,
            "outMs": total_ms,
            "visible": True,
            "opacity": 1.0,
            "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.10),
        }
        if primary_planes.get("depthMapPath") and shot_spec.get("enable_depth", False):
            d_file = _copy_upright_asset(primary_planes["depthMapPath"], assets_dir / "depth_map.png")
            bg_layer["depthMap"] = d_file
            bg_layer["depthParallax"] = {"shiftX": 0.65 if idx % 2 == 0 else -0.65, "shiftY": 0.16, "focusDepth": 0.55, "maxShiftPx": 18.0}
        layers.append(bg_layer)
        _add_under_typo()
        layers.append({
            "id": "shot_fg",
            "type": "image",
            "file": fg_file,
            "fit": "cover",
            "parallax": 1.12,
            "materials": copy.deepcopy(fg_mats),
            "materialTarget": "fg",
            "materialMorph": copy.deepcopy(morph_cfg) if morph_cfg else None,
            "steppedFps": layout.get("fg_stepped_fps", stepped_fps),
            "inMs": 0,
            "outMs": total_ms,
            "visible": True,
            "opacity": 1.0,
            "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.10),
        })
        _add_over_typo()
        return layers, fx

    # Simple single full-frame image with optional materials & overlays
    plate_file = _copy_upright_asset(abs_images[0], assets_dir / "plate.png")
    layers.append({
        "id": "shot_plate",
        "type": "image",
        "file": plate_file,
        "fit": "cover",
        "parallax": 1.0,
        "materials": copy.deepcopy(bg_mats or fg_mats),
        "materialTarget": "bg",
        "materialMorph": copy.deepcopy(morph_cfg) if morph_cfg else None,
        "steppedFps": stepped_fps,
        "inMs": 0,
        "outMs": total_ms,
        "visible": True,
        "opacity": 1.0,
        "keyframes": _linear_motion_kfs(W / 2.0, H / 2.0, total_ms, tier, idx, motion_cfg, min_scale=1.10),
    })
    _add_under_typo()
    _add_over_typo()
    return layers, fx
