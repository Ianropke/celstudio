---
trigger: glob
globs: "*direction*.json, **/*direction*.json"
---

# Motor-kapabiliteter & Safe Zones (CelStudio v11.2.0 / CutStudio v2.8.0)

Verificeret direkte mod `~/CelStudio/engine/direction.py` og `~/CutStudio/cutstudio/qa.py`. Enhver kreativ plan skrevet ind i `*direction*.json` skal sammensættes af disse faktisk eksisterende primitives og overholde `universal_ig_2026`.

## 1. Verificerede primitives (v11.2.0 / v2.8.0)

- **EASE-kontrakt (`direction_version: "2.0"`):** Stabilt opslagsobjekt `events: { "<id>": {...} }` + eksplicit `event_order: ["<id>", ...]`. Kirurgiske ændringer foretages med `apply_direction_patch` (RFC 6902 med `dry_run` + validering). Ældre `v1.0`/`v1.1` `shots`-arrays er bagudkompatible.
- **Render-profiler & pacing (`v11.2.0 / v2.8.0`):** `render_profile: "proxy" | "master"` (`proxy`: 540×960 / 960×540 @ 15 fps, springer BiRefNet/LaMa over, `BLENDER_WORKBENCH`, `render_scale: 1`, `libx264 ultrafast`). `pacing_mode: "beat_synced" | "scene_timed"` (`scene_timed` kræver ikke `beat_map.json`; bruger `duration_sec`/`duration_ms`).
- **Kildetyper & hybrid-lag (`source_type` & `overlay_layers`):** `source_type: "photo" | "video" | "blender_3d"` med `trim_start_sec`, `trim_end_sec`, `keep_source_audio`. `overlay_layers[]` sammensætter `blender_3d`, `prores_4444`, `png_sequence`, `grease_pencil` og `rgba_cutout` i `z_band` (`under_subject | over_subject | hud`) med 2D-keyframes (`x`, `y`, `scale`, `rotation_deg`, `opacity`, `linear | ease_out | ease_in_out`) samt `blend_mode` (`normal | screen | multiply | overlay | lighten`) og `full_canvas`.
- **Global Visual Glue & Travel Audio (`visual_glue` & `audio_mix`):** `visual_glue: { target_fps, grain_amount, grade_preset: "none" | "film_warm" | "cool_slate" | "mono_soft" }` påføres før post-grade overlays. `audio_mix` understøtter `music_track`, `voiceover_track`, `keep_clip_ambient`, `ambient_gain_db` og `ducking` (FFmpeg `sidechaincompress` med `threshold_db`, `reduction_db`, `attack_ms`, `release_ms`).
- **Offline Travel-skabeloner:** `builtin://location_card` (`location`, `region`, `time_label`) og `builtin://chapter_card` (`chapter_number`, `title`, `subtitle`) i `universal_ig_2026`.
- **Layouts (`SUPPORTED_LAYOUT_TYPES`):** `full`, `framed_4x3`, `split_2v` (foretrukken 9:16 `orientation: "stacked"` top/bund i sikkerhedsbåndet), `split_2h`, `split_3`, `grid_2x2`, `filmstrip`, `collage_zine`, `pip_stack`, `cutout_world`, `interlude_card`.
- **Masker (`SUPPORTED_SHAPE_MASKS`):** `iris_circle`, `diagonal_wipe`, `keyhole`, `blinds_bars`, `custom_svg_mask`.
- **Materialer & lag (`SUPPORTED_MATERIAL_OPS`):** `photo`, `pencil_sketch` (+ `line_boil`), `xerox`, `halftone_mono`, `duotone_accent`, `vhs_pal`, `film_16mm`, `fisheye`, `cutout_sticker`, `graphic_backdrop`, `watercolor`, `spiderverse`, `silhouette`, `digital_glitch`, `pixel_sort` (med `target_layer: "all" | "fg_only" | "inpainted_bg_only"` og `edge_randomness_pct`), `hsv_color_key`, `thermal_flir`, `night_vision_ir`.
- **Temporal & Echo:** `stepped_fps`, `frame_echo` (`frames` 2–6, `decay` i `(0, 1)`, `blend_mode: "alpha" | "screen" | "lighten"`).
- **Fritlægning & 2.5D-parallax:** `BiRefNet-V2_lite-DIS5K` FP16 (`CPUExecutionProvider`) + Color Decontamination + `LaMa` opset 17 (`CoreMLExecutionProvider`). Hold 2.5D-parallax bag fritlagt forgrund inden for **10–20 %** lateral forskydning med **10–15 %** crop-margin; reducer til ≤ 12 % foran skarpe perspektivgitre. Send udelukkende kamerafotos gennem `BiRefNet-V2` — flad 2D- og cel-shaded 3D-grafik skal leveres med native RGBA (`film_transparent = True`).
- **Rytme, triggers & lyd (`beat_map v1.1`):** Events `beat`, `downbeat`, `kick`, `snare`, `accent`, `onset`, `drop` (adaptiv kick/snare-detektion). Trigger-fx: `scale_pop`, `rgb_shift`, `invert_flash`, `shake`, `material_swap`, `material_toggle`, `pip_push`, `bg_color_cycle`, `speed_lines`, `interlude_flash`, `digital_glitch`, `mask_pulse`, `mask_toggle`. CutStudio-klip-FX: `StutterEvent` og motion-blurred `whip_left`/`whip_right`.
- **Sangtekster & 2× overlays:** `lyrics_map.json` via `stable-ts[mlx]` forced alignment (eller auto-transskription), offline skrifttyper i `~/StudioLibrary/fonts/`, `render_scale: 2` og `lyrics.mode: "kinetic_line" | "word_pop" | "karaoke_fill"` i `z_band: "under_subject" | "over_subject" | "hud"`.
- **Valgfri elementer & 3D:** Opt-in `hero_transforms` (`provider: "auto" | "local" | "flow" | "gemini"`, `gemini-nano-banana-3` native RGBA cutout, typisk 2–4 pr. film) og `blender_3d` (`template: "cel_3d_typography" | "style_atome_stage" | "splat_camera_pass"`, `z_band: "under_subject" | "over_subject" | "hud" | "full_clip"`, `max_batch_frames` 1–60, uden `Apply Transform` på splats).

