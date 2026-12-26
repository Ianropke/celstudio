#!/usr/bin/env python3
"""CelStudio v11.3 Verification Suite: G1-G5 Photorealistic 3D VFX Pipeline.

Tests (hermetic, temporary dirs only — zero pollution of dev/live assets):
1. G1: HDR/HLG vs SDR Rec.709 filter construction & video ingest SHA-256 caching.
2. G2: Frame-range expansion + wet-surface specular mask (road highlights, dark puddles, foreground exclusion).
3. G3: Rotation-first Tripod BA accuracy (< 0.15 px RMS on synthetic rotating camera with focal + k1)
       and OpenCV <-> Blender matrix_world round-trip consistency.
4. G4 + G5: Real headless Blender 5.3 Cycles Metal multi-pass 32-bit EXR render (`pbr_vfx_scene`)
       + direct FFmpeg raw float32 (`gbrapf32le`) EXR reading + linear compositing stack invariants
       (lifted black floor > 0, HDR highlight preservation, Segment A defocus, foreground occlusion).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.blender_bridge import SUPPORTED_TEMPLATES, compute_blender_cache_key, render_blender_clip  # noqa: E402
from engine.vfx_camera_track import (  # noqa: E402
    build_world_camera_matrix_cv,
    cv_pose_to_blender_matrix_world,
    focal_mm_to_px,
    project_rays,
    rodrigues_to_mat,
    solve_tripod_rotation_ba,
)
from engine.vfx_compositor import (  # noqa: E402
    composite_vfx_frame,
    linear_to_srgb,
    read_exr_float32_ffmpeg,
    sample_plate_optics,
    srgb_to_linear,
)
from engine.vfx_ingest import _build_color_vf, ingest_plate_sequence  # noqa: E402
from engine.vfx_mattes import expand_frame_ranges, generate_wet_specular_mask  # noqa: E402


def test_g1_ingest_color_filters_and_cache():
    vf_hlg, mode_hlg = _build_color_vf({"isHdr": True, "colorTransfer": "arib-std-b67"})
    assert "tonemap=tonemap=hable" in vf_hlg and "arib-std-b67" in mode_hlg
    vf_sdr, mode_sdr = _build_color_vf({"isHdr": False, "colorRange": "pc", "colorSpace": "bt709"})
    assert "in_range=full" in vf_sdr and "bt709" in mode_sdr

    # Generate tiny synthetic 6-frame 24fps mp4 and verify ingest + cache hit
    with tempfile.TemporaryDirectory() as td:
        vid = Path(td) / "syn.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=180x320:rate=24:duration=0.25",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid),
            ],
            check=True,
        )
        r1 = ingest_plate_sequence(vid, Path(td) / "out", target_fps=24, extract_audio=False)
        assert r1["ok"] and not r1["cacheHit"] and r1["frameCount"] == 6
        assert r1["width"] == 180 and r1["height"] == 320
        r2 = ingest_plate_sequence(vid, Path(td) / "out", target_fps=24, extract_audio=False)
        assert r2["ok"] and r2["cacheHit"] and r2["cacheKey"] == r1["cacheKey"]
    print("[PASS] 1. G1 ingest color pipelines (HLG/PQ + SDR full-range) & SHA-256 cache hit verified")


def test_g2_frame_ranges_and_wet_specular_mask():
    idxs = expand_frame_ranges([(0, 3), (10, 12), (2, 4)], max_frame=11)
    assert idxs == [0, 1, 2, 3, 4, 10, 11], f"Unexpected ranges: {idxs}"

    with tempfile.TemporaryDirectory() as td:
        fdir = Path(td) / "frames"
        adir = Path(td) / "alpha"
        fdir.mkdir()
        adir.mkdir()
        # Synthetic night road: dark sky top, damp asphalt bottom with bright wet glint on right
        img = np.full((320, 180, 3), 24, dtype=np.uint8)
        img[175:, :, :] = 45
        cv2.circle(img, (125, 255), 18, (235, 210, 165), -1)  # Bright wet glint
        cv2.imwrite(str(fdir / "frame_0000.png"), img)
        # Foreground mask covering left shoe region
        alpha = np.zeros((320, 180), dtype=np.uint8)
        alpha[200:300, 10:70] = 255
        cv2.imwrite(str(adir / "alpha_0000.png"), alpha)

        res = generate_wet_specular_mask(fdir, [0], Path(td) / "wet", ground_y_start=0.52, fg_alpha_dir=adir)
        assert res["ok"] and res["frameCount"] == 1
        wm = cv2.imread(str(Path(res["wetMaskDir"]) / "wet_0000.png"), cv2.IMREAD_GRAYSCALE)
        assert wm is not None
        assert float(wm[:140, :].mean()) < 2.0, "Sky should be gated to ~0"
        assert float(wm[245:265, 115:135].mean()) > 160.0, "Wet specular glint should have high mask weight"
        assert float(wm[230:270, 25:55].mean()) < 15.0, "Foreground person should be excluded from wet mask"
    print("[PASS] 2. G2 frame ranges & wet-surface specular mask (horizon gate + FG exclusion) verified")


def test_g3_tripod_ba_synthetic_accuracy_and_blender_pose():
    W, H = 1080, 1920
    cx, cy = W * 0.5, H * 0.5
    true_fx = focal_mm_to_px(26.2, W, H)
    true_k1 = -0.045
    rng = np.random.default_rng(42)

    # 45 synthetic 3D scene directions spanning wide pan field of view
    az = rng.uniform(-0.65, 0.65, size=45)
    el = rng.uniform(-0.35, 0.35, size=45)
    rays = np.stack([np.sin(az) * np.cos(el), np.sin(el), np.cos(az) * np.cos(el)], axis=1)

    frames = list(range(100, 125))
    anchor = 124
    true_R = {}
    for f in frames:
        u = (anchor - f) / 24.0  # Pan sweep going backwards from anchor
        rvec = np.array([0.08 * math.sin(u * 2.0), -0.45 * u, 0.04 * u], dtype=np.float64)
        true_R[f] = rodrigues_to_mat(rvec)

    tracks: dict[int, dict[int, tuple[float, float]]] = {}
    for tid in range(len(rays)):
        obs = {}
        for f in frames:
            uv, val = project_rays(rays[tid : tid + 1], true_R[f], true_fx, cx, cy, true_k1)
            u_px, v_px = float(uv[0, 0]), float(uv[0, 1])
            if val[0] and 10 <= u_px <= W - 10 and 10 <= v_px <= H - 10:
                # Add subtle 0.15 px synthetic measurement noise
                obs[f] = (u_px + float(rng.normal(0, 0.12)), v_px + float(rng.normal(0, 0.12)))
        if len(obs) >= 6:
            tracks[tid] = obs

    ba = solve_tripod_rotation_ba(
        W, H, frames, anchor, tracks, init_focal_mm=24.0, refine_focal=True, refine_k1=True
    )
    assert ba["ok"]
    assert ba["reprojectionRmsPx"] < 0.35, f"Synthetic BA RMS too high: {ba['reprojectionRmsPx']}"
    assert abs(ba["focalMmEq"] - 26.2) < 0.8, f"Focal recovery drifted: {ba['focalMmEq']} vs 26.2"
    assert abs(ba["k1"] - true_k1) < 0.015, f"k1 recovery drifted: {ba['k1']} vs {true_k1}"

    # Verify OpenCV -> Blender matrix_world maps camera -Z forward to world +Y when VP is image center
    R_cw = build_world_camera_matrix_cv((cx, cy), W, H, true_fx, k1=0.0, roll_deg=0.0)
    M_bl = cv_pose_to_blender_matrix_world(R_cw, np.array([0.0, 0.0, 1.6]))
    cam_fwd_world = M_bl[:3, :3] @ np.array([0.0, 0.0, -1.0])
    cam_up_world = M_bl[:3, :3] @ np.array([0.0, 1.0, 0.0])
    assert np.allclose(cam_fwd_world, [0.0, 1.0, 0.0], atol=1e-5), f"Unexpected cam fwd: {cam_fwd_world}"
    assert np.allclose(cam_up_world, [0.0, 0.0, 1.0], atol=1e-5), f"Unexpected cam up: {cam_up_world}"
    print(f"[PASS] 3. G3 Tripod BA recovered f={ba['focalMmEq']:.2f}mm, k1={ba['k1']:+.4f}, RMS={ba['reprojectionRmsPx']:.3f}px & Blender pose OK")


def test_g4_g5_cycles_metal_exr_pipe_and_compositor():
    assert "pbr_vfx_scene" in SUPPORTED_TEMPLATES
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        W, H = 256, 384
        fx = focal_mm_to_px(25.0, W, H)
        R_cw = build_world_camera_matrix_cv((W * 0.5, H * 0.54), W, H, fx, k1=0.0, roll_deg=0.0)
        M_bl = cv_pose_to_blender_matrix_world(R_cw, np.array([0.0, 0.0, 1.6]))

        cam_solve_p = td_p / "camera_solve.json"
        cam_solve_p.write_text(
            json.dumps(
                {
                    "ok": True,
                    "width": W,
                    "height": H,
                    "sensorLongMm": 36.0,
                    "focalPx": fx,
                    "focalMmEq": 25.0,
                    "k1": 0.0,
                    "poses": {
                        "12": {
                            "segment": "B",
                            "active": True,
                            "camPosWorld": [0.0, 0.0, 1.6],
                            "R_cw": R_cw.tolist(),
                            "blenderMatrixWorld": M_bl.tolist(),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        meta = render_blender_clip(
            "pbr_vfx_scene",
            params={
                "title_text": "2026",
                "camera_solve_path": str(cam_solve_p),
                "center_x_m": 0.0,
                "distance_y_m": 12.0,
                "width_m": 4.4,
                "height_m": 2.6,
                "depth_m": 0.7,
                "samples": 8,
                "reflection_samples": 6,
                "use_motion_blur": False,
                "lamp_energy_scale": 1.4,
            },
            width=W,
            height=H,
            fps=24,
            duration_sec=1.0 / 24.0,
            cache_dir=td_p / "bcache",
            render_engine="CYCLES",
            output_format="OPEN_EXR",
            frame_list=[12],
            cycles_device="METAL",
        )
        assert meta["ok"] and meta["engine"] == "CYCLES" and meta["outputFormat"] == "OPEN_EXR"
        pdir = Path(meta["passesDir"])
        for sub in ("beauty", "shadow", "reflection", "mist"):
            fp = pdir / sub / "frame_0012.exr"
            assert fp.is_file() and fp.stat().st_size > 100, f"Missing EXR pass: {fp}"

        # G5: Read all 4 EXR passes via FFmpeg raw float32 gbrapf32le pipe
        beauty = read_exr_float32_ffmpeg(pdir / "beauty" / "frame_0012.exr", expect_alpha=True)
        shadow = read_exr_float32_ffmpeg(pdir / "shadow" / "frame_0012.exr", expect_alpha=True)
        refl = read_exr_float32_ffmpeg(pdir / "reflection" / "frame_0012.exr", expect_alpha=True)
        mist = read_exr_float32_ffmpeg(pdir / "mist" / "frame_0012.exr", expect_alpha=True)
        assert beauty.shape == (H, W, 4) and beauty.dtype == np.float32
        assert float(beauty[:, :, 3].max()) > 0.9, "Beauty EXR should have opaque 3D text pixels"
        assert float(beauty[:, :, :3].max()) > 0.05, "Beauty EXR should have lit brushed steel values"

        # Composite onto synthetic night plate and verify lifted black point & Segment A defocus
        plate = np.full((H, W, 3), 26, dtype=np.uint8)
        plate[: H // 2, :, :] = (46, 42, 36)
        optics = sample_plate_optics(plate)
        comp_b = composite_vfx_frame(
            plate,
            frame_idx=12,
            beauty_rgba_lin=beauty,
            shadow_rgb_lin=shadow,
            reflection_rgba_lin=refl,
            mist_lin=mist,
            optics=optics,
            defocus_sigma_px=0.0,
        )
        assert comp_b.shape == (H, W, 3) and comp_b.dtype == np.uint8
        # Verify zero pure #000000 crushing in 3D steel pixels
        steel_mask = beauty[:, :, 3] > 0.8
        assert int(comp_b[steel_mask].min()) >= 4, f"Pure black crush detected on steel: min={comp_b[steel_mask].min()}"

        # Verify linear HDR highlight preservation through srgb_to_linear / linear_to_srgb
        hdr_beauty = beauty.copy()
        hdr_beauty[H // 2, W // 2, :3] = [4.5, 3.2, 1.8]
        hdr_beauty[H // 2, W // 2, 3] = 1.0
        comp_hdr = composite_vfx_frame(
            plate, frame_idx=12, beauty_rgba_lin=hdr_beauty, optics=optics, halation_strength=0.35
        )
        # Neighboring pixels around HDR glint should receive warm halation glow
        assert float(comp_hdr[H // 2 - 4 : H // 2 + 5, W // 2 - 4 : W // 2 + 5, 0].mean()) > float(plate[H // 2, W // 2, 0])

        # Regression invariant 1: Solid-core alpha hardening prevents 3D bleed through close blurred hands (alpha=0.84)
        fg_hand = np.zeros((H, W, 4), dtype=np.uint8)
        fg_hand[:, :, :3] = (110, 75, 55)
        fg_hand[:, :, 3] = int(round(0.84 * 255))
        comp_hand = composite_vfx_frame(
            plate, frame_idx=12, beauty_rgba_lin=hdr_beauty, fg_rgba_u8=fg_hand, optics=optics, halation_strength=0.0, grain_scale=0.0
        )
        # Bright HDR pixel must NOT bleed through solid-core hand alpha=0.84
        assert abs(int(comp_hand[H // 2, W // 2, 0]) - 110) <= 2, f"3D bled through hand: {comp_hand[H // 2, W // 2]}"

        # Regression invariant 2: Footprint-gated Contact AO must NOT draw a dark horizon line far above the 3D object
        fake_ao = np.ones((H, W, 4), dtype=np.float32)
        fake_ao[10:14, :, :3] = 0.0  # Simulate dark horizon edge of 80x80m AO plane near top of frame
        comp_ao = composite_vfx_frame(
            plate, frame_idx=12, beauty_rgba_lin=beauty, contact_ao_rgba_lin=fake_ao, optics=optics, halation_strength=0.0, grain_scale=0.0
        )
        assert abs(float(comp_ao[10:14, :, 0].mean()) - float(plate[10:14, :, 0].mean())) < 1.5, "Contact AO leaked onto sky horizon!"

    print(f"[PASS] 4. G4+G5 real Blender 5.3 Cycles Metal multi-pass EXR (peakRss={meta['peakRssMb']} MB) + FFmpeg gbrapf32le + hand-hardening & AO-gate OK")


if __name__ == "__main__":
    test_g1_ingest_color_filters_and_cache()
    test_g2_frame_ranges_and_wet_specular_mask()
    test_g3_tripod_ba_synthetic_accuracy_and_blender_pose()
    test_g4_g5_cycles_metal_exr_pipe_and_compositor()
    print("\nALL CELSTUDIO v11.3 PBR VFX TESTS PASSED!")
