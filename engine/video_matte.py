"""CelStudio v8.4 Video Person/Subject Occlusion Matting using Apple Vision batch mode + fallback."""

import json
import os
import shutil
import subprocess
import tempfile
import numpy as np
from PIL import Image, ImageFilter

from engine.depth_matte import _fallback_saliency_mask, ensure_vision_binary
from engine.studio_fabric import heavy_compute_guard


def generate_video_occlusion_matte(
    root: str,
    video_path: str,
    out_dir: str,
    fps: int = 15,
    target_w: int = 1080,
    target_h: int = 1920,
    max_frames: int = 180,
    mode: str = "person",
    feather_px: int = 3,
) -> dict:
    """Decode video frames via FFmpeg and generate time-indexed grayscale foreground/person mattes."""
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")
    fps = max(5, min(30, int(fps)))
    target_w = max(64, int(target_w))
    target_h = max(64, int(target_h))
    os.makedirs(out_dir, exist_ok=True)

    tmp_in = tempfile.mkdtemp(prefix="cel_vmatte_in_")
    tmp_raw = tempfile.mkdtemp(prefix="cel_vmatte_raw_")
    try:
        vf = f"fps={fps},scale={target_w}:{target_h}:force_original_aspect_ratio=increase,crop={target_w}:{target_h}"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-vf", vf, "-frames:v", str(max_frames), os.path.join(tmp_in, "f_%05d.jpg")],
            check=True,
        )
        src_files = sorted(f for f in os.listdir(tmp_in) if f.endswith(".jpg"))
        if not src_files:
            raise RuntimeError("No frames decoded for video matting")

        vision_bin = ensure_vision_binary()
        vision_hits = 0
        vision_ok = False
        if vision_bin:
            with heavy_compute_guard("vision_segment_video_batch", studio="celstudio"):
                proc = subprocess.run(
                    [vision_bin, "--batch", tmp_in, tmp_raw, mode],
                    capture_output=True, text=True, timeout=180,
                )
            vision_ok = (proc.returncode == 0)

        frame_names: list[str] = []
        fg_ratios: list[float] = []
        for idx, fn in enumerate(src_files):
            stem = os.path.splitext(fn)[0]
            raw_matte_p = os.path.join(tmp_raw, f"{stem}.png")
            mask_im: Image.Image | None = None
            if os.path.exists(raw_matte_p):
                with Image.open(raw_matte_p) as m_im:
                    cand = m_im.convert("L")
                    if cand.size != (target_w, target_h):
                        cand = cand.resize((target_w, target_h), Image.Resampling.BILINEAR)
                    ratio = float((np.asarray(cand) > 96).mean())
                    if 0.005 <= ratio <= 0.96:
                        mask_im = cand
                        vision_hits += 1
                    elif mode == "person" and vision_ok and ratio < 0.005:
                        # Strict empty-person frame: keep unoccluded instead of leaking background saliency
                        mask_im = Image.new("L", (target_w, target_h), 0)

            if mask_im is None:
                with Image.open(os.path.join(tmp_in, fn)) as src_im:
                    mask_im = _fallback_saliency_mask(src_im.convert("RGB"))

            if feather_px > 0:
                mask_im = mask_im.filter(ImageFilter.GaussianBlur(radius=float(feather_px)))

            fg_ratios.append(round(float((np.asarray(mask_im) > 96).mean()), 4))
            out_name = f"matte_{idx:05d}.png"
            mask_im.save(os.path.join(out_dir, out_name), optimize=True)
            frame_names.append(out_name)

        backend = f"apple_vision:{mode}" if vision_hits >= max(1, len(src_files) // 2) else "numpy_saliency"
        manifest = {
            "ok": True,
            "fps": fps,
            "width": target_w,
            "height": target_h,
            "frameCount": len(frame_names),
            "visionHits": vision_hits,
            "meanFgRatio": round(float(sum(fg_ratios) / max(1, len(fg_ratios))), 4),
            "backend": backend,
            "mode": mode,
            "frames": frame_names,
        }
        with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as mf:
            json.dump(manifest, mf, ensure_ascii=False, indent=2)
        return {**manifest, "outDir": out_dir}
    finally:
        shutil.rmtree(tmp_in, ignore_errors=True)
        shutil.rmtree(tmp_raw, ignore_errors=True)


def load_matte_manifest(matte_dir: str) -> dict | None:
    if not matte_dir:
        return None
    mp = os.path.join(matte_dir, "manifest.json")
    if not os.path.exists(mp):
        return None
    try:
        with open(mp, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def pick_matte_frame_path(matte_dir: str, manifest: dict | None, t_ms: float, loop: bool = True) -> str | None:
    if not manifest or not manifest.get("frames"):
        return None
    frames = manifest["frames"]
    fps = max(1.0, float(manifest.get("fps") or 15.0))
    idx = int(round(max(0.0, float(t_ms)) / 1000.0 * fps))
    idx = (idx % len(frames)) if loop else min(idx, len(frames) - 1)
    p = os.path.join(matte_dir, frames[idx])
    return p if os.path.exists(p) else None