## 2. Compositing Z-Order & Visual Glue (verificeret mod kode)

Verificeret direkte mod `engine/layouts.py`, `engine/preview.py` og `engine/compositor.py`:

- **Lag-rækkefølge i `layers[]` (`engine/layouts.py`):** For `full` (med `BiRefNet-V2` + `LaMa`), `framed_4x3` (med planes), `cutout_world` og `pip_stack`:
  1. Baggrund (`shot_bg` / `framed_bg` / `world_bg` / `pip_base`, dvs. `inpainted_bg` når planes er aktive).
  2. `z_band: "under_subject"` (`rgba_cutouts`, `overlay_layers`, `typography`).
  3. Forgrund (`shot_fg` / `framed_fg` / `subject_fg` / `pip_card_*`; ved `framed_4x3` med `breakout: true` tegnes `frame_gate` *før* `breakout_fg`).
  4. `z_band: "over_subject"` (`rgba_cutouts`, `overlay_layers`, `typography`).
  5. `z_band: "hud"` (`overlay_layers`, `typography`) og `shot.web_overlays` (default `z_band: "hud"`).
- **Mellemlag mellem `inpainted_bg` og `BiRefNet-V2`-forgrund (`engine/preview.py`):**
  - **Ja**, grafik/lys (`image`/`rgba_cutout`, `rgbaSequence`/`blender_3d`, `video`, `interludeCard`) med `z_band: "under_subject"` tegnes mellem `shot_bg` og `shot_fg`.
  - **Gotcha ved `enable_depth: true` (`depth_im is not None`):** `preview.py` udskyder *alle* `HUD_TYPES` (`subtitle`, `titleCard`, `bubble`, `vectorOverlay`, `webOverlay`) til **efter** `apply_depth_aware_bokeh` og dermed **foran `shot_fg`**. En `webOverlay` i `under_subject` ligger derfor kun reelt bag `shot_fg`, når `enable_depth` er `false`; med depth map skal baggrunds-grafik/lys leveres som ikke-`HUD_TYPES` (`rgba_cutout`, `png_sequence`, `blender_3d`).
