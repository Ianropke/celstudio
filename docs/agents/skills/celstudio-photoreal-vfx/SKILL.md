---
name: celstudio-photoreal-vfx
description: >-
  Runbook for integrating photorealistic 3D PBR assets into real handheld/night
  live-action footage using CelStudio (vfx_ingest, vfx_mattes, vfx_camera_track,
  pbr_vfx_scene, vfx_compositor) and Blender 5.3 Cycles Metal on 8 GB Apple Silicon Macs.
  Use when tracking live plates, lighting/rendering PBR 3D objects in Cycles Metal,
  compositing linear multi-pass EXRs, or troubleshooting tracking jumps, floating
  grounding, CG lighting, or occlusion matting bleed.
---

# CelStudio Photorealistic 3D VFX Runbook

Execute live-action 3D PBR VFX integration through the 6-stage CelStudio pipeline (`engine/vfx_pipeline.py`) with mandatory visual QA gates. For detailed failure modes, Blender 5.3 API quirks, and shader/FFmpeg recipes, read [failure_modes_and_recipes.md](./references/failure_modes_and_recipes.md).

## Stage 1 — Ingest, Audio Hygiene & Scene Geometry (`engine/vfx_ingest.py`)
1. Run `probe_video()` and `ingest_plate_sequence()` to extract a 0-indexed Rec.709 RGB24 PNG sequence + lossless stereo audio (`-c:a copy`, skipping spatial `apple_apac`), using `-fps_mode passthrough` on near-CFR smartphone clips.
2. If blind camera-handling transitions contain mic thumps/exhales, run `clean_audio_transition_noise()` to crossfade (`200 ms` equal-power) only those spans into calm tail roomtone while preserving real footsteps.
3. Build labeled transition contact sheets in Pillow/OpenCV (Homebrew FFmpeg lacks `drawtext`) and visually pinpoint exact `seg_a_end`, `seg_b_start`, and `shoulder_clear`.
4. Overlay a 5%/10% coordinate grid on key frames of each segment to measure vanishing points, road cross-slope (`roll_deg`), and real street furniture (e.g. poles in a center divider) before locking 3D placement.

## Stage 2 — Mattes, Depth & Wet Mask (`engine/vfx_mattes.py`)
1. Run `generate_birefnet_range_mattes()` strictly on foreground-occluded frame ranges in 20-frame isolated subprocess batches under `heavy_compute_guard` (Peak RSS `< 3.0 GB`).
2. Run CoreML Depth Anything V2 (`estimate_reference_depths()`) on 2 reference frames and `generate_wet_specular_mask()` across active frames.
3. Inspect a matte diagnostic strip:
   - Patch any dropped motion-blurred corner wipes in-place via `refine_edge_wipe_mattes()` (monotonic exit envelope + 32 px soft ROI feather, preserving existing BiRefNet cache).
   - Measure `min_alpha` inside the 3D object's 2D box during close-up hand transitions and terminate Segment A cleanly on the exact frame where foreground coverage hits 100% (`min_alpha == 255`).

## Stage 3 — Backward Camera Solve & **QA-Gate 1** (`engine/vfx_camera_track.py`)
1. Seed sub-pixel KLT tracking in a calm, sharp tail anchor (e.g. `f175`) and track backwards into pan blur (`y ∈ [0.26, 0.74]` to exclude sky & near-ground parallax) with `include_bright_beacons=True` so blur-invariant night point lights bridge fast whip-pans.
2. Run `solve_tripod_rotation_ba()` with `refine_k1=False` (`k1=0.0` pinhole parity with Blender on ISP-corrected smartphone video), guaranteed `>= 28` bridge tracks across every adjacent pair `(f, f+1)`, mild 2nd-order angular smoothness, SLERP cleanup for `> 3.2 px` spikes, and optional `midground_anchor_lock` on a visible nearby pole/lamp to lock midground depth planes within `±1–2 px`.
3. Solve static Segment A's camera pose mathematically (least-squares PnP) against the **exact same 3D landmark coordinates** (lamp heads + pole base) triangulated from Segment B — never guess by eye.
4. **Verify before QA-Gate 1:** Check global RMS (`< 1.5 px`), **frame-by-frame 2nd-order acceleration (`ddu, ddv`)**, nearest-landmark residual across the full pan, and cross-segment pixel-height & pole clearance on Segment A vs Segment B.
5. Generate `qa_gate1_wireframe.mp4` + contact sheet and **stop for approval**.

