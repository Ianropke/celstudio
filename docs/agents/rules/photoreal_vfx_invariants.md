---
trigger: model_decision
description: >-
  Non-negotiable physical grounding, lighting, camera-tracking, optical-match,
  and occlusion invariants for photorealistic 3D VFX integration into real
  live-action footage (Blender Cycles, CelStudio, handheld/night plates).
  Activate whenever planning, tracking, lighting, rendering, or compositing
  3D PBR assets into real camera footage.
---

# Photorealistic 3D VFX Invariants (Live-Action Integration)

These 6 physical and verification guardrails govern every live-action 3D VFX integration. Never trade physical plausibility for shortcuts or single summary metrics.

## 1. Anti-Goodhart Camera Tracking Gate (Zero Hidden Jumps & Pinhole Parity)
- Never trust global reprojection RMS (`< 1.5 px`) alone to approve a camera solve.
- Before committing to 3D rendering, inspect frame-by-frame **2nd-order 2D acceleration (`ddu, ddv`)** of projected 3D corners AND residual error against a real midground scene landmark (e.g. nearest pole/lamp) across the entire tracked range.
- Track backwards from a calm anchor (`y ∈ [0.26, 0.74]`), combine sub-pixel KLT with **blur-invariant bright night-beacon tracking** across fast whip-pans, guarantee `>= 28` shared bridge tracks per adjacent pair `(f, f+1)`, and apply mild 2nd-order smoothness + SLERP cleanup.
- **Pinhole parity with Blender:** Modern smartphone video already applies ISP lens correction (`k1 ≈ 0`), and Blender renders pure pinhole (`k1 = 0`). Prefer `refine_k1 = False` (`k1 = 0.0`) unless compositing applies matching radial distortion, and apply smooth **midground anchor locking** when handheld lift translation creates `5–15 px` midground-vs-horizon parallax.

## 2. Physically Measured Lighting (No "2013 CG Spotlights")
- Never light outdoor or night live-action scenes with aimed studio spotlights/Area panels blasting the front face of a 3D asset.
- Triangulate visible scene light fixtures into 3D `(X, Y, Z)` from the plate via the solved camera, place Cycles lights at the **measured fixture heights and distances**, infer off-screen fixtures along repeating pole lines (`Y_0 = Y_1 - ΔY`) for natural front fill, and sample light tint directly from real lit surfaces.
- Derive 75–80% of diffuse ambient bounce from a plate-derived 360° environment panorama so reflections carry the exact sky, trees, and pavement palette of the real location.

## 3. Physical Grounding, Wet Reflection Causality & Cross-Segment World Lock
- Never guess secondary/static segment camera poses by eye: solve them mathematically (least-squares PnP) against the **exact same 3D world landmarks** (pole heads/bases, curbs) triangulated from the hero segment so objects never teleport, scale-shift, or create pole-antler tangents across cuts/transitions.
- Pair `2–3 cm` ground embedding with **unpremultiplied**, footprint-gated Contact AO (unpremultiply `ao_rgb / ao_a` so the far AO plane horizon edge never draws a 1 px line).
- Model wet-surface reflections in two layers (dark silhouette sky-occlusion + Cycles specular) and **always gate reflections by foreground ray-path occlusion** (column-wise blocker + downward-projected actor reflection/shadow) so distant object reflections never shine underneath a foreground person's shoes.

## 4. Optical Honesty (Shutter, AF Pull, Light-Wrap & MTF)
- Inspect the actual sharpness of real background structures (e.g. trees, poles) at the same depth as the 3D object before adding defocus. Smartphone wide lenses (`~26 mm eq`) keep backgrounds mostly sharp (`~1.5–1.8 px` softness) — never apply heavy DSLR bokeh when background trees are sharp.
- **Smartphone night shutter & AF pull:** Match low-light 24 fps electronic exposure with Cycles `motion_blur_shutter ≈ 0.88–0.92` (`CENTER`) instead of `0.45`, and apply a short quadratic AF-pull defocus ramp (`~2.8–3.2 px → 0 px`) immediately after close-up foreground wipes exit the lens.
- Match adjacent bright-fixture **background light-wrap** (`~10–12%`), smartphone MTF softness (`~1.0 px`), background shadow black floor (zero pure `#000000`), and deterministic high-ISO grain.

## 5. Occlusion Safety Against Single-Frame Matting Failure
- Single-frame mattes (e.g. BiRefNet-V2) fail on close-up blurred skin (`< 10 cm` from lens), fast motion-blurred dark garment edges, and small exiting corner wipes.
- For in-place live-action occlusion (restoring the real actor over a 3D insert on the same plate), prefer **original plate RGB** (`fg_use_plate_rgb=True`) over extrapolated decontaminated RGB to eliminate outer grey fringe halos.
- Apply solid-core interior alpha hardening, outward edge dilation (`3–4 px` + soft `2 px` feather) on fast dark garment wipes, tighter low-cut (`~0.10`) on close fingertips, softly feathered corner-wipe ROI fallbacks (`>= 24–32 px`), and terminate 3D segments cleanly on the exact frame where `min_alpha == 255`.

## 6. Keyframe-First Look-Dev, Full Re-Composite Hygiene & Mandatory Gate 3 Critic
- Always render and visually inspect 5–6 representative keyframes + a 1:1 hero closeup (**QA-Gate 2**) before launching a multi-batch Cycles render, deduplicate static-camera segments (1 canonical EXR reused across identical poses), and include `camera_solve_cache_key` (content hash, never path-only) in render cache keys.
- Whenever compositor or matte logic changes, re-composite **every** affected segment (never leave older frames stale on disk) and clean blind camera-handling audio thumps with crossfaded ambient roomtone while preserving natural footsteps.
- **Mandatory Gate 3 Sign-Off:** Run an independent `film-critic` Gate 3 audit (mute-first + audio) on the exported master MP4 and resolve every P0/P1 regression to `APPROVE / PASS` before final user delivery.