- **Pre-grade vs. post-grade rækkefølge (`engine/preview.py`):**
  - `_is_post_grade_layer()` respekterer eksplicit `postGrade` på laget. `_make_hybrid_overlay_layers()` og `_make_typography_layers()` sætter `postGrade: (z_band == "hud")`; `under_subject` og `over_subject` er dermed pre-grade, mens `hud` og `shot.web_overlays` (default `post_grade: true`) er post-grade.
  - Render-pipeline efter `pre_grade_layers`: `ambient` → `speed_lines` → `globalMaterials` → `digital_glitch` → `shapeMask` → `interlude_flash` → (`paperTexture`, `cmykSplit`, `invertAmount`, `filmGrade` via Metal el. CPU) → `visual_glue` → `post_grade_layers`.
- **`visual_glue` når `grade_preset: "none"` (`engine/compositor.py` & `engine/preview.py`):**
  - Ingen farvetint, kontrast- eller mætningsændring (`tint = [1.0, 1.0, 1.0]`).
  - Tidlig return (no-op) sker **kun**, hvis `render_profile == "proxy"` (`proxy_fast=True`) **eller** `grain_amount <= 0.001`.
  - Ved `render_profile == "master"` og `grain_amount > 0.001` påføres **stadig** temporal korn (2×2 block-upscaled Gaussian noise, `std = grain_amount * 18.0`, seed pr. 40 ms mod 997).
  - `visual_glue.target_fps`: hvis sat og `< eff_sc_fps - 0.1`, kvantiserer `preview.py` `t_layer` via `quantize_stepped_time(t, target_fps)` for alle pre-grade-lag uden eget `steppedFps` (uafhængigt af `grade_preset`; gælder ikke `is_realism` eller `post_grade_layers`).

## 3. Instagram 2026 Safe Zones (`universal_ig_2026`)

| Zone | Normaliseret (`1080×1920`) | Pixels |
|---|---|---|
| Universelt sikkerhedsbånd | `x ∈ [0.056, 0.880]`, `y ∈ [0.148, 0.781]` | `x: 60–950 px`, `y: 285–1500 px` (fri af højre 130 px knapkolonne) |
| Primær tekst- / lyrics-zone | `y ∈ [0.547, 0.703]` | `y: 1050–1350 px` |
| Åbnings-hooks | `y ≥ 0.156` | `y ≥ 300 px` |

## 4. R&D-adskillelse

Produktionskørsler bruger **udelukkende** verificerede primitives ovenfor (R&D-forslag er forbudt, medmindre brugeren eksplicit skriver `mode=r&d`). Ved `mode=r&d` samles ikke-implementerede idéer under `## R&D-forslag (ikke i motor endnu)` i koncept-artifaktet og udelades helt fra `direction.json`.

## 5. Custom Compositor, Pre-Master Matting & Teardown (Gotchas)

