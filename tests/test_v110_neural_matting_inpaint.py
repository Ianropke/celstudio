#!/usr/bin/env python3
"""CelStudio v11.0 Verification Suite: Neural Matting/Inpaint, GPU cmykOffset & Layer-Targeted Materials.

Tests:
1. cmykOffset GPU regression (no collapse to red, with and without invertAmount).
2. BiRefNet-V2_lite FP16 + Color Decontamination + LaMa ONNX inpaint in isolated subprocesses
   (pre-scale <= 2160 px, cache key includes model version, zero lingering subprocesses,
   shadow between legs removed on IMG_3239.JPG when available).
3. Layer-targeted material ops (`target_layer: "inpainted_bg_only"` / `"fg_only"`),
   `pixel_sort` `edge_randomness_pct`, and 2.5D parallax safety warnings.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.direction import apply_direction_patch, upgrade_direction_to_v2, validate_direction  # noqa: E402
from engine.gpu_compositor import get_metal_client, get_metal_info  # noqa: E402
from engine.layouts import compile_shot_layers, evaluate_parallax_safety  # noqa: E402
from engine.materials import apply_material_stack, apply_pixel_sort  # noqa: E402
from engine.neural_planes import decontaminate_foreground, model_fingerprint  # noqa: E402
from engine.subject_planes import extract_subject_planes, extract_subject_planes_batch  # noqa: E402


def test_cmyk_offset_gpu_regression():
    info = get_metal_info(ROOT)
    assert info.get("metal"), f"Metal GPU required: {info}"
    mc = get_metal_client(ROOT)
    w, h = 360, 640
    yy, xx = np.mgrid[0:h, 0:w]
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = np.clip(75 + xx * 145 // w, 0, 255)
    arr[:, :, 1] = np.clip(95 + yy * 125 // h, 0, 255)
    arr[:, :, 2] = np.clip(115 + (w - xx) * 105 // w, 0, 255)
    im = Image.fromarray(arr, mode="RGB").convert("RGBA")
    orig = arr.mean(axis=(0, 1))

    out, _ = mc.process_postfx(im, {"cmykOffset": 12.0})
    m = np.asarray(out.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))
    assert abs(m[1] - orig[1]) < 15.0 and abs(m[2] - orig[2]) < 15.0, f"G/B collapsed: {m}"

    out_i, _ = mc.process_postfx(im, {"cmykOffset": 12.0, "invertAmount": 1.0})
    mi = np.asarray(out_i.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))
    for c in range(3):
        assert abs(mi[c] - (255.0 - orig[c])) < 20.0, f"invert+cmyk channel {c} mismatch: {mi}"
    print("[PASS] 1. Metal GPU cmykOffset regression (no red collapse, with/without invert)")


def test_color_decontamination_removes_bg_fringe():
    # Pure red foreground (220, 20, 20) over pure green forest background (20, 200, 30)
    h, w = 128, 128
    alpha = np.zeros((h, w), dtype=np.float32)
    alpha[32:96, 32:96] = 1.0
    # 4-pixel semi-transparent fringe at alpha=0.45
    alpha[28:32, 32:96] = 0.45
    fg_true = np.array([220, 20, 20], dtype=np.float32)
    bg_true = np.array([20, 200, 30], dtype=np.float32)
    comp = (alpha[:, :, None] * fg_true + (1.0 - alpha[:, :, None]) * bg_true).astype(np.uint8)
    clean, stats = decontaminate_foreground(comp, alpha)
    assert stats["edgePixels"] == 4 * 64
    before_g = float(comp[28:32, 32:96, 1].mean())
    after_g = float(clean[28:32, 32:96, 1].mean())
    assert after_g < before_g - 50.0, f"Green fringe not removed: before={before_g:.1f}, after={after_g:.1f}"
    print(f"[PASS] 2. Color decontamination removed green fringe ({before_g:.1f} -> {after_g:.1f})")


def test_neural_matting_inpaint_cache_and_teardown():
    real_photo = Path("/Users/ianropke/Downloads/vandretur/IMG_3239.JPG")
    assert real_photo.is_file(), f"Field-test photo missing: {real_photo}"
    assert model_fingerprint("matting") is not None, "BiRefNet-V2_lite FP16 ONNX model missing"
    assert model_fingerprint("inpaint") is not None, "LaMa opset 17 ONNX model missing"

    with tempfile.TemporaryDirectory() as td:
        b1 = extract_subject_planes_batch(
            [real_photo], cache_dir=td, quality="high", enable_depth=False,
            max_side_px=2160, inpaint_dilate_px=12, inpaint_shadow_pad_px=20,
        )
        m1 = b1["results"][str(real_photo.resolve())]
        assert m1["ok"] and not m1["cacheHit"]
        assert max(m1["width"], m1["height"]) <= 2160
        assert "birefnet_v2_lite_fp16" in m1["segmentBackend"]
        assert "lama_fp32" in m1["inpaintBackend"]
        assert m1["cacheVersion"] == "subject_planes/2.0"

        # Shadow between legs on IMG_3239.JPG must NOT be included (Apple Vision had 0.5880)
        mask_arr = np.asarray(Image.open(m1["maskPath"]).convert("L"))
        mh, mw = mask_arr.shape
        shadow_zone = mask_arr[int(mh * 0.88):int(mh * 0.99), int(mw * 0.56):int(mw * 0.78)]
        assert float((shadow_zone > 96).mean()) < 0.12, f"Shadow leaked into mask: {(shadow_zone > 96).mean():.3f}"

        # Cache hit on identical call
        b2 = extract_subject_planes_batch(
            [real_photo], cache_dir=td, quality="high", enable_depth=False,
            max_side_px=2160, inpaint_dilate_px=12, inpaint_shadow_pad_px=20,
        )
        assert b2["results"][str(real_photo.resolve())]["cacheHit"] is True

        # Different quality -> distinct cache key
        m_fast = extract_subject_planes(real_photo, cache_dir=td, quality="fast", enable_depth=False)
        assert m_fast["cacheKey"] != m1["cacheKey"]
        assert m_fast["inpaintBackend"] == "pyramid"

        # Zero lingering neural_planes subprocesses
        ps = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True, check=True).stdout
        assert "engine.neural_planes" not in ps, "Lingering neural_planes subprocess detected!"
    print(f"[PASS] 3. BiRefNet-V2 + LaMa isolated subprocesses, pre-scale={m1['width']}x{m1['height']}, shadow={(shadow_zone > 96).mean():.3f}, 0 lingering")


def test_target_layer_pixel_sort_and_parallax_safety():
    # Edge randomness changes pixel_sort output organically vs deterministic 0%
    h, w = 160, 240
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    wave = 0.5 + 0.45 * np.sin(xx * 0.18 + yy * 0.05) * np.cos(xx * 0.07)
    arr[:, :, 0] = np.clip(wave * 240.0, 0, 255).astype(np.uint8)
    arr[:, :, 1] = np.clip((1.0 - wave) * 210.0, 0, 255).astype(np.uint8)
    arr[:, :, 2] = 140
    im = Image.fromarray(arr, mode="RGB").convert("RGBA")
    s0 = apply_pixel_sort(im, threshold_low=0.25, threshold_high=0.80, axis="x", edge_randomness_pct=0.0, seed=42)
    s35 = apply_pixel_sort(im, threshold_low=0.25, threshold_high=0.80, axis="x", edge_randomness_pct=35.0, seed=42)
    diff = float(np.abs(np.asarray(s0, dtype=np.float32) - np.asarray(s35, dtype=np.float32)).mean())
    assert diff > 1.5, f"edge_randomness_pct had no effect (diff={diff:.2f})"

    # target_layer filtering inside apply_material_stack
    stack = [{"op": "pixel_sort", "target_layer": "inpainted_bg_only", "axis": "x"}]
    fg_untouched = apply_material_stack(im, stack, layer_role="fg")
    bg_sorted = apply_material_stack(im, stack, layer_role="bg")
    assert np.array_equal(np.asarray(fg_untouched), np.asarray(im))
    assert not np.array_equal(np.asarray(bg_sorted), np.asarray(im))

    # Parallax safety warnings
    safe_ok = evaluate_parallax_safety({"pan_x": 140, "scale_start": 1.12, "scale_end": 1.18}, has_subject_planes=True, W=1080)
    assert safe_ok["warnings"] == []
    safe_warn = evaluate_parallax_safety(
        {"pan_x": 280, "scale_start": 1.04, "scale_end": 1.08},
        has_subject_planes=True,
        scene_tags=["perspective_grid"],
        W=1080,
    )
    assert len(safe_warn["warnings"]) == 3
    print("[PASS] 4. target_layer routing, pixel_sort edge_randomness_pct & 2.5D parallax safety")


if __name__ == "__main__":
    test_cmyk_offset_gpu_regression()
    test_color_decontamination_removes_bg_fringe()
    test_neural_matting_inpaint_cache_and_teardown()
    test_target_layer_pixel_sort_and_parallax_safety()
    print("\nALL CELSTUDIO v11.0 NEURAL MATTING, INPAINT & LAYER-MATERIAL TESTS PASSED!")
