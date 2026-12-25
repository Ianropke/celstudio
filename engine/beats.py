"""Local audio beat & onset analyzer for CelStudio (zero cloud/paid dependencies).

Decodes audio/video via ffmpeg to 22050 Hz mono PCM, computes onset energy envelope
with NumPy, aligns a beat grid around target BPM (e.g. 112 BPM for ScHoolboy Q),
and flags high-energy 808 accents and 4/4 bar boundaries.
"""

import json
import math
import os
import subprocess
import threading
from pathlib import Path
import numpy as np


def _probe_duration_ms(path: str) -> int:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout:
            dur = (json.loads(proc.stdout).get("format") or {}).get("duration")
            if dur:
                return int(round(float(dur) * 1000))
    except Exception:
        pass
    return 0


def analyze_audio_beats(
    audio_path: str,
    target_bpm: float = 112.0,
    offset_ms: int = 0,
    max_duration_s: float = 65.0,
) -> dict:
    """Analyze a local audio or video clip and return beat grid, downbeats (bars), and 808 accents."""
    if not os.path.exists(audio_path):
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    sr = 22050
    cmd = ["ffmpeg", "-v", "error"]
    if offset_ms > 0:
        cmd += ["-ss", f"{offset_ms / 1000.0:.3f}"]
    cmd += [
        "-i", audio_path,
        "-t", f"{max_duration_s:.2f}",
        "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg audio decode failed: {proc.stderr.decode('utf-8', 'ignore')[-250:]}")

    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    total_ms = _probe_duration_ms(audio_path)
    if samples.size < sr // 2:
        return {
            "bpm": float(target_bpm),
            "durationMs": total_ms,
            "offsetMs": int(offset_ms),
            "beats": [],
            "bars": [],
            "accents": [],
        }

    analyzed_ms = int(round((samples.size / sr) * 1000))
    if not total_ms:
        total_ms = analyzed_ms + int(offset_ms)

    # Frame energy & positive onset flux (hop = 256 samples => ~11.6 ms resolution)
    hop = 256
    win = 512
    n_frames = max(1, (samples.size - win) // hop)
    frames = np.lib.stride_tricks.sliding_window_view(samples[: n_frames * hop + win], win)[::hop]
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-10)
    onset = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    frame_ms = (hop / sr) * 1000.0

    # Search best phase alignment & fine BPM around target_bpm (+/- 3%)
    best_score = -1.0
    best_bpm = float(target_bpm)
    best_phase_ms = 0.0
    candidate_bpms = np.linspace(target_bpm * 0.97, target_bpm * 1.03, 13)
    for bpm in candidate_bpms:
        beat_ms = 60000.0 / bpm
        for p_idx in range(24):
            phase = (p_idx / 24.0) * beat_ms
            grid_ms = np.arange(phase, analyzed_ms, beat_ms)
            idxs = np.clip(np.round(grid_ms / frame_ms).astype(int), 0, onset.size - 1)
            # Include +/- 1 frame tolerance window
            score = float(np.sum(np.maximum.reduce([
                onset[idxs],
                onset[np.maximum(0, idxs - 1)],
                onset[np.minimum(onset.size - 1, idxs + 1)],
            ])))
            if score > best_score:
                best_score = score
                best_bpm = float(bpm)
                best_phase_ms = float(phase)

    beat_interval = 60000.0 / best_bpm
    beats = []
    t = best_phase_ms
    while t <= analyzed_ms:
        beats.append(int(round(t)))
        t += beat_interval

    # Estimate bar downbeat phase (0..3) by comparing 4-beat sums
    bar_offset = 0
    if len(beats) >= 4:
        phase_energies = []
        for k in range(4):
            idxs = [min(onset.size - 1, max(0, int(round(b / frame_ms)))) for b in beats[k::4]]
            phase_energies.append(float(np.mean(onset[idxs])) if idxs else 0.0)
        bar_offset = int(np.argmax(phase_energies))

    bars = beats[bar_offset::4]

    # Pick strongest beat accents (top ~35% energy beats)
    beat_strengths = []
    for b in beats:
        idx = min(onset.size - 1, max(0, int(round(b / frame_ms))))
        lo, hi = max(0, idx - 2), min(onset.size, idx + 3)
        beat_strengths.append(float(np.max(onset[lo:hi])))
    thresh = float(np.percentile(beat_strengths, 65)) if beat_strengths else 0.0
    accents = [b for b, s in zip(beats, beat_strengths) if s >= thresh]

    return {
        "bpm": round(best_bpm, 2),
        "durationMs": total_ms,
        "analyzedMs": analyzed_ms,
        "offsetMs": int(offset_ms),
        "beats": beats,
        "bars": bars,
        "accents": accents,
    }


