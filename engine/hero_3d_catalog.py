"""CelStudio Procedural 3D Hero-Asset Catalog (hero_3d_catalog/1.0).

Exposes 5 parametric Blender 5.3+ templates rendered as transparent RGBA layers
using the existing 60-frame batching and proxy/master profiles:
- hero_3d_typography_lit
- audio_reactive_sculpture
- transition_3d_prism
- glass_refraction_card
- floating_emblem_badge

When Blender 5.3+ is absent (or allow_fallback=True with use_blender=False), an
explicitly labeled `software_3d_fallback` preview renderer produces transparent
RGBA frames so tests and CI never confuse fallback previews with real Cycles/EEVEE renders.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from engine.blender_bridge import SUPPORTED_TEMPLATES, find_blender_binary, render_blender_clip
from engine.direction import normalize_render_profile
from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope

HERO_3D_SCHEMA_VERSION = "hero_3d_catalog/1.0"
MAX_BATCH_FRAMES = 60

HERO_3D_CATALOG: dict[str, dict[str, Any]] = {
    "hero_3d_typography_lit": {
        "id": "hero_3d_typography_lit",
        "title": "3D Extruded Typography (Light-Matched)",
        "recommendedEngine": "BLENDER_EEVEE",
        "transparentRgba": True,
        "defaults": {"text": "HERO 3D", "color": "#F4EFE2", "extrude": 0.14, "metallic": 0.55, "roughness": 0.28},
        "description": "3D-ekstruderet typografi med live-action lysmatch (meanRgb, keyAzimuthDeg).",
    },
    "audio_reactive_sculpture": {
        "id": "audio_reactive_sculpture",
        "title": "Audio-Reactive 3D Sculpture",
        "recommendedEngine": "BLENDER_EEVEE",
        "transparentRgba": True,
        "defaults": {"count": 12, "radius": 1.25, "color": "#00D4FF"},
        "description": "Parametrisk ring af 3D-søjler/krystaller drevet af beat_map / envelopes.",
    },
    "transition_3d_prism": {
        "id": "transition_3d_prism",
        "title": "3D Prism Louver Transition",
        "recommendedEngine": "BLENDER_EEVEE",
        "transparentRgba": True,
        "defaults": {"slats": 6, "color": "#F2C14E"},
        "description": "Roterende 3D-lameller/prismer med alpha-reveal til klipskift.",
    },
    "glass_refraction_card": {
        "id": "glass_refraction_card",
        "title": "Glass Refraction Card",
        "recommendedEngine": "CYCLES",
        "transparentRgba": True,
        "defaults": {"text": "GLASS CARD", "tint": "#D8EEFF", "roughness": 0.14, "ior": 1.48},
        "description": "Transmissiv glasplade med kant-highlight og svævende tekst.",
    },
    "floating_emblem_badge": {
        "id": "floating_emblem_badge",
        "title": "Floating 3D Emblem Badge",
        "recommendedEngine": "BLENDER_EEVEE",
        "transparentRgba": True,
        "defaults": {"monogram": "CS", "color": "#DFB756"},
        "description": "Metallisk/keramisk 3D-emblem med ekstruderet monogram.",
    },
}


def _load_font(size: int = 24) -> ImageFont.ImageFont:
    for p in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size=max(10, int(size)))
            except Exception:
                pass
    return ImageFont.load_default()


def _hex_rgb(val: str, default: tuple[int, int, int] = (240, 224, 180)) -> tuple[int, int, int]:
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def _beat_pulse(beat_map: dict[str, Any] | None, t_sec: float) -> float:
    if not beat_map:
        return 0.0
    hits = beat_map.get("kick_hits_sec") or beat_map.get("beats_sec") or []
    best = 0.0
    for h in hits:
        dt = t_sec - float(h)
        if 0.0 <= dt <= 0.45:
            best = max(best, math.exp(-dt * 9.0))
    return best


def _render_fallback_frame(
    template_id: str,
    params: dict[str, Any],
    w: int,
    h: int,
    u: float,
    t_sec: float,
    beat_map: dict[str, Any] | None,
    lighting: dict[str, Any] | None,
) -> Image.Image:
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    cx, cy = w * 0.5, h * 0.5
    pulse = _beat_pulse(beat_map, t_sec)
    mean_rgb = (lighting or {}).get("meanRgb")
    tint = tuple(int(max(20, min(255, c))) for c in mean_rgb[:3]) if isinstance(mean_rgb, list) and len(mean_rgb) >= 3 else None

    def _mix_light(rgb: tuple[int, int, int]) -> tuple[int, int, int]:
        if tint is None:
            return rgb
        return (int(rgb[0] * 0.65 + tint[0] * 0.35), int(rgb[1] * 0.65 + tint[1] * 0.35), int(rgb[2] * 0.65 + tint[2] * 0.35))

    if template_id == "hero_3d_typography_lit":
        txt = str(params.get("text") or "HERO 3D")
        col = _mix_light(_hex_rgb(str(params.get("color", "#F4EFE2"))))
        sh = (max(0, col[0] - 95), max(0, col[1] - 95), max(0, col[2] - 95), 255)
        fsize = max(24, int(w * 0.14))
        font = _load_font(fsize)
        bb = dr.textbbox((0, 0), txt, font=font)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        dx = math.sin(u * math.tau) * (w * 0.03)
        for depth in range(8, 0, -1):
            dr.text((cx - tw * 0.5 + depth * 1.6 + dx, cy - th * 0.5 + depth * 1.6), txt, fill=sh, font=font)
        dr.text((cx - tw * 0.5 + dx, cy - th * 0.5), txt, fill=(*col, 255), font=font)

    elif template_id == "audio_reactive_sculpture":
        col = _mix_light(_hex_rgb(str(params.get("color", "#00D4FF"))))
        cnt = max(4, min(24, int(params.get("count", 12))))
        base_r = min(w, h) * (0.24 + 0.04 * pulse)
        for i in range(cnt):
            ang = (i / float(cnt)) * math.tau + u * math.tau * 0.25
            bar_h = min(w, h) * (0.08 + 0.07 * (0.5 + 0.5 * math.sin(u * math.tau * 2 + i * 0.6)) + 0.08 * pulse)
            px = cx + math.cos(ang) * base_r
            py = cy + math.sin(ang) * base_r
            bw = max(6, int(w * 0.025))
            dr.rounded_rectangle((px - bw, py - bar_h * 0.5, px + bw, py + bar_h * 0.5), radius=bw // 2, fill=(*col, 245))

    elif template_id == "transition_3d_prism":
        col = _mix_light(_hex_rgb(str(params.get("color", "#F2C14E"))))
        n_slats = max(3, min(12, int(params.get("slats", 6))))
        slot_w = w / float(n_slats)
        for i in range(n_slats):
            phase = max(0.0, min(1.0, u * 1.45 - i * 0.08))
            sw = max(2.0, slot_w * math.sin(phase * math.pi))
            x0 = i * slot_w + (slot_w - sw) * 0.5
            dr.rectangle((x0, 0, x0 + sw, h), fill=(*col, 240))

    elif template_id == "glass_refraction_card":
        tint_c = _mix_light(_hex_rgb(str(params.get("tint", "#D8EEFF"))))
        cw, ch = w * 0.68, h * 0.28
        x0, y0 = cx - cw * 0.5, cy - ch * 0.5
        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.rounded_rectangle((x0, y0, x0 + cw, y0 + ch), radius=24, fill=(*tint_c, 128), outline=(255, 255, 255, 230), width=4)
        im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(radius=1.0)))
        txt = str(params.get("text") or "GLASS CARD")
        font = _load_font(max(18, int(w * 0.075)))
        bb = dr.textbbox((0, 0), txt, font=font)
        dr.text((cx - (bb[2] - bb[0]) * 0.5, cy - (bb[3] - bb[1]) * 0.5), txt, fill=(255, 255, 255, 250), font=font)

    else:  # floating_emblem_badge
        col = _mix_light(_hex_rgb(str(params.get("color", "#DFB756"))))
        rad_y = min(w, h) * 0.20
        rad_x = max(12.0, rad_y * (0.28 + 0.72 * abs(math.cos(u * math.tau))))
        dr.ellipse((cx - rad_x, cy - rad_y, cx + rad_x, cy + rad_y), fill=(*col, 250), outline=(255, 248, 224, 255), width=5)
        mono = str(params.get("monogram") or "CS")[:4]
        font = _load_font(max(18, int(rad_y * 0.72)))
        bb = dr.textbbox((0, 0), mono, font=font)
        dr.text((cx - (bb[2] - bb[0]) * 0.5, cy - (bb[3] - bb[1]) * 0.5), mono, fill=(28, 24, 20, 255), font=font)

    return im


def _checkerboard(wh: tuple[int, int], cell: int = 16) -> Image.Image:
    w, h = wh
    yy, xx = np.mgrid[0:h, 0:w]
    pat = (((xx // cell) + (yy // cell)) % 2).astype(np.uint8)
    arr = np.where(pat[:, :, None] == 0, np.array([218, 220, 226], dtype=np.uint8), np.array([182, 186, 196], dtype=np.uint8))
    return Image.fromarray(arr, mode="RGB")


def render_hero_3d_asset(
    template_id: str,
    params: dict[str, Any] | None = None,
    *,
    width: int = 1080,
    height: int = 1920,
    fps: int = 24,
    duration_sec: float = 2.0,
    beat_map: dict[str, Any] | None = None,
    lighting: dict[str, Any] | None = None,
    render_profile: str = "proxy",
    transparent_rgba: bool = True,
    max_batch_frames: int = MAX_BATCH_FRAMES,
    use_blender: bool | None = None,
    allow_fallback: bool = True,
    out_path: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Render a procedural 3D hero asset as transparent RGBA frames + checkerboard preview sheet."""
    tid = str(template_id or "").strip()
    if tid not in HERO_3D_CATALOG:
        raise StudioToolError("INVALID_ARGUMENTS", f"Ukendt 3D hero template '{tid}'. Tilgængelige: {', '.join(HERO_3D_CATALOG)}")
    if tid not in SUPPORTED_TEMPLATES:
        raise StudioToolError("INVALID_ARGUMENTS", f"Template '{tid}' mangler i blender_bridge.SUPPORTED_TEMPLATES.")

    spec = HERO_3D_CATALOG[tid]
    merged_params = dict(spec["defaults"])
    if params:
        merged_params.update(params)
    if lighting:
        merged_params["lighting"] = dict(lighting)

    profile = normalize_render_profile(render_profile)
    eff_fps = min(15, max(8, int(fps))) if profile == "proxy" else max(12, min(30, int(fps)))
    if profile == "proxy" and max(width, height) > 960:
        r = 960.0 / float(max(width, height))
        eff_w = max(64, int(round(width * r)) // 2 * 2)
        eff_h = max(64, int(round(height * r)) // 2 * 2)
    else:
        eff_w = max(64, int(width) // 2 * 2)
        eff_h = max(64, int(height) // 2 * 2)

    dur = max(0.3, min(15.0, float(duration_sec)))
    n_frames = max(3, int(round(dur * eff_fps)))
    batch_sz = max(1, min(MAX_BATCH_FRAMES, int(max_batch_frames or MAX_BATCH_FRAMES)))
    n_batches = max(1, int(math.ceil(n_frames / float(batch_sz))))
    sample_idx = sorted({0, n_frames // 2, n_frames - 1})

    blender_bin = find_blender_binary()
    want_blender = bool(blender_bin) if use_blender is None else bool(use_blender)
    backend_used = "software_3d_fallback"
    is_fallback = True
    sample_imgs: dict[int, Image.Image] = {}
    out_paths: list[str] = []
    out_video_path: str | None = None

    if want_blender and blender_bin:
        res = render_blender_clip(
            tid,
            params=merged_params,
            width=eff_w,
            height=eff_h,
            fps=eff_fps,
            duration_sec=dur,
            transparent_rgba=bool(transparent_rgba),
            beat_map=beat_map,
            max_batch_frames=batch_sz,
            render_profile=profile,
            render_engine=spec["recommendedEngine"],
            out_path=str(out_path) if out_path else None,
            encode_video=bool(out_path),
            keep_rgba_frames=True,
        )
        backend_used = f"blender_{spec['recommendedEngine'].lower()}"
        is_fallback = False
        f_dir = Path(res["framesDir"]) if res.get("framesDir") else None
        f_paths = sorted(f_dir.glob("frame_*.png")) if (f_dir and f_dir.is_dir()) else [Path(p) for p in (res.get("framePaths") or [])]
        for idx in sample_idx:
            if f_paths:
                with Image.open(f_paths[min(idx, len(f_paths) - 1)]) as im:
                    sample_imgs[idx] = im.convert("RGBA").copy()
        out_paths = [str(p) for p in f_paths]
        out_video_path = res.get("videoPath") or (str(out_path) if out_path and Path(out_path).is_file() else None)
    elif not allow_fallback:
        raise StudioToolError("INVALID_ARGUMENTS", "Blender 5.3+ er ikke valgt/tilgængelig og allow_fallback=False.")
    else:
        import subprocess
        import tempfile

        save_dir = Path(out_dir).expanduser().resolve() if out_dir else None
        if save_dir:
            save_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="hero3d_sw_") as sw_td:
            enc_dir = save_dir if save_dir else (Path(sw_td) if out_path else None)
            for i in range(n_frames):
                u = i / max(1, n_frames - 1)
                t_sec = i / float(eff_fps)
                fr = _render_fallback_frame(tid, merged_params, eff_w, eff_h, u, t_sec, beat_map, lighting)
                if enc_dir:
                    fp = enc_dir / f"frame_{i + 1:04d}.png"
                    fr.save(fp, optimize=True)
                    if save_dir:
                        out_paths.append(str(fp))
                if i in sample_idx:
                    sample_imgs[i] = fr
            if out_path and enc_dir:
                op = Path(out_path).expanduser().resolve()
                op.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-framerate", str(eff_fps),
                        "-i", str(enc_dir / "frame_%04d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "20",
                        str(op),
                    ],
                    check=True,
                )
                out_video_path = str(op)
        n_batches = 1

    # Compute alpha coverage stats across sampled frames
    covs: list[float] = []
    for im in sample_imgs.values():
        a = np.asarray(im.getchannel("A"), dtype=np.uint8)
        covs.append(float((a > 12).mean()))

    cell_w = 340
    cell_h = max(180, int(round(cell_w * (eff_h / max(1.0, float(eff_w))))))
    sheet = Image.new("RGB", (cell_w * len(sample_idx), cell_h + 46), (22, 24, 30))
    dr = ImageDraw.Draw(sheet)
    font = _load_font(13)
    for col, idx in enumerate(sample_idx):
        bg = _checkerboard((cell_w - 8, cell_h - 8)).convert("RGBA")
        fr = sample_imgs.get(idx)
        if fr is not None:
            bg.alpha_composite(fr.resize((cell_w - 8, cell_h - 8), Image.Resampling.BILINEAR))
        sheet.paste(bg.convert("RGB"), (col * cell_w + 4, 40))
        dr.text((col * cell_w + 10, 12), f"{tid} · f={idx} ({'fallback' if is_fallback else 'blender'})", fill=(238, 240, 246), font=font)

    return (
        {
            "schemaVersion": HERO_3D_SCHEMA_VERSION,
            "templateId": tid,
            "backend": backend_used,
            "isFallback": is_fallback,
            "blenderAvailable": bool(blender_bin),
            "renderProfile": profile,
            "transparentRgba": bool(transparent_rgba),
            "width": eff_w,
            "height": eff_h,
            "fps": eff_fps,
            "frameCount": n_frames,
            "batches": n_batches,
            "maxBatchFrames": batch_sz,
            "maxAlphaCoverage": round(max(covs) if covs else 0.0, 4),
            "framePaths": out_paths,
            "outPath": out_video_path,
        },
        sheet,
    )


def mcp_hero_3d_asset(args: dict[str, Any], root: str | Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    action = str(args.get("action") or "catalog").strip().lower()
    try:
        if action == "catalog":
            return ok_envelope({
                "schemaVersion": HERO_3D_SCHEMA_VERSION,
                "blenderAvailable": bool(find_blender_binary()),
                "templates": list(HERO_3D_CATALOG.values()),
            }), None
        if action in ("preview", "render"):
            tid = str(args.get("templateId") or "").strip()
            if not tid:
                raise StudioToolError("INVALID_ARGUMENTS", "templateId er påkrævet.")
            data, sheet = render_hero_3d_asset(
                tid,
                params=args.get("params"),
                width=int(args.get("width", 540)),
                height=int(args.get("height", 960)),
                fps=int(args.get("fps", 24)),
                duration_sec=float(args.get("durationSec", 2.0)),
                beat_map=args.get("beatMap"),
                lighting=args.get("lighting"),
                render_profile=str(args.get("renderProfile") or "proxy"),
                transparent_rgba=bool(args.get("transparentRgba", True)),
                max_batch_frames=int(args.get("maxBatchFrames", MAX_BATCH_FRAMES)),
                use_blender=args.get("useBlender"),
                allow_fallback=bool(args.get("allowFallback", True)),
                out_path=args.get("outPath") if action == "render" else None,
                out_dir=args.get("outDir") if action == "render" else None,
            )
            return ok_envelope(data), sheet
        raise StudioToolError("INVALID_ARGUMENTS", f"Ukendt action '{action}'.")
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
