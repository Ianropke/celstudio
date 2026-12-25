#!/usr/bin/env python3
"""CelStudio v11.0 Milestone 1: hotfixes from the Sabotage Tier 3 field test.

1. metal_compositor cmykOffset GPU regression (no collapse to red, with/without invertAmount).
2. found_footage_hud scrim + startTimecodeSec continuous timecode (Chrome CDP render).
3. Adaptive snare detection: fuzz-bass-masked synthetic snares are recovered.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.beats import _compute_spectral_onset_and_bands, _detect_kick_snare_hits  # noqa: E402
from engine.gpu_compositor import get_metal_client, get_metal_info  # noqa: E402

HUD_DIR = Path(os.path.expanduser("~/StudioLibrary/overlay_templates/found_footage_hud"))


def _gradient_plate(w: int = 360, h: int = 640) -> Image.Image:
    yy, xx = np.mgrid[0:h, 0:w]
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = np.clip(80 + (xx * 140 // w), 0, 255)
    arr[:, :, 1] = np.clip(90 + (yy * 130 // h), 0, 255)
    arr[:, :, 2] = np.clip(110 + ((w - xx) * 110 // w), 0, 255)
    return Image.fromarray(arr, mode="RGB").convert("RGBA")


def test_cmyk_offset_gpu_does_not_collapse_to_red():
    info = get_metal_info(ROOT)
    assert info.get("metal"), f"Metal GPU required on Apple Silicon: {info}"
    mc = get_metal_client(ROOT)
    im = _gradient_plate()
    orig = np.asarray(im.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))

    out, _ = mc.process_postfx(im, {"cmykOffset": 12.0})
    m = np.asarray(out.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))
    assert abs(m[1] - orig[1]) < 15.0 and abs(m[2] - orig[2]) < 15.0, f"G/B collapsed: {m} vs {orig}"
    assert m[1] > 60.0 and m[2] > 60.0

    out_i, _ = mc.process_postfx(im, {"cmykOffset": 12.0, "invertAmount": 1.0})
    mi = np.asarray(out_i.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))
    for c in range(3):
        assert abs(mi[c] - (255.0 - orig[c])) < 20.0, f"invert+cmyk channel {c} wrong: {mi}"

    # Channel offset must still be visible (R shifted vs B on a horizontal gradient edge)
    arr = np.asarray(out.convert("RGB"), dtype=np.int16)
    src = np.asarray(im.convert("RGB"), dtype=np.int16)
    assert int(np.abs(arr[:, :, 0] - src[:, :, 0]).max()) > 0


def test_found_footage_hud_scrim_and_start_timecode():
    html = (HUD_DIR / "found_footage_hud.html").read_text(encoding="utf-8")
    assert "hudPill" in html and "rgba(8, 10, 14" in html
    assert "startTimecodeSec" in html

    from engine.web_overlay import find_chrome_bin, render_web_overlay_frame

    if not find_chrome_bin():
        raise AssertionError("Chrome is required for the CDP HUD render test")
    with tempfile.TemporaryDirectory() as td:
        im, res = render_web_overlay_frame(
            "studio://overlay_template/found_footage_hud",
            1080,
            1920,
            30,
            500.0,
            1000.0,
            props={"startTimecodeSec": 61.0, "label": "TC TEST"},
            cache_dir=td,
        )
        a = np.asarray(im)[:, :, 3]
        # Scrim pills -> semi-opaque dark regions around top-row text
        top_band = np.asarray(im)[160:240, 60:1020]
        dark_semi = (top_band[:, :, 3] > 120) & (top_band[:, :, :3].mean(axis=2) < 60)
        assert dark_semi.mean() > 0.05, "HUD scrim not rendered"
        assert (a > 0).mean() > 0.01
        assert not res.get("blockedNetworkUrls")


def _synth_fuzz_rock(sr: int = 22050, dur: float = 8.0, bpm: float = 112.0) -> tuple[np.ndarray, list[float], list[float]]:
    """Continuous distorted bass wall + kicks on 1/3 + noise snares on 2/4 (snares ~12 dB under bass)."""
    rng = np.random.default_rng(7)
    t = np.arange(int(sr * dur)) / sr
    bass = np.tanh(6.0 * np.sin(2 * np.pi * 55.0 * t)) * 0.55 + np.tanh(5.0 * np.sin(2 * np.pi * 82.4 * t)) * 0.35
    sig = bass.astype(np.float64)
    period = 60.0 / bpm
    beats = [round(i * period, 3) for i in range(int(dur / period))]
    snares = []
    for i, b in enumerate(beats):
        n0 = int(b * sr)
        if i % 2 == 0:
            n = int(0.12 * sr)
            env = np.exp(-np.arange(n) / (0.03 * sr))
            sig[n0:n0 + n] += 0.9 * np.sin(2 * np.pi * 60 * np.arange(n) / sr) * env[: len(sig[n0:n0 + n])]
        else:
            n = int(0.10 * sr)
            env = np.exp(-np.arange(n) / (0.025 * sr))
            seg = sig[n0:n0 + n]
            seg += 0.32 * rng.standard_normal(len(seg)) * env[: len(seg)]
            snares.append(b)
    return (sig / np.max(np.abs(sig))).astype(np.float32), beats, snares


def test_adaptive_snare_detection_survives_fuzz_bass():
    samples, beats, truth = _synth_fuzz_rock()
    spec = _compute_spectral_onset_and_bands(samples)
    analyzed_ms = int(len(samples) / 22050 * 1000)
    _, snares = _detect_kick_snare_hits(spec, analyzed_ms, beats_sec=beats, downbeats_sec=beats[::4])
    hit = sum(1 for s in truth if any(abs(s - x) <= 0.05 for x in snares))
    recall = hit / len(truth)
    precision = sum(1 for x in snares if any(abs(s - x) <= 0.05 for s in truth)) / max(1, len(snares))
    assert recall >= 0.8, f"snare recall {recall:.2f} ({snares})"
    assert precision >= 0.7, f"snare precision {precision:.2f} ({snares})"
    # Backward-compatible call signature (no grid)
    _, snares_ng = _detect_kick_snare_hits(spec, analyzed_ms)
    assert isinstance(snares_ng, list)


if __name__ == "__main__":
    test_cmyk_offset_gpu_does_not_collapse_to_red()
    print("[PASS] 1. cmykOffset GPU regression (no red collapse, with/without invertAmount)")
    test_found_footage_hud_scrim_and_start_timecode()
    print("[PASS] 2. found_footage_hud scrim + startTimecodeSec (Chrome CDP)")
    test_adaptive_snare_detection_survives_fuzz_bass()
    print("[PASS] 3. adaptive snare detection under fuzz bass")
    print("\nALL CELSTUDIO v11.0 MILESTONE 1 HOTFIX TESTS PASSED!")
