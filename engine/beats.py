"""Local audio beat & onset analyzer for CelStudio (zero cloud/paid dependencies).

Decodes audio/video via ffmpeg to 22050 Hz mono PCM, computes onset energy envelope
with NumPy, aligns a beat grid around target BPM (e.g. 112 BPM for ScHoolboy Q),
and flags high-energy 808 accents and 4/4 bar boundaries.
"""

import json
import os
import subprocess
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
