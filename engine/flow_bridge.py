"""Hybrid Flow-Bro Orkestrator med Sømkalibrering (flow_bridge/1.0).

Automatiserer bro-forberedelse og -samling mellem live-action / animerede klip og Google Flow-genererede broer:
- `prepare_flow_bridge`: udtrækker eksakte BT.709 udgangs-/indgangsframes, luma/kontrast/RGB/korn-statistik & Flow handoff-spec.
- `calibrate_flow_bridge_clip`: kalibrerer luma/kontrast/farve (blød rampe mellem exit-anker ved t=0 og entry-anker ved t=1),
  valgfri hastighed/FPS-retime og kornmatch.
- `verify_flow_bridge_seam`: måler sub-pixel phase-correlation hop (`entry_jump_px`, `exit_jump_px`) og BT.709 `dluma`,
  skriver `seam_metrics.json` (pass gate: `< 0.5 px`) samt 3-frame søm-kontaktark (`seam_strip.png`).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.studio_fabric import atomic_write_json as _atomic_write_json

FLOW_BRIDGE_SCHEMA_VERSION = "flow_bridge/1.0"
DEFAULT_MAX_JUMP_PX = 0.5


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _load_font(size: int = 14) -> ImageFont.ImageFont:
    for p in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size=max(10, int(size)))
            except Exception:
                pass
    return ImageFont.load_default()


def _probe_video(path: Path) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,avg_frame_rate",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        info = json.loads(proc.stdout)
    except Exception as exc:
        raise StudioToolError("INVALID_MEDIA", f"ffprobe fejlede på '{path}': {exc}") from exc
    streams = info.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if vstream is None:
        raise StudioToolError("INVALID_MEDIA", f"Ingen videostream i '{path}'")

    def _parse_fps(val: str | None) -> float:
        if not val or val == "0/0":
            return 0.0
        if "/" in val:
            num, den = val.split("/", 1)
            return float(num) / float(den) if float(den) != 0 else 0.0
        return float(val)

    fps = _parse_fps(vstream.get("avg_frame_rate")) or _parse_fps(vstream.get("r_frame_rate")) or 25.0
    duration = float((info.get("format") or {}).get("duration") or 0.0)
    return {
        "duration_sec": round(duration, 4),
        "fps": round(fps, 4),
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
    }


def _bt709_luma(rgb: np.ndarray) -> np.ndarray:
    f = rgb.astype(np.float32, copy=False)
    return 0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]


def _estimate_grain_sigma(rgb: np.ndarray) -> float:
    luma = _bt709_luma(rgb)
    if luma.shape[0] < 4 or luma.shape[1] < 4:
        return 0.0
    # Simple Laplacian high-pass noise estimator
    lap = (
        4.0 * luma[1:-1, 1:-1]
        - luma[:-2, 1:-1]
        - luma[2:, 1:-1]
        - luma[1:-1, :-2]
        - luma[1:-1, 2:]
    )
    mad = float(np.median(np.abs(lap - np.median(lap))))
    sigma = (mad / 0.6745) / math.sqrt(20.0)
    return round(float(max(0.0, sigma)), 3)


def _frame_stats(rgb: np.ndarray) -> dict[str, Any]:
    f = rgb.astype(np.float32)
    luma = _bt709_luma(f)
    return {
        "luma_mean": round(float(np.mean(luma)), 3),
        "luma_std": round(float(np.std(luma)), 3),
        "rgb_mean": [round(float(np.mean(f[..., i])), 3) for i in range(3)],
        "rgb_std": [round(float(np.std(f[..., i])), 3) for i in range(3)],
        "grain_sigma": _estimate_grain_sigma(rgb),
        "width": int(rgb.shape[1]),
        "height": int(rgb.shape[0]),
    }


def _extract_bt709_frame(video_path: Path, time_sec: float, out_png: Path) -> tuple[np.ndarray, bool]:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, float(time_sec)):.4f}",
        "-i", str(video_path),
        "-frames:v", "1",
        "-vf", "colorspace=bt709:iall=bt709:fast=1",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-colorspace", "bt709",
        str(out_png),
    ]
    converted = True
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0 or not out_png.is_file() or out_png.stat().st_size == 0:
        # Fallback without colorspace filter if input lacks color tags (report honestly!)
        converted = False
        cmd_fb = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, float(time_sec)):.4f}",
            "-i", str(video_path),
            "-frames:v", "1",
            "-pix_fmt", "rgb24",
            str(out_png),
        ]
        res2 = subprocess.run(cmd_fb, capture_output=True, text=True, timeout=30)
        if res2.returncode != 0 or not out_png.is_file():
            raise StudioToolError("INVALID_MEDIA", f"Kunne ikke udtrække frame fra '{video_path}': {res2.stderr}")
    with Image.open(out_png) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8), converted


def _read_video_frames_rgb(video_path: Path, max_frames: int = 300) -> tuple[list[np.ndarray], float]:
    meta = _probe_video(video_path)
    fps = float(meta["fps"] or 25.0)
    with tempfile.TemporaryDirectory(prefix="flow_bridge_frames_") as td:
        pattern = str(Path(td) / "f_%05d.png")
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-frames:v", str(int(max_frames)),
            "-pix_fmt", "rgb24",
            pattern,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise StudioToolError("INVALID_MEDIA", f"Frame-dekodning fejlede for '{video_path}': {res.stderr}")
        files = sorted(Path(td).glob("f_*.png"))
        frames = [np.asarray(Image.open(fp).convert("RGB"), dtype=np.uint8) for fp in files]
    if not frames:
        raise StudioToolError("INVALID_MEDIA", f"Ingen frames i '{video_path}'")
    return frames, fps


def _write_video_from_frames(frames: list[np.ndarray], out_mp4: Path, fps: float) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    h, w, _ = frames[0].shape
    # Ensure even dimensions for libx264 yuv420p
    ew = w - (w % 2)
    eh = h - (h % 2)
    with tempfile.TemporaryDirectory(prefix="flow_bridge_enc_") as td:
        for i, fr in enumerate(frames):
            im = Image.fromarray(fr[:eh, :ew])
            im.save(Path(td) / f"f_{i:05d}.png")
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", f"{float(fps):.4f}",
            "-i", str(Path(td) / "f_%05d.png"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "18",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if res.returncode != 0:
            raise StudioToolError("PROCESS_SPAWN_FAILED", f"FFmpeg encoding fejlede: {res.stderr}")


def _parabolic_peak(arr: np.ndarray, idx: int, length: int) -> float:
    prev_v = float(arr[(idx - 1) % length])
    curr_v = float(arr[idx])
    next_v = float(arr[(idx + 1) % length])
    denom = prev_v - 2.0 * curr_v + next_v
    if abs(denom) < 1e-8:
        return 0.0
    return float(np.clip(0.5 * (prev_v - next_v) / denom, -0.5, 0.5))


def estimate_subpixel_shift_detail(frame_a: np.ndarray, frame_b: np.ndarray) -> tuple[float | None, str]:
    """Estimate sub-pixel shift via FFT phase correlation (fail-closed on low-texture frames)."""
    h = min(frame_a.shape[0], frame_b.shape[0])
    w = min(frame_a.shape[1], frame_b.shape[1])
    if h < 8 or w < 8:
        return None, "insufficient_size"
    ga = _bt709_luma(frame_a[:h, :w])
    gb = _bt709_luma(frame_b[:h, :w])
    std_a = float(np.std(ga))
    std_b = float(np.std(gb))
    mean_diff = float(np.mean(np.abs(ga - gb)))

    # Flat/solid frames: pass ONLY when both frames are flat AND essentially identical.
    if std_a < 1.0 or std_b < 1.0:
        if std_a < 1.0 and std_b < 1.0 and mean_diff < 1.0:
            return 0.0, "flat_identical"
        return None, "insufficient_texture"

    if mean_diff < 0.35:
        return 0.0, "identical"

    ga = ga - np.mean(ga)
    gb = gb - np.mean(gb)
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    fa = np.fft.fft2(ga * win)
    fb = np.fft.fft2(gb * win)
    cross = fa * np.conj(fb)
    mag = np.abs(cross)
    norm_cross = cross / np.maximum(mag, 1e-8)
    corr = np.fft.ifft2(norm_cross).real

    peak_idx = int(np.argmax(corr))
    py, px = divmod(peak_idx, w)
    sub_y = _parabolic_peak(corr[:, px], py, h)
    sub_x = _parabolic_peak(corr[py, :], px, w)

    dy = (py if py <= h // 2 else py - h) + sub_y
    dx = (px if px <= w // 2 else px - w) + sub_x
    return round(float(math.hypot(dx, dy)), 4), "measured"


def estimate_subpixel_shift_px(frame_a: np.ndarray, frame_b: np.ndarray) -> float | None:
    """Return sub-pixel shift in pixels, or None when texture is insufficient (fail-closed)."""
    shift, _status = estimate_subpixel_shift_detail(frame_a, frame_b)
    return shift


def prepare_flow_bridge(
    incoming_video: str | Path,
    outgoing_video: str | Path,
    out_dir: str | Path,
    *,
    exit_time_sec: float | None = None,
    entry_time_sec: float = 0.0,
    fps: float | None = None,
    prompt_hint: str = "",
) -> dict[str, Any]:
    """Extract exact BT.709 exit/entry anchor frames & write Flow handoff manifest."""
    inc_p = Path(incoming_video).resolve()
    out_p = Path(outgoing_video).resolve()
    dest = Path(out_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    inc_meta = _probe_video(inc_p)
    out_meta = _probe_video(out_p)
    target_fps = float(fps or inc_meta["fps"] or 25.0)
    eff_exit_t = float(exit_time_sec) if exit_time_sec is not None else max(0.0, inc_meta["duration_sec"] - (1.0 / target_fps))

    exit_png = dest / "exit_anchor.png"
    entry_png = dest / "entry_anchor.png"
    exit_rgb, exit_conv = _extract_bt709_frame(inc_p, eff_exit_t, exit_png)
    entry_rgb, entry_conv = _extract_bt709_frame(out_p, float(entry_time_sec), entry_png)

    exit_stats = _frame_stats(exit_rgb)
    entry_stats = _frame_stats(entry_rgb)

    manifest = {
        "schema_version": FLOW_BRIDGE_SCHEMA_VERSION,
        "created_at": _utc_now(),
        "color_space": "BT.709",
        "color_space_converted": bool(exit_conv and entry_conv),
        "target_fps": round(target_fps, 4),
        "incoming_video": str(inc_p),
        "outgoing_video": str(out_p),
        "exit_time_sec": round(eff_exit_t, 4),
        "entry_time_sec": round(float(entry_time_sec), 4),
        "exit_anchor_png": str(exit_png),
        "entry_anchor_png": str(entry_png),
        "exit_stats": exit_stats,
        "entry_stats": entry_stats,
        "target_grain_sigma": round((exit_stats["grain_sigma"] + entry_stats["grain_sigma"]) * 0.5, 3),
        "flow_prompt_spec": {
            "mode": "first_last_frame_bridge",
            "first_frame": str(exit_png),
            "last_frame": str(entry_png),
            "prompt": (prompt_hint or "Smooth continuous camera transition matching lighting, palette, and motion momentum.").strip(),
            "color_contract": "Match BT.709 luminance and contrast strictly at frame 0 and final frame.",
        },
    }
    manifest_path = dest / "flow_bridge_manifest.json"
    _atomic_write_json(manifest_path, manifest)
    manifest["manifest_path"] = str(manifest_path)
    return manifest


def _apply_stats_match(frame: np.ndarray, src_mean: np.ndarray, src_std: np.ndarray, dst_mean: np.ndarray, dst_std: np.ndarray, blend: float) -> np.ndarray:
    f = frame.astype(np.float32)
    safe_src_std = np.maximum(src_std, 1.0)
    safe_dst_std = np.maximum(dst_std, 1.0)
    ratio = np.clip(safe_dst_std / safe_src_std, 0.4, 2.5)
    matched = (f - src_mean) * ratio + dst_mean
    out = f * (1.0 - blend) + matched * blend
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


def calibrate_flow_bridge_clip(
    bridge_mp4: str | Path,
    exit_anchor_png: str | Path,
    entry_anchor_png: str | Path,
    out_mp4: str | Path,
    *,
    target_fps: float = 25.0,
    match_grain: bool = True,
    target_duration_sec: float | None = None,
) -> dict[str, Any]:
    """Stream-calibrate bridge clip (1 frame in RAM at a time, M1 8 GB safe) with FPS resampling & BT.709 tags."""
    bridge_p = Path(bridge_mp4).resolve()
    meta = _probe_video(bridge_p)
    src_fps = float(meta["fps"] or 25.0)
    src_dur = float(meta["duration_sec"] or 0.0)
    w = int(meta["width"] or 0)
    h = int(meta["height"] or 0)
    if w < 2 or h < 2:
        raise StudioToolError("INVALID_MEDIA", f"Ugyldig video-størrelse i '{bridge_p}': {w}x{h}")
    ew = w - (w % 2)
    eh = h - (h % 2)

    exit_rgb = np.asarray(Image.open(exit_anchor_png).convert("RGB"), dtype=np.uint8)
    entry_rgb = np.asarray(Image.open(entry_anchor_png).convert("RGB"), dtype=np.uint8)
    with tempfile.TemporaryDirectory(prefix="flow_bridge_anchors_") as atd:
        first_src, _ = _extract_bt709_frame(bridge_p, 0.0, Path(atd) / "first.png")
        last_t = max(0.0, src_dur - max(0.05, 1.5 / max(1.0, src_fps)))
        last_src, _ = _extract_bt709_frame(bridge_p, last_t, Path(atd) / "last.png")

    exit_mean = np.mean(exit_rgb.astype(np.float32), axis=(0, 1))
    exit_std = np.std(exit_rgb.astype(np.float32), axis=(0, 1))
    entry_mean = np.mean(entry_rgb.astype(np.float32), axis=(0, 1))
    entry_std = np.std(entry_rgb.astype(np.float32), axis=(0, 1))

    first_mean = np.mean(first_src.astype(np.float32), axis=(0, 1))
    first_std = np.std(first_src.astype(np.float32), axis=(0, 1))
    last_mean = np.mean(last_src.astype(np.float32), axis=(0, 1))
    last_std = np.std(last_src.astype(np.float32), axis=(0, 1))

    target_grain = (_estimate_grain_sigma(exit_rgb) + _estimate_grain_sigma(entry_rgb)) * 0.5
    rng = np.random.default_rng(2026)

    vf_parts: list[str] = []
    eff_dur = src_dur if src_dur > 0.0 else 0.04
    if target_duration_sec is not None and target_duration_sec > 0.05 and src_dur > 0.05:
        eff_dur = float(target_duration_sec)
        ratio = eff_dur / src_dur
        vf_parts.append(f"setpts={ratio:.6f}*PTS")
        vf_parts.append(f"fps={float(target_fps):.4f}")
    elif abs(src_fps - float(target_fps)) > 0.01:
        vf_parts.append(f"fps={float(target_fps):.4f}")
    if ew != w or eh != h:
        vf_parts.append(f"crop={ew}:{eh}:0:0")

    n_est = max(2, int(round(eff_dur * float(target_fps))))
    out_p = Path(out_mp4).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    frame_bytes = ew * eh * 3

    dec_cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(bridge_p)]
    if vf_parts:
        dec_cmd += ["-vf", ",".join(vf_parts)]
    dec_cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]

    enc_cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{ew}x{eh}", "-r", f"{float(target_fps):.4f}", "-i", "pipe:0",
        "-vf", "scale=out_color_matrix=bt709:out_range=tv",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "18",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-movflags", "+faststart",
        str(out_p),
    ]

    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert dec.stdout is not None and enc.stdin is not None
    n_written = 0
    first_after_luma = 0.0
    last_after_luma = 0.0
    try:
        while True:
            buf = dec.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            fr = np.frombuffer(buf, dtype=np.uint8).reshape((eh, ew, 3))
            u = min(1.0, float(n_written) / float(max(1, n_est - 1)))
            w_entry = 0.5 - 0.5 * math.cos(math.pi * u)
            src_m = first_mean * (1.0 - w_entry) + last_mean * w_entry
            src_s = first_std * (1.0 - w_entry) + last_std * w_entry
            dst_m = exit_mean * (1.0 - w_entry) + entry_mean * w_entry
            dst_s = exit_std * (1.0 - w_entry) + entry_std * w_entry
            cal = _apply_stats_match(fr, src_m, src_s, dst_m, dst_s, blend=1.0)

            if match_grain and target_grain > 0.25:
                cur_g = _estimate_grain_sigma(cal)
                add_sigma = max(0.0, target_grain - cur_g)
                if add_sigma > 0.2:
                    noise = rng.normal(0.0, min(add_sigma, 4.0), size=cal.shape).astype(np.float32)
                    cal = np.clip(cal.astype(np.float32) + noise, 0.0, 255.0).astype(np.uint8)

            luma_val = float(np.mean(_bt709_luma(cal)))
            if n_written == 0:
                first_after_luma = luma_val
            last_after_luma = luma_val
            enc.stdin.write(cal.tobytes())
            n_written += 1
    finally:
        if dec.stdout:
            dec.stdout.close()
        if enc.stdin:
            enc.stdin.close()
        dec_err = dec.stderr.read().decode("utf-8", errors="replace") if dec.stderr else ""
        enc_err = enc.stderr.read().decode("utf-8", errors="replace") if enc.stderr else ""
        dec_rc = dec.wait(timeout=60)
        enc_rc = enc.wait(timeout=90)
    if dec_rc != 0:
        raise StudioToolError("INVALID_MEDIA", f"Frame-dekodning fejlede: {dec_err}")
    if enc_rc != 0:
        raise StudioToolError("PROCESS_SPAWN_FAILED", f"FFmpeg encoding fejlede: {enc_err}")
    if n_written == 0:
        raise StudioToolError("INVALID_MEDIA", f"Ingen frames dekodet fra '{bridge_p}'")

    return {
        "schema_version": FLOW_BRIDGE_SCHEMA_VERSION,
        "calibrated_mp4": str(out_p),
        "source_fps": round(src_fps, 4),
        "target_fps": round(float(target_fps), 4),
        "frame_count": n_written,
        "streamed": True,
        "target_grain_sigma": round(float(target_grain), 3),
        "entry_luma_before": round(float(np.mean(_bt709_luma(first_src))), 3),
        "entry_luma_after": round(first_after_luma, 3),
        "exit_luma_before": round(float(np.mean(_bt709_luma(last_src))), 3),
        "exit_luma_after": round(last_after_luma, 3),
    }


def _build_seam_strip_image(
    inc_last: np.ndarray,
    br_first: np.ndarray,
    br_last: np.ndarray,
    out_first: np.ndarray,
    metrics: dict[str, Any],
) -> Image.Image:
    cell_w, cell_h = 300, 180
    pad = 10
    header_h = 38
    canvas_w = 4 * cell_w + 5 * pad
    canvas_h = header_h + cell_h + 44
    im = Image.new("RGB", (canvas_w, canvas_h), (18, 20, 26))
    draw = ImageDraw.Draw(im)
    f_title = _load_font(16)
    f_lbl = _load_font(12)
    status = "PASS" if metrics.get("passed") else "FAIL"
    e_txt = f"{metrics['entry_jump_px']:.3f}px" if metrics.get("entry_jump_px") is not None else "N/A(LOWTEX)"
    x_txt = f"{metrics['exit_jump_px']:.3f}px" if metrics.get("exit_jump_px") is not None else "N/A(LOWTEX)"
    hdr = f"Flow Bridge Seam [{status}] | entry={e_txt} dluma={metrics['entry_dluma']:.2f} | exit={x_txt} dluma={metrics['exit_dluma']:.2f}"
    draw.text((pad, 10), hdr, fill=(140, 235, 165) if metrics.get("passed") else (255, 140, 120), font=f_title)

    items = [
        ("INC LAST", inc_last),
        ("BRIDGE FIRST", br_first),
        ("BRIDGE LAST", br_last),
        ("OUT FIRST", out_first),
    ]
    for i, (label, arr) in enumerate(items):
        x0 = pad + i * (cell_w + pad)
        y0 = header_h
        thumb = Image.fromarray(arr).resize((cell_w, cell_h), Image.Resampling.BILINEAR)
        im.paste(thumb, (x0, y0))
        draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], outline=(100, 108, 126), width=1)
        draw.text((x0 + 4, y0 + cell_h + 6), label, fill=(230, 226, 214), font=f_lbl)
    return im


def verify_flow_bridge_seam(
    incoming_mp4: str | Path,
    calibrated_bridge_mp4: str | Path,
    outgoing_mp4: str | Path,
    out_dir: str | Path,
    *,
    max_jump_px: float = DEFAULT_MAX_JUMP_PX,
    max_dluma: float = 3.0,
) -> tuple[dict[str, Any], Image.Image]:
    """Verify entry & exit seams (fail-closed) and emit `seam_metrics.json` + `seam_strip.png`."""
    dest = Path(out_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    inc_meta = _probe_video(Path(incoming_mp4))
    br_meta = _probe_video(Path(calibrated_bridge_mp4))

    with tempfile.TemporaryDirectory(prefix="flow_bridge_verify_") as vtd:
        vt = Path(vtd)
        inc_last, c1 = _extract_bt709_frame(Path(incoming_mp4), max(0.0, inc_meta["duration_sec"] - 1.0 / max(1.0, inc_meta["fps"])), vt / "inc_last.png")
        br_first, c2 = _extract_bt709_frame(Path(calibrated_bridge_mp4), 0.0, vt / "br_first.png")
        br_last, c3 = _extract_bt709_frame(Path(calibrated_bridge_mp4), max(0.0, br_meta["duration_sec"] - 1.0 / max(1.0, br_meta["fps"])), vt / "br_last.png")
        out_first, c4 = _extract_bt709_frame(Path(outgoing_mp4), 0.0, vt / "out_first.png")

    entry_jump, entry_status = estimate_subpixel_shift_detail(inc_last, br_first)
    exit_jump, exit_status = estimate_subpixel_shift_detail(br_last, out_first)
    entry_dluma = abs(float(np.mean(_bt709_luma(inc_last)) - np.mean(_bt709_luma(br_first))))
    exit_dluma = abs(float(np.mean(_bt709_luma(br_last)) - np.mean(_bt709_luma(out_first))))

    passed = (
        entry_jump is not None
        and exit_jump is not None
        and entry_jump < float(max_jump_px)
        and exit_jump < float(max_jump_px)
        and entry_dluma <= float(max_dluma)
        and exit_dluma <= float(max_dluma)
    )
    metrics = {
        "schema_version": FLOW_BRIDGE_SCHEMA_VERSION,
        "measured_at": _utc_now(),
        "color_space": "BT.709",
        "color_space_converted": bool(c1 and c2 and c3 and c4),
        "max_jump_px": float(max_jump_px),
        "max_dluma": float(max_dluma),
        "entry_jump_px": round(entry_jump, 4) if entry_jump is not None else None,
        "exit_jump_px": round(exit_jump, 4) if exit_jump is not None else None,
        "entry_shift_status": entry_status,
        "exit_shift_status": exit_status,
        "entry_dluma": round(entry_dluma, 3),
        "exit_dluma": round(exit_dluma, 3),
        "passed": bool(passed),
    }
    metrics_path = dest / "seam_metrics.json"
    _atomic_write_json(metrics_path, metrics)
    strip_im = _build_seam_strip_image(inc_last, br_first, br_last, out_first, metrics)
    strip_path = dest / "seam_strip.png"
    strip_im.save(strip_path)
    metrics["seam_metrics_path"] = str(metrics_path)
    metrics["seam_strip_png"] = str(strip_path)
    return metrics, strip_im


def mcp_flow_bridge(args: dict[str, Any], *, root: str | Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    """Unified MCP dispatcher for `flow_bridge`."""
    action = str(args.get("action") or "prepare").strip().lower()
    try:
        base_root = Path(root) if root else Path.cwd()
        out_dir = Path(args.get("outDir") or base_root / ".cache" / "flow_bridge").resolve()
        if action == "prepare":
            manifest = prepare_flow_bridge(
                args["incomingVideo"],
                args["outgoingVideo"],
                out_dir,
                exit_time_sec=args.get("exitTimeSec"),
                entry_time_sec=float(args.get("entryTimeSec", 0.0)),
                fps=args.get("fps"),
                prompt_hint=str(args.get("promptHint") or ""),
            )
            return ok_envelope({"action": "prepare", "manifest": manifest}), None

        if action == "calibrate":
            res = calibrate_flow_bridge_clip(
                args["bridgeMp4"],
                args["exitAnchorPng"],
                args["entryAnchorPng"],
                args.get("outMp4") or str(out_dir / "bridge_calibrated.mp4"),
                target_fps=float(args.get("targetFps", 25.0)),
                match_grain=bool(args.get("matchGrain", True)),
                target_duration_sec=args.get("targetDurationSec"),
            )
            return ok_envelope({"action": "calibrate", "result": res}), None

        if action == "verify":
            metrics, strip_im = verify_flow_bridge_seam(
                args["incomingVideo"],
                args["bridgeMp4"],
                args["outgoingVideo"],
                out_dir,
                max_jump_px=float(args.get("maxJumpPx", DEFAULT_MAX_JUMP_PX)),
                max_dluma=float(args.get("maxDluma", 3.0)),
            )
            return ok_envelope({"action": "verify", "seam_metrics": metrics}), strip_im

        if action == "run_all":
            manifest = prepare_flow_bridge(
                args["incomingVideo"],
                args["outgoingVideo"],
                out_dir,
                exit_time_sec=args.get("exitTimeSec"),
                entry_time_sec=float(args.get("entryTimeSec", 0.0)),
                fps=args.get("fps"),
                prompt_hint=str(args.get("promptHint") or ""),
            )
            cal_mp4 = args.get("outMp4") or str(out_dir / "bridge_calibrated.mp4")
            cal = calibrate_flow_bridge_clip(
                args["bridgeMp4"],
                manifest["exit_anchor_png"],
                manifest["entry_anchor_png"],
                cal_mp4,
                target_fps=float(args.get("targetFps", manifest["target_fps"])),
                match_grain=bool(args.get("matchGrain", True)),
                target_duration_sec=args.get("targetDurationSec"),
            )
            metrics, strip_im = verify_flow_bridge_seam(
                args["incomingVideo"],
                cal_mp4,
                args["outgoingVideo"],
                out_dir,
                max_jump_px=float(args.get("maxJumpPx", DEFAULT_MAX_JUMP_PX)),
                max_dluma=float(args.get("maxDluma", 3.0)),
            )
            return ok_envelope({"action": "run_all", "manifest": manifest, "calibration": cal, "seam_metrics": metrics}), strip_im

        return err_envelope("INVALID_ARGUMENTS", f"Ukendt flow_bridge action: {action}"), None
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
