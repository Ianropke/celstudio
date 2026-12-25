"""Server-side preview & deterministic MP4 renderer for CelStudio (Pillow + NumPy + FFmpeg).

Supports multiplane parallax, keyframes (easing + parabolic arc), steppedFps ("On 2s/3s"),
loopPhaseOffset, timed parenting, focal-point camera zoom, Sunlit Spider-Verse grading,
CMYK 808 misregistration, speed lines, comic bubbles/SFX, vector TIME cover, Easter egg toggling,
match-cut transitions, and deterministic 30 fps H.264 MP4 rendering.
"""

import collections
import concurrent.futures
import hashlib
import io
import json
import math
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from engine.audio_mix import build_film_audio_mix
from engine.beat_fx import evaluate_beat_triggers
from engine.direction import evaluate_beat_context, normalize_render_profile, resolve_render_target
from engine.layouts import apply_shape_mask, draw_graphic_frame, draw_interlude_card, render_shape_mask
from engine.materials import (
    apply_digital_glitch,
    apply_material_morph,
    apply_material_stack,
    render_graphic_backdrop,
    stack_is_time_varying,
)
from engine.web_overlay import render_web_overlay_frame, render_web_overlay_sequence
from engine.compositor import (
    SPLIT_TONE_PRESETS,
    apply_depth_of_field,
    apply_global_film_grade,
    apply_visual_glue,
    compute_handheld_drift,
    draw_contact_shadow,
    render_ambient_particles,
)


def _film_grade_requires_cpu(fg_cfg) -> bool:
    """Return True when filmGrade uses split-tone, bloom, custom tint/brightness, or forceCpuGrade."""
    if not isinstance(fg_cfg, dict) or fg_cfg.get("enabled", True) is False:
        return False
    preset = str(fg_cfg.get("preset", "")).lower()
    if preset in SPLIT_TONE_PRESETS:
        return True
    for k in ("shadowTint", "highlightTint", "tint", "bloom", "brightness", "shadowLift", "forceCpuGrade"):
        val = fg_cfg.get(k)
        if val is not None and val is not False and val != 0 and val != 0.0:
            if k == "brightness" and abs(float(val) - 1.0) <= 0.005:
                continue
            return True
    return False
from engine.gpu_compositor import get_metal_client, get_metal_info
from engine.lipsync import draw_vector_blink, draw_vector_mouth, is_blinking_at, pick_viseme_at
from engine.mixed_media import apply_occlusion_mask, match_layer_lighting
from engine.motion import (
    apply_directional_motion_blur,
    apply_line_boil,
    compute_breathing,
    compute_foot_locked_ms,
    compute_layer_velocity,
    eval_ease,
    eval_keyframes_v8,
)
from engine.neural_depth import apply_depth_aware_bokeh, render_depth_parallax_frame
from engine.rig_landmarks import resolve_layer_anchor_world
from engine.studio_fabric import (
    evict_lru_dir_cache,
    recommended_render_workers,
    resolve_library_uri,
    validate_fps,
)
from engine.sketch_fusion import (
    apply_paper_texture_overlay,
    apply_scrapbook_frame,
    apply_watercolor_bleed_mask,
    blend_rgba,
    draw_editorial_title_card,
    draw_ink_path_layer,
    get_paper_tile_rgb,
    get_watercolor_bleed_noise,
    stylize_photo_watercolor,
)
from engine.subtitles import draw_subtitle_overlay
from engine.vector_graphics import render_vector_overlay
from engine.video_matte import load_matte_manifest, pick_matte_frame_path
from engine.spiderverse import (
    PALETTE,
    apply_cmyk_split,
    apply_spiderverse_grade,
    draw_comic_bubble,
    draw_ink_speed_lines,
    get_font,
    render_time_cover_overlay,
)


def _font(size):
    return get_font("comic", size)


# ---------- Keyframes (mirrors scene.js) ----------
def _ease(t, kind):
    return eval_ease(t, kind)


def eval_keyframes(kfs, t, defaults):
    if kfs and any(isinstance(kf, dict) and "t" not in kf and ("tMs" in kf or "t_ms" in kf) for kf in kfs):
        kfs = [
            ({**kf, "t": kf.get("tMs", kf.get("t_ms", 0))} if isinstance(kf, dict) and "t" not in kf else kf)
            for kf in kfs
        ]
    return eval_keyframes_v8(kfs, t, defaults)


def quantize_stepped_time(t_ms: float, stepped_fps: float | None) -> float:
    """Quantize layer time to e.g. 10-15 fps ('On 2s / On 3s') while camera remains 30 fps."""
    if not stepped_fps or stepped_fps <= 0:
        return float(t_ms)
    step = 1000.0 / float(stepped_fps)
    return math.floor(float(t_ms) / step) * step


def resolve_scene_take(scene: dict) -> dict:
    """Return an effective scene view merged with activeTake if `takes` is defined."""
    takes = scene.get("takes")
    if not isinstance(takes, dict) or not takes:
        return scene
    active_key = scene.get("activeTake") or "A"
    take_data = takes.get(active_key) or next(iter(takes.values()), None)
    if not isinstance(take_data, dict):
        return scene
    merged = dict(scene)
    for k in ("camera", "layers", "fx", "styleMode", "durationMs"):
        if k in take_data and take_data[k] is not None:
            merged[k] = take_data[k]
    return merged


def _layer_base(layer, t, sc):
    W, H = sc.get("width", 1280), sc.get("height", 720)
    tr = eval_keyframes(layer.get("keyframes"), t, {"x": W / 2, "y": H / 2, "scale": 1, "scaleX": 1, "scaleY": 1, "rot": 0, "opacity": 1.0})
    by = brot = 0.0
    bob = layer.get("bob") or {}
    if float(bob.get("amp") or 0) > 0:
        phase_off = float(layer.get("loopPhaseOffset") or 0) / 1000.0
        ph = ((t / 1000.0) + phase_off) * (float(bob.get("freq") or 1.6))
        by = math.sin(ph) * float(bob["amp"])
        brot = math.cos(ph * 0.82) * float(bob.get("rotAmp") or float(bob["amp"]) * 0.22)
    bx, by_s = compute_breathing(t, layer.get("breathing"))
    sx = float(tr.get("scaleX", 1.0)) * bx
    sy = float(tr.get("scaleY", 1.0)) * by_s
    return {
        "x": tr["x"],
        "y": tr["y"] + by,
        "scale": tr["scale"],
        "scaleX": sx,
        "scaleY": sy,
        "rot": (tr.get("rot") or 0) + brot,
        "opacity": float(tr.get("opacity", 1.0)),
    }


def _layer_world(layer, t, sc, depth=0):
    own = _layer_base(layer, t, sc)
    par = layer.get("parent") or {}
    if not par.get("layerId") or depth > 4 or t < float(par.get("startMs") or 0):
        return own
    p = next((l for l in sc.get("layers", []) if l["id"] == par["layerId"]), None)
    if not p or p["id"] == layer["id"]:
        return own
    t0 = float(par.get("startMs") or 0)
    p0 = _layer_world(p, t0, sc, depth + 1)
    pt = _layer_world(p, t, sc, depth + 1)
    d_scale = pt["scale"] / max(0.01, p0["scale"])
    d_rot_deg = pt["rot"] - p0["rot"]
    d_rot = math.radians(d_rot_deg)
    rx = (own["x"] - p0["x"]) * d_scale
    ry = (own["y"] - p0["y"]) * d_scale
    c, s = math.cos(d_rot), math.sin(d_rot)
    return {
        "x": pt["x"] + rx * c - ry * s,
        "y": pt["y"] + rx * s + ry * c,
        "scale": own["scale"] * d_scale,
        "scaleX": own.get("scaleX", 1.0),
        "scaleY": own.get("scaleY", 1.0),
        "rot": own["rot"] + d_rot_deg,
        "opacity": own.get("opacity", 1.0),
    }


# ---------- Affine placement ----------
def _mul(a, b):
    return (
        a[0] * b[0] + a[1] * b[3], a[0] * b[1] + a[1] * b[4], a[0] * b[2] + a[1] * b[5] + a[2],
        a[3] * b[0] + a[4] * b[3], a[3] * b[1] + a[4] * b[4], a[3] * b[2] + a[4] * b[5] + a[5],
    )


def _translate(x, y):
    return (1, 0, x, 0, 1, y)


def _scale(sx, sy):
    return (sx, 0, 0, 0, sy, 0)


def _rotate(deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return (c, -s, 0, s, c, 0)


def _invert(m):
    det = m[0] * m[4] - m[1] * m[3]
    if abs(det) < 1e-9:
        return None
    a, b, tx, c, d, ty = m
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, -(ia * tx + ib * ty), ic, id_, -(ic * tx + id_ * ty))


def _blend_frame_echo_stack(
    frames_rgb: list[Image.Image],
    decay: float = 0.65,
    blend_mode: str = "screen",
) -> Image.Image:
    """Blend N chronological frames (frames_rgb[0] = current, frames_rgb[k] = k steps older) for Wong Kar-wai step-printing."""
    if not frames_rgb:
        raise ValueError("frames_rgb cannot be empty")
    if len(frames_rgb) == 1:
        return frames_rgb[0]
    d = max(0.1, min(0.95, float(decay)))
    mode = str(blend_mode or "screen").strip().lower()
    cur = np.asarray(frames_rgb[0].convert("RGB"), dtype=np.float32)

    if mode == "alpha":
        acc = cur.copy()
        w_sum = 1.0
        for k in range(1, len(frames_rgb)):
            wk = d ** k
            acc += np.asarray(frames_rgb[k].convert("RGB"), dtype=np.float32) * wk
            w_sum += wk
        return Image.fromarray(np.clip(acc / w_sum, 0, 255).astype(np.uint8), mode="RGB")

    if mode == "lighten":
        out = cur.copy()
        for k in range(1, len(frames_rgb)):
            wk = d ** k
            ghost = np.asarray(frames_rgb[k].convert("RGB"), dtype=np.float32) * wk
            out = np.maximum(out, ghost)
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGB")

    # "screen": luminous Wong Kar-wai neon trail blend
    base = cur / 255.0
    for k in range(1, len(frames_rgb)):
        wk = (d ** k) * 0.72
        ghost = (np.asarray(frames_rgb[k].convert("RGB"), dtype=np.float32) / 255.0) * wk
        base = 1.0 - (1.0 - base) * (1.0 - ghost)
    return Image.fromarray(np.clip(base * 255.0, 0, 255).astype(np.uint8), mode="RGB")


def _paste(canvas, sprite, m, alpha=1.0, pivot=(0.5, 0.5), occlusion_mask=None, blend_mode="normal", clip_rect=None):
    iw, ih = sprite.size
    px, py = float(pivot[0]), float(pivot[1])
    full = _mul(m, _translate(-iw * px, -ih * py))
    a, b, tx, c, d, ty = full
    cw, ch = canvas.size
    mode = (blend_mode or "normal").strip().lower()

    rx0, ry0, rx1, ry1 = 0, 0, cw, ch
    if clip_rect is not None and len(clip_rect) >= 4:
        rx0 = max(0, int(round(clip_rect[0])))
        ry0 = max(0, int(round(clip_rect[1])))
        rx1 = min(cw, int(round(clip_rect[2])))
        ry1 = min(ch, int(round(clip_rect[3])))
        if rx1 <= rx0 or ry1 <= ry0:
            return

    # Axis-aligned sub-pixel fast-path (no rotation, positive scale, full-coverage -> exact float box, zero 1px jitter)
    if abs(b) < 1e-4 and abs(c) < 1e-4 and a > 0.01 and d > 0.01 and occlusion_mask is None:
        dw = iw * a
        dh = ih * d
        cx0 = max(rx0, int(math.floor(tx)))
        cy0 = max(ry0, int(math.floor(ty)))
        cx1 = min(rx1, int(math.ceil(tx + dw)))
        cy1 = min(ry1, int(math.ceil(ty + dh)))
        if cx1 <= cx0 or cy1 <= cy0:
            return
        u0 = (cx0 - tx) / a
        v0 = (cy0 - ty) / d
        u1 = (cx1 - tx) / a
        v1 = (cy1 - ty) / d
        # Only use box-resize fast-path when destination rect maps cleanly inside sprite bounds
        if u0 >= 0.0 and v0 >= 0.0 and u1 <= float(iw) and v1 <= float(ih):
            sub = sprite.resize((cx1 - cx0, cy1 - cy0), resample=Image.Resampling.BILINEAR, box=(u0, v0, u1, v1))
            if alpha < 1.0:
                sub.putalpha(sub.getchannel("A").point(lambda v: int(v * alpha)))
            if mode == "normal":
                canvas.alpha_composite(sub, (cx0, cy0))
            else:
                patch = blend_rgba(canvas.crop((cx0, cy0, cx1, cy1)), sub, mode=mode)
                canvas.paste(patch, (cx0, cy0))
            return

    inv = _invert(full)
    if inv is None:
        return
    warped = sprite.transform(canvas.size, Image.AFFINE, inv, resample=Image.BILINEAR)
    if alpha < 1.0:
        a_ch = warped.getchannel("A").point(lambda v: int(v * alpha))
        warped.putalpha(a_ch)
    if occlusion_mask is not None:
        warped = apply_occlusion_mask(warped, occlusion_mask)
    if clip_rect is not None:
        sub_w = warped.crop((rx0, ry0, rx1, ry1))
        if mode != "normal":
            patch = blend_rgba(canvas.crop((rx0, ry0, rx1, ry1)), sub_w, mode=mode)
            canvas.paste(patch, (rx0, ry0))
        else:
            canvas.alpha_composite(sub_w, (rx0, ry0))
        return
    if mode != "normal":
        comp = blend_rgba(canvas, warped, mode=mode)
        canvas.paste(comp, (0, 0))
    else:
        canvas.alpha_composite(warped)


def _resolve_asset_path(root: str, scene_id: str, file_ref: str) -> str:
    """Resolve `studio://...`, scene-local assets/ path, workspace-relative (library/raw-media/scenes), or abs path."""
    if not file_ref:
        return ""
    if str(file_ref).startswith("studio://"):
        resolved = resolve_library_uri(str(file_ref))
        if resolved is not None:
            return str(resolved)
    if os.path.isabs(file_ref):
        return file_ref
    if file_ref.startswith(("library/", "raw-media/", "scenes/")):
        return os.path.join(root, file_ref)
    cand = os.path.join(root, "scenes", scene_id, "assets", file_ref)
    if os.path.exists(cand):
        return cand
    return os.path.join(root, "library", file_ref)


