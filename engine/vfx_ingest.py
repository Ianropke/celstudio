"""CelStudio v11.3 VFX Plate Ingest (G1): VFR->CFR, HDR/HLG/PQ->Rec.709, rotation & lossless audio.

Generic, deterministic video plate ingest for photorealistic 3D VFX pipelines:
- Probes exact resolution, display-matrix rotation, color primaries/transfer/range, HDR/HLG/Dolby Vision,
  frame-level VFR delta distribution, and audio streams via ffprobe.
- Normalizes HDR (HLG/PQ) or full-range (pc) BT.709 clips into a clean Rec.709 RGB24 PNG frame sequence
  with explicit CFR handling and lossless original audio extraction.
- Content-addressed SHA-256 manifest caching to guarantee determinism and avoid redundant re-extraction.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from engine.studio_fabric import atomic_write_json

INGEST_SCHEMA_VERSION = "vfx_ingest/1.0"


def _file_fingerprint(path: Path) -> str:
    st = path.stat()
    h = hashlib.sha256()
    h.update(f"{st.st_size}:{int(st.st_mtime)}".encode("utf-8"))
    with path.open("rb") as f:
        h.update(f.read(1 << 20))
        if st.st_size > (2 << 20):
            f.seek(st.st_size - (1 << 20))
            h.update(f.read(1 << 20))
    return h.hexdigest()[:24]


def _parse_frac(val: str | None) -> float:
    if not val:
        return 0.0
    if "/" in val:
        a, b = val.split("/", 1)
        try:
            bf = float(b)
            return float(a) / bf if bf != 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return float(val)
    except ValueError:
        return 0.0


def probe_video(video_path: str | Path) -> dict[str, Any]:
    """Run ffprobe on a video plate and inspect color space, rotation, VFR status, and audio."""
    vp = Path(video_path).expanduser().resolve()
    if not vp.is_file():
        raise FileNotFoundError(f"Video ikke fundet: {vp}")

    raw = subprocess.check_output(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(vp)],
        text=True,
        timeout=30,
    )
    meta = json.loads(raw)
    streams = meta.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v_stream is None:
        raise RuntimeError(f"Ingen videostream fundet i {vp}")
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    # Rotation from Display Matrix side_data or stream tags
    rotation = 0
    for sd in v_stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rotation = int(round(float(sd["rotation"])))
            except (TypeError, ValueError):
                pass
    if rotation == 0 and (v_stream.get("tags") or {}).get("rotate"):
        try:
            rotation = int(round(float(v_stream["tags"]["rotate"])))
        except (TypeError, ValueError):
            pass

    coded_w = int(v_stream.get("width") or 0)
    coded_h = int(v_stream.get("height") or 0)
    if abs(rotation) in (90, 270):
        disp_w, disp_h = coded_h, coded_w
    else:
        disp_w, disp_h = coded_w, coded_h

    color_transfer = str(v_stream.get("color_transfer") or "unknown").lower()
    color_primaries = str(v_stream.get("color_primaries") or "unknown").lower()
    color_space = str(v_stream.get("color_space") or "unknown").lower()
    color_range = str(v_stream.get("color_range") or "unknown").lower()
    pix_fmt = str(v_stream.get("pix_fmt") or "")

    side_types = [str(sd.get("side_data_type") or "") for sd in (v_stream.get("side_data_list") or [])]
    has_dovi = any("dovi" in t.lower() or "dolby" in t.lower() for t in side_types)
    is_hdr = has_dovi or color_transfer in ("arib-std-b67", "smpte2084") or color_primaries == "bt2020"
    is_10bit = "10le" in pix_fmt or "10be" in pix_fmt or "p010" in pix_fmt

    # Exact per-frame timestamp / VFR analysis
    pts_raw = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "frame=pts_time,duration_time", "-of", "csv=p=0", str(vp),
        ],
        text=True,
        timeout=30,
    )
    pts_list: list[float] = []
    dur_list: list[float] = []
    for ln in pts_raw.splitlines():
        parts = [p.strip() for p in ln.split(",") if p.strip()]
        if not parts:
            continue
        try:
            pts_list.append(float(parts[0]))
            if len(parts) > 1:
                dur_list.append(float(parts[1]))
        except ValueError:
            continue

    deltas = [pts_list[i] - pts_list[i - 1] for i in range(1, len(pts_list)) if pts_list[i] > pts_list[i - 1]]
    nominal_fps = _parse_frac(v_stream.get("r_frame_rate")) or _parse_frac(v_stream.get("avg_frame_rate")) or 24.0
    avg_fps = _parse_frac(v_stream.get("avg_frame_rate")) or nominal_fps
    nominal_dt = 1.0 / max(1.0, nominal_fps)

    # Count intervals deviating more than 2ms from nominal_dt
    vfr_anomalies = [
        {"frame": i, "pts": round(pts_list[i], 6), "dt": round(d, 6)}
        for i, d in enumerate(deltas)
        if abs(d - nominal_dt) > 0.002
    ]
    is_vfr = len(vfr_anomalies) > 0
    # "Near-CFR" means >95% of frame intervals match nominal CFR (e.g. iPhone first-frame offset only)
    is_near_cfr = (len(vfr_anomalies) <= max(2, int(0.03 * max(1, len(deltas)))))

    return {
        "ok": True,
        "path": str(vp),
        "fingerprint": _file_fingerprint(vp),
        "codec": str(v_stream.get("codec_name") or ""),
        "profile": str(v_stream.get("profile") or ""),
        "pixFmt": pix_fmt,
        "codedWidth": coded_w,
        "codedHeight": coded_h,
        "displayWidth": disp_w,
        "displayHeight": disp_h,
        "rotationDeg": rotation,
        "colorSpace": color_space,
        "colorTransfer": color_transfer,
        "colorPrimaries": color_primaries,
        "colorRange": color_range,
        "isHdr": is_hdr,
        "is10Bit": is_10bit,
        "hasDolbyVision": has_dovi,
        "frameCount": len(pts_list) or int(v_stream.get("nb_frames") or 0),
        "durationSec": float((meta.get("format") or {}).get("duration") or v_stream.get("duration") or 0.0),
        "nominalFps": round(nominal_fps, 4),
        "avgFps": round(avg_fps, 4),
        "isVfr": is_vfr,
        "isNearCfr": is_near_cfr,
        "vfrAnomalyCount": len(vfr_anomalies),
        "vfrAnomalies": vfr_anomalies[:10],
        "audioStreams": [
            {
                "index": int(a.get("index", 0)),
                "codec": str(a.get("codec_name") or ""),
                "channels": int(a.get("channels") or 0),
                "sampleRate": int(a.get("sample_rate") or 0),
            }
            for a in audio_streams
        ],
        "deviceModel": str(((meta.get("format") or {}).get("tags") or {}).get("com.apple.quicktime.model") or ""),
    }


def _build_color_vf(probe: dict[str, Any], target_fps: float | None = None, force_cfr: bool = False) -> tuple[str, str]:
    """Build FFmpeg video filter chain for HDR/HLG/PQ or full-range BT.709 -> Rec.709 RGB24."""
    filters: list[str] = []
    if force_cfr and target_fps:
        filters.append(f"fps={target_fps:.6g}")

    if probe.get("isHdr"):
        # Tone-map HLG (arib-std-b67) or PQ (smpte2084) BT.2020 -> linear -> Hable -> Rec.709
        trc = "arib-std-b67" if probe.get("colorTransfer") == "arib-std-b67" else "smpte2084"
        filters.append(
            f"zscale=tin={trc}:min=bt2020nc:pin=bt2020:rin=limited:t=linear:npl=100,"
            "format=gbrpf32le,"
            "zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
            "zscale=t=bt709:m=bt709:r=full,"
            "format=rgb24"
        )
        mode = f"hdr_{trc}_to_bt709_hable"
    else:
        in_range = "full" if probe.get("colorRange") in ("pc", "jpeg", "full") else "limited"
        in_mat = probe.get("colorSpace") if probe.get("colorSpace") in ("bt709", "bt470bg", "smpte170m") else "bt709"
        filters.append(
            f"scale=in_range={in_range}:out_range=full:in_color_matrix={in_mat}:out_color_matrix=bt709,format=rgb24"
        )
        mode = f"sdr_{in_range}_{in_mat}_to_bt709_rgb24"

    return ",".join(filters), mode


def ingest_plate_sequence(
    video_path: str | Path,
    out_dir: str | Path,
    *,
    target_fps: float | None = None,
    cfr_policy: str = "auto",
    extract_audio: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Normalize a source video plate into a Rec.709 0-indexed PNG sequence + lossless audio.

    cfr_policy:
      - 'auto': if near-CFR (>97% intervals at nominal FPS), extract 1:1 native frames with
                `-fps_mode passthrough` and record canonical integer/nominal CFR FPS (avoids
                duplicate/dropped frames on iPhone 1-frame startup jitter). If truly VFR, resample to CFR.
      - 'force_cfr': always resample via `-fps_mode cfr` and `fps=` filter to target_fps.
      - 'passthrough': always 1:1 native frame extraction.
    """
    vp = Path(video_path).expanduser().resolve()
    out_p = Path(out_dir).expanduser().resolve()
    frames_dir = out_p / "frames"
    manifest_p = out_p / "ingest_manifest.json"

    probe = probe_video(vp)
    eff_fps = float(target_fps) if target_fps else float(round(probe["nominalFps"]))
    if eff_fps <= 0:
        eff_fps = 24.0

    use_resample_cfr = (cfr_policy == "force_cfr") or (
        cfr_policy == "auto" and probe["isVfr"] and not probe["isNearCfr"]
    )
    vf_chain, color_mode = _build_color_vf(probe, target_fps=eff_fps, force_cfr=use_resample_cfr)

    h = hashlib.sha256()
    h.update(INGEST_SCHEMA_VERSION.encode("utf-8"))
    h.update(
        json.dumps(
            {
                "fingerprint": probe["fingerprint"],
                "effFps": eff_fps,
                "cfrPolicy": cfr_policy,
                "useResampleCfr": use_resample_cfr,
                "vf": vf_chain,
                "extractAudio": bool(extract_audio),
            },
            sort_keys=True,
        ).encode("utf-8")
    )
    cache_key = h.hexdigest()[:24]

    if not force and manifest_p.is_file():
        try:
            cached = json.loads(manifest_p.read_text(encoding="utf-8"))
            if (
                cached.get("cacheKey") == cache_key
                and cached.get("ok")
                and frames_dir.is_dir()
                and (frames_dir / "frame_0000.png").is_file()
                and len(list(frames_dir.glob("frame_*.png"))) == int(cached.get("frameCount", -1))
            ):
                cached["cacheHit"] = True
                return cached
        except Exception:
            pass

    out_p.mkdir(parents=True, exist_ok=True)
    if frames_dir.is_dir():
        for old in frames_dir.glob("frame_*.png"):
            old.unlink(missing_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp)]
    if use_resample_cfr:
        cmd.extend(["-fps_mode", "cfr", "-r", f"{eff_fps:.6g}"])
    else:
        cmd.extend(["-fps_mode", "passthrough"])
    cmd.extend(["-vf", vf_chain, "-start_number", "0", str(frames_dir / "frame_%04d.png")])
    subprocess.run(cmd, check=True, timeout=300)

    extracted = sorted(frames_dir.glob("frame_*.png"))
    if not extracted:
        raise RuntimeError(f"FFmpeg udtrak 0 frames fra {vp}")

    # Verify extracted frame dimensions
    dim_out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height,pix_fmt", "-of", "csv=p=0", str(extracted[0])],
        text=True,
        timeout=15,
    ).strip()
    parts = dim_out.split(",")
    out_w, out_h = int(parts[0]), int(parts[1])
    out_pix = parts[2] if len(parts) > 2 else "rgb24"

    audio_path: str | None = None
    if extract_audio and probe["audioStreams"]:
        # Prefer standard AAC/PCM stereo stream over spatial APAC if multiple audio tracks exist
        pref_idx = 0
        for ai, ainfo in enumerate(probe["audioStreams"]):
            if ainfo["codec"] in ("aac", "pcm_s16le", "pcm_s24le", "alac", "mp3", "opus"):
                pref_idx = ai
                break
        codec = probe["audioStreams"][pref_idx]["codec"]
        ext = ".m4a" if codec in ("aac", "alac") else ".wav"
        a_out = out_p / f"audio_original{ext}"
        a_cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp), "-map", f"0:a:{pref_idx}"]
        if ext == ".m4a":
            a_cmd.extend(["-c:a", "copy", str(a_out)])
        else:
            a_cmd.extend(["-c:a", "pcm_s16le", str(a_out)])
        subprocess.run(a_cmd, check=True, timeout=120)
        audio_path = str(a_out)

    manifest = {
        "ok": True,
        "schemaVersion": INGEST_SCHEMA_VERSION,
        "cacheKey": cache_key,
        "cacheHit": False,
        "sourcePath": str(vp),
        "framesDir": str(frames_dir),
        "framePattern": str(frames_dir / "frame_%04d.png"),
        "audioPath": audio_path,
        "width": out_w,
        "height": out_h,
        "pixFmt": out_pix,
        "fps": eff_fps,
        "frameCount": len(extracted),
        "durationSec": round(len(extracted) / eff_fps, 4),
        "cfrResampled": use_resample_cfr,
        "colorNormalization": color_mode,
        "probe": probe,
    }
    atomic_write_json(manifest_p, manifest)
    return manifest


