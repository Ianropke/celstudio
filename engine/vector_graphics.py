"""Deterministic Vector & SVG Overlay Engine for CelStudio v10.1.

Supports:
- Local SVG rasterization via `resvg` with bounded LRU caching and animated `{{var}}` substitution
- Crisp bold sans-serif `editorial_caption` overlays with LinkedIn 4:5 Safe Zone enforcement
- Pure-Pillow deterministic `diagram` overlays (lines/pulses, nodes, lights, pills, dayStrip)
- Post-grade rendering so semantic accent colors remain mathematically exact
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections import OrderedDict
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from engine.studio_fabric import resolve_library_uri

_SVG_CACHE: OrderedDict[tuple[str, int, int], Image.Image] = OrderedDict()
_SVG_CACHE_MAX = 128
_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


def find_resvg_bin() -> str | None:
    """Locate local `resvg` SVG rasterizer binary."""
    for cand in (
        os.environ.get("CELSTUDIO_RESVG_BIN"),
        shutil.which("resvg"),
        "/opt/homebrew/bin/resvg",
        "/usr/local/bin/resvg",
    ):
        if cand and os.path.exists(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _parse_hex_rgb(val: Any, default: tuple[int, int, int] = (244, 247, 250)) -> tuple[int, int, int]:
    if not val:
        return default
    s = str(val).strip()
    m = _HEX_RE.match(s)
    if not m:
        return default
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _hex_from_rgb(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(
        max(0, min(255, int(round(rgb[0])))),
        max(0, min(255, int(round(rgb[1])))),
        max(0, min(255, int(round(rgb[2])))),
    )


def _apply_ease(u: float, ease: str = "linear") -> float:
    u = max(0.0, min(1.0, float(u)))
    e = str(ease or "linear").lower()
    if e == "step":
        return 1.0 if u >= 1.0 else 0.0
    if e == "easeout":
        return 1.0 - (1.0 - u) ** 3
    if e == "easein":
        return u ** 3
    if e in ("easeinout", "smooth"):
        return u * u * (3.0 - 2.0 * u)
    return u


def _interp_value(v0: Any, v1: Any, u: float) -> Any:
    if isinstance(v0, (int, float)) and isinstance(v1, (int, float)):
        return float(v0) + (float(v1) - float(v0)) * u
    if isinstance(v0, str) and isinstance(v1, str) and _HEX_RE.match(v0.strip()) and _HEX_RE.match(v1.strip()):
        c0 = _parse_hex_rgb(v0)
        c1 = _parse_hex_rgb(v1)
        return _hex_from_rgb((
            c0[0] + (c1[0] - c0[0]) * u,
            c0[1] + (c1[1] - c0[1]) * u,
            c0[2] + (c1[2] - c0[2]) * u,
        ))
    return v1 if u >= 1.0 else v0


def eval_animated_vars(animate_cfg: dict | None, t_ms: float, duration_ms: float) -> dict[str, Any]:
    """Evaluate animated SVG template variables from keyframe lists `[{t, v, ease}]`."""
    dur = max(1.0, float(duration_ms or 1000.0))
    t_val = max(0.0, float(t_ms))
    vars_out: dict[str, Any] = {
        "t_ms": round(t_val, 2),
        "t_sec": round(t_val / 1000.0, 4),
        "progress": round(max(0.0, min(1.0, t_val / dur)), 5),
    }
    if not isinstance(animate_cfg, dict):
        return vars_out

    for name, spec in animate_cfg.items():
        if isinstance(spec, list) and spec:
            kfs = sorted(
                (k for k in spec if isinstance(k, dict) and "t" in k and "v" in k),
                key=lambda k: float(k["t"]),
            )
            if not kfs:
                continue
            if t_val <= float(kfs[0]["t"]):
                val = kfs[0]["v"]
            elif t_val >= float(kfs[-1]["t"]):
                val = kfs[-1]["v"]
            else:
                val = kfs[-1]["v"]
                for a, b in zip(kfs, kfs[1:]):
                    ta, tb = float(a["t"]), float(b["t"])
                    if ta <= t_val <= tb:
                        span = max(1e-6, tb - ta)
                        ease = str(b.get("ease") or a.get("ease") or "linear")
                        u = _apply_ease((t_val - ta) / span, ease)
                        val = _interp_value(a["v"], b["v"], u)
                        break
            if isinstance(val, float):
                val = round(val, 4)
            vars_out[name] = val
        else:
            vars_out[name] = spec
    return vars_out


def substitute_svg_vars(svg_text: str, variables: dict[str, Any] | None) -> str:
    """Replace `{{var}}` tokens inside an SVG template deterministically."""
    if not variables:
        return svg_text

    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in variables:
            return match.group(0)
        val = variables[key]
        if isinstance(val, float):
            if abs(val - round(val)) < 1e-4:
                return str(int(round(val)))
            return f"{val:.4f}".rstrip("0").rstrip(".")
        return str(val)

    return _VAR_RE.sub(_repl, svg_text)


def render_svg_to_rgba(
    svg_text: str,
    width: int,
    height: int,
    variables: dict[str, Any] | None = None,
) -> Image.Image:
    """Rasterize SVG markup to an exact `(width, height)` RGBA PIL.Image via local `resvg`."""
    w = max(1, int(width))
    h = max(1, int(height))
    resolved = substitute_svg_vars(svg_text, variables)
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()
    key = (digest, w, h)
    cached = _SVG_CACHE.get(key)
    if cached is not None:
        _SVG_CACHE.move_to_end(key)
        return cached.copy()

    resvg_bin = find_resvg_bin()
    if not resvg_bin:
        raise RuntimeError(
            "resvg binary not found. Install it via `brew install resvg` or set CELSTUDIO_RESVG_BIN."
        )

    with tempfile.TemporaryDirectory(prefix="cel_resvg_") as tmp:
        in_svg = os.path.join(tmp, "in.svg")
        out_png = os.path.join(tmp, "out.png")
        with open(in_svg, "w", encoding="utf-8") as fh:
            fh.write(resolved)
        proc = subprocess.run(
            [resvg_bin, "--width", str(w), "--height", str(h), in_svg, out_png],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0 or not os.path.exists(out_png):
            raise RuntimeError(f"resvg failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        with Image.open(out_png) as im:
            rgba = im.convert("RGBA")
        if rgba.size != (w, h):
            fitted = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            fitted.alpha_composite(rgba, ((w - rgba.width) // 2, (h - rgba.height) // 2))
            rgba = fitted

    _SVG_CACHE[key] = rgba
    _SVG_CACHE.move_to_end(key)
    while len(_SVG_CACHE) > _SVG_CACHE_MAX:
        _SVG_CACHE.popitem(last=False)
    return rgba.copy()


def load_editorial_sans_font(px: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load crisp Scandinavian editorial sans-serif font on macOS."""
    size = max(12, int(round(px)))
    candidates: list[tuple[str, int]] = (
        [
            ("/Users/ianropke/Library/Fonts/OpenSans-Bold.ttf", 0),
            ("/System/Library/Fonts/Avenir Next.ttc", 0),
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1),
            ("/System/Library/Fonts/SFNS.ttf", 0),
        ]
        if bold
        else [
            ("/Users/ianropke/Library/Fonts/SourceSansPro-SemiBold.ttf", 0),
            ("/Users/ianropke/Library/Fonts/OpenSans-Regular.ttf", 0),
            ("/System/Library/Fonts/HelveticaNeue.ttc", 0),
            ("/System/Library/Fonts/SFNS.ttf", 0),
        ]
    )
    for fp, idx in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=size, index=idx)
            except Exception:
                try:
                    return ImageFont.truetype(fp, size=size)
                except Exception:
                    pass
    return ImageFont.load_default()


