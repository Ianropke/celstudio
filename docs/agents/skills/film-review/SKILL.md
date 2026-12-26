---
name: film-review
description: >-
  Independent, mute-first film review and QA audit workflow for already-created videos,
  MP4 exports, animatics, film drafts, LinkedIn 4:5 shorts, Reels, or still-plate packs
  (from CelStudio, CutStudio, Google Flow, or external tools). Extracts transition,
  motion, and 360 px mobile strips and delegates the verdict strictly to the read-only
  film-critic subagent. Don't use for planning or building a new film from scratch
  (use celstudio-animation-director) or for single standalone photos/static slide decks.
---

# Film Review (Independent Mute-First Audit)

Review any finished or in-progress film **without builder bias** by extracting deterministic visual strips and delegating the verdict strictly to the read-only `film-critic` subagent against `rules/film-invariants.md`.

---

## Mandatory 4-Step Review Workflow

### 1. Determine Input Type & Prepare Visual Evidence
- **Video / MP4 / MOV** (Gate 1.5 Animatic, Gate 3, or any finished film):
  **Always** run the strip extractor with `/Users/ianropke/CelStudio/.venv/bin/python` (pinned venv containing Pillow, NumPy, and `opencv-python-headless` for Farnebäck optical flow — running under system `python3` triggers an explicit `[WARN]` and skips optical flow probes):
  ```bash
  /Users/ianropke/CelStudio/.venv/bin/python \
    /Users/ianropke/.agents/skills/film-review/scripts/build_review_strips.py \
    --input "<path/to/video.mp4>" \
    --out-dir "<scratch_dir>/film_review"
  ```
  - Optional flags:
    - `--film-json "<path/to/film.json>"` (exact clip start timestamps, transition types, and `transitionMs`; auto-detected if a sibling `film.json` sits next to the video).
    - `--cuts "7.0,14.0,21.0"` (manual transition start timestamps in seconds if scene detection misses slow dissolves).
    - `--motion-samples 12` (default `12` evenly spaced frames across the full duration).
  - Outputs:
    - `01_motion_strip.png` (4-column full-film motion, cel acting, ambient life & *Ma* sampling)
    - `02_transition_strips.png` (5-column per cut: `PRE-CLEAR -300ms`, `START 0%`, `MID 50%`, `END 100%`, `POST +350ms`)
    - `03_mobile_360px_strip.png` (exact **360 px** native mobile-width cells for caption legibility, tangents & mute ABT check)
    - `04_scene_aliveness_strips.png` (5-column per scene `≥ 1.8 s`: 4 intra-scene timestamps + **amplified pixel-std motion heatmap**, measuring world motion outside top/bottom caption bands)
    - `05_physics_continuity_strip.png` (4-column per scene `≥ 1.8 s`: mid-frame w/ ROI guides, HSV **optical flow** visualization, temporal flow **sparkline** for `CV`/spikes, and **CIE LAB color-temp bar + light compass** with `ΔTemp`/`ΔL`/`ΔDir`)
    - `probe_summary.json` (resolution, fps, duration, codec, color space, audio/volumedetect, detected transitions, **per-scene `scene_aliveness` motion stats**, and **per-scene `scene_physics` optical-flow & LAB lighting continuity stats** + `physics_meta`)
  - Optional aliveness & physics flags:
    - `--skip-aliveness` (skip `04_scene_aliveness_strips.png` on ultra-quick smoke checks)
    - `--skip-physics-probes` (skip `05_physics_continuity_strip.png` and `scene_physics` Farnebäck/LAB probes)
    - `--exclude-top-pct 0.14` (default `0.14` excludes top caption band from numeric motion/flow %; set `0.0` for caption-free films)
    - `--exclude-bottom-pct 0.0` (default `0.0`; set e.g. `0.14` if bottom burned-in subtitles sit in frame)
- **Still Plates Only** (Gate 1 pre-animation check):
  Collect the exact image file paths (plus `storyboard.json` if present). Skip video extraction.