## Stage 4 — Keyframe-First Cycles Metal PBR & **QA-Gate 2** (`scripts/blender_templates/pbr_vfx_scene.py`)
1. Triangulate real visible light fixtures `(X, Y, Z)` from a sharp reference frame, infer off-screen repeating fixtures (`Y_0 = Y_1 - ΔY`), sample pavement lamp tint, and build a 360° plate-derived environment panorama (`build_plate_equirect_env()`).
2. Configure `pbr_vfx_scene.py`: omnidirectional `POINT` streetlamps (`lamp_diffuser_radius_m ~ 0.22 m` with balanced `sky_fill_energy`/`env_strength` so directional shadows read cleanly on grass/road), Cycles night shutter `motion_blur_shutter = 0.88–0.92` (`CENTER`), gritty weathered material (`DISPLACE`, grime, rain drips, contextual wear), `2–3 cm` ground sink, Cycles `light_linking` + World `Ray Depth > 1.5` reflection isolation (`road_coat_weight ~ 0.85`), and a fast 4-sample `GroundContactAO` pass.
3. Always pass `camera_solve_cache_key` (content hash, never path-only) into `render_blender_clip()`.
4. Render **only 5–6 QA-Gate 2 keyframes** (`frame_subset`), composite via Stage 5, inspect the contact sheet + full-res hero/wipe frames, and **stop for look-dev approval** before full batch rendering.

## Stage 5 — Direct Linear EXR Compositing (`engine/vfx_compositor.py`)
1. Read all 5 single-layer 32-bit float EXR passes (`beauty`, `shadow`, `contact_ao`, `reflection`, `mist`) directly via FFmpeg `gbrapf32le` raw pipe.
2. Composite in linear float32: background plate → directional shadow + **unpremultiplied footprint-gated Contact AO** → **two-layer wet reflection** (vertically mirrored dark sky-occlusion + Cycles specular) gated by **foreground reflection ray-path occlusion** → lifted-black & mist-blended beauty (matched to real tree sharpness `~1.6 px` in Seg A, `~1.05 px` MTF in Seg B + quadratic **AF-pull defocus ramp** after close-up shoulder wipes) + **plate-driven background light-wrap** (`~0.11`) → **in-place foreground occlusion** (`fg_use_plate_rgb=True`, `fg_wipe_dilate_px ~ 3.5–4.0` on fast dark wipes, `fg_hand_low_cut ~ 0.10` on close fingertips) → subtle halation (`~0.06`) + deterministic high-ISO grain.

## Stage 6 — Full Batch Render, **QA-Gate 3 Critic** & Final Master (`engine/vfx_pipeline.py`)
1. Run `run_step4_cycles_render(..., deduplicate_static_poses=True)` (1 canonical EXR hardlinked across static Segment A, 15-frame Cycles Metal batches with per-frame resume skip & `max_cache_bytes=0`).
2. Re-composite **all** affected frames (never leave stale frames from prior compositor versions on disk), export `540×960` proxy (`qa_gate3_proxy_540x960.mp4`) and full-res `1080×1920` **ProRes 422 HQ** + **H.264** masters with `audio_override_path` (cleaned audio when applicable).
3. **Mandatory Gate 3 Critic:** Run an independent `film-critic` Gate 3 audit (mute-first + audio) on the exported master MP4 + critical verification strips and resolve all P0/P1 defects to `APPROVE / PASS` before final user delivery.
4. Verify code changes with `tests/test_v113_pbr_vfx_pipeline.py` + `tests/test_v111_blender_bridge.py` and sync via `scripts/sync_studio.sh`.
