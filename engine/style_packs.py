"""Stilpakker (style_pack/1.0): Fælles motion_pack/2.0-renderer, 3-frame motion-kontaktark & Lookbook A/B."""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.motion_pack import _load_font, render_motion_pack_sequence
from engine.studio_fabric import (
    MOTION_PACK_SCHEMA_VERSION,
    STYLE_PACK_SCHEMA_VERSION,
    get_style_pack,
    list_style_packs,
    validate_style_pack,
)


def _hex_rgb(val: str, default: tuple[int, int, int] = (24, 26, 32)) -> tuple[int, int, int]:
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def build_style_pack_motion_spec(
    pack: dict[str, Any],
    *,
    title: str,
    subtitle: str = "",
    duration_ms: float = 2000.0,
) -> dict[str, Any]:
    """Compile a style_pack/1.0 into a motion_pack/2.0 composition using the pack's real font, layout, and motion."""
    norm = validate_style_pack(pack)
    pal = norm["palette"]
    typo = norm.get("typography") or {}
    font_family = str(typo.get("fontFamily") or "helvetica_bold")
    layout = str(norm.get("layout") or "editorial_arch").strip().lower()
    motion_style = str(norm.get("motionStyle") or "slow_fade_rise").strip().lower()
    title_size = int(typo.get("titleSize") or 56)
    sub_size = int(typo.get("subtitleSize") or 26)
    fg = str(pal.get("fg") or "#FFFFFF")
    accent = str(pal.get("accent") or "#E6B84C")
    secondary = str(pal.get("secondary") or accent)
    scrim = str(pal.get("scrim") or pal.get("bg") or "#141820")

    layers: list[dict[str, Any]] = []
    if layout == "kinetic_diagonal":
        layers.extend([
            {
                "id": "style_shader",
                "type": "shader_glsl",
                "inMs": 0,
                "opacity": 0.9,
                "props": {"mode": "neon_rings", "colorA": accent, "colorB": secondary, "intensity": 0.85},
                "bindings": {"energy": "bass"},
            },
            {
                "id": "style_particles",
                "type": "particles",
                "inMs": 0,
                "opacity": 0.95,
                "props": {"count": 26, "color": secondary, "seed": 17},
                "bindings": {"burst": "snare"},
            },
            {
                "id": "style_shape",
                "type": "svg_path",
                "inMs": 0,
                "opacity": 0.55,
                "props": {"color": accent, "strokeWidth": 6, "shape": "diagonal_slash"},
                "bindings": {"progress": "time"},
            },
            {
                "id": "style_title",
                "type": "kinetic_type",
                "inMs": 0,
                "opacity": 1.0,
                "props": {
                    "text": str(title)[:28],
                    "color": fg,
                    "fontFamily": font_family,
                    "fontSize": title_size + 6,
                    "xNorm": 0.50,
                    "yNorm": 0.36,
                    "align": "center",
                    "motionStyle": motion_style,
                },
                "bindings": {"scale": "bass"},
            },
        ])
        if subtitle:
            layers.append({
                "id": "style_subtitle",
                "type": "kinetic_type",
                "inMs": 120,
                "opacity": 0.95,
                "props": {
                    "text": str(subtitle)[:42],
                    "color": secondary,
                    "fontFamily": font_family,
                    "fontSize": sub_size + 6,
                    "xNorm": 0.50,
                    "yNorm": 0.68,
                    "align": "center",
                    "bgColor": scrim,
                    "bgAlpha": 0.72,
                    "motionStyle": motion_style,
                },
                "bindings": {"scale": "vocal"},
            })
    elif layout == "chapter_lower_third":
        layers.extend([
            {
                "id": "style_shape",
                "type": "svg_path",
                "inMs": 0,
                "opacity": 1.0,
                "props": {"color": accent, "strokeWidth": 12, "shape": "chapter_bar"},
                "bindings": {"progress": "time"},
            },
            {
                "id": "style_title",
                "type": "kinetic_type",
                "inMs": 0,
                "opacity": 1.0,
                "props": {
                    "text": str(title)[:28],
                    "color": fg,
                    "fontFamily": font_family,
                    "fontSize": title_size,
                    "xNorm": 0.09,
                    "yNorm": 0.79,
                    "align": "left",
                    "bgColor": scrim,
                    "bgAlpha": 0.85,
                    "motionStyle": motion_style,
                },
                "bindings": {"scale": "vocal"},
            },
        ])
        if subtitle:
            layers.append({
                "id": "style_subtitle",
                "type": "kinetic_type",
                "inMs": 120,
                "opacity": 0.95,
                "props": {
                    "text": str(subtitle)[:42],
                    "color": accent,
                    "fontFamily": font_family,
                    "fontSize": sub_size + 4,
                    "xNorm": 0.09,
                    "yNorm": 0.88,
                    "align": "left",
                    "motionStyle": motion_style,
                },
                "bindings": {"scale": "vocal"},
            })
    else:
        # editorial_arch (wedding_editorial default)
        layers.extend([
            {
                "id": "style_shader",
                "type": "shader_glsl",
                "inMs": 0,
                "opacity": 0.75,
                "props": {"mode": "warm_glow", "colorA": accent, "colorB": scrim, "intensity": 0.42},
                "bindings": {"energy": "vocal"},
            },
            {
                "id": "style_shape",
                "type": "svg_path",
                "inMs": 0,
                "opacity": 0.95,
                "props": {"color": fg, "strokeWidth": 8, "shape": "arch"},
                "bindings": {"progress": "time"},
            },
            {
                "id": "style_title",
                "type": "kinetic_type",
                "inMs": 0,
                "opacity": 1.0,
                "props": {
                    "text": str(title)[:28],
                    "color": fg,
                    "fontFamily": font_family,
                    "fontSize": title_size,
                    "xNorm": 0.50,
                    "yNorm": 0.45,
                    "align": "center",
                    "motionStyle": motion_style,
                },
                "bindings": {"scale": "vocal"},
            },
        ])
        if subtitle:
            layers.append({
                "id": "style_subtitle",
                "type": "kinetic_type",
                "inMs": 160,
                "opacity": 0.92,
                "props": {
                    "text": str(subtitle)[:42],
                    "color": accent,
                    "fontFamily": font_family,
                    "fontSize": sub_size + 4,
                    "xNorm": 0.50,
                    "yNorm": 0.55,
                    "align": "center",
                    "motionStyle": motion_style,
                },
                "bindings": {"scale": "vocal"},
            })

    return {
        "schemaVersion": MOTION_PACK_SCHEMA_VERSION,
        "id": f"style_{norm['id']}",
        "name": f"StylePack {norm['name']}",
        "aspect": "9:16",
        "defaultDurationMs": float(duration_ms),
        "layers": layers,
    }


