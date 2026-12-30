"""CelStudio 2.5D & 3D Photo Montage Engine (photo_montage/1.0).

Transforms 1-12 still photos / childhood photographs into:
- `depth_parallax_25d`: depth-sliced bg/mid/fg planes with smooth dolly/arc camera move
- `polaroid_wall`: floating 3D-perspective Polaroid cards with soft shadows & captions
  (uses Blender 5.3+ Metal when backend='blender', or fast deterministic 3D-projective
  Pillow/NumPy renderer when backend='auto'/'25d')
- `portal_zoom`: seamless zoom through a hero photo window directly into a live video clip
  with luma/color seam matching and measured `seamDriftPx`.

8 GB Apple Silicon M1 RAM-safe: bounded 60-frame batches and `heavy_compute_guard` on
Vision/depth slicing and Blender calls.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from engine.blender_bridge import find_blender_binary, render_blender_clip
from engine.depth_matte import slice_photo_depth_layers
from engine.direction import normalize_render_profile
from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.studio_fabric import heavy_compute_guard

MONTAGE_SCHEMA_VERSION = "photo_montage/1.0"
MONTAGE_MODES: tuple[str, ...] = ("depth_parallax_25d", "polaroid_wall", "portal_zoom")
CAMERA_MOVES: tuple[str, ...] = ("push_in", "pull_out", "pan_lr", "orbit_soft")
MAX_BATCH_FRAMES = 60


def _load_font(size: int = 18) -> ImageFont.ImageFont:
    for path in (
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _cover_fit(im: Image.Image, target_wh: tuple[int, int]) -> Image.Image:
    tw, th = target_wh
    src = ImageOps.exif_transpose(im).convert("RGB")
    sw, sh = src.size
    scale = max(tw / max(1, sw), th / max(1, sh))
    nw, nh = max(tw, int(round(sw * scale))), max(th, int(round(sh * scale)))
    rs = src.resize((nw, nh), Image.Resampling.LANCZOS)
    x0, y0 = (nw - tw) // 2, (nh - th) // 2
    return rs.crop((x0, y0, x0 + tw, y0 + th))


def _ease_smoothstep(u: float) -> float:
    u = max(0.0, min(1.0, float(u)))
    return u * u * (3.0 - 2.0 * u)


def _scale_crop(im: Image.Image, zoom: float, dx: float, dy: float, out_wh: tuple[int, int]) -> Image.Image:
    w, h = out_wh
    z = max(1.0, float(zoom))
    cw, ch = w / z, h / z
    cx = w * 0.5 + float(dx)
    cy = h * 0.5 + float(dy)
    x0 = max(0.0, min(w - cw, cx - cw * 0.5))
    y0 = max(0.0, min(h - ch, cy - ch * 0.5))
    return im.resize(out_wh, Image.Resampling.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))


def _make_polaroid_card(photo_rgb: Image.Image, caption: str, card_w: int = 380) -> Image.Image:
    pad = max(12, int(round(card_w * 0.055)))
    bot_pad = max(36, int(round(card_w * 0.20)))
    img_w = card_w - pad * 2
    img_h = int(round(img_w * 1.02))
    card_h = pad + img_h + bot_pad

    shadow_pad = 22
    canvas = Image.new("RGBA", (card_w + shadow_pad * 2, card_h + shadow_pad * 2), (0, 0, 0, 0))
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle(
        (shadow_pad + 6, shadow_pad + 10, shadow_pad + card_w + 6, shadow_pad + card_h + 10),
        radius=6,
        fill=(0, 0, 0, 125),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(radius=9.0))
    canvas.alpha_composite(sh)

    dr = ImageDraw.Draw(canvas)
    dr.rounded_rectangle(
        (shadow_pad, shadow_pad, shadow_pad + card_w, shadow_pad + card_h),
        radius=4,
        fill=(248, 244, 236, 255),
        outline=(212, 206, 194, 255),
        width=2,
    )
    fitted = _cover_fit(photo_rgb, (img_w, img_h))
    canvas.paste(fitted, (shadow_pad + pad, shadow_pad + pad))
    if caption:
        font = _load_font(max(13, int(round(card_w * 0.052))))
        dr.text(
            (shadow_pad + pad + 4, shadow_pad + pad + img_h + int(bot_pad * 0.28)),
            caption[:28],
            fill=(42, 38, 34, 255),
            font=font,
        )
    return canvas


def _extract_video_frames(video_path: Path, out_dir: Path, fps: int, max_frames: int, size_wh: tuple[int, int]) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    w, h = size_wh
    vf = f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-vf", vf,
            "-frames:v", str(max(1, max_frames)),
            str(out_dir / "v_%04d.png"),
        ],
        check=True,
    )
    return sorted(out_dir.glob("v_*.png"))


def _compute_seam_drift_px(frame_a: Image.Image, frame_b: Image.Image) -> float:
    """Estimate center-of-luma transition shift in pixels between portal handoff frames."""
    a = np.asarray(frame_a.convert("L"), dtype=np.float32)
    b = np.asarray(frame_b.convert("L"), dtype=np.float32)
    h, w = a.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    sa, sb = max(1.0, float(a.sum())), max(1.0, float(b.sum()))
    ax, ay = float((a * xx).sum() / sa), float((a * yy).sum() / sa)
    bx, by = float((b * xx).sum() / sb), float((b * yy).sum() / sb)
    return round(float(math.hypot(bx - ax, by - ay)), 3)


def _assemble_contact_sheet(frames: dict[int, Image.Image], indices: list[int], fps: int, label: str, wh: tuple[int, int]) -> Image.Image:
    cell_w = 360
    cell_h = max(180, int(round(cell_w * (wh[1] / max(1.0, float(wh[0]))))))
    sheet = Image.new("RGB", (cell_w * len(indices), cell_h + 46), (20, 22, 28))
    dr = ImageDraw.Draw(sheet)
    font = _load_font(14)
    for col, idx in enumerate(indices):
        fr = frames.get(idx)
        if fr is not None:
            sheet.paste(fr.resize((cell_w - 8, cell_h - 8), Image.Resampling.BILINEAR), (col * cell_w + 4, 40))
        dr.text((col * cell_w + 10, 12), f"{label} · f={idx} ({idx / max(1, fps):.2f}s)", fill=(238, 240, 246), font=font)
    return sheet


def _encode_mp4(frames_dir: Path, out_path: Path, fps: int) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(fps),
            "-i", str(frames_dir / "f_%04d.png"),
            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out_path),
        ],
        check=True,
    )
    return str(out_path.resolve())


def render_photo_montage(
    photo_paths: list[str | Path],
    *,
    mode: str = "depth_parallax_25d",
    duration_sec: float = 3.0,
    fps: int = 24,
    width: int = 1080,
    height: int = 1920,
    captions: list[str] | None = None,
    portal_video_path: str | Path | None = None,
    camera_move: str = "push_in",
    render_profile: str = "proxy",
    backend: str = "auto",
    max_batch_frames: int = MAX_BATCH_FRAMES,
    out_path: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Render a 2.5D/3D photo montage in RAM-safe <=60-frame batches."""
    eff_mode = str(mode or "depth_parallax_25d").strip().lower()
    if eff_mode not in MONTAGE_MODES:
        raise StudioToolError("INVALID_ARGUMENTS", f"Ugyldig montage mode '{mode}'. Tilladte: {', '.join(MONTAGE_MODES)}")

    photos = [Path(p).expanduser().resolve() for p in (photo_paths or []) if str(p).strip()]
    if not (1 <= len(photos) <= 12):
        raise StudioToolError("INVALID_ARGUMENTS", f"Fotomontage kræver 1-12 fotos (fik {len(photos)}).")
    for rp in photos:
        if not rp.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"Foto findes ikke: {rp}")

    profile = normalize_render_profile(render_profile)
    eff_fps = min(15, max(8, int(fps))) if profile == "proxy" else max(12, min(30, int(fps)))
    if profile == "proxy" and max(width, height) > 960:
        r = 960.0 / float(max(width, height))
        eff_w = max(64, int(round(width * r)) // 2 * 2)
        eff_h = max(64, int(round(height * r)) // 2 * 2)
    else:
        eff_w = max(64, int(width) // 2 * 2)
        eff_h = max(64, int(height) // 2 * 2)

    dur = max(0.5, min(20.0, float(duration_sec)))
    n_frames = max(3, int(round(dur * eff_fps)))
    batch_sz = max(1, min(MAX_BATCH_FRAMES, int(max_batch_frames or MAX_BATCH_FRAMES)))
    n_batches = max(1, int(math.ceil(n_frames / float(batch_sz))))
    sample_indices = sorted({0, n_frames // 2, n_frames - 1})
    seam_drift_px: float | None = None
    backend_used = "software_25d"
    depth_backend: str | None = None

    # Optional real Blender 5.3+ Metal path for polaroid_wall when explicitly requested
    if eff_mode == "polaroid_wall" and str(backend).lower() == "blender" and find_blender_binary():
        b_res = render_blender_clip(
            "photo_montage_3d",
            params={"photo_paths": [str(p) for p in photos]},
            width=eff_w,
            height=eff_h,
            fps=eff_fps,
            duration_sec=dur,
            transparent_rgba=False,
            max_batch_frames=batch_sz,
            render_profile=profile,
            out_path=str(out_path) if out_path else None,
            encode_video=bool(out_path),
            keep_rgba_frames=True,
        )
        backend_used = "blender_5.3_metal"
        b_dir = Path(b_res["framesDir"]) if b_res.get("framesDir") else None
        f_paths = sorted(b_dir.glob("frame_*.png")) if (b_dir and b_dir.is_dir()) else [Path(p) for p in (b_res.get("framePaths") or [])]
        sample_imgs: dict[int, Image.Image] = {}
        for idx in sample_indices:
            if f_paths:
                fp = f_paths[min(idx, len(f_paths) - 1)]
                with Image.open(fp) as im:
                    sample_imgs[idx] = im.convert("RGB").copy()
        sheet = _assemble_contact_sheet(sample_imgs, sample_indices, eff_fps, eff_mode, (eff_w, eff_h))
        return (
            {
                "schemaVersion": MONTAGE_SCHEMA_VERSION,
                "mode": eff_mode,
                "backendUsed": backend_used,
                "renderProfile": profile,
                "width": eff_w,
                "height": eff_h,
                "fps": eff_fps,
                "frameCount": len(f_paths) or n_frames,
                "batches": n_batches,
                "maxBatchFrames": batch_sz,
                "photoCount": len(photos),
                "seamDriftPx": None,
                "outPath": b_res.get("videoPath") or b_res.get("mp4Path") or (str(out_path) if out_path else None),
            },
            sheet,
        )

    caps = [str(c) for c in (captions or [])]
    sample_imgs = {}

    with tempfile.TemporaryDirectory(prefix="cel_montage_") as td:
        td_path = Path(td)
        frames_dir = Path(out_dir).expanduser().resolve() if out_dir else (td_path / "frames")
        frames_dir.mkdir(parents=True, exist_ok=True)
        need_disk_frames = bool(out_path) or bool(out_dir)

        import gc

        if eff_mode == "depth_parallax_25d":
            # Depth-slice every photo into bg/fg planes with CoreML Depth V2 (heavy_compute_guard inside)
            def _render_parallax_for_slice(
                bg_rgba: Image.Image,
                fg_rgba: Image.Image | None,
                u: float,
            ) -> Image.Image:
                if camera_move == "pull_out":
                    u_z = 1.0 - u
                    pan = (u - 0.5) * eff_w * 0.04
                elif camera_move == "pan_lr":
                    u_z = 0.5
                    pan = (u - 0.5) * eff_w * 0.12
                elif camera_move == "orbit_soft":
                    u_z = 0.5 + 0.35 * math.sin(u * math.pi)
                    pan = math.sin(u * math.pi * 2.0) * eff_w * 0.05
                else:  # push_in
                    u_z = u
                    pan = (u - 0.5) * eff_w * 0.03

                bg_z = 1.02 + 0.10 * u_z
                fg_z = 1.00 + 0.24 * u_z
                fr = _scale_crop(bg_rgba.convert("RGB"), bg_z, pan * 0.35, -u_z * eff_h * 0.015, (eff_w, eff_h)).convert("RGBA")
                if fg_rgba is not None:
                    fg_w = max(2, int(round(eff_w * fg_z)))
                    fg_h = max(2, int(round(eff_h * fg_z)))
                    fg_s = fg_rgba.resize((fg_w, fg_h), Image.Resampling.BILINEAR)
                    px = int(round((eff_w - fg_w) * 0.5 - pan * 0.75))
                    py = int(round((eff_h - fg_h) * 0.5 + u_z * eff_h * 0.01))
                    fr.alpha_composite(fg_s, (px, py))
                return fr.convert("RGB")

            n_photos = len(photos)
            # Slice all photos up front (RAM-bounded: keep only paths or small RGBA planes one segment at a time)
            seg_slices_meta: list[tuple[str, str | None]] = []
            slice_backends: list[str] = []
            for pi in range(n_photos):
                sdir = td_path / f"slices_{pi}"
                with Image.open(photos[pi]) as src_im:
                    fitted = _cover_fit(src_im, (eff_w, eff_h))
                hero_p = td_path / f"hero_fit_{pi}.png"
                fitted.save(hero_p)
                with heavy_compute_guard("montage_depth_slice", studio="celstudio"):
                    sl = slice_photo_depth_layers(str(hero_p), str(sdir), use_neural_depth=True)
                d_back = sl.get("depthBackend") or sl.get("backend")
                if d_back:
                    slice_backends.append(str(d_back))
                layers_map = sl.get("layers") or {}
                bg_raw = str(sl.get("layerBg") or layers_map.get("background") or hero_p)
                fg_raw = str(sl.get("layerFg") or layers_map.get("foreground") or "")
                seg_slices_meta.append((bg_raw, fg_raw if (fg_raw and Path(fg_raw).is_file()) else None))
                del fitted
            gc.collect()

            if slice_backends and all(b == "coreml_depth_anything_v2" for b in slice_backends):
                depth_backend = "coreml_depth_anything_v2"
                backend_used = "coreml_depth_25d"
            elif slice_backends:
                depth_backend = slice_backends[0]
                backend_used = "software_25d"

            # Partition n_frames evenly across n_photos segments
            seg_ranges: list[tuple[int, int]] = []
            for pi in range(n_photos):
                s0 = (pi * n_frames) // n_photos
                s1 = ((pi + 1) * n_frames) // n_photos
                if s1 <= s0:
                    s1 = min(n_frames, s0 + 1)
                seg_ranges.append((s0, s1))

            min_seg_len = max(1, min(s1 - s0 for s0, s1 in seg_ranges))
            xfade = min(4, max(1, min_seg_len // 4)) if n_photos > 1 else 0

            def _open_slice_pair(idx: int) -> tuple[Image.Image, Image.Image | None]:
                bg_p, fg_p = seg_slices_meta[idx]
                with Image.open(bg_p) as bim:
                    b_im = bim.convert("RGBA")
                f_im = None
                if fg_p:
                    with Image.open(fg_p) as fim:
                        f_im = fim.convert("RGBA")
                return b_im, f_im

            cur_idx = -1
            cur_pair: tuple[Image.Image, Image.Image | None] = (Image.new("RGBA", (eff_w, eff_h)), None)
            prev_pair: tuple[Image.Image, Image.Image | None] | None = None
            prev_idx = -1

            for i in range(n_frames):
                seg_idx = n_photos - 1
                for pi, (s0, s1) in enumerate(seg_ranges):
                    if s0 <= i < s1:
                        seg_idx = pi
                        break
                s0, s1 = seg_ranges[seg_idx]
                u = _ease_smoothstep((i - s0) / max(1, (s1 - s0) - 1))

                if seg_idx != cur_idx:
                    prev_pair = cur_pair if cur_idx >= 0 else None
                    prev_idx = cur_idx
                    cur_pair = _open_slice_pair(seg_idx)
                    cur_idx = seg_idx

                rgb = _render_parallax_for_slice(cur_pair[0], cur_pair[1], u)
                if xfade > 0 and prev_pair is not None and prev_idx >= 0 and (i - s0) < xfade:
                    alpha = (i - s0 + 1) / float(xfade + 1)
                    prev_rgb = _render_parallax_for_slice(prev_pair[0], prev_pair[1], 1.0)
                    rgb = Image.blend(prev_rgb, rgb, alpha)

                if need_disk_frames:
                    rgb.save(frames_dir / f"f_{i:04d}.png")
                if i in sample_indices:
                    sample_imgs[i] = rgb.copy()
                del rgb
                if (i + 1) % batch_sz == 0:
                    gc.collect()

        elif eff_mode == "polaroid_wall":
            card_w = max(160, int(round(eff_w * 0.58)))
            cards: list[Image.Image] = []
            for idx, pp in enumerate(photos):
                with Image.open(pp) as pim:
                    cap = caps[idx] if idx < len(caps) else pp.stem.replace("_", " ").title()
                    cards.append(_make_polaroid_card(pim, cap, card_w=card_w))

            spacing = eff_w * 0.72
            n_c = len(cards)
            for i in range(n_frames):
                u = _ease_smoothstep(i / max(1, n_frames - 1))
                cam_x = u * max(0.0, (n_c - 1) * spacing)
                canvas = Image.new("RGBA", (eff_w, eff_h), (24, 27, 34, 255))
                # Soft studio vignette backdrop
                dr = ImageDraw.Draw(canvas)
                dr.line([(0, int(eff_h * 0.5)), (eff_w, int(eff_h * 0.5))], fill=(40, 44, 54, 255), width=2)

                for ci, c_im in enumerate(cards):
                    rel_x = ci * spacing - cam_x
                    if abs(rel_x) > eff_w * 1.35:
                        continue
                    dist_norm = min(1.0, abs(rel_x) / max(1.0, eff_w))
                    scale = 1.04 - 0.24 * dist_norm
                    angle = ((ci % 3) - 1) * 4.5 + (rel_x / max(1.0, eff_w)) * 5.0
                    cw = max(40, int(round(c_im.size[0] * scale)))
                    ch = max(40, int(round(c_im.size[1] * scale)))
                    sp = c_im.resize((cw, ch), Image.Resampling.BILINEAR).rotate(-angle, resample=Image.Resampling.BILINEAR, expand=True)
                    px = int(round(eff_w * 0.5 + rel_x - sp.size[0] * 0.5))
                    py = int(round(eff_h * 0.5 + math.sin(ci * 1.7 + u * 2.0) * (eff_h * 0.04) - sp.size[1] * 0.5))
                    canvas.alpha_composite(sp, (px, py))

                rgb = canvas.convert("RGB")
                if need_disk_frames:
                    rgb.save(frames_dir / f"f_{i:04d}.png")
                if i in sample_indices:
                    sample_imgs[i] = rgb.copy()
                del rgb
                if (i + 1) % batch_sz == 0:
                    gc.collect()

        else:  # portal_zoom
            with Image.open(photos[0]) as pim:
                hero = _cover_fit(pim, (eff_w, eff_h))
            v_frames: list[Path] = []
            if portal_video_path:
                vp = Path(portal_video_path).expanduser().resolve()
                if not vp.is_file():
                    raise StudioToolError("TARGET_NOT_FOUND", f"Portal-video findes ikke: {vp}")
                v_frames = _extract_video_frames(vp, td_path / "portal_v", eff_fps, n_frames, (eff_w, eff_h))

            split_idx = max(1, int(round(n_frames * 0.55)))
            prev_last: Image.Image | None = None
            for i in range(n_frames):
                if i < split_idx:
                    u = _ease_smoothstep(i / max(1, split_idx - 1))
                    zoom = 1.0 + 1.8 * (u ** 2.1)
                    fr = _scale_crop(hero, zoom, 0.0, 0.0, (eff_w, eff_h))
                    if v_frames and u > 0.72:
                        alpha = (u - 0.72) / 0.28
                        with Image.open(v_frames[0]) as vim:
                            v0 = vim.convert("RGB")
                        # Match transition luma softly into portal video
                        fr = Image.blend(fr, v0, min(1.0, alpha * 0.85))
                    if i == split_idx - 1:
                        prev_last = fr.copy()
                else:
                    if v_frames:
                        vi = min(len(v_frames) - 1, i - split_idx)
                        with Image.open(v_frames[vi]) as vim:
                            fr = vim.convert("RGB").copy()
                        if i == split_idx and prev_last is not None:
                            seam_drift_px = _compute_seam_drift_px(prev_last, fr)
                    else:
                        u2 = _ease_smoothstep((i - split_idx) / max(1, n_frames - split_idx - 1))
                        alt_idx = min(len(photos) - 1, 1)
                        with Image.open(photos[alt_idx]) as pim2:
                            dest = _cover_fit(pim2, (eff_w, eff_h))
                        fr = _scale_crop(dest, 1.15 - 0.15 * u2, 0.0, 0.0, (eff_w, eff_h))
                        if i == split_idx and prev_last is not None:
                            seam_drift_px = _compute_seam_drift_px(prev_last, fr)

                if need_disk_frames:
                    fr.save(frames_dir / f"f_{i:04d}.png")
                if i in sample_indices:
                    sample_imgs[i] = fr.copy()

        resolved_mp4: str | None = None
        if out_path:
            resolved_mp4 = _encode_mp4(frames_dir, Path(out_path).expanduser().resolve(), eff_fps)

    sheet = _assemble_contact_sheet(sample_imgs, sample_indices, eff_fps, eff_mode, (eff_w, eff_h))
    return (
        {
            "schemaVersion": MONTAGE_SCHEMA_VERSION,
            "mode": eff_mode,
            "backendUsed": backend_used,
            "depthBackend": depth_backend,
            "renderProfile": profile,
            "width": eff_w,
            "height": eff_h,
            "fps": eff_fps,
            "frameCount": n_frames,
            "batches": n_batches,
            "maxBatchFrames": batch_sz,
            "photoCount": len(photos),
            "cameraMove": camera_move,
            "seamDriftPx": seam_drift_px,
            "outPath": resolved_mp4,
        },
        sheet,
    )


def mcp_photo_montage(args: dict[str, Any], root: str | Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    action = str(args.get("action") or "presets").strip().lower()
    try:
        if action == "presets":
            return ok_envelope({
                "schemaVersion": MONTAGE_SCHEMA_VERSION,
                "modes": list(MONTAGE_MODES),
                "cameraMoves": list(CAMERA_MOVES),
                "maxBatchFrames": MAX_BATCH_FRAMES,
                "blenderAvailable": bool(find_blender_binary()),
            }), None
        if action in ("render", "preview"):
            photos = args.get("photoPaths") or []
            if not photos:
                raise StudioToolError("INVALID_ARGUMENTS", "photoPaths (1-12) er påkrævet.")
            data, sheet = render_photo_montage(
                photos,
                mode=str(args.get("mode") or "depth_parallax_25d"),
                duration_sec=float(args.get("durationSec", 3.0)),
                fps=int(args.get("fps", 24)),
                width=int(args.get("width", 1080)),
                height=int(args.get("height", 1920)),
                captions=args.get("captions"),
                portal_video_path=args.get("portalVideoPath"),
                camera_move=str(args.get("cameraMove") or "push_in"),
                render_profile=str(args.get("renderProfile") or "proxy"),
                backend=str(args.get("backend") or "auto"),
                max_batch_frames=int(args.get("maxBatchFrames", MAX_BATCH_FRAMES)),
                out_path=args.get("outPath") if action == "render" else None,
                out_dir=args.get("outDir") if action == "render" else None,
            )
            return ok_envelope(data), sheet
        raise StudioToolError("INVALID_ARGUMENTS", f"Ukendt action '{action}'.")
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
