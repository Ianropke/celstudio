---
trigger: glob
globs: "*direction*.json, **/*direction*.json"
---

# Motor-kapabiliteter & Safe Zones (CelStudio v11.1.0 / CutStudio v2.7.1)

Verificeret direkte mod `~/CelStudio/engine/direction.py` og `~/CutStudio/cutstudio/qa.py`. Enhver kreativ plan skrevet ind i `*direction*.json` skal sammensættes af disse faktisk eksisterende primitives og overholde `universal_ig_2026`.

## 1. Verificerede primitives (v11.1.0 / v2.7.1)

- **EASE-kontrakt (`direction_version: "2.0"`):** Stabilt opslagsobjekt `events: { "<id>": {...} }` + eksplicit `event_order: ["<id>", ...]`. Kirurgiske ændringer foretages med `apply_direction_patch` (RFC 6902 med `dry_run` + validering). Ældre `v1.0`/`v1.1` `shots`-arrays er bagudkompatible.
- **Layouts (`SUPPORTED_LAYOUT_TYPES`):** `full`, `framed_4x3`, `split_2v` (foretrukken 9:16 `orientation: "stacked"` top/bund i sikkerhedsbåndet), `split_2h`, `split_3`, `grid_2x2`, `filmstrip`, `collage_zine`, `pip_stack`, `cutout_world`, `interlude_card`.
- **Masker (`SUPPORTED_SHAPE_MASKS`):** `iris_circle`, `diagonal_wipe`, `keyhole`, `blinds_bars`, `custom_svg_mask`.
- **Materialer & lag (`SUPPORTED_MATERIAL_OPS`):** `photo`, `pencil_sketch` (+ `line_boil`), `xerox`, `halftone_mono`, `duotone_accent`, `vhs_pal`, `film_16mm`, `fisheye`, `cutout_sticker`, `graphic_backdrop`, `watercolor`, `spiderverse`, `silhouette`, `digital_glitch`, `pixel_sort` (med `target_layer: "all" | "fg_only" | "inpainted_bg_only"` og `edge_randomness_pct`), `hsv_color_key`, `thermal_flir`, `night_vision_ir`.
- **Temporal & Echo:** `stepped_fps`, `frame_echo` (`frames` 2–6, `decay` i `(0, 1)`, `blend_mode: "alpha" | "screen" | "lighten"`).
- **Fritlægning & 2.5D-parallax:** `BiRefNet-V2_lite-DIS5K` FP16 (`CPUExecutionProvider`) + Color Decontamination + `LaMa` opset 17 (`CoreMLExecutionProvider`). Hold 2.5D-parallax bag fritlagt forgrund inden for **10–20 %** lateral forskydning med **10–15 %** crop-margin; reducer til ≤ 12 % foran skarpe perspektivgitre. Send udelukkende kamerafotos gennem `BiRefNet-V2` — flad 2D- og cel-shaded 3D-grafik skal leveres med native RGBA (`film_transparent = True`).
- **Rytme, triggers & lyd (`beat_map v1.1`):** Events `beat`, `downbeat`, `kick`, `snare`, `accent`, `onset`, `drop` (adaptiv kick/snare-detektion). Trigger-fx: `scale_pop`, `rgb_shift`, `invert_flash`, `shake`, `material_swap`, `material_toggle`, `pip_push`, `bg_color_cycle`, `speed_lines`, `interlude_flash`, `digital_glitch`, `mask_pulse`, `mask_toggle`. CutStudio-klip-FX: `StutterEvent` og motion-blurred `whip_left`/`whip_right`.
- **Sangtekster & 2× overlays:** `lyrics_map.json` via `stable-ts[mlx]` forced alignment (eller auto-transskription), offline skrifttyper i `~/StudioLibrary/fonts/`, `render_scale: 2` og `lyrics.mode: "kinetic_line" | "word_pop" | "karaoke_fill"` i `z_band: "under_subject" | "over_subject" | "hud"`.
- **Valgfri elementer & 3D:** Opt-in `hero_transforms` (`provider: "auto" | "local" | "flow" | "gemini"`, `gemini-nano-banana-3` native RGBA cutout, typisk 2–4 pr. film) og `blender_3d` (`template: "cel_3d_typography" | "style_atome_stage" | "splat_camera_pass"`, `z_band: "under_subject" | "over_subject" | "hud" | "full_clip"`, `max_batch_frames` 1–60, uden `Apply Transform` på splats).

## 2. Instagram 2026 Safe Zones (`universal_ig_2026`)

| Zone | Normaliseret (`1080×1920`) | Pixels |
|---|---|---|
| Universelt sikkerhedsbånd | `x ∈ [0.056, 0.880]`, `y ∈ [0.148, 0.781]` | `x: 60–950 px`, `y: 285–1500 px` (fri af højre 130 px knapkolonne) |
| Primær tekst- / lyrics-zone | `y ∈ [0.547, 0.703]` | `y: 1050–1350 px` |
| Åbnings-hooks | `y ≥ 0.156` | `y ≥ 300 px` |

## 3. R&D-adskillelse

Konceptuelle idéer, effekter eller teknologier der endnu ikke findes på ovenstående liste, samles altid under overskriften `## R&D-forslag (ikke i motor endnu)` i koncept-artifaktet og udelades helt fra `direction.json`.