def _composite_style_backdrop(
    overlay_rgba: Image.Image,
    pack: dict[str, Any],
    size: tuple[int, int],
    plate_image: Image.Image | None = None,
) -> Image.Image:
    w, h = size
    bg_rgb = _hex_rgb(pack["palette"]["bg"])
    if plate_image is not None:
        base = plate_image.convert("RGB").resize((w, h), Image.Resampling.BILINEAR)
        tint = Image.new("RGB", (w, h), bg_rgb)
        bg = Image.blend(base, tint, alpha=0.35).convert("RGBA")
    else:
        bg = Image.new("RGBA", (w, h), (*bg_rgb, 255))
    ov = overlay_rgba.convert("RGBA")
    if ov.size != (w, h):
        ov = ov.resize((w, h), Image.Resampling.BILINEAR)
    bg.alpha_composite(ov)
    return bg.convert("RGB")


def render_style_pack_contact_sheet(
    pack_id: str,
    *,
    title: str,
    subtitle: str = "",
    plate_image: Image.Image | str | Path | None = None,
    out_png: str | Path | None = None,
    prefer_chrome: bool = True,
) -> tuple[dict[str, Any], Image.Image]:
    """Render a deterministic 3-frame motion contact sheet (intro / hold / exit) using the shared motion_pack renderer."""
    pack = validate_style_pack(get_style_pack(pack_id))
    plate: Image.Image | None = None
    if isinstance(plate_image, Image.Image):
        plate = plate_image
    elif plate_image:
        p = Path(plate_image)
        if not p.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"platePath findes ikke: {p}")
        plate = Image.open(p)

    mp_spec = build_style_pack_motion_spec(pack, title=title, subtitle=subtitle, duration_ms=2000.0)
    phases = ("intro", "hold", "exit")
    frame_indices = [2, 24, 44]
    seq = render_motion_pack_sequence(
        mp_spec,
        width=360,
        height=640,
        fps=24,
        duration_ms=2000.0,
        frame_indices=frame_indices,
        prefer_chrome=prefer_chrome,
    )

    cell_w, cell_h = 300, 533
    pad = 12
    header_h = 44
    footer_h = 26
    canvas = Image.new("RGB", (3 * cell_w + 4 * pad, header_h + cell_h + footer_h + 2 * pad), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    hdr_font = _load_font(15, font_family=pack["typography"]["fontFamily"])
    lbl_font = _load_font(12, font_family="menlo")
    draw.text(
        (pad, 12),
        f"StylePack: {pack['name']} ({pack['id']}) · {seq['backend']} · font={pack['typography']['fontFamily']}",
        fill=(242, 236, 224),
        font=hdr_font,
    )

    for i, (ph, fi) in enumerate(zip(phases, frame_indices)):
        fr = _composite_style_backdrop(seq["frames"][fi], pack, (cell_w, cell_h), plate_image=plate)
        x0 = pad + i * (cell_w + pad)
        y0 = header_h + pad
        canvas.paste(fr, (x0, y0))
        draw.text((x0 + 4, y0 + cell_h + 6), f"{ph.upper()} (f={fi}) · {pack.get('layout', '')} · {pack.get('motionStyle', '')}"[:44], fill=(200, 205, 215), font=lbl_font)

    out_path_str: str | None = None
    if out_png:
        op = Path(out_png).resolve()
        op.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(op)
        out_path_str = str(op)

    return {
        "schema_version": STYLE_PACK_SCHEMA_VERSION,
        "renderer": MOTION_PACK_SCHEMA_VERSION,
        "backend": seq["backend"],
        "fallbackReason": seq.get("fallbackReason"),
        "pack": pack,
        "phases": list(phases),
        "frameIndices": frame_indices,
        "motionSpec": mp_spec,
        "out_png": out_path_str,
    }, canvas


def render_lookbook_ab(
    pack_a: str,
    pack_b: str,
    *,
    title: str,
    subtitle: str = "",
    plate_image: Image.Image | str | Path | None = None,
    out_png: str | Path | None = None,
    prefer_chrome: bool = True,
) -> tuple[dict[str, Any], Image.Image]:
    """1-call side-by-side Lookbook A/B comparison PNG rendered via the shared motion_pack renderer."""
    pa = validate_style_pack(get_style_pack(pack_a))
    pb = validate_style_pack(get_style_pack(pack_b))
    plate: Image.Image | None = None
    if isinstance(plate_image, Image.Image):
        plate = plate_image
    elif plate_image:
        p = Path(plate_image)
        if not p.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"platePath findes ikke: {p}")
        plate = Image.open(p)

    spec_a = build_style_pack_motion_spec(pa, title=title, subtitle=subtitle, duration_ms=2000.0)
    spec_b = build_style_pack_motion_spec(pb, title=title, subtitle=subtitle, duration_ms=2000.0)
    seq_a = render_motion_pack_sequence(spec_a, width=360, height=640, fps=24, duration_ms=2000.0, frame_indices=[24], prefer_chrome=prefer_chrome)
    seq_b = render_motion_pack_sequence(spec_b, width=360, height=640, fps=24, duration_ms=2000.0, frame_indices=[24], prefer_chrome=prefer_chrome)

    cell_w, cell_h = 340, 604
    pad = 14
    header_h = 44
    canvas = Image.new("RGB", (2 * cell_w + 3 * pad, header_h + cell_h + 2 * pad), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (pad, 12),
        f"Lookbook A/B: [A] {pa['id']} ({pa['typography']['fontFamily']})  vs  [B] {pb['id']} ({pb['typography']['fontFamily']})",
        fill=(242, 236, 224),
        font=_load_font(14, font_family="helvetica_bold"),
    )

    fa = _composite_style_backdrop(seq_a["frames"][24], pa, (cell_w, cell_h), plate_image=plate)
    fb = _composite_style_backdrop(seq_b["frames"][24], pb, (cell_w, cell_h), plate_image=plate)
    canvas.paste(fa, (pad, header_h + pad))
    canvas.paste(fb, (cell_w + 2 * pad, header_h + pad))

    out_path_str: str | None = None
    if out_png:
        op = Path(out_png).resolve()
        op.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(op)
        out_path_str = str(op)

    return {
        "schema_version": STYLE_PACK_SCHEMA_VERSION,
        "renderer": MOTION_PACK_SCHEMA_VERSION,
        "backend_a": seq_a["backend"],
        "backend_b": seq_b["backend"],
        "pack_a": pa,
        "pack_b": pb,
        "delta_lufs": round(float(math.fabs((pa.get("grade") or {}).get("targetLufs", -16.0) - (pb.get("grade") or {}).get("targetLufs", -16.0))), 2),
        "out_png": out_path_str,
    }, canvas


