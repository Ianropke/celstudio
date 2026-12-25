#!/usr/bin/env python3
"""CelStudio v11.2.0 Acceptance Suite (Milestone 2): Hybrid Compositing & visual_glue.

Covers black-box Milestone 2 requirements:
1. direction.validate_direction & resolve_shot_plan: source_type ('photo'|'video'|'blender_3d'),
   trim_start_sec / trim_end_sec (rejects trim_end <= trim_start), keep_source_audio,
   overlay_layers (2D transform keyframes, z_band, blend_mode, easing), visual_glue
   (target_fps, grain_amount, grade_preset in none|film_warm|cool_slate|mono_soft).
2. End-to-end hybrid render: real moving video (IMG_8045.MP4 when present, else synthetic MP4)
   + real Blender 5.3 RGBA overlay (cel_3d_typography) + RGBA cutout/PNG sequence with
   t_start -> t_end keyframe animation (scale, rotation_deg, opacity), verifying alpha
   preservation, motion between start and end frames, and 0 leftover processes.
3. visual_glue: film_warm / cool_slate / mono_soft + grain_amount + target_fps alter the
   hybrid composite cleanly while leaving post_grade_layers (webOverlay accent hex) untinted,
   and proxy_fast=True under render_profile='proxy' skips heavy grain.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.beats import build_beat_map  # noqa: E402
from engine.compositor import apply_visual_glue  # noqa: E402
from engine.direction import resolve_shot_plan, validate_direction  # noqa: E402
from engine.preview import render_film_mp4, render_scene_frame  # noqa: E402
from engine.reel_clips import build_music_video_clips  # noqa: E402

REAL_MOVING_MP4 = Path("/Users/ianropke/CelStudio/raw-media/2026-inbox/batch_07/IMG_8045.MP4")


def _assert_zero_subprocs() -> None:
    ps = subprocess.run(["ps", "-axo", "comm=,args="], capture_output=True, text=True, check=True).stdout
    ling_bl = [ln for ln in ps.splitlines() if "/Blender " in ln and " -b " in ln]
    ling_ch = [ln for ln in ps.splitlines() if "studio_cdp_" in ln and "Google Chrome" in ln]
    assert not ling_bl, f"Lingering headless Blender process(es): {ling_bl}"
    assert not ling_ch, f"Lingering headless Chrome process(es): {ling_ch}"


def _make_moving_mp4(path: Path, w: int = 540, h: int = 960, fps: int = 30, dur_sec: float = 2.0) -> Path:
    n_frames = max(2, int(round(fps * dur_sec)))
    proc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p", str(path),
        ],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    for fi in range(n_frames):
        im = Image.new("RGB", (w, h), (35, 55, 85))
        d = ImageDraw.Draw(im)
        x = int((fi / max(1, n_frames - 1)) * (w - 140))
        d.rectangle((x, 220, x + 140, 740), fill=(210, 140, 60))
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0
    return path


def _make_rgba_cutout(path: Path, color: tuple[int, int, int, int] = (230, 50, 80, 255)) -> Path:
    im = Image.new("RGBA", (240, 240), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((20, 20, 220, 220), radius=36, fill=color, outline=(255, 255, 255, 255), width=6)
    im.save(path)
    return path


def _make_png_seq(seq_dir: Path, count: int = 4) -> Path:
    seq_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(count):
        im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        offset = idx * 14
        d.ellipse((30 + offset, 40, 130 + offset, 140), fill=(60, 210, 230, 255))
        im.save(seq_dir / f"frame_{idx:04d}.png")
    return seq_dir


def _make_wav(path: Path, dur: float = 2.0, sr: int = 22050) -> Path:
    n = int(sr * dur)
    sig = np.zeros(n, dtype=np.float32)
    for b in range(int(dur * 2)):
        i0 = int(b * 0.5 * sr)
        L = min(int(0.1 * sr), n - i0)
        tt = np.arange(L, dtype=np.float32) / sr
        sig[i0 : i0 + L] += 0.8 * np.sin(2.0 * math.pi * 65.0 * tt) * np.exp(-tt * 28.0)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_direction_v2_hybrid_and_visual_glue_validation() -> None:
    doc = {
        "direction_version": "2.0",
        "film_id": "hybrid_val",
        "aspect": "9:16",
        "fps": 24,
        "visual_glue": {"target_fps": 12, "grain_amount": 0.25, "grade_preset": "film_warm"},
        "acts": [{"id": "a1", "segment_range": [0, 1]}],
        "events": {
            "s01": {
                "act_id": "a1",
                "source_type": "video",
                "source_video": "/tmp/clip.mp4",
                "trim_start_sec": 0.3,
                "trim_end_sec": 1.8,
                "keep_source_audio": True,
                "layout": {"type": "full"},
                "overlay_layers": [
                    {
                        "id": "ov_3d",
                        "source_type": "blender_3d",
                        "blender_3d": {"template": "cel_3d_typography", "params": {"y_ratio": 0.36}},
                        "z_band": "over_subject",
                        "blend_mode": "normal",
                        "t_start": 0.0,
                        "t_end": 1.0,
                        "easing": "ease_out",
                        "transform_start": {"x": 0.5, "y": 0.36, "scale": 0.8, "rotation_deg": -10.0, "opacity": 0.5},
                        "transform_end": {"x": 0.5, "y": 0.34, "scale": 1.0, "rotation_deg": 0.0, "opacity": 1.0},
                    },
                    {
                        "id": "ov_cutout",
                        "source_type": "rgba_cutout",
                        "path": "/tmp/cutout.png",
                        "z_band": "hud",
                        "keyframes": [
                            {"t_sec": 0.0, "x": 0.5, "y": 0.60, "scale": 0.7, "rotation_deg": 0.0, "opacity": 0.4, "ease": "linear"},
                            {"t_sec": 1.0, "x": 0.5, "y": 0.60, "scale": 1.1, "rotation_deg": 12.0, "opacity": 1.0, "ease": "ease_out"},
                        ],
                    },
                ],
            }
        },
        "event_order": ["s01"],
    }
    val = validate_direction(doc)
    assert val["visual_glue"] == {"target_fps": 12.0, "grain_amount": 0.25, "grade_preset": "film_warm"} or (
        val["visual_glue"]["grade_preset"] == "film_warm" and abs(val["visual_glue"]["grain_amount"] - 0.25) < 1e-6
    )
    ev = val["events"]["s01"]
    assert ev["source_type"] == "video"
    assert abs(ev["trim_start_sec"] - 0.3) < 1e-6 and abs(ev["trim_end_sec"] - 1.8) < 1e-6
    assert ev["keep_source_audio"] is True
    assert len(ev["overlay_layers"]) == 2

    bmap = {"bpm": 120.0, "segments": [{"start_sec": 0.0, "end_sec": 1.5, "energy_tier": "rising", "section_label": "intro"}]}
    plan = resolve_shot_plan(val, bmap)
    assert plan[0]["source_type"] == "video"
    assert plan[0]["source_video"] == "/tmp/clip.mp4"
    assert abs(plan[0]["trim_start_sec"] - 0.3) < 1e-6
    assert abs(plan[0]["trim_end_sec"] - 1.8) < 1e-6
    assert plan[0]["keep_source_audio"] is True
    assert len(plan[0]["overlay_layers"]) == 2

    # Invalid cases must raise ValueError
    invalid_cases = [
        # trim_end <= trim_start
        {**doc, "events": {"s01": {**doc["events"]["s01"], "trim_start_sec": 1.5, "trim_end_sec": 1.0}}},
        # bad source_type
        {**doc, "events": {"s01": {**doc["events"]["s01"], "source_type": "mesh_obj"}}},
        # bad grade_preset
        {**doc, "visual_glue": {"grade_preset": "neon_cyberpunk", "grain_amount": 0.1}},
        # bad grain_amount > 1.0
        {**doc, "visual_glue": {"grade_preset": "film_warm", "grain_amount": 1.5}},
        # bad target_fps > 30
        {**doc, "visual_glue": {"grade_preset": "film_warm", "target_fps": 60}},
    ]
    for bad in invalid_cases:
        try:
            validate_direction(bad)
            raise AssertionError(f"Expected ValueError for invalid direction: {bad}")
        except ValueError:
            pass

    print("[PASS] 1. direction v2.0 hybrid source_type, trim, overlay_layers & visual_glue validation")


def test_hybrid_video_blender_rgba_and_cutout_animation() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vid = REAL_MOVING_MP4 if REAL_MOVING_MP4.is_file() else _make_moving_mp4(root / "moving.mp4")
        cutout = _make_rgba_cutout(root / "cutout.png", color=(235, 45, 75, 255))
        seq_dir = _make_png_seq(root / "png_seq")
        wav = _make_wav(root / "beat.wav", dur=2.0)
        bmap = build_beat_map(wav, target_bpm=120.0, auto_anchor=False, max_duration_sec=2.0)
        bmap["segments"] = [{"start_sec": 0.0, "end_sec": 1.0, "energy_tier": "peak", "section_label": "drop"}]

        direction = {
            "direction_version": "2.0",
            "film_id": "hybrid_comp_test",
            "aspect": "9:16",
            "fps": 24,
            "handle_pre_ms": 0,
            "handle_post_ms": 0,
            "visual_glue": {"target_fps": 24, "grain_amount": 0.0, "grade_preset": "none"},
            "acts": [{"id": "a1", "segment_range": [0, 1]}],
            "events": {
                "s01": {
                    "act_id": "a1",
                    "source_type": "video",
                    "source_video": str(vid),
                    "trim_start_sec": 0.25,
                    "trim_end_sec": 1.25,
                    "layout": {"type": "full"},
                    "overlay_layers": [
                        {
                            "id": "ov_3d",
                            "source_type": "blender_3d",
                            "blender_3d": {
                                "template": "cel_3d_typography",
                                "params": {"font_family": "DIN Condensed Bold", "accent_color": "#FF3B30", "y_ratio": 0.30, "samples": 4},
                            },
                            "z_band": "over_subject",
                            "t_start": 0.0,
                            "t_end": 1.0,
                        },
                        {
                            "id": "ov_cutout",
                            "source_type": "rgba_cutout",
                            "path": str(cutout),
                            "z_band": "hud",
                            "t_start": 0.0,
                            "t_end": 1.0,
                            "easing": "ease_out",
                            "transform_start": {"x": 0.30, "y": 0.62, "scale": 0.6, "rotation_deg": -25.0, "opacity": 0.35},
                            "transform_end": {"x": 0.70, "y": 0.62, "scale": 1.15, "rotation_deg": 20.0, "opacity": 1.0},
                        },
                        {
                            "id": "ov_seq",
                            "source_type": "png_sequence",
                            "path": str(seq_dir),
                            "z_band": "over_subject",
                            "t_start": 0.0,
                            "t_end": 1.0,
                            "transform_start": {"x": 0.50, "y": 0.72, "scale": 0.9, "rotation_deg": 0.0, "opacity": 0.9},
                            "transform_end": {"x": 0.50, "y": 0.72, "scale": 0.9, "rotation_deg": 0.0, "opacity": 0.9},
                        },
                    ],
                }
            },
            "event_order": ["s01"],
        }

        res = build_music_video_clips(
            str(root),
            direction,
            beat_map=bmap,
            render_clips=True,
            render_profile="proxy",
            workers=1,
        )
        assert res["ok"] and res["clipCount"] == 1
        mf = json.loads(Path(res["manifestPath"]).read_text(encoding="utf-8"))
        sc_path = root / "scenes" / mf["clips"][0]["scene_id"] / "scene.json"
        sc = json.loads(sc_path.read_text(encoding="utf-8"))

        # Render start and end frames via render_scene_frame at 540px width
        im_start = np.asarray(render_scene_frame(str(root), sc, 50.0, width=540, gpu_accel=False), dtype=np.int16)
        im_end = np.asarray(render_scene_frame(str(root), sc, 900.0, width=540, gpu_accel=False), dtype=np.int16)

        # Verify strong visible animation/motion between start and end frames
        diff = float(np.abs(im_end - im_start).mean())
        assert diff > 2.5, f"Expected hybrid video + overlay motion between start and end, mean diff={diff:.2f}"

        # Verify alpha transparency preserved around cutout/3D overlay (background video not wiped to flat black)
        top_strip = im_end[20:100, 40:500]
        assert float(top_strip.std()) > 1.0 or float(top_strip.mean()) > 10.0

        # Verify bright red/pink cutout moved toward right side (x~0.70) at end frame
        right_patch = im_end[int(0.54 * 960) : int(0.70 * 960), int(0.60 * 540) : int(0.80 * 540)]
        red_dom = right_patch[:, :, 0] - np.maximum(right_patch[:, :, 1], right_patch[:, :, 2])
        assert int(np.count_nonzero(red_dom > 80)) > 200, "Expected animated RGBA cutout on right side at t_end"

    _assert_zero_subprocs()
    print("[PASS] 2. Hybrid real video + Blender 5.3 RGBA + PNG seq + animated RGBA cutout (alpha & motion verified)")


def test_visual_glue_presets_grain_target_fps_and_post_grade_hex() -> None:
    # 1) Direct apply_visual_glue checks
    base_rgb = Image.new("RGB", (240, 320), (110, 120, 130))
    warm = np.asarray(apply_visual_glue(base_rgb, 100.0, {"grade_preset": "film_warm", "grain_amount": 0.0}), dtype=np.float32)
    cool = np.asarray(apply_visual_glue(base_rgb, 100.0, {"grade_preset": "cool_slate", "grain_amount": 0.0}), dtype=np.float32)
    mono = np.asarray(apply_visual_glue(Image.new("RGB", (240, 320), (200, 90, 50)), 100.0, {"grade_preset": "mono_soft", "grain_amount": 0.0}), dtype=np.float32)
    assert float(warm[:, :, 0].mean() - warm[:, :, 2].mean()) > float(cool[:, :, 0].mean() - cool[:, :, 2].mean()) + 10.0
    assert float(cool[:, :, 2].mean() - cool[:, :, 0].mean()) > 0.0
    assert float(np.abs(mono[:, :, 0] - mono[:, :, 1]).max()) < 6.0

    # Grain increases variance in master vs proxy_fast=True
    grain_master = np.asarray(apply_visual_glue(base_rgb, 100.0, {"grade_preset": "film_warm", "grain_amount": 0.6}, proxy_fast=False), dtype=np.float32)
    grain_proxy = np.asarray(apply_visual_glue(base_rgb, 100.0, {"grade_preset": "film_warm", "grain_amount": 0.6}, proxy_fast=True), dtype=np.float32)
    assert float(grain_master.std()) > float(grain_proxy.std()) + 1.5

    # 2) Post-grade hex preservation + target_fps cadence inside SceneRenderer
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        vid = _make_moving_mp4(root / "v.mp4", w=360, h=640, fps=24, dur_sec=1.2)
        sc = {
            "id": "glue_hex",
            "width": 540,
            "height": 960,
            "fps": 24,
            "durationMs": 1000,
            "fx": {
                "visualGlue": {"target_fps": 12, "grain_amount": 0.35, "grade_preset": "film_warm"},
            },
            "layers": [
                {
                    "id": "vid",
                    "type": "video",
                    "file": str(vid),
                    "fit": "cover",
                    "targetW": 540,
                    "targetH": 960,
                    "videoFps": 24,
                    "visible": True,
                    "keyframes": [{"tMs": 0, "x": 270, "y": 480, "scale": 1.0, "rot": 0.0, "opacity": 1.0}],
                },
                {
                    "id": "ov",
                    "type": "webOverlay",
                    "template": "builtin://editorial_callout",
                    "props": {
                        "kicker": "GLUE",
                        "title": "Hex Untinted",
                        "accentColor": "#E03A2E",
                        "solidAccentSwatch": True,
                        "staticAtStart": True,
                    },
                    "visible": True,
                    "inMs": 0,
                    "outMs": 1000,
                    "renderScale": 1,
                    "keyframes": [{"tMs": 0, "x": 270, "y": 480, "scale": 1.0, "rot": 0.0, "opacity": 1.0}],
                },
            ],
        }
        rendered = np.asarray(render_scene_frame(str(root), sc, 250.0, width=540, gpu_accel=False), dtype=np.int16)
        target_rgb = np.array([0xE0, 0x3A, 0x2E], dtype=np.int16)
        dists = np.max(np.abs(rendered - target_rgb), axis=2)
        assert int(dists.min()) <= 1 and int(np.count_nonzero(dists <= 1)) >= 40, (
            f"visual_glue shifted post_grade webOverlay accent hex! min_dist={int(dists.min())}"
        )

        # target_fps=12 quantization check (with grain=0): t=10ms and t=50ms fall in same 1/12s=83.3ms bucket
        sc_cadence = json.loads(json.dumps(sc))
        sc_cadence["fx"]["visualGlue"] = {"target_fps": 12, "grain_amount": 0.0, "grade_preset": "cool_slate"}
        sc_cadence["layers"] = [sc_cadence["layers"][0]]
        f_a = np.asarray(render_scene_frame(str(root), sc_cadence, 10.0, width=360, gpu_accel=False), dtype=np.int16)
        f_b = np.asarray(render_scene_frame(str(root), sc_cadence, 50.0, width=360, gpu_accel=False), dtype=np.int16)
        f_c = np.asarray(render_scene_frame(str(root), sc_cadence, 350.0, width=360, gpu_accel=False), dtype=np.int16)
        assert float(np.abs(f_a - f_b).mean()) < 1.0, "Frames in same 12fps bucket should match"
        assert float(np.abs(f_a - f_c).mean()) > 2.0, "Frames in different 12fps buckets should advance"

        # End-to-end proxy MP4 with visual_glue succeeds cleanly
        out_mp4 = root / "glue_proxy.mp4"
        rm = render_film_mp4(str(root), {"id": "f_glue", "fps": 24, "scenes": [sc]}, str(out_mp4), render_profile="proxy", strip_audio=True, workers=1)
        assert rm["ok"] and out_mp4.is_file()

    _assert_zero_subprocs()
    print("[PASS] 3. visual_glue (film_warm/cool_slate/mono_soft, grain, target_fps=12, proxy_fast, untinted post_grade hex)")


if __name__ == "__main__":
    test_direction_v2_hybrid_and_visual_glue_validation()
    test_hybrid_video_blender_rgba_and_cutout_animation()
    test_visual_glue_presets_grain_target_fps_and_post_grade_hex()
    print("\nALL CELSTUDIO v11.2.0 MILESTONE 2 HYBRID & VISUAL_GLUE TESTS PASSED!")
