#!/usr/bin/env python3
"""Extract deterministic visual review strips from any MP4/MOV for film-critic VQQA audits.

Outputs inside --out-dir:
  - 01_motion_strip.png          (4-col grid of evenly spaced frames across the full film)
  - 02_transition_strips.png     (5-col rows: PRE-CLEAR -300ms | START | MID | END | POST +350ms)
  - 03_mobile_360px_strip.png    (2-col grid at exact 360 px native cell width)
  - 04_scene_aliveness_strips.png (5-col rows per scene >= 1.8 s: 4 intra-scene frames | motion heatmap)
  - 05_physics_continuity_strip.png (per-scene optical flow map, flow sparkline, LAB temp bar & light compass)
  - probe_summary.json           (ffprobe metadata, volumedetect, transitions, scene_aliveness, scene_physics)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None  # Pure-Python fallback handled below if needed

try:
    import cv2  # type: ignore
    CV2_AVAILABLE = True
except ImportError:
    cv2 = None  # type: ignore
    CV2_AVAILABLE = False

CELSTUDIO_VENV_PYTHON = "/Users/ianropke/CelStudio/.venv/bin/python"


def _bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    hb = Path("/opt/homebrew/bin") / name
    if hb.exists():
        return str(hb)
    return name


FFMPEG = _bin("ffmpeg")
FFPROBE = _bin("ffprobe")


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/SFNSMono.ttf",
        "/Library/Fonts/Arial.ttf",
    )
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or rate_str == "0/0":
        return 24.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d > 0 else 24.0
        except ValueError:
            return 24.0
    try:
        return float(rate_str)
    except ValueError:
        return 24.0


def probe_video(video_path: Path) -> dict[str, Any]:
    cmd = [
        FFPROBE,
        "-v", "error",
        "-show_entries", "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,pix_fmt,color_space,color_primaries,color_transfer",
        "-of", "json",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not vstream:
        raise RuntimeError(f"No video stream found in {video_path}")

    fps = _parse_fps(vstream.get("avg_frame_rate") or vstream.get("r_frame_rate"))
    duration_s = float((data.get("format") or {}).get("duration") or 0.0)
    info: dict[str, Any] = {
        "input": str(video_path.resolve()),
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "fps": round(fps, 3),
        "duration_s": round(duration_s, 3),
        "total_frames_est": int(round(duration_s * fps)),
        "size_bytes": int((data.get("format") or {}).get("size") or video_path.stat().st_size),
        "codec": vstream.get("codec_name"),
        "pix_fmt": vstream.get("pix_fmt"),
        "color_space": vstream.get("color_space"),
        "color_primaries": vstream.get("color_primaries"),
        "color_transfer": vstream.get("color_transfer"),
        "has_audio": astream is not None,
        "audio_codec": astream.get("codec_name") if astream else None,
        "mean_volume_db": None,
        "max_volume_db": None,
    }
    if astream is not None:
        vproc = subprocess.run(
            [FFMPEG, "-hide_banner", "-i", str(video_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        m_mean = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", vproc.stderr)
        m_max = re.search(r"max_volume:\s*([-\d.]+)\s*dB", vproc.stderr)
        if m_mean:
            info["mean_volume_db"] = float(m_mean.group(1))
        if m_max:
            info["max_volume_db"] = float(m_max.group(1))
    return info


def _load_transitions_from_film_json(film_json: Path, duration_s: float) -> list[dict[str, Any]]:
    doc = json.loads(film_json.read_text(encoding="utf-8"))
    fps = int(doc.get("fps") or 24)
    clips = list(doc.get("clips") or [])
    acc_ms = 0.0
    out: list[dict[str, Any]] = []
    for idx, cl in enumerate(clips):
        dur_ms = float(cl.get("durationMs") or 0.0)
        if idx > 0:
            tr_type = str(cl.get("transition") or "cut")
            if tr_type == "cut":
                tr_ms = 0.0
            else:
                tr_ms = float(cl.get("transitionMs") or ((30 * 1000.0) / max(1, fps)))
            t_start = min(max(0.0, acc_ms / 1000.0), max(0.0, duration_s - 0.05))
            out.append({
                "index": len(out) + 1,
                "source": "film_json",
                "type": tr_type,
                "scene_id": cl.get("sceneId"),
                "t_start_s": round(t_start, 3),
                "trans_s": round(tr_ms / 1000.0, 3),
                "zoom_anchor_xy": cl.get("zoom_anchor_xy") or cl.get("zoomAnchorXy"),
            })
        acc_ms += dur_ms
    return out


def _detect_scene_cuts(video_path: Path, duration_s: float, max_cuts: int = 8) -> list[dict[str, Any]]:
    def _run_threshold(thr: float) -> list[tuple[float, float]]:
        proc = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-i", str(video_path),
                "-vf", f"select='gt(scene,{thr})',metadata=print",
                "-an", "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        hits: list[tuple[float, float]] = []
        cur_pts: float | None = None
        for line in (proc.stderr + "\n" + proc.stdout).splitlines():
            m_pts = re.search(r"pts_time:\s*([\d.]+)", line)
            if m_pts:
                cur_pts = float(m_pts.group(1))
                continue
            m_score = re.search(r"lavfi\.scene_score=([\d.]+)", line)
            if m_score and cur_pts is not None:
                hits.append((cur_pts, float(m_score.group(1))))
                cur_pts = None
        return hits

    hits = _run_threshold(0.22)
    if not hits:
        hits = _run_threshold(0.12)

    # Ignore near-edge artifacts, dedupe within 1.0 s keeping strongest score
    filtered = [(t, s) for (t, s) in hits if 0.25 <= t <= max(0.25, duration_s - 0.25)]
    filtered.sort(key=lambda item: item[1], reverse=True)
    selected: list[tuple[float, float]] = []
    for t, s in filtered:
        if all(abs(t - prev_t) >= 1.0 for prev_t, _ in selected):
            selected.append((t, s))
        if len(selected) >= max_cuts:
            break
    selected.sort(key=lambda item: item[0])

    return [
        {
            "index": i + 1,
            "source": "ffmpeg_scene_detect",
            "type": "detected_cut_or_transition",
            "scene_score": round(s, 3),
            "t_start_s": round(t, 3),
            "trans_s": 0.0,
        }
        for i, (t, s) in enumerate(selected)
    ]


def _extract_frame(video_path: Path, t_s: float, tmp_dir: Path, name: str, duration_s: float) -> Image.Image:
    t_clamped = max(0.0, min(max(0.0, duration_s - 0.04), t_s))
    out_png = tmp_dir / f"{name}.png"
    cmd = [
        FFMPEG, "-y", "-v", "error",
        "-ss", f"{t_clamped:.3f}",
        "-i", str(video_path),
        "-frames:v", "1",
        str(out_png),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode != 0 or not out_png.exists():
        # Fallback slightly earlier near end-of-stream
        fallback_t = max(0.0, t_clamped - 0.12)
        cmd[6] = f"{fallback_t:.3f}"
        subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if not out_png.exists():
        return Image.new("RGB", (360, 450), (24, 24, 28))
    return Image.open(out_png).convert("RGB")


def _fit_width(im: Image.Image, target_w: int) -> Image.Image:
    w, h = im.size
    if w == target_w:
        return im
    target_h = max(1, int(round(h * (target_w / max(1, w)))))
    return im.resize((target_w, target_h), Image.Resampling.LANCZOS)


def _fmt_time(t_s: float) -> str:
    mins = int(t_s // 60)
    secs = t_s - mins * 60
    return f"{mins:02d}:{secs:05.2f}" if mins > 0 else f"{secs:.2f}s"


def _draw_label_bar(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, text: str, font: Any, bg=(18, 20, 26), fg=(255, 224, 150)) -> None:
    bar_h = 24
    draw.rectangle((x, y, x + w, y + bar_h), fill=bg)
    draw.text((x + 6, y + 4), text, font=font, fill=fg)


def build_motion_strip(
    video_path: Path,
    tmp_dir: Path,
    out_path: Path,
    duration_s: float,
    fps: float,
    samples: int = 12,
    cols: int = 4,
    cell_w: int = 400,
) -> dict[str, Any]:
    n = max(4, min(24, int(samples)))
    end_t = max(0.0, duration_s - 0.05)
    times = [end_t * i / max(1, n - 1) for i in range(n)]
    imgs = [_fit_width(_extract_frame(video_path, t, tmp_dir, f"mot_{i:02d}", duration_s), cell_w) for i, t in enumerate(times)]
    cell_h = imgs[0].size[1]
    pad = 8
    label_h = 24
    rows = math.ceil(n / cols)
    sheet_w = pad + cols * (cell_w + pad)
    sheet_h = pad + rows * (cell_h + label_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 13, 17))
    draw = ImageDraw.Draw(sheet)
    f = _font(13)
    for i, (im, t) in enumerate(zip(imgs, times)):
        r, c = divmod(i, cols)
        x = pad + c * (cell_w + pad)
        y = pad + r * (cell_h + label_h + pad)
        fnum = int(round(t * fps))
        _draw_label_bar(draw, x, y, cell_w, f"#{i + 1:02d} · {_fmt_time(t)} · f{fnum:04d}", f)
        sheet.paste(im, (x, y + label_h))
    sheet.save(out_path, "PNG", optimize=True)
    return {"path": str(out_path), "samples": n, "cell_w": cell_w, "width": sheet_w, "height": sheet_h}


def build_transition_strips(
    video_path: Path,
    tmp_dir: Path,
    out_path: Path,
    transitions: list[dict[str, Any]],
    duration_s: float,
    cell_w: int = 320,
) -> dict[str, Any]:
    pad = 8
    label_h = 24
    banner_h = 34
    cols = 5
    f = _font(12)
    f_title = _font(14)

    no_cuts = len(transitions) == 0
    rows_spec: list[tuple[str, list[tuple[str, float]]]] = []
    if no_cuts:
        mid = duration_s * 0.5
        end_t = max(0.0, duration_s - 0.05)
        rows_spec.append((
            "0 scene cuts detected (single-shot or slow dissolve — pass --cuts or --film-json to inspect exact boundaries)",
            [
                ("OPEN", 0.0),
                ("Q1 (25%)", duration_s * 0.25),
                ("MID (50%)", mid),
                ("Q3 (75%)", duration_s * 0.75),
                ("CLOSE", end_t),
            ],
        ))
    else:
        for tr in transitions:
            t0 = float(tr["t_start_s"])
            trans_s = float(tr.get("trans_s") or 0.0)
            if trans_s <= 0.0:
                # For detected cuts without explicit film.json duration, bracket across 0.6 s window
                t_pre = max(0.0, t0 - 0.30)
                t_start = t0
                t_mid = min(duration_s, t0 + 0.05)
                t_end = min(duration_s, t0 + 0.20)
                t_post = min(max(0.0, duration_s - 0.04), t0 + 0.55)
            else:
                t_pre = max(0.0, t0 - 0.30)
                t_start = t0
                t_mid = min(duration_s, t0 + trans_s * 0.5)
                t_end = min(duration_s, t0 + trans_s)
                t_post = min(max(0.0, duration_s - 0.04), t0 + trans_s + 0.35)
            title = f"T{tr['index']} · {tr.get('type', 'transition')} · start={_fmt_time(t0)} · dur={trans_s:.2f}s ({tr.get('source')})"
            rows_spec.append((
                title,
                [
                    ("PRE -300ms", t_pre),
                    ("START 0%", t_start),
                    ("MID 50%", t_mid),
                    ("END 100%", t_end),
                    ("POST +350ms", t_post),
                ],
            ))

    sample_im = _fit_width(_extract_frame(video_path, 0.0, tmp_dir, "tr_probe", duration_s), cell_w)
    cell_h = sample_im.size[1]
    sheet_w = pad + cols * (cell_w + pad)
    row_h = banner_h + label_h + cell_h + pad
    sheet_h = pad + len(rows_spec) * row_h
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 13, 17))
    draw = ImageDraw.Draw(sheet)

    for ri, (title, cols_spec) in enumerate(rows_spec):
        ry = pad + ri * row_h
        draw.rectangle((pad, ry, sheet_w - pad, ry + banner_h - 4), fill=(36, 42, 56))
        draw.text((pad + 8, ry + 7), title, font=f_title, fill=(240, 245, 255))
        for ci, (lbl, t_s) in enumerate(cols_spec):
            x = pad + ci * (cell_w + pad)
            y = ry + banner_h
            im = _fit_width(_extract_frame(video_path, t_s, tmp_dir, f"tr_{ri}_{ci}", duration_s), cell_w)
            bar_fg = (255, 195, 120) if "PRE" in lbl or "START" in lbl else (190, 230, 255)
            _draw_label_bar(draw, x, y, cell_w, f"{lbl} · {_fmt_time(t_s)}", f, fg=bar_fg)
            sheet.paste(im, (x, y + label_h))

    sheet.save(out_path, "PNG", optimize=True)
    return {
        "path": str(out_path),
        "rows": len(rows_spec),
        "no_cuts_detected": no_cuts,
        "cell_w": cell_w,
        "width": sheet_w,
        "height": sheet_h,
    }


def build_mobile_360_strip(
    video_path: Path,
    tmp_dir: Path,
    out_path: Path,
    transitions: list[dict[str, Any]],
    duration_s: float,
    cell_w: int = 360,
    cols: int = 2,
) -> dict[str, Any]:
    # Pick representative story beats at exact 360 px native mobile width
    picks: list[tuple[str, float]] = []
    if transitions:
        boundaries = [0.0] + [float(tr["t_start_s"]) for tr in transitions] + [duration_s]
        for i in range(len(boundaries) - 1):
            a, b = boundaries[i], boundaries[i + 1]
            mid = a + (b - a) * 0.5
            picks.append((f"S{i + 1} MID", mid))
        # Also include early hook (<= 2.0 s) and closing poster frame
        if picks[0][1] > 2.2:
            picks.insert(0, ("HOOK <=2s", min(2.0, duration_s * 0.15)))
        picks.append(("POSTER END", max(0.0, duration_s - 0.15)))
    else:
        for lbl, frac in (
            ("HOOK 10%", 0.10),
            ("BEAT 30%", 0.30),
            ("MID 50%", 0.50),
            ("BEAT 75%", 0.75),
            ("LATE 90%", 0.90),
            ("POSTER END", 0.98),
        ):
            picks.append((lbl, duration_s * frac))

    # Cap at 8 cells for crisp mobile readability inspection
    if len(picks) > 8:
        keep_idx = sorted({0, len(picks) - 1, *[int(round(i * (len(picks) - 1) / 7)) for i in range(8)]})
        picks = [picks[i] for i in keep_idx]

    imgs = [_fit_width(_extract_frame(video_path, t, tmp_dir, f"mob_{i:02d}", duration_s), cell_w) for i, (_, t) in enumerate(picks)]
    cell_h = imgs[0].size[1]
    pad = 12
    label_h = 24
    rows = math.ceil(len(imgs) / cols)
    sheet_w = pad + cols * (cell_w + pad)
    sheet_h = pad + rows * (cell_h + label_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (16, 17, 22))
    draw = ImageDraw.Draw(sheet)
    f = _font(13)
    for i, (im, (lbl, t)) in enumerate(zip(imgs, picks)):
        r, c = divmod(i, cols)
        x = pad + c * (cell_w + pad)
        y = pad + r * (cell_h + label_h + pad)
        _draw_label_bar(draw, x, y, cell_w, f"360px · {lbl} · {_fmt_time(t)}", f, fg=(160, 240, 195))
        sheet.paste(im, (x, y + label_h))
    sheet.save(out_path, "PNG", optimize=True)
    return {"path": str(out_path), "samples": len(picks), "cell_w": cell_w, "width": sheet_w, "height": sheet_h}


def _compute_motion_heatmap_and_stats(
    frames: list[Image.Image],
    exclude_top_pct: float = 0.14,
    exclude_bottom_pct: float = 0.0,
) -> tuple[Image.Image, dict[str, float | bool]]:
    """Compute per-pixel temporal std heatmap & world-region motion stats across intra-scene frames."""
    w, h = frames[0].size
    y0 = max(0, min(h - 1, int(round(h * max(0.0, min(0.45, exclude_top_pct))))))
    y1 = max(y0 + 1, min(h, int(round(h * (1.0 - max(0.0, min(0.45, exclude_bottom_pct)))))))

    if np is not None:
        stack = np.stack([np.asarray(im.convert("RGB"), dtype=np.float32) for im in frames], axis=0)
        diff_map = np.std(stack, axis=0).mean(axis=2)  # (H, W)
        roi = diff_map[y0:y1, :]
        moving_pct = float((roi > 6.0).mean() * 100.0)
        strong_pct = float((roi > 15.0).mean() * 100.0)
        mean_std = float(roi.mean())

        norm = np.clip(diff_map / 28.0, 0.0, 1.0)
        hm = np.zeros((h, w, 3), dtype=np.uint8)
        hm[..., 0] = np.clip(norm * 2.2 * 255.0, 0, 255).astype(np.uint8)
        hm[..., 1] = np.clip((norm - 0.35) * 2.0 * 255.0, 0, 255).astype(np.uint8)
        hm[..., 2] = np.clip((1.0 - norm) * 80.0, 0, 80).astype(np.uint8)
        hm_img = Image.fromarray(hm, mode="RGB")
    else:
        # Lightweight fallback when numpy is unavailable
        from PIL import ImageChops, ImageStat
        acc = Image.new("L", (w, h), 0)
        for im in frames[1:]:
            d = ImageChops.difference(frames[0].convert("L"), im.convert("L"))
            acc = ImageChops.lighter(acc, d)
        roi_img = acc.crop((0, y0, w, y1))
        mean_std = float(ImageStat.Stat(roi_img).mean[0]) * 0.5
        hist = roi_img.histogram()
        total_px = max(1, roi_img.size[0] * roi_img.size[1])
        moving_pct = float(sum(hist[12:]) / total_px * 100.0)
        strong_pct = float(sum(hist[30:]) / total_px * 100.0)
        hm_img = Image.merge("RGB", (acc.point(lambda v: min(255, int(v * 3.0))), acc.point(lambda v: min(255, max(0, (v - 18) * 3))), acc.point(lambda v: max(0, 80 - v * 2))))

    return hm_img, {
        "moving_px_pct": round(moving_pct, 2),
        "strong_px_pct": round(strong_pct, 2),
        "mean_std": round(mean_std, 2),
        "low_motion_flag": bool(moving_pct < 5.0 and mean_std < 2.2),
    }


def _build_scene_segments(
    transitions: list[dict[str, Any]],
    duration_s: float,
    max_scenes: int = 10,
) -> list[tuple[str, float, float]]:
    """Return trimmed intra-scene intervals (label, start_s, end_s) for scenes >= 1.8 s."""
    segments: list[tuple[str, float, float]] = []
    if transitions:
        starts = [0.0] + [float(tr["t_start_s"]) for tr in transitions]
        ends = [float(tr["t_start_s"]) for tr in transitions] + [duration_s]
        trans_durs = [0.0] + [float(tr.get("trans_s") or 0.0) for tr in transitions]
        for i, (a, b) in enumerate(zip(starts, ends)):
            pad_in = max(0.35, trans_durs[i] + 0.15) if i > 0 else 0.35
            pad_out = 0.45 if i < len(starts) - 1 else 0.25
            sa = min(b, a + pad_in)
            sb = max(sa, b - pad_out)
            if (b - a) >= 1.8 and (sb - sa) >= 0.8:
                sid = (
                    transitions[i - 1].get("scene_id")
                    if (i > 0 and transitions[i - 1].get("scene_id"))
                    else f"S{i + 1}"
                )
                segments.append((str(sid), sa, sb))
    else:
        chunk = max(1.8, duration_s / 3.0)
        cur = 0.25
        idx = 1
        while cur + 1.4 <= duration_s and idx <= 3:
            nxt = min(duration_s - 0.20, cur + chunk)
            segments.append((f"SEG{idx}", cur, nxt))
            cur = nxt
            idx += 1

    if not segments:
        segments = [("FULL", 0.0, max(0.2, duration_s - 0.1))]
    if len(segments) > max_scenes:
        pick = sorted({0, len(segments) - 1, *[int(round(i * (len(segments) - 1) / (max_scenes - 1))) for i in range(max_scenes)]})
        segments = [segments[i] for i in pick]
    return segments


def build_scene_aliveness_strips(
    video_path: Path,
    tmp_dir: Path,
    out_path: Path,
    transitions: list[dict[str, Any]],
    duration_s: float,
    *,
    exclude_top_pct: float = 0.14,
    exclude_bottom_pct: float = 0.0,
    cell_w: int = 280,
    max_scenes: int = 10,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Extract 4 intra-scene timestamps + temporal std motion heatmap for every scene >= 1.8 s."""
    segments = _build_scene_segments(transitions, duration_s, max_scenes=max_scenes)

    pad = 8
    label_h = 24
    banner_h = 34
    cols = 5
    f = _font(12)
    f_title = _font(14)

    probe_im = _fit_width(_extract_frame(video_path, 0.0, tmp_dir, "al_probe", duration_s), cell_w)
    cell_h = probe_im.size[1]
    sheet_w = pad + cols * (cell_w + pad)
    row_h = banner_h + label_h + cell_h + pad
    sheet_h = pad + len(segments) * row_h
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 13, 17))
    draw = ImageDraw.Draw(sheet)
    stats_list: list[dict[str, Any]] = []

    for ri, (label, sa, sb) in enumerate(segments):
        times = [sa + (sb - sa) * k / 3.0 for k in range(4)]
        raw_frames = [_extract_frame(video_path, t, tmp_dir, f"al_{ri}_{k}", duration_s) for k, t in enumerate(times)]
        small_frames = [_fit_width(im, cell_w) for im in raw_frames]
        hm_img, st = _compute_motion_heatmap_and_stats(
            small_frames, exclude_top_pct=exclude_top_pct, exclude_bottom_pct=exclude_bottom_pct
        )
        stat_entry: dict[str, Any] = {
            "label": label,
            "t_start_s": round(sa, 3),
            "t_end_s": round(sb, 3),
            **st,
        }
        stats_list.append(stat_entry)

        flag_txt = " · LOW_MOTION (check intentional Ma vs. frozen diorama)" if st["low_motion_flag"] else ""
        title = (
            f"{label} · {_fmt_time(sa)}–{_fmt_time(sb)} · "
            f"moving={st['moving_px_pct']:.1f}% · strong={st['strong_px_pct']:.1f}% · std={st['mean_std']:.2f}{flag_txt}"
        )
        ry = pad + ri * row_h
        banner_bg = (68, 38, 28) if st["low_motion_flag"] else (32, 42, 54)
        draw.rectangle((pad, ry, sheet_w - pad, ry + banner_h - 4), fill=banner_bg)
        draw.text((pad + 8, ry + 7), title, font=f_title, fill=(245, 247, 250))

        for ci, (im, t) in enumerate(zip(small_frames, times)):
            x = pad + ci * (cell_w + pad)
            y = ry + banner_h
            _draw_label_bar(draw, x, y, cell_w, f"T{ci + 1} · {_fmt_time(t)}", f)
            sheet.paste(im, (x, y + label_h))

        hx = pad + 4 * (cell_w + pad)
        hy = ry + banner_h
        _draw_label_bar(draw, hx, hy, cell_w, f"HEATMAP · {st['moving_px_pct']:.1f}% (>6)", f, fg=(255, 215, 110))
        sheet.paste(hm_img, (hx, hy + label_h))

    sheet.save(out_path, "PNG", optimize=True)
    meta = {
        "path": str(out_path),
        "scenes": len(segments),
        "exclude_top_pct": exclude_top_pct,
        "exclude_bottom_pct": exclude_bottom_pct,
        "cell_w": cell_w,
        "width": sheet_w,
        "height": sheet_h,
    }
    return meta, stats_list