def _is_aspect_4x5(W: int, H: int) -> bool:
    return H > W and abs((W / max(1.0, float(H))) - 0.8) < 0.05


def _default_safe_box(W: int, H: int) -> tuple[int, int, int, int]:
    if _is_aspect_4x5(W, H):
        # LinkedIn 4:5 locked safe zone: x: 72..1008, y: 140..340 at 1080x1350
        return (
            int(round(W * 72 / 1080)),
            int(round(H * 140 / 1350)),
            int(round(W * 1008 / 1080)),
            int(round(H * 340 / 1350)),
        )
    if H > W:
        return (int(round(W * 0.08)), int(round(H * 0.10)), int(round(W * 0.92)), int(round(H * 0.25)))
    return (int(round(W * 0.06)), int(round(H * 0.08)), int(round(W * 0.94)), int(round(H * 0.24)))


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int, max_lines: int) -> list[str]:
    words = [w for w in str(text or "").split() if w]
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for wd in words[1:]:
        cand = f"{cur} {wd}"
        bb = draw.textbbox((0, 0), cand, font=font)
        if (bb[2] - bb[0]) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = wd
    lines.append(cur)
    if len(lines) > max_lines:
        return lines  # caller will shrink font and retry
    return lines


def _compute_fade_alpha(layer: dict, cfg: dict, t_ms: float) -> float:
    in_ms = float(layer.get("inMs") or 0.0)
    out_raw = layer.get("outMs")
    out_ms = float(out_raw) if out_raw is not None else 1e9
    fade_in = float(cfg.get("fadeInMs", layer.get("fadeInMs", 180)))
    fade_out = float(cfg.get("fadeOutMs", layer.get("fadeOutMs", 220)))
    a = 1.0
    if fade_in > 0 and t_ms < in_ms + fade_in:
        a = min(a, max(0.0, (t_ms - in_ms) / fade_in))
    if fade_out > 0 and out_ms < 1e8 and t_ms > out_ms - fade_out:
        a = min(a, max(0.0, (out_ms - t_ms) / fade_out))
    return max(0.0, min(1.0, a))


