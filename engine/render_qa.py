"""CelStudio Post-Render Self-Check QA Engine (deterministic, local, 0 kr.).

Automatically inspects a rendered MP4 before the user watches it:
- Stream & file integrity (ffprobe: dimensions, fps, duration, audio presence)
- Black frames (ffmpeg blackdetect)
- Frozen frames (ffmpeg freezedetect)
- Audio loudness & clipping (ffmpeg ebur128: Integrated LUFS & True Peak dBFS)
- Sampled frame visual metrics (luma, blown highlights, sharpness) + optional
  OpenCV Haar-cascade cropped-face edge check (gracefully skipped if unavailable)
- Optional safe-zone / scene-level QA merge via `validate_scene_qa`

Never fabricates scores or hides missing data; returns explicit `metrics`,
`issues`, and actionable `recommended_fixes`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from engine.agent_tools import validate_scene_qa

_BLACK_RE = re.compile(
    r"black_start:(?P<start>[0-9.]+)\s+black_end:(?P<end>[0-9.]+)\s+black_duration:(?P<dur>[0-9.]+)"
)
_FREEZE_START_RE = re.compile(r"freeze_start:\s*(?P<start>[0-9.]+)")
_FREEZE_DUR_RE = re.compile(r"freeze_duration:\s*(?P<dur>[0-9.]+)")
_FREEZE_END_RE = re.compile(r"freeze_end:\s*(?P<end>[0-9.]+)")
_LUFS_I_RE = re.compile(r"^\s*I:\s*(?P<val>-?[0-9.]+)\s*LUFS", re.MULTILINE)
_TRUE_PEAK_RE = re.compile(r"^\s*Peak:\s*(?P<val>-?[0-9.]+)\s*dBFS", re.MULTILINE)


def _parse_fps(rate_str: str | None) -> float | None:
    if not rate_str:
        return None
    try:
        if "/" in rate_str:
            num, den = rate_str.split("/", 1)
            d = float(den)
            return round(float(num) / d, 3) if d > 0 else None
        return round(float(rate_str), 3)
    except Exception:
        return None


def _probe_media(mp4_path: Path, ffprobe_bin: str) -> dict[str, Any]:
    proc = subprocess.run(
        [ffprobe_bin, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(mp4_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe fejlede: {(proc.stderr or proc.stdout).strip()}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur_raw = fmt.get("duration") or (vstream.get("duration") if vstream else None)
    duration_sec = float(dur_raw) if dur_raw is not None else 0.0
    return {
        "file_size_bytes": mp4_path.stat().st_size,
        "duration_sec": round(duration_sec, 3),
        "has_video": vstream is not None,
        "has_audio": astream is not None,
        "width": int(vstream["width"]) if (vstream and vstream.get("width")) else None,
        "height": int(vstream["height"]) if (vstream and vstream.get("height")) else None,
        "fps": _parse_fps(vstream.get("avg_frame_rate") or vstream.get("r_frame_rate")) if vstream else None,
        "video_codec": vstream.get("codec_name") if vstream else None,
        "audio_codec": astream.get("codec_name") if astream else None,
    }


def _detect_black_and_freeze(
    mp4_path: Path,
    ffmpeg_bin: str,
    *,
    duration_sec: float,
    black_min_dur: float,
    freeze_min_dur: float,
) -> tuple[list[dict[str, float]], list[dict[str, float]]]:
    vf = (
        f"blackdetect=d={max(0.05, float(black_min_dur)):.3f}:pix_th=0.10:pic_th=0.98,"
        f"freezedetect=n=-60dB:d={max(0.2, float(freeze_min_dur)):.3f}"
    )
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-nostats", "-i", str(mp4_path), "-vf", vf, "-an", "-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    stderr = proc.stderr or ""

    blacks: list[dict[str, float]] = []
    for m in _BLACK_RE.finditer(stderr):
        blacks.append({
            "start": round(float(m.group("start")), 3),
            "end": round(float(m.group("end")), 3),
            "duration": round(float(m.group("dur")), 3),
        })

    freezes: list[dict[str, float]] = []
    pending_start: float | None = None
    for line in stderr.splitlines():
        ms = _FREEZE_START_RE.search(line)
        if ms:
            pending_start = float(ms.group("start"))
            continue
        md = _FREEZE_DUR_RE.search(line)
        if md and pending_start is not None:
            dur = float(md.group("dur"))
            freezes.append({
                "start": round(pending_start, 3),
                "end": round(pending_start + dur, 3),
                "duration": round(dur, 3),
            })
            pending_start = None
            continue
        me = _FREEZE_END_RE.search(line)
        if me and pending_start is not None:
            end_t = float(me.group("end"))
            freezes.append({
                "start": round(pending_start, 3),
                "end": round(end_t, 3),
                "duration": round(max(0.0, end_t - pending_start), 3),
            })
            pending_start = None

    # FFmpeg freezedetect omits freeze_end/freeze_duration when EOF is reached mid-freeze
    if pending_start is not None and duration_sec > pending_start:
        tail_dur = round(duration_sec - pending_start, 3)
        if tail_dur >= max(0.2, float(freeze_min_dur)):
            freezes.append({
                "start": round(pending_start, 3),
                "end": round(duration_sec, 3),
                "duration": tail_dur,
            })

    return blacks, freezes


def _measure_audio_loudness(mp4_path: Path, ffmpeg_bin: str) -> dict[str, float | None]:
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-nostats", "-i", str(mp4_path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    stderr = proc.stderr or ""
    lufs_matches = _LUFS_I_RE.findall(stderr)
    peak_matches = _TRUE_PEAK_RE.findall(stderr)
    integrated_lufs = float(lufs_matches[-1]) if lufs_matches else None
    true_peak_dbfs = float(peak_matches[-1]) if peak_matches else None
    return {
        "integrated_lufs": round(integrated_lufs, 2) if integrated_lufs is not None else None,
        "true_peak_dbfs": round(true_peak_dbfs, 2) if true_peak_dbfs is not None else None,
    }


def _inspect_sample_frames(
    mp4_path: Path,
    ffmpeg_bin: str,
    duration_sec: float,
    *,
    sample_count: int = 6,
    sample_width: int = 360,
) -> dict[str, Any]:
    if duration_sec <= 0.0 or sample_count <= 0:
        return {"sampled": 0, "frames": [], "face_edge_crops": [], "face_check_available": False}

    n = max(1, min(16, int(sample_count)))
    face_cascade = None
    try:
        import cv2

        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if cascade_path.is_file():
            clf = cv2.CascadeClassifier(str(cascade_path))
            if not clf.empty():
                face_cascade = clf
    except Exception:
        face_cascade = None

    frame_stats: list[dict[str, Any]] = []
    face_edge_crops: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="celstudio_rqa_") as td:
        td_p = Path(td)
        for i in range(n):
            ts = duration_sec * (i + 0.5) / n
            out_png = td_p / f"f_{i:02d}.png"
            proc = subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{ts:.3f}", "-i", str(mp4_path),
                    "-frames:v", "1", "-vf", f"scale={int(sample_width)}:-2",
                    str(out_png),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0 or not out_png.is_file():
                continue
            with Image.open(out_png) as im:
                gray = np.asarray(im.convert("L"), dtype=np.float32)
            h, w = gray.shape
            gx = float(np.abs(np.diff(gray, axis=1)).mean()) if w > 1 else 0.0
            gy = float(np.abs(np.diff(gray, axis=0)).mean()) if h > 1 else 0.0
            frame_stats.append({
                "at_sec": round(ts, 3),
                "mean_luma": round(float(gray.mean()), 2),
                "black_ratio": round(float((gray < 16).mean()), 4),
                "blown_ratio": round(float((gray > 245).mean()), 4),
                "sharpness": round(gx + gy, 2),
            })

            if face_cascade is not None:
                gray_u8 = np.clip(gray, 0, 255).astype(np.uint8)
                faces = face_cascade.detectMultiScale(gray_u8, scaleFactor=1.15, minNeighbors=5, minSize=(24, 24))
                for (fx, fy, fw, fh) in faces:
                    touches_top = fy <= max(2, int(h * 0.02))
                    touches_bottom = (fy + fh) >= h - max(2, int(h * 0.02))
                    if touches_top or touches_bottom:
                        face_edge_crops.append({
                            "at_sec": round(ts, 3),
                            "edge": "top" if touches_top else "bottom",
                            "bbox": [int(fx), int(fy), int(fw), int(fh)],
                        })

    return {
        "sampled": len(frame_stats),
        "frames": frame_stats,
        "face_edge_crops": face_edge_crops,
        "face_check_available": face_cascade is not None,
    }


def _collect_scene_qa_issues(root: Path, *, scene_id: str | None = None, film_id: str | None = None) -> list[dict[str, Any]]:
    scene_ids: list[str] = []
    if scene_id:
        scene_ids.append(scene_id)
    if film_id:
        film_json = root / "films" / film_id / "film.json"
        if film_json.is_file():
            try:
                fdata = json.loads(film_json.read_text(encoding="utf-8"))
                for clip in fdata.get("clips") or []:
                    sid = clip.get("sceneId")
                    if sid and sid not in scene_ids:
                        scene_ids.append(str(sid))
            except Exception:
                pass

    merged: list[dict[str, Any]] = []
    for sid in scene_ids:
        try:
            qa = validate_scene_qa(str(root), sid)
            for iss in qa.get("issues") or []:
                sev = str(iss.get("severity") or "warning").lower()
                merged.append({
                    "severity": "error" if sev in ("error", "critical") else "warning",
                    "code": f"scene_qa:{iss.get('code') or iss.get('type') or 'issue'}",
                    "scene_id": sid,
                    "message": str(iss.get("message") or iss),
                })
        except Exception:
            continue
    return merged


def run_render_qa(
    mp4_path: str | Path,
    *,
    root: str | Path | None = None,
    scene_id: str | None = None,
    film_id: str | None = None,
    black_min_dur: float = 0.25,
    freeze_min_dur: float = 1.5,
    target_lufs_range: tuple[float, float] = (-24.0, -9.0),
    max_true_peak_db: float = -0.5,
    sample_frames: int = 6,
) -> dict[str, Any]:
    """Run deterministic post-render QA on a video file and optional linked scene/film."""
    mp4_p = Path(mp4_path).expanduser().resolve()
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        raise RuntimeError("FFmpeg/FFprobe mangler i PATH.")

    issues: list[dict[str, Any]] = []
    fixes: list[str] = []

    if not mp4_p.is_file():
        return {
            "ok": False,
            "passed": False,
            "source": "deterministic_render_qa",
            "mp4_path": str(mp4_p),
            "metrics": {},
            "issues": [{"severity": "error", "code": "file_missing", "message": f"Filen findes ikke: {mp4_p}"}],
            "recommended_fixes": ["Kør render igen og verificér outputstien."],
        }

    if mp4_p.stat().st_size == 0:
        return {
            "ok": False,
            "passed": False,
            "source": "deterministic_render_qa",
            "mp4_path": str(mp4_p),
            "metrics": {"file_size_bytes": 0},
            "issues": [{"severity": "error", "code": "empty_file", "message": "Renderet MP4 er 0 bytes."}],
            "recommended_fixes": ["Tjek FFmpeg-logs og ledig diskplads, og render igen."],
        }

    probe = _probe_media(mp4_p, ffprobe_bin)
    if not probe["has_video"] or probe["duration_sec"] <= 0.0:
        issues.append({
            "severity": "error",
            "code": "invalid_video_stream",
            "message": "Ingen gyldig videostream eller varighed <= 0s.",
        })
        fixes.append("Verificér at mindst ét klip/scene har gyldige frames før MP4-eksport.")
        return {
            "ok": True,
            "passed": False,
            "source": "deterministic_render_qa",
            "mp4_path": str(mp4_p),
            "metrics": {"probe": probe},
            "issues": issues,
            "recommended_fixes": fixes,
        }

    blacks, freezes = _detect_black_and_freeze(
        mp4_p,
        ffmpeg_bin,
        duration_sec=probe["duration_sec"],
        black_min_dur=black_min_dur,
        freeze_min_dur=freeze_min_dur,
    )
    total_black = round(sum(b["duration"] for b in blacks), 3)
    black_share = total_black / max(0.001, probe["duration_sec"])

    for b in blacks:
        is_interior = b["start"] > 0.15 and b["end"] < (probe["duration_sec"] - 0.15)
        sev = "error" if (is_interior or b["duration"] >= 0.75 or black_share > 0.15) else "warning"
        issues.append({
            "severity": sev,
            "code": "black_frames",
            "at_sec": b["start"],
            "duration_sec": b["duration"],
            "message": f"Sorte frames detekteret ({b['start']:.2f}s–{b['end']:.2f}s, {b['duration']:.2f}s).",
        })
    if blacks:
        fixes.append("Trim sorte ender/mellemrum eller kontrollér lag-synlighed og overgangs-timing.")

    for fr in freezes:
        sev = "error" if fr["duration"] >= max(2.0, float(freeze_min_dur) + 0.5) else "warning"
        issues.append({
            "severity": sev,
            "code": "frozen_frames",
            "at_sec": fr["start"],
            "duration_sec": fr["duration"],
            "message": f"Frosne frames detekteret ({fr['start']:.2f}s–{fr['end']:.2f}s, {fr['duration']:.2f}s).",
        })
    if freezes:
        fixes.append("Tilføj subtil kamerabevægelse, parallakse eller forkort statiske holds til <= 1.5s.")

    audio_metrics: dict[str, float | None] = {"integrated_lufs": None, "true_peak_dbfs": None}
    if probe["has_audio"]:
        audio_metrics = _measure_audio_loudness(mp4_p, ffmpeg_bin)
        lufs = audio_metrics["integrated_lufs"]
        peak = audio_metrics["true_peak_dbfs"]
        if lufs is not None:
            if lufs < -50.0:
                issues.append({
                    "severity": "error",
                    "code": "audio_silent",
                    "message": f"Lydsporet er stort set tavst ({lufs:.1f} LUFS).",
                })
                fixes.append("Tjek lydspor-sti, volumen og `muteOnExport` i film.json.")
            elif lufs < target_lufs_range[0]:
                issues.append({
                    "severity": "warning",
                    "code": "audio_too_quiet",
                    "message": f"Lydniveauet er lavt ({lufs:.1f} LUFS < {target_lufs_range[0]:.1f} LUFS).",
                })
                fixes.append("Hæv master-gain eller normalisér lydsporet mod ca. -14 til -16 LUFS.")
            elif lufs > target_lufs_range[1]:
                issues.append({
                    "severity": "warning",
                    "code": "audio_too_loud",
                    "message": f"Lydniveauet er meget højt ({lufs:.1f} LUFS > {target_lufs_range[1]:.1f} LUFS).",
                })
                fixes.append("Sænk lydstyrken / brug loudness-normalisering mod ca. -14 LUFS.")
        if peak is not None and peak > float(max_true_peak_db):
            issues.append({
                "severity": "error",
                "code": "audio_clipping",
                "message": f"Lyd-klipning detekteret (True Peak {peak:.2f} dBFS > {max_true_peak_db:.2f} dBFS).",
            })
            fixes.append("Påfør limiter eller sænk lydniveauet så True Peak holder sig under -1.0 dBFS.")

    visual = _inspect_sample_frames(mp4_p, ffmpeg_bin, probe["duration_sec"], sample_count=sample_frames)
    for crop in visual["face_edge_crops"]:
        issues.append({
            "severity": "warning",
            "code": "face_cropped_edge",
            "at_sec": crop["at_sec"],
            "message": f"Muligt afskåret ansigt ved {crop['edge']}-kant omkring {crop['at_sec']:.2f}s.",
        })
    if visual["face_edge_crops"]:
        fixes.append("Justér vertikal framing/panorering så ansigter holdes fri af top/bund-kant.")

    scene_issues: list[dict[str, Any]] = []
    if root and (scene_id or film_id):
        scene_issues = _collect_scene_qa_issues(Path(root), scene_id=scene_id, film_id=film_id)
        issues.extend(scene_issues)
        if scene_issues:
            fixes.append("Ret safe-zone / tekst-placering rapporteret af `validate_scene_qa`.")

    error_count = sum(1 for i in issues if i.get("severity") == "error")
    warn_count = sum(1 for i in issues if i.get("severity") == "warning")

    return {
        "ok": True,
        "passed": error_count == 0,
        "source": "deterministic_render_qa",
        "mp4_path": str(mp4_p),
        "summary": {
            "errors": error_count,
            "warnings": warn_count,
            "total_issues": len(issues),
        },
        "metrics": {
            "probe": probe,
            "black_intervals": blacks,
            "total_black_sec": total_black,
            "freeze_intervals": freezes,
            "audio": audio_metrics,
            "visual_samples": visual,
            "scene_qa_issues_count": len(scene_issues),
        },
        "issues": issues,
        "recommended_fixes": list(dict.fromkeys(fixes)),
    }