def _extract_video_frames(root: str, path: str, fps: int = 24, out_w: int = 1080, out_h: int = 1920) -> list[str]:
    """Extract and cache video frames locally in .video_cache keyed by file mtime/size/resolution."""
    if not path or not os.path.exists(path):
        return []
    fps = max(1, int(fps))
    out_w = max(2, int(out_w))
    out_h = max(2, int(out_h))
    st = os.stat(path)
    sig = hashlib.sha1(f"{path}:{st.st_size}:{int(st.st_mtime)}:{fps}:{out_w}x{out_h}".encode()).hexdigest()[:12]
    vcache_root = os.path.join(root, ".video_cache")
    cache_dir = os.path.join(vcache_root, f"{sig}_{out_w}x{out_h}_{fps}")
    done_flag = os.path.join(cache_dir, ".done")
    if not os.path.exists(done_flag):
        os.makedirs(cache_dir, exist_ok=True)
        for fn in os.listdir(cache_dir):
            if fn.endswith(".jpg"):
                try:
                    os.remove(os.path.join(cache_dir, fn))
                except OSError:
                    pass
        vf = f"fps={fps},scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h}"
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-i", path,
            "-vf", vf, "-q:v", "2", os.path.join(cache_dir, "frame_%05d.jpg"),
        ]
        subprocess.run(cmd, check=True)
        open(done_flag, "w").write("ok")
    else:
        try:
            os.utime(done_flag, None)
        except OSError:
            pass
    max_mb = max(64, int(os.environ.get("CELSTUDIO_VIDEO_CACHE_MAX_MB", "2048")))
    evict_lru_dir_cache(vcache_root, max_mb * 1024 * 1024)
    return [
        os.path.join(cache_dir, fn)
        for fn in sorted(os.listdir(cache_dir))
        if fn.startswith("frame_") and fn.endswith(".jpg")
    ]


def _extract_rgba_video_frames(root: str, path: str, fps: int = 24, out_w: int = 1080, out_h: int = 1920) -> list[str]:
    """Extract and cache RGBA PNG frames (preserving alpha, e.g. ProRes 4444) in .video_cache."""
    if not path or not os.path.exists(path):
        return []
    fps = max(1, int(fps))
    out_w = max(2, int(out_w))
    out_h = max(2, int(out_h))
    st = os.stat(path)
    sig = hashlib.sha1(f"rgba:{path}:{st.st_size}:{int(st.st_mtime)}:{fps}:{out_w}x{out_h}".encode()).hexdigest()[:12]
    vcache_root = os.path.join(root, ".video_cache")
    cache_dir = os.path.join(vcache_root, f"{sig}_rgba_{out_w}x{out_h}_{fps}")
    done_flag = os.path.join(cache_dir, ".done")
    if not os.path.exists(done_flag):
        os.makedirs(cache_dir, exist_ok=True)
        for fn in os.listdir(cache_dir):
            if fn.endswith(".png"):
                try:
                    os.remove(os.path.join(cache_dir, fn))
                except OSError:
                    pass
        vf = (
            f"fps={fps},scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
            f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2:color=0x00000000,format=rgba"
        )
        cmd = [
            "ffmpeg", "-y", "-v", "error", "-i", path,
            "-vf", vf, "-pix_fmt", "rgba", os.path.join(cache_dir, "frame_%05d.png"),
        ]
        subprocess.run(cmd, check=True)
        open(done_flag, "w").write("ok")
    else:
        try:
            os.utime(done_flag, None)
        except OSError:
            pass
    max_mb = max(64, int(os.environ.get("CELSTUDIO_VIDEO_CACHE_MAX_MB", "2048")))
    evict_lru_dir_cache(vcache_root, max_mb * 1024 * 1024)
    return [
        os.path.join(cache_dir, fn)
        for fn in sorted(os.listdir(cache_dir))
        if fn.startswith("frame_") and fn.endswith(".png")
    ]


