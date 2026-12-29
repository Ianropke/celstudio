"""CelStudio v11.1 Headless Blender 5.3 Bridge (8 GB Apple Silicon M1 RAM-safe).

Executes Blender 5.3+ strictly headless (`blender -b --factory-startup -P <script> --python-exit-code 1`)
inside short-lived, isolated subprocesses under `heavy_compute_guard`, automatically chunking renders
over 60 frames into sequential `-s/-e` batches with per-batch Peak RSS telemetry and guaranteed cleanup.

Never runs Blender concurrently with BiRefNet-V2, LaMa ONNX, stable-ts[mlx], or Chrome CDP.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image

from engine.direction import normalize_render_profile
from engine.hero_transform import validate_transparent_rgba
from engine.preview import _has_videotoolbox
from engine.studio_fabric import atomic_write_json, evict_lru_dir_cache, heavy_compute_guard

BLENDER_CACHE_VERSION = "blender_bridge/1.0"
DEFAULT_BLENDER_CACHE_MAX_BYTES = 512 * 1024 * 1024
MAX_FRAMES_PER_BATCH = 60
MIN_BLENDER_VERSION = (5, 3)

SUPPORTED_TEMPLATES = {
    "cel_3d_typography": "cel_3d_typography.py",
    "style_atome_stage": "style_atome_stage.py",
    "splat_camera_pass": "splat_camera_pass.py",
    "pbr_vfx_scene": "pbr_vfx_scene.py",
    "photo_montage_3d": "photo_montage_3d.py",
    "hero_3d_typography_lit": "hero_3d_typography_lit.py",
    "audio_reactive_sculpture": "audio_reactive_sculpture.py",
    "transition_3d_prism": "transition_3d_prism.py",
    "glass_refraction_card": "glass_refraction_card.py",
    "floating_emblem_badge": "floating_emblem_badge.py",
}


def find_blender_binary(explicit: str | Path | None = None) -> str | None:
    """Locate local Blender 5.3+ executable (explicit -> BLENDER_BIN -> PATH -> /Applications/Blender.app)."""
    cands: list[str] = []
    if explicit:
        cands.append(str(explicit))
    env_b = os.environ.get("BLENDER_BIN", "").strip()
    if env_b:
        cands.append(env_b)
    which_b = shutil.which("blender")
    if which_b:
        cands.append(which_b)
    cands.append("/Applications/Blender.app/Contents/MacOS/Blender")
    for c in cands:
        p = Path(c).expanduser()
        if p.is_file() and os.access(str(p), os.X_OK):
            return str(p.resolve())
    return None


def get_blender_info(blender_bin: str | Path | None = None) -> dict[str, Any]:
    """Query Blender version and verify >= 5.3."""
    bpath = find_blender_binary(blender_bin)
    if not bpath:
        raise FileNotFoundError(
            "Blender 5.3+ blev ikke fundet lokalt (tjekkede BLENDER_BIN, PATH og /Applications/Blender.app/Contents/MacOS/Blender)."
        )
    proc = subprocess.run([bpath, "--version"], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(f"Blender --version fejlede (rc={proc.returncode}): {proc.stderr[:300]}")
    out = proc.stdout or ""
    m = re.search(r"Blender\s+(\d+)\.(\d+)(?:\.(\d+))?", out)
    if not m:
        raise RuntimeError(f"Kunne ikke parse Blender-version fra output: {out[:160]}")
    maj, min_v, pat = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if (maj, min_v) < MIN_BLENDER_VERSION:
        raise RuntimeError(
            f"Blender {maj}.{min_v}.{pat} er for gammel — CelStudio v11.1 kræver Blender >= {MIN_BLENDER_VERSION[0]}.{MIN_BLENDER_VERSION[1]}."
        )
    return {
        "ok": True,
        "binary": bpath,
        "version": f"{maj}.{min_v}.{pat}",
        "versionTuple": [maj, min_v, pat],
    }


def _get_swap_used_mb() -> float | None:
    try:
        out = subprocess.check_output(["sysctl", "vm.swapusage"], text=True, timeout=5)
        m = re.search(r"used\s*=\s*([\d.]+)M", out)
        return float(m.group(1)) if m else None
    except Exception:
        return None


def _tree_rss_mb(root_pid: int) -> float:
    try:
        out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss="], text=True, timeout=5)
    except Exception:
        return 0.0
    children: dict[int, list[int]] = {}
    rss_map: dict[int, float] = {}
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) < 3:
            continue
        try:
            pid, ppid, kb = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        rss_map[pid] = kb / 1024.0
        children.setdefault(ppid, []).append(pid)
    seen: set[int] = set()
    q = [root_pid]
    tot = 0.0
    while q:
        cur = q.pop()
        if cur in seen:
            continue
        seen.add(cur)
        tot += rss_map.get(cur, 0.0)
        q.extend(children.get(cur, []))
    return round(tot, 1)


def resolve_template_script(template: str | Path) -> Path:
    t_str = str(template or "").strip()
    base_dir = Path(__file__).resolve().parent.parent / "scripts" / "blender_templates"
    if t_str in SUPPORTED_TEMPLATES:
        p = base_dir / SUPPORTED_TEMPLATES[t_str]
        if p.is_file():
            return p
    p2 = Path(t_str).expanduser()
    if p2.is_file():
        return p2.resolve()
    raise FileNotFoundError(f"Ukendt Blender-template: '{template}' (understøtter {sorted(SUPPORTED_TEMPLATES)}).")


def compute_blender_cache_key(
    template_path: Path,
    params: dict[str, Any],
    *,
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    transparent_rgba: bool,
    blender_version: str,
    beat_slice: dict[str, Any] | None = None,
    lyrics_slice: dict[str, Any] | None = None,
    render_profile: str = "master",
    render_engine: str = "BLENDER_EEVEE",
    output_format: str = "PNG",
    frame_list: list[int] | None = None,
) -> str:
    h = hashlib.sha256()
    h.update(BLENDER_CACHE_VERSION.encode("utf-8"))
    h.update(b"\x00")
    h.update(blender_version.encode("utf-8"))
    h.update(b"\x00")
    h.update(template_path.read_bytes())
    payload: dict[str, Any] = {
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "totalFrames": int(total_frames),
        "transparentRgba": bool(transparent_rgba),
        "renderProfile": normalize_render_profile(render_profile),
        "renderEngine": str(render_engine),
        "params": params,
        "beatSlice": beat_slice,
        "lyricsSlice": lyrics_slice,
    }
    if str(output_format).upper() != "PNG":
        payload["outputFormat"] = str(output_format).upper()
    if frame_list is not None:
        payload["frameList"] = [int(f) for f in frame_list]
    h.update(b"\x00")
    h.update(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return h.hexdigest()[:24]


def _extract_beat_slice(beat_map: dict[str, Any] | None, start_sec: float, duration_sec: float) -> dict[str, Any] | None:
    if not isinstance(beat_map, dict):
        return None
    s0 = max(0.0, float(start_sec))
    s1 = s0 + max(0.05, float(duration_sec))

    def _filt(key: str) -> list[float]:
        return [round(float(t) - s0, 4) for t in (beat_map.get(key) or []) if s0 - 0.02 <= float(t) <= s1 + 0.02]

    return {
        "bpm": beat_map.get("bpm", 120.0),
        "beats_sec": _filt("beats_sec"),
        "downbeats_sec": _filt("downbeats_sec"),
        "kick_hits_sec": _filt("kick_hits_sec"),
        "snare_hits_sec": _filt("snare_hits_sec"),
    }


def _extract_lyrics_slice(lyrics_map: dict[str, Any] | None, start_sec: float, duration_sec: float) -> dict[str, Any] | None:
    if not isinstance(lyrics_map, dict):
        return None
    s0 = max(0.0, float(start_sec))
    s1 = s0 + max(0.05, float(duration_sec))
    lines_out: list[dict[str, Any]] = []
    for ln in lyrics_map.get("lines") or []:
        ls, le = float(ln.get("start_sec", 0.0)), float(ln.get("end_sec", 0.0))
        if le < s0 - 0.05 or ls > s1 + 0.05:
            continue
        words_out = []
        for w in ln.get("words") or []:
            ws, we = float(w.get("start_sec", 0.0)), float(w.get("end_sec", 0.0))
            if we < s0 - 0.05 or ws > s1 + 0.05:
                continue
            words_out.append({
                "word": str(w.get("word") or ""),
                "start_sec": round(ws - s0, 4),
                "end_sec": round(we - s0, 4),
            })
        lines_out.append({
            "id": str(ln.get("id") or ""),
            "text": str(ln.get("text") or ""),
            "start_sec": round(ls - s0, 4),
            "end_sec": round(le - s0, 4),
            "words": words_out,
        })
    return {"lines": lines_out}


def _run_blender_batch(
    blender_bin: str,
    script_path: Path,
    job_payload: dict[str, Any],
    frame_start: int,
    frame_end: int,
    timeout_sec: int = 240,
) -> dict[str, Any]:
    """Run one isolated headless Blender 5.3 batch (`-s frame_start -e frame_end`) with RSS monitoring & teardown."""
    t0 = time.perf_counter()
    peak_rss = [0.0]
    stop_ev = threading.Event()
    pgid: int | None = None

    with tempfile.TemporaryDirectory(prefix="cel_blender_job_") as td:
        job_p = Path(td) / "job.json"
        batch_job = dict(job_payload, frame_start=int(frame_start), frame_end=int(frame_end))
        job_p.write_text(json.dumps(batch_job, indent=2, ensure_ascii=False), encoding="utf-8")

        cmd = [
            blender_bin,
            "-b",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "-P",
            str(script_path),
            "--",
            str(job_p),
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            pgid = os.getpgid(proc.pid)
        except Exception:
            pgid = proc.pid

        def _poll():
            while not stop_ev.is_set():
                r = _tree_rss_mb(proc.pid)
                if r > peak_rss[0]:
                    peak_rss[0] = r
                time.sleep(0.25)

        mon = threading.Thread(target=_poll, daemon=True)
        mon.start()
        try:
            stdout, stderr = proc.communicate(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            try:
                if pgid is not None:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass
            proc.wait(timeout=5)
            raise TimeoutError(f"Blender batch {frame_start}-{frame_end} overskred timeout ({timeout_sec}s).")
        finally:
            stop_ev.set()
            mon.join(timeout=2.0)
            if proc.poll() is None:
                try:
                    if pgid is not None:
                        os.killpg(pgid, signal.SIGKILL)
                    else:
                        proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass

        if proc.returncode != 0:
            tail_err = (stderr or stdout or "")[-900:]
            raise RuntimeError(
                f"Blender 5.3 batch {frame_start}-{frame_end} fejlede (exit={proc.returncode}): {tail_err}"
            )

    return {
        "frameStart": int(frame_start),
        "frameEnd": int(frame_end),
        "frameCount": int(frame_end - frame_start + 1),
        "wallSec": round(time.perf_counter() - t0, 3),
        "peakRssMb": peak_rss[0],
        "pid": proc.pid,
    }


def _encode_sequence_ffmpeg(
    frames_dir: Path,
    out_path: Path,
    fps: int,
    *,
    transparent_rgba: bool = False,
    render_profile: str = "master",
) -> Path:
    pattern = str(frames_dir / "frame_%04d.png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if transparent_rgba:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(fps),
            "-start_number", "1",
            "-i", pattern,
            "-an",
            "-c:v", "prores_ks",
            "-profile:v", "4444",
            "-pix_fmt", "yuva444p10le",
            str(out_path),
        ]
    elif normalize_render_profile(render_profile) == "proxy":
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(fps),
            "-start_number", "1",
            "-i", pattern,
            "-an",
            "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "28",
            "-colorspace", "bt709",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-color_range", "tv",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_path),
        ]
    else:
        enc_args = (
            ["-c:v", "h264_videotoolbox", "-b:v", "12M", "-maxrate", "18M", "-allow_sw", "1"]
            if _has_videotoolbox()
            else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
        )
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(fps),
            "-start_number", "1",
            "-i", pattern,
            "-an",
            "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            *enc_args,
            "-colorspace", "bt709",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-color_range", "tv",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_path),
        ]
    subprocess.run(cmd, check=True, timeout=180)
    return out_path


def render_blender_clip(
    template: str | Path,
    *,
    params: dict[str, Any] | None = None,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    duration_sec: float = 2.0,
    transparent_rgba: bool | None = None,
    beat_map: dict[str, Any] | None = None,
    beat_map_path: str | Path | None = None,
    lyrics_map: dict[str, Any] | None = None,
    lyrics_map_path: str | Path | None = None,
    start_sec: float = 0.0,
    root: str | Path | None = None,
    cache_dir: str | Path | None = None,
    out_path: str | Path | None = None,
    encode_video: bool = True,
    keep_rgba_frames: bool | None = None,
    max_batch_frames: int = MAX_FRAMES_PER_BATCH,
    blender_bin: str | Path | None = None,
    max_cache_bytes: int = DEFAULT_BLENDER_CACHE_MAX_BYTES,
    render_profile: str = "master",
    render_engine: str | None = None,
    output_format: str = "PNG",
    frame_list: list[int] | None = None,
    cycles_device: str = "METAL",
    batch_timeout_sec: int | None = None,
) -> dict[str, Any]:
    """Render a deterministic 3D clip, RGBA sequence, or multi-pass Cycles Metal EXR set via headless Blender 5.3."""
    eff_profile = normalize_render_profile(render_profile)
    if render_engine is not None and str(render_engine).strip():
        eff_engine = str(render_engine).strip().upper()
    else:
        eff_engine = "BLENDER_WORKBENCH" if eff_profile == "proxy" else "BLENDER_EEVEE"
    eff_fmt = str(output_format or "PNG").strip().upper()
    is_exr_multipass = eff_fmt in ("OPEN_EXR", "EXR")
    binfo = get_blender_info(blender_bin)
    script_path = resolve_template_script(template)
    tpl_name = script_path.stem
    W, H = max(64, int(width)), max(64, int(height))
    fps_i = max(1, int(round(float(fps or 30))))
    dur_s = max(1.0 / fps_i, float(duration_sec))
    total_frames = max(1, int(round(dur_s * fps_i)))
    eff_frame_list = sorted({int(f) for f in frame_list}) if frame_list is not None else None
    if eff_frame_list is not None:
        total_frames = len(eff_frame_list)
    default_batch_cap = 15 if eff_engine == "CYCLES" else MAX_FRAMES_PER_BATCH
    batch_lim = max(1, min(MAX_FRAMES_PER_BATCH, int(max_batch_frames or default_batch_cap)))
    if eff_engine == "CYCLES" and max_batch_frames == MAX_FRAMES_PER_BATCH:
        batch_lim = 15
    eff_timeout = int(batch_timeout_sec) if batch_timeout_sec else (600 if eff_engine == "CYCLES" else 240)

    eff_params = dict(params or {})

    if transparent_rgba is None:
        eff_rgba = (tpl_name in ("cel_3d_typography", "pbr_vfx_scene")) or (
            tpl_name == "style_atome_stage" and bool(eff_params.get("hide_floor", False))
        )
    else:
        eff_rgba = bool(transparent_rgba)

    eff_keep_frames = (eff_rgba or is_exr_multipass) if keep_rgba_frames is None else bool(keep_rgba_frames)
    eff_encode = False if is_exr_multipass else bool(encode_video)

    if beat_map is None and beat_map_path is not None:
        bp = Path(beat_map_path).expanduser()
        if bp.is_file():
            beat_map = json.loads(bp.read_text(encoding="utf-8"))
    if lyrics_map is None and lyrics_map_path is not None:
        lp = Path(lyrics_map_path).expanduser()
        if lp.is_file():
            lyrics_map = json.loads(lp.read_text(encoding="utf-8"))

    beat_slice = _extract_beat_slice(beat_map, start_sec, dur_s)
    lyrics_slice = _extract_lyrics_slice(lyrics_map, start_sec, dur_s)

    cache_key = compute_blender_cache_key(
        script_path,
        eff_params,
        width=W,
        height=H,
        fps=fps_i,
        total_frames=total_frames,
        transparent_rgba=eff_rgba,
        blender_version=binfo["version"],
        beat_slice=beat_slice,
        lyrics_slice=lyrics_slice,
        render_profile=eff_profile,
        render_engine=eff_engine,
        output_format=eff_fmt,
        frame_list=eff_frame_list,
    )

    if cache_dir is not None:
        c_root = Path(cache_dir).expanduser().resolve()
    elif root is not None:
        c_root = Path(root).expanduser().resolve() / ".blender_cache"
    else:
        c_root = Path(tempfile.gettempdir()) / "celstudio_blender_cache"

    entry_dir = c_root / cache_key
    meta_path = entry_dir / "meta.json"
    default_vid = entry_dir / ("output_rgba.mov" if eff_rgba else "output_bt709.mp4")
    frames_dir = entry_dir / "frames"
    passes_dir = entry_dir / "passes"

    if meta_path.is_file():
        try:
            cached = json.loads(meta_path.read_text(encoding="utf-8"))
            if is_exr_multipass:
                chk_f = eff_frame_list[0] if eff_frame_list else 1
                fr_ok = (passes_dir / "beauty" / f"frame_{chk_f:04d}.exr").is_file()
                vid_ok = True
            else:
                vid_ok = (not eff_encode) or (cached.get("videoPath") and Path(cached["videoPath"]).is_file())
                fr_ok = (not eff_keep_frames) or (frames_dir.is_dir() and (frames_dir / "frame_0001.png").is_file())
            if cached.get("cacheKey") == cache_key and cached.get("ok") and vid_ok and fr_ok:
                os.utime(entry_dir, None)
                cached["cacheHit"] = True
                if out_path is not None and cached.get("videoPath"):
                    dst = Path(out_path).expanduser().resolve()
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(cached["videoPath"], dst)
                    cached["videoPath"] = str(dst)
                return cached
        except Exception:
            pass

    entry_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    if is_exr_multipass:
        passes_dir.mkdir(parents=True, exist_ok=True)
    swap_before = _get_swap_used_mb()
    t_total0 = time.perf_counter()

    job_payload: dict[str, Any] = {
        "template": tpl_name,
        "render_profile": eff_profile,
        "render_engine": eff_engine,
        "cycles_device": str(cycles_device or "METAL").upper(),
        "output_format": eff_fmt,
        "width": W,
        "height": H,
        "fps": fps_i,
        "total_frames": total_frames,
        "duration_sec": round(dur_s, 4),
        "transparent_rgba": eff_rgba,
        "output_dir": str(frames_dir),
        "passes_dir": str(passes_dir),
        "fonts_dir": str(Path.home() / "StudioLibrary" / "fonts"),
        "params": eff_params,
        "beat_map": beat_slice,
        "lyrics_map": lyrics_slice,
    }

    batches: list[dict[str, Any]] = []
    with heavy_compute_guard(f"blender_53:{tpl_name}"):
        if eff_frame_list is not None:
            for s_idx in range(0, len(eff_frame_list), batch_lim):
                chunk = eff_frame_list[s_idx : s_idx + batch_lim]
                sub_payload = dict(job_payload, frame_list=chunk)
                b_res = _run_blender_batch(
                    binfo["binary"], script_path, sub_payload, chunk[0], chunk[-1], timeout_sec=eff_timeout
                )
                b_res["frameCount"] = len(chunk)
                batches.append(b_res)
        else:
            f_cur = 1
            while f_cur <= total_frames:
                f_end = min(total_frames, f_cur + batch_lim - 1)
                b_res = _run_blender_batch(
                    binfo["binary"], script_path, job_payload, f_cur, f_end, timeout_sec=eff_timeout
                )
                batches.append(b_res)
                f_cur = f_end + 1

    # Verify outputs
    rgba_val: dict[str, Any] | None = None
    first_png = frames_dir / "frame_0001.png"
    if is_exr_multipass:
        chk_first = eff_frame_list[0] if eff_frame_list else 1
        chk_last = eff_frame_list[-1] if eff_frame_list else total_frames
        first_exr = passes_dir / "beauty" / f"frame_{chk_first:04d}.exr"
        last_exr = passes_dir / "beauty" / f"frame_{chk_last:04d}.exr"
        if not first_exr.is_file() or not last_exr.is_file():
            raise RuntimeError(
                f"Blender Cycles producerede ikke forventede EXR-passes ({first_exr}..{last_exr})."
            )
    else:
        last_png = frames_dir / f"frame_{total_frames:04d}.png"
        if not first_png.is_file() or not last_png.is_file():
            raise RuntimeError(f"Blender producerede ikke forventede PNG-frames ({first_png.name}..{last_png.name}).")
        if eff_rgba:
            check_indices = sorted({1, max(1, total_frames // 2), total_frames})
            for ci in check_indices:
                with Image.open(frames_dir / f"frame_{ci:04d}.png") as im:
                    rv = validate_transparent_rgba(im)
                    if not rv["valid"]:
                        raise RuntimeError(f"Blender RGBA-validering fejlede på frame {ci}: {rv}")
                    if ci == 1:
                        rgba_val = rv

    video_path: str | None = None
    if eff_encode:
        _encode_sequence_ffmpeg(frames_dir, default_vid, fps_i, transparent_rgba=eff_rgba, render_profile=eff_profile)
        video_path = str(default_vid)
        if out_path is not None:
            dst = Path(out_path).expanduser().resolve()
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(default_vid, dst)
            video_path = str(dst)

    # Clean temporary PNG sequences when not needed for direct RGBA compositing
    if not eff_keep_frames and not is_exr_multipass and frames_dir.is_dir():
        shutil.rmtree(frames_dir, ignore_errors=True)

    swap_after = _get_swap_used_mb()
    peak_rss_max = max((b["peakRssMb"] for b in batches), default=0.0)
    total_wall = round(time.perf_counter() - t_total0, 3)

    meta: dict[str, Any] = {
        "ok": True,
        "cacheVersion": BLENDER_CACHE_VERSION,
        "cacheKey": cache_key,
        "cacheHit": False,
        "template": tpl_name,
        "blenderVersion": binfo["version"],
        "blenderBinary": binfo["binary"],
        "renderProfile": eff_profile,
        "engine": eff_engine,
        "outputFormat": eff_fmt,
        "width": W,
        "height": H,
        "fps": fps_i,
        "totalFrames": total_frames,
        "durationSec": round(dur_s, 4),
        "transparentRgba": eff_rgba,
        "rgbaValidation": rgba_val,
        "videoPath": video_path,
        "framesDir": str(frames_dir) if (eff_keep_frames and not is_exr_multipass) else None,
        "passesDir": str(passes_dir) if is_exr_multipass else None,
        "firstFramePath": str(first_png) if (eff_keep_frames and not is_exr_multipass and first_png.is_file()) else None,
        "batchCount": len(batches),
        "maxBatchFrames": batch_lim,
        "batches": batches,
        "peakRssMb": peak_rss_max,
        "wallSec": total_wall,
        "secPerVideoSec": round(total_wall / max(0.05, dur_s), 2),
        "swapBeforeMb": swap_before,
        "swapAfterMb": swap_after,
        "swapDeltaMb": round((swap_after - swap_before), 1) if (swap_before is not None and swap_after is not None) else None,
    }
    atomic_write_json(meta_path, meta)
    if max_cache_bytes > 0:
        evict_lru_dir_cache(c_root, max_cache_bytes)
    return meta
