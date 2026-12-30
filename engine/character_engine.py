"""CelStudio Character Engine (character_rig/1.0).

Turns 1-3 real reference photos (e.g. bride & groom, band members, hosts) into a
consistent stylized/cutout character rig stored in StudioLibrary, animates it
beat-synchronously with lip-sync and organic eye blinks, and composites it cleanly
into live-action video with local lighting match, contact shadow, and optional
MotionAnchor tracking + foreground occlusion.

All heavy segmentation/Vision calls execute under studio_fabric.heavy_compute_guard
(8 GB Apple Silicon M1 safe).
"""

from __future__ import annotations

import bisect
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from engine.depth_matte import extract_ink_contours, segment_subject_mask
from engine.direction import normalize_render_profile
from engine.lipsync import (
    analyze_lipsync,
    draw_vector_blink,
    draw_vector_mouth,
    is_blinking_at,
    pick_viseme_at,
)
from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.mixed_media import match_layer_lighting
from engine.motion_anchor import composite_anchored_layer
from engine.rig_landmarks import detect_character_anchors
from engine.studio_fabric import (
    CHARACTER_POSES,
    CHARACTER_RIG_SCHEMA_VERSION,
    CHARACTER_STYLES,
    MotionAnchorStore,
    StudioLibrary,
    from_library_relative_path,
    heavy_compute_guard,
    slugify_id,
    validate_character_rig,
)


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