def _extract_dense_scene_frames(
    video_path: Path,
    tmp_dir: Path,
    prefix: str,
    start_s: float,
    end_s: float,
    target_w: int = 320,
    fps: float = 6.0,
    max_frames: int = 36,
) -> list[Image.Image]:
    """Extract a dense sequence of downscaled frames inside [start_s, end_s] via one ffmpeg call."""
    dur = max(0.25, end_s - start_s)
    eff_fps = min(fps, max(2.0, max_frames / dur))
    seq_dir = tmp_dir / f"dense_{prefix}"
    seq_dir.mkdir(parents=True, exist_ok=True)
    pattern = seq_dir / "f_%03d.png"
    cmd = [
        FFMPEG, "-y", "-v", "error",
        "-ss", f"{max(0.0, start_s):.3f}",
        "-t", f"{dur:.3f}",
        "-i", str(video_path),
        "-vf", f"fps={eff_fps:.3f},scale={target_w}:-2",
        "-frames:v", str(max_frames),
        str(pattern),
    ]
    subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    files = sorted(seq_dir.glob("f_*.png"))
    return [Image.open(fp).convert("RGB") for fp in files]


def _rgb_to_cie_lab(rgb_arr: Any) -> Any:
    """Convert uint8 RGB image (H, W, 3) to float32 CIE LAB (L: 0..100, a/b: -128..127)."""
    if CV2_AVAILABLE and cv2 is not None:
        lab_u8 = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2LAB).astype(np.float32)
        lab_u8[..., 0] *= 100.0 / 255.0
        lab_u8[..., 1] -= 128.0
        lab_u8[..., 2] -= 128.0
        return lab_u8

    # Pure-NumPy sRGB (D65) -> XYZ -> CIE LAB fallback
    srgb = rgb_arr.astype(np.float32) / 255.0
    lin = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
    x = lin[..., 0] * 0.4124564 + lin[..., 1] * 0.3575761 + lin[..., 2] * 0.1804375
    y = lin[..., 0] * 0.2126729 + lin[..., 1] * 0.7151522 + lin[..., 2] * 0.0721750
    z = lin[..., 0] * 0.0193339 + lin[..., 1] * 0.1191920 + lin[..., 2] * 0.9503041
    xn, yn, zn = x / 0.95047, y / 1.00000, z / 1.08883
    delta = 6.0 / 29.0
    delta3 = delta ** 3

    def _f(t: Any) -> Any:
        return np.where(t > delta3, np.cbrt(t), t / (3.0 * delta * delta) + 4.0 / 29.0)

    fx, fy, fz = _f(xn), _f(yn), _f(zn)
    l_ch = 116.0 * fy - 16.0
    a_ch = 500.0 * (fx - fy)
    b_ch = 200.0 * (fy - fz)
    return np.stack([l_ch, a_ch, b_ch], axis=-1).astype(np.float32)