def analyze_music_sections(
    audio_path: str,
    target_bpm: float = 112.0,
    offset_ms: int = 0,
    max_duration_s: float = 180.0,
) -> dict:
    """Segment an audio track into energy-labeled musical sections (intro, buildup, drop, chorus, quiet, outro)."""
    base = analyze_audio_beats(audio_path, target_bpm=target_bpm, offset_ms=offset_ms, max_duration_s=max_duration_s)
    sr = 22050
    cmd = ["ffmpeg", "-v", "error"]
    if offset_ms > 0:
        cmd += ["-ss", f"{offset_ms / 1000.0:.3f}"]
    cmd += ["-i", audio_path, "-t", f"{max_duration_s:.2f}", "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True, timeout=30)
    if proc.returncode != 0:
        return {**base, "energyCurve": [], "sections": []}

    samples = np.frombuffer(proc.stdout, dtype=np.float32)
    analyzed_ms = int(base.get("analyzedMs") or round((samples.size / sr) * 1000))
    bars = list(base.get("bars") or [])
    if len(bars) < 2:
        step = 2000
        bars = list(range(0, max(step, analyzed_ms), step))
    if bars[-1] < analyzed_ms - 400:
        bars.append(analyzed_ms)

    bar_energies: list[dict] = []
    raw_vals: list[float] = []
    for a, b in zip(bars, bars[1:]):
        i0 = max(0, min(samples.size - 1, int(round((a / 1000.0) * sr))))
        i1 = max(i0 + 1, min(samples.size, int(round((b / 1000.0) * sr))))
        seg = samples[i0:i1]
        e = float(np.sqrt(np.mean(seg * seg) + 1e-10)) if seg.size else 0.0
        raw_vals.append(e)
        bar_energies.append({"startMs": int(a), "endMs": int(b), "raw": e})

    peak = max(1e-5, float(np.percentile(raw_vals, 95)) if raw_vals else 1.0)
    energy_curve = []
    for item in bar_energies:
        norm_e = round(min(1.0, item["raw"] / peak), 3)
        energy_curve.append({"startMs": item["startMs"], "endMs": item["endMs"], "energy": norm_e})

    if not energy_curve:
        return {**base, "energyCurve": [], "sections": []}

    vals = [c["energy"] for c in energy_curve]
    hi_th = float(np.percentile(vals, 68)) if len(vals) >= 4 else 0.65
    lo_th = float(np.percentile(vals, 28)) if len(vals) >= 4 else 0.25

    def _classify_bar(i: int, e: float) -> str:
        n = len(energy_curve)
        if i == 0 and e < hi_th:
            return "intro"
        if i >= n - 1 and e < hi_th:
            return "outro"
        if i > 0 and e >= hi_th and (e - energy_curve[i - 1]["energy"]) >= 0.22:
            return "drop"
        if e >= hi_th:
            return "chorus"
        if e <= lo_th:
            return "quiet"
        return "buildup"

    sections: list[dict] = []
    for idx, c in enumerate(energy_curve):
        lbl = _classify_bar(idx, c["energy"])
        if sections and sections[-1]["label"] == lbl and lbl != "drop":
            sec = sections[-1]
            sec["endMs"] = c["endMs"]
            sec["_vals"].append(c["energy"])
            sec["meanEnergy"] = round(sum(sec["_vals"]) / len(sec["_vals"]), 3)
        else:
            fx_hint = (
                {"speedLines": 0.45, "bassPulse": 0.08, "transition": "snap-zoom"}
                if lbl in ("drop", "chorus")
                else {"transition": "watercolor-bleed" if lbl in ("quiet", "intro", "outro") else "cut"}
            )
            sections.append({
                "label": lbl,
                "startMs": c["startMs"],
                "endMs": c["endMs"],
                "meanEnergy": c["energy"],
                "recommendedFx": fx_hint,
                "_vals": [c["energy"]],
            })

    for s in sections:
        s.pop("_vals", None)

    return {**base, "energyCurve": energy_curve, "sections": sections}


def _decode_mono_pcm(audio_path: Path, sr: int = 22050, offset_sec: float = 0.0, max_duration_sec: float | None = None) -> np.ndarray:
    if not audio_path.exists():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")
    cmd = ["ffmpeg", "-v", "error"]
    if offset_sec > 0.0:
        cmd += ["-ss", f"{offset_sec:.3f}"]
    cmd += ["-i", str(audio_path)]
    if max_duration_sec is not None:
        cmd += ["-t", f"{max_duration_sec:.2f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True, timeout=45)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg audio decode failed: {proc.stderr.decode('utf-8', 'ignore')[-250:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def format_sync_tc(seconds: float) -> str:
    """Format seconds as MM:SS.d for Instagram sync guide (e.g. 03:10.0, 00:01.4)."""
    val = max(0.0, float(seconds))
    tenths_total = int(round(val * 10.0))
    mins = tenths_total // 600
    rem = tenths_total % 600
    secs = rem // 10
    tenths = rem % 10
    return f"{mins:02d}:{secs:02d}.{tenths}"


def export_audio_excerpt(
    audio_path: Path | str,
    out_path: Path | str,
    start_sec: float,
    duration_sec: float,
) -> Path:
    """Export a trimmed 48 kHz stereo audio excerpt via FFmpeg."""
    src = Path(audio_path)
    if not src.exists():
        raise FileNotFoundError(f"Audio file not found: {src}")
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, float(start_sec)):.4f}",
        "-t", f"{max(0.1, float(duration_sec)):.4f}",
        "-i", str(src),
        "-vn", "-ac", "2", "-ar", "48000",
    ]
    ext = dst.suffix.lower()
    if ext in (".m4a", ".aac", ".mp4"):
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    elif ext == ".mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", "192k"]
    else:
        cmd += ["-c:a", "pcm_s16le"]
    cmd.append(str(dst))
    subprocess.run(cmd, check=True)
    return dst


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _compute_spectral_onset_and_bands(
    samples: np.ndarray,
    sr: int = 22050,
    n_fft: int = 1024,
    hop: int = 256,
) -> dict:
    """Compute STFT log-spectral flux (onset_env), frame RMS, and 3 frequency-band envelopes in pure NumPy."""
    frame_ms = (hop / float(sr)) * 1000.0
    if samples.size < n_fft:
        z = np.zeros(1, dtype=np.float32)
        return {
            "onset_env": z, "raw_flux": z, "low_flux": z, "mid_high_flux": z,
            "rms": z, "low_env": z, "mid_env": z, "high_env": z,
            "frame_ms": frame_ms,
        }
    n_frames = 1 + (samples.size - n_fft) // hop
    usable = samples[: (n_frames - 1) * hop + n_fft]
    frames = np.lib.stride_tricks.sliding_window_view(usable, n_fft)[::hop]
    window = np.hanning(n_fft).astype(np.float32)
    spec = np.abs(np.fft.rfft(frames * window, axis=1)).astype(np.float32)
    log_spec = np.log1p(10.0 * spec)
    raw_flux = np.sum(np.maximum(0.0, np.diff(log_spec, axis=0, prepend=log_spec[:1])), axis=1).astype(np.float32)

    win_frames = max(3, int(round(0.35 * sr / hop)) * 2 + 1)
    kernel = np.ones(win_frames, dtype=np.float32) / float(win_frames)
    padded = np.pad(raw_flux, win_frames // 2, mode="edge")
    baseline = np.convolve(padded, kernel, mode="valid")[: raw_flux.size]
    onset_pos = np.maximum(0.0, raw_flux - baseline)
    norm_ref = float(np.percentile(onset_pos, 98)) if onset_pos.size else 1.0
    if norm_ref <= 1e-6:
        norm_ref = float(np.max(onset_pos)) if onset_pos.size else 1.0
    onset_env = np.clip(onset_pos / max(norm_ref, 1e-6), 0.0, 2.0).astype(np.float32)

    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr))
    low_m = (freqs >= 20.0) & (freqs < 180.0)
    mid_m = (freqs >= 180.0) & (freqs < 2500.0)
    high_m = (freqs >= 2500.0) & (freqs <= 8000.0)
    low_env = np.sqrt(np.mean(spec[:, low_m] ** 2, axis=1) + 1e-12).astype(np.float32)
    mid_env = np.sqrt(np.mean(spec[:, mid_m] ** 2, axis=1) + 1e-12).astype(np.float32)
    high_env = np.sqrt(np.mean(spec[:, high_m] ** 2, axis=1) + 1e-12).astype(np.float32)

    low_log = np.log1p(5.0 * low_env)
    low_flux_raw = np.maximum(0.0, np.diff(low_log, prepend=low_log[:1])).astype(np.float32)
    lf_ref = float(np.percentile(low_flux_raw, 98)) if low_flux_raw.size else 1.0
    low_flux = np.clip(low_flux_raw / max(lf_ref, 1e-6), 0.0, 2.0).astype(np.float32)

    mh_env = (0.55 * mid_env + 0.45 * high_env).astype(np.float32)
    mh_log = np.log1p(5.0 * mh_env)
    mh_flux_raw = np.maximum(0.0, np.diff(mh_log, prepend=mh_log[:1])).astype(np.float32)
    mhf_ref = float(np.percentile(mh_flux_raw, 98)) if mh_flux_raw.size else 1.0
    mid_high_flux = np.clip(mh_flux_raw / max(mhf_ref, 1e-6), 0.0, 2.0).astype(np.float32)

    return {
        "onset_env": onset_env, "raw_flux": raw_flux, "low_flux": low_flux, "mid_high_flux": mid_high_flux,
        "rms": rms, "low_env": low_env, "mid_env": mid_env, "high_env": high_env,
        "frame_ms": frame_ms,
    }