def mcp_style_pack(args: dict[str, Any], *, root: Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    """Unified MCP dispatcher for `style_pack`."""
    action = str(args.get("action") or "list").strip().lower()
    prefer_chrome = bool(args.get("preferChrome", True))
    try:
        if action == "list":
            return ok_envelope({"schema_version": STYLE_PACK_SCHEMA_VERSION, "packs": list_style_packs()}), None
        if action == "get":
            return ok_envelope({"schema_version": STYLE_PACK_SCHEMA_VERSION, "pack": get_style_pack(str(args.get("packId") or "wedding_editorial"))}), None
        if action == "preview_sheet":
            meta, im = render_style_pack_contact_sheet(
                str(args.get("packId") or "wedding_editorial"),
                title=str(args.get("title") or "Editorial Title"),
                subtitle=str(args.get("subtitle") or "StylePack Preview"),
                plate_image=args.get("platePath"),
                out_png=args.get("outPng"),
                prefer_chrome=prefer_chrome,
            )
            return ok_envelope({"action": "preview_sheet", **meta}), im
        if action == "lookbook_ab":
            meta, im = render_lookbook_ab(
                str(args.get("packA") or "wedding_editorial"),
                str(args.get("packB") or "music_kinetic"),
                title=str(args.get("title") or "Lookbook Compare"),
                subtitle=str(args.get("subtitle") or "A/B Style Test"),
                plate_image=args.get("platePath"),
                out_png=args.get("outPng"),
                prefer_chrome=prefer_chrome,
            )
            return ok_envelope({"action": "lookbook_ab", **meta}), im
        if action == "apply":
            pack = validate_style_pack(get_style_pack(str(args.get("packId") or "wedding_editorial")))
            defaults = {
                "style_pack": pack["id"],
                "look_lut": (pack.get("grade") or {}).get("lut"),
                "film_grain": (pack.get("grade") or {}).get("filmGrain"),
                "target_lufs": (pack.get("grade") or {}).get("targetLufs"),
                "overlay_template": pack.get("overlayTemplate"),
                "motion_pack_preset": pack.get("motionPackPreset"),
                "optical_title_defaults": pack.get("opticalTitleDefaults"),
                "typography": pack.get("typography"),
                "layout": pack.get("layout"),
                "motion_style": pack.get("motionStyle"),
            }
            payload: dict[str, Any] = {"action": "apply", "pack": pack, "appliedDefaults": defaults, "persisted": False}
            if isinstance(args.get("targetSpec"), dict):
                patched = copy.deepcopy(args["targetSpec"])
                patched.update({k: v for k, v in defaults.items() if v is not None})
                payload["appliedSpec"] = patched
            return ok_envelope(payload), None
        return err_envelope("INVALID_ARGUMENTS", f"Ukendt style_pack action: {action}"), None
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