def _extract_palette_hex(im_rgba: Image.Image, max_colors: int = 5) -> list[str]:
    arr = np.asarray(im_rgba.convert("RGBA"), dtype=np.uint8)
    mask = arr[:, :, 3] > 64
    if int(mask.sum()) < 16:
        return ["#1E1C1A", "#F2ECE1"]
    rgb = arr[:, :, :3][mask]
    # Subsample deterministically for speed
    step = max(1, len(rgb) // 4096)
    sub = rgb[::step]
    quant = (sub // 32) * 32 + 16
    uniq, counts = np.unique(quant, axis=0, return_counts=True)
    order = np.argsort(-counts)[:max_colors]
    return [f"#{int(uniq[i][0]):02X}{int(uniq[i][1]):02X}{int(uniq[i][2]):02X}" for i in order]


def _stylize_cutout(im_rgb: Image.Image, mask_l: Image.Image, style: str) -> Image.Image:
    """Apply deterministic editorial/comic/cel stylization over segmented foreground."""
    st = str(style or "editorial_ink").strip().lower()
    if st not in CHARACTER_STYLES:
        raise StudioToolError(
            "INVALID_ARGUMENTS",
            f"Ugyldig karakter-stil '{style}'. Tilladte: {', '.join(CHARACTER_STYLES)}",
        )
    w, h = im_rgb.size
    m_soft = mask_l.convert("L").filter(ImageFilter.GaussianBlur(radius=max(0.8, min(w, h) * 0.002)))
    rgb_arr = np.asarray(im_rgb, dtype=np.float32)

    if st == "editorial_ink":
        # Mild posterization + crisp ink contour linework
        rgb_q = np.floor(rgb_arr / 24.0) * 24.0 + 12.0
        base = np.clip(rgb_arr * 0.45 + rgb_q * 0.55, 0.0, 255.0)
        ink_strength = 1.05
    elif st == "cel_pop":
        # Bold 5-band cel shading with warm saturation lift
        luma = (0.299 * rgb_arr[:, :, 0] + 0.587 * rgb_arr[:, :, 1] + 0.114 * rgb_arr[:, :, 2])[:, :, None]
        sat = luma + (rgb_arr - luma) * 1.28
        base = np.clip(np.round(sat / 48.0) * 48.0, 0.0, 255.0)
        ink_strength = 1.35
    elif st == "watercolor_cutout":
        # Soft blurred pigment washes with subtle warm paper tint
        soft_im = im_rgb.filter(ImageFilter.GaussianBlur(radius=1.4))
        soft_arr = np.asarray(soft_im, dtype=np.float32)
        paper = np.array([250.0, 244.0, 232.0], dtype=np.float32)[None, None, :]
        base = np.clip(soft_arr * 0.86 + paper * 0.14, 0.0, 255.0)
        ink_strength = 0.65
    else:  # comic_halftone
        # High-contrast stepped color + subtle dot grid modulation
        yy, xx = np.mgrid[0:h, 0:w]
        dot = (((xx % 6) < 2) & ((yy % 6) < 2)).astype(np.float32)
        luma = 0.299 * rgb_arr[:, :, 0] + 0.587 * rgb_arr[:, :, 1] + 0.114 * rgb_arr[:, :, 2]
        shadow = (luma < 110.0).astype(np.float32) * dot * 28.0
        quant = np.round(rgb_arr / 42.0) * 42.0
        base = np.clip(quant - shadow[:, :, None], 0.0, 255.0)
        ink_strength = 1.45

    a_arr = np.asarray(m_soft, dtype=np.uint8)
    rgba = np.dstack([base.astype(np.uint8), a_arr])
    cutout = Image.fromarray(rgba, mode="RGBA")

    # Composite crisp hand-inked contours locked to foreground mask
    ink_rgba = extract_ink_contours(im_rgb, strength=ink_strength, ink_color=(24, 21, 20), transparent_bg=True)
    ink_arr = np.asarray(ink_rgba, dtype=np.uint8).copy()
    ink_arr[:, :, 3] = (ink_arr[:, :, 3].astype(np.float32) * (a_arr.astype(np.float32) / 255.0)).astype(np.uint8)
    cutout.alpha_composite(Image.fromarray(ink_arr, mode="RGBA"))

    # Add subtle sticker edge rim so characters pop cleanly over busy footage
    dil = m_soft.filter(ImageFilter.MaxFilter(5))
    rim_a = np.clip(np.asarray(dil, dtype=np.int16) - np.asarray(m_soft, dtype=np.int16), 0, 255).astype(np.uint8)
    if st in ("editorial_ink", "comic_halftone", "watercolor_cutout"):
        rim = Image.new("RGBA", (w, h), (248, 243, 232, 0))
        rim.putalpha(Image.fromarray((rim_a * 0.72).astype(np.uint8), mode="L"))
        merged = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        merged.alpha_composite(rim)
        merged.alpha_composite(cutout)
        return merged
    return cutout


def _crop_to_subject(cutout: Image.Image, pad_ratio: float = 0.08) -> tuple[Image.Image, list[int]]:
    alpha = np.asarray(cutout.getchannel("A"), dtype=np.uint8)
    ys, xs = np.nonzero(alpha > 20)
    if len(xs) == 0:
        return cutout, [0, 0, cutout.size[0], cutout.size[1]]
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    pw = max(8, int(round((x1 - x0) * pad_ratio)))
    ph = max(8, int(round((y1 - y0) * pad_ratio)))
    cx0, cy0 = max(0, x0 - pw), max(0, y0 - ph)
    cx1, cy1 = min(cutout.size[0], x1 + pw), min(cutout.size[1], y1 + ph)
    return cutout.crop((cx0, cy0, cx1, cy1)), [cx0, cy0, cx1, cy1]


def _make_pose_variant(base_rgba: Image.Image, pose: str) -> Image.Image:
    """Create deterministic articulated pose variations anchored at character feet."""
    w, h = base_rgba.size
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if pose == "idle":
        return base_rgba.copy()
    if pose == "talk":
        nw, nh = max(2, int(round(w * 1.015))), max(2, int(round(h * 0.992)))
        sp = base_rgba.resize((nw, nh), Image.Resampling.BILINEAR)
        canvas.alpha_composite(sp, ((w - nw) // 2, h - nh))
        return canvas
    if pose == "bounce":
        nw, nh = max(2, int(round(w * 1.06))), max(2, int(round(h * 0.93)))
        sp = base_rgba.resize((nw, nh), Image.Resampling.BILINEAR)
        canvas.alpha_composite(sp, ((w - nw) // 2, h - nh))
        return canvas
    if pose == "point":
        rot = base_rgba.rotate(-5.5, resample=Image.Resampling.BILINEAR, expand=False)
        canvas.alpha_composite(rot, (0, 0))
        return canvas
    # celebrate
    nw, nh = max(2, int(round(w * 0.97))), max(2, int(round(h * 1.04)))
    sp = base_rgba.resize((nw, nh), Image.Resampling.BILINEAR).rotate(
        3.5, resample=Image.Resampling.BILINEAR, expand=False
    )
    canvas.alpha_composite(sp, ((w - nw) // 2, max(-h // 10, h - nh - int(h * 0.02))))
    return canvas


def _draw_checkerboard(size_wh: tuple[int, int], cell: int = 16) -> Image.Image:
    w, h = size_wh
    yy, xx = np.mgrid[0:h, 0:w]
    pat = (((xx // cell) + (yy // cell)) % 2).astype(np.uint8)
    arr = np.where(pat[:, :, None] == 0, np.array([224, 224, 228], dtype=np.uint8), np.array([196, 196, 204], dtype=np.uint8))
    return Image.fromarray(arr, mode="RGB")


def render_character_preview_sheet(
    character_doc: dict[str, Any],
    *,
    library_root: str | Path | None = None,
    poses: tuple[str, ...] = ("idle", "bounce", "celebrate"),
) -> Image.Image:
    """Render a 3-pose preview contact sheet with landmarks & palette swatches."""
    lib = StudioLibrary(library_root)
    rig = character_doc.get("characterRig") or {}
    pose_bank = rig.get("poseBank") or character_doc.get("poseBank") or {}
    if isinstance(pose_bank, list):
        pose_map = {f"pose_{i}": p for i, p in enumerate(pose_bank)}
    else:
        pose_map = dict(pose_bank)

    cell_w, cell_h = 340, 440
    header_h = 56
    sheet = Image.new("RGB", (cell_w * len(poses), cell_h + header_h), (24, 26, 30))
    dr = ImageDraw.Draw(sheet)
    font = _load_font(16)
    small = _load_font(12)
    title = f"Character Rig · {character_doc.get('id', '?')} · style={rig.get('style', 'legacy')}"
    dr.text((16, 18), title, fill=(242, 238, 228), font=font)

    # Palette swatches in header (supports both list of hex strings and legacy dict palettes)
    raw_pal = rig.get("palette") or character_doc.get("palette") or []
    palette = list(raw_pal.values()) if isinstance(raw_pal, dict) else list(raw_pal)
    sx = sheet.size[0] - 24
    for hex_c in reversed(palette[:5]):
        try:
            dr.rectangle((sx - 20, 18, sx, 38), fill=hex_c, outline=(255, 255, 255))
            sx -= 26
        except Exception:
            pass

    for idx, pname in enumerate(poses):
        x0 = idx * cell_w
        bg = _draw_checkerboard((cell_w - 12, cell_h - 40), cell=16)
        raw_ref = pose_map.get(pname) or (next(iter(pose_map.values()), None))
        if raw_ref:
            fp = Path(from_library_relative_path(str(raw_ref), lib.root))
            if fp.is_file():
                with Image.open(fp) as im:
                    sp = im.convert("RGBA")
                sp.thumbnail((cell_w - 36, cell_h - 68), Image.Resampling.LANCZOS)
                px = (bg.size[0] - sp.size[0]) // 2
                py = bg.size[1] - sp.size[1] - 8
                bg_rgba = bg.convert("RGBA")
                bg_rgba.alpha_composite(sp, (px, py))
                bg = bg_rgba.convert("RGB")
        sheet.paste(bg, (x0 + 6, header_h + 6))
        dr.text((x0 + 14, header_h + cell_h - 28), f"pose: {pname}", fill=(220, 224, 232), font=small)

    return sheet


def create_character_from_photos(
    character_id: str,
    photo_paths: list[str | Path],
    *,
    style: str = "editorial_ink",
    name: str | None = None,
    wardrobe_refs: list[str | Path] | None = None,
    library_root: str | Path | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Build and persist a consistent character_rig/1.0 asset from 1-3 real reference photos."""
    cid = slugify_id(character_id)
    st = str(style or "editorial_ink").strip().lower()
    if st not in CHARACTER_STYLES:
        raise StudioToolError(
            "INVALID_ARGUMENTS",
            f"Ugyldig karakter-stil '{style}'. Tilladte: {', '.join(CHARACTER_STYLES)}",
        )
    refs = [Path(p).expanduser().resolve() for p in (photo_paths or []) if str(p).strip()]
    if not (1 <= len(refs) <= 3):
        raise StudioToolError(
            "INVALID_ARGUMENTS",
            f"Karakter-motor kræver 1-3 referencefotos (fik {len(refs)}).",
        )
    for rp in refs:
        if not rp.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"Referencefoto findes ikke: {rp}")

    lib = StudioLibrary(library_root)
    lib.ensure_layout()
    char_dir = lib.root / "characters" / cid
    refs_dir = char_dir / "refs"
    poses_dir = char_dir / "poses"
    refs_dir.mkdir(parents=True, exist_ok=True)
    poses_dir.mkdir(parents=True, exist_ok=True)

    saved_refs: list[str] = []
    for i, rp in enumerate(refs):
        dst = refs_dir / f"id_{i + 1}{rp.suffix.lower() or '.png'}"
        if rp != dst.resolve():
            shutil.copy2(rp, dst)
        saved_refs.append(dst.relative_to(lib.root).as_posix())

    saved_wardrobe: list[str] = []
    for i, wp_raw in enumerate(wardrobe_refs or []):
        wp = Path(wp_raw).expanduser().resolve()
        if wp.is_file():
            dst = refs_dir / f"wardrobe_{i + 1}{wp.suffix.lower() or '.png'}"
            if wp != dst.resolve():
                shutil.copy2(wp, dst)
            saved_wardrobe.append(dst.relative_to(lib.root).as_posix())

    primary = Path(from_library_relative_path(saved_refs[0], lib.root))
    with Image.open(primary) as im:
        im_rgb = ImageOps.exif_transpose(im).convert("RGB")
        # Cap working resolution cleanly for 8 GB Apple Silicon M1
        if max(im_rgb.size) > 1280:
            im_rgb.thumbnail((1280, 1280), Image.Resampling.LANCZOS)

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_primary = Path(tf.name)
    try:
        im_rgb.save(tmp_primary)
        with heavy_compute_guard("character_segment", studio="celstudio", library_root=lib.root):
            subj_mask, seg_backend = segment_subject_mask(str(tmp_primary), mode="person")
    finally:
        tmp_primary.unlink(missing_ok=True)

    stylized = _stylize_cutout(im_rgb, subj_mask, st)
    cropped, crop_bbox = _crop_to_subject(stylized)
    palette = _extract_palette_hex(cropped, max_colors=5)

    pose_bank: dict[str, str] = {}
    for pose in CHARACTER_POSES:
        p_im = _make_pose_variant(cropped, pose)
        p_path = poses_dir / f"{pose}.png"
        p_im.save(p_path, optimize=True)
        pose_bank[pose] = p_path.relative_to(lib.root).as_posix()

    idle_abs = poses_dir / "idle.png"
    landmarks: dict[str, Any] = {}
    ground_y_norm = 0.92
    try:
        lm_raw = detect_character_anchors(str(idle_abs))
        landmarks = lm_raw.get("normalized") or {}
        if lm_raw.get("imageSize"):
            ground_y_norm = round(float(lm_raw.get("groundY", 0)) / max(1, lm_raw["imageSize"][1]), 4)
    except Exception:
        landmarks = {
            "headTop": [0.5, 0.08],
            "eyes": [0.5, 0.22],
            "mouth": [0.5, 0.30],
            "chest": [0.5, 0.45],
            "groundY": [0.5, 0.94],
        }

    rig_doc = validate_character_rig(
        {
            "schemaVersion": CHARACTER_RIG_SCHEMA_VERSION,
            "id": cid,
            "name": name or cid,
            "style": st,
            "identityRefs": saved_refs,
            "wardrobeRefs": saved_wardrobe,
            "poseBank": pose_bank,
            "landmarks": landmarks,
            "palette": palette,
            "groundY": ground_y_norm,
            "segmentationBackend": seg_backend,
        }
    )

    saved_char = lib.upsert(
        "character",
        {
            "id": cid,
            "name": name or cid,
            "identityRefs": saved_refs,
            "wardrobeRefs": saved_wardrobe,
            "poseBank": pose_bank,
            "palette": palette,
            "characterRig": rig_doc,
            "tags": ["character_rig/1.0", st],
        },
        copy_media=False,
    )

    sheet = render_character_preview_sheet(saved_char, library_root=lib.root)
    sheet_path = char_dir / "preview_sheet.png"
    sheet.save(sheet_path, optimize=True)

    return (
        {
            "character": saved_char,
            "rig": rig_doc,
            "cropBbox": crop_bbox,
            "segmentationBackend": seg_backend,
            "previewSheetPath": str(sheet_path),
            "uri": f"studio://character/{cid}",
        },
        sheet,
    )


def _eval_beat_pulse(beat_map: dict[str, Any] | None, t_sec: float) -> float:
    if not beat_map:
        return 0.0
    beats = [float(b) for b in (beat_map.get("beats_sec") or beat_map.get("beats") or [])]
    if not beats:
        bpm = float(beat_map.get("bpm") or 0.0)
        if bpm <= 10.0:
            return 0.0
        period = 60.0 / bpm
        phase = (t_sec % period) / period
        return math.exp(-phase * 6.0)
    idx = bisect.bisect_right(beats, t_sec + 1e-6) - 1
    if idx < 0:
        return 0.0
    dt = max(0.0, t_sec - beats[idx])
    return math.exp(-dt * 10.0)


def _draw_contact_shadow(canvas_rgba: Image.Image, cx: float, gy: float, width_px: float, opacity: float = 0.32) -> None:
    sw = max(24, int(round(width_px * 0.72)))
    sh = max(8, int(round(width_px * 0.14)))
    shadow = Image.new("RGBA", canvas_rgba.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(shadow)
    alpha = int(round(255 * max(0.05, min(0.75, opacity))))
    dr.ellipse((cx - sw * 0.5, gy - sh * 0.5, cx + sw * 0.5, gy + sh * 0.5), fill=(12, 14, 18, alpha))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(3.0, sh * 0.45)))
    canvas_rgba.alpha_composite(shadow)


def _extract_bg_frames(video_path: Path, out_dir: Path, fps: int, max_frames: int, size_wh: tuple[int, int]) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    w, h = size_wh
    vf = f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-vf", vf,
            "-frames:v", str(max(1, max_frames)),
            str(out_dir / "bg_%04d.png"),
        ],
        check=True,
    )
    return sorted(out_dir.glob("bg_*.png"))


def animate_character_clip(
    character_id: str,
    *,
    duration_sec: float = 2.0,
    fps: int = 24,
    width: int = 720,
    height: int = 1280,
    acting_preset: str = "hero_talk_cycle",
    beat_map: dict[str, Any] | None = None,
    audio_path: str | Path | None = None,
    lipsync_cues: list[dict[str, Any]] | None = None,
    background_video: str | Path | None = None,
    motion_anchor_id: str | None = None,
    match_lighting: bool = True,
    contact_shadow: bool = True,
    scale_ratio: float = 0.56,
    out_path: str | Path | None = None,
    render_profile: str = "proxy",
    library_root: str | Path | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Animate a StudioLibrary character with beat bounce, lip-sync, blinks & optional live-action occlusion."""
    lib = StudioLibrary(library_root)
    cid = slugify_id(str(character_id).removeprefix("studio://character/"))
    try:
        char_doc = lib.get("character", cid, resolve_paths=True)
    except FileNotFoundError as exc:
        raise StudioToolError("TARGET_NOT_FOUND", f"Karakter '{cid}' findes ikke i StudioLibrary.") from exc

    profile = normalize_render_profile(render_profile)
    eff_fps = min(15, int(fps)) if profile == "proxy" else max(12, min(30, int(fps)))
    if profile == "proxy" and max(width, height) > 960:
        r = 960.0 / float(max(width, height))
        eff_w = max(64, int(round(width * r)) // 2 * 2)
        eff_h = max(64, int(round(height * r)) // 2 * 2)
    else:
        eff_w = max(64, int(width) // 2 * 2)
        eff_h = max(64, int(height) // 2 * 2)

    dur = max(0.3, min(15.0, float(duration_sec)))
    n_frames = max(3, int(round(dur * eff_fps)))

    rig = char_doc.get("characterRig") or {}
    pose_bank = rig.get("poseBank") or char_doc.get("poseBank") or {}
    if isinstance(pose_bank, list):
        pose_map = {f"pose_{i}": p for i, p in enumerate(pose_bank)}
    else:
        pose_map = dict(pose_bank)

    def _load_pose(pname: str) -> Image.Image:
        ref = pose_map.get(pname) or pose_map.get("idle") or next(iter(pose_map.values()), None)
        if not ref:
            raise StudioToolError("INVALID_MEDIA", f"Karakter '{cid}' har ingen poseBank-billeder.")
        fp = Path(from_library_relative_path(str(ref), lib.root))
        with Image.open(fp) as im:
            return im.convert("RGBA")

    pose_imgs = {k: _load_pose(k) for k in ("idle", "talk", "bounce", "point", "celebrate") if k in pose_map}
    if not pose_imgs:
        pose_imgs["idle"] = _load_pose("idle")
    landmarks = rig.get("landmarks") or {}

    cues: list[dict[str, Any]] = list(lipsync_cues or [])
    lipsync_engine = "provided" if cues else "none"
    if not cues and audio_path:
        ap = Path(audio_path).expanduser().resolve()
        if not ap.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"Lydfil findes ikke: {ap}")
        ls = analyze_lipsync(str(ap), fps=eff_fps)
        cues = list(ls.get("cues") or [])
        lipsync_engine = str(ls.get("engine") or "numpy-spectral")

    anchor_doc: dict[str, Any] | None = None
    if motion_anchor_id:
        astore = MotionAnchorStore(lib.root)
        anchor_doc = astore.load(motion_anchor_id, resolve_paths=True)

    bg_frames: list[Path] = []
    sample_indices = sorted({0, n_frames // 2, n_frames - 1})
    contact_frames: dict[int, Image.Image] = {}

    with tempfile.TemporaryDirectory(prefix="cel_char_anim_") as td:
        td_path = Path(td)
        if background_video:
            bp = Path(background_video).expanduser().resolve()
            if not bp.is_file():
                raise StudioToolError("TARGET_NOT_FOUND", f"Baggrundsvideo findes ikke: {bp}")
            bg_frames = _extract_bg_frames(bp, td_path / "bg", eff_fps, n_frames, (eff_w, eff_h))

        out_frames_dir = td_path / "out"
        out_frames_dir.mkdir(parents=True, exist_ok=True)
        occluded_ratios: list[float] = []
        base_h = max(48, int(round(eff_h * max(0.15, min(0.95, float(scale_ratio))))))

        for i in range(n_frames):
            t_sec = i / float(eff_fps)
            t_ms = t_sec * 1000.0
            pulse = _eval_beat_pulse(beat_map, t_sec)
            viseme = pick_viseme_at(cues, t_ms) if cues else "X"
            speaking = viseme not in ("X", "A")
            blink_amt = is_blinking_at(t_ms)

            if acting_preset == "celebrate" or pulse > 0.62:
                pk = "celebrate" if "celebrate" in pose_imgs else "idle"
            elif pulse > 0.25:
                pk = "bounce" if "bounce" in pose_imgs else "idle"
            elif speaking and "talk" in pose_imgs:
                pk = "talk"
            else:
                pk = "idle"
            sp_src = pose_imgs.get(pk) or next(iter(pose_imgs.values()))

            # Scale sprite to target canvas height with organic squash/stretch
            aspect = sp_src.size[0] / max(1.0, float(sp_src.size[1]))
            breath = 1.0 + 0.015 * math.sin(2.0 * math.pi * 0.45 * t_sec)
            sx = breath * (1.0 + pulse * 0.055)
            sy = breath * (1.0 - pulse * 0.045)
            tw = max(16, int(round(base_h * aspect * sx)))
            th = max(16, int(round(base_h * sy)))
            sp = sp_src.resize((tw, th), Image.Resampling.BILINEAR)

            # Overlay dynamic lip-sync mouth & blink at normalized character landmarks
            mouth_norm = landmarks.get("mouth") or [0.5, 0.30]
            eyes_norm = landmarks.get("eyes") or [0.5, 0.22]
            if cues:
                mouth_im = draw_vector_mouth(viseme, size=max(18, int(round(tw * 0.20))))
                mx = int(round(float(mouth_norm[0]) * tw - mouth_im.size[0] * 0.5))
                my = int(round(float(mouth_norm[1]) * th - mouth_im.size[1] * 0.5))
                sp.alpha_composite(mouth_im, (mx, my))
            if blink_amt > 0.15:
                blink_im = draw_vector_blink(blink_amt, width=max(24, int(round(tw * 0.28))))
                ex = int(round(float(eyes_norm[0]) * tw - blink_im.size[0] * 0.5))
                ey = int(round(float(eyes_norm[1]) * th - blink_im.size[1] * 0.5))
                sp.alpha_composite(blink_im, (ex, ey))

            # Background plate or clean dark studio backdrop
            if bg_frames:
                bg_p = bg_frames[min(i, len(bg_frames) - 1)]
                with Image.open(bg_p) as bim:
                    plate = bim.convert("RGB")
                if anchor_doc is not None:
                    eff_anchor = dict(anchor_doc)
                    lw_cfg = dict(eff_anchor.get("lightWrap") or {})
                    if not match_lighting:
                        lw_cfg["matchLighting"] = False
                        eff_anchor["lightWrap"] = lw_cfg
                    comp_rgb, meta = composite_anchored_layer(plate, sp, eff_anchor, t_sec)
                    occluded_ratios.append(float(meta.get("occludedPixelRatio", 0.0)))
                    frame_rgb = comp_rgb
                else:
                    cx = eff_w * 0.5
                    gy = eff_h * 0.88 - pulse * 14.0
                    if match_lighting:
                        sp = match_layer_lighting(sp, plate, (cx, gy - th * 0.45), {"enabled": True, "strength": 0.38, "blackMatch": 0.45})
                    canvas = plate.convert("RGBA")
                    if contact_shadow:
                        _draw_contact_shadow(canvas, cx, eff_h * 0.89, tw)
                    canvas.alpha_composite(sp, (int(round(cx - tw * 0.5)), int(round(gy - th))))
                    frame_rgb = canvas.convert("RGB")
            else:
                canvas = Image.new("RGBA", (eff_w, eff_h), (26, 28, 34, 255))
                cx = eff_w * 0.5
                gy = eff_h * 0.86 - pulse * 16.0
                if contact_shadow:
                    _draw_contact_shadow(canvas, cx, eff_h * 0.87, tw, opacity=0.42)
                canvas.alpha_composite(sp, (int(round(cx - tw * 0.5)), int(round(gy - th))))
                frame_rgb = canvas.convert("RGB")

            if out_path:
                frame_rgb.save(out_frames_dir / f"f_{i:04d}.png")
            if i in sample_indices:
                contact_frames[i] = frame_rgb.copy()

        resolved_out: str | None = None
        if out_path:
            op = Path(out_path).expanduser().resolve()
            op.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(eff_fps),
                "-i", str(out_frames_dir / "f_%04d.png"),
            ]
            if audio_path and Path(audio_path).is_file():
                cmd += ["-i", str(Path(audio_path).resolve()), "-shortest", "-c:a", "aac", "-b:a", "128k"]
            cmd += [
                "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(op),
            ]
            subprocess.run(cmd, check=True)
            resolved_out = str(op)

    # Assemble 3-frame contact sheet
    cell_w = 360
    cell_h = max(180, int(round(cell_w * (eff_h / max(1.0, float(eff_w))))))
    sheet = Image.new("RGB", (cell_w * len(sample_indices), cell_h + 44), (20, 22, 26))
    dr = ImageDraw.Draw(sheet)
    font = _load_font(14)
    for col, fidx in enumerate(sample_indices):
        fr = contact_frames.get(fidx)
        if fr is not None:
            sheet.paste(fr.resize((cell_w - 8, cell_h - 8), Image.Resampling.BILINEAR), (col * cell_w + 4, 38))
        dr.text((col * cell_w + 10, 12), f"f={fidx} · {fidx / eff_fps:.2f}s", fill=(238, 240, 245), font=font)

    return (
        {
            "characterId": cid,
            "renderProfile": profile,
            "width": eff_w,
            "height": eff_h,
            "fps": eff_fps,
            "frameCount": n_frames,
            "durationSec": round(n_frames / float(eff_fps), 3),
            "lipsyncEngine": lipsync_engine,
            "visemeCount": len(cues),
            "motionAnchorId": anchor_doc["id"] if anchor_doc else None,
            "meanOccludedRatio": round(sum(occluded_ratios) / len(occluded_ratios), 4) if occluded_ratios else 0.0,
            "outPath": resolved_out,
            "hasBackgroundVideo": bool(bg_frames),
        },
        sheet,
    )


def mcp_character_studio(args: dict[str, Any], root: str | Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    """Unified MCP dispatcher for character_studio tool (ok_envelope / err_envelope)."""
    action = str(args.get("action") or "list").strip().lower()
    lib_root = args.get("libraryRoot")
    try:
        lib = StudioLibrary(lib_root)
        if action == "list":
            items = lib.list_assets("character", query=args.get("query"), resolve_paths=bool(args.get("resolvePaths", False)))
            return ok_envelope({"count": len(items), "characters": items}), None
        if action == "get":
            cid = str(args.get("characterId") or "").strip()
            if not cid:
                raise StudioToolError("INVALID_ARGUMENTS", "characterId er påkrævet for action='get'.")
            doc = lib.get("character", slugify_id(cid.removeprefix("studio://character/")), resolve_paths=bool(args.get("resolvePaths", True)))
            return ok_envelope({"character": doc}), None
        if action == "delete":
            cid = str(args.get("characterId") or "").strip()
            if not cid:
                raise StudioToolError("INVALID_ARGUMENTS", "characterId er påkrævet for action='delete'.")
            ok = lib.delete("character", slugify_id(cid.removeprefix("studio://character/")))
            return ok_envelope({"deleted": ok, "characterId": cid}), None
        if action == "preview":
            cid = str(args.get("characterId") or "").strip()
            if not cid:
                raise StudioToolError("INVALID_ARGUMENTS", "characterId er påkrævet for action='preview'.")
            doc = lib.get("character", slugify_id(cid.removeprefix("studio://character/")), resolve_paths=True)
            sheet = render_character_preview_sheet(doc, library_root=lib.root)
            return ok_envelope({"characterId": doc["id"], "uri": f"studio://character/{doc['id']}"}), sheet
        if action == "create":
            cid = str(args.get("characterId") or "").strip()
            photos = args.get("photoPaths") or []
            if not cid or not photos:
                raise StudioToolError("INVALID_ARGUMENTS", "characterId og photoPaths (1-3) er påkrævet for action='create'.")
            data, sheet = create_character_from_photos(
                cid,
                photos,
                style=str(args.get("style") or "editorial_ink"),
                name=args.get("name"),
                wardrobe_refs=args.get("wardrobeRefs"),
                library_root=lib.root,
            )
            return ok_envelope(data), sheet
        if action == "animate":
            cid = str(args.get("characterId") or "").strip()
            if not cid:
                raise StudioToolError("INVALID_ARGUMENTS", "characterId er påkrævet for action='animate'.")
            data, sheet = animate_character_clip(
                cid,
                duration_sec=float(args.get("durationSec", 2.0)),
                fps=int(args.get("fps", 24)),
                width=int(args.get("width", 720)),
                height=int(args.get("height", 1280)),
                acting_preset=str(args.get("actingPreset") or "hero_talk_cycle"),
                beat_map=args.get("beatMap"),
                audio_path=args.get("audioPath"),
                lipsync_cues=args.get("lipsyncCues"),
                background_video=args.get("backgroundVideo"),
                motion_anchor_id=args.get("motionAnchorId"),
                match_lighting=bool(args.get("matchLighting", True)),
                contact_shadow=bool(args.get("contactShadow", True)),
                scale_ratio=float(args.get("scaleRatio", 0.56)),
                out_path=args.get("outPath"),
                render_profile=str(args.get("renderProfile") or "proxy"),
                library_root=lib.root,
            )
            return ok_envelope(data), sheet
        raise StudioToolError("INVALID_ARGUMENTS", f"Ukendt action '{action}'.")
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except FileNotFoundError as exc:
        return err_envelope("TARGET_NOT_FOUND", str(exc)), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
