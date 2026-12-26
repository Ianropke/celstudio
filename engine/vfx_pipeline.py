"""CelStudio v11.3 Photorealistic 3D VFX Pipeline Orchestrator (G5).

Configuration-driven, deterministic, SHA-256 cached VFX pipeline controlled by `intro_vfx_config.json`.
Supports staged execution with mandatory QA-Gates:
  - Step 1: Video ingest (VFR->CFR, HDR/PC->Rec.709, lossless audio)
  - Step 2: Frame-range BiRefNet-V2 mattes + CoreML Depth Anything V2 + wet-surface specular masks
  - Step 3: Two-segment backward-tracked Tripod camera solve + QA-Gate 1 wireframe preview
  - Step 4: Headless Blender 5.3 Cycles Metal multi-pass 32-bit EXR rendering
  - Step 5: Linear float32 EXR compositing + QA-Gate 2 5-frame contact sheet
  - Step 6: QA-Gate 3 540x960 motion proxy + Final Master (ProRes 422 HQ / H.264 + original audio)
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from engine.blender_bridge import render_blender_clip
from engine.studio_fabric import atomic_write_json
from engine.vfx_camera_track import render_wireframe_qa_preview, solve_two_segment_camera
from engine.vfx_compositor import (
    build_plate_equirect_env,
    composite_vfx_frame,
    read_exr_float32_ffmpeg,
    sample_plate_optics,
)
from engine.vfx_ingest import ingest_plate_sequence
from engine.vfx_mattes import (
    estimate_reference_depths,
    expand_frame_ranges,
    generate_birefnet_range_mattes,
    generate_wet_specular_mask,
)


def default_intro_vfx_config(
    source_video: str | Path,
    work_dir: str | Path,
    *,
    title_text: str = "2026",
) -> dict[str, Any]:
    """Return canonical, reusable VFX pipeline config template (`intro_vfx_config.json`)."""
    return {
        "schemaVersion": "intro_vfx_config/1.0",
        "title_text": str(title_text),
        "source_video": str(Path(source_video).expanduser().resolve()),
        "work_dir": str(Path(work_dir).expanduser().resolve()),
        "ingest": {
            "target_fps": 24,
            "cfr_policy": "auto",
            "extract_audio": True,
        },
        "segments": {
            "seg_a_start": 0,
            "seg_a_end": 62,
            "seg_a_fade_frames": 1,
            "seg_b_start": 109,
            "shoulder_clear": 127,
            "birefnet_b_margin_start": 108,
            "birefnet_b_margin_end": 129,
            "seg_b_end": 196,
            "seg_b_anchor_frame": 175,
            "depth_ref_frames": [12, 168],
        },
        "camera": {
            "init_focal_mm": 25.0,
            "refine_focal": True,
            "refine_k1": True,
            # Segment A: static low-angle frog perspective aligned to lamp pole & road slope (+9.0 deg)
            "seg_a_vp_norm": [0.132, 0.774],
            "seg_a_roll_deg": 9.0,
            "seg_a_cam_pos": [0.22, -2.6, 0.13],
            # Segment B: eye-level handheld reveal aligned to road camber (-0.8 deg) at calm anchor f175
            "seg_b_vp_norm": [0.4619, 0.5329],
            "seg_b_roll_deg": -0.8,
            "seg_b_cam_pos": [0.05, 0.0, 1.62],
        },
        "placement": {
            # Placement B: centered across the broad wet asphalt cycle path right of lamp-post line (X=0)
            "mode": "placement_b_asphalt_right_of_poles",
            "center_x_m": 2.85,
            "distance_y_m": 15.5,
            "width_m": 4.3,
            "height_m": 2.75,
            "depth_m": 0.80,
            "yaw_deg": 0.0,
            "bevel_m": 0.004,
            "ground_sink_m": 0.028,
            "plate_warp_m": 0.005,
            "font_family": "DIN Alternate Bold",
            "letter_spacing": 1.06,
        },
        "cycles_pbr": {
            "samples": 32,
            "reflection_samples": 16,
            "cycles_device": "METAL",
            "use_motion_blur": True,
            "motion_blur_shutter": 0.45,
            "max_batch_frames": 15,
            "steel_dark_linear": [0.095, 0.103, 0.114],
            "steel_base_linear": [0.235, 0.250, 0.268],
            "steel_anisotropic": 0.62,
            "steel_roughness_min": 0.22,
            "steel_roughness_max": 0.46,
            "steel_bump_strength": 0.09,
            "rain_coat_weight": 0.30,
            "rain_coat_roughness": 0.09,
            "lamp_color_linear": [1.0, 0.781, 0.510],
            "lamp_wattage": 480.0,
            "lamp_diffuser_radius_m": 0.32,
            "lamp_poles": [
                {"name": "StreetLamp0_InferredBehindCam", "pos": [0.0, 0.50, 2.85], "energy_mult": 1.35},
                {"name": "StreetLamp1_MeasuredBeside2", "pos": [-0.10, 13.45, 2.55], "energy_mult": 1.00},
                {"name": "StreetLamp2_MeasuredFurther", "pos": [0.0, 20.51, 2.45], "energy_mult": 1.00},
            ],
            "sky_fill_energy": 110.0,
            "env_strength": 0.95,
            "env_saturation": 0.78,
            "env_value": 0.92,
            "road_roughness": 0.15,
            "road_bump_strength": 0.13,
            "contact_ao_dist_m": 1.05,
            "contact_ao_power": 2.4,
            "mist_start_m": 4.0,
            "mist_depth_m": 32.0,
        },
        "compositing": {
            "seg_a_defocus_sigma_px": 1.6,
            "seg_b_defocus_sigma_px": 0.0,
            "lens_softness_px": 0.80,
            "shadow_strength": 0.94,
            "contact_ao_strength": 0.92,
            "reflection_strength": 0.68,
            "mist_strength_a": 0.28,
            "mist_strength_b": 0.18,
            "fg_feather_px": 0.75,
            "halation_strength": 0.06,
            "grain_scale": 1.15,
            "qa2_frames": [12, 36, 118, 139, 173],  # 0.5s, 1.5s, 4.9s, 5.8s, 7.2s
        },
    }


def save_config(cfg: dict[str, Any], path: str | Path) -> Path:
    p = Path(path).expanduser().resolve()
    atomic_write_json(p, cfg)
    return p


def load_config(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).expanduser().resolve().read_text(encoding="utf-8"))


def run_step1_ingest(cfg: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    wdir = Path(cfg["work_dir"]).expanduser().resolve()
    icfg = cfg.get("ingest") or {}
    return ingest_plate_sequence(
        cfg["source_video"],
        wdir / "01_ingest",
        target_fps=icfg.get("target_fps", 24),
        cfr_policy=icfg.get("cfr_policy", "auto"),
        extract_audio=bool(icfg.get("extract_audio", True)),
        force=force,
    )


def run_step2_mattes(cfg: dict[str, Any], ingest: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    wdir = Path(cfg["work_dir"]).expanduser().resolve()
    seg = cfg["segments"]
    max_f = int(ingest["frameCount"]) - 1
    frames_dir = ingest["framesDir"]

    biref_indices = expand_frame_ranges(
        [
            (int(seg["seg_a_start"]), int(seg["seg_a_end"])),
            (int(seg.get("birefnet_b_margin_start", seg["seg_b_start"])), int(seg.get("birefnet_b_margin_end", seg["shoulder_clear"]))),
        ],
        max_frame=max_f,
    )
    biref = generate_birefnet_range_mattes(
        frames_dir,
        biref_indices,
        wdir / "02_mattes" / "birefnet",
        batch_size=20,
        force=force,
    )

    depth_refs = estimate_reference_depths(
        frames_dir,
        seg.get("depth_ref_frames", [12, 168]),
        wdir / "02_mattes" / "depth",
        force=force,
    )

    wet_indices = expand_frame_ranges(
        [
            (int(seg["seg_a_start"]), int(seg["seg_a_end"])),
            (int(seg["seg_b_start"]), min(max_f, int(seg["seg_b_end"]))),
        ],
        max_frame=max_f,
    )
    wet = generate_wet_specular_mask(
        frames_dir,
        wet_indices,
        wdir / "02_mattes" / "wet_mask",
        ground_y_start=0.50,
        fg_alpha_dir=biref["alphaDir"],
        force=force,
    )

    return {"ok": True, "birefnet": biref, "depth": depth_refs, "wetMask": wet}


def run_step3_camera_and_qa1(
    cfg: dict[str, Any],
    ingest: dict[str, Any],
    mattes: dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any]:
    wdir = Path(cfg["work_dir"]).expanduser().resolve()
    seg = cfg["segments"]
    cam = cfg["camera"]
    plc = cfg["placement"]
    max_f = int(ingest["frameCount"]) - 1

    cam_solve = solve_two_segment_camera(
        ingest["framesDir"],
        wdir / "03_camera",
        seg_a_range=(int(seg["seg_a_start"]), int(seg["seg_a_end"])),
        seg_b_range=(int(seg["seg_b_start"]), min(max_f, int(seg["seg_b_end"]))),
        seg_b_anchor_frame=int(seg.get("seg_b_anchor_frame", min(max_f, int(seg["seg_b_end"])))),
        fg_alpha_dir=mattes["birefnet"]["alphaDir"],
        init_focal_mm=float(cam.get("init_focal_mm", 25.0)),
        seg_a_vp_norm=tuple(cam["seg_a_vp_norm"]),
        seg_a_roll_deg=float(cam.get("seg_a_roll_deg", 0.0)),
        seg_a_cam_pos=tuple(cam["seg_a_cam_pos"]),
        seg_b_vp_norm=tuple(cam["seg_b_vp_norm"]),
        seg_b_roll_deg=float(cam.get("seg_b_roll_deg", 0.0)),
        seg_b_cam_pos=tuple(cam["seg_b_cam_pos"]),
        refine_focal=bool(cam.get("refine_focal", True)),
        refine_k1=bool(cam.get("refine_k1", True)),
        midground_anchor_lock=cam.get("midground_anchor_lock"),
        force=force,
    )

    qa1 = render_wireframe_qa_preview(
        ingest["framesDir"],
        cam_solve,
        wdir / "03_camera" / "qa_gate1_wireframe.mp4",
        wdir / "03_camera" / "qa_gate1_contact_sheet.jpg",
        box_center_x=float(plc["center_x_m"]),
        box_distance_y=float(plc["distance_y_m"]),
        box_width=float(plc["width_m"]),
        box_depth=float(plc["depth_m"]),
        box_height=float(plc["height_m"]),
        fps=float(ingest["fps"]),
        total_frames=int(ingest["frameCount"]),
        fg_alpha_dir=mattes["birefnet"]["alphaDir"],
    )

    return {"ok": True, "cameraSolve": cam_solve, "qaGate1": qa1}


def run_step4_cycles_render(
    cfg: dict[str, Any],
    ingest: dict[str, Any],
    step3: dict[str, Any],
    *,
    frame_subset: list[int] | None = None,
    deduplicate_static_poses: bool = True,
) -> dict[str, Any]:
    wdir = Path(cfg["work_dir"]).expanduser().resolve()
    seg = cfg["segments"]
    plc = cfg["placement"]
    cyc = cfg["cycles_pbr"]
    max_f = int(ingest["frameCount"]) - 1

    active_frames = frame_subset if frame_subset is not None else expand_frame_ranges(
        [
            (int(seg["seg_a_start"]), int(seg["seg_a_end"])),
            (int(seg["seg_b_start"]), min(max_f, int(seg["seg_b_end"]))),
        ],
        max_frame=max_f,
    )

    # Static-camera EXR deduplication: if multiple frames share an identical camera matrix_world
    # (e.g. static Segment A), render 1 canonical frame and copy its EXRs -> zero denoiser flicker & faster render!
    poses = (step3.get("cameraSolve") or {}).get("poses") or {}
    pose_to_canon: dict[str, int] = {}
    frames_to_render: list[int] = []
    clone_map: dict[int, int] = {}  # target_frame -> canonical_rendered_frame

    if deduplicate_static_poses and poses:
        for f in active_frames:
            pinfo = poses.get(str(f))
            if not pinfo or not pinfo.get("active"):
                continue
            p_key = json.dumps(pinfo["blenderMatrixWorld"], separators=(",", ":"))
            if p_key in pose_to_canon:
                clone_map[f] = pose_to_canon[p_key]
            else:
                pose_to_canon[p_key] = f
                frames_to_render.append(f)
    else:
        frames_to_render = list(active_frames)

    # Sample sky haze & build a naturalistic equirectangular reflection panorama directly from a clean Segment B plate
    ref_bgr = cv2.imread(str(Path(ingest["framesDir"]) / f"frame_{min(max_f, 173):04d}.png"), cv2.IMREAD_COLOR)
    opt_ref = {}
    plate_env_path = None
    if ref_bgr is not None:
        ref_rgb = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2RGB)
        opt_ref = sample_plate_optics(ref_rgb)
        plate_env_path = str(build_plate_equirect_env(ref_rgb, wdir / "04_blender_cache" / "plate_env_pano.png"))

    b_params = {
        "title_text": cfg["title_text"],
        "camera_solve_path": str(wdir / "03_camera" / "camera_solve.json"),
        "camera_solve_cache_key": str((step3.get("cameraSolve") or {}).get("cacheKey") or ""),
        **plc,
        **cyc,
        "sky_haze_linear": opt_ref.get("mistColorLinear", [0.065, 0.056, 0.044]),
        "plate_env_path": plate_env_path,
    }

    meta = render_blender_clip(
        "pbr_vfx_scene",
        params=b_params,
        width=int(ingest["width"]),
        height=int(ingest["height"]),
        fps=int(round(float(ingest["fps"]))),
        duration_sec=float(ingest["durationSec"]),
        transparent_rgba=True,
        cache_dir=wdir / "04_blender_cache",
        encode_video=False,
        keep_rgba_frames=True,
        max_batch_frames=int(cyc.get("max_batch_frames", 15)),
        render_engine="CYCLES",
        output_format="OPEN_EXR",
        frame_list=frames_to_render,
        cycles_device=str(cyc.get("cycles_device", "METAL")),
        batch_timeout_sec=1200,
        max_cache_bytes=0,
    )

    # Replicate static-camera canonical EXR passes to all identical static frames (hardlink/copy)
    if clone_map and meta.get("passesDir"):
        import shutil
        pdir = Path(meta["passesDir"])
        for dst_f, src_f in clone_map.items():
            for sub in ("beauty", "shadow", "contact_ao", "reflection", "mist"):
                src_p = pdir / sub / f"frame_{src_f:04d}.exr"
                dst_p = pdir / sub / f"frame_{dst_f:04d}.exr"
                if src_p.is_file() and not dst_p.is_file():
                    try:
                        dst_p.hardlink_to(src_p)
                    except OSError:
                        shutil.copy2(src_p, dst_p)
        meta["staticClonedFrames"] = len(clone_map)
        meta["uniqueRenderedFrames"] = len(frames_to_render)

    return meta


def run_step5_composite_and_qa2(
    cfg: dict[str, Any],
    ingest: dict[str, Any],
    mattes: dict[str, Any],
    cycles_meta: dict[str, Any],
    *,
    frame_subset: list[int] | None = None,
) -> dict[str, Any]:
    wdir = Path(cfg["work_dir"]).expanduser().resolve()
    comp_dir = wdir / "05_composite" / "frames"
    comp_dir.mkdir(parents=True, exist_ok=True)

    seg = cfg["segments"]
    ccfg = cfg["compositing"]
    frames_dir = Path(ingest["framesDir"])
    passes_dir = Path(cycles_meta["passesDir"])
    fg_dir = Path(mattes["birefnet"]["fgDir"])
    wet_dir = Path(mattes["wetMask"]["wetMaskDir"])
    total_frames = int(ingest["frameCount"])

    # Compute stable reference optics on Segment A (f012) and Segment B (f168)
    def _opt_for(fi: int):
        bgr = cv2.imread(str(frames_dir / f"frame_{min(total_frames - 1, fi):04d}.png"), cv2.IMREAD_COLOR)
        return sample_plate_optics(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))

    opt_a = _opt_for(12)
    opt_b = _opt_for(168)

    seg_a_end = int(seg["seg_a_end"])
    fade_n = max(0, int(seg.get("seg_a_fade_frames", 3)))
    seg_b_start = int(seg["seg_b_start"])
    shoulder_clear = int(seg.get("birefnet_b_margin_end", seg["shoulder_clear"]))

    indices = sorted(frame_subset) if frame_subset is not None else list(range(total_frames))

    for f in indices:
        bgr = cv2.imread(str(frames_dir / f"frame_{f:04d}.png"), cv2.IMREAD_COLOR)
        if bgr is None:
            continue
        plate_rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

        in_seg_a = (int(seg["seg_a_start"]) <= f <= seg_a_end)
        in_seg_b = (seg_b_start <= f <= int(seg["seg_b_end"]))

        if in_seg_a or in_seg_b:
            b_exr = passes_dir / "beauty" / f"frame_{f:04d}.exr"
            s_exr = passes_dir / "shadow" / f"frame_{f:04d}.exr"
            ao_exr = passes_dir / "contact_ao" / f"frame_{f:04d}.exr"
            r_exr = passes_dir / "reflection" / f"frame_{f:04d}.exr"
            m_exr = passes_dir / "mist" / f"frame_{f:04d}.exr"

            beauty = read_exr_float32_ffmpeg(b_exr, expect_alpha=True) if b_exr.is_file() else None
            shadow = read_exr_float32_ffmpeg(s_exr, expect_alpha=True) if s_exr.is_file() else None
            contact_ao = read_exr_float32_ffmpeg(ao_exr, expect_alpha=True) if ao_exr.is_file() else None
            refl = read_exr_float32_ffmpeg(r_exr, expect_alpha=True) if r_exr.is_file() else None
            mist = read_exr_float32_ffmpeg(m_exr, expect_alpha=True) if m_exr.is_file() else None

            wm_p = wet_dir / f"wet_{f:04d}.png"
            wet_m = cv2.imread(str(wm_p), cv2.IMREAD_GRAYSCALE) if wm_p.is_file() else None

            fg_rgba = None
            if (in_seg_a or f <= shoulder_clear) and (fg_dir / f"fg_{f:04d}.png").is_file():
                fg_bgra = cv2.imread(str(fg_dir / f"fg_{f:04d}.png"), cv2.IMREAD_UNCHANGED)
                if fg_bgra is not None and fg_bgra.shape[2] == 4:
                    fg_rgba = cv2.cvtColor(fg_bgra, cv2.COLOR_BGRA2RGBA)

            op = 1.0
            if in_seg_a and fade_n > 0 and f > seg_a_end - fade_n:
                op = max(0.0, (seg_a_end - f) / float(fade_n))

            # Adaptive foreground edge tuning:
            # - Close-up hand frames (f >= seg_a_end - 5 in Seg A): trim faint outer grey fingertip haze
            # - Fast motion-blurred shoulder wipe (Seg B f <= shoulder_clear): expand dark blurred jacket
            #   edge by `fg_wipe_dilate_px` & feather softly so 3D digits never ghost through the blurred coat
            is_hand_close = in_seg_a and (f >= max(0, seg_a_end - 6))
            is_shoulder_wipe = in_seg_b and (f <= shoulder_clear)
            fg_low_cut = float(ccfg.get("fg_hand_low_cut", 0.10)) if is_hand_close else float(ccfg.get("fg_alpha_low_cut", 0.02))
            fg_high_cut = float(ccfg.get("fg_wipe_high_cut", 0.58)) if is_shoulder_wipe else float(ccfg.get("fg_alpha_high_cut", 0.76))
            fg_dilate = float(ccfg.get("fg_wipe_dilate_px", 3.5)) if is_shoulder_wipe else 0.0
            fg_feather = float(ccfg.get("fg_wipe_feather_px", 2.2)) if is_shoulder_wipe else float(ccfg.get("fg_feather_px", 0.75))

            seg_b_defocus = float(ccfg.get("seg_b_defocus_sigma_px", 0.0))
            if in_seg_b:
                af_sigma = float(ccfg.get("seg_b_af_pull_sigma", 0.0))
                af_hold = int(ccfg.get("seg_b_af_pull_hold_frame", seg_b_start + 9))
                af_end = int(ccfg.get("seg_b_af_pull_end_frame", seg_b_start + 25))
                if af_sigma > 0.05 and f < af_end:
                    if f <= af_hold:
                        seg_b_defocus = max(seg_b_defocus, af_sigma)
                    else:
                        t_af = (f - af_hold) / float(max(1, af_end - af_hold))
                        seg_b_defocus = max(seg_b_defocus, af_sigma * (1.0 - t_af) * (1.0 - t_af))

            out_rgb = composite_vfx_frame(
                plate_rgb,
                frame_idx=f,
                beauty_rgba_lin=beauty,
                shadow_rgb_lin=shadow,
                contact_ao_rgba_lin=contact_ao,
                reflection_rgba_lin=refl,
                mist_lin=mist,
                wet_mask_u8=wet_m,
                fg_rgba_u8=fg_rgba,
                optics=opt_a if in_seg_a else opt_b,
                opacity=op,
                defocus_sigma_px=float(ccfg.get("seg_a_defocus_sigma_px", 1.6)) if in_seg_a else seg_b_defocus,
                lens_softness_px=float(ccfg.get("lens_softness_px", 1.05)),
                shadow_strength=float(ccfg.get("shadow_strength", 0.94)),
                contact_ao_strength=float(ccfg.get("contact_ao_strength", 0.92)),
                reflection_strength=float(ccfg.get("reflection_strength_a", ccfg.get("reflection_strength", 1.15))) if in_seg_a else float(ccfg.get("reflection_strength", 1.15)),
                dark_reflection_strength=float(ccfg.get("dark_reflection_strength_a", 0.55)) if in_seg_a else float(ccfg.get("dark_reflection_strength_b", 0.42)),
                light_wrap_strength=float(ccfg.get("light_wrap_strength", 0.11)),
                light_wrap_sigma_px=float(ccfg.get("light_wrap_sigma_px", 16.0)),
                mist_strength=float(ccfg.get("mist_strength_a", 0.28)) if in_seg_a else float(ccfg.get("mist_strength_b", 0.18)),
                fg_feather_px=fg_feather,
                fg_alpha_low_cut=fg_low_cut,
                fg_alpha_high_cut=fg_high_cut,
                fg_wipe_dilate_px=fg_dilate,
                fg_use_plate_rgb=bool(ccfg.get("fg_use_plate_rgb", True)),
                halation_strength=float(ccfg.get("halation_strength", 0.06)),
                grain_scale=float(ccfg.get("grain_scale", 1.15)),
            )
        else:
            # Transition frames: 100% untouched original Rec.709 plate
            out_rgb = plate_rgb

        cv2.imwrite(str(comp_dir / f"frame_{f:04d}.png"), cv2.cvtColor(out_rgb, cv2.COLOR_RGB2BGR))

    # Build QA-Gate 2 5-frame contact sheet
    qa2_frames = [int(x) for x in ccfg.get("qa2_frames", [12, 36, 118, 139, 173])]
    sheet_p = wdir / "05_composite" / "qa_gate2_contact_sheet.jpg"
    tiles = []
    fps = float(ingest["fps"])
    for qf in qa2_frames:
        fp = comp_dir / f"frame_{qf:04d}.png"
        if fp.is_file():
            im = cv2.imread(str(fp), cv2.IMREAD_COLOR)
            th = cv2.resize(im, (360, 640), interpolation=cv2.INTER_AREA)
            cv2.rectangle(th, (0, 0), (360, 34), (0, 0, 0), -1)
            cv2.putText(th, f"f{qf:03d} ({qf/fps:.2f}s)", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 235, 70), 2, cv2.LINE_AA)
            tiles.append(th)
    if tiles:
        cv2.imwrite(str(sheet_p), np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 92])

    return {
        "ok": True,
        "compFramesDir": str(comp_dir),
        "framesComposited": len(indices),
        "qaGate2SheetPath": str(sheet_p) if tiles else None,
        "opticsSegA": opt_a,
        "opticsSegB": opt_b,
    }


def export_proxy_and_master(
    cfg: dict[str, Any],
    ingest: dict[str, Any],
    comp_frames_dir: str | Path,
    *,
    export_proxy: bool = True,
    export_master: bool = False,
    audio_override_path: str | Path | None = None,
) -> dict[str, Any]:
    """Export QA-Gate 3 540x960 proxy and/or Final Master (ProRes 422 HQ + H.264) with original or cleaned audio."""
    wdir = Path(cfg["work_dir"]).expanduser().resolve()
    out_dir = wdir / "06_exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    cdir = Path(comp_frames_dir).expanduser().resolve()
    fps = float(ingest["fps"])
    audio_p = str(audio_override_path) if audio_override_path else ingest.get("audioPath")
    pattern = str(cdir / "frame_%04d.png")

    res: dict[str, Any] = {"ok": True}
    if export_proxy:
        proxy_p = out_dir / "qa_gate3_proxy_540x960.mp4"
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", f"{fps:.6g}", "-start_number", "0", "-i", pattern,
        ]
        if audio_p and Path(audio_p).is_file():
            cmd.extend(["-i", str(audio_p), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "copy", "-shortest"])
        cmd.extend([
            "-vf", "scale=540:960:flags=lanczos,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
            "-movflags", "+faststart", str(proxy_p),
        ])
        subprocess.run(cmd, check=True, timeout=180)
        res["proxyPath"] = str(proxy_p)

    if export_master:
        prores_p = out_dir / f"celstudio_intro_{cfg['title_text']}_master_prores422hq.mov"
        h264_p = out_dir / f"celstudio_intro_{cfg['title_text']}_master_h264.mp4"

        for out_p, v_args in (
            (
                prores_p,
                [
                    "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
                    "-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                ],
            ),
            (
                h264_p,
                [
                    "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
                    "-c:v", "libx264", "-preset", "slow", "-crf", "15", "-pix_fmt", "yuv420p",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                    "-movflags", "+faststart",
                ],
            ),
        ):
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", f"{fps:.6g}", "-start_number", "0", "-i", pattern,
            ]
            if audio_p and Path(audio_p).is_file():
                cmd.extend(["-i", str(audio_p), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "copy", "-shortest"])
            cmd.extend(v_args)
            cmd.append(str(out_p))
            subprocess.run(cmd, check=True, timeout=300)

        res["masterProResPath"] = str(prores_p)
        res["masterH264Path"] = str(h264_p)

    return res
