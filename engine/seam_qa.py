"""F1: Headless read-only video seam & continuity QA (`audit_film_seams`).

Detects:
- Black frame runs (`BLACK_FRAME_RUN`)
- Luminance jumps at cuts (`LUMA_JUMP`)
- 1-frame bounce / flash-back (`FRAME_BOUNCE`)
- Freeze runs (`FREEZE_RUN`)
- Audio silence (`AUDIO_SILENCE`) and clipping (`AUDIO_CLIPPING`)

Never mutates scenes, films, or source videos. Writes optional 3-column
(`t-1 | t | t+1`) contact sheet PNGs solely under `<root>/.cache/qa/`.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw

from engine.mcp_envelope import StudioToolError, ok_envelope, safe_join_root
from engine.studio_fabric import sha256_file

DEFAULT_THRESHOLDS: dict[str, float] = {
    "black_luma_max": 8.0,
    "black_variance_max": 5.0,
    "min_black_run_frames": 2.0,
    "luma_jump_warn": 45.0,
    "luma_jump_fail": 85.0,
    "bounce_diff_ratio": 0.25,
    "max_freeze_sec": 1.5,
    "audio_silence_dbfs": -60.0,
    "audio_clip_peak_dbfs": -0.3,
}


def _probe_media(video_path: Path) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate,avg_frame_rate,nb_frames",
                "-of", "json", str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        info = json.loads(proc.stdout)
    except Exception as exc:
        raise StudioToolError("INVALID_MEDIA", f"ffprobe failed for '{video_path}': {exc}") from exc

    streams = info.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if vstream is None:
        raise StudioToolError("INVALID_MEDIA", f"No video stream found in '{video_path}'")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    def _parse_fps(val: str | None) -> float:
        if not val or val == "0/0":
            return 0.0
        if "/" in val:
            num, den = val.split("/", 1)
            return float(num) / float(den) if float(den) != 0 else 0.0
        return float(val)

    fps = _parse_fps(vstream.get("avg_frame_rate")) or _parse_fps(vstream.get("r_frame_rate")) or 24.0
    duration = float((info.get("format") or {}).get("duration") or 0.0)
    return {
        "duration_sec": round(duration, 4),
        "fps": round(fps, 4),
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "has_audio": has_audio,
    }


def _measure_audio_levels(video_path: Path) -> tuple[float | None, float | None]:
    """Decode audio to mono s16le PCM via ffmpeg and compute RMS & peak dBFS."""
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-i", str(video_path),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
            ],
            capture_output=True,
            timeout=20,
            check=True,
        )
    except Exception:
        return None, None
    raw = proc.stdout
    if not raw or len(raw) < 2:
        return -120.0, -120.0
    samples = np.frombuffer(raw[: (len(raw) // 2) * 2], dtype=np.int16).astype(np.float64) / 32768.0
    if samples.size == 0:
        return -120.0, -120.0
    rms = float(np.sqrt(np.mean(samples * samples)))
    peak = float(np.max(np.abs(samples)))
    rms_db = round(20.0 * math.log10(max(rms, 1e-6)), 2)
    peak_db = round(20.0 * math.log10(max(peak, 1e-6)), 2)
    return rms_db, peak_db


def _frame_luma_bt709(bgr: np.ndarray) -> np.ndarray:
    """Compute BT.709 luminance (0..255 float32) from OpenCV BGR frame."""
    b = bgr[:, :, 0].astype(np.float32)
    g = bgr[:, :, 1].astype(np.float32)
    r = bgr[:, :, 2].astype(np.float32)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _derive_cuts_from_film(root: Path, film_id: str) -> tuple[list[float], Path | None]:
    fjson = safe_join_root(root, "films", film_id, "film.json")
    if not fjson.is_file():
        raise StudioToolError("TARGET_NOT_FOUND", f"Film '{film_id}' not found", details={"film_id": film_id})
    film = json.loads(fjson.read_text(encoding="utf-8"))
    cuts: list[float] = []
    acc_ms = 0.0
    clips = film.get("clips") or []
    for idx, cl in enumerate(clips[:-1]):
        acc_ms += max(0.0, float(cl.get("durationMs") or 5000.0))
        cuts.append(round(acc_ms / 1000.0, 4))

    # Best-effort default rendered MP4 location
    cand = safe_join_root(root, "exports", f"film_{film_id}_final.mp4")
    if not cand.is_file():
        cand = safe_join_root(root, "exports", f"film_{film_id}_draft.mp4")
    return cuts, cand if cand.is_file() else None


def _write_contact_sheet(
    root: Path,
    video_path: Path,
    issues: list[dict[str, Any]],
    total_frames: int,
    fingerprint: str,
) -> str:
    qa_dir = safe_join_root(root, ".cache", "qa")
    qa_dir.mkdir(parents=True, exist_ok=True)
    out_path = qa_dir / f"seam_qa_{fingerprint[:12]}.png"

    tile_w, tile_h = 240, 135
    pad = 8
    header_h = 22
    rows = max(1, min(len(issues), 12))
    canvas = Image.new("RGB", (tile_w * 3 + pad * 4, rows * (tile_h + header_h + pad) + pad), (20, 22, 26))
    draw = ImageDraw.Draw(canvas)

    cap = cv2.VideoCapture(str(video_path))
    try:
        for r_idx, issue in enumerate(issues[:rows]):
            fi = max(0, min(total_frames - 1, int(issue.get("frame_index") or 0)))
            triplet = [max(0, fi - 1), fi, min(total_frames - 1, fi + 1)]
            y0 = pad + r_idx * (tile_h + header_h + pad)
            label = f"#{r_idx + 1} {issue['code']} [{issue['severity'].upper()}] f={fi} ({issue['timestamp_sec']:.2f}s)"
            draw.text((pad, y0), label, fill=(240, 240, 240))
            for c_idx, tf in enumerate(triplet):
                x0 = pad + c_idx * (tile_w + pad)
                cap.set(cv2.CAP_PROP_POS_FRAMES, tf)
                ok, frame = cap.read()
                if ok and frame is not None:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    im = Image.fromarray(rgb).resize((tile_w, tile_h), Image.Resampling.BILINEAR)
                    canvas.paste(im, (x0, y0 + header_h))
                draw.text((x0 + 4, y0 + header_h + 4), f"f={tf}", fill=(255, 220, 90))
    finally:
        cap.release()

    canvas.save(out_path, format="PNG", optimize=True)
    return str(out_path)


def audit_film_seams(
    root: str | Path,
    film_id: str | None = None,
    video_path: str | None = None,
    cut_timestamps_sec: list[float] | None = None,
    thresholds: dict[str, float] | None = None,
    generate_contact_sheet: bool = False,
) -> dict[str, Any]:
    """Read-only automated seam/continuity QA returning standard MCP envelope."""
    try:
        root_p = Path(root).expanduser().resolve()
        if not film_id and not video_path:
            raise StudioToolError("INVALID_ARGUMENTS", "Provide at least one of film_id or video_path")

        cfg = dict(DEFAULT_THRESHOLDS)
        if thresholds:
            for k, v in thresholds.items():
                if k in cfg:
                    cfg[k] = float(v)

        derived_cuts: list[float] = []
        film_video: Path | None = None
        if film_id:
            derived_cuts, film_video = _derive_cuts_from_film(root_p, str(film_id).strip())

        if video_path:
            raw_vp = str(video_path).strip()
            vp_path = Path(raw_vp)
            resolved_vp = safe_join_root(root_p, raw_vp) if not vp_path.is_absolute() else Path(vp_path.resolve())
            # Enforce workspace boundary via realpath + commonpath
            safe_join_root(root_p, str(resolved_vp))
        elif film_video is not None:
            resolved_vp = film_video
        else:
            raise StudioToolError("TARGET_NOT_FOUND", f"No video found for film '{film_id}'")

        if not resolved_vp.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"Video not found: '{resolved_vp}'")

        media = _probe_media(resolved_vp)
        fps = float(media["fps"] or 24.0)
        cuts = [float(t) for t in (cut_timestamps_sec if cut_timestamps_sec is not None else derived_cuts)]

        cap = cv2.VideoCapture(str(resolved_vp))
        if not cap.isOpened():
            raise StudioToolError("INVALID_MEDIA", f"OpenCV could not open '{resolved_vp}'")

        lumas_mean: list[float] = []
        lumas_var: list[float] = []
        thumbs: list[np.ndarray] = []
        try:
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
                y = _frame_luma_bt709(small)
                lumas_mean.append(float(np.mean(y)))
                lumas_var.append(float(np.var(y)))
                thumbs.append(y)
        finally:
            cap.release()

        frame_count = len(thumbs)
        if frame_count == 0:
            raise StudioToolError("INVALID_MEDIA", f"Video contains zero readable frames: '{resolved_vp}'")

        rms_db, peak_db = (None, None)
        if media["has_audio"]:
            rms_db, peak_db = _measure_audio_levels(resolved_vp)

        issues: list[dict[str, Any]] = []

        # 1. Black frame runs
        min_black = max(1, int(round(cfg["min_black_run_frames"])))
        run_start: int | None = None
        for i in range(frame_count):
            is_black = (lumas_mean[i] <= cfg["black_luma_max"]) and (lumas_var[i] <= cfg["black_variance_max"])
            if is_black and run_start is None:
                run_start = i
            elif not is_black and run_start is not None:
                run_len = i - run_start
                if run_len >= min_black:
                    issues.append({
                        "code": "BLACK_FRAME_RUN",
                        "severity": "fail",
                        "timestamp_sec": round(run_start / fps, 4),
                        "frame_index": run_start,
                        "measured": run_len,
                        "threshold": min_black,
                        "context": f"{run_len} consecutive black frames ({run_start}..{i - 1})",
                        "suggested_fix": "Trim or replace black gap frames at this timestamp.",
                    })
                run_start = None
        if run_start is not None and (frame_count - run_start) >= min_black:
            run_len = frame_count - run_start
            issues.append({
                "code": "BLACK_FRAME_RUN",
                "severity": "fail",
                "timestamp_sec": round(run_start / fps, 4),
                "frame_index": run_start,
                "measured": run_len,
                "threshold": min_black,
                "context": f"{run_len} consecutive black frames at tail ({run_start}..{frame_count - 1})",
                "suggested_fix": "Trim trailing black frames.",
            })

        # 2. Freeze runs (consecutive frames with MAD < 0.5)
        min_freeze_frames = max(2, int(round(cfg["max_freeze_sec"] * fps)))
        freeze_start: int | None = None
        for i in range(1, frame_count):
            mad = float(np.mean(np.abs(thumbs[i] - thumbs[i - 1])))
            if mad < 0.5:
                if freeze_start is None:
                    freeze_start = i - 1
            else:
                if freeze_start is not None:
                    flen = i - freeze_start
                    if flen >= min_freeze_frames:
                        dur_s = round(flen / fps, 3)
                        issues.append({
                            "code": "FREEZE_RUN",
                            "severity": "warn",
                            "timestamp_sec": round(freeze_start / fps, 4),
                            "frame_index": freeze_start,
                            "measured": dur_s,
                            "threshold": cfg["max_freeze_sec"],
                            "context": f"Frozen frames for {dur_s:.2f}s ({freeze_start}..{i - 1})",
                            "suggested_fix": "Check missing keyframes or stalled source clip.",
                        })
                    freeze_start = None
        if freeze_start is not None and (frame_count - freeze_start) >= min_freeze_frames:
            flen = frame_count - freeze_start
            dur_s = round(flen / fps, 3)
            issues.append({
                "code": "FREEZE_RUN",
                "severity": "warn",
                "timestamp_sec": round(freeze_start / fps, 4),
                "frame_index": freeze_start,
                "measured": dur_s,
                "threshold": cfg["max_freeze_sec"],
                "context": f"Frozen tail frames for {dur_s:.2f}s ({freeze_start}..{frame_count - 1})",
                "suggested_fix": "Trim or animate the held tail segment.",
            })

        # 3. Cut luma jumps & 1-frame bounce detection
        checked_cuts = 0
        for ct in cuts:
            fi = int(round(ct * fps))
            if fi <= 0 or fi >= frame_count:
                continue
            checked_cuts += 1
            dl = abs(lumas_mean[fi] - lumas_mean[fi - 1])
            if dl >= cfg["luma_jump_fail"]:
                issues.append({
                    "code": "LUMA_JUMP",
                    "severity": "fail",
                    "timestamp_sec": round(fi / fps, 4),
                    "frame_index": fi,
                    "measured": round(dl, 2),
                    "threshold": cfg["luma_jump_fail"],
                    "context": f"BT.709 luma jump {dl:.1f} at cut {ct:.2f}s",
                    "suggested_fix": "Match exposure/grade across cut or add a short dissolve.",
                })
            elif dl >= cfg["luma_jump_warn"]:
                issues.append({
                    "code": "LUMA_JUMP",
                    "severity": "warn",
                    "timestamp_sec": round(fi / fps, 4),
                    "frame_index": fi,
                    "measured": round(dl, 2),
                    "threshold": cfg["luma_jump_warn"],
                    "context": f"BT.709 luma jump {dl:.1f} at cut {ct:.2f}s",
                    "suggested_fix": "Review exposure continuity across the splice.",
                })

            if fi + 1 < frame_count:
                d_prev_cur = float(np.mean(np.abs(thumbs[fi] - thumbs[fi - 1])))
                d_prev_next = float(np.mean(np.abs(thumbs[fi + 1] - thumbs[fi - 1])))
                if d_prev_cur >= 10.0:
                    ratio = d_prev_next / d_prev_cur
                    if ratio <= cfg["bounce_diff_ratio"]:
                        issues.append({
                            "code": "FRAME_BOUNCE",
                            "severity": "fail",
                            "timestamp_sec": round(fi / fps, 4),
                            "frame_index": fi,
                            "measured": round(ratio, 4),
                            "threshold": cfg["bounce_diff_ratio"],
                            "context": f"1-frame bounce ratio {ratio:.3f} (diff prev->next={d_prev_next:.1f}, prev->cur={d_prev_cur:.1f})",
                            "suggested_fix": "Remove flash/reverted frame at splice boundary.",
                        })

        # Also scan entire timeline for unrequested 1-frame bounces (avoid duplicating cut indices)
        cut_frames = {int(round(ct * fps)) for ct in cuts}
        for fi in range(1, frame_count - 1):
            if fi in cut_frames:
                continue
            d_prev_cur = float(np.mean(np.abs(thumbs[fi] - thumbs[fi - 1])))
            if d_prev_cur < 15.0:
                continue
            d_prev_next = float(np.mean(np.abs(thumbs[fi + 1] - thumbs[fi - 1])))
            ratio = d_prev_next / d_prev_cur
            if ratio <= cfg["bounce_diff_ratio"]:
                issues.append({
                    "code": "FRAME_BOUNCE",
                    "severity": "fail",
                    "timestamp_sec": round(fi / fps, 4),
                    "frame_index": fi,
                    "measured": round(ratio, 4),
                    "threshold": cfg["bounce_diff_ratio"],
                    "context": f"1-frame bounce ratio {ratio:.3f} at frame {fi}",
                    "suggested_fix": "Inspect and trim transient flash or snapped frame.",
                })

        # 4. Audio silence / clipping
        if media["has_audio"] and rms_db is not None and peak_db is not None:
            if rms_db <= cfg["audio_silence_dbfs"]:
                issues.append({
                    "code": "AUDIO_SILENCE",
                    "severity": "warn",
                    "timestamp_sec": 0.0,
                    "frame_index": 0,
                    "measured": rms_db,
                    "threshold": cfg["audio_silence_dbfs"],
                    "context": f"Audio track RMS {rms_db:.2f} dBFS is effectively silent",
                    "suggested_fix": "Verify audio track routing or gain before export.",
                })
            if peak_db >= cfg["audio_clip_peak_dbfs"]:
                issues.append({
                    "code": "AUDIO_CLIPPING",
                    "severity": "fail",
                    "timestamp_sec": 0.0,
                    "frame_index": 0,
                    "measured": peak_db,
                    "threshold": cfg["audio_clip_peak_dbfs"],
                    "context": f"Audio track peak {peak_db:.2f} dBFS clips ceiling",
                    "suggested_fix": "Apply true-peak limiter or lower mix gain by 1–2 dB.",
                })

        fail_count = sum(1 for it in issues if it["severity"] == "fail")
        warn_count = sum(1 for it in issues if it["severity"] == "warn")
        overall = "fail" if fail_count > 0 else ("warn" if warn_count > 0 else "pass")

        v_sha = sha256_file(resolved_vp)[:16]
        fp_raw = json.dumps({"sha": v_sha, "cuts": cuts, "thresholds": cfg}, sort_keys=True).encode("utf-8")
        fingerprint = hashlib.sha256(fp_raw).hexdigest()[:16]

        contact_sheet_path: str | None = None
        if generate_contact_sheet and issues:
            contact_sheet_path = _write_contact_sheet(root_p, resolved_vp, issues, frame_count, fingerprint)

        return ok_envelope({
            "status": overall,
            "video_path": str(resolved_vp),
            "input_fingerprint": fingerprint,
            "media": {
                "duration_sec": media["duration_sec"],
                "fps": media["fps"],
                "width": media["width"],
                "height": media["height"],
                "frame_count": frame_count,
                "has_audio": media["has_audio"],
                "audio_rms_dbfs": rms_db,
                "audio_peak_dbfs": peak_db,
            },
            "summary": {
                "fail_count": fail_count,
                "warn_count": warn_count,
                "checked_cuts": checked_cuts,
            },
            "issues": issues,
            "contact_sheet_path": contact_sheet_path,
        })
    except StudioToolError as exc:
        return exc.to_envelope()
    except Exception as exc:
        return StudioToolError("INVALID_MEDIA", str(exc)).to_envelope()