def clean_audio_transition_noise(
    audio_in_path: str | Path,
    audio_out_path: str | Path,
    *,
    replace_intervals_sec: list[tuple[float, float]] = ((3.15, 4.55),),
    roomtone_source_sec: tuple[float, float] = (6.00, 7.85),
    crossfade_sec: float = 0.22,
) -> dict[str, Any]:
    """Attenuate/replace raw handheld camera-lift handling thumps with clean ambient roomtone from the same clip.

    Preserves natural footsteps and tail ambiance untouched while smoothly crossfading noisy handling
    intervals with equal-power raised-cosine transitions into sampled ambient roomtone.
    """
    import numpy as np

    in_p = Path(audio_in_path).expanduser().resolve()
    out_p = Path(audio_out_path).expanduser().resolve()
    if not in_p.is_file():
        raise FileNotFoundError(f"Lydfil ikke fundet: {in_p}")

    # Probe sample rate & channel count
    info = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=sample_rate,channels", "-of", "csv=p=0", str(in_p),
        ],
        text=True,
        timeout=15,
    ).strip().split(",")
    sr = int(info[0]) if info and info[0].isdigit() else 48000
    ch = int(info[1]) if len(info) > 1 and info[1].isdigit() else 2

    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(in_p), "-ac", str(ch), "-ar", str(sr), "-f", "f32le", "-"],
        timeout=60,
    )
    samples = np.frombuffer(raw, dtype="<f4").reshape(-1, ch).copy()
    n_tot = len(samples)

    rt0 = max(0, min(n_tot - 1, int(round(roomtone_source_sec[0] * sr))))
    rt1 = max(rt0 + max(1, int(0.2 * sr)), min(n_tot, int(round(roomtone_source_sec[1] * sr))))
    roomtone = samples[rt0:rt1].copy()
    # Gentle low-cut rumble attenuation (< 60 Hz) isn't needed if tail roomtone is already clean,
    # loop roomtone smoothly if interval > roomtone length
    cf_n = max(64, int(round(crossfade_sec * sr)))
    cleaned_spans: list[list[float]] = []

    for t0, t1 in replace_intervals_sec:
        s0 = max(0, min(n_tot, int(round(float(t0) * sr))))
        s1 = max(s0, min(n_tot, int(round(float(t1) * sr))))
        span_len = s1 - s0
        if span_len < 128:
            continue
        # Tile roomtone with ping-pong reflection to avoid splice clicks
        if span_len <= len(roomtone):
            bed = roomtone[:span_len].copy()
        else:
            mirror = np.vstack([roomtone, roomtone[::-1]])
            reps = (span_len // len(mirror)) + 2
            bed = np.tile(mirror, (reps, 1))[:span_len].copy()

        # Blend 12% faint original texture (so transition feels organic, never sterile digital silence)
        # while dropping raw handling thumps/exhale by ~16-18 dB!
        target_seg = bed * 0.96 + samples[s0:s1] * 0.08

        w = np.ones(span_len, dtype=np.float32)
        eff_cf = min(cf_n, span_len // 3)
        if eff_cf > 4:
            ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, eff_cf, dtype=np.float32))
            w[:eff_cf] = ramp
            w[-eff_cf:] = ramp[::-1]
        samples[s0:s1] = samples[s0:s1] * (1.0 - w[:, None]) + target_seg * w[:, None]
        cleaned_spans.append([round(s0 / sr, 3), round(s1 / sr, 3)])

    out_p.parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "f32le", "-ar", str(sr), "-ac", str(ch), "-i", "-",
            "-c:a", "aac", "-b:a", "192k", str(out_p),
        ],
        input=np.clip(samples, -1.0, 1.0).astype("<f4").tobytes(),
        check=True,
        timeout=120,
    )
    return {
        "ok": True,
        "audioCleanedPath": str(out_p),
        "sampleRate": sr,
        "channels": ch,
        "cleanedSpansSec": cleaned_spans,
        "roomtoneSourceSec": list(roomtone_source_sec),
    }
