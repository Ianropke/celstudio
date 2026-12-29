"""Tests for Phase 1 Items 8 & 9: Lyrics LRC/Web Overlay Bridge + Audio Envelopes & Auto-Spotting SFX."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

from engine.audio_envelopes import auto_spot_sfx, extract_audio_envelopes
from engine.lyrics import build_lyrics_web_overlay, export_lyrics_lrc, parse_lyrics_lrc


def _make_multiband_wav(path: Path, dur_sec: float = 2.0, sr: int = 22050) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * dur_sec)
    t = np.arange(n, dtype=np.float32) / float(sr)
    # 80Hz bass pulse + 1200Hz snare burst at t=1.0 + 6000Hz high tone
    bass = 0.5 * np.sin(2.0 * math.pi * 80.0 * t) * (t < 1.0)
    snare = 0.6 * np.sin(2.0 * math.pi * 1200.0 * t) * np.exp(-((t - 1.0) ** 2) / 0.008)
    high = 0.2 * np.sin(2.0 * math.pi * 6000.0 * t)
    sig = np.clip(bass + snare + high, -0.95, 0.95)
    pcm = (sig * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_lyrics_lrc_and_web_overlay(tmp_path: Path) -> None:
    aligned = {
        "schemaVersion": "lyrics_map/1.0",
        "lines": [
            {
                "id": "l01",
                "text": "Hello Copenhagen",
                "start_sec": 0.5,
                "end_sec": 2.0,
                "words": [
                    {"word": "Hello", "start_sec": 0.5, "end_sec": 1.1, "prob": 0.99},
                    {"word": "Copenhagen", "start_sec": 1.1, "end_sec": 2.0, "prob": 0.98},
                ],
            }
        ],
    }
    lrc = export_lyrics_lrc(aligned, tmp_path / "out.lrc")
    assert "[00:00.50]" in lrc
    assert "Copenhagen" in lrc
    parsed = parse_lyrics_lrc(lrc)
    assert parsed["lineCount"] == 1
    assert parsed["wordCount"] == 2

    html = build_lyrics_web_overlay(parsed, out_html=tmp_path / "lyrics.html")
    assert "window.__setTime" in html
    assert "Copenhagen" in html
    assert (tmp_path / "lyrics.html").is_file()


def test_audio_envelopes_and_auto_spot_sfx(tmp_path: Path) -> None:
    wav = _make_multiband_wav(tmp_path / "mix.wav", dur_sec=2.0)
    env = extract_audio_envelopes(wav, fps=25.0)
    assert len(env["bass"]) == len(env["times_sec"])
    assert max(env["bass"][:20]) > max(env["bass"][-10:])
    assert max(env["snare"]) > 0.5

    spots = auto_spot_sfx([0.5, 1.0, 1.6], envelopes=env, dialogue_windows=[(0.4, 0.7)], duration_sec=4.0, max_density_per_10s=2)
    assert all(not (0.4 <= s["time_sec"] <= 0.7) for s in spots)
    assert len(spots) >= 1
    assert spots[0]["preset"] in {"whoosh", "thud", "spark", "click"}


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        test_lyrics_lrc_and_web_overlay(p / "t1")
        test_audio_envelopes_and_auto_spot_sfx(p / "t2")
    print("LYRICS_AND_ENVELOPES_TESTS_OK")