- **Én sandhedskilde for overgangstider:** Læs altid `transition_out.duration_frames` direkte fra `direction.json` og send `transInSec` ind i HTML-overlays (`inDelay = transInSec + 0.33 s`). Hardcod aldrig `0.75 s` eller fast `inDelay` (forårsager tekstlæk midt i `iris_circle`-overgange).
- **Hard-clip efter `pan_x`/`scale`:** Klip altid portræt-/cover-lag til `universal_ig_2026` (`x: 60–950 px`, `y: 294–1065 px` v. `1080×1920`) *efter* skalering og panorering, så ingen kant lækker ind i Instagrams højre 130 px ikonkolonne.
- **Blender cache-key-match:** Slå kun pre-renderede Blender-frames op via eksakt `compute_blender_cache_key(...)` — **aldrig** kun via `totalFrames` (ellers risikeres stale cache ved `y_ratio`/tekst-patches). Slet gamle cache-mapper ved re-render.
- **Chrome CDP teardown:** Brug altid CelStudios indbyggede `engine.web_overlay._CDPSession` (aldrig ad-hoc Chrome-launchere) for at undgå efterladte headless Chrome-processer; verificér `0` lingering `Blender`/`Chrome`-processer efter render.
- **Pre-master `BiRefNet-V2`-gate (alle `portrait_25d`):** Kør *alle* `portrait_25d`-portrætter gennem `BiRefNet-V2` i én sekventiel batch → inspicér samlet `cutout_check_sheet` via `read_file` **før** fuld `master`. Solidifér/crop semitransparente huller i lyst tøj mod lys baggrund (`plate_rgb` i indre silhouette-maske), og skift fail-closed svage/tangent-ramte cutouts til `framed_4x3` arkiv-ramme frem for at tvinge dem igennem.
- **WCAG AA på små overlays (`18–20 px`):** Verificér ≥ 4,5:1 nominal hex-kontrast på sekundær tekst/outro/top-bar (fx `#B5381A` på creme `#F1E8D5` og `#F26D4B` på `#141414` i stedet for ren `#D94B27`).
- **Motion-plate z-order, `inMs` & lige preview-højder (`Metro 2027`-gotchas):** Auditér `bg_video` mod statisk kildebillede for uønskede indbagte biler/objekter; læg spor-/gulvgrafik *under* bevægende subjekter (ikke i `postGrade` SVG); sæt indgående overlay `inMs >= incoming_transition_ms + 330`; brug kun bredder i `render_scene_frame` som giver *lige* 4:5-højde (`width=720`/`1080`, aldrig `540`).
- **Live-action 3D VFX (`v11.3` — `photoreal_vfx_invariants.md`):** Brug `refine_k1=False` (pinhole-paritet med Blender) + blur-invariante nat-beacon tracks + `midground_anchor_lock` og PnP-låst statisk sekundærkamera mod de samme 3D-landemærker; **målte 3D-lyskilder** (triangulér synlige gadelamper/armaturer + pælerække-fill — aldrig front-blæsende *"2013 CG spotlights"*), `fg_use_plate_rgb=True` ved in-place okklusion (nul halo), unpremultiplied Contact AO (`ao_rgb / max(ao_a, 0.15)`), **to-lags våd refleksion** (mørk silhuet-himmelokklusion + Cycles specular) med forgrunds-ray-okklusion, Cycles nat-shutter `0.88–0.92` (`CENTER`) med QA-Gate 2 keyframes + statisk EXR-deduplikering, AF-pull rampe + light-wrap (`~10–12%`), `clean_audio_transition_noise()`, og **re-composite alle berørte segmenter** efter enhver compositor/matte-ændring før obligatorisk `film-critic` Gate 3-audit.
- **Hands-Off Studio Loop (`preflight`, `draft_pipeline`, `render_qa`):** Kør `scripts/preflight.py` (verificerer FFmpeg, Blender, Chrome, `stable-ts`, `BiRefNet`, RAM/disk) før idéudvikling; brug `scripts/draft_film.py` til resumable `proxy`-varianter i `Rute B-Light`, og kør `engine/render_qa.py` (sorte/frosne frames, LUFS/True Peak, kantbeskårne ansigter) automatisk efter render *før* kold `film-critic`-audit.
