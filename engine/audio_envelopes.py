"""Kontinuerlige lyd-envelopes (bass/snare/high/vocal med attack/release) & diskret auto-spotting SFX."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

AUDIO_ENVELOPES_SCHEMA_VERSION = "audio_envelopes/1.0"


def _decode_mono_pcm(audio_path: Path, sample_rate: int = 22050, max_sec: float = 180.0) -> np.ndarray:
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(audio_path),
        "-t", f"{float(max_sec):.2f}",
        "-vn", "-ac", "1", "-ar", str(int(sample_rate)),
        "-f", "f32le", "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=45, check=True)
    raw = res.stdout
    if not raw:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw, dtype=np.float32).copy()


def _apply_attack_release(raw: np.ndarray, fps: float, attack_ms: float, release_ms: float) -> np.ndarray:
    if raw.size == 0:
        return raw
    dt = 1.0 / max(1.0, float(fps))
    a_coef = 1.0 - math.exp(-dt / max(0.001, float(attack_ms) / 1000.0))
    r_coef = 1.0 - math.exp(-dt / max(0.001, float(release_ms) / 1000.0))
    out = np.zeros_like(raw, dtype=np.float32)
    cur = 0.0
    for i, val in enumerate(raw):
        v = float(val)
        cur += (v - cur) * (a_coef if v > cur else r_coef)
        out[i] = cur
    return out


def extract_audio_envelopes(
    audio_path: str | Path,
    *,
    fps: float = 25.0,
    sample_rate: int = 22050,
    attack_ms: float = 15.0,
    release_ms: float = 120.0,
    max_sec: float = 180.0,
) -> dict[str, Any]:
    """FFT band-split audio into normalized 0..1 `bass`, `snare`, `high`, and `vocal` envelopes."""
    p = Path(audio_path).resolve()
    pcm = _decode_mono_pcm(p, sample_rate=sample_rate, max_sec=max_sec)
    if pcm.size < 256:
        return {
            "schema_version": AUDIO_ENVELOPES_SCHEMA_VERSION,
            "fps": float(fps),
            "duration_sec": 0.0,
            "times_sec": [],
            "bass": [],
            "snare": [],
            "high": [],
            "vocal": [],
        }

    hop = max(64, round(float(sample_rate) / max(1.0, float(fps))))
    win_size = 1024
    if pcm.size < win_size:
        pcm = np.pad(pcm, (0, win_size - pcm.size))
    n_frames = max(1, (pcm.size - win_size) // hop + 1)
    window = np.hanning(win_size).astype(np.float32)
    freqs = np.fft.rfftfreq(win_size, d=1.0 / float(sample_rate))

    m_bass = (freqs >= 20.0) & (freqs < 160.0)
    m_snare = (freqs >= 160.0) & (freqs < 2500.0)
    m_high = (freqs >= 2500.0) & (freqs <= 11000.0)
    m_vocal = (freqs >= 300.0) & (freqs <= 3400.0)

    raw_b = np.zeros(n_frames, dtype=np.float32)
    raw_s = np.zeros(n_frames, dtype=np.float32)
    raw_h = np.zeros(n_frames, dtype=np.float32)
    raw_v = np.zeros(n_frames, dtype=np.float32)
    prev_snare_spec: np.ndarray | None = None

    for i in range(n_frames):
        s0 = i * hop
        frame = pcm[s0 : s0 + win_size] * window
        spec = np.abs(np.fft.rfft(frame))
        raw_b[i] = float(np.sqrt(np.mean(spec[m_bass] ** 2))) if np.any(m_bass) else 0.0
        cur_s = spec[m_snare]
        if prev_snare_spec is not None:
            flux = float(np.mean(np.maximum(0.0, cur_s - prev_snare_spec)))
        else:
            flux = 0.0
        prev_snare_spec = cur_s
        raw_s[i] = flux
        raw_h[i] = float(np.sqrt(np.mean(spec[m_high] ** 2))) if np.any(m_high) else 0.0
        raw_v[i] = float(np.sqrt(np.mean(spec[m_vocal] ** 2))) if np.any(m_vocal) else 0.0

    def _norm_smooth(arr: np.ndarray) -> list[float]:
        peak = float(np.percentile(arr, 98)) if arr.size else 1.0
        norm = np.clip(arr / max(peak, 1e-6), 0.0, 1.0)
        sm = _apply_attack_release(norm, fps=fps, attack_ms=attack_ms, release_ms=release_ms)
        return [round(float(x), 4) for x in np.clip(sm, 0.0, 1.0)]

    times = [round(i / float(fps), 4) for i in range(n_frames)]
    return {
        "schema_version": AUDIO_ENVELOPES_SCHEMA_VERSION,
        "fps": round(float(fps), 3),
        "duration_sec": round(pcm.size / float(sample_rate), 3),
        "attack_ms": float(attack_ms),
        "release_ms": float(release_ms),
        "times_sec": times,
        "bass": _norm_smooth(raw_b),
        "snare": _norm_smooth(raw_s),
        "high": _norm_smooth(raw_h),
        "vocal": _norm_smooth(raw_v),
    }


def auto_spot_sfx(
    cut_times_sec: list[float],
    *,
    envelopes: dict[str, Any] | None = None,
    dialogue_windows: list[tuple[float, float]] | None = None,
    duration_sec: float | None = None,
    max_density_per_10s: int = 2,
    gain_db: float = -14.0,
) -> list[dict[str, Any]]:
    """Discreetly spot SFX presets (`whoosh`, `thud`, `spark`, `click`) at high-impact transitions."""
    if not cut_times_sec:
        return []
    sorted_cuts = sorted({round(float(t), 3) for t in cut_times_sec if float(t) > 0.1})
    total_dur = float(duration_sec or (max(sorted_cuts) + 2.0))
    max_events = max(1, int(math.ceil((total_dur / 10.0) * max(1, int(max_density_per_10s)))))
    min_gap = 10.0 / float(max(1, int(max_density_per_10s))) * 0.65

    def _in_dialogue(t: float) -> bool:
        for s, e in dialogue_windows or []:
            if s - 0.1 <= t <= e + 0.1:
                return True
        return False

    def _env_at(name: str, t: float) -> float:
        if not envelopes:
            return 0.5
        vals = envelopes.get(name) or []
        fps = float(envelopes.get("fps") or 25.0)
        if not vals:
            return 0.5
        idx = max(0, min(len(vals) - 1, round(t * fps)))
        return float(vals[idx])

    candidates: list[tuple[float, float, str]] = []
    for t in sorted_cuts:
        if _in_dialogue(t):
            continue
        b = _env_at("bass", t)
        s = _env_at("snare", t)
        h = _env_at("high", t)
        score = b * 0.45 + s * 0.40 + h * 0.15
        if b >= 0.65:
            preset = "thud"
        elif s >= 0.65:
            preset = "spark"
        elif h >= 0.55:
            preset = "click"
        else:
            preset = "whoosh"
        candidates.append((score, t, preset))

    candidates.sort(key=lambda x: (-x[0], x[1]))
    chosen: list[dict[str, Any]] = []
    for score, t, preset in candidates:
        if len(chosen) >= max_events:
            break
        if any(abs(t - c["time_sec"]) < min_gap for c in chosen):
            continue
        chosen.append({
            "time_sec": round(t, 3),
            "preset": preset,
            "gain_db": round(float(gain_db), 2),
            "impact_score": round(score, 3),
        })
    chosen.sort(key=lambda x: x["time_sec"])
    return chosen
