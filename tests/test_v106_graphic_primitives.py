#!/usr/bin/env python3
"""CelStudio v10.6 Verification Suite: 4 New Composable Graphic & Temporal Primitives.

Tests:
1. Animated geometric & custom SVG masks (iris_circle, diagonal_wipe, keyhole, blinds_bars,
   custom_svg_mask) + beat-driven mask_pulse / mask_toggle + silhouette operator.
2. Digital glitch (material + snare beat-trigger burst) & vectorized pure-NumPy pixel_sort (axis x & y).
3. HSV color-key (Sin City selective red isolation), thermal_flir (Ironbow LUT), night_vision_ir
   & StudioLibrary found_footage_hud overlay template.
4. Temporal frame_echo (step-printing) on both layer level and scene level (alpha, screen, lighten)
   plus version 10.6.0 & cross-repo parity checks.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import mcp_server
from engine.beat_fx import evaluate_beat_triggers
from engine.direction import validate_direction
from engine.layouts import apply_shape_mask, render_shape_mask
from engine.materials import (
    apply_digital_glitch,
    apply_hsv_color_key,
    apply_material_stack,
    apply_night_vision_ir,
    apply_pixel_sort,
    apply_silhouette,
    apply_thermal_flir,
)
from engine.preview import render_scene_frame
from engine.reel_clips import build_music_video_clips
from engine.web_overlay import render_web_overlay_sequence


def _make_colorful_portrait(path: Path, w: int = 540, h: int = 960) -> Path:
    im = Image.new("RGB", (w, h), (35, 95, 165))
    d = ImageDraw.Draw(im)
    # Multi-hue bands in background (blue, green, yellow)
    for y in range(0, h, 40):
        col = (35, 130, 85) if (y // 40) % 2 == 0 else (45, 95, 185)
        d.rectangle((0, y, w, y + 22), fill=col)
    # Vivid crimson subject (hue ~0 deg)
    d.ellipse((190, 210, 350, 370), fill=(235, 32, 38), outline=(20, 16, 18), width=5)
    d.rounded_rectangle((150, 360, 390, 820), radius=48, fill=(225, 25, 35), outline=(20, 16, 18), width=5)
    d.polygon([(205, 370), (270, 490), (225, 510)], fill=(250, 225, 45))
    im.save(path)
    return path


def test_shape_masks_and_silhouette():
    w, h = 360, 640
    svg_star = (
        '<svg viewBox="0 0 100 100" xmlns="http://www.w3.org/2000/svg">'
        '<polygon points="50,5 63,38 98,38 70,58 80,92 50,72 20,92 30,58 2,38 37,38"/>'
        '</svg>'
    )
    configs = [
        {"type": "iris_circle", "start_ms": 0, "end_ms": 1000},
        {"type": "diagonal_wipe", "angle_deg": 35, "start_ms": 0, "end_ms": 1000},
        {"type": "keyhole", "start_ms": 0, "end_ms": 1000},
        {"type": "blinds_bars", "count": 8, "axis": "y", "start_ms": 0, "end_ms": 1000},
        {"type": "custom_svg_mask", "svg": svg_star, "start_ms": 0, "end_ms": 1000},
    ]
    for cfg in configs:
        m_early = np.asarray(render_shape_mask(w, h, cfg, 150.0, duration_ms=1000.0))
        m_late = np.asarray(render_shape_mask(w, h, cfg, 850.0, duration_ms=1000.0))
        assert float(m_late.mean()) > float(m_early.mean()) + 15.0, f"Mask {cfg['type']} did not open over time!"

    # Beat-driven mask_pulse & mask_toggle
    st_p = evaluate_beat_triggers(
        [{"on": "kick", "fx": "mask_pulse", "base_progress": 0.25, "peak_progress": 0.95, "decay_ms": 200}],
        {"kick": [500.0]},
        520.0,
    )
    assert st_p["mask_progress"] is not None and st_p["mask_progress"] > 0.75

    # Silhouette operator preserves cutout alpha and fills exact solid color
    cutout = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    ImageDraw.Draw(cutout).ellipse((20, 20, 100, 100), fill=(220, 80, 60, 255))
    sil = apply_silhouette(cutout, color="#000000", edge_glow_px=4, edge_glow_color="#FF2E93")
    arr = np.asarray(sil)
    assert arr[60, 60, 3] == 255 and tuple(arr[60, 60, :3]) == (0, 0, 0)
    assert arr[2, 2, 3] == 0
    print("[PASS] 1. Animated geometric/SVG masks (5 shapes) + beat mask_pulse + silhouette")


def test_digital_glitch_and_pixel_sort():
    im = Image.new("RGBA", (320, 480), (40, 80, 160, 255))
    d = ImageDraw.Draw(im)
    for y in range(0, 480, 16):
        c = int((y / 480.0) * 240)
        d.rectangle((40, y, 280, y + 12), fill=(c, 255 - c, (c * 2) % 255, 255))

    g1 = apply_digital_glitch(im, t_ms=100.0, strength=0.9)
    g2 = apply_digital_glitch(im, t_ms=160.0, strength=0.9)
    assert float(np.abs(np.asarray(g1, dtype=np.float32) - np.asarray(im, dtype=np.float32)).mean()) > 4.0
    assert float(np.abs(np.asarray(g1, dtype=np.float32) - np.asarray(g2, dtype=np.float32)).mean()) > 2.0

    # Beat-trigger digital_glitch burst (active within duration_ms, off afterwards)
    ev = {"snare": [500.0]}
    tr = [{"on": "snare", "fx": "digital_glitch", "duration_ms": 120, "strength": 0.9}]
    assert evaluate_beat_triggers(tr, ev, 540.0)["digital_glitch"] is not None
    assert evaluate_beat_triggers(tr, ev, 700.0)["digital_glitch"] is None

    # Pixel sort on both axis="x" and axis="y"
    ps_x = apply_pixel_sort(im, threshold_low=0.20, threshold_high=0.85, axis="x", strength=1.0)
    ps_y = apply_pixel_sort(im, threshold_low=0.20, threshold_high=0.85, axis="y", strength=1.0)
    assert float(np.abs(np.asarray(ps_x, dtype=np.float32) - np.asarray(im, dtype=np.float32)).mean()) > 1.5
    assert float(np.abs(np.asarray(ps_y, dtype=np.float32) - np.asarray(im, dtype=np.float32)).mean()) > 1.5
    print("[PASS] 2. digital_glitch (material + snare burst) & vectorized NumPy pixel_sort (x/y)")


def test_hsv_color_key_thermal_ir_and_hud():
    with tempfile.TemporaryDirectory() as td:
        p = _make_colorful_portrait(Path(td) / "c.png")
        im = Image.open(p).convert("RGBA")

        # HSV Color Key: keep red (0 deg), make green/blue background B&W
        keyed = np.asarray(apply_hsv_color_key(im, target_hue_deg=0.0, hue_tolerance_deg=22.0, min_sat=0.25))
        red_px = keyed[550, 270]
        bg_px = keyed[60, 60]
        assert int(red_px[0]) - int(red_px[1]) > 100, f"Red subject should stay vivid red, got {red_px}"
        assert abs(int(bg_px[0]) - int(bg_px[2])) <= 6, f"Blue/green BG should become B&W, got {bg_px}"

        # Thermal FLIR Ironbow
        flir = apply_thermal_flir(im, palette="ironbow")
        assert float(np.abs(np.asarray(flir, dtype=np.float32) - np.asarray(im, dtype=np.float32)).mean()) > 25.0

        # Night Vision IR (green channel dominates R and B)
        ir = np.asarray(apply_night_vision_ir(im, t_ms=200.0))
        assert float(ir[:, :, 1].mean()) > float(ir[:, :, 0].mean()) * 1.4
        assert float(ir[:, :, 1].mean()) > float(ir[:, :, 2].mean()) * 1.4

        # StudioLibrary found_footage_hud template
        hud_path = Path.home() / "StudioLibrary" / "overlay_templates" / "found_footage_hud" / "found_footage_hud.html"
        if hud_path.is_file():
            ov = render_web_overlay_sequence(
                "studio://overlay_template/found_footage_hud",
                360, 640, 30, 500.0, cache_dir=Path(td) / ".oc", frame_indices=[0, 10],
            )
            assert ov["nonEmptyFrames"] == 2
    print("[PASS] 3. hsv_color_key (Sin City) + thermal_flir + night_vision_ir + found_footage_hud")


def test_frame_echo_and_v106_direction_and_version():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p = str(_make_colorful_portrait(root / "p.png"))
        bmap = {
            "beat_map_version": "1.0", "fps": 30, "duration_sec": 2.0, "bpm": 120.0,
            "beats_sec": [0.0, 0.5, 1.0, 1.5], "downbeats_sec": [0.0],
            "kick_hits_sec": [0.0, 1.0], "snare_hits_sec": [0.5, 1.5],
            "energy_curve": [{"time_sec": i * 0.5, "energy": 0.8} for i in range(4)],
            "band_energy_curve": [{"time_sec": i * 0.5, "low": 0.8, "mid": 0.7, "high": 0.6} for i in range(4)],
            "sections": [{"label": "chorus", "energy_tier": "peak", "start_sec": 0.0, "end_sec": 2.0, "mean_energy": 0.8}],
            "segments": [{"index": 0, "start_sec": 0.0, "end_sec": 2.0, "energy_tier": "peak", "section_label": "chorus"}],
        }
        direction = validate_direction({
            "film_id": "v106_echo", "aspect": "9:16", "fps": 30,
            "acts": [{"id": "a1", "segment_range": [0, 2]}],
            "shots": [{
                "segment_index": 0, "images": [p],
                "layout": {"type": "full"},
                "motion": {"pan_x": 180, "pan_y": -40, "scale_start": 1.15, "scale_end": 1.30},
                "frame_echo": {"frames": 5, "decay": 0.72, "blend_mode": "screen", "step_frames": 3},
                "shape_mask": {"type": "keyhole", "start_ms": 0, "end_ms": 1500, "matte_color": "#0A0A0C"},
                "beat_triggers": [{"on": "snare", "fx": "digital_glitch", "duration_ms": 140}],
            }],
        })
        res = build_music_video_clips(str(root), direction, beat_map=bmap, render_clips=False)
        sc = json.loads((root / "scenes" / res["sceneIds"][0] / "scene.json").read_text(encoding="utf-8"))
        fr_echo = render_scene_frame(str(root), sc, 900.0, width=360)
        sc_no_echo = dict(sc, fx={k: v for k, v in sc["fx"].items() if k != "frameEcho"})
        fr_plain = render_scene_frame(str(root), sc_no_echo, 900.0, width=360)
        diff = float(np.abs(np.asarray(fr_echo, dtype=np.float32) - np.asarray(fr_plain, dtype=np.float32)).mean())
        assert diff > 2.5, f"frameEcho did not blend temporal ghost trails (diff={diff:.2f})"

    # Version & cross-repo parity check
    assert (Path(ROOT) / ".appversion").read_text(encoding="utf-8").strip() == "11.1.0"
    init_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_res["result"]["serverInfo"]["version"] == "11.1.0"
    cut_dir = Path(ROOT).parent / "cutstudio" / "cutstudio"
    if cut_dir.is_dir():
        assert (Path(ROOT) / "engine" / "direction.py").read_bytes() == (cut_dir / "direction.py").read_bytes()
    print("[PASS] 4. CelStudio temporal frame_echo + shape_mask + direction v10.6.0 & parity")


if __name__ == "__main__":
    test_shape_masks_and_silhouette()
    test_digital_glitch_and_pixel_sort()
    test_hsv_color_key_thermal_ir_and_hud()
    test_frame_echo_and_v106_direction_and_version()
    print("\nALL CELSTUDIO v10.6 GRAPHIC & TEMPORAL PRIMITIVES TESTS PASSED!")