# ---------- Scene renderer ----------
class SceneRenderer:
    def __init__(self, root, scene):
        self.root = root
        self.raw_sc = scene
        self.sc = resolve_scene_take(scene)
        self._img_cache = {}
        self._graded_cache = {}
        self._style_cache = {}
        self._material_cache = {}
        self._scrapbook_cache = {}
        self._dof_cache = {}
        self._matte_manifest_cache = {}
        self._act_cache = {}
        self._video_cache = {}
        self._echo_ring = collections.deque(maxlen=6)

    def _matte_frame(self, matte_dir: str, local_t_ms: float, loop: bool = True) -> Image.Image | None:
        if not matte_dir or not os.path.isdir(matte_dir):
            return None
        if matte_dir not in self._matte_manifest_cache:
            self._matte_manifest_cache[matte_dir] = load_matte_manifest(matte_dir)
        mf = self._matte_manifest_cache[matte_dir]
        mp = pick_matte_frame_path(matte_dir, mf, local_t_ms, loop=loop)
        if not mp:
            return None
        with Image.open(mp) as mi:
            return mi.convert("L")

    def _img(self, path, spiderverse_filter=False):
        if not path:
            return None
        key = (path, bool(spiderverse_filter))
        if key not in self._img_cache:
            if not os.path.exists(path):
                self._img_cache[key] = None
            else:
                with Image.open(path) as raw_im:
                    im = ImageOps.exif_transpose(raw_im).convert("RGBA")
                if spiderverse_filter:
                    im = apply_spiderverse_grade(im, halftone=0.20, grain=0.04, warm_boost=1.08)
                self._img_cache[key] = im
        return self._img_cache[key]

    def _stylized_plate(self, path: str, im_rgba: Image.Image, ink_strength: float, warmth: float) -> Image.Image:
        key = (path, im_rgba.size, round(float(ink_strength), 2), round(float(warmth), 2))
        if key not in self._style_cache:
            self._style_cache[key] = stylize_photo_watercolor(im_rgba, ink_strength=ink_strength, warmth=warmth)
        return self._style_cache[key]

    def _material_plate(
        self,
        cache_id: str | None,
        im_rgba: Image.Image,
        stack: list[dict],
        t_ms: float = 0.0,
        seed: int = 17,
        beat_ctx: dict | None = None,
    ) -> Image.Image:
        if not stack:
            return im_rgba
        if cache_id and not stack_is_time_varying(stack):
            key = (cache_id, im_rgba.size, json.dumps(stack, sort_keys=True))
            cached = self._material_cache.get(key)
            if cached is not None:
                return cached
            res = apply_material_stack(im_rgba, stack, t_ms=0.0, seed=seed, beat_ctx=beat_ctx)
            if len(self._material_cache) >= 12:
                # 8 GB Apple Silicon memory guardrail
                self._material_cache.pop(next(iter(self._material_cache)))
            self._material_cache[key] = res
            return res
        return apply_material_stack(im_rgba, stack, t_ms=t_ms, seed=seed, beat_ctx=beat_ctx)

    def _video_frames(self, path, fps=24, out_w=1080, out_h=1920):
        if not path or not os.path.exists(path):
            return []
        key = (path, max(1, int(fps)), max(2, int(out_w)), max(2, int(out_h)))
        if key not in self._video_cache:
            self._video_cache[key] = _extract_video_frames(self.root, path, fps=fps, out_w=out_w, out_h=out_h)
        return self._video_cache[key]

    def _rgba_sequence_frames(self, path_or_dir: str, fps: int = 24, out_w: int = 1080, out_h: int = 1920) -> list[str]:
        if not path_or_dir:
            return []
        key = ("rgba", path_or_dir, max(1, int(fps)), max(2, int(out_w)), max(2, int(out_h)))
        if key in self._video_cache:
            return self._video_cache[key]
        frames: list[str] = []
        if os.path.isdir(path_or_dir):
            frames = [
                os.path.join(path_or_dir, fn)
                for fn in sorted(os.listdir(path_or_dir))
                if fn.lower().endswith((".png", ".webp")) and not fn.startswith(".")
            ]
        elif "%" in path_or_dir:
            import glob as _glob
            pat = os.path.join(os.path.dirname(path_or_dir), "*.png")
            frames = sorted(_glob.glob(pat))
        elif os.path.isfile(path_or_dir):
            ext = os.path.splitext(path_or_dir)[1].lower()
            if ext in (".png", ".webp", ".jpg", ".jpeg"):
                frames = [path_or_dir]
            else:
                frames = _extract_rgba_video_frames(self.root, path_or_dir, fps=fps, out_w=out_w, out_h=out_h)
        self._video_cache[key] = frames
        return frames

    def _action(self, char_id, action_id, use_rife=True):
        key = (char_id, action_id, bool(use_rife))
        if key not in self._act_cache:
            adir = os.path.join(self.root, "library", char_id, "actions", action_id)
            p = os.path.join(adir, "action.json")
            if not os.path.exists(p):
                self._act_cache[key] = None
            else:
                adata = json.load(open(p, encoding="utf-8"))
                mp = os.path.join(adir, "frames_rife", "manifest.json")
                if use_rife and os.path.exists(mp):
                    try:
                        mf = json.load(open(mp, encoding="utf-8"))
                        if mf.get("frames"):
                            adata = {**adata, "frames": mf["frames"], "_usesRife": True}
                    except Exception:
                        pass
                self._act_cache[key] = adata
        return self._act_cache[key]

    @staticmethod
    def _pick_frame(adata, local_ms, speed, loop, phase_offset_ms=0.0):
        frames = [f for f in adata.get("frames", []) if f.get("enabled", True) is not False]
        if not frames:
            return None
        total = sum(float(f.get("durationMs") or 100) for f in frames)
        ms = max(0.0, (local_ms + float(phase_offset_ms or 0)) * float(speed or 1))
        ms = ms % total if loop and total > 0 else min(ms, max(0, total - 1))
        acc = 0.0
        for f in frames:
            acc += float(f.get("durationMs") or 100)
            if ms < acc:
                return f
        return frames[-1]

    def _is_post_grade_layer(self, layer: dict) -> bool:
        """Return True if a layer should composite after global filmGrade (preserving exact accent hexes)."""
        if "postGrade" in layer and layer["postGrade"] is not None:
            return bool(layer["postGrade"])
        typ = layer.get("type")
        if typ == "webOverlay":
            return True
        if typ == "vectorOverlay":
            return str(layer.get("preset") or "time_cover").lower() in ("svg", "diagram", "editorial_caption", "web_overlay")
        if typ == "subtitle":
            return str(layer.get("style") or "").lower() == "nordic_editorial"
        return False

    def render(self, t, out_w=None, use_camera=True, show_easter_eggs=True, gpu_accel=True, show_subtitles=True, hide_layer_ids=None, hide_roles=None, _apply_scene_echo=True, *, out_h=None, render_profile="master", target_fps=None):
        sc = self.sc
        eff_profile = normalize_render_profile(render_profile)
        fx_top = sc.get("fx") or {}
        echo_cfg = fx_top.get("frameEcho")
        if _apply_scene_echo and isinstance(echo_cfg, dict) and echo_cfg.get("enabled", True) is not False:
            n_echo = max(2, min(6, int(echo_cfg.get("frames", 4))))
            decay = float(echo_cfg.get("decay", 0.65))
            bm = str(echo_cfg.get("blendMode", echo_cfg.get("blend_mode", "screen"))).strip().lower()
            fps_sc = max(1.0, float(sc.get("fps") or 30.0))
            step_ms = float(echo_cfg.get("stepMs", echo_cfg.get("step_ms", (1000.0 / fps_sc) * max(1, int(echo_cfg.get("stepFrames", echo_cfg.get("step_frames", 2)))))))

            base_cur = self.render(
                t, out_w=out_w, use_camera=use_camera, show_easter_eggs=show_easter_eggs,
                gpu_accel=gpu_accel, show_subtitles=show_subtitles,
                hide_layer_ids=hide_layer_ids, hide_roles=hide_roles, _apply_scene_echo=False,
                out_h=out_h, render_profile=eff_profile, target_fps=target_fps,
            )
            # Reuse bounded ring buffer when stepping sequentially; otherwise sample prior timestamps deterministically
            hist_frames: list[Image.Image] = [base_cur]
            can_use_ring = (
                len(self._echo_ring) > 0
                and self._echo_ring[-1][0] < float(t)
                and (float(t) - self._echo_ring[-1][0]) <= step_ms * 1.5
                and self._echo_ring[-1][1].size == base_cur.size
            )
            if can_use_ring:
                for _, prev_im in reversed(self._echo_ring):
                    hist_frames.append(prev_im)
                    if len(hist_frames) >= n_echo:
                        break
            else:
                self._echo_ring.clear()
                for k_step in range(1, n_echo):
                    tk = max(0.0, float(t) - k_step * step_ms)
                    if tk < float(t) - 1.0:
                        hist_frames.append(
                            self.render(
                                tk, out_w=out_w, use_camera=use_camera, show_easter_eggs=show_easter_eggs,
                                gpu_accel=gpu_accel, show_subtitles=show_subtitles,
                                hide_layer_ids=hide_layer_ids, hide_roles=hide_roles, _apply_scene_echo=False,
                                out_h=out_h, render_profile=eff_profile, target_fps=target_fps,
                            )
                        )
            self._echo_ring.append((float(t), base_cur))
            return _blend_frame_echo_stack(hist_frames, decay=decay, blend_mode=bm)

        W, H = int(sc.get("width", 1280)), int(sc.get("height", 720))
        out_w = out_w or W
        k = out_w / W
        out_h_px = int(out_h) if out_h is not None else max(1, int(round(H * k)))
        style_mode = sc.get("styleMode", "spiderverse" if sc.get("aspect") == "9:16" else "classic")
        is_realism = style_mode == "realism"

        bg_rgba = (24, 24, 28, 255) if is_realism else ((255, 246, 229, 255) if style_mode == "spiderverse" else (13, 21, 34, 255))
        canvas = Image.new("RGBA", (int(round(W * k)), out_h_px), bg_rgba)

        cam_cfg = sc.get("camera") or {}
        cam = eval_keyframes(
            cam_cfg.get("keyframes"),
            t,
            {"x": 0, "y": 0, "zoom": 1.0, "focalX": cam_cfg.get("focalX", 0.5), "focalY": cam_cfg.get("focalY", 0.5)},
        ) if use_camera else {"x": 0, "y": 0, "zoom": 1.0, "focalX": 0.5, "focalY": 0.5}

        fx = sc.get("fx") or {}
        bass_pulse_amt = 0.0
        shake_dx = shake_dy = cam_rot_deg = 0.0
        cmyk_offset = 0
        invert_amount = 0.0
        speed_lines_amt = 0.0
        dof_cfg = fx.get("dof") if use_camera else None

        beat_map_ctx = sc.get("beatContextMap")
        shot_beat_offset_ms = float(sc.get("beatStartMs") or 0.0) - float(sc.get("handlePreMs") or 0.0)
        beat_ctx = evaluate_beat_context(beat_map_ctx, max(0.0, (shot_beat_offset_ms + float(t)) / 1000.0)) if beat_map_ctx else None

        # Generic composable beat triggers (works in every styleMode)
        trig_state = evaluate_beat_triggers(
            fx.get("beatTriggers"),
            fx.get("beatEventsMs"),
            float(t),
            fps=float(sc.get("fps") or 30.0),
        )
        if use_camera:
            bass_pulse_amt += float(trig_state.get("scale_pop_add") or 0.0)
            shake_dx += float(trig_state.get("shake_dx") or 0.0)
            shake_dy += float(trig_state.get("shake_dy") or 0.0)
            cmyk_offset = max(cmyk_offset, int(trig_state.get("rgb_shift_px") or 0))
            invert_amount = max(invert_amount, float(trig_state.get("invert_amount") or 0.0))
            speed_lines_amt = max(speed_lines_amt, float(trig_state.get("speed_lines") or 0.0))

        if use_camera and fx.get("handheld"):
            hdx, hdy, hrot = compute_handheld_drift(t, fx.get("handheld"))
            shake_dx += hdx
            shake_dy += hdy
            cam_rot_deg += hrot

        if not is_realism and use_camera:
            # Beat-synced bass pulse (decaying bounce on beat hits)
            bp = float(fx.get("bassPulse") or 0)
            beat_hits = fx.get("beatHitMs") or fx.get("cmykHitMs") or []
            if bp > 0 and beat_hits:
                for hb in beat_hits:
                    dt = t - float(hb)
                    if 0 <= dt < 200:
                        bass_pulse_amt = max(bass_pulse_amt, bp * (1.0 - dt / 200.0))
            # 3-frame CMYK misregistration (~100ms window around hit)
            for hb in fx.get("cmykHitMs") or []:
                dt = t - float(hb)
                if 0 <= dt < 105:
                    cmyk_offset = max(cmyk_offset, int(round(12 * (1.0 - dt / 105.0))))
                    break
            # Camera shake hits
            for sh in fx.get("shakeHits") or []:
                dt = t - float(sh.get("t", -999))
                dur = float(sh.get("durationMs", 220))
                if 0 <= dt < dur:
                    amp = float(sh.get("amp", 14)) * (1.0 - dt / dur)
                    shake_dx += math.sin(dt * 0.27) * amp
                    shake_dy += math.cos(dt * 0.34) * amp * 0.75
            speed_lines_amt = max(speed_lines_amt, float(fx.get("speedLines") or 0))

        piv_x = W * float(cam.get("focalX", 0.5))
        piv_y = H * float(cam.get("focalY", 0.5))

        # Draw speed lines BEFORE vectorOverlay so TIME cover typography stays razor-sharp!
        speed_lines_drawn = False
        ddof = fx.get("depthDof")
        depth_im = None
        if isinstance(ddof, dict) and ddof.get("depthMap") and float(ddof.get("blurRadius", 0)) > 0.25:
            depth_im = self._img(_resolve_asset_path(self.root, sc["id"], ddof["depthMap"]))
        HUD_TYPES = ("subtitle", "titleCard", "bubble", "vectorOverlay", "webOverlay")

        hide_ids_set = {str(x) for x in (hide_layer_ids or ())}
        hide_roles_set = {str(x) for x in (hide_roles or ())}

        def _render_layer(layer: dict) -> None:
            nonlocal canvas, speed_lines_drawn
            if layer.get("visible") is False:
                return
            if hide_ids_set and str(layer.get("id") or "") in hide_ids_set:
                return
            if hide_roles_set and str(layer.get("role") or "") in hide_roles_set:
                return
            if not show_easter_eggs and layer.get("role") == "easterEgg":
                return
            if not show_subtitles and (
                layer.get("type") == "subtitle"
                or (
                    layer.get("type") == "vectorOverlay"
                    and (str(layer.get("preset") or "").lower() == "editorial_caption" or layer.get("role") == "caption")
                )
            ):
                return
            if layer.get("inMs") is not None and t < float(layer["inMs"]):
                return
            if layer.get("outMs") is not None and t > float(layer["outMs"]):
                return

            if not is_realism and not speed_lines_drawn and speed_lines_amt > 0.01 and layer.get("type") == "vectorOverlay":
                step_seed = int(quantize_stepped_time(t, 12) // 80)
                canvas = draw_ink_speed_lines(
                    canvas,
                    intensity=speed_lines_amt,
                    seed=step_seed,
                    focal_x=float(cam.get("focalX", 0.5)),
                    focal_y=float(cam.get("focalY", 0.5)),
                )
                speed_lines_drawn = True

            vg_cfg = fx.get("visualGlue") or sc.get("visual_glue")
            vg_fps = float(vg_cfg["target_fps"]) if (isinstance(vg_cfg, dict) and vg_cfg.get("target_fps")) else None
            eff_sc_fps = float(target_fps or sc.get("fps") or 30.0)
            stepped = layer.get("steppedFps")
            if stepped and not is_realism:
                t_layer = quantize_stepped_time(t, stepped)
            elif vg_fps and vg_fps > 0.0 and vg_fps < eff_sc_fps - 0.1 and not self._is_post_grade_layer(layer):
                t_layer = quantize_stepped_time(t, vg_fps)
            else:
                t_layer = float(t)

            p = float(layer.get("parallax", 1.0))
            tr = _layer_world(layer, t_layer, sc)
            eff_zoom = float(cam["zoom"]) + bass_pulse_amt * (0.4 + 0.6 * p)
            z = 1.0 + (eff_zoom - 1.0) * (0.45 + 0.55 * p)

            m = _scale(k, k)
            m = _mul(m, _translate(piv_x + shake_dx * p, piv_y + shake_dy * p))
            if abs(cam_rot_deg) > 0.005:
                m = _mul(m, _rotate(cam_rot_deg * p))
            m = _mul(m, _scale(z, z))
            m = _mul(m, _translate(-piv_x - cam["x"] * p, -piv_y - cam["y"] * p))
            m = _mul(m, _translate(tr["x"], tr["y"]))
            m = _mul(m, _rotate(tr.get("rot") or 0))
            sx_flip = (-1 if layer.get("flipX") else 1) * tr["scale"] * tr.get("scaleX", 1.0)
            sy_val = tr["scale"] * tr.get("scaleY", 1.0)
            m = _mul(m, _scale(sx_flip, sy_val))

            pivot = (float(layer.get("pivotX", 0.5)), float(layer.get("pivotY", 0.5)))
            opacity = max(0.0, min(1.0, float(layer.get("opacity", 1.0)) * float(tr.get("opacity", 1.0))))
            typ = layer.get("type")
            blend_mode = str(layer.get("blendMode") or "normal")
            raw_cr = layer.get("clipRect")
            clip_rect = [float(v) * k for v in raw_cr[:4]] if isinstance(raw_cr, (list, tuple)) and len(raw_cr) >= 4 else None
            occ_mask = None
            if layer.get("occlusionMatteDir"):
                mdir = _resolve_asset_path(self.root, sc["id"], layer["occlusionMatteDir"])
                in_m = float(layer.get("matteInMs") if layer.get("matteInMs") is not None else (layer.get("inMs") or 0.0))
                occ_mask = self._matte_frame(mdir, max(0.0, t_layer - in_m), loop=bool(layer.get("matteLoop", True)))
            elif layer.get("occlusionMask"):
                occ_mask = self._img(_resolve_asset_path(self.root, sc["id"], layer["occlusionMask"]))

            def _apply_photo_fusion_fx(sp: Image.Image, src_path: str | None = None, allow_live_match: bool = False) -> Image.Image:
                if sp is None:
                    return None
                # Composable material stack + optional beat/time material morph
                mat_stack = layer.get("materials")
                mat_target = str(layer.get("materialTarget") or "").strip().lower()
                swap_info = (trig_state.get("material_swaps") or {}).get(mat_target) if mat_target else None
                morph_cfg = layer.get("materialMorph")
                if mat_stack or swap_info or morph_cfg:
                    l_seed = abs(hash(str(layer.get("id") or "layer"))) % 997
                    base_mat = (
                        self._material_plate(src_path, sp, mat_stack, t_ms=t_layer, seed=l_seed, beat_ctx=beat_ctx)
                        if mat_stack
                        else sp
                    )
                    if swap_info and swap_info.get("active"):
                        alt_stack = swap_info.get("alt_materials") or [{"op": "photo"}]
                        alt_mat = self._material_plate(
                            f"{src_path}#alt" if src_path else None,
                            sp,
                            alt_stack,
                            t_ms=t_layer,
                            seed=l_seed + 5,
                            beat_ctx=beat_ctx,
                        )
                        sp = apply_material_morph(
                            base_mat,
                            alt_mat,
                            float(swap_info.get("progress", 1.0)),
                            mode=str(swap_info.get("mode", "blend")),
                            seed=l_seed,
                        )
                    elif isinstance(morph_cfg, dict) and morph_cfg.get("to_materials"):
                        ms0 = float(morph_cfg.get("start_ms", layer.get("inMs") or 0.0))
                        ms1 = float(morph_cfg.get("end_ms", sc.get("durationMs") or (ms0 + 1500.0)))
                        u_m = 1.0 if ms1 <= ms0 else max(0.0, min(1.0, (t_layer - ms0) / (ms1 - ms0)))
                        u_ease = u_m * u_m * (3.0 - 2.0 * u_m)
                        alt_mat = self._material_plate(
                            f"{src_path}#morph" if src_path else None,
                            sp,
                            morph_cfg["to_materials"],
                            t_ms=t_layer,
                            seed=l_seed + 11,
                            beat_ctx=beat_ctx,
                        )
                        sp = apply_material_morph(
                            base_mat,
                            alt_mat,
                            u_ease,
                            mode=str(morph_cfg.get("mode", "torn_bleed")),
                            seed=l_seed,
                        )
                    else:
                        sp = base_mat
                ps_cfg = layer.get("photoStyle")
                if ps_cfg and not is_realism:
                    if isinstance(ps_cfg, (int, float)):
                        style_u = max(0.0, min(1.0, float(ps_cfg)))
                        ink_s, warmth = 0.65, 0.16
                    else:
                        s0 = float(ps_cfg.get("fromStrength", 1.0))
                        s1 = float(ps_cfg.get("toStrength", 0.0))
                        t_s = float(ps_cfg.get("startMs", layer.get("inMs") or 0.0))
                        t_e = float(ps_cfg.get("endMs", sc.get("durationMs") or (t_s + 2000.0)))
                        u = 1.0 if t_e <= t_s else max(0.0, min(1.0, (t_layer - t_s) / (t_e - t_s)))
                        ease_u = u * u * (3.0 - 2.0 * u)
                        style_u = max(0.0, min(1.0, s0 + (s1 - s0) * ease_u))
                        ink_s = float(ps_cfg.get("inkStrength", 0.65))
                        warmth = float(ps_cfg.get("warmth", 0.16))
                    if style_u > 0.02:
                        st_plate = self._stylized_plate(src_path or f"dyn:{id(sp)}", sp, ink_s, warmth) if src_path else stylize_photo_watercolor(sp, ink_strength=ink_s, warmth=warmth)
                        if style_u >= 0.98:
                            sp = st_plate
                        else:
                            sp = Image.blend(sp.convert("RGBA"), st_plate.convert("RGBA"), style_u)
                sb_cfg = layer.get("scrapbookFrame")
                if sb_cfg:
                    sb_key = (src_path, sp.size, json.dumps(sb_cfg, sort_keys=True)) if src_path else None
                    if sb_key and sb_key in self._scrapbook_cache:
                        sp = self._scrapbook_cache[sb_key]
                    else:
                        sp = apply_scrapbook_frame(sp, sb_cfg)
                        if sb_key:
                            self._scrapbook_cache[sb_key] = sp
                wm_cfg = layer.get("watercolorMask")
                if wm_cfg and not is_realism:
                    wm_mode = str(wm_cfg.get("mode", "torn"))
                    prog = 1.0
                    if wm_mode == "reveal":
                        ws = float(wm_cfg.get("startMs", layer.get("inMs") or 0.0))
                        we = float(wm_cfg.get("endMs", ws + 1200.0))
                        prog = 1.0 if we <= ws else max(0.0, min(1.0, (t_layer - ws) / (we - ws)))
                    sp = apply_watercolor_bleed_mask(
                        sp,
                        progress=prog,
                        mode=wm_mode,
                        edge_softness=float(wm_cfg.get("edgeSoftness", 0.14)),
                        water_bloom=float(wm_cfg.get("waterBloom", 0.24)),
                        seed=int(wm_cfg.get("seed", 17)),
                        border_inset=float(wm_cfg.get("borderInset", 0.045)),
                    )
                return _post_fx_sprite(sp, allow_live_match=allow_live_match)

            def _post_fx_sprite(sp: Image.Image, smear_force: tuple[float, float] | None = None, allow_live_match: bool = False) -> Image.Image:
                if sp is None:
                    return None
                boil_cfg = layer.get("lineBoil")
                if boil_cfg and not is_realism:
                    if isinstance(boil_cfg, bool):
                        sp = apply_line_boil(sp, t_layer, amp=1.6, fps=8.0, seed=hash(layer.get("id", "")) % 97)
                    else:
                        sp = apply_line_boil(
                            sp, t_layer,
                            amp=float(boil_cfg.get("amp", 1.6)),
                            fps=float(boil_cfg.get("fps", 8.0)),
                            seed=int(boil_cfg.get("seed", hash(layer.get("id", "")) % 97)),
                        )
                mb_cfg = layer.get("motionBlur")
                if mb_cfg or smear_force:
                    vx, vy = smear_force if smear_force else compute_layer_velocity(layer, t_layer, sc)
                    strength = float(mb_cfg.get("strength", 0.55) if isinstance(mb_cfg, dict) else (0.6 if mb_cfg else 0.7))
                    sp = apply_directional_motion_blur(sp, vx, vy, strength=strength, min_speed=2.0 if smear_force else 4.0)
                if dof_cfg:
                    focus_p = float(dof_cfg.get("focusParallax", 1.0)) if isinstance(dof_cfg, dict) else 1.0
                    if abs(p - focus_p) >= 0.08:
                        sp = apply_depth_of_field(sp, p, dof_cfg)
                lam_cfg = layer.get("liveActionMatch")
                if lam_cfg is None and allow_live_match:
                    lam_cfg = fx.get("liveActionMatch")
                if lam_cfg and not is_realism:
                    sp = match_layer_lighting(sp, canvas, (m[2], m[5]), lam_cfg)
                return sp

            def _maybe_shadow(w_est: float):
                cs = layer.get("contactShadow")
                if not cs:
                    return
                sx_scr, sy_scr = m[2], m[5]
                # Compare against un-arced y baseline for realistic jump shadow scaling
                lift = 0.0
                if layer.get("keyframes"):
                    base_kfs = [{k2: v2 for k2, v2 in kf.items() if k2 != "arc"} for kf in layer["keyframes"]]
                    y_ground_w = float(eval_keyframes(base_kfs, t_layer, {"y": tr["y"]})["y"])
                    lift = max(0.0, (y_ground_w - tr["y"]) * k * z)
                draw_contact_shadow(canvas, sx_scr, sy_scr + lift, w_est * abs(tr["scale"]) * k * z, lift, cs)

            if typ == "bubble":
                sprite = _post_fx_sprite(draw_comic_bubble(layer, t))
                _paste(canvas, sprite, m, opacity, pivot=pivot, occlusion_mask=occ_mask)
            elif typ == "particles":
                ov = render_ambient_particles(W, H, t_layer, layer.get("config") or layer, cam_x=cam["x"] * p, cam_y=cam["y"] * p)
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                canvas.alpha_composite(ov)
            elif typ == "eyeBlink":
                closed_amt = is_blinking_at(
                    t_layer,
                    interval_ms=float(layer.get("intervalMs") or 3400.0),
                    blink_dur_ms=float(layer.get("blinkDurMs") or 135.0),
                    seed=int(layer.get("seed") or 7),
                )
                if closed_amt > 0.15:
                    sp_im = None
                    if layer.get("closedFile"):
                        sp_im = self._img(_resolve_asset_path(self.root, sc["id"], layer["closedFile"]))
                    if sp_im is None:
                        sp_im = draw_vector_blink(
                            closed_amt,
                            width=int(layer.get("eyeWidth") or 110),
                            skin_color=str(layer.get("skinColor") or "#E6B998"),
                            ink=str(layer.get("strokeColor") or "#141418"),
                        )
                    _paste(canvas, _post_fx_sprite(sp_im), m, opacity, pivot=pivot, occlusion_mask=occ_mask, blend_mode=blend_mode)
            elif typ == "expression":
                cues = layer.get("cues") or []
                local_t = max(0.0, t_layer - float(layer.get("inMs") or 0.0))
                chosen_file = layer.get("defaultFile") or ""
                for cue in cues:
                    if float(cue.get("tMs", 0)) <= local_t and cue.get("file"):
                        chosen_file = cue["file"]
                if chosen_file:
                    sp_im = self._img(_resolve_asset_path(self.root, sc["id"], chosen_file))
                    if sp_im is not None:
                        _paste(canvas, _post_fx_sprite(sp_im), m, opacity, pivot=pivot, occlusion_mask=occ_mask, blend_mode=blend_mode)
            elif typ == "mouth":
                vis = pick_viseme_at(layer.get("cues") or [], max(0.0, t_layer - float(layer.get("inMs") or 0.0)))
                sprites_map = layer.get("visemeFiles") or {}
                sp_im = None
                if vis in sprites_map:
                    sp_im = self._img(_resolve_asset_path(self.root, sc["id"], sprites_map[vis]))
                if sp_im is None:
                    sp_im = draw_vector_mouth(vis, size=int(layer.get("mouthSize") or 120), ink=layer.get("strokeColor") or "#141418")
                _paste(canvas, _post_fx_sprite(sp_im), m, opacity, pivot=pivot, occlusion_mask=occ_mask, blend_mode=blend_mode)
            elif typ == "inkPath":
                ov = draw_ink_path_layer(W, H, layer, t_layer)
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                if occ_mask is not None:
                    ov = apply_occlusion_mask(ov, occ_mask)
                if blend_mode != "normal":
                    canvas = blend_rgba(canvas, ov, mode=blend_mode)
                else:
                    canvas.alpha_composite(ov)
            elif typ == "titleCard":
                ov = draw_editorial_title_card(W, H, layer, t_layer)
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                if occ_mask is not None:
                    ov = apply_occlusion_mask(ov, occ_mask)
                canvas.alpha_composite(ov)
            elif typ == "subtitle":
                if show_subtitles:
                    ov = draw_subtitle_overlay(W, H, layer, t_layer)
                    if abs(k - 1.0) > 0.01:
                        ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                    if opacity < 1.0:
                        ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                    if occ_mask is not None:
                        ov = apply_occlusion_mask(ov, occ_mask)
                    canvas.alpha_composite(ov)
            elif typ == "graphicBackdrop":
                b_ctx_eff = dict(beat_ctx or {})
                if trig_state.get("bg_color_step"):
                    b_ctx_eff["beatIndex"] = int(trig_state["bg_color_step"])
                ov = render_graphic_backdrop(
                    W,
                    H,
                    mode=str(layer.get("mode", "sunburst")),
                    colors=layer.get("colors"),
                    t_ms=t_layer,
                    speed=float(layer.get("speed", 1.0)),
                    beat_ctx=b_ctx_eff,
                    cycle_on_beat=bool(layer.get("cycleOnBeat", True)),
                )
                if layer.get("materials"):
                    ov = apply_material_stack(ov, layer["materials"], t_ms=t_layer, beat_ctx=b_ctx_eff)
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                canvas.alpha_composite(ov)
            elif typ == "graphicFrame":
                ov = draw_graphic_frame(W, H, layer, t_layer)
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                canvas.alpha_composite(ov)
            elif typ == "interludeCard":
                ov = draw_interlude_card(W, H, layer, t_layer)
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.LANCZOS)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                if occ_mask is not None:
                    ov = apply_occlusion_mask(ov, occ_mask)
                if blend_mode != "normal":
                    canvas = blend_rgba(canvas, ov, mode=blend_mode)
                else:
                    canvas.alpha_composite(ov)
            elif typ == "webOverlay" or (typ == "vectorOverlay" and str(layer.get("preset") or "").lower() == "web_overlay"):
                dur_ms_sc = float(resolve_scene_take(sc).get("durationMs") or 5000.0)
                in_ms_l = float(layer.get("inMs") or 0.0)
                out_ms_l = float(layer["outMs"]) if layer.get("outMs") is not None else dur_ms_sc
                ov_dur_ms = max(1.0, out_ms_l - in_ms_l)
                t_local_ms = max(0.0, t_layer - in_ms_l)
                cfg_l = layer.get("config") if isinstance(layer.get("config"), dict) else {}
                tpl_ref = str(layer.get("template") or layer.get("templateRef") or layer.get("file") or cfg_l.get("template") or "builtin://editorial_callout")
                props_l = layer.get("props") if isinstance(layer.get("props"), dict) else (cfg_l.get("props") if isinstance(cfg_l.get("props"), dict) else {})
                fps_l = int(round(float(target_fps or sc.get("fps") or 30)))
                ov_w, ov_h = canvas.size
                ov_rs = 1 if eff_profile == "proxy" else max(1, min(2, int(layer.get("renderScale", layer.get("render_scale", 2)) or 2)))
                ov, _ = render_web_overlay_frame(
                    template_ref=tpl_ref,
                    width=ov_w,
                    height=ov_h,
                    fps=fps_l,
                    t_ms=t_local_ms,
                    duration_ms=ov_dur_ms,
                    props=props_l,
                    cache_dir=os.path.join(self.root, ".overlay_cache"),
                    base_dirs=[os.path.join(self.root, "scenes", sc["id"]), self.root],
                    aspect=str(sc.get("aspect") or ""),
                    require_non_empty=False,
                    beat_map=beat_map_ctx,
                    timeline_offset_ms=shot_beat_offset_ms + in_ms_l,
                    render_scale=ov_rs,
                )
                if ov.size != canvas.size:
                    ov = ov.resize(canvas.size, Image.Resampling.LANCZOS)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                if occ_mask is not None:
                    ov = apply_occlusion_mask(ov, occ_mask)
                if blend_mode != "normal":
                    canvas = blend_rgba(canvas, ov, mode=blend_mode)
                else:
                    canvas.alpha_composite(ov)
            elif typ == "vectorOverlay":
                dur_ms_sc = float(resolve_scene_take(sc).get("durationMs") or 5000.0)
                ov = render_vector_overlay(
                    self.root, sc["id"], W, H, layer, t_layer, dur_ms_sc,
                    time_cover_fn=render_time_cover_overlay,
                )
                if abs(k - 1.0) > 0.01:
                    ov = ov.resize(canvas.size, Image.Resampling.BILINEAR)
                if opacity < 1.0:
                    ov.putalpha(ov.getchannel("A").point(lambda v: int(v * opacity)))
                if occ_mask is not None:
                    ov = apply_occlusion_mask(ov, occ_mask)
                if blend_mode != "normal":
                    canvas = blend_rgba(canvas, ov, mode=blend_mode)
                else:
                    canvas.alpha_composite(ov)
            elif typ == "image":
                use_sv_filter = (not is_realism) and (layer.get("photoFilter") == "spiderverse")
                fp = _resolve_asset_path(self.root, sc["id"], layer.get("file", ""))
                im = self._img(fp, spiderverse_filter=use_sv_filter)
                if im is not None:
                    fit_sz_raw = layer.get("fitSize")
                    target_fit = (
                        (max(2, int(round(fit_sz_raw[0]))), max(2, int(round(fit_sz_raw[1]))))
                        if isinstance(fit_sz_raw, (list, tuple)) and len(fit_sz_raw) >= 2
                        else (W, H)
                    )
                    if layer.get("fit") == "cover" and im.size != target_fit:
                        fc_raw = layer.get("fitCenter")
                        if isinstance(fc_raw, (list, tuple)) and len(fc_raw) >= 2:
                            fc = (max(0.0, min(1.0, float(fc_raw[0]))), max(0.0, min(1.0, float(fc_raw[1]))))
                        else:
                            fc = (0.5, 0.5)
                        fit_key = (fp, bool(use_sv_filter), "cover", target_fit[0], target_fit[1], round(fc[0], 3), round(fc[1], 3))
                        if fit_key not in self._img_cache:
                            self._img_cache[fit_key] = ImageOps.fit(im, target_fit, method=Image.Resampling.LANCZOS, centering=fc)
                        im = self._img_cache[fit_key]
                        fp = f"{fp}#cover{target_fit[0]}x{target_fit[1]}_{fc[0]:.2f}_{fc[1]:.2f}"
                    dp_cfg = layer.get("depthParallax")
                    if dp_cfg and layer.get("depthMap") and use_camera:
                        dp_path = _resolve_asset_path(self.root, sc["id"], layer["depthMap"])
                        d_im = self._img(dp_path)
                        if d_im is not None:
                            dur_ms = max(1.0, float(sc.get("durationMs") or 5000.0))
                            prog = max(0.0, min(1.0, float(t_layer) / dur_ms))
                            if isinstance(dp_cfg, dict):
                                sx = float(dp_cfg.get("shiftX", 0.9)) * (prog * 2.0 - 1.0)
                                sy = float(dp_cfg.get("shiftY", 0.25)) * (prog * 2.0 - 1.0)
                                f_d = float(dp_cfg.get("focusDepth", 0.55))
                                max_px = float(dp_cfg.get("maxShiftPx", 26.0)) * k
                            else:
                                sx = 0.9 * (prog * 2.0 - 1.0)
                                sy = 0.25 * math.sin(prog * math.pi * 2.0)
                                f_d, max_px = 0.55, 24.0 * k
                            im = render_depth_parallax_frame(im, d_im, shift_x=sx, shift_y=sy, focus_depth=f_d, max_shift_px=max_px)
                    _maybe_shadow(im.size[0] * 0.65)
                    cb = float(layer.get("clipBottom") or 0)
                    layer_mask_cfg = layer.get("shapeMask")
                    layer_echo_cfg = layer.get("frameEcho")

                    def _paste_with_layer_mask(sp_im: Image.Image, m_mat, op_val: float, bm_val: str) -> None:
                        if sp_im is None:
                            return
                        if isinstance(layer_mask_cfg, dict) and layer_mask_cfg.get("enabled", True) is not False:
                            lm_l = render_shape_mask(
                                sp_im.size[0],
                                sp_im.size[1],
                                layer_mask_cfg,
                                t_layer,
                                duration_ms=float(sc.get("durationMs") or 2000.0),
                                beat_progress=trig_state.get("mask_progress"),
                                root=self.root,
                            )
                            sp_im = apply_shape_mask(
                                sp_im,
                                lm_l,
                                border_px=int(layer_mask_cfg.get("border_px", 0)),
                                border_color=layer_mask_cfg.get("border_color", "#F4F0E6"),
                            )
                        _paste(canvas, sp_im, m_mat, op_val, pivot=pivot, occlusion_mask=occ_mask, blend_mode=bm_val, clip_rect=clip_rect)

                    if cb > 0:
                        vis_h = int(im.size[1] * (1 - cb))
                        crop = _apply_photo_fusion_fx(im.crop((0, 0, im.size[0], vis_h)), src_path=None, allow_live_match=bool(layer.get("liveActionMatch")))
                        shift = _translate(0, -(im.size[1] - vis_h) / 2)
                        _paste_with_layer_mask(crop, _mul(m, shift), opacity, blend_mode)
                    else:
                        ready_sp = _apply_photo_fusion_fx(im, src_path=fp, allow_live_match=bool(layer.get("liveActionMatch")))
                        # Optional per-layer temporal frame-echo ghosts (2.5D cutout trails)
                        if isinstance(layer_echo_cfg, dict) and layer_echo_cfg.get("enabled", True) is not False:
                            n_ec = max(2, min(6, int(layer_echo_cfg.get("frames", 4))))
                            ec_decay = max(0.1, min(0.95, float(layer_echo_cfg.get("decay", 0.65))))
                            ec_bm = str(layer_echo_cfg.get("blendMode", layer_echo_cfg.get("blend_mode", "screen"))).strip().lower()
                            ec_bm_eff = "normal" if ec_bm == "alpha" else ("screen" if ec_bm == "screen" else "overlay")
                            fps_l = max(1.0, float(sc.get("fps") or 30.0))
                            step_e = float(layer_echo_cfg.get("stepMs", layer_echo_cfg.get("step_ms", (1000.0 / fps_l) * 2.0)))
                            in_l = float(layer.get("inMs") or 0.0)
                            for k_g in range(n_ec - 1, 0, -1):
                                tg = max(in_l, t_layer - k_g * step_e)
                                tr_g = _layer_world(layer, tg, sc)
                                mg = _scale(k, k)
                                mg = _mul(mg, _translate(piv_x + shake_dx * p, piv_y + shake_dy * p))
                                if abs(cam_rot_deg) > 0.005:
                                    mg = _mul(mg, _rotate(cam_rot_deg * p))
                                mg = _mul(mg, _scale(z, z))
                                mg = _mul(mg, _translate(-piv_x - cam["x"] * p, -piv_y - cam["y"] * p))
                                mg = _mul(mg, _translate(tr_g["x"], tr_g["y"]))
                                mg = _mul(mg, _rotate(tr_g.get("rot") or 0))
                                mg = _mul(mg, _scale((-1 if layer.get("flipX") else 1) * tr_g["scale"] * tr_g.get("scaleX", 1.0), tr_g["scale"] * tr_g.get("scaleY", 1.0)))
                                _paste_with_layer_mask(ready_sp, mg, opacity * (ec_decay ** k_g), ec_bm_eff)
                        _paste_with_layer_mask(ready_sp, m, opacity, blend_mode)
            elif typ == "video":
                fp = _resolve_asset_path(self.root, sc["id"], layer.get("file", ""))
                base_vfps = int(layer.get("videoFps") or sc.get("fps") or 30)
                vfps = int(target_fps or base_vfps) if eff_profile == "proxy" else base_vfps
                tw = canvas.size[0] if eff_profile == "proxy" else int(layer.get("targetW") or W)
                th = canvas.size[1] if eff_profile == "proxy" else int(layer.get("targetH") or H)
                vframes = self._video_frames(fp, fps=vfps, out_w=tw, out_h=th)
                if vframes:
                    trim_ms = float(layer.get("trimStartMs") or 0.0)
                    trim_end_ms = float(layer["trimEndMs"]) if layer.get("trimEndMs") is not None else None
                    rate = float(layer.get("playbackRate") or 1.0)
                    vloop = bool(layer.get("loop", True))
                    in_off = float(layer.get("inMs") or 0.0)
                    v_raw_ms = max(0.0, t_layer - in_off)
                    ff = layer.get("freezeFrame")
                    if isinstance(ff, dict) and ff.get("holdMs", 0) > 0:
                        at_ms = float(ff.get("atMs", 0.0))
                        hold_ms = float(ff.get("holdMs", 0.0))
                        if v_raw_ms < at_ms:
                            v_local = (v_raw_ms + trim_ms) * rate
                        elif v_raw_ms < at_ms + hold_ms:
                            v_local = (at_ms + trim_ms) * rate
                        else:
                            v_local = (v_raw_ms - hold_ms + trim_ms) * rate
                    else:
                        v_local = (v_raw_ms + trim_ms) * rate
                    if trim_end_ms is not None and trim_end_ms > trim_ms:
                        span_ms = trim_end_ms - trim_ms
                        v_local = (trim_ms + ((v_local - trim_ms) % span_ms)) if vloop else min(trim_end_ms, v_local)
                    f_idx = int(round(v_local / 1000.0 * vfps))
                    f_idx = (f_idx % len(vframes)) if vloop else min(f_idx, len(vframes) - 1)
                    with Image.open(vframes[f_idx]) as vf_im:
                        im = vf_im.convert("RGBA")
                    if (not is_realism) and (layer.get("photoFilter") == "spiderverse"):
                        im = apply_spiderverse_grade(im, halftone=0.20, grain=0.04, warm_boost=1.08)
                    ff_src = vframes[f_idx] if layer.get("freezeFrame") else None
                    m_vid = m
                    if im.size != (W, H) and abs(im.size[0] / max(1, im.size[1]) - W / max(1, H)) < 0.05:
                        m_vid = _mul(m, _scale(W / float(im.size[0]), H / float(im.size[1])))
                    _paste(canvas, _apply_photo_fusion_fx(im, src_path=ff_src), m_vid, opacity, pivot=pivot, occlusion_mask=occ_mask, blend_mode=blend_mode)
            elif typ == "rgbaSequence":
                raw_ref = str(layer.get("file") or layer.get("path") or "")
                fp = _resolve_asset_path(self.root, sc["id"], raw_ref)
                base_rfps = int(layer.get("fps") or sc.get("fps") or 30)
                rfps = int(target_fps or base_rfps) if eff_profile == "proxy" else base_rfps
                tw = canvas.size[0] if eff_profile == "proxy" else int(layer.get("targetW") or W)
                th = canvas.size[1] if eff_profile == "proxy" else int(layer.get("targetH") or H)
                rframes = self._rgba_sequence_frames(fp, fps=rfps, out_w=tw, out_h=th)
                if rframes:
                    in_off = float(layer.get("inMs") or 0.0)
                    v_raw_ms = max(0.0, t_layer - in_off)
                    rloop = bool(layer.get("loop", True))
                    f_idx = int(round(v_raw_ms / 1000.0 * rfps))
                    f_idx = (f_idx % len(rframes)) if rloop else min(f_idx, len(rframes) - 1)
                    with Image.open(rframes[f_idx]) as rf_im:
                        im = rf_im.convert("RGBA")
                    m_seq = m
                    if layer.get("fitToAuthoring", True) and im.size != (W, H) and abs(im.size[0] / max(1, im.size[1]) - W / max(1, H)) < 0.05:
                        m_seq = _mul(m, _scale(W / float(im.size[0]), H / float(im.size[1])))
                    _paste(canvas, _post_fx_sprite(im), m_seq, opacity, pivot=pivot, occlusion_mask=occ_mask, blend_mode=blend_mode)
            elif typ == "character":
                clips = layer.get("actionClips") or []
                active = next((c for c in clips if c["startMs"] <= t_layer <= c["endMs"]), clips[-1] if clips else None)
                if not active:
                    return
                adata = self._action(layer.get("charId"), active["actionId"], use_rife=bool(active.get("useRife", True)))
                if not adata:
                    return
                phase_off = float(layer.get("loopPhaseOffset") or active.get("loopPhaseOffset") or 0)
                cycle_total = sum(float(fr.get("durationMs") or 100) for fr in adata.get("frames", []) if fr.get("enabled", True) is not False)
                fl_ms = compute_foot_locked_ms(layer, t_layer, sc, cycle_total)
                act_local_ms = fl_ms if fl_ms is not None else (t_layer - active["startMs"])
                f = self._pick_frame(adata, act_local_ms, 1.0 if fl_ms is not None else active.get("speed"), active.get("loop"), phase_off)
                if not f:
                    return
                sub_dir = "frames_rife" if f.get("rifeFile") else "frames"
                fname = f.get("rifeFile") or f["file"]
                fp = os.path.join(self.root, "library", layer["charId"], "actions", active["actionId"], sub_dir, fname)
                im = self._img(fp)
                if im is None:
                    return
                fw, fh = adata.get("canvasW", 440), adata.get("canvasH", 620)
                gy = adata.get("groundY", 592)
                _maybe_shadow(fw * 0.52)
                fm = _translate(float(f.get("offsetX") or 0), float(f.get("offsetY") or 0))
                fm = _mul(fm, _rotate(float(f.get("rotation") or 0)))
                fm = _mul(fm, _scale(float(f.get("scale") or 1), float(f.get("scale") or 1)))
                fm = _mul(fm, _translate(0, fh / 2 - gy))
                if im.size != (fw, fh):
                    im = im.resize((fw, fh), Image.Resampling.LANCZOS)
                smear_vec = (18.0, -4.0) if (f.get("skipInterpAfter") and layer.get("autoSmear", True)) else None
                _paste(canvas, _post_fx_sprite(im, smear_force=smear_vec, allow_live_match=True), _mul(m, fm), opacity, pivot=pivot, occlusion_mask=occ_mask, blend_mode=blend_mode)

        layers_all = sc.get("layers", [])
        pre_grade_layers = [l for l in layers_all if not self._is_post_grade_layer(l)]
        post_grade_layers = [l for l in layers_all if self._is_post_grade_layer(l)]
        if depth_im is not None:
            for layer in pre_grade_layers:
                if layer.get("type") not in HUD_TYPES:
                    _render_layer(layer)
            dof_params = {
                "dofRadius": float(ddof.get("blurRadius", 7.0)) * k,
                "focusDepth": float(ddof.get("focusDepth", 0.65)),
                "focusBand": float(ddof.get("focusBand", 0.16)),
            }
            dof_done = False
            if gpu_accel and get_metal_info(self.root).get("metal"):
                g_out, g_st = get_metal_client(self.root).process_postfx(canvas, dof_params, depth_im=depth_im)
                if g_st.get("backend") == "metal_gpu":
                    canvas = g_out
                    dof_done = True
            if not dof_done:
                canvas = apply_depth_aware_bokeh(
                    canvas, depth_im,
                    focus_depth=dof_params["focusDepth"],
                    blur_radius=dof_params["dofRadius"],
                    focus_band=dof_params["focusBand"],
                )
            for layer in pre_grade_layers:
                if layer.get("type") in HUD_TYPES:
                    _render_layer(layer)
        else:
            for layer in pre_grade_layers:
                _render_layer(layer)

        # Ambient scene-level particles + post-composite Spider-Verse FX + Physical Paper Texture
        if fx.get("ambient"):
            amb = render_ambient_particles(W, H, t, fx.get("ambient"), cam_x=cam["x"], cam_y=cam["y"])
            if abs(k - 1.0) > 0.01:
                amb = amb.resize(canvas.size, Image.Resampling.BILINEAR)
            canvas.alpha_composite(amb)

        if not is_realism and not speed_lines_drawn and speed_lines_amt > 0.01:
            step_seed = int(quantize_stepped_time(t, 12) // 80)
            canvas = draw_ink_speed_lines(
                canvas,
                intensity=speed_lines_amt,
                seed=step_seed,
                focal_x=float(cam.get("focalX", 0.5)),
                focal_y=float(cam.get("focalY", 0.5)),
            )

        # Global composable material stack (e.g., vhs_pal, film_16mm, fisheye, xerox, halftone_mono, pixel_sort, thermal_flir)
        glob_mats = fx.get("globalMaterials")
        if glob_mats:
            canvas = apply_material_stack(canvas, glob_mats, t_ms=float(t), seed=abs(hash(str(sc.get("id") or ""))) % 997, beat_ctx=beat_ctx)

        # Beat-triggered digital glitch burst (80-200ms on snare/accent)
        dg_trig = trig_state.get("digital_glitch")
        if isinstance(dg_trig, dict):
            canvas = apply_digital_glitch(
                canvas,
                t_ms=float(t),
                strength=float(dg_trig.get("strength", 0.85)),
                slices=int(dg_trig.get("slices", 14)),
                max_shift_px=int(dg_trig.get("max_shift_px", 52)),
                block_size=int(dg_trig.get("block_size", 28)),
                corrupt_blocks=int(dg_trig.get("corrupt_blocks", 10)),
                rgb_tear_px=int(dg_trig.get("rgb_tear_px", 18)),
                seed=int(dg_trig.get("seed", 2001)),
            )

        # Optional animated scene-level geometric / SVG reveal mask (iris, diagonal wipe, keyhole, blinds, custom SVG)
        sc_mask_cfg = fx.get("shapeMask")
        if isinstance(sc_mask_cfg, dict) and sc_mask_cfg.get("enabled", True) is not False:
            sm_l = render_shape_mask(
                canvas.size[0],
                canvas.size[1],
                sc_mask_cfg,
                float(t),
                duration_ms=float(sc.get("durationMs") or 2000.0),
                beat_progress=trig_state.get("mask_progress"),
                root=self.root,
            )
            canvas = apply_shape_mask(
                canvas,
                sm_l,
                matte_color=sc_mask_cfg.get("matte_color", sc_mask_cfg.get("matteColor", "#0C0C0E")),
                border_px=int(sc_mask_cfg.get("border_px", 0)),
                border_color=sc_mask_cfg.get("border_color", "#F4F0E6"),
            )

        # Short snare/accent graphic interlude flash overlay
        if trig_state.get("interlude_flash"):
            fl_ov = draw_interlude_card(W, H, trig_state["interlude_flash"], float(t))
            if abs(k - 1.0) > 0.01:
                fl_ov = fl_ov.resize(canvas.size, Image.Resampling.LANCZOS)
            canvas.alpha_composite(fl_ov)

        # Batched Metal GPU post-FX pass (paperTexture + cmykSplit + invertFlash + filmGrade preset/custom)
        pt = fx.get("paperTexture") if not is_realism else None
        fg_cfg = fx.get("filmGrade") if not is_realism else None
        fg_needs_cpu = _film_grade_requires_cpu(fg_cfg)
        gpu_handled = False

        if gpu_accel and get_metal_info(self.root).get("metal") and (pt or cmyk_offset > 0 or invert_amount > 0.02 or (fg_cfg and not fg_needs_cpu)):
            paper_im = None
            paper_str = 0.0
            paper_mode = "multiply"
            if pt:
                pt_file = _resolve_asset_path(self.root, sc["id"], pt.get("file", "")) if isinstance(pt, dict) and pt.get("file") else None
                paper_str = float(pt.get("strength", 0.18)) if isinstance(pt, dict) else 0.18
                paper_mode = str(pt.get("mode", "multiply")) if isinstance(pt, dict) else "multiply"
                paper_im = get_paper_tile_rgb(canvas.size[0], canvas.size[1], paper_path=pt_file)

            gpu_params: dict = {}
            if paper_im is not None and paper_str > 0.01:
                gpu_params["paperStrength"] = paper_str
                gpu_params["paperMode"] = paper_mode
            if not is_realism and cmyk_offset > 0:
                gpu_params["cmykOffset"] = max(3, int(round(cmyk_offset * k)))
            if invert_amount > 0.02:
                gpu_params["invertAmount"] = float(invert_amount)
            if not fg_needs_cpu:
                if isinstance(fg_cfg, dict) and fg_cfg.get("enabled", True) is not False:
                    preset = str(fg_cfg.get("preset", "sunlit_comic")).lower()
                    preset_map = {
                        "sunlit_comic": (0.14, 1.06, 1.08),
                        "warm_cinema": (0.16, 1.09, 1.04),
                        "nordic_noir": (-0.16, 1.12, 0.84),
                        "nordic_editorial": (-0.06, 1.03, 0.98),
                        "cool_night": (-0.18, 1.08, 0.96),
                        "vintage_16mm": (0.14, 1.04, 0.92),
                        "clean": (0.0, 1.0, 1.0),
                    }
                    pw, pc, ps = preset_map.get(preset, (0.10, 1.06, 1.08))
                    gpu_params["warmth"] = float(fg_cfg.get("warmth", pw))
                    gpu_params["contrast"] = float(fg_cfg.get("contrast", pc))
                    gpu_params["saturation"] = float(fg_cfg.get("saturation", ps))
                    gpu_params["vignette"] = float(fg_cfg.get("vignette", 0.14))
                elif isinstance(fg_cfg, bool) and fg_cfg:
                    gpu_params.update({"warmth": 0.14, "contrast": 1.06, "saturation": 1.08, "vignette": 0.14})

            if gpu_params:
                gpu_out, gpu_st = get_metal_client(self.root).process_postfx(
                    canvas, gpu_params, depth_im=None, paper_im=paper_im
                )
                if gpu_st.get("backend") == "metal_gpu":
                    canvas = gpu_out
                    gpu_handled = True

        vg_cfg = fx.get("visualGlue") or sc.get("visual_glue")
        if not gpu_handled:
            if pt:
                pt_file = _resolve_asset_path(self.root, sc["id"], pt.get("file", "")) if isinstance(pt, dict) and pt.get("file") else None
                pt_str = float(pt.get("strength", 0.18)) if isinstance(pt, dict) else 0.18
                pt_mode = str(pt.get("mode", "multiply")) if isinstance(pt, dict) else "multiply"
                canvas = apply_paper_texture_overlay(canvas, paper_path=pt_file, strength=pt_str, mode=pt_mode)
            if not is_realism and cmyk_offset > 0:
                canvas = apply_cmyk_split(canvas, offset_px=max(3, int(round(cmyk_offset * k))))
            if invert_amount > 0.02:
                inv_rgb = ImageOps.invert(canvas.convert("RGB"))
                if invert_amount < 0.98:
                    inv_rgb = Image.blend(canvas.convert("RGB"), inv_rgb, invert_amount)
                out_rgb = inv_rgb
            else:
                out_rgb = canvas.convert("RGB")
            if fg_cfg:
                out_rgb = apply_global_film_grade(out_rgb, t, fg_cfg)
        elif fg_needs_cpu and fg_cfg:
            out_rgb = apply_global_film_grade(canvas.convert("RGB"), t, fg_cfg)
        else:
            out_rgb = canvas.convert("RGB")

        if vg_cfg:
            out_rgb = apply_visual_glue(out_rgb, t, vg_cfg, proxy_fast=(eff_profile == "proxy"))

        if post_grade_layers:
            canvas = out_rgb.convert("RGBA")
            for layer in post_grade_layers:
                _render_layer(layer)
            return canvas.convert("RGB")
        return out_rgb


# ---------- Match-Cut Transitions ----------
_NARRATIVE_TRANSITION_FRAMES: dict[str, int] = {
    "window-zoom-cut": 30,
    "cutaway-zoom-dive": 30,
    "motivated-zoom": 30,
    "motivated_zoom": 30,
    "motivated_window_zoom": 30,
    "brow-match-zoom": 30,
    "zoom-through": 30,
    "editorial-zoom-dissolve": 26,
    "dawn-dissolve": 32,
}


def exp_scale(s0: float, s1: float, t: float) -> float:
    """Exponential scale interpolation s(t) = s0 * (s1 / s0) ** clamp01(t)."""
    u = max(0.0, min(1.0, float(t)))
    a = max(1e-6, float(s0))
    b = max(1e-6, float(s1))
    return a * ((b / a) ** u)


def _parse_anchor_xy(val, default: tuple[float, float]) -> tuple[float, float]:
    """Parse normalized [fx, fy] anchor clamped to [0.0, 1.0], falling back to default."""
    if isinstance(val, (list, tuple)) and len(val) >= 2:
        try:
            fx = max(0.0, min(1.0, float(val[0])))
            fy = max(0.0, min(1.0, float(val[1])))
            return (fx, fy)
        except (TypeError, ValueError):
            return default
    return default


def _default_transition_ms(trans_type: str, fps: int = 24) -> float:
    """Return default transition duration in ms (26–32 frames @ fps for narrative transitions)."""
    if trans_type == "cut":
        return 0.0
    if trans_type == "video-bridge":
        return 1200.0
    frames = _NARRATIVE_TRANSITION_FRAMES.get(trans_type)
    if frames is not None:
        return (frames * 1000.0) / max(1, int(fps))
    return 420.0


def render_transition_frame(
    img_a: Image.Image,
    img_b: Image.Image,
    trans_type: str,
    u: float,
    W: int,
    H: int,
    zoom_anchor_xy: tuple[float, float] | list[float] | None = None,
    zoom_anchor_in_xy: tuple[float, float] | list[float] | None = None,
) -> Image.Image:
    """Render code-driven match-cut & classic transitions at progress u in [0, 1]."""
    u = max(0.0, min(1.0, float(u)))
    ease_u = 2 * u * u if u < 0.5 else 1 - ((-2 * u + 2) ** 2) / 2

    def _zoom_crop(im: Image.Image, z: float, fx: float, fy: float) -> Image.Image:
        z = max(1.0, float(z))
        cw, ch = max(4, int(round(W / z))), max(4, int(round(H / z)))
        x0 = int(round(max(0, min(W - cw, fx * W - cw * 0.5))))
        y0 = int(round(max(0, min(H - ch, fy * H - ch * 0.5))))
        return im.crop((x0, y0, x0 + cw, y0 + ch)).resize((W, H), Image.Resampling.BILINEAR)

    def _smoothstep(x: float) -> float:
        x = max(0.0, min(1.0, x))
        return x * x * (3.0 - 2.0 * x)

    if trans_type == "cut":
        return img_b

    if trans_type == "fade":
        return Image.blend(img_a, img_b, ease_u)

    if trans_type == "fadeBlack":
        black = Image.new("RGB", (W, H), (0, 0, 0))
        if ease_u < 0.5:
            return Image.blend(img_a, black, ease_u * 2)
        return Image.blend(black, img_b, (ease_u - 0.5) * 2)

    if trans_type == "wipeLeft":
        split_x = int(round(W * (1.0 - ease_u)))
        out = img_a.copy()
        out.paste(img_b.crop((split_x, 0, W, H)), (split_x, 0))
        d = ImageDraw.Draw(out)
        d.line([(split_x, 0), (split_x, H)], fill=(20, 20, 24), width=8)
        return out

    if trans_type == "iris":
        max_r = math.hypot(W / 2, H / 2) * 1.05
        r = max_r * ease_u
        mask = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mask)
        md.ellipse((W / 2 - r, H / 2 - r, W / 2 + r, H / 2 + r), fill=255)
        out = Image.composite(img_b, img_a, mask)
        d = ImageDraw.Draw(out)
        d.ellipse((W / 2 - r, H / 2 - r, W / 2 + r, H / 2 + r), outline=(20, 20, 24), width=8)
        return out

    if trans_type == "whip-pan":
        # Fast lateral pan with horizontal smear blur peak in the middle
        dx = int(round(W * ease_u))
        out = Image.new("RGB", (W, H), (255, 246, 229))
        out.paste(img_a, (-dx, 0))
        out.paste(img_b, (W - dx, 0))
        blur_r = math.sin(u * math.pi) * 6.0
        if blur_r > 1.0:
            out = out.filter(ImageFilter.BoxBlur(blur_r))
        return out

    if trans_type == "object-drop-cut":
        # Incoming scene slams straight down behind a bold comic falling-disc motion streak
        out = img_a.copy()
        if u < 0.72:
            drop_u = (u / 0.72) ** 2
            y_off = int(round(-H + H * drop_u))
            out.paste(img_b, (0, y_off))
            d = ImageDraw.Draw(out)
            seam_y = y_off + H
            if 0 <= seam_y < H:
                d.rectangle((0, max(0, seam_y - 14), W, min(H, seam_y + 6)), fill=(20, 20, 24))
                # Sweeping falling lid/plate silhouette at the cut line
                pw, ph = int(W * 0.44), int(H * 0.032)
                d.rectangle((W // 2 - pw // 2, max(0, seam_y - 120), W // 2 + pw // 2, seam_y), fill=(255, 216, 77))
                d.ellipse((W // 2 - pw // 2, seam_y - ph, W // 2 + pw // 2, seam_y + ph), fill=(20, 20, 24), outline=(255, 246, 229), width=6)
        else:
            imp_u = (u - 0.72) / 0.28
            shake_y = int(round(math.sin(imp_u * math.pi * 3) * 22 * (1.0 - imp_u)))
            out.paste(img_b, (0, shake_y))
        return out

    if trans_type == "zoom-through":
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.50, 0.50))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.50, 0.50))
        if u < 0.5:
            z = exp_scale(1.0, 2.1, (u * 2.0) ** 2)
            res = _zoom_crop(img_a, z, ax, ay)
            if u > 0.3:
                return Image.blend(res, _zoom_crop(img_b, 1.45, bx, by), (u - 0.3) / 0.2 * 0.35)
            return res
        z = exp_scale(1.45, 1.0, (u - 0.5) * 2.0)
        return _zoom_crop(img_b, z, bx, by)

    if trans_type == "comic-slash":
        # Crisp diagonal Spider-Verse yellow/ink blade wipe across frame
        mask = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mask)
        sweep = -0.35 + ease_u * 1.7
        x_top = int(round(W * sweep))
        x_bot = int(round(W * (sweep - 0.35)))
        md.polygon([(0, 0), (x_top, 0), (x_bot, H), (0, H)], fill=255)
        out = Image.composite(img_b, img_a, mask)
        if 0.04 < ease_u < 0.96:
            d = ImageDraw.Draw(out)
            d.line([(x_top, 0), (x_bot, H)], fill=(255, 216, 77), width=26)
            d.line([(x_top - 12, 0), (x_bot - 12, H)], fill=(20, 20, 24), width=8)
            d.line([(x_top + 12, 0), (x_bot + 12, H)], fill=(56, 217, 245), width=6)
        return out

    if trans_type == "smoke-wipe":
        # Billowing comic ink & cream smoke cloud sweeping from bottom/center across frame
        mask = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mask)
        sweep_y = H * (1.15 - ease_u * 1.45)
        for idx in range(9):
            cx = (idx / 8.0) * W
            rad = (0.28 + 0.16 * math.sin(idx * 1.7 + u * 5)) * W * (0.4 + ease_u * 1.35)
            cy = sweep_y + math.sin(idx * 2.1) * H * 0.09
            md.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=255)
        if ease_u > 0.85:
            md.rectangle((0, 0, W, H), fill=255)
        out = Image.composite(img_b, img_a, mask)
        # Draw crisp comic smoke puff outline along the leading wave
        if 0.08 < ease_u < 0.88:
            d = ImageDraw.Draw(out)
            for idx in range(9):
                cx = (idx / 8.0) * W
                rad = (0.28 + 0.16 * math.sin(idx * 1.7 + u * 5)) * W * (0.4 + ease_u * 1.35)
                cy = sweep_y + math.sin(idx * 2.1) * H * 0.09
                d.arc((cx - rad, cy - rad, cx + rad, cy + rad), start=190, end=350, fill=(20, 20, 24), width=6)
        return out

    if trans_type == "snap-zoom":
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.50, 0.50))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.50, 0.50))
        if u < 0.5:
            z = exp_scale(1.0, 1.55, u * 2.0)
            return _zoom_crop(img_a, z, ax, ay)
        z = exp_scale(1.25, 1.0, (u - 0.5) * 2.0)
        return _zoom_crop(img_b, z, bx, by)

    if trans_type == "beat-flash":
        flash_col = Image.new("RGB", (W, H), (255, 216, 77))
        if u < 0.35:
            return Image.blend(img_a, flash_col, u / 0.35)
        return Image.blend(flash_col, img_b, (u - 0.35) / 0.65)

    if trans_type == "watercolor-bleed":
        # Organic wet watercolor bloom revealing img_b over img_a with darkened pigment boundary
        noise = get_watercolor_bleed_noise(W, H, seed=31)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        dist_center = np.sqrt(((xx / max(1, W) - 0.5) * 1.15) ** 2 + ((yy / max(1, H) - 0.5) * 1.15) ** 2)
        field = noise * 0.68 + dist_center * 0.42
        thr = -0.10 + ease_u * 1.25
        alpha_f = np.clip((thr - field) / 0.14 + 0.5, 0.0, 1.0)
        bloom_band = np.clip(1.0 - np.abs(alpha_f - 0.52) / 0.38, 0.0, 1.0) * (alpha_f > 0.05) * (1.0 - ease_u * 0.7)
        a_arr = np.asarray(img_a.convert("RGB"), dtype=np.float32)
        b_arr = np.asarray(img_b.convert("RGB"), dtype=np.float32)
        comp = (a_arr * (1.0 - alpha_f[:, :, None]) + b_arr * alpha_f[:, :, None]) * (1.0 - 0.22 * bloom_band[:, :, None])
        return Image.fromarray(np.clip(comp, 0.0, 255.0).astype(np.uint8), mode="RGB")

    if trans_type == "mango-pan-drop":
        # Track upward with mango in img_a, then slam downward into close-up of descending copper pan in img_b
        if u < 0.36:
            p = u / 0.36
            z = exp_scale(1.0, 1.28, p)
            cw, ch = max(4, int(W / z)), max(4, int(H / z))
            x0 = (W - cw) // 2
            y0 = max(0, int((H - ch) * (0.35 * (1.0 - p))))
            return img_a.crop((x0, y0, x0 + cw, y0 + ch)).resize((W, H), Image.Resampling.BILINEAR)
        p = (u - 0.36) / 0.64
        ease_p = 1.0 - (1.0 - p) ** 2
        z_b = exp_scale(1.38, 1.0, ease_p)
        cw, ch = max(4, int(W / z_b)), max(4, int(H / z_b))
        # Target upper-left copper pan zone in Dinner, relaxing back to full center
        x0 = int(max(0, min(W - cw, (W - cw) * 0.22 * (1.0 - ease_p) + (W - cw) * 0.5 * ease_p)))
        y0 = int(max(0, min(H - ch, (H - ch) * 0.26 * (1.0 - ease_p) + (H - ch) * 0.5 * ease_p)))
        zoomed_b = img_b.crop((x0, y0, x0 + cw, y0 + ch)).resize((W, H), Image.Resampling.BILINEAR)
        if p < 0.55:
            drop_u = (p / 0.55) ** 2
            y_slide = int(round(-H + H * drop_u))
            out = img_a.copy()
            out.paste(zoomed_b, (0, y_slide))
            seam = y_slide + H
            if 0 <= seam < H:
                d = ImageDraw.Draw(out)
                d.rectangle((0, max(0, seam - 12), W, min(H, seam + 6)), fill=(20, 20, 24))
                # Glowing orange mango / copper-pan rim silhouette leading the downward wipe
                d.ellipse((int(W * 0.26), max(0, seam - 34), int(W * 0.74), min(H, seam + 22)), fill=(255, 140, 36), outline=(20, 20, 24), width=5)
            return out
        return zoomed_b

    if trans_type == "glint-lightning-cut":
        # Bright glint flash from pot-lid/pan on img_a -> jagged electric cyan/yellow lightning bolt wiping into PureGym img_b
        out = img_a.copy()
        if u < 0.28:
            p = u / 0.28
            d = ImageDraw.Draw(out, "RGBA")
            gx, gy = int(W * 0.28), int(H * 0.34)
            r = int(20 + 180 * p)
            d.polygon([(gx - r * 2, gy), (gx, gy - r // 3), (gx + r * 2, gy), (gx, gy + r // 3)], fill=(255, 250, 210, int(235 * p)))
            d.polygon([(gx, gy - r * 2), (gx + r // 3, gy), (gx, gy + r * 2), (gx - r // 3, gy)], fill=(255, 250, 210, int(235 * p)))
            return out.convert("RGB")
        p = (u - 0.28) / 0.72
        sweep = min(1.0, p * 1.15)
        zig = [
            (int(W * (0.28 + 0.55 * sweep)), 0),
            (int(W * (0.14 + 0.72 * sweep)), int(H * 0.28)),
            (int(W * (0.42 + 0.55 * sweep)), int(H * 0.52)),
            (int(W * (0.18 + 0.75 * sweep)), int(H * 0.78)),
            (int(W * (0.36 + 0.65 * sweep)), H),
        ]
        mask = Image.new("L", (W, H), 0)
        md = ImageDraw.Draw(mask)
        if sweep > 0.92:
            md.rectangle((0, 0, W, H), fill=255)
        else:
            md.polygon([(0, 0), *zig, (0, H)], fill=255)
        res = Image.composite(img_b, img_a, mask)
        if 0.05 < sweep < 0.94:
            d = ImageDraw.Draw(res)
            d.line(zig, fill=(56, 217, 245), width=26)
            d.line(zig, fill=(255, 246, 229), width=10)
        return res

    if trans_type == "brow-match-zoom":
        # Tight close-up match cut from furrowed brow (PureGym) -> thoughtful brow (Book Club) -> smooth pull-back
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.50, 0.28))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.68, 0.34))
        if u < 0.45:
            p = (u / 0.45) ** 1.6
            z = exp_scale(1.0, 1.68, p)
            return _zoom_crop(img_a, z, ax, ay)
        if u < 0.62:
            b_u = _smoothstep((u - 0.45) / 0.17)
            return Image.blend(_zoom_crop(img_a, 1.68, ax, ay), _zoom_crop(img_b, 1.55, bx, by), b_u)
        p = (u - 0.62) / 0.38
        ease_p = 1.0 - (1.0 - p) ** 2
        z = exp_scale(1.55, 1.0, ease_p)
        fx = bx * (1.0 - ease_p) + 0.50 * ease_p
        fy = by * (1.0 - ease_p) + 0.50 * ease_p
        return _zoom_crop(img_b, z, fx, fy)

    if trans_type in ("window-zoom-cut", "motivated-zoom", "motivated_zoom", "motivated_window_zoom"):
        # Exponential motivated push into zoom_anchor_xy -> match-blend into incoming anchor -> smooth pull back
        is_generic = trans_type != "window-zoom-cut"
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.50, 0.50) if is_generic else (0.50, 0.67))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.50, 0.50) if is_generic else (0.58, 0.56))
        if u < 0.44:
            p = _smoothstep(u / 0.44)
            return _zoom_crop(img_a, exp_scale(1.0, 2.15, p), ax, ay)
        if u < 0.64:
            b_u = _smoothstep((u - 0.44) / 0.20)
            za = exp_scale(2.15, 2.30, b_u)
            zb = exp_scale(1.55, 1.42, b_u)
            return Image.blend(_zoom_crop(img_a, za, ax, ay), _zoom_crop(img_b, zb, bx, by), b_u)
        p = _smoothstep((u - 0.64) / 0.36)
        z = exp_scale(1.42, 1.0, p)
        fx = bx * (1.0 - p) + 0.50 * p
        fy = by * (1.0 - p) + 0.50 * p
        return _zoom_crop(img_b, z, fx, fy)

    if trans_type == "cutaway-zoom-dive":
        # Exponential dive straight down into outgoing anchor -> match-blend into incoming layer -> pull back
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.50, 0.86))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.50, 0.64))
        if u < 0.44:
            p = _smoothstep(u / 0.44)
            return _zoom_crop(img_a, exp_scale(1.0, 2.45, p), ax, ay)
        if u < 0.64:
            b_u = _smoothstep((u - 0.44) / 0.20)
            za = exp_scale(2.45, 2.65, b_u)
            zb = exp_scale(1.58, 1.42, b_u)
            return Image.blend(_zoom_crop(img_a, za, ax, ay), _zoom_crop(img_b, zb, bx, by), b_u)
        p = _smoothstep((u - 0.64) / 0.36)
        z = exp_scale(1.42, 1.0, p)
        fx = bx * (1.0 - p) + 0.50 * p
        fy = by * (1.0 - p) + 0.50 * p
        return _zoom_crop(img_b, z, fx, fy)

    if trans_type == "editorial-zoom-dissolve":
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.50, 0.50))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.50, 0.50))
        s_u = _smoothstep(u)
        za = exp_scale(1.0, 1.14, s_u)
        zb = exp_scale(1.12, 1.0, s_u)
        return Image.blend(_zoom_crop(img_a, za, ax, ay), _zoom_crop(img_b, zb, bx, by), s_u)

    if trans_type == "dawn-dissolve":
        # Translucent golden-hour cross-dissolve (peak warm bloom capped at 0.32 so outgoing & incoming frames stay continuously visible)
        ax, ay = _parse_anchor_xy(zoom_anchor_xy, (0.58, 0.56))
        bx, by = _parse_anchor_xy(zoom_anchor_in_xy, (0.54, 0.54))
        s_u = _smoothstep(u)
        za = exp_scale(1.0, 1.12, s_u)
        zb = exp_scale(1.10, 1.0, s_u)
        blended = Image.blend(_zoom_crop(img_a, za, ax, ay), _zoom_crop(img_b, zb, bx, by), s_u)
        w = math.sin(u * math.pi) * 0.32
        warm_tint = Image.new("RGB", (W, H), (238, 198, 148))
        return Image.blend(blended, warm_tint, w)

    return img_b


