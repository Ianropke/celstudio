---
trigger: glob
globs: "**/*blender*.py, **/*.blend"
---

# Blender 5.3 Headless API & M1 8 GB RAM Invariants

Apply these non-negotiable rules whenever authoring or modifying Blender Python scripts or `.blend` scenes in CelStudio/CutStudio:

1. **Render Engine (`BLENDER_EEVEE` default; Cycles kun ved photoreal live-action VFX):**
   - Always set `scene.render.engine = "BLENDER_EEVEE"` (or `"BLENDER_WORKBENCH"` for flat graphic/proxy passes) for stylized 3D, typography, and graphic overlays.
   - **Never** use the removed `"BLENDER_EEVEE_NEXT"` identifier.
   - **Cycles exception (`hybrid` photoreal VFX only):** Cycles is permitted strictly for live-action 3D VFX integration (`photoreal_vfx_invariants.md`, e.g. night shutter `0.88–0.92`, physical wet specular) — and **only** with mandatory QA-Gate 2 (5–6 keyframes + 1:1 closeup before batch render), static-camera EXR deduplication, and `max_batch_frames <= 60` under M1 8 GB RAM limits.

2. **Removed APIs & 5.3 Pass Names:**
   - **Never** import `bgl` (removed in Blender 4+/5.x); use `gpu` if custom drawing is ever needed.
   - Use Blender 5.3 pass names (`Depth`, `Diffuse Color`), never deprecated 3.x pass aliases.

3. **3D Gaussian Splats (`.ply`, `.spz`, `.glb`/`.gltf`):**
   - Import natively via `bpy.ops.wm.spz_import`, `bpy.ops.wm.ply_import`, or `bpy.ops.import_scene.gltf`.
   - **NEVER** call `bpy.ops.object.transform_apply` (`Apply Transform`) on imported Gaussian Splats (known Blender 5.3 limitation that corrupts splat covariance/orientation).
   - Enforce 8 GB RAM size guards (warn > 250 MB, hard stop > 500 MB).

4. **Native RGBA Transparency (No Neural Matting on Stylized 3D):**
   - For all 3D typography, cutouts, and foreground overlays, render with `scene.render.film_transparent = True`, `color_mode = "RGBA"`, and validate output via `validate_transparent_rgba`.
   - **Never** route stylized Blender renders through `neural_planes.py` (`BiRefNet-V2_lite-DIS5K` returns near-empty masks on flat/stylized graphics).

5. **M1 8 GB RAM Isolation & Batch Chunking:**
   - Always invoke headless via `blender -b --factory-startup -P <script.py> --python-exit-code 1 -- <job.json>`.
   - Chunk any render longer than **60 frames** into sequential `-s <start> -e <end>` batches, monitor Peak RSS (< 2.800 MB/batch), and guarantee full subprocess teardown (`0` lingering `blender` processes).
   - Never run Blender concurrently with `BiRefNet-V2`, `LaMa ONNX`, `stable-ts[mlx]`, or headless Chrome CDP.