### 2. Reference Check (Optional, On-Demand)
Keep reviews fast. Only read these guides if you need threshold details for interpreting findings:
- Topology, tangents, 4:5 depth & 360 px caption limits: [04-4x5-composition-and-reality-qa.md](../celstudio-animation-director/references/04-4x5-composition-and-reality-qa.md)
- Transitions, exponential zoom & pre-clear timing: [02-continuity-and-transitions.md](../celstudio-animation-director/references/02-continuity-and-transitions.md)

### 3. Mandatory Independent Delegation (`film-critic`)
Invoke `invoke_subagent` with:
- `TypeName`: `"film-critic"`
- `Role`: `"Independent Film Critic"`
- `Prompt`: State which gate is audited (`Gate 1`, `Gate 1.5`, or `Gate 3 / Finished Film`), provide the **absolute paths** to:
  - `01_motion_strip.png`, `02_transition_strips.png`, `03_mobile_360px_strip.png`, `04_scene_aliveness_strips.png`, `05_physics_continuity_strip.png`, `probe_summary.json` (for video), **OR** the still image paths (for Gate 1),
  - Explicitly ask `film-critic` to inspect **`05_physics_continuity_strip.png`** alongside **`04_scene_aliveness_strips.png`** and cross-check **`scene_physics`** flags (`robot_metronome_flag`, `loop_reset_flag`, `pinned_overlay_flag`, `cross_scene_lighting_jump_flag`) in `probe_summary.json`, verifying **universal 6-dimension world aliveness & physical believability** matched to each scene's real-world setting/weather/time-of-day: context-appropriate activity, micro-physics & secondary motion, optical/light/reflection/shadow/lens causality, physical anchoring & camera-lock (zero floating/misaligned FX), temporal naturalness (no robotic metronome, loop pops, 2D vehicles on 3D curved tracks, cropped moving sprites, or `> 2 s` unintended character freezes), and proper respect for intentional stillness (*Ma* exception).
  - For **photoreal live-action 3D VFX** exports, also ask `film-critic` to audit section **(d2)**: cross-segment world lock/scale parity, foreground ray-occluded wet reflections (no glow under shoes), Contact AO `1 px` edge artifacts, matte/wipe edge halos, night shutter/AF-pull/light-wrap optical match, and audio handling bumps (`clean_audio_transition_noise()`). Always ensure all affected segments were re-composited after the latest compositor/matte change (zero stale frames).
  - When uncertain about solar angle/Kelvin, wind response, material PBR reflections, or realistic speeds/cadences, run the local **`world-grounding` MCP** tools (`get_lighting_and_sky`, `get_wind_and_motion_cues`, `get_material_optical_priors`, `get_kinematic_bounds`, `get_environment_checklist`) beforehand and include those objective baseline JSON excerpts for `film-critic` (without leaking creative intent or prompts).
  - `storyboard.json` if present (otherwise note that ABT/shape grammar must be judged strictly from the visible frames).
  - Do **NOT** leak creation prompts, intentions, or claims that technical QA passed — let `film-critic` judge only the rendered pixels.

**Hard rule:** Never self-approve or skip `film-critic`.

### 4. Report & Hold
Present `film-critic`'s output faithfully:
1. Overall Gate Verdict (`BLOCK` or `APPROVE`),
2. Mute-first 1-sentence ABT read,
3. Check Matrix `(a)`–`(e)` with exact timestamps/coordinates,
4. Blocking Defects & minimal surgical repair suggestions.
- If `film-critic` flags an apparent teleport/popping defect between sparse contact-sheet samples, you may extract a tight dense frame strip from the rendered MP4 around those exact timestamps to confirm or refute the finding before applying repairs (always report both `film-critic`'s raw verdict and the dense-frame evidence faithfully).

Do **not** modify any film, scene, or video file until the user approves which fixes to apply.
