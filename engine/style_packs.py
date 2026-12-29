"""Stilpakker (style_pack/1.0): 3-frame motion-kontaktark & 1-kalds Lookbook A/B."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.studio_fabric import (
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


def _load_font(size: int = 24) -> ImageFont.ImageFont:
    for p in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size=max(10, int(size)))
            except Exception:
                pass
    return ImageFont.load_default()


def _render_style_frame(
    pack: dict[str, Any],
    *,
    title: str,
    subtitle: str = "",
    phase: str = "hold",
    size: tuple[int, int] = (320, 400),
    plate_image: Image.Image | None = None,
) -> Image.Image:
    w, h = size
    pal = pack["palette"]
    bg_rgb = _hex_rgb(pal["bg"])
    fg_rgb = _hex_rgb(pal["fg"])
    acc_rgb = _hex_rgb(pal.get("accent") or "#E6B84C")

    if plate_image is not None:
        base = plate_image.convert("RGB").resize((w, h), Image.Resampling.BILINEAR)
        tint = Image.new("RGB", (w, h), bg_rgb)
        im = Image.blend(base, tint, alpha=0.45)
    else:
        im = Image.new("RGB", (w, h), bg_rgb)

    draw = ImageDraw.Draw(im)
    t_map = {"intro": 0.25, "hold": 1.0, "exit": 0.55}
    alpha = t_map.get(phase, 1.0)
    y_shift = {"intro": 24, "hold": 0, "exit": -18}.get(phase, 0)

    # Frame accent border / motion stroke
    stroke_w = max(2, int(4 * alpha))
    pad = 22
    edge_x = int(pad + (w - 2 * pad) * alpha)
    draw.line([(pad, pad), (edge_x, pad)], fill=acc_rgb, width=stroke_w)
    draw.line([(pad, h - pad), (edge_x, h - pad)], fill=acc_rgb, width=stroke_w)

    # Pill tag
    f_tag = _load_font(12)
    f_title = _load_font(28 if len(title) <= 18 else 22)
    f_sub = _load_font(14)

    draw.text((pad, pad + 10), f"{pack['id']} · {phase.upper()}", fill=acc_rgb, font=f_tag)

    # Centered title & subtitle with subtle phase opacity simulation
    def _mix(c1: tuple[int, int, int], c2: tuple[int, int, int], a: float) -> tuple[int, int, int]:
        return tuple(int(c2[i] * (1.0 - a) + c1[i] * a) for i in range(3))  # type: ignore[return-value]

    txt_col = _mix(fg_rgb, bg_rgb, alpha)
    sub_col = _mix(acc_rgb, bg_rgb, alpha)

    cy = h // 2 + y_shift - 20
    draw.text((pad, cy), str(title)[:26], fill=txt_col, font=f_title)
    if subtitle:
        draw.text((pad, cy + 40), str(subtitle)[:42], fill=sub_col, font=f_sub)

    # Footer optical info
    typo = pack.get("typography") or {}
    grade = pack.get("grade") or {}
    foot = f"{typo.get('fontFamily', 'sans')} · grain={grade.get('filmGrain', 0)} · {grade.get('targetLufs', -16)} LUFS"
    draw.text((pad, h - pad - 20), foot[:46], fill=_mix(fg_rgb, bg_rgb, 0.72), font=f_tag)
    return im


def render_style_pack_contact_sheet(
    pack_id: str,
    *,
    title: str,
    subtitle: str = "",
    plate_image: Image.Image | str | Path | None = None,
    out_png: str | Path | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Render a deterministic 3-frame motion contact sheet (intro / hold / exit) for a style pack."""
    pack = validate_style_pack(get_style_pack(pack_id))
    plate: Image.Image | None = None
    if isinstance(plate_image, Image.Image):
        plate = plate_image
    elif plate_image:
        p = Path(plate_image)
        if not p.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"platePath findes ikke: {p}")
        plate = Image.open(p)

    phases = ("intro", "hold", "exit")
    cell_w, cell_h = 300, 380
    pad = 12
    header_h = 38
    canvas = Image.new("RGB", (3 * cell_w + 4 * pad, header_h + cell_h + 2 * pad), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    draw.text((pad, 10), f"StylePack: {pack['name']} ({pack['id']}) · 3-Frame Motion Sheet", fill=(242, 236, 224), font=_load_font(16))

    for i, ph in enumerate(phases):
        fr = _render_style_frame(pack, title=title, subtitle=subtitle, phase=ph, size=(cell_w, cell_h), plate_image=plate)
        canvas.paste(fr, (pad + i * (cell_w + pad), header_h + pad))

    out_path_str: str | None = None
    if out_png:
        op = Path(out_png).resolve()
        op.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(op)
        out_path_str = str(op)

    return {
        "schema_version": STYLE_PACK_SCHEMA_VERSION,
        "pack": pack,
        "phases": list(phases),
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
) -> tuple[dict[str, Any], Image.Image]:
    """1-call side-by-side Lookbook A/B comparison PNG across two style packs."""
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

    cell_w, cell_h = 340, 420
    pad = 14
    header_h = 42
    canvas = Image.new("RGB", (2 * cell_w + 3 * pad, header_h + cell_h + 2 * pad), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    draw.text((pad, 11), f"Lookbook A/B: [A] {pa['id']}  vs  [B] {pb['id']}", fill=(242, 236, 224), font=_load_font(16))

    fa = _render_style_frame(pa, title=title, subtitle=subtitle, phase="hold", size=(cell_w, cell_h), plate_image=plate)
    fb = _render_style_frame(pb, title=title, subtitle=subtitle, phase="hold", size=(cell_w, cell_h), plate_image=plate)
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
        "pack_a": pa,
        "pack_b": pb,
        "delta_lufs": round(float(math.fabs((pa.get("grade") or {}).get("targetLufs", -16.0) - (pb.get("grade") or {}).get("targetLufs", -16.0))), 2),
        "out_png": out_path_str,
    }, canvas


def mcp_style_pack(args: dict[str, Any], *, root: Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    """Unified MCP dispatcher for `style_pack`."""
    action = str(args.get("action") or "list").strip().lower()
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
            )
            return ok_envelope({"action": "lookbook_ab", **meta}), im
        if action == "apply":
            import copy as _copy

            pack = validate_style_pack(get_style_pack(str(args.get("packId") or "wedding_editorial")))
            defaults = {
                "look_lut": (pack.get("grade") or {}).get("lut"),
                "film_grain": (pack.get("grade") or {}).get("filmGrain"),
                "target_lufs": (pack.get("grade") or {}).get("targetLufs"),
                "overlay_template": pack.get("overlayTemplate"),
                "motion_pack_preset": pack.get("motionPackPreset"),
                "optical_title_defaults": pack.get("opticalTitleDefaults"),
            }
            payload: dict[str, Any] = {"action": "apply", "pack": pack, "appliedDefaults": defaults}
            if isinstance(args.get("targetSpec"), dict):
                patched = _copy.deepcopy(args["targetSpec"])
                patched.update({k: v for k, v in defaults.items() if v is not None})
                payload["appliedSpec"] = patched
            return ok_envelope(payload), None
        return err_envelope("INVALID_ARGUMENTS", f"Ukendt style_pack action: {action}"), None
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