def _lab_to_rgb_tuple(l_val: float, a_val: float, b_val: float) -> tuple[int, int, int]:
    """Convert a single CIE LAB color (L: 0..100, a/b: -128..127) to clamped sRGB tuple."""
    fy = (l_val + 16.0) / 116.0
    fx = a_val / 500.0 + fy
    fz = fy - b_val / 200.0
    delta = 6.0 / 29.0

    def _finv(t: float) -> float:
        return t ** 3 if t > delta else 3.0 * delta * delta * (t - 4.0 / 29.0)

    x = 0.95047 * _finv(fx)
    y = 1.00000 * _finv(fy)
    z = 1.08883 * _finv(fz)
    r_lin = 3.2404542 * x - 1.5371385 * y - 0.4985314 * z
    g_lin = -0.9692660 * x + 1.8760108 * y + 0.0415560 * z
    b_lin = 0.0556434 * x - 0.2040259 * y + 1.0572252 * z

    def _enc(c: float) -> int:
        c = max(0.0, min(1.0, c))
        s = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
        return int(round(max(0.0, min(1.0, s)) * 255.0))

    return (_enc(r_lin), _enc(g_lin), _enc(b_lin))


def _angular_diff_deg(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return d if d <= 180.0 else 360.0 - d


def _render_flow_hsv_rgb(flow: Any, max_scale: float | None = None) -> Image.Image:
    """Render 2D optical flow (H, W, 2) as color-coded RGB image (angle->hue, mag->value)."""
    mag = np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)
    ang = np.arctan2(-flow[..., 1], flow[..., 0])  # CCW from +x
    p95 = float(np.percentile(mag, 95)) if mag.size else 1.0
    scale = max(1.5, max_scale if max_scale is not None else p95)
    val = np.clip(mag / scale, 0.0, 1.0)
    if CV2_AVAILABLE and cv2 is not None:
        hsv = np.zeros((flow.shape[0], flow.shape[1], 3), dtype=np.uint8)
        hsv[..., 0] = (((ang + math.pi) / (2.0 * math.pi)) * 179.0).astype(np.uint8)
        hsv[..., 1] = np.clip(np.where(mag > 0.08, 220, 40), 0, 255).astype(np.uint8)
        hsv[..., 2] = (val * 255.0).astype(np.uint8)
        return Image.fromarray(cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB), mode="RGB")

    # Fallback (should rarely execute because flow requires cv2)
    g = (val * 255.0).astype(np.uint8)
    return Image.fromarray(np.stack([g, g, g], axis=-1), mode="RGB")


