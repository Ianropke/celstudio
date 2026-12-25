---
trigger: glob
globs: "**/*blender*.py, **/*.blend"
---

# Blender 5.3 Headless API & M1 8 GB RAM Invariants

Apply these non-negotiable rules whenever authoring or modifying Blender Python scripts or `.blend` scenes in CelStudio/CutStudio:

1. **Render Engine (`BLENDER_EEVEE` only as default):**
   - Always set `scene.render.engine = "BLENDER_EEVEE"` (or `"BLENDER_WORKBENCH"` for flat graphic passes).
   - **Never** use the removed `"BLENDER_EEVEE_NEXT"` identifier.
   - **Never** default to Cycles on Apple Silicon 8 GB Unified Memory.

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