def render_editorial_caption_overlay(W: int, H: int, layer: dict, t_ms: float) -> Image.Image:
    """Render deterministic high-contrast bold sans-serif caption inside Safe Zone."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cfg = dict(layer.get("config") or {})
    text = str(cfg.get("text") if cfg.get("text") is not None else (layer.get("text") or "")).strip()
    if not text:
        return ov

    alpha_mul = _compute_fade_alpha(layer, cfg, t_ms)
    if alpha_mul <= 0.01:
        return ov

    sb_raw = cfg.get("safeBox") or layer.get("safeBox")
    if isinstance(sb_raw, (list, tuple)) and len(sb_raw) == 4:
        sx0, sy0, sx1, sy1 = (int(round(float(v))) for v in sb_raw)
    else:
        sx0, sy0, sx1, sy1 = _default_safe_box(W, H)
    sx0 = max(0, min(W - 2, sx0))
    sy0 = max(0, min(H - 2, sy0))
    sx1 = max(sx0 + 1, min(W, sx1))
    sy1 = max(sy0 + 1, min(H, sy1))

    fg = _parse_hex_rgb(cfg.get("color", "#F4F7FA"), (244, 247, 250))
    bg = _parse_hex_rgb(cfg.get("bgColor", "#0B1A2B"), (11, 26, 43))
    bg_op = max(0.0, min(1.0, float(cfg.get("bgOpacity", 0.78))))
    accent_hex = cfg.get("accentColor")
    accent_rgb = _parse_hex_rgb(accent_hex) if accent_hex else None
    max_lines = max(1, int(cfg.get("maxLines", 2)))
    align = str(cfg.get("align") or "center").lower()
    bold = bool(cfg.get("bold", True))
    pad_x = max(8, int(round(W * 0.026))) if bg_op > 0.01 else 0
    pad_y = max(6, int(round(W * 0.016))) if bg_op > 0.01 else 0
    accent_bar_w = max(4, int(round(W * 0.008))) if (accent_rgb and bg_op > 0.01) else 0

    avail_w = max(40, (sx1 - sx0) - pad_x * 2 - accent_bar_w - (12 if accent_bar_w else 0))
    avail_h = max(24, (sy1 - sy0) - pad_y * 2)
    font_size = int(cfg.get("fontSize") or max(20, round(W * 0.052)))

    draw = ImageDraw.Draw(ov)
    chosen_font = load_editorial_sans_font(font_size, bold=bold)
    lines: list[str] = [text]
    line_h = font_size
    line_gap = max(4, int(round(font_size * 0.18)))

    for sz in range(font_size, 15, -2):
        f_try = load_editorial_sans_font(sz, bold=bold)
        ls = _wrap_text(draw, text, f_try, avail_w, max_lines)
        bb_ref = draw.textbbox((0, 0), "Ag", font=f_try)
        lh = max(12, bb_ref[3] - bb_ref[1])
        lg = max(4, int(round(sz * 0.18)))
        total_h = len(ls) * lh + max(0, len(ls) - 1) * lg
        max_lw = max((draw.textbbox((0, 0), ln, font=f_try)[2] - draw.textbbox((0, 0), ln, font=f_try)[0] for ln in ls), default=0)
        chosen_font = f_try
        lines = ls
        line_h = lh
        line_gap = lg
        if len(ls) <= max_lines and max_lw <= avail_w and total_h <= avail_h:
            break

    text_widths = [draw.textbbox((0, 0), ln, font=chosen_font)[2] - draw.textbbox((0, 0), ln, font=chosen_font)[0] for ln in lines]
    block_w = max(text_widths, default=0)
    block_h = len(lines) * line_h + max(0, len(lines) - 1) * line_gap
    box_w = min(sx1 - sx0, block_w + pad_x * 2 + (accent_bar_w + 12 if accent_bar_w else 0))
    box_h = min(sy1 - sy0, block_h + pad_y * 2)

    if align == "left":
        bx0 = sx0
    else:
        bx0 = sx0 + ((sx1 - sx0) - box_w) // 2
    bx1 = bx0 + box_w

    target_y = cfg.get("y", layer.get("y"))
    if target_y is not None:
        cy = int(round(float(target_y)))
        by0 = max(sy0, min(sy1 - box_h, cy - box_h // 2))
    else:
        by0 = sy0 + ((sy1 - sy0) - box_h) // 2
    by1 = by0 + box_h

    if bg_op > 0.01:
        radius = max(6, int(round(min(box_w, box_h) * 0.14)))
        draw.rounded_rectangle(
            (bx0, by0, bx1, by1),
            radius=radius,
            fill=(*bg, int(round(255 * bg_op * alpha_mul))),
        )
        if accent_rgb:
            draw.rounded_rectangle(
                (bx0 + max(4, pad_x // 2), by0 + max(6, pad_y // 2), bx0 + max(4, pad_x // 2) + accent_bar_w, by1 - max(6, pad_y // 2)),
                radius=max(2, accent_bar_w // 2),
                fill=(*accent_rgb, int(round(255 * alpha_mul))),
            )

    tx_offset = bx0 + pad_x + (accent_bar_w + 12 if accent_bar_w else 0)
    cur_y = by0 + (box_h - block_h) // 2
    for ln, lw in zip(lines, text_widths):
        if align == "left":
            tx = tx_offset
        else:
            inner_w = box_w - pad_x * 2 - (accent_bar_w + 12 if accent_bar_w else 0)
            tx = tx_offset + max(0, (inner_w - lw) // 2)
        bb_ln = draw.textbbox((0, 0), ln, font=chosen_font)
        draw.text((tx, cur_y - bb_ln[1]), ln, font=chosen_font, fill=(*fg, int(round(255 * alpha_mul))))
        cur_y += line_h + line_gap
    return ov


def _sample_polyline_or_quad(pts: list[tuple[float, float]], steps: int = 40) -> list[tuple[float, float]]:
    if len(pts) == 3:
        p0, p1, p2 = pts
        out = []
        for i in range(steps + 1):
            u = i / float(steps)
            iu = 1.0 - u
            out.append((
                iu * iu * p0[0] + 2 * iu * u * p1[0] + u * u * p2[0],
                iu * iu * p0[1] + 2 * iu * u * p1[1] + u * u * p2[1],
            ))
        return out
    return pts


def _point_at_progress(dense: list[tuple[float, float]], prog: float) -> tuple[float, float]:
    if not dense:
        return (0.0, 0.0)
    if len(dense) == 1 or prog <= 0.0:
        return dense[0]
    cum = [0.0]
    for a, b in zip(dense, dense[1:]):
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1]
    if total <= 1e-4 or prog >= 1.0:
        return dense[-1]
    tgt = total * max(0.0, min(1.0, prog))
    for i in range(1, len(dense)):
        if cum[i] >= tgt:
            seg = max(1e-4, cum[i] - cum[i - 1])
            f = (tgt - cum[i - 1]) / seg
            return (
                dense[i - 1][0] + (dense[i][0] - dense[i - 1][0]) * f,
                dense[i - 1][1] + (dense[i][1] - dense[i - 1][1]) * f,
            )
    return dense[-1]


def _draw_dashed_polyline(draw: ImageDraw.ImageDraw, pts: list[tuple[float, float]], fill: tuple[int, int, int, int], width: int, dash_px: float = 16.0, gap_px: float = 12.0) -> None:
    for a, b in zip(pts, pts[1:]):
        seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg_len <= 1e-3:
            continue
        dx, dy = (b[0] - a[0]) / seg_len, (b[1] - a[1]) / seg_len
        pos = 0.0
        while pos < seg_len:
            end_p = min(seg_len, pos + dash_px)
            p0 = (a[0] + dx * pos, a[1] + dy * pos)
            p1 = (a[0] + dx * end_p, a[1] + dy * end_p)
            draw.line([p0, p1], fill=fill, width=width)
            pos += dash_px + gap_px


def render_diagram_overlay(W: int, H: int, layer: dict, t_ms: float) -> Image.Image:
    """Pure-Pillow deterministic vector diagram renderer (`preset == 'diagram'`)."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cfg = dict(layer.get("config") or {})
    elements = cfg.get("elements") or layer.get("elements") or []
    if not elements:
        return ov

    d = ImageDraw.Draw(ov)
    for el in elements:
        if not isinstance(el, dict):
            continue
        et = str(el.get("type") or "").lower()
        el_in = el.get("inMs")
        el_out = el.get("outMs")
        if el_in is not None and t_ms < float(el_in):
            continue
        if el_out is not None and t_ms > float(el_out):
            continue

        if et == "line":
            raw_pts = el.get("points") or []
            if len(raw_pts) < 2:
                continue
            pts = [(float(p[0]), float(p[1])) for p in raw_pts]
            dense = _sample_polyline_or_quad(pts, steps=48) if (el.get("curved", True) and len(pts) == 3) else pts
            ds = float(el.get("drawStartMs", 0))
            de = float(el.get("drawEndMs", 0))
            if de > ds:
                prog = max(0.0, min(1.0, (t_ms - ds) / (de - ds)))
                prog = _apply_ease(prog, str(el.get("ease") or "easeOut"))
            else:
                prog = 1.0
            if prog <= 0.005:
                continue
            cum = [0.0]
            for a, b in zip(dense, dense[1:]):
                cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
            tgt = cum[-1] * prog
            drawn = [dense[0]]
            for i in range(1, len(dense)):
                if cum[i] <= tgt:
                    drawn.append(dense[i])
                else:
                    seg = max(1e-4, cum[i] - cum[i - 1])
                    f = (tgt - cum[i - 1]) / seg
                    drawn.append((
                        dense[i - 1][0] + (dense[i][0] - dense[i - 1][0]) * f,
                        dense[i - 1][1] + (dense[i][1] - dense[i - 1][1]) * f,
                    ))
                    break
            col = _parse_hex_rgb(el.get("color", "#2EAD6B"), (46, 173, 107))
            al = int(round(max(0.0, min(1.0, float(el.get("opacity", 1.0)))) * 255))
            lw = max(1, int(round(float(el.get("width", 5)))))
            if el.get("dashed"):
                _draw_dashed_polyline(d, drawn, (*col, al), lw, float(el.get("dashPx", 16)), float(el.get("gapPx", 12)))
            else:
                d.line(drawn, fill=(*col, al), width=lw, joint="curve")

            pulse = el.get("pulse")
            if isinstance(pulse, dict):
                ps = float(pulse.get("startMs", 0))
                pe = float(pulse.get("endMs", 1000))
                if ps <= t_ms <= pe:
                    pu = (t_ms - ps) / max(1.0, pe - ps)
                    px, py = _point_at_progress(dense, pu)
                    pr = max(4, int(round(float(pulse.get("radius", 10)))))
                    pc = _parse_hex_rgb(pulse.get("color", "#F28C28"), (242, 140, 40))
                    d.ellipse((px - pr * 1.8, py - pr * 1.8, px + pr * 1.8, py + pr * 1.8), fill=(*pc, 90))
                    d.ellipse((px - pr, py - pr, px + pr, py + pr), fill=(*pc, 255))

        elif et == "node":
            cx, cy = float(el.get("x", W / 2)), float(el.get("y", H / 2))
            nw = float(el.get("width", el.get("size", 88)))
            nh = float(el.get("height", el.get("size", 88)))
            col_hex = el.get("color", "#2EAD6B")
            alert_at = el.get("alertAtMs")
            recover_at = el.get("recoverAtMs")
            if alert_at is not None and t_ms >= float(alert_at):
                if recover_at is None or t_ms < float(recover_at):
                    col_hex = el.get("alertColor", "#F28C28")
            col = _parse_hex_rgb(col_hex, (46, 173, 107))
            bg_c = _parse_hex_rgb(el.get("bgColor", "#0B1A2B"), (11, 26, 43))
            stroke_w = max(2, int(round(float(el.get("strokeWidth", 4)))))
            box = (cx - nw / 2, cy - nh / 2, cx + nw / 2, cy + nh / 2)
            shape = str(el.get("shape") or "rect").lower()
            if shape == "circle":
                d.ellipse(box, fill=(*bg_c, 238), outline=(*col, 255), width=stroke_w)
            else:
                rad = int(round(float(el.get("radius", 14))))
                d.rounded_rectangle(box, radius=rad, fill=(*bg_c, 238), outline=(*col, 255), width=stroke_w)
            lbl = str(el.get("label") or "").strip()
            if lbl:
                f = load_editorial_sans_font(int(el.get("fontSize") or max(16, round(min(nw, nh) * 0.24))), bold=True)
                tb = d.textbbox((0, 0), lbl, font=f)
                lw, lh = tb[2] - tb[0], tb[3] - tb[1]
                tc = _parse_hex_rgb(el.get("textColor", "#F4F7FA"), (244, 247, 250))
                d.text((cx - lw / 2, cy - lh / 2 - tb[1]), lbl, font=f, fill=(*tc, 255))

        elif et == "light":
            cx, cy = float(el.get("x", W / 2)), float(el.get("y", H / 2))
            r = max(4.0, float(el.get("radius", 18)))
            sw_at = el.get("switchAtMs")
            is_on = (sw_at is not None and t_ms >= float(sw_at))
            col = _parse_hex_rgb(el.get("onColor", "#2EAD6B") if is_on else el.get("offColor", "#D94B43"))
            halo_r = r * 1.65
            d.ellipse((cx - halo_r, cy - halo_r, cx + halo_r, cy + halo_r), fill=(*col, 85))
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*col, 255), outline=(244, 247, 250, 220), width=max(1, int(round(r * 0.14))))

        elif et == "pill":
            text = str(el.get("text") or "").strip()
            if not text:
                continue
            cx, cy = float(el.get("x", W / 2)), float(el.get("y", H / 2))
            fs = int(el.get("fontSize") or max(20, round(W * 0.032)))
            f = load_editorial_sans_font(fs, bold=True)
            tb = d.textbbox((0, 0), text, font=f)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            px = int(el.get("padX", round(fs * 0.6)))
            py = int(el.get("padY", round(fs * 0.34)))
            bg_c = _parse_hex_rgb(el.get("bgColor", "#0B1A2B"), (11, 26, 43))
            fg_c = _parse_hex_rgb(el.get("textColor", "#F4F7FA"), (244, 247, 250))
            bd_hex = el.get("borderColor")
            bd_c = (*_parse_hex_rgb(bd_hex), 255) if bd_hex else None
            box = (cx - tw / 2 - px, cy - th / 2 - py, cx + tw / 2 + px, cy + th / 2 + py)
            d.rounded_rectangle(
                box,
                radius=max(6, int(round((th + py * 2) * 0.30))),
                fill=(*bg_c, int(round(max(0.0, min(1.0, float(el.get("bgOpacity", 0.90)))) * 255))),
                outline=bd_c,
                width=max(2, int(round(float(el.get("borderWidth", 3))))) if bd_c else 0,
            )
            d.text((cx - tw / 2, cy - th / 2 - tb[1]), text, font=f, fill=(*fg_c, 255))

        elif et == "daystrip":
            items = [str(x) for x in (el.get("items") or ["FRI", "SAT", "SUN", "MON"])]
            if not items:
                continue
            cx, cy = float(el.get("x", W / 2)), float(el.get("y", H / 2))
            ss = float(el.get("startMs", 0))
            se = float(el.get("endMs", ss + 4000))
            if t_ms <= ss:
                active_idx = 0
            elif t_ms >= se:
                active_idx = len(items) - 1
            else:
                frac = (t_ms - ss) / max(1.0, se - ss)
                active_idx = min(len(items) - 1, int(frac * len(items)))
            cell_w = float(el.get("cellWidth", 132))
            cell_h = float(el.get("cellHeight", 58))
            gap = float(el.get("gap", 14))
            total_w = len(items) * cell_w + max(0, len(items) - 1) * gap
            x0 = cx - total_w / 2
            f = load_editorial_sans_font(int(el.get("fontSize") or max(20, round(cell_h * 0.48))), bold=True)
            ac_c = _parse_hex_rgb(el.get("activeColor", "#2EAD6B"), (46, 173, 107))
            idle_bg = _parse_hex_rgb(el.get("bgColor", "#14263C"), (20, 38, 60))
            fg_c = _parse_hex_rgb(el.get("textColor", "#F4F7FA"), (244, 247, 250))
            for i, lbl in enumerate(items):
                bx0 = x0 + i * (cell_w + gap)
                by0 = cy - cell_h / 2
                fill_c = (*ac_c, 255) if i == active_idx else (*idle_bg, 220)
                d.rounded_rectangle((bx0, by0, bx0 + cell_w, by0 + cell_h), radius=10, fill=fill_c)
                tb = d.textbbox((0, 0), lbl, font=f)
                lw, lh = tb[2] - tb[0], tb[3] - tb[1]
                d.text((bx0 + (cell_w - lw) / 2, by0 + (cell_h - lh) / 2 - tb[1]), lbl, font=f, fill=(*fg_c, 255 if i == active_idx else 170))
    return ov