def analyze_scene_frames_physics(
    rgb_frames: list[Any],
    *,
    exclude_top_pct: float = 0.14,
    exclude_bottom_pct: float = 0.0,
    segment_source: str = "ffmpeg_scene_detect",
    scene_duration_s: float | None = None,
    texture_grad_thr: float = 18.0,
    entry_settle_s: float = 1.4,
    entry_min_scene_s: float = 4.5,
) -> tuple[dict[str, Any], Image.Image | None, list[float]]:
    """Compute optical-flow and CIE LAB lighting/continuity probes on downscaled RGB frames.

    Returns (metrics_dict, flow_viz_pil_or_none, per_pair_mean_mag_series).
    Works gracefully without OpenCV (sets cv2_available=False and skips only optical flow).
    """
    if not rgb_frames:
        return {"cv2_available": CV2_AVAILABLE, "sample_count": 0}, None, []

    if np is None:
        # Ultra-minimal Pillow-only fallback when neither numpy nor cv2 exist
        from PIL import ImageStat
        mid_im = rgb_frames[len(rgb_frames) // 2]
        if isinstance(mid_im, Image.Image):
            gray = mid_im.convert("L")
            mean_l = float(ImageStat.Stat(gray).mean[0]) * (100.0 / 255.0)
        else:
            mean_l = 0.0
        return {
            "cv2_available": False,
            "numpy_available": False,
            "sample_count": len(rgb_frames),
            "flow_mean_mag": None,
            "flow_std_mag": None,
            "flow_temporal_cv": None,
            "robot_metronome_flag": False,
            "loop_reset_spike_ratio": None,
            "loop_reset_flag": False,
            "pinned_overlay_flag": False,
            "pinned_zone_pct": None,
            "cam_global_p75_mag": None,
            "lab_l_median": round(mean_l, 2),
            "lab_a_median": None,
            "lab_b_median": None,
            "light_dir_deg": None,
            "light_dir_strength": None,
            "luma_p90_p10": None,
        }, None, []

    arrays = [
        np.asarray(fr.convert("RGB"), dtype=np.uint8) if isinstance(fr, Image.Image) else np.asarray(fr, dtype=np.uint8)
        for fr in rgb_frames
    ]
    h, w = arrays[0].shape[:2]
    y0 = max(0, min(h - 1, int(round(h * max(0.0, min(0.45, exclude_top_pct))))))
    y1 = max(y0 + 1, min(h, int(round(h * (1.0 - max(0.0, min(0.45, exclude_bottom_pct)))))))

    # --- CIE LAB Lighting & Color Temperature (always runs, cv2 or pure NumPy) ---
    sample_idx = sorted({0, len(arrays) // 2, len(arrays) - 1})
    lab_l_list: list[float] = []
    lab_a_list: list[float] = []
    lab_b_list: list[float] = []
    p90_p10_list: list[float] = []
    vx_acc, vy_acc, gmag_acc = 0.0, 0.0, 0.0

    for idx in sample_idx:
        lab = _rgb_to_cie_lab(arrays[idx])
        roi_lab = lab[y0:y1, :, :]
        l_roi = roi_lab[..., 0]
        lab_l_list.append(float(np.median(l_roi)))
        lab_a_list.append(float(np.median(roi_lab[..., 1])))
        lab_b_list.append(float(np.median(roi_lab[..., 2])))
        p90_p10_list.append(float(np.percentile(l_roi, 90) - np.percentile(l_roi, 10)))

        # Coarse luminance gradient (smooth via box/gaussian to ignore micro-texture)
        if CV2_AVAILABLE and cv2 is not None:
            l_smooth = cv2.GaussianBlur(l_roi, (0, 0), sigmaX=max(2.0, w / 28.0))
        else:
            # Simple separable box-downscale via Pillow resize for smooth macro-gradient
            l_u8 = np.clip(l_roi * 2.55, 0, 255).astype(np.uint8)
            sw, sh = max(8, w // 16), max(8, (y1 - y0) // 16)
            l_small = np.asarray(Image.fromarray(l_u8, mode="L").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32) / 2.55
            l_smooth = l_small
        gy, gx = np.gradient(l_smooth)
        vx_acc += float(np.mean(gx))
        vy_acc += float(np.mean(-gy))  # +y is up (90 deg = top light)
        gmag_acc += float(np.mean(np.hypot(gx, gy)))

    vx_mean = vx_acc / len(sample_idx)
    vy_mean = vy_acc / len(sample_idx)
    gmag_mean = gmag_acc / len(sample_idx)
    light_dir_deg = (math.degrees(math.atan2(vy_mean, vx_mean)) + 360.0) % 360.0 if gmag_mean > 1e-4 else 0.0
    light_dir_strength = float(min(1.0, math.hypot(vx_mean, vy_mean) / max(gmag_mean, 1e-6)))

    metrics: dict[str, Any] = {
        "cv2_available": CV2_AVAILABLE,
        "sample_count": len(arrays),
        "exclude_top_pct": exclude_top_pct,
        "exclude_bottom_pct": exclude_bottom_pct,
        "lab_l_median": round(float(np.median(lab_l_list)), 2),
        "lab_a_median": round(float(np.median(lab_a_list)), 2),
        "lab_b_median": round(float(np.median(lab_b_list)), 2),
        "light_dir_deg": round(light_dir_deg, 1),
        "light_dir_strength": round(light_dir_strength, 3),
        "luma_p90_p10": round(float(np.median(p90_p10_list)), 2),
    }

    # --- Optical Flow Probe (OpenCV Farneback; gracefully skipped if cv2 missing) ---
    if not (CV2_AVAILABLE and cv2 is not None) or len(arrays) < 2:
        metrics.update({
            "flow_mean_mag": None,
            "flow_std_mag": None,
            "flow_temporal_cv": None,
            "camera_motion_dominant": False,
            "global_flow_coherence": None,
            "residual_flow_mean_mag": None,
            "residual_flow_temporal_cv": None,
            "robot_metronome_flag": False,
            "loop_reset_spike_ratio": None,
            "loop_reset_t_rel_s": None,
            "loop_reset_in_entry_window": False,
            "entry_margin_applied": False,
            "loop_reset_flag": False,
            "loop_reset_advisory": False,
            "textured_px_pct": None,
            "pinned_overlay_flag": False,
            "pinned_zone_pct": None,
            "cam_global_p75_mag": None,
        })
        return metrics, None, []

    grays = [cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY) for arr in arrays]
    pair_means: list[float] = []
    pair_stds: list[float] = []
    pair_p75s: list[float] = []
    pair_res_means: list[float] = []
    pair_res_p95s: list[float] = []
    pair_coherences: list[float] = []
    vec_jumps: list[float] = [0.0]  # aligned 1:1 with pair_means (0.0 for pair 0)
    cam_motion_mags: list[Any] = []
    cam_motion_grads: list[Any] = []
    prev_roi_flow: Any = None
    best_flow: Any = None
    best_mag = -1.0

    # Precompute unit radial coordinates for radial zoom coherence detection
    roi_h = max(1, y1 - y0)
    ry_grid, rx_grid = np.mgrid[0:roi_h, 0:w].astype(np.float32)
    rdx = rx_grid - (w * 0.5)
    rdy = ry_grid - (roi_h * 0.5)
    r_len = np.sqrt(rdx * rdx + rdy * rdy) + 1e-6
    r_ux = rdx / r_len
    r_uy = rdy / r_len
    radial_valid = r_len > (min(w, roi_h) * 0.12)

    for i in range(1, len(grays)):
        flow = cv2.calcOpticalFlowFarneback(
            grays[i - 1],
            grays[i],
            None,
            pyr_scale=0.5,
            levels=3,
            winsize=15,
            iterations=3,
            poly_n=5,
            poly_sigma=1.2,
            flags=0,
        )
        roi_flow = flow[y0:y1, :, :]
        fx = roi_flow[..., 0]
        fy = roi_flow[..., 1]
        mag = np.sqrt(fx ** 2 + fy ** 2)
        m_val = float(np.mean(mag))
        s_val = float(np.std(mag))
        p75_val = float(np.percentile(mag, 75))
        pair_means.append(m_val)
        pair_stds.append(s_val)
        pair_p75s.append(p75_val)

        # Global median flow vector & residual (local object) flow
        med_u = float(np.median(fx))
        med_v = float(np.median(fy))
        med_mag = math.hypot(med_u, med_v)
        res_u = fx - med_u
        res_v = fy - med_v
        res_mag = np.sqrt(res_u ** 2 + res_v ** 2)
        pair_res_means.append(float(np.mean(res_mag)))
        pair_res_p95s.append(float(np.percentile(res_mag, 95)))

        # Spatial directional coherence (translation pan OR radial Ken Burns zoom)
        active = mag >= 0.35
        active_count = int(active.sum())
        if active_count >= max(20, int(0.02 * roi_h * w)):
            ux = fx / (mag + 1e-6)
            uy = fy / (mag + 1e-6)
            trans_coh = 0.0
            if med_mag >= 0.35:
                mu_x, mu_y = med_u / med_mag, med_v / med_mag
                dot_t = ux[active] * mu_x + uy[active] * mu_y
                trans_coh = float(np.mean(dot_t >= 0.85))
            rad_active = active & radial_valid
            rad_coh = 0.0
            if int(rad_active.sum()) >= 20:
                dot_r = ux[rad_active] * r_ux[rad_active] + uy[rad_active] * r_uy[rad_active]
                rad_coh = max(float(np.mean(dot_r >= 0.85)), float(np.mean(dot_r <= -0.85)))
            pair_coherences.append(max(trans_coh, rad_coh))
        else:
            pair_coherences.append(0.0)

        if m_val > best_mag:
            best_mag = m_val
            best_flow = flow

        if prev_roi_flow is not None:
            diff = roi_flow - prev_roi_flow
            vec_jump = float(np.mean(np.sqrt(diff[..., 0] ** 2 + diff[..., 1] ** 2)))
            vec_jumps.append(vec_jump)
        prev_roi_flow = roi_flow

        if p75_val >= 1.0:
            cam_motion_mags.append(mag)
            gray_roi = grays[i - 1][y0:y1, :]
            gx = cv2.Sobel(gray_roi, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(gray_roi, cv2.CV_32F, 0, 1, ksize=3)
            cam_motion_grads.append(np.sqrt(gx * gx + gy * gy))

    flow_mean_mag = float(np.mean(pair_means))
    flow_std_mag = float(np.mean(pair_stds))
    flow_temporal_std = float(np.std(pair_means))
    flow_temporal_cv = (flow_temporal_std / flow_mean_mag) if flow_mean_mag >= 0.05 else None

    res_mean_mag = float(np.mean(pair_res_means))
    res_p95_med = float(np.median(pair_res_p95s)) if pair_res_p95s else 0.0
    res_temporal_std = float(np.std(pair_res_means))
    res_temporal_cv = (res_temporal_std / res_mean_mag) if res_mean_mag >= 0.05 else None

    active_cohs = [c for c, m in zip(pair_coherences, pair_means) if m >= 0.25]
    global_flow_coherence = float(np.median(active_cohs)) if active_cohs else 0.0
    camera_motion_dominant = bool(flow_mean_mag >= 0.35 and global_flow_coherence >= 0.70)

    # Evaluate robot_metronome_flag on RESIDUAL (local) flow only; suppress on dominant global pan/zoom
    robot_metronome_flag = bool(
        not camera_motion_dominant
        and len(pair_res_means) >= 5
        and (res_mean_mag >= 0.20 or res_p95_med >= 0.80)
        and res_temporal_cv is not None
        and res_temporal_cv < 0.12
    )

    # Loop-reset spike detection (ROI-scoped, with entry settle margin for scenes >= 4.5 s)
    eff_dur_s = float(scene_duration_s) if scene_duration_s is not None else (len(arrays) / 6.0)
    entry_margin_applied = bool(eff_dur_s >= entry_min_scene_s)
    n_pairs = len(pair_means)
    pair_t_rels = [((idx + 0.5) / max(1, n_pairs)) * eff_dur_s for idx in range(n_pairs)]

    median_mag = float(np.median(pair_means))
    baseline = max(median_mag, 0.15)
    pair_ratios = [max(pair_means[k] / baseline, vec_jumps[k] / baseline) for k in range(n_pairs)]
    peak_idx = int(np.argmax(pair_ratios)) if pair_ratios else 0
    loop_reset_spike_ratio = float(pair_ratios[peak_idx]) if pair_ratios else 0.0
    loop_reset_t_rel_s = round(pair_t_rels[peak_idx], 2) if pair_t_rels else None
    max_pair_mag = float(pair_means[peak_idx]) if pair_means else 0.0
    max_vec_jump = float(vec_jumps[peak_idx]) if vec_jumps else 0.0
    raw_loop_reset_trigger = bool(
        loop_reset_spike_ratio >= 3.0 and (max_pair_mag >= 0.8 or max_vec_jump >= 1.2)
    )
    loop_reset_in_entry_window = bool(
        entry_margin_applied and loop_reset_t_rel_s is not None and loop_reset_t_rel_s <= entry_settle_s
    )

    # Settled post-entry trigger (ignores one-shot entry animation/zoom landing in first 1.4 s)
    if entry_margin_applied:
        settled_indices = [k for k, tr in enumerate(pair_t_rels) if tr > entry_settle_s]
        if settled_indices:
            s_peak_idx = max(settled_indices, key=lambda k: pair_ratios[k])
            s_ratio = float(pair_ratios[s_peak_idx])
            s_mag = float(pair_means[s_peak_idx])
            s_vec = float(vec_jumps[s_peak_idx])
            settled_trigger = bool(s_ratio >= 3.0 and (s_mag >= 0.8 or s_vec >= 1.2))
        else:
            settled_trigger = False
    else:
        settled_trigger = raw_loop_reset_trigger

    if segment_source == "fallback_unsegmented":
        loop_reset_flag = False
        loop_reset_advisory = raw_loop_reset_trigger
    else:
        loop_reset_flag = settled_trigger
        loop_reset_advisory = bool(raw_loop_reset_trigger and not settled_trigger)

    # Texture-masked pinned_overlay_flag (excludes flat dark 3D void & featureless sky)
    cam_global_p75 = float(np.median(pair_p75s)) if pair_p75s else 0.0
    if cam_motion_grads:
        med_grad_map = np.median(np.stack(cam_motion_grads, axis=0), axis=0)
    else:
        mid_roi = grays[len(grays) // 2][y0:y1, :]
        gx = cv2.Sobel(mid_roi, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(mid_roi, cv2.CV_32F, 0, 1, ksize=3)
        med_grad_map = np.sqrt(gx * gx + gy * gy)

    textured_mask = med_grad_map >= texture_grad_thr
    roi_area = max(1, textured_mask.shape[0] * textured_mask.shape[1])
    textured_area = int(textured_mask.sum())
    textured_px_pct = (textured_area / roi_area) * 100.0

    pinned_zone_pct = 0.0
    pinned_overlay_flag = False
    if len(cam_motion_mags) >= 2 and textured_px_pct >= 5.0 and textured_area > 0:
        med_mag_map = np.median(np.stack(cam_motion_mags, axis=0), axis=0)
        static_mask = (med_mag_map < 0.22).astype(np.uint8)
        num_labels, labels, stats, _centroids = cv2.connectedComponentsWithStats(static_mask, connectivity=8)
        max_area = 0
        for lbl in range(1, num_labels):
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            if area < 120:
                continue
            comp_tex = int(textured_mask[labels == lbl].sum())
            # Reject textureless regions (black 3D void, flat sky) even if flow is ~0
            if comp_tex >= 40 and (comp_tex / area) >= 0.015:
                if area > max_area:
                    max_area = area
        pinned_zone_pct = (max_area / roi_area) * 100.0
        pinned_overlay_flag = bool(pinned_zone_pct >= 6.0)

    metrics.update({
        "flow_mean_mag": round(flow_mean_mag, 3),
        "flow_std_mag": round(flow_std_mag, 3),
        "flow_temporal_cv": round(flow_temporal_cv, 4) if flow_temporal_cv is not None else None,
        "camera_motion_dominant": camera_motion_dominant,
        "global_flow_coherence": round(global_flow_coherence, 3),
        "residual_flow_mean_mag": round(res_mean_mag, 3),
        "residual_flow_temporal_cv": round(res_temporal_cv, 4) if res_temporal_cv is not None else None,
        "robot_metronome_flag": robot_metronome_flag,
        "loop_reset_spike_ratio": round(loop_reset_spike_ratio, 3),
        "loop_reset_t_rel_s": loop_reset_t_rel_s,
        "loop_reset_in_entry_window": loop_reset_in_entry_window,
        "entry_margin_applied": entry_margin_applied,
        "loop_reset_flag": loop_reset_flag,
        "loop_reset_advisory": loop_reset_advisory,
        "textured_px_pct": round(textured_px_pct, 2),
        "pinned_overlay_flag": pinned_overlay_flag,
        "pinned_zone_pct": round(pinned_zone_pct, 2),
        "cam_global_p75_mag": round(cam_global_p75, 3),
        "flow_pairs": n_pairs,
    })

    viz = _render_flow_hsv_rgb(best_flow) if best_flow is not None else None
    return metrics, viz, [round(v, 4) for v in pair_means]


def compute_cross_scene_lighting_deltas(
    scene_stats: list[dict[str, Any]],
    *,
    delta_l_thr: float = 18.0,
    delta_b_thr: float = 12.0,
    delta_dir_thr: float = 75.0,
    min_dir_strength: float = 0.15,
) -> list[dict[str, Any]]:
    """Annotate adjacent-scene CIE LAB lighting & temperature deltas in place (returns list)."""
    for i, st in enumerate(scene_stats):
        if i == 0:
            st["delta_l"] = None
            st["delta_b_temp"] = None
            st["delta_light_dir_deg"] = None
            st["cross_scene_lighting_jump_flag"] = False
            continue
        prev = scene_stats[i - 1]
        dl = (
            st["lab_l_median"] - prev["lab_l_median"]
            if st.get("lab_l_median") is not None and prev.get("lab_l_median") is not None
            else None
        )
        db = (
            st["lab_b_median"] - prev["lab_b_median"]
            if st.get("lab_b_median") is not None and prev.get("lab_b_median") is not None
            else None
        )
        ddir = (
            _angular_diff_deg(st["light_dir_deg"], prev["light_dir_deg"])
            if st.get("light_dir_deg") is not None and prev.get("light_dir_deg") is not None
            else None
        )
        s_cur = float(st.get("light_dir_strength") or 0.0)
        s_prev = float(prev.get("light_dir_strength") or 0.0)
        jump = bool(
            (dl is not None and abs(dl) >= delta_l_thr)
            or (db is not None and abs(db) >= delta_b_thr)
            or (ddir is not None and ddir >= delta_dir_thr and min(s_cur, s_prev) >= min_dir_strength)
        )
        st["delta_l"] = round(dl, 2) if dl is not None else None
        st["delta_b_temp"] = round(db, 2) if db is not None else None
        st["delta_light_dir_deg"] = round(ddir, 1) if ddir is not None else None
        st["cross_scene_lighting_jump_flag"] = jump
    return scene_stats


def _draw_sparkline(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    values: list[float],
    font: Any,
    spike_flag: bool,
    metronome_flag: bool,
) -> None:
    draw.rectangle((x, y, x + w, y + h), fill=(18, 20, 27), outline=(52, 60, 74))
    if not values:
        draw.text((x + 8, y + h // 2 - 6), "Flow sparkline unavailable (no cv2)", font=font, fill=(170, 175, 190))
        return
    vmin = 0.0
    vmax = max(1.0, max(values) * 1.15)
    pad_x, pad_top, pad_bot = 10, 22, 18
    pw = max(1, w - 2 * pad_x)
    ph = max(1, h - pad_top - pad_bot)
    # Reference median line
    med = sorted(values)[len(values) // 2]
    my = y + pad_top + ph - int((med - vmin) / (vmax - vmin) * ph)
    draw.line((x + pad_x, my, x + w - pad_x, my), fill=(68, 80, 98), width=1)
    pts: list[tuple[int, int]] = []
    for i, v in enumerate(values):
        px = x + pad_x + int(round(i * pw / max(1, len(values) - 1)))
        py = y + pad_top + ph - int(round((v - vmin) / (vmax - vmin) * ph))
        pts.append((px, py))
    line_col = (255, 95, 85) if spike_flag else ((255, 195, 70) if metronome_flag else (95, 225, 185))
    if len(pts) >= 2:
        draw.line(pts, fill=line_col, width=2)
    for px, py in pts:
        draw.ellipse((px - 2, py - 2, px + 2, py + 2), fill=line_col)
    draw.text((x + 8, y + 4), f"FLOW MAG (peak={max(values):.2f} med={med:.2f} px/f)", font=font, fill=(215, 225, 240))
    draw.text((x + 8, y + h - 15), f"0..{vmax:.1f} px/f across {len(values)} pairs", font=font, fill=(140, 150, 170))


def detect_soft_transitions_from_frames(
    rgb_frames: list[Any],
    fps: float = 2.0,
    min_scene_s: float = 1.8,
    max_cuts: int = 8,
) -> list[dict[str, Any]]:
    """Detect slow dissolves/fades from straddled RGB histogram + CIE LAB diffs."""
    if np is None or len(rgb_frames) < 5:
        return []
    arrs = [
        np.asarray(fr.convert("RGB"), dtype=np.uint8) if isinstance(fr, Image.Image) else np.asarray(fr, dtype=np.uint8)
        for fr in rgb_frames
    ]
    hists: list[Any] = []
    labs: list[Any] = []
    for arr in arrs:
        # Compact 16-bin normalized histogram per RGB channel
        ch_h = [np.histogram(arr[..., c], bins=16, range=(0, 256))[0].astype(np.float32) for c in range(3)]
        hv = np.concatenate(ch_h)
        hv /= max(1.0, float(hv.sum()))
        hists.append(hv)
        labs.append(_rgb_to_cie_lab(arr).mean(axis=(0, 1)))

    # Straddled diff (i-1 vs i+1) highlights 0.8-1.5 s dissolves cleanly
    scores = [0.0] * len(arrs)
    for i in range(1, len(arrs) - 1):
        hist_l1 = 0.5 * float(np.abs(hists[i + 1] - hists[i - 1]).sum())
        lab_d = min(1.0, float(np.linalg.norm(labs[i + 1] - labs[i - 1])) / 45.0)
        scores[i] = 0.60 * hist_l1 + 0.40 * lab_d

    arr_s = np.asarray(scores, dtype=np.float32)
    nonzero = arr_s[1:-1] if len(arr_s) > 2 else arr_s
    med = float(np.median(nonzero)) if nonzero.size else 0.0
    std = float(np.std(nonzero)) if nonzero.size else 0.0
    thr = max(0.24, med + 1.5 * std)

    min_gap_frames = max(1, int(round(min_scene_s * fps)))
    edge_pad = max(1, int(round(0.6 * fps)))
    peaks: list[tuple[int, float]] = []
    for i in range(edge_pad, len(scores) - edge_pad):
        if scores[i] >= thr and scores[i] >= scores[i - 1] and scores[i] >= scores[i + 1]:
            peaks.append((i, scores[i]))

    peaks.sort(key=lambda item: item[1], reverse=True)
    selected: list[tuple[int, float]] = []
    for idx, sc in peaks:
        if all(abs(idx - p_idx) >= min_gap_frames for p_idx, _ in selected):
            selected.append((idx, sc))
        if len(selected) >= max_cuts:
            break
    selected.sort(key=lambda item: item[0])

    return [
        {
            "index": k + 1,
            "source": "soft_transition_detect",
            "type": "detected_soft_dissolve",
            "soft_score": round(float(sc), 3),
            "t_start_s": round(max(0.0, idx / fps - 0.5), 3),
            "trans_s": 1.0,
        }
        for k, (idx, sc) in enumerate(selected)
    ]


def _detect_soft_transitions(video_path: Path, duration_s: float, max_cuts: int = 8) -> list[dict[str, Any]]:
    """Sample low-res frames at 2 fps and detect soft dissolves/fades."""
    if np is None or duration_s < 4.0:
        return []
    sample_fps = 2.0
    max_frames = min(240, max(12, int(round(duration_s * sample_fps)) + 2))
    with tempfile.TemporaryDirectory(prefix="soft_tr_") as td:
        pat = Path(td) / "s_%04d.png"
        subprocess.run(
            [
                FFMPEG, "-y", "-v", "error",
                "-i", str(video_path),
                "-vf", f"fps={sample_fps},scale=160:-2",
                "-frames:v", str(max_frames),
                str(pat),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        files = sorted(Path(td).glob("s_*.png"))
        frames = [Image.open(fp).convert("RGB") for fp in files]
    return detect_soft_transitions_from_frames(frames, fps=sample_fps, min_scene_s=1.8, max_cuts=max_cuts)


def _draw_lab_panel(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    cur: dict[str, Any],
    prev: dict[str, Any] | None,
    font: Any,
    font_sm: Any,
) -> None:
    draw.rectangle((x, y, x + w, y + h), fill=(20, 22, 29), outline=(52, 60, 74))
    l_val = cur.get("lab_l_median")
    a_val = cur.get("lab_a_median")
    b_val = cur.get("lab_b_median")
    # Draw LAB color-temperature bar (prev -> current)
    bar_x, bar_y, bar_w, bar_h = x + 10, y + 24, w - 20, 34
    if l_val is not None and a_val is not None and b_val is not None:
        rgb_cur = _lab_to_rgb_tuple(l_val, a_val, b_val)
        if prev is not None and prev.get("lab_l_median") is not None and prev.get("lab_a_median") is not None and prev.get("lab_b_median") is not None:
            rgb_prev = _lab_to_rgb_tuple(prev["lab_l_median"], prev["lab_a_median"], prev["lab_b_median"])
            for i in range(bar_w):
                t = i / max(1, bar_w - 1)
                c = tuple(int(round(rgb_prev[k] * (1 - t) + rgb_cur[k] * t)) for k in range(3))
                draw.line((bar_x + i, bar_y, bar_x + i, bar_y + bar_h), fill=c)
        else:
            draw.rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), fill=rgb_cur)
        draw.rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), outline=(190, 200, 215))
    draw.text((x + 10, y + 6), "CIE LAB TEMP BAR (prev -> cur)", font=font_sm, fill=(215, 225, 240))

    # Light direction compass
    cx, cy, rad = x + w - 48, y + h - 52, 28
    draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=(120, 135, 160), width=1, fill=(28, 32, 42))
    ang_deg = cur.get("light_dir_deg")
    strength = float(cur.get("light_dir_strength") or 0.0)
    if ang_deg is not None:
        rad_a = math.radians(ang_deg)
        elen = rad * max(0.28, min(0.95, strength * 1.4))
        ex = cx + int(round(math.cos(rad_a) * elen))
        ey = cy - int(round(math.sin(rad_a) * elen))
        draw.line((cx, cy, ex, ey), fill=(255, 215, 95), width=3)
        draw.ellipse((ex - 3, ey - 3, ex + 3, ey + 3), fill=(255, 235, 145))
        draw.text((cx - 18, cy + rad + 4), f"{ang_deg:.0f}deg", font=font_sm, fill=(255, 220, 120))

    # Compact numeric readout
    dt_txt = f"{cur['delta_b_temp']:+.1f}" if cur.get("delta_b_temp") is not None else "n/a"
    dl_txt = f"{cur['delta_l']:+.1f}" if cur.get("delta_l") is not None else "n/a"
    dd_txt = f"{cur['delta_light_dir_deg']:.0f}deg" if cur.get("delta_light_dir_deg") is not None else "n/a"
    cv_txt = f"{cur['flow_temporal_cv']:.2f}" if cur.get("flow_temporal_cv") is not None else "n/a"
    sp_txt = f"{cur['loop_reset_spike_ratio']:.2f}x" if cur.get("loop_reset_spike_ratio") is not None else "n/a"
    pn_txt = f"{cur['pinned_zone_pct']:.1f}%" if cur.get("pinned_zone_pct") is not None else "n/a"
    rcv_txt = f"{cur['residual_flow_temporal_cv']:.2f}" if cur.get("residual_flow_temporal_cv") is not None else "n/a"
    coh_txt = f"{cur['global_flow_coherence']:.2f}" if cur.get("global_flow_coherence") is not None else "n/a"
    trel_txt = f"@{cur['loop_reset_t_rel_s']:.1f}s" if cur.get("loop_reset_t_rel_s") is not None else ""
    tex_txt = f"{cur['textured_px_pct']:.0f}%" if cur.get("textured_px_pct") is not None else "n/a"
    lines = [
        f"L*={l_val if l_val is not None else 'n/a'}  b*={b_val if b_val is not None else 'n/a'}",
        f"p90-10={cur.get('luma_p90_p10', 'n/a')}  dL={dl_txt}",
        f"dTemp={dt_txt}  dDir={dd_txt}",
        f"CV={cv_txt}  rCV={rcv_txt}",
        f"SPK={sp_txt}{trel_txt}{'*' if cur.get('loop_reset_advisory') else ''}",
        f"PIN={pn_txt}{'!' if cur.get('pinned_overlay_flag') else ''} (tex={tex_txt})",
        f"CAM={'DOM' if cur.get('camera_motion_dominant') else 'LOC'} ({coh_txt})",
    ]
    ty = bar_y + bar_h + 6
    for ln in lines:
        draw.text((x + 10, ty), ln, font=font_sm, fill=(235, 240, 248))
        ty += 13


def build_physics_continuity_strip(
    video_path: Path,
    tmp_dir: Path,
    out_path: Path,
    transitions: list[dict[str, Any]],
    duration_s: float,
    *,
    exclude_top_pct: float = 0.14,
    exclude_bottom_pct: float = 0.0,
    segment_source: str = "ffmpeg_scene_detect",
    cell_w: int = 240,
    max_scenes: int = 10,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Generate 05_physics_continuity_strip.png and per-scene physics/continuity stats."""
    segments = _build_scene_segments(transitions, duration_s, max_scenes=max_scenes)
    pad = 8
    label_h = 24
    banner_h = 34
    f = _font(12)
    f_sm = _font(11)
    f_title = _font(13)

    per_scene_data: list[tuple[str, float, float, Image.Image, Image.Image | None, dict[str, Any], list[float]]] = []
    stats_list: list[dict[str, Any]] = []

    for ri, (label, sa, sb) in enumerate(segments):
        dense = _extract_dense_scene_frames(video_path, tmp_dir, f"ph_{ri}", sa, sb, target_w=320, fps=6.0, max_frames=36)
        if not dense:
            dense = [_extract_frame(video_path, (sa + sb) * 0.5, tmp_dir, f"ph_fb_{ri}", duration_s)]
        metrics, flow_viz, pair_series = analyze_scene_frames_physics(
            dense,
            exclude_top_pct=exclude_top_pct,
            exclude_bottom_pct=exclude_bottom_pct,
            segment_source=segment_source,
            scene_duration_s=max(0.25, sb - sa),
        )
        stat_entry: dict[str, Any] = {
            "label": label,
            "t_start_s": round(sa, 3),
            "t_end_s": round(sb, 3),
            **metrics,
        }
        stats_list.append(stat_entry)
        mid_frame = dense[len(dense) // 2]
        per_scene_data.append((label, sa, sb, mid_frame, flow_viz, stat_entry, pair_series))

    compute_cross_scene_lighting_deltas(stats_list)

    probe_im = _fit_width(per_scene_data[0][3], cell_w)
    cell_h = max(180, probe_im.size[1])
    spark_w = 270
    lab_w = 260
    sheet_w = pad + cell_w + pad + cell_w + pad + spark_w + pad + lab_w + pad
    row_h = banner_h + label_h + cell_h + pad
    sheet_h = pad + len(per_scene_data) * row_h
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 13, 17))
    draw = ImageDraw.Draw(sheet)

    for ri, (label, sa, sb, mid_frame, flow_viz, st, pair_series) in enumerate(per_scene_data):
        ry = pad + ri * row_h
        flags: list[str] = []
        if st.get("robot_metronome_flag"):
            flags.append("ROBOT_METRONOME")
        if st.get("loop_reset_flag"):
            flags.append("LOOP_RESET")
        elif st.get("loop_reset_advisory"):
            flags.append("SPIKE_ADVISORY(entry)" if st.get("loop_reset_in_entry_window") else "SPIKE_ADVISORY(unseg)")
        if st.get("pinned_overlay_flag"):
            flags.append("PINNED_OVERLAY")
        if st.get("cross_scene_lighting_jump_flag"):
            flags.append("LIGHT_JUMP")
        if not st.get("cv2_available", True):
            flags.append("NO_CV2")

        cv_s = f"{st['flow_temporal_cv']:.2f}" if st.get("flow_temporal_cv") is not None else "n/a"
        sp_s = f"{st['loop_reset_spike_ratio']:.2f}x" if st.get("loop_reset_spike_ratio") is not None else "n/a"
        pn_s = f"{st['pinned_zone_pct']:.1f}%" if st.get("pinned_zone_pct") is not None else "n/a"
        dt_s = f"{st['delta_b_temp']:+.1f}" if st.get("delta_b_temp") is not None else "-"
        flag_str = f" · FLAGS: {', '.join(flags)}" if flags else " · OK"
        title = f"{label} · {_fmt_time(sa)}-{_fmt_time(sb)} · CV={cv_s} SPIKE={sp_s} PINNED={pn_s} dTemp={dt_s}{flag_str}"
        has_alert = any(fl not in ("NO_CV2", "SPIKE_ADVISORY(unseg)") for fl in flags)
        banner_bg = (74, 34, 30) if has_alert else ((62, 52, 26) if "SPIKE_ADVISORY(unseg)" in flags else (30, 42, 56))
        draw.rectangle((pad, ry, sheet_w - pad, ry + banner_h - 4), fill=banner_bg)
        draw.text((pad + 8, ry + 8), title, font=f_title, fill=(246, 248, 252))

        y0_cell = ry + banner_h
        # Col 1: mid-scene frame with subtle ROI guide lines
        x1 = pad
        im_fit = _fit_width(mid_frame, cell_w)
        if im_fit.size[1] > cell_h:
            im_fit = im_fit.resize((cell_w, cell_h), Image.Resampling.LANCZOS)
        _draw_label_bar(draw, x1, y0_cell, cell_w, f"MID FRAME · {_fmt_time((sa + sb) * 0.5)}", f)
        sheet.paste(im_fit, (x1, y0_cell + label_h))
        if exclude_top_pct > 0:
            ry_top = y0_cell + label_h + int(round(im_fit.size[1] * exclude_top_pct))
            draw.line((x1, ry_top, x1 + cell_w, ry_top), fill=(255, 220, 90), width=1)
        if exclude_bottom_pct > 0:
            ry_bot = y0_cell + label_h + int(round(im_fit.size[1] * (1.0 - exclude_bottom_pct)))
            draw.line((x1, ry_bot, x1 + cell_w, ry_bot), fill=(255, 220, 90), width=1)

        # Col 2: HSV optical flow visualization
        x2 = x1 + cell_w + pad
        _draw_label_bar(draw, x2, y0_cell, cell_w, "OPTICAL FLOW (HSV)", f, fg=(150, 235, 255))
        if flow_viz is not None:
            fv_fit = _fit_width(flow_viz, cell_w)
            if fv_fit.size[1] > cell_h:
                fv_fit = fv_fit.resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            sheet.paste(fv_fit, (x2, y0_cell + label_h))
        else:
            draw.rectangle((x2, y0_cell + label_h, x2 + cell_w, y0_cell + label_h + cell_h), fill=(22, 24, 30))
            draw.text((x2 + 12, y0_cell + label_h + cell_h // 2 - 6), "OpenCV unavailable", font=f, fill=(180, 185, 200))

        # Col 3: Temporal flow magnitude sparkline
        x3 = x2 + cell_w + pad
        _draw_label_bar(draw, x3, y0_cell, spark_w, "TEMPORAL FLOW CV & SPIKES", f, fg=(170, 245, 205))
        _draw_sparkline(
            draw, x3, y0_cell + label_h, spark_w, cell_h, pair_series, f_sm,
            bool(st.get("loop_reset_flag")), bool(st.get("robot_metronome_flag")),
        )

        # Col 4: CIE LAB temp swatch bar & compass
        x4 = x3 + spark_w + pad
        _draw_label_bar(draw, x4, y0_cell, lab_w, "LAB TEMP & LIGHT DIR", f, fg=(255, 215, 130))
        prev_st = stats_list[ri - 1] if ri > 0 else None
        _draw_lab_panel(draw, x4, y0_cell + label_h, lab_w, cell_h, st, prev_st, f, f_sm)

    sheet.save(out_path, "PNG", optimize=True)
    meta = {
        "path": str(out_path),
        "scenes": len(per_scene_data),
        "cv2_available": CV2_AVAILABLE,
        "exclude_top_pct": exclude_top_pct,
        "exclude_bottom_pct": exclude_bottom_pct,
        "width": sheet_w,
        "height": sheet_h,
    }
    return meta, stats_list


def main() -> int:
    parser = argparse.ArgumentParser(description="Build mute-first review strips for film-critic VQQA.")
    parser.add_argument("--input", required=True, help="Path to MP4/MOV video file")
    parser.add_argument("--out-dir", required=True, help="Directory for output strips and probe_summary.json")
    parser.add_argument("--film-json", default=None, help="Optional CelStudio film.json for exact cut boundaries")
    parser.add_argument("--cuts", default=None, help="Optional comma-separated cut timestamps in seconds (e.g. 7.0,14.0)")
    parser.add_argument("--motion-samples", type=int, default=12, help="Frames in 01_motion_strip.png (default 12)")
    parser.add_argument("--skip-aliveness", action="store_true", help="Skip 04_scene_aliveness_strips.png generation")
    parser.add_argument("--skip-physics-probes", action="store_true", help="Skip 05_physics_continuity_strip.png and scene_physics probes")
    parser.add_argument("--exclude-top-pct", type=float, default=0.14, help="Top caption fraction excluded from motion stats (default 0.14)")
    parser.add_argument("--exclude-bottom-pct", type=float, default=0.0, help="Bottom subtitle fraction excluded from motion stats (default 0.0)")
    args = parser.parse_args()

    video_path = Path(args.input).expanduser().resolve()
    if not video_path.exists():
        print(f"ERROR: Input video not found: {video_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    probe = probe_video(video_path)
    duration_s = float(probe["duration_s"])
    fps = float(probe["fps"])

    film_json_path: Path | None = None
    if args.film_json:
        cand = Path(args.film_json).expanduser().resolve()
        if cand.exists():
            film_json_path = cand
    else:
        sibling = video_path.parent / "film.json"
        if sibling.exists():
            film_json_path = sibling

    if film_json_path is not None:
        transitions = _load_transitions_from_film_json(film_json_path, duration_s)
        segment_source = "film_json"
    elif args.cuts:
        raw_cuts = [float(part.strip()) for part in args.cuts.split(",") if part.strip()]
        transitions = [
            {
                "index": i + 1,
                "source": "cli_cuts",
                "type": "declared_cut",
                "t_start_s": round(max(0.0, min(duration_s, t)), 3),
                "trans_s": 1.2,
            }
            for i, t in enumerate(sorted(raw_cuts))
        ]
        segment_source = "cuts_arg"
    else:
        transitions = _detect_scene_cuts(video_path, duration_s)
        if transitions:
            segment_source = "ffmpeg_scene_detect"
        else:
            transitions = _detect_soft_transitions(video_path, duration_s)
            segment_source = "soft_transition_detect" if transitions else "fallback_unsegmented"

    cv2_warning: str | None = None
    if not CV2_AVAILABLE and not args.skip_physics_probes:
        cv2_warning = (
            f"[WARN] OpenCV (cv2) is not available in {sys.executable}. "
            f"Optical flow probes skipped (LAB lighting still computed). "
            f"Run with {CELSTUDIO_VENV_PYTHON} for full Farneback physics probes."
        )
        print(cv2_warning, file=sys.stderr)

    with tempfile.TemporaryDirectory(prefix="film_review_") as td:
        tmp_dir = Path(td)
        motion_meta = build_motion_strip(
            video_path, tmp_dir, out_dir / "01_motion_strip.png", duration_s, fps, samples=args.motion_samples
        )
        trans_meta = build_transition_strips(
            video_path, tmp_dir, out_dir / "02_transition_strips.png", transitions, duration_s
        )
        mobile_meta = build_mobile_360_strip(
            video_path, tmp_dir, out_dir / "03_mobile_360px_strip.png", transitions, duration_s
        )
        aliveness_meta = None
        aliveness_stats: list[dict[str, Any]] = []
        if not args.skip_aliveness:
            aliveness_meta, aliveness_stats = build_scene_aliveness_strips(
                video_path,
                tmp_dir,
                out_dir / "04_scene_aliveness_strips.png",
                transitions,
                duration_s,
                exclude_top_pct=args.exclude_top_pct,
                exclude_bottom_pct=args.exclude_bottom_pct,
            )
        physics_meta = None
        physics_stats: list[dict[str, Any]] = []
        if not args.skip_physics_probes:
            physics_meta, physics_stats = build_physics_continuity_strip(
                video_path,
                tmp_dir,
                out_dir / "05_physics_continuity_strip.png",
                transitions,
                duration_s,
                exclude_top_pct=args.exclude_top_pct,
                exclude_bottom_pct=args.exclude_bottom_pct,
                segment_source=segment_source,
            )

    summary = {
        "probe": probe,
        "film_json_used": str(film_json_path) if film_json_path else None,
        "segment_source": segment_source,
        "transitions": transitions,
        "scene_aliveness": aliveness_stats,
        "scene_physics": physics_stats,
        "physics_meta": {
            "cv2_available": CV2_AVAILABLE,
            "cv2_warning": cv2_warning,
            "skipped": bool(args.skip_physics_probes),
            "segment_source": segment_source,
            "exclude_top_pct": args.exclude_top_pct,
            "exclude_bottom_pct": args.exclude_bottom_pct,
        },
        "outputs": {
            "motion_strip": motion_meta,
            "transition_strips": trans_meta,
            "mobile_360px_strip": mobile_meta,
            "scene_aliveness_strips": aliveness_meta,
            "physics_continuity_strip": physics_meta,
        },
    }
    summary_path = out_dir / "probe_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "out_dir": str(out_dir),
        "summary": str(summary_path),
        "segment_source": segment_source,
        "cv2_available": CV2_AVAILABLE,
        "transitions_count": len(transitions),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
