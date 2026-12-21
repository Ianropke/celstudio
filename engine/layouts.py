"""CelStudio Composable Canvas Layout Engine & Graphic Frame / Interlude Renderers.

Compiles multi-photo layouts, split-screens, 4:3 gates, filmstrips, PiP beat-stacks,
cutout worlds, frame-breakouts, and depth-sandwiched typography into CelStudio scene layers.
"""

from __future__ import annotations

import copy
import math
import os
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from engine.beat_fx import extract_shot_events_ms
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

    s0 = max(min_scale, float(mc["scale_start"])) if mc.get("scale_start") is not None else max(min_scale, s0)
    s1 = max(min_scale, float(mc["scale_end"])) if mc.get("scale_end") is not None else max(min_scale, s1)
    dx = float(mc["pan_x"]) if mc.get("pan_x") is not None else dx
    dy = float(mc["pan_y"]) if mc.get("pan_y") is not None else dy
    rot0 = float(mc.get("rot_start", 0.0))
    rot1 = float(mc.get("rot_end", 0.0))

    return [
        {"t": 0, "x": round(cx - dx * 0.5, 2), "y": round(cy - dy * 0.5, 2), "scale": round(s0, 4), "rot": rot0, "ease": "linear"},
        {"t": int(total_ms), "x": round(cx + dx * 0.5, 2), "y": round(cy + dy * 0.5, 2), "scale": round(s1, 4), "rot": rot1, "ease": "linear"},
    ]


def _make_typography_layers(
    typography_specs: list[dict[str, Any]],
    z_band: str,
    W: int,
    H: int,
    total_ms: int,
    stepped_fps: float | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, tspec in enumerate(typography_specs):
        zb = str(tspec.get("z_band") or "over_subject").strip().lower()
        if zb != z_band:
            continue
        in_ms = int(tspec.get("in_ms", 0))
        out_ms = int(tspec.get("out_ms", total_ms))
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
                "visible": True,
            })
    return out


def _panel_rects_for_layout(layout_type: str, W: int, H: int, gutter: int = 12) -> tuple[list[list[int]], list[list[int]]]:
    """Return (panel_rects, gutter_lines) for multi-panel layouts."""
    if layout_type == "split_2h":
        mx = W // 2
        g2 = gutter // 2
        return [[0, 0, mx - g2, H], [mx + g2, 0, W, H]], [[mx, 0, mx, H]]
    if layout_type == "split_2v":
        my = H // 2
        g2 = gutter // 2
        return [[0, 0, W, my - g2], [0, my + g2, W, H]], [[0, my, W, my]]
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
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Compile a resolved shot spec into CelStudio layers + scene fx dict."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    idx = int(shot_spec.get("index", 0))
    tier = str(shot_spec.get("energy_tier") or "rising")
    layout = dict(shot_spec.get("layout") or {"type": "full"})
    ltype = str(layout.get("type") or "full").strip().lower()
    stepped_fps = shot_spec.get("stepped_fps")
    fg_mats = list(shot_spec.get("fg_materials") or [])
    bg_mats = list(shot_spec.get("bg_materials") or [])
    glob_mats = list(shot_spec.get("global_materials") or [])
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

    fx: dict[str, Any] = {}
    if shot_spec.get("film_grade"):
        fx["filmGrade"] = copy.deepcopy(shot_spec["film_grade"])
    if glob_mats:
        fx["globalMaterials"] = copy.deepcopy(glob_mats)
    if triggers:
        fx["beatTriggers"] = copy.deepcopy(triggers)
        fx["beatEventsMs"] = events_ms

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
            "visible": True,
        })
        layers.extend(_make_typography_layers(typography, "over_subject", W, H, total_ms, stepped_fps))
        layers.extend(_make_typography_layers(typography, "hud", W, H, total_ms, stepped_fps))
        return layers, fx

    if not abs_images:
        raise ValueError(f"Shot {idx} mangler gyldige billeder til layout '{ltype}'.")

    # Helper to copy or extract planes for primary image
    use_planes = bool(shot_spec.get("needs_subject_planes"))
    primary_planes: dict[str, Any] | None = None
    if use_planes:
        primary_planes = extract_subject_planes(
            abs_images[0],
            root=root,
            mode=str(layout.get("segment_mode", "person")),
            enable_depth=bool(shot_spec.get("enable_depth", False)),
        )

    def _add_under_typo():
        layers.extend(_make_typography_layers(typography, "under_subject", W, H, total_ms, stepped_fps))

    def _add_over_typo():
        layers.extend(_make_typography_layers(typography, "over_subject", W, H, total_ms, stepped_fps))
        layers.extend(_make_typography_layers(typography, "hud", W, H, total_ms, stepped_fps))

    # --- Case 2: Cutout World (Cardi B maximalist pop / surreal color worlds) ---
    if ltype == "cutout_world":
        if primary_planes is None:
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
        fg_file = _copy_upright_asset(primary_planes["fgCutoutPath"], assets_dir / "fg_cutout.png")
        fg_layer: dict[str, Any] = {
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
        rects, g_lines = _panel_rects_for_layout(ltype, W, H, gutter=gutter)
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