# v11 adaptive snare detection thresholds (local z-score on mid_high_flux, independent of low_share)
SNARE_MIN_FLUX = 0.16
SNARE_MIN_RATIO = 1.6
SNARE_GRID_TOL_SEC = 0.07
SNARE_Z_BACKBEAT = 1.5
SNARE_Z_ON_GRID = 2.4
SNARE_Z_OFF_GRID = 4.6
SNARE_Z_NO_GRID = 2.2


def _detect_kick_snare_hits(
    spec: dict,
    analyzed_ms: int,
    *,
    beats_sec: list[float] | None = None,
    downbeats_sec: list[float] | None = None,
) -> tuple[list[float], list[float]]:
    """Detect low-band (kick/808) and mid-high-band (snare/clap) transient hits in pure NumPy.

    Snare detection uses local adaptive normalization (sliding median/MAD z-score) on mid_high_flux
    independent of low_share so heavy fuzz bass/rock mixes never drown out snare recall, with subtle
    backbeat (beats 2 & 4) weighting when a beat grid is available.
    """
    frame_ms = float(spec.get("frame_ms") or 11.61)
    low_flux = spec["low_flux"]
    mh_flux = spec.get("mid_high_flux")
    low_env = spec["low_env"]
    mid_env = spec["mid_env"]
    high_env = spec["high_env"]
    n = int(low_flux.size)
    if n < 3 or mh_flux is None or analyzed_ms < 200:
        return [], []

    min_sep = max(1, int(round(160.0 / max(1.0, frame_ms))))
    total_env = np.maximum(1e-6, low_env + mid_env + high_env)
    low_share = low_env / total_env

    def _pick_kicks() -> list[float]:
        med = float(np.median(low_flux))
        mad = float(np.median(np.abs(low_flux - med)))
        thresh = max(0.32, med + 2.0 * mad)
        peaks: list[tuple[int, float]] = []
        for i in range(1, n - 1):
            v = float(low_flux[i])
            if v < thresh or v < float(low_flux[i - 1]) or v < float(low_flux[i + 1]):
                continue
            lo = max(0, i - 1)
            hi = min(n, i + 2)
            local_share = float(np.max(low_share[lo:hi]))
            other_local = float(np.max(mh_flux[lo:hi]))
            if local_share < 0.45:
                continue
            if other_local > 0.15 and v < other_local * 0.80:
                continue
            if not peaks or (i - peaks[-1][0]) >= min_sep:
                peaks.append((i, v))
            elif v > peaks[-1][1]:
                peaks[-1] = (i, v)
        return [round((i * frame_ms) / 1000.0, 3) for i, _ in peaks if (i * frame_ms) <= analyzed_ms]

    def _pick_snares() -> list[float]:
        # v11: local adaptive normalization (sliding mean/std z-score + median-ratio) on mid_high_flux,
        # computed independently of low_share so distorted fuzz bass can never mask snare/clap transients.
        mh_env = (0.55 * mid_env + 0.45 * high_env).astype(np.float32)
        mh_env_p95 = float(np.percentile(mh_env, 95)) if mh_env.size else 0.0
        if mh_env_p95 <= 1e-6:
            return []

        win_half = max(12, int(round(400.0 / max(1.0, frame_ms))))
        mhf = mh_flux.astype(np.float64)
        csum = np.concatenate(([0.0], np.cumsum(mhf)))
        csum2 = np.concatenate(([0.0], np.cumsum(mhf * mhf)))
        idx = np.arange(n)
        w_lo = np.maximum(0, idx - win_half)
        w_hi = np.minimum(n, idx + win_half + 1)
        w_cnt = np.maximum(1, w_hi - w_lo).astype(np.float64)
        l_mean = (csum[w_hi] - csum[w_lo]) / w_cnt
        l_std = np.sqrt(np.maximum(0.0, (csum2[w_hi] - csum2[w_lo]) / w_cnt - l_mean * l_mean))
        g_med = float(np.median(mhf))
        std_floor = max(0.06, 1.4826 * float(np.median(np.abs(mhf - g_med))))
        local_z = (mhf - l_mean) / np.maximum(l_std, std_floor)
        local_ratio = mhf / np.maximum(l_mean, 0.04)

        grid = [float(b) for b in (beats_sec or [])]
        db_list = [float(d) for d in (downbeats_sec or [])]
        backbeats: list[float] = []
        for bi, bt in enumerate(grid):
            prev_dbs = [d for d in db_list if d <= bt + 0.04]
            if prev_dbs:
                pos = (sum(1 for b in grid if prev_dbs[-1] - 0.04 <= b <= bt + 0.04) - 1) % 4
                if pos in (1, 3):
                    backbeats.append(bt)
            elif not db_list and bi % 2 == 1:
                backbeats.append(bt)
        grid_arr = np.asarray(grid, dtype=np.float64)
        bb_arr = np.asarray(backbeats, dtype=np.float64)

        snare_min_sep = max(min_sep, int(round(200.0 / max(1.0, frame_ms))))
        peaks: list[tuple[int, float]] = []
        for i in range(1, n - 1):
            v = float(mh_flux[i])
            if v < SNARE_MIN_FLUX or v < float(mh_flux[i - 1]) or v < float(mh_flux[i + 1]):
                continue
            if float(mh_env[i]) < mh_env_p95 * 0.12:
                continue
            z_val = float(local_z[i])
            if float(local_ratio[i]) < SNARE_MIN_RATIO:
                continue
            t_sec = (i * frame_ms) / 1000.0
            if grid_arr.size:
                on_grid = bool(np.min(np.abs(grid_arr - t_sec)) <= SNARE_GRID_TOL_SEC)
                on_backbeat = bool(bb_arr.size and np.min(np.abs(bb_arr - t_sec)) <= SNARE_GRID_TOL_SEC)
                if on_backbeat:
                    z_need = SNARE_Z_BACKBEAT
                elif on_grid:
                    z_need = SNARE_Z_ON_GRID
                else:
                    z_need = SNARE_Z_OFF_GRID
                score = z_val * (1.15 if on_backbeat else 1.0)
            else:
                z_need = SNARE_Z_NO_GRID
                score = z_val
            if z_val < z_need:
                continue
            if not peaks or (i - peaks[-1][0]) >= snare_min_sep:
                peaks.append((i, score))
            elif score > peaks[-1][1]:
                peaks[-1] = (i, score)
        return [round((i * frame_ms) / 1000.0, 3) for i, _ in peaks if (i * frame_ms) <= analyzed_ms]

    return _pick_kicks(), _pick_snares()