def _render_frame_from_spans(
    renderers: dict[str, SceneRenderer],
    resolved_clips: list[dict],
    clip_spans: list[tuple[int, int, int, dict]],
    bridge_cache: dict[str, list[str]],
    root: str,
    fidx: int,
    W: int,
    H: int,
    fps: int,
    show_easter_eggs: bool,
    gpu_accel: bool = True,
    show_subtitles: bool = True,
    render_profile: str = "master",
    target_fps: int | None = None,
) -> bytes:
    t_ms = (fidx * 1000.0) / fps
    cur_span = clip_spans[-1]
    for sp in clip_spans:
        if t_ms < sp[2]:
            cur_span = sp
            break
    idx, start_ms, _, cl = cur_span
    local_ms = max(0.0, t_ms - start_ms)
    trans = cl.get("transition", "cut") if idx > 0 else "cut"
    max_trans = cl["durationMs"] * (0.75 if trans == "video-bridge" else 0.6)
    default_trans_ms = _default_transition_ms(trans, fps=fps)
    trans_ms = 0 if trans == "cut" else min(max_trans, float(cl.get("transitionMs") or default_trans_ms))

    cur_r = renderers[cl["sceneId"]]
    if trans == "video-bridge" and trans_ms > 0 and cl.get("transitionVideo"):
        bpath = _resolve_asset_path(root, cl["sceneId"], cl["transitionVideo"])
        bframes = bridge_cache.get(bpath, [])
        if bframes and local_ms < trans_ms:
            u = max(0.0, min(1.0, local_ms / trans_ms))
            b_idx = min(len(bframes) - 1, int(round(u * (len(bframes) - 1))))
            frame_rgb = Image.open(bframes[b_idx]).convert("RGB")
        else:
            sc_dur = float(cur_r.sc.get("durationMs") or cl["durationMs"])
            sample_t = max(0.0, local_ms - trans_ms)
            if sc_dur > 0:
                sample_t = min(sc_dur, sample_t)
            frame_rgb = cur_r.render(sample_t, out_w=W, out_h=H, use_camera=True, show_easter_eggs=show_easter_eggs, gpu_accel=gpu_accel, show_subtitles=show_subtitles, render_profile=render_profile, target_fps=target_fps)
    elif trans != "cut" and trans_ms > 0 and local_ms < trans_ms:
        prev_cl = resolved_clips[idx - 1]
        prev_r = renderers[prev_cl["sceneId"]]
        prev_end_t = min(float(prev_cl["scene"].get("durationMs") or prev_cl["durationMs"]), float(prev_cl["durationMs"]))
        img_a = prev_r.render(prev_end_t, out_w=W, out_h=H, use_camera=True, show_easter_eggs=show_easter_eggs, gpu_accel=gpu_accel, show_subtitles=show_subtitles, render_profile=render_profile, target_fps=target_fps)
        img_b = cur_r.render(local_ms, out_w=W, out_h=H, use_camera=True, show_easter_eggs=show_easter_eggs, gpu_accel=gpu_accel, show_subtitles=show_subtitles, render_profile=render_profile, target_fps=target_fps)
        z_anchor = cl.get("zoom_anchor_xy") if cl.get("zoom_anchor_xy") is not None else cl.get("zoomAnchorXy")
        z_anchor_in = cl.get("zoom_anchor_in_xy") if cl.get("zoom_anchor_in_xy") is not None else cl.get("zoomAnchorInXy")
        frame_rgb = render_transition_frame(
            img_a, img_b, trans, local_ms / trans_ms, W, H,
            zoom_anchor_xy=z_anchor,
            zoom_anchor_in_xy=z_anchor_in,
        )
    else:
        sc_dur = float(cur_r.sc.get("durationMs") or cl["durationMs"])
        sample_t = min(sc_dur, local_ms) if sc_dur > 0 else local_ms
        frame_rgb = cur_r.render(sample_t, out_w=W, out_h=H, use_camera=True, show_easter_eggs=show_easter_eggs, gpu_accel=gpu_accel, show_subtitles=show_subtitles, render_profile=render_profile, target_fps=target_fps)

    if frame_rgb.size != (W, H):
        frame_rgb = frame_rgb.resize((W, H), Image.Resampling.BILINEAR)
    return frame_rgb.tobytes()


