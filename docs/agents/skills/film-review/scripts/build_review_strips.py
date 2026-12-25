#!/usr/bin/env python3
"""Extract deterministic visual review strips from any MP4/MOV for film-critic VQQA audits.

Outputs inside --out-dir:
  - 01_motion_strip.png          (4-col grid of evenly spaced frames across the full film)
  - 02_transition_strips.png     (5-col rows: PRE-CLEAR -300ms | START | MID | END | POST +350ms)
  - 03_mobile_360px_strip.png    (2-col grid at exact 360 px native cell width)
  - 04_scene_aliveness_strips.png (5-col rows per scene >= 1.8 s: 4 intra-scene frames | motion heatmap)
  - probe_summary.json           (ffprobe metadata, volumedetect, transitions, scene_aliveness stats)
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
            if sb - sa >= 1.4:
                sid = (
                    transitions[i - 1].get("scene_id")
                    if (i > 0 and transitions[i - 1].get("scene_id"))
                    else f"S{i + 1}"
                )
                segments.append((str(sid), sa, sb))
    else:
        # Single-shot or undetected slow dissolve: inspect 3 equal segments across the film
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Build mute-first review strips for film-critic VQQA.")
    parser.add_argument("--input", required=True, help="Path to MP4/MOV video file")
    parser.add_argument("--out-dir", required=True, help="Directory for output strips and probe_summary.json")
    parser.add_argument("--film-json", default=None, help="Optional CelStudio film.json for exact cut boundaries")
    parser.add_argument("--cuts", default=None, help="Optional comma-separated cut timestamps in seconds (e.g. 7.0,14.0)")
    parser.add_argument("--motion-samples", type=int, default=12, help="Frames in 01_motion_strip.png (default 12)")
    parser.add_argument("--skip-aliveness", action="store_true", help="Skip 04_scene_aliveness_strips.png generation")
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
    else:
        transitions = _detect_scene_cuts(video_path, duration_s)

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

    summary = {
        "probe": probe,
        "film_json_used": str(film_json_path) if film_json_path else None,
        "transitions": transitions,
        "scene_aliveness": aliveness_stats,
        "outputs": {
            "motion_strip": motion_meta,
            "transition_strips": trans_meta,
            "mobile_360px_strip": mobile_meta,
            "scene_aliveness_strips": aliveness_meta,
        },
    }
    summary_path = out_dir / "probe_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "out_dir": str(out_dir), "summary": str(summary_path), "transitions_count": len(transitions)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