def _detect_musical_anchor(
    samples: np.ndarray,
    onset_env: np.ndarray,
    rms: np.ndarray,
    sr: int,
    hop: int,
    max_scan_sec: float = 8.0,
) -> float:
    """Find the first sustained musical anchor (skipping leading silence and slow fade-ins)."""
    if rms.size < 4 or onset_env.size < 4:
        return 0.0
    frame_sec = hop / float(sr)
    max_frames = min(rms.size, max(4, int(round(max_scan_sec / frame_sec))))

    p90_rms = float(np.percentile(rms, 90))
    if p90_rms <= 1e-6:
        return 0.0
    p90_db = 20.0 * math.log10(max(1e-6, p90_rms))
    eff_db = max(-34.0, p90_db - 18.0)
    rms_thresh = max(10.0 ** (eff_db / 20.0), 0.25 * p90_rms)

    p95_onset = float(np.percentile(onset_env, 95))
    onset_thresh = max(0.35, 0.45 * p95_onset)

    init_n = max(1, int(round(0.08 / frame_sec)))
    if float(np.mean(rms[:init_n])) >= rms_thresh or (
        float(np.max(rms[:init_n])) >= rms_thresh and float(np.max(onset_env[:init_n])) >= onset_thresh
    ):
        return 0.0

    sust_win = max(4, int(round(0.28 / frame_sec)))
    active = (rms >= rms_thresh).astype(np.int32)
    fallback_idx: int | None = None
    for i in range(max_frames):
        if active[i] == 0:
            continue
        hi_w = min(rms.size, i + sust_win)
        if float(np.mean(active[i:hi_w])) < 0.5:
            continue
        if fallback_idx is None:
            fallback_idx = i
        lo_o = max(0, i - 2)
        hi_o = min(onset_env.size, i + 5)
        peak_rel = int(np.argmax(onset_env[lo_o:hi_o]))
        peak_idx = lo_o + peak_rel
        if float(onset_env[peak_idx]) >= onset_thresh:
            t_anchor = peak_idx * frame_sec
            return 0.0 if t_anchor < 0.08 else round(t_anchor, 3)

    if fallback_idx is not None:
        t_fb = fallback_idx * frame_sec
        return 0.0 if t_fb < 0.08 else round(t_fb, 3)
    return 0.0


def _score_bpm_phase(env: np.ndarray, bpm: float, frame_ms: float, analyzed_ms: int) -> tuple[float, float, float]:
    beat_ms = 60000.0 / bpm
    scores: list[float] = []
    best_score = -1.0
    best_phase = 0.0
    for p_idx in range(24):
        phase = (p_idx / 24.0) * beat_ms
        grid_ms = np.arange(phase, analyzed_ms, beat_ms)
        if grid_ms.size == 0:
            continue
        idxs = np.clip(np.round(grid_ms / frame_ms).astype(int), 0, env.size - 1)
        hits = np.maximum.reduce([
            env[idxs],
            env[np.maximum(0, idxs - 1)],
            env[np.minimum(env.size - 1, idxs + 1)],
        ])
        sc = float(np.mean(hits))
        scores.append(sc)
        if sc > best_score:
            best_score = sc
            best_phase = float(phase)
    mean_sc = float(np.mean(scores)) if scores else 1e-6
    return best_score, best_phase, best_score / max(mean_sc, 1e-6)