_WORKER_RENDERERS: dict[tuple[str, str], SceneRenderer] = {}


def _render_film_chunk_worker(task: tuple) -> list[bytes]:
    if len(task) >= 13:
        root, resolved_clips, clip_spans, bridge_cache, indices, W, H, fps, show_easter_eggs, gpu_accel, show_subtitles, render_profile, target_fps = task[:13]
    else:
        root, resolved_clips, clip_spans, bridge_cache, indices, W, H, fps, show_easter_eggs, gpu_accel, show_subtitles = task[:11]
        render_profile, target_fps = "master", fps
    if not indices:
        return []
    # Keep worker cache bounded cleanly across chunks so _style_cache/_img_cache stay warm without bloating RAM
    if len(_WORKER_RENDERERS) > 8:
        _WORKER_RENDERERS.clear()
    # Identify only scenes needed for this chunk (including transition previous scene if touching boundary)
    needed_sids = set()
    for fidx in (indices[0], indices[-1]):
        t_ms = (fidx * 1000.0) / fps
        for sp in clip_spans:
            if t_ms <= sp[2] + 50 and t_ms >= sp[1] - 50:
                idx = sp[0]
                needed_sids.add(sp[3]["sceneId"])
                if idx > 0:
                    needed_sids.add(resolved_clips[idx - 1]["sceneId"])
    # Also sweep middle frame indices if chunk spans a boundary
    for fidx in indices:
        t_ms = (fidx * 1000.0) / fps
        cur_sp = clip_spans[-1]
        for sp in clip_spans:
            if t_ms < sp[2]:
                cur_sp = sp
                break
        needed_sids.add(cur_sp[3]["sceneId"])
        if cur_sp[0] > 0:
            needed_sids.add(resolved_clips[cur_sp[0] - 1]["sceneId"])

    local_renderers: dict[str, SceneRenderer] = {}
    for cl in resolved_clips:
        sid = cl["sceneId"]
        if sid in needed_sids and sid not in local_renderers:
            ck = (root, sid)
            r = _WORKER_RENDERERS.get(ck)
            if r is None:
                r = SceneRenderer(root, cl["scene"])
                _WORKER_RENDERERS[ck] = r
            local_renderers[sid] = r

    return [
        _render_frame_from_spans(local_renderers, resolved_clips, clip_spans, bridge_cache, root, fidx, W, H, fps, show_easter_eggs, gpu_accel=gpu_accel, show_subtitles=show_subtitles, render_profile=render_profile, target_fps=target_fps)
        for fidx in indices
    ]


