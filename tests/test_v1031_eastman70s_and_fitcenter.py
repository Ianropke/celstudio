"""CelStudio v10.3.1 regression tests: eastman_70s shadowLift, bilinear depthParallax, fitCenter & scale >= 1.15."""
from __future__ import annotations

import numpy as np
from PIL import Image

from engine.compositor import SPLIT_TONE_PRESETS, apply_global_film_grade
from engine.neural_depth import render_depth_parallax_frame
from engine.preview import _film_grade_requires_cpu
from engine.reel_clips import THEME_PRESETS, _motion_keyframes, resolve_theme_config


def test_eastman_70s_preset_and_shadow_lift():
    assert "eastman_70s" in SPLIT_TONE_PRESETS
    assert "eastman_70s" in THEME_PRESETS
    cfg = resolve_theme_config("1970s eastman expedition")
    assert cfg["name"] == "eastman_70s"
    assert _film_grade_requires_cpu({"shadowLift": 0.05})

    black = Image.new("RGB", (128, 128), (0, 0, 0))
    graded = apply_global_film_grade(black, 0.0, SPLIT_TONE_PRESETS["eastman_70s"])
    assert float(np.asarray(graded).mean()) >= 8.0


def test_bilinear_depth_parallax_and_motion_scale_floor():
    grad = np.tile(np.linspace(0, 255, 160, dtype=np.uint8), (160, 1))
    rgb = Image.fromarray(np.stack([grad, grad, grad], axis=2), mode="RGB")
    dep = Image.fromarray(np.where(np.arange(160)[None, :] > 80, 240, 20).astype(np.uint8), mode="L")
    out = render_depth_parallax_frame(rgb, dep, shift_x=0.65, shift_y=0.16, focus_depth=0.55, max_shift_px=18.0)
    assert out.size == (160, 160)

    kfs = _motion_keyframes(1080, 1920, 3000, "low", 0, anchor_x=0.35, anchor_y=0.40)
    assert all(kf["scale"] >= 1.15 for kf in kfs)