def _estimate_bpm_and_beats(
    onset_env: np.ndarray,
    low_env: np.ndarray,
    frame_ms: float,
    analyzed_ms: int,
    target_bpm: float | None = None,
    bpm_min: float = 65.0,
    bpm_max: float = 175.0,
    low_flux: np.ndarray | None = None,
) -> dict:
    """Estimate BPM (auto via autocorrelation + octave check, or around target_bpm), beats, downbeats, onsets, accents."""
    if onset_env.size < 16 or analyzed_ms < 500:
        return {
            "bpm": round(float(target_bpm or 120.0), 2),
            "beats_sec": [], "downbeats_sec": [], "onsets_sec": [], "accents_sec": [], "beat_strengths": [],
        }

    lf = low_flux if low_flux is not None else np.zeros_like(onset_env)
    comb_env = (0.72 * onset_env + 0.28 * lf).astype(np.float32)

    if target_bpm is not None:
        cands = np.linspace(target_bpm * 0.96, target_bpm * 1.04, 17)
        best_score = -1.0
        best_bpm = float(target_bpm)
        best_phase_ms = 0.0
        for bpm in cands:
            sc, ph, _ = _score_bpm_phase(comb_env, float(bpm), frame_ms, analyzed_ms)
            if sc > best_score:
                best_score = sc
                best_bpm = float(bpm)
                best_phase_ms = float(ph)
    else:
        n = comb_env.size
        lag_min = max(4, int(math.floor(60000.0 / (bpm_max * frame_ms))))
        lag_max = min(n // 2, int(math.ceil(60000.0 / (bpm_min * frame_ms))))
        if lag_max <= lag_min + 2:
            best_bpm = 120.0
            _, best_phase_ms, _ = _score_bpm_phase(comb_env, best_bpm, frame_ms, analyzed_ms)
        else:
            fft_len = 1 << int(math.ceil(math.log2(max(2, 2 * n))))
            spec = np.fft.rfft(comb_env.astype(np.float64), n=fft_len)
            ac_raw = np.fft.irfft(spec * np.conj(spec), n=fft_len)[:n]
            denom = np.maximum(1.0, np.arange(n, 0, -1, dtype=np.float64))
            ac = np.maximum(0.0, ac_raw / denom)

            lags = np.arange(lag_min, lag_max + 1)
            bpms = 60000.0 / (lags * frame_ms)
            prior = np.exp(-0.5 * (np.log2(bpms / 115.0) / 0.65) ** 2)
            w_ac = ac[lag_min : lag_max + 1] * prior

            peak_idxs = [k for k in range(1, w_ac.size - 1) if w_ac[k] >= w_ac[k - 1] and w_ac[k] >= w_ac[k + 1]]
            if not peak_idxs:
                peak_idxs = [int(np.argmax(w_ac))]
            peak_idxs.sort(key=lambda k: float(w_ac[k]), reverse=True)

            cand_bpms: list[float] = []
            for k in peak_idxs[:5]:
                b0 = float(bpms[k])
                for mult in (1.0, 0.5, 2.0):
                    bc = b0 * mult
                    if bpm_min <= bc <= bpm_max and all(abs(bc - x) > 0.8 for x in cand_bpms):
                        cand_bpms.append(bc)

            ac_max = float(np.max(w_ac)) if w_ac.size else 1.0
            winner_obj = -1.0
            best_bpm = cand_bpms[0] if cand_bpms else 120.0
            best_phase_ms = 0.0
            for bc in cand_bpms:
                lag_f = 60000.0 / (bc * frame_ms)
                li = int(np.clip(round(lag_f), lag_min, lag_max))
                ac_norm = float(w_ac[li - lag_min]) / max(ac_max, 1e-9)
                _, ph, conc = _score_bpm_phase(comb_env, bc, frame_ms, analyzed_ms)
                conc_factor = 0.65 + 0.35 * min(4.0, conc) / 4.0
                obj = ac_norm * conc_factor
                if obj > winner_obj:
                    winner_obj = obj
                    best_bpm = bc
                    best_phase_ms = ph

            fine_bpms = np.arange(max(bpm_min, best_bpm - 2.5), min(bpm_max, best_bpm + 2.51), 0.25)
            fine_best = -1.0
            for fb in fine_bpms:
                sc, ph, _ = _score_bpm_phase(comb_env, float(fb), frame_ms, analyzed_ms)
                if sc > fine_best:
                    fine_best = sc
                    best_bpm = float(fb)
                    best_phase_ms = ph

    beat_interval = 60000.0 / best_bpm
    snap_rad = max(1, int(round(25.0 / frame_ms)))
    beats_ms: list[int] = []
    t = best_phase_ms
    while t <= analyzed_ms:
        idx = int(np.clip(round(t / frame_ms), 0, comb_env.size - 1))
        lo, hi = max(0, idx - snap_rad), min(comb_env.size, idx + snap_rad + 1)
        local_peak = lo + int(np.argmax(comb_env[lo:hi]))
        grid_val = float(comb_env[idx])
        peak_val = float(comb_env[local_peak])
        snapped_ms = local_peak * frame_ms if (peak_val >= 0.25 and peak_val >= 1.25 * grid_val) else t
        ms_int = max(0, min(analyzed_ms, int(round(snapped_ms))))
        if not beats_ms or ms_int > beats_ms[-1] + 120:
            beats_ms.append(ms_int)
        t += beat_interval

    bar_offset = 0
    if len(beats_ms) >= 4:
        phase_scores = []
        for k in range(4):
            idxs = [int(np.clip(round(b / frame_ms), 0, onset_env.size - 1)) for b in beats_ms[k::4]]
            sc = 0.6 * float(np.mean(onset_env[idxs])) + 0.4 * float(np.mean(lf[idxs])) if idxs else 0.0
            phase_scores.append(sc)
        bar_offset = int(np.argmax(phase_scores))
    downbeats_ms = beats_ms[bar_offset::4]

    beat_strengths: list[float] = []
    for b in beats_ms:
        idx = int(np.clip(round(b / frame_ms), 0, comb_env.size - 1))
        lo, hi = max(0, idx - 2), min(comb_env.size, idx + 3)
        beat_strengths.append(round(float(np.max(comb_env[lo:hi])), 4))
    acc_thresh = float(np.percentile(beat_strengths, 65)) if beat_strengths else 0.0
    accents_ms = [b for b, s in zip(beats_ms, beat_strengths) if s >= acc_thresh]

    med = float(np.median(onset_env))
    mad = float(np.median(np.abs(onset_env - med)))
    onset_thresh = max(0.22, med + 1.4 * mad)
    min_sep_frames = max(1, int(round(110.0 / frame_ms)))
    raw_onsets: list[tuple[int, float]] = []
    for i in range(1, onset_env.size - 1):
        v = float(onset_env[i])
        if v >= onset_thresh and v >= float(onset_env[i - 1]) and v >= float(onset_env[i + 1]):
            if not raw_onsets or i - raw_onsets[-1][0] >= min_sep_frames:
                raw_onsets.append((i, v))
            elif v > raw_onsets[-1][1]:
                raw_onsets[-1] = (i, v)
    onsets_sec = [round((i * frame_ms) / 1000.0, 3) for i, _ in raw_onsets]

    return {
        "bpm": round(best_bpm, 2),
        "beats_sec": [round(b / 1000.0, 3) for b in beats_ms],
        "downbeats_sec": [round(b / 1000.0, 3) for b in downbeats_ms],
        "onsets_sec": onsets_sec,
        "accents_sec": [round(b / 1000.0, 3) for b in accents_ms],
        "beat_strengths": beat_strengths,
    }


def build_beat_map(
    audio_path: Path | str,
    *,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    max_duration_sec: float = 30.0,
    target_bpm: float | None = None,
    auto_anchor: bool = True,
    fps: int = 30,
    pacing: str = "auto",
    min_peak_clip_sec: float | None = None,
    allowed_transitions: list[str] | None = None,
    out_path: Path | str | None = None,
    export_excerpt_path: Path | str | None = None,
) -> dict:
    """Build structured beat_map.json v1.0 with auto-BPM, anchor skip, energy curve, sections & Instagram sync guide."""
    ap = Path(audio_path)
    if not ap.exists():
        raise FileNotFoundError(f"Audio file not found: {ap}")

    sr = 22050
    hop = 256
    n_fft = 1024
    eff_base = max(0.0, float(start_sec))
    total_dur = _probe_duration_ms(str(ap)) / 1000.0
    max_dur = max(0.5, float(max_duration_sec))

    if end_sec is not None:
        req_dur = min(max_dur, max(0.5, float(end_sec) - eff_base))
    elif total_dur > 0.0:
        req_dur = min(max_dur, max(0.5, total_dur - eff_base))
    else:
        req_dur = max_dur

    anchor_offset = 0.0
    if auto_anchor:
        lookahead = (req_dur + 4.0) if end_sec is None else req_dur
        if total_dur > 0.0:
            lookahead = min(lookahead, max(0.5, total_dur - eff_base))
        la_samples = _decode_mono_pcm(ap, sr=sr, offset_sec=eff_base, max_duration_sec=lookahead)
        la_spec = _compute_spectral_onset_and_bands(la_samples, sr=sr, n_fft=n_fft, hop=hop)
        max_scan = 8.0 if end_sec is None else min(4.0, req_dur * 0.35)
        anchor_offset = _detect_musical_anchor(la_samples, la_spec["onset_env"], la_spec["rms"], sr, hop, max_scan_sec=max_scan)

    effective_start_sec = round(eff_base + anchor_offset, 3)
    if end_sec is not None:
        excerpt_dur = max(0.5, req_dur - anchor_offset)
    else:
        excerpt_dur = req_dur
        if total_dur > 0.0:
            excerpt_dur = min(excerpt_dur, max(0.5, total_dur - effective_start_sec))

    samples = _decode_mono_pcm(ap, sr=sr, offset_sec=effective_start_sec, max_duration_sec=excerpt_dur)
    actual_dur = round(samples.size / float(sr), 3) if samples.size else round(excerpt_dur, 3)
    excerpt_dur = max(0.5, actual_dur)
    analyzed_ms = int(round(excerpt_dur * 1000.0))

    spec = _compute_spectral_onset_and_bands(samples, sr=sr, n_fft=n_fft, hop=hop)
    beat_info = _estimate_bpm_and_beats(
        spec["onset_env"],
        spec["low_env"],
        spec["frame_ms"],
        analyzed_ms,
        target_bpm=target_bpm,
        low_flux=spec["low_flux"],
    )

    beats_sec: list[float] = beat_info["beats_sec"]
    downbeats_sec: list[float] = beat_info["downbeats_sec"]
    accents_sec: list[float] = beat_info["accents_sec"]
    onsets_sec: list[float] = beat_info["onsets_sec"]
    beat_strengths: list[float] = beat_info["beat_strengths"]

    rms = spec["rms"]
    onset_env = spec["onset_env"]
    low_env = spec["low_env"]
    mid_env = spec["mid_env"]
    high_env = spec["high_env"]
    frame_sec = spec["frame_ms"] / 1000.0
    kick_hits_sec, snare_hits_sec = _detect_kick_snare_hits(
        spec, analyzed_ms, beats_sec=beats_sec, downbeats_sec=downbeats_sec
    )

    raw_b_rms: list[float] = []
    raw_b_flux: list[float] = []
    raw_b_low: list[float] = []
    raw_b_mid: list[float] = []
    raw_b_high: list[float] = []
    b_bounds = beats_sec if beats_sec else list(np.arange(0.0, excerpt_dur, 0.5))
    for i, bt in enumerate(b_bounds):
        nxt = b_bounds[i + 1] if i + 1 < len(b_bounds) else excerpt_dur
        i0 = int(np.clip(round(bt / frame_sec), 0, max(0, rms.size - 1)))
        i1 = int(np.clip(round(nxt / frame_sec), i0 + 1, rms.size))
        raw_b_rms.append(float(np.sqrt(np.mean(rms[i0:i1] ** 2) + 1e-12)))
        raw_b_flux.append(float(np.mean(onset_env[i0:i1])))
        raw_b_low.append(float(np.mean(low_env[i0:i1])))
        raw_b_mid.append(float(np.mean(mid_env[i0:i1])))
        raw_b_high.append(float(np.mean(high_env[i0:i1])))

    p95_rms = max(1e-6, float(np.percentile(raw_b_rms, 95)) if raw_b_rms else 1.0)
    p95_flux = max(1e-6, float(np.percentile(raw_b_flux, 95)) if raw_b_flux else 1.0)
    p95_low = max(1e-6, float(np.percentile(raw_b_low, 95)) if raw_b_low else 1.0)
    p95_mid = max(1e-6, float(np.percentile(raw_b_mid, 95)) if raw_b_mid else 1.0)
    p95_high = max(1e-6, float(np.percentile(raw_b_high, 95)) if raw_b_high else 1.0)
    energy_curve: list[dict] = []
    band_energy_curve: list[dict] = []
    for bt, r_val, f_val, lv, mv, hv in zip(b_bounds, raw_b_rms, raw_b_flux, raw_b_low, raw_b_mid, raw_b_high):
        nr = min(1.0, r_val / p95_rms)
        nf = min(1.0, f_val / p95_flux)
        e_val = round(min(1.0, 0.65 * nr + 0.35 * nf), 3)
        energy_curve.append({"time_sec": round(float(bt), 3), "energy": e_val, "rms": round(nr, 3), "flux": round(nf, 3)})
        band_energy_curve.append({
            "time_sec": round(float(bt), 3),
            "low": round(min(1.0, lv / p95_low), 3),
            "mid": round(min(1.0, mv / p95_mid), 3),
            "high": round(min(1.0, hv / p95_high), 3),
        })

    bar_starts = list(downbeats_sec) if len(downbeats_sec) >= 2 else [float(x) for x in np.arange(0.0, max(1.0, excerpt_dur), 2.0)]
    if bar_starts[0] > 0.35:
        bar_starts.insert(0, 0.0)
    bar_edges = bar_starts + [excerpt_dur]

    bar_items: list[dict] = []
    for s0, s1 in zip(bar_edges, bar_edges[1:]):
        if s1 - s0 < 0.25:
            continue
        vals = [c["energy"] for c in energy_curve if s0 - 0.05 <= c["time_sec"] < s1 + 0.05]
        if not vals:
            i0 = int(np.clip(round(s0 / frame_sec), 0, max(0, rms.size - 1)))
            i1 = int(np.clip(round(s1 / frame_sec), i0 + 1, rms.size))
            mean_e = min(1.0, float(np.sqrt(np.mean(rms[i0:i1] ** 2) + 1e-12)) / p95_rms)
            peak_e = mean_e
        else:
            mean_e = float(np.mean(vals))
            peak_e = float(np.max(vals))
        bar_items.append({"start_sec": round(float(s0), 3), "end_sec": round(float(s1), 3), "mean_energy": round(mean_e, 3), "peak_energy": round(peak_e, 3)})

    all_e = [b["mean_energy"] for b in bar_items] or [0.5]
    p10_e, p35_e, p68_e, p95_e = [float(np.percentile(all_e, q)) for q in (10, 35, 68, 95)]
    flat_dyn = (p95_e - p10_e) < 0.18

    sections: list[dict] = []
    prev_e = 0.0
    prev_tier = "low"
    for idx, b in enumerate(bar_items):
        me = b["mean_energy"]
        if flat_dyn:
            tier = "peak" if me >= 0.78 else "rising"
        elif me >= max(0.66, p68_e):
            tier = "peak"
        elif me <= min(0.46, p35_e):
            tier = "low"
        else:
            tier = "rising"

        is_drop = (tier == "peak") and idx > 0 and ((me - prev_e) >= 0.18 or prev_tier in ("low", "rising"))
        if is_drop:
            label = "drop"
        elif tier == "peak":
            label = "chorus"
        elif idx == 0:
            label = "intro"
        elif idx == len(bar_items) - 1 and me < prev_e:
            label = "outro"
        else:
            label = "buildup"

        pacing = "1_beat_hard_cuts" if tier == "peak" else ("2_beats_dynamic" if tier == "rising" else "slow_2_to_4s")
        if sections and sections[-1]["energy_tier"] == tier and not is_drop and label != "outro":
            sec = sections[-1]
            sec["end_sec"] = b["end_sec"]
            sec["_vals"].append(me)
            sec["mean_energy"] = round(float(np.mean(sec["_vals"])), 3)
            sec["peak_energy"] = round(max(sec["peak_energy"], b["peak_energy"]), 3)
        else:
            sections.append({
                "label": label, "energy_tier": tier, "start_sec": b["start_sec"], "end_sec": b["end_sec"],
                "mean_energy": me, "peak_energy": b["peak_energy"], "recommended_pacing": pacing, "_vals": [me],
            })
        prev_e = me
        prev_tier = tier

    for s in sections:
        s.pop("_vals", None)

    def _q(t: float) -> float:
        return round(round(max(0.0, float(t)) * fps) / float(fps), 4)

    def _section_at(t: float) -> dict:
        for s in sections:
            if s["start_sec"] - 0.05 <= t < s["end_sec"]:
                return s
        return sections[-1] if sections else {"label": "buildup", "energy_tier": "rising", "mean_energy": 0.5}

    strength_map = {b: s for b, s in zip(beats_sec, beat_strengths)}
    down_set = set(downbeats_sec)
    acc_set = set(accents_sec)
    lm_cands = [b for b in beats_sec if 1.0 <= b <= 2.0 and b < excerpt_dur - 0.4]
    if lm_cands:
        def _lm_score(b: float) -> float:
            st = strength_map.get(b, 0.0)
            bonus = 1.25 if b in down_set else (1.12 if b in acc_set else 1.0)
            return st * bonus
        raw_lm = max(lm_cands, key=_lm_score)
    else:
        later = [b for b in beats_sec if 1.0 <= b <= min(2.6, excerpt_dur - 0.4)]
        raw_lm = later[0] if later else min(1.4, max(0.5, excerpt_dur * 0.4))
    landmark_sec = _q(raw_lm)

    allowed_trans_set = set(allowed_transitions) if allowed_transitions else None

    def _pick_trans(cand: str) -> str:
        if allowed_trans_set is None or cand in allowed_trans_set:
            return cand
        return "cut"

    def _style_for_tier(tier: str, is_lm: bool, seg_idx: int) -> dict:
        if is_lm:
            return {
                "recommended_transition": "cut",
                "recommended_zoom_start": 1.0,
                "recommended_zoom_end": 1.18,
                "recommended_zoom_ease": "punch_in",
                "recommended_speed_ramp": "none",
                "recommended_motion": "punch_in",
            }
        if tier == "peak":
            raw_t = "flash_white" if seg_idx % 4 == 0 else ("zoom_in" if seg_idx % 3 == 0 else "cut")
            return {
                "recommended_transition": _pick_trans(raw_t),
                "recommended_zoom_start": 1.0 if seg_idx % 2 == 0 else 1.18,
                "recommended_zoom_end": 1.22 if seg_idx % 2 == 0 else 1.0,
                "recommended_zoom_ease": "punch_in" if seg_idx % 2 == 0 else "punch_out",
                "recommended_speed_ramp": "ramp_in" if seg_idx % 2 == 0 else "pulse_dip",
                "recommended_motion": "beat_punch",
            }
        if tier == "rising":
            raw_t = "smooth_left" if seg_idx % 3 == 0 else "cut"
            return {
                "recommended_transition": _pick_trans(raw_t),
                "recommended_zoom_start": 1.0,
                "recommended_zoom_end": 1.14,
                "recommended_zoom_ease": "ease_out",
                "recommended_speed_ramp": "ramp_out",
                "recommended_motion": "dynamic_push",
            }
        raw_t = "dissolve" if seg_idx > 0 else "cut"
        return {
            "recommended_transition": _pick_trans(raw_t),
            "recommended_zoom_start": 1.0,
            "recommended_zoom_end": 1.07,
            "recommended_zoom_ease": "ease_in_out",
            "recommended_speed_ramp": "none",
            "recommended_motion": "slow_drift",
        }

    drop_starts = [s["start_sec"] for s in sections if s["label"] == "drop"]
    segments: list[dict] = []
    if excerpt_dur > 0.5:
        sec0 = _section_at(0.0)
        segments.append({
            "index": 0, "start_sec": 0.0, "end_sec": landmark_sec, "duration_sec": round(landmark_sec, 4),
            "energy_tier": sec0["energy_tier"], "section_label": sec0["label"], "energy": sec0["mean_energy"],
            "is_sync_landmark": False, "recommended_transition": "cut",
            "recommended_zoom_start": 1.0, "recommended_zoom_end": 1.06, "recommended_zoom_ease": "ease_in_out",
            "recommended_speed_ramp": "none", "recommended_motion": "slow_drift",
        })
        cur_t = landmark_sec
        seg_idx = 1
        beat_period = 60.0 / max(40.0, beat_info["bpm"])
        pacing_norm = str(pacing or "auto").strip().lower()
        min_peak_s = float(min_peak_clip_sec) if min_peak_clip_sec is not None else None
        while cur_t < excerpt_dur - 0.15:
            sec = _section_at(cur_t)
            tier = sec["energy_tier"]
            if pacing_norm == "slow":
                step_beats = 4
            elif pacing_norm == "2_beats":
                step_beats = 4 if tier == "low" else 2
            elif pacing_norm == "1_beat":
                step_beats = 4 if tier == "low" else (2 if tier == "rising" else 1)
            else:
                if tier == "low":
                    step_beats = 4
                elif tier == "rising":
                    step_beats = 2
                else:
                    if min_peak_s is not None and min_peak_s > 0.0:
                        step_beats = max(1, int(math.ceil((min_peak_s - 1e-6) / max(0.05, beat_period))))
                    else:
                        step_beats = 1 if beat_period >= 0.38 else 2
            future_beats = [b for b in beats_sec if b > cur_t + 0.08]
            if len(future_beats) >= step_beats:
                cand_end = future_beats[step_beats - 1]
                if tier == "peak" and min_peak_s is not None and cand_end - cur_t < min_peak_s - 0.03:
                    bi = step_beats
                    while cand_end - cur_t < min_peak_s - 0.03 and bi < len(future_beats):
                        cand_end = future_beats[bi]
                        bi += 1
                elif tier == "low":
                    bi = step_beats
                    while cand_end - cur_t < 2.0 and bi < len(future_beats):
                        cand_end = future_beats[bi]
                        bi += 1
                    if cand_end - cur_t > 4.0 and step_beats > 1:
                        in_range = [b for b in future_beats if 2.0 <= b - cur_t <= 4.0]
                        cand_end = in_range[-1] if in_range else cur_t + 3.5
                elif tier == "rising":
                    if cand_end - cur_t < 0.85:
                        in_range = [b for b in future_beats if b - cur_t >= 0.85]
                        if in_range:
                            cand_end = in_range[0]
                    elif cand_end - cur_t > 2.0:
                        in_range = [b for b in future_beats if 0.85 <= b - cur_t <= 2.0]
                        cand_end = in_range[-1] if in_range else cur_t + 1.8
            else:
                cand_end = excerpt_dur

            for ds in drop_starts:
                if cur_t + 0.35 < ds <= cand_end + 0.04:
                    cand_end = ds
                    break

            end_q = _q(min(excerpt_dur, cand_end))
            if end_q - cur_t < 0.25 or excerpt_dur - end_q < 0.5:
                end_q = _q(excerpt_dur)

            is_lm = seg_idx == 1
            style = _style_for_tier(tier, is_lm, seg_idx)
            segments.append({
                "index": seg_idx, "start_sec": round(cur_t, 4), "end_sec": round(end_q, 4),
                "duration_sec": round(end_q - cur_t, 4), "energy_tier": tier,
                "section_label": sec["label"], "energy": sec["mean_energy"],
                "is_sync_landmark": is_lm, **style,
            })
            cur_t = end_q
            seg_idx += 1
            if cur_t >= excerpt_dur - 0.02:
                break

    cut_points = [
        {
            "time_sec": seg["start_sec"], "energy_tier": seg["energy_tier"],
            "section_label": seg["section_label"], "is_sync_landmark": seg["is_sync_landmark"],
            "transition_in": seg["recommended_transition"],
        }
        for seg in segments[1:]
    ]

    orig_tc = format_sync_tc(effective_start_sec)
    lm_tc = format_sync_tc(landmark_sec)
    sync_guide = {
        "original_start_sec": round(effective_start_sec, 3),
        "original_start_tc": orig_tc,
        "excerpt_duration_sec": round(excerpt_dur, 3),
        "first_sync_landmark_sec": round(landmark_sec, 3),
        "first_sync_landmark_tc": lm_tc,
        "instructions_da": (
            f"Vælg originalnummeret i Instagram fra {orig_tc}. "
            f"Første hårde beat-klip rammer ved {lm_tc} – brug det til at finjustere slideren i Instagram."
        ),
    }

    beat_map = {
        "beat_map_version": "1.0",
        "beat_map_schema_revision": "1.1",
        "source_audio_path": str(ap.resolve()),
        "excerpt_audio_path": str(Path(export_excerpt_path).resolve()) if export_excerpt_path else None,
        "fps": int(fps),
        "original_start_sec": round(effective_start_sec, 3),
        "anchor_skipped_sec": round(anchor_offset, 3),
        "duration_sec": round(excerpt_dur, 3),
        "bpm": beat_info["bpm"],
        "beats_sec": beats_sec,
        "downbeats_sec": downbeats_sec,
        "onsets_sec": onsets_sec,
        "accents_sec": accents_sec,
        "kick_hits_sec": kick_hits_sec,
        "snare_hits_sec": snare_hits_sec,
        "energy_curve": energy_curve,
        "band_energy_curve": band_energy_curve,
        "sections": sections,
        "cut_points": cut_points,
        "segments": segments,
        "instagram_sync_guide": sync_guide,
    }

    if export_excerpt_path is not None:
        export_audio_excerpt(ap, export_excerpt_path, effective_start_sec, excerpt_dur)
    if out_path is not None:
        _atomic_write_json(Path(out_path), beat_map)
    return beat_map