_VIDEOTOOLBOX_OK: bool | None = None


def _has_videotoolbox() -> bool:
    global _VIDEOTOOLBOX_OK
    if _VIDEOTOOLBOX_OK is not None:
        return _VIDEOTOOLBOX_OK
    if sys.platform != "darwin":
        _VIDEOTOOLBOX_OK = False
        return False
    try:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=8)
        _VIDEOTOOLBOX_OK = (proc.returncode == 0 and "h264_videotoolbox" in proc.stdout)
    except Exception:
        _VIDEOTOOLBOX_OK = False
    return _VIDEOTOOLBOX_OK


def render_film_mp4(
    root: str,
    film: dict,
    out_mp4_path: str,
    scene_id: str | None = None,
    show_easter_eggs: bool = True,
    workers: int | None = None,
    hw_accel: bool = True,
    gpu_accel: bool = True,
    show_subtitles: bool = True,
    mute_music_on_export: bool | None = None,
    audio_start_offset_ms: int | None = None,
    silent_tail_ms: int | None = None,
    strip_audio: bool = False,
    fps: int | None = None,
    render_profile: str | None = None,
    dual_export: bool = False,
    silent_out_mp4: str | None = None,
) -> dict:
    """Deterministic 24/25/30 fps (or 15 fps proxy) frame-by-frame render directly into FFmpeg H.264 MP4."""
    film = dict(film)
    eff_profile = normalize_render_profile(render_profile or film.get("render_profile"))
    aud_eff = dict(film.get("audio") or {})
    if mute_music_on_export is not None:
        aud_eff["muteOnExport"] = bool(mute_music_on_export)
        aud_eff["muteMusicOnExport"] = bool(mute_music_on_export)
    if audio_start_offset_ms is not None:
        off_i = max(0, int(audio_start_offset_ms))
        aud_eff["offsetMs"] = off_i
        aud_eff["audioStartOffsetMs"] = off_i
    if silent_tail_ms is not None:
        aud_eff["silentTailMs"] = max(0, int(silent_tail_ms))
    film["audio"] = aud_eff

    inline_scenes = [s for s in (film.get("scenes") or []) if isinstance(s, dict)]
    inline_by_id = {str(s.get("id") or f"sc_{i}"): s for i, s in enumerate(inline_scenes)}
    first_sc = inline_scenes[0] if inline_scenes else {}

    auth_w = int(film.get("width") or first_sc.get("width") or 1080)
    auth_h = int(film.get("height") or first_sc.get("height") or 1920)
    if fps is not None:
        fps_val = validate_fps(fps)
    else:
        fps_val = int(film.get("fps") or first_sc.get("fps") or 30)
    eff_aspect = str(film.get("aspect") or first_sc.get("aspect") or ("9:16" if auth_h > auth_w else ("1:1" if auth_w == auth_h else "16:9")))
    W, H, fps = resolve_render_target(eff_aspect, fps_val, eff_profile, master_dims=(auth_w, auth_h))

    clips = list(film.get("clips") or [])
    if not clips and inline_scenes:
        clips = [
            {
                "id": f"c_{i + 1:02d}",
                "sceneId": str(s.get("id") or f"sc_{i}"),
                "durationMs": s.get("durationMs"),
                "transition": s.get("transition", "cut"),
                "transitionMs": s.get("transitionMs", 0),
            }
            for i, s in enumerate(inline_scenes)
        ]
    if scene_id:
        match = [c for c in clips if c.get("sceneId") == scene_id]
        if match:
            clips = [match[0]]
        else:
            clips = [{"id": "quick", "sceneId": scene_id, "durationMs": None, "transition": "cut", "transitionMs": 0}]

    if not clips:
        raise ValueError("No clips to render")

    renderers: dict[str, SceneRenderer] = {}
    resolved_clips = []
    for cl in clips:
        sid = cl.get("sceneId")
        if sid in inline_by_id:
            sc = inline_by_id[sid]
        else:
            sp = os.path.join(root, "scenes", sid, "scene.json")
            if not os.path.exists(sp):
                raise FileNotFoundError(f"Scene not found: {sid}")
            sc = json.load(open(sp, encoding="utf-8"))
        if sid not in renderers:
            renderers[sid] = SceneRenderer(root, sc)
        dur_ms = int(cl.get("durationMs") or resolve_scene_take(sc).get("durationMs") or 5000)
        resolved_clips.append({
            **cl,
            "scene": sc,
            "durationMs": dur_ms,
        })

    total_ms = sum(c["durationMs"] for c in resolved_clips)
    total_frames = max(1, int(round((total_ms / 1000.0) * fps)))

    # Pre-warm deterministic web overlays once before spawning parallel chunk workers
    # so Chrome runs in a single warm session per overlay with zero worker contention.
    seen_sc_ids: set[str] = set()
    for cl in resolved_clips:
        sc_w = cl["scene"]
        sid_w = str(sc_w.get("id") or cl.get("sceneId") or "")
        if sid_w in seen_sc_ids:
            continue
        seen_sc_ids.add(sid_w)
        sc_dur_ms = float(resolve_scene_take(sc_w).get("durationMs") or cl["durationMs"] or 5000.0)
        beat_map_w = sc_w.get("beatContextMap")
        shot_beat_off_w = float(sc_w.get("beatStartMs") or 0.0) - float(sc_w.get("handlePreMs") or 0.0)
        for lyr in sc_w.get("layers") or []:
            if lyr.get("visible") is False:
                continue
            ltyp = lyr.get("type")
            if not (ltyp == "webOverlay" or (ltyp == "vectorOverlay" and str(lyr.get("preset") or "").lower() == "web_overlay")):
                continue
            cfg_l = lyr.get("config") if isinstance(lyr.get("config"), dict) else {}
            tpl_ref = str(lyr.get("template") or lyr.get("templateRef") or lyr.get("file") or cfg_l.get("template") or "builtin://editorial_callout")
            props_l = lyr.get("props") if isinstance(lyr.get("props"), dict) else (cfg_l.get("props") if isinstance(cfg_l.get("props"), dict) else {})
            in_ms_l = float(lyr.get("inMs") or 0.0)
            out_ms_l = float(lyr["outMs"]) if lyr.get("outMs") is not None else sc_dur_ms
            ov_dur_ms = max(1.0, out_ms_l - in_ms_l)
            ov_rs_w = 1 if eff_profile == "proxy" else max(1, min(2, int(lyr.get("renderScale", lyr.get("render_scale", 2)) or 2)))
            render_web_overlay_sequence(
                template_ref=tpl_ref,
                width=W,
                height=H,
                fps=fps,
                duration_ms=ov_dur_ms,
                props=props_l,
                cache_dir=os.path.join(root, ".overlay_cache"),
                base_dirs=[os.path.join(root, "scenes", sid_w), root],
                aspect=str(sc_w.get("aspect") or eff_aspect),
                require_non_empty=bool(lyr.get("requireNonEmpty", True)),
                beat_map=beat_map_w,
                timeline_offset_ms=shot_beat_off_w + in_ms_l,
                render_scale=ov_rs_w,
            )

    # Multi-track audio mixdown (music + film/scene SFX + J/L-cut scene stems + direction.audio_mix)
    tmp_audio_dir = tempfile.TemporaryDirectory()
    mix_wav_path: str | None = None
    try:
        if not strip_audio:
            mix_wav_path = build_film_audio_mix(
                root,
                film,
                resolved_clips,
                total_ms,
                os.path.join(tmp_audio_dir.name, "mix.wav"),
                scene_only=bool(scene_id),
            )
    except Exception:
        tmp_audio_dir.cleanup()
        raise

    os.makedirs(os.path.dirname(os.path.abspath(out_mp4_path)), exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "pipe:0",
    ]
    total_s = total_ms / 1000.0
    if mix_wav_path and os.path.exists(mix_wav_path):
        cmd += ["-i", mix_wav_path, "-t", f"{total_s:.3f}", "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k", "-shortest"]
    elif strip_audio:
        cmd += ["-an"]
    else:
        cmd += [
            "-f", "lavfi", "-t", f"{total_s:.3f}", "-i", "anullsrc=r=44100:cl=stereo",
            "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest",
        ]

    use_vt = bool(hw_accel and _has_videotoolbox())
    if eff_profile == "proxy":
        encoder_name = "libx264"
        cmd += [
            "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_mp4_path,
        ]
    elif use_vt:
        encoder_name = "h264_videotoolbox"
        cmd += [
            "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "h264_videotoolbox", "-b:v", "10M", "-maxrate", "16M", "-allow_sw", "1",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_mp4_path,
        ]
    else:
        encoder_name = "libx264"
        cmd += [
            "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_mp4_path,
        ]

    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None

        # Precompute clip start times + pre-warm bridge and scene video caches in main process
        bridge_cache: dict[str, list[str]] = {}
        clip_spans = []
        acc = 0
        for idx, cl in enumerate(resolved_clips):
            if idx > 0 and cl.get("transition") == "video-bridge" and cl.get("transitionVideo"):
                bpath = _resolve_asset_path(root, cl["sceneId"], cl["transitionVideo"])
                if bpath and bpath not in bridge_cache:
                    bridge_cache[bpath] = _extract_video_frames(root, bpath, fps=fps, out_w=W, out_h=H)
            cur_r = renderers[cl["sceneId"]]
            for l in cur_r.sc.get("layers") or []:
                if l.get("type") == "video" and l.get("file"):
                    fp = _resolve_asset_path(root, cl["sceneId"], l["file"])
                    base_vfps = int(l.get("videoFps") or cur_r.sc.get("fps") or 30)
                    vfps_w = int(fps) if eff_profile == "proxy" else base_vfps
                    tw_w = W if eff_profile == "proxy" else int(l.get("targetW") or W)
                    th_w = H if eff_profile == "proxy" else int(l.get("targetH") or H)
                    cur_r._video_frames(fp, fps=vfps_w, out_w=tw_w, out_h=th_w)
                elif l.get("type") == "rgbaSequence" and (l.get("file") or l.get("path")):
                    fp = _resolve_asset_path(root, cl["sceneId"], str(l.get("file") or l.get("path")))
                    base_rfps = int(l.get("fps") or cur_r.sc.get("fps") or 30)
                    rfps_w = int(fps) if eff_profile == "proxy" else base_rfps
                    tw_w = W if eff_profile == "proxy" else int(l.get("targetW") or W)
                    th_w = H if eff_profile == "proxy" else int(l.get("targetH") or H)
                    cur_r._rgba_sequence_frames(fp, fps=rfps_w, out_w=tw_w, out_h=th_w)
            clip_spans.append((idx, acc, acc + cl["durationMs"], cl))
            acc += cl["durationMs"]

        n_workers = recommended_render_workers(workers, studio="celstudio")
        use_parallel = (int(n_workers) > 1) and (total_frames >= 60)

        if use_parallel:
            try:
                can_spawn = bool(sys.argv and sys.argv[0] and os.path.exists(sys.argv[0]))
                if os.name == "posix" and threading.active_count() == 1:
                    mp_ctx = multiprocessing.get_context("fork")
                elif can_spawn:
                    mp_ctx = multiprocessing.get_context("spawn")
                else:
                    mp_ctx = None
                if mp_ctx is None:
                    use_parallel = False
                else:
                    chunk_size = min(30, max(16, math.ceil(total_frames / (int(n_workers) * 2))))
                    chunks = [list(range(i, min(total_frames, i + chunk_size))) for i in range(0, total_frames, chunk_size)]
                    tasks = [
                        (root, resolved_clips, clip_spans, bridge_cache, ch, W, H, fps, show_easter_eggs, gpu_accel, show_subtitles, eff_profile, fps)
                        for ch in chunks
                    ]
                    with concurrent.futures.ProcessPoolExecutor(max_workers=int(n_workers), mp_context=mp_ctx) as pool:
                        for frame_list in pool.map(_render_film_chunk_worker, tasks):
                            for raw_bytes in frame_list:
                                try:
                                    proc.stdin.write(raw_bytes)
                                except BrokenPipeError:
                                    break
                            else:
                                continue
                            break
            except Exception:
                use_parallel = False

        if not use_parallel:
            for fidx in range(total_frames):
                raw_bytes = _render_frame_from_spans(
                    renderers, resolved_clips, clip_spans, bridge_cache, root, fidx, W, H, fps, show_easter_eggs, gpu_accel=gpu_accel, show_subtitles=show_subtitles, render_profile=eff_profile, target_fps=fps
                )
                try:
                    proc.stdin.write(raw_bytes)
                except BrokenPipeError:
                    break

        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        stderr = proc.stderr.read().decode("utf-8", "ignore") if proc.stderr else ""
        rc = proc.wait(timeout=180)
        if rc != 0 or not os.path.exists(out_mp4_path):
            raise RuntimeError(f"ffmpeg render failed (exit {rc}): {stderr[-300:]}")
    finally:
        tmp_audio_dir.cleanup()
        try:
            get_metal_client(root).close()
        except Exception:
            pass

    silent_path_res: str | None = None
    if dual_export and not strip_audio:
        stem, ext = os.path.splitext(out_mp4_path)
        target_sil = os.path.abspath(silent_out_mp4) if silent_out_mp4 else f"{stem}_lydloes{ext or '.mp4'}"
        os.makedirs(os.path.dirname(target_sil), exist_ok=True)
        sil_proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", out_mp4_path, "-c:v", "copy", "-an", "-movflags", "+faststart", target_sil],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if sil_proc.returncode != 0 or not os.path.exists(target_sil):
            raise RuntimeError(f"Silent dual-export remux failed: {sil_proc.stderr.strip()}")
        silent_path_res = target_sil

    m_info = get_metal_info(root)
    res_dict = {
        "ok": True,
        "path": out_mp4_path,
        "renderProfile": eff_profile,
        "encoder": encoder_name,
        "gpuAccel": bool(gpu_accel and m_info.get("metal")),
        "metalDevice": m_info.get("device") if (gpu_accel and m_info.get("metal")) else None,
        "width": W,
        "height": H,
        "fps": fps,
        "frames": total_frames,
        "durationMs": total_ms,
        "sizeBytes": os.path.getsize(out_mp4_path),
    }
    if silent_path_res is not None:
        res_dict["silentOutMp4"] = silent_path_res
        res_dict["silent_out_mp4"] = silent_path_res
    return res_dict