def _resolve_svg_text(root: str, scene_id: str, layer: dict) -> str:
    inline = layer.get("svg") or (layer.get("config") or {}).get("svg")
    if isinstance(inline, str) and inline.strip():
        return inline
    fref = layer.get("file") or (layer.get("config") or {}).get("file")
    if not fref:
        raise ValueError("vectorOverlay preset='svg' requires either inline 'svg' or 'file'.")
    fref_s = str(fref)
    if fref_s.startswith("studio://"):
        res_p = resolve_library_uri(fref_s)
        if not res_p or not res_p.exists():
            raise FileNotFoundError(f"SVG asset not found: {fref_s}")
        return res_p.read_text(encoding="utf-8")
    if os.path.isabs(fref_s):
        path = fref_s
    else:
        cand_assets = os.path.join(root, "scenes", scene_id, "assets", fref_s)
        cand_scene = os.path.join(root, "scenes", scene_id, fref_s)
        cand_root = os.path.join(root, fref_s)
        path = cand_assets if os.path.exists(cand_assets) else (cand_scene if os.path.exists(cand_scene) else cand_root)
    if not os.path.exists(path):
        raise FileNotFoundError(f"SVG asset not found: {fref_s}")
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def render_vector_overlay(
    root: str,
    scene_id: str,
    W: int,
    H: int,
    layer: dict,
    t_ms: float,
    duration_ms: float,
    *,
    time_cover_fn=None,
) -> Image.Image:
    """Dispatch `vectorOverlay` presets: `time_cover`, `svg`, `editorial_caption`, `diagram`."""
    preset = str(layer.get("preset") or "time_cover").lower()
    if preset == "time_cover":
        if time_cover_fn is not None:
            return time_cover_fn(W, H, t_ms, layer.get("config"))
        from engine.spiderverse import render_time_cover_overlay
        return render_time_cover_overlay(W, H, t_ms, layer.get("config"))
    if preset == "svg":
        svg_text = _resolve_svg_text(root, scene_id, layer)
        anim_cfg = layer.get("animate") if layer.get("animate") is not None else (layer.get("config") or {}).get("animate")
        vars_map = eval_animated_vars(anim_cfg, t_ms, duration_ms)
        if isinstance((layer.get("config") or {}).get("vars"), dict):
            merged = dict((layer.get("config") or {})["vars"])
            merged.update(vars_map)
            vars_map = merged
        return render_svg_to_rgba(svg_text, W, H, variables=vars_map)
    if preset == "editorial_caption":
        return render_editorial_caption_overlay(W, H, layer, t_ms)
    if preset == "diagram":
        return render_diagram_overlay(W, H, layer, t_ms)
    return Image.new("RGBA", (W, H), (0, 0, 0, 0))