def render_scene_frame(root, scene, t_ms, width=640, show_easter_eggs=True, gpu_accel=True, show_subtitles=True, hide_layer_ids=None, hide_roles=None):
    return SceneRenderer(root, scene).render(
        float(t_ms), out_w=int(width), show_easter_eggs=show_easter_eggs,
        gpu_accel=gpu_accel, show_subtitles=show_subtitles,
        hide_layer_ids=hide_layer_ids, hide_roles=hide_roles,
    )


def _label(img, text):
    d = ImageDraw.Draw(img)
    f = _font(max(12, img.size[0] // 22))
    w = d.textlength(text, font=f)
    d.rectangle((0, 0, w + 12, f.size + 8), fill=(0, 0, 0))
    d.text((6, 3), text, font=f, fill=(255, 220, 140))


def scene_contact_sheet(root, scene, n=8, width=1600, cols=4, show_subtitles=True, hide_layer_ids=None, hide_roles=None):
    dur = float(resolve_scene_take(scene).get("durationMs") or 5000)
    n = max(1, min(int(n), 24))
    cols = max(1, min(cols, n))
    rows = math.ceil(n / cols)
    cell_w = width // cols
    r = SceneRenderer(root, scene)
    frames = []
    for i in range(n):
        t = dur * i / max(1, n - 1)
        im = r.render(t, out_w=cell_w, show_subtitles=show_subtitles, hide_layer_ids=hide_layer_ids, hide_roles=hide_roles)
        _label(im, f"{t/1000:.2f}s")
        frames.append(im)
    cw, ch = frames[0].size
    sheet = Image.new("RGB", (cw * cols, ch * rows), (20, 18, 15))
    for i, im in enumerate(frames):
        sheet.paste(im, ((i % cols) * cw, (i // cols) * ch))
    return sheet


def film_contact_sheet(root, film, per_clip=3, width=1600, cols=6, show_subtitles=True, hide_layer_ids=None, hide_roles=None):
    cells = []
    for ci, clip in enumerate(film.get("clips", []), 1):
        sp = os.path.join(root, "scenes", clip.get("sceneId", ""), "scene.json")
        if not os.path.exists(sp):
            continue
        sc = json.load(open(sp, encoding="utf-8"))
        r = SceneRenderer(root, sc)
        dur = float(clip.get("durationMs") or sc.get("durationMs") or 3000)
        for j in range(per_clip):
            t = dur * j / max(1, per_clip - 1)
            cells.append((r, t, f"Clip {ci} · {t/1000:.1f}s" + (f" -> {clip.get('transition')}" if j == per_clip - 1 else "")))
    if not cells:
        return Image.new("RGB", (400, 100), (20, 18, 15))
    cols = max(1, min(cols, len(cells)))
    cell_w = width // cols
    imgs = []
    for r, t, lab in cells:
        im = r.render(t, out_w=cell_w, show_subtitles=show_subtitles, hide_layer_ids=hide_layer_ids, hide_roles=hide_roles)
        _label(im, lab)
        imgs.append(im)
    cw, ch = imgs[0].size
    rows = math.ceil(len(imgs) / cols)
    sheet = Image.new("RGB", (cw * cols, ch * rows), (20, 18, 15))
    for i, im in enumerate(imgs):
        sheet.paste(im, ((i % cols) * cw, (i // cols) * ch))
    return sheet


def action_contact_sheet(root, char_id, action_id, width=1600, cols=6):
    adir = os.path.join(root, "library", char_id, "actions", action_id)
    ajson = os.path.join(adir, "action.json")
    if not os.path.exists(ajson):
        return Image.new("RGB", (400, 100), (20, 18, 15))
    action = json.load(open(ajson, encoding="utf-8"))
    frames = [f for f in action.get("frames", []) if f.get("enabled", True) is not False]
    if not frames:
        return Image.new("RGB", (400, 100), (20, 18, 15))
    fw, fh = int(action.get("canvasW", 440)), int(action.get("canvasH", 620))
    cols = max(1, min(int(cols), len(frames)))
    rows = math.ceil(len(frames) / cols)
    cell_w = max(80, int(width) // cols)
    cell_h = max(80, round(cell_w * fh / max(1, fw)))
    sheet = Image.new("RGB", (cell_w * cols, cell_h * rows), (244, 239, 230))
    for i, f in enumerate(frames):
        fp = os.path.join(adir, "frames", f["file"])
        cell = Image.new("RGBA", (cell_w, cell_h), (244, 239, 230, 255))
        if os.path.exists(fp):
            im = Image.open(fp).convert("RGBA").resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            cell.alpha_composite(im)
        rgb = cell.convert("RGB")
        _label(rgb, f"#{i+1} {f.get('durationMs', 100)}ms")
        sheet.paste(rgb, ((i % cols) * cell_w, (i // cols) * cell_h))
    return sheet


def to_png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
