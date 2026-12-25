---
name: celstudio-animation-director
description: >-
  Direct and produce cohesive 2D animated editorial films, Photo-Sketch Fusion films,
  Instagram Reels, LinkedIn 4:5 shorts, Reusable Blueprints, Neural Depth/Metal renders,
  and MCP-orchestrated edits in CelStudio v10.1+. Activate whenever directing,
  storyboarding, animating, transitioning, or QA-auditing animated films on macOS.
  Don't use for static slide decks, pure text presentations, or single standalone images.
---

# CelStudio Animation Director (v10.1+)

Orchestrator for directing cohesive, living animated films in CelStudio v10.1+ rather than stitched slideshows. Non-negotiable invariants live in `rules/film-invariants.md`; independent visual audits run through the read-only `film-critic` subagent.

---

## 1. Mandatory 5-Gate Production Workflow

Follow these five gates **strictly in order**. Read the linked reference guide at each gate before executing it.

### Gate 0 — Story, Domain & World-State *(0 images, 0 video)*
- **Read first:** [01-narrative-abt-and-metaphor.md](./references/01-narrative-abt-and-metaphor.md) and [02-continuity-and-transitions.md](./references/02-continuity-and-transitions.md).
- Author `storyboard.json` containing:
  - `narrative_abt` (`and`, `but`, `therefore` — zero AAA lists or DHY sprawl) + 3-second human hook and explicit domain naming.
  - `world_state_registry` (`protagonist`, locked `domain_terms_locked`, locked `shape_grammar` per Gestalt Similarity, `color_script`).
  - Per scene: `duration_s`, `abt_role`, `acting_beat`, `motion_layers` (`primary` max 1 / `secondary` / `ambient`), `eye_trace_exit`, `transition_out` (`type`, `duration_frames` 24–36f, `scale_curve: "exponential"`, `zoom_anchor_xy`, `overlay_clear_before_transition_start_ms: 300`), and `vqqa_reality_checks`.
- **HARD STOP:** Present `storyboard.json` and await explicit user approval **before generating any image**.

### Gate 1 — Still Plates & Topology Audit
- **Read first:** [04-4x5-composition-and-reality-qa.md](./references/04-4x5-composition-and-reality-qa.md).
- Generate 4:5 depth-stacked background plates and protagonist key poses (horizon = eye level, A-to-B continuous paths, clean grounding, zero tangents, consistent Gestalt shapes).
- **Mandatory Audit:** Invoke the `film-critic` subagent (`read_file` only) on all Gate 1 stills + `storyboard.json`. Resolve every `FAIL` (`BLOCK`) before presenting stills to the user for approval.

### Gate 1.5 — 0-Credit 24 fps Animatic / Leica Reel
- **Read first:** [02-continuity-and-transitions.md](./references/02-continuity-and-transitions.md).
- Render a full **0-credit 24 fps MP4 Animatic** using Gate 1 stills, real captions (max 42 chars/line, max 2 lines, <=15–17 CPS, min 20f), temp audio / J-L cuts, and **real exponential transitions** (24–36f, up to 48f for major time-passage, or deliberate 0f hard cut).
- **EXPLICIT OVERLAY TIMING RULE:** Every caption, badge, and callout label must **finish fading completely to `opacity: 0` at least 6–8 frames (250–330 ms) BEFORE the transition's own start timestamp** — NOT merely before the outgoing scene's end timestamp — so zero overlays linger into the first half of a 24–36 frame blend. Incoming overlays fade in only 8–12 frames (330–500 ms) after landing.
- **Mandatory Audit:** Export transition start/mid/end strips + 360 px mobile strip and invoke `film-critic` (`BLOCK`/`APPROVE`).
- **HARD STOP:** Obtain explicit user approval of the Animatic **before spending any Flow video credits**.

### Gate 2 — Real Cel Acting & Living Environments
- **Read first:** [03-cel-acting-and-living-worlds.md](./references/03-cel-acting-and-living-worlds.md).
- **Chroma-Keyed Cels First:** Generate locked-camera protagonist motion on solid `#00FF00` greenscreen in Flow → `import_chroma_action` into **16–24 fps** transparent PNG cels (`type: "character"`, `actionClips`, `groundY = canvasH // 2`, `totalGreenSpillPx = 0`).
- **Zero "breathing-scale" hacks:** Never simulate acting by uniformly scaling a static PNG cutout. Require anticipation (6–12f), arcs, follow-through (4–8f), eye-lead, motivated thought-shift blinks (3–5f down, 1–2f closed, 2–4f up), and calm moving holds.
- **Living 24 fps Worlds:** Animate ambient environments (`type: "video"`, 9:16 vertical-padded locked-camera Flow clip cropped to target aspect) with low-contrast ambient life behind the foreground action, plus *Ma* holds (0.5–1.0 s post-reveal, 1–2 s closing poster frame).

### Gate 3 — Final Render, Strips & 360 px Mute Mobile Audit
- **Read first:** [04-4x5-composition-and-reality-qa.md](./references/04-4x5-composition-and-reality-qa.md).
- Render final 24 fps MP4 (`h264_videotoolbox`, BT.709, `gpu_accel=True, hw_accel=True`).
- Export: (1) transition strips covering pre-clear / start / mid / end / post-landing for every cut, (2) motion strips sampled **from the rendered MP4**, and (3) a 360 px mute-first mobile strip.
- **Mandatory Audit:** Run `film-critic` on the complete Gate 3 pack. Do not deliver while any `FAIL` (`BLOCK`) remains.

---

## 2. CelStudio Engine & Workspace Guardrails (v10.1+)

### Workspace, Sync & Packaging Topology
- **Live Runtime:** `/Users/ianropke/CelStudio` (Python: `/Users/ianropke/CelStudio/.venv/bin/python`, 56 MCP tools in `mcp_server.py`).
  - Films: `films/<filmId>/film.json` · Scenes: `scenes/<sceneId>/scene.json` · Models: `models/` (`scripts/install_v9_models.sh`).
- **Dual Sync & Release:**
  1. Run `/Users/ianropke/CelStudio/scripts/release_mac_app.sh` to compile Swift helpers (`vision_segment`, `depth_anything`, `metal_compositor`, `image_meta`), run all `tests/test_v*.py` suites, sync runtime + `bin/*` to `CelStudio.app`, and sync source-only to `/Users/ianropke/dev/celstudio/` (never commit `bin/`, `models/`, `dist/`, MP4 exports, or `raw-media/`).
  2. Run `/Users/ianropke/CelStudio/scripts/build_release_dmg.sh` to package and mount-verify `dist/CelStudio-v*-macOS.dmg` + `.zip`.
- **Non-Destructive Exports:** Keep earlier film renders side-by-side (`v3` untouched next to `v4`) for direct A/B comparison in Finder.

### Local-First Engine Capabilities (`0 DKK` Local Control)
- **Native 2D Motion (`engine/motion.py`, `engine/acting.py`):** Non-linear easing (`backOut`, `elasticOut`, `bounceOut`, `cubic-bezier`), parabolic `arc`/`arcX`, 8 fps `lineBoil`, `footLock.stridePx` (anti-moonwalk), premultiplied-alpha `motionBlur`, 1-call `ACTING_PRESETS`. (Do **not** use uniform `breathing` scaling on hero characters.)
- **Transitions (`engine/preview.py`):** Use `exp_scale(s0, s1, t)` and pass explicit `zoom_anchor_xy` / `zoom_anchor_in_xy` (preserved through `mcp_server.py` `create_film` and `update_film_clips`). Narrative transitions default to 26–32 frames @ 24 fps (`window-zoom-cut`, `cutaway-zoom-dive`, `motivated-zoom`, `brow-match-zoom`, `zoom-through`: 30f; `editorial-zoom-dissolve`: 26f; `dawn-dissolve`: 32f).
- **Auto-Landmarks & Compositing (`engine/rig_landmarks.py`, `engine/compositor.py`):** `detect_character_anchors`, `contactShadow`, Multiplane `dof`, `handheld` (keep `rotDeg: 0.0` for axis-aligned `_paste` fast-path, ~10× faster), ambient particles (`dust`, `steam`, `embers`, `rain`, `snow`), `filmGrade` (`sunlit_comic`, `warm_cinema`, `nordic_noir`, `vintage_16mm`).
- **Audio & Subtitles (`engine/audio_mix.py`, `engine/beats.py`, `engine/subtitles.py`):** Procedural `sfxTracks`, J/L-cuts (`audioLeadInMs`, `audioTailMs`), `autoDuck: true`, `analyze_music_sections`, macOS `say` + `whisper-cli` (`ggml-base.bin`). **Whisper `--prompt` rule:** pass a short noun glossary (e.g., `"Eibsee, Alps, Germany."`), never the full sentence. Keep silent post-credits stingers free of music/SFX (`-91.0 dB`).
- **Mixed Media, Neural Depth & Metal (`engine/mixed_media.py`, `engine/depth_matte.py`, `engine/neural_depth.py`, `engine/video_matte.py`, `engine/blueprints.py`):**
  - Apple Vision 2.5D slicing (`slice_photo_depth_layers`), Porter-Duff `blendMode`, `paperTexture` (`rice_paper.jpg`), geometry-locked `photoStyle`, `watercolorMask`, `scrapbookFrame`, `freezeFrame`, `inkPath` (maps/explicit diagrams only — never stray arrows on photos), `track_video_planar` (only attach if `meanConfidence >= 0.70`, rotation `±12°`, scale `0.75–1.25×`).
  - CoreML Depth V2 `depthParallax` & `fx.depthDof` (HUD overlays render **after** `depthDof`).
  - `occlusionMatteDir` (`vision_segment --batch`): empty frames stay `0` in `mode="person"`.
  - Match style strictly to genre: comic/hip-hop Reels use `sunlit_comic`/`lineBoil`/`motionBlur` (no watercolor borders); travel journals use `rice_paper.jpg`/`warm_cinema`/`watercolor-bleed`.
- **Non-Destructive Scene Versioning (`engine/scene_history.py`, MCP `scene_history`):**
  - Every mutating scene MCP tool records an atomic SHA-256-deduplicated snapshot under `.scene_history/<sceneId>/` before saving.
  - `scene_history` actions: `list`, `rollback` (reversible via `preRollbackSnapshotId`; respects HTTP 423 scene lock unless `force: true`), `diff` (structural JSON + 3-column `BEFORE | AFTER | DIFF x4` inline PNG), and `prune`.
  - Bounded retention (`CELSTUDIO_MAX_SCENE_SNAPSHOTS`, default 50) + LRU pruning via `scripts/prune_caches.py --history-mb 256 --overlay-mb 512`.
- **Deterministic Web Overlays (`engine/web_overlay.py`, mirrored byte-for-byte with CutStudio):**
  - Layer type `webOverlay` (or `vectorOverlay` with `preset: "web_overlay"`) renders post-grade via pure-Python stdlib Chrome DevTools Protocol (`--force-color-profile=srgb`, transparent alpha, offline `Fetch.enable` request blocker, single warm Chrome tab inside `heavy_compute_guard` with `start_new_session=True` + `os.killpg` teardown).
  - Template JS contract: implement `window.__STUDIO_RENDER_FRAME__(ctx)` (alias `__CEL_RENDER_FRAME__`) where `ctx` provides `{frame, totalFrames, fps, tMs, durationMs, progress, width, height, aspect, props}`; a deterministic virtual clock drives `performance.now()`/`Date.now()` and flushes queued `requestAnimationFrame`/`setTimeout` callbacks after each frame hook call.
  - Reusable templates live in `~/StudioLibrary/overlay_templates/<id>/` and resolve via `studio://overlay_template/<id>` (starter blueprint: `studio://overlay_template/editorial_callout`, `builtin://editorial_callout`). Content-addressed frames cache in `.overlay_cache/` and pre-warm once inside `render_film_mp4` before parallel chunk workers.
  - `validate_scene_qa` probes midpoint alpha, missing templates, JS exceptions, blocked network URLs, and actual `alphaBbox` against LinkedIn 4:5 / 9:16 Safe Zones.

### Creative & Technical Guardrails
- **Ground Truth Media First:** Request real reference photos/logos (e.g., actual FCK crest) and preserve likenesses.
- **Bubble Timing:** Keep speech/thought bubbles readable for **3.0–3.3 s** (full films) / **2.3–2.5 s** (trailers) — never tie `outMs` strictly to a brief `freezeFrame.holdMs`.
- **Safe Zones & Shortening:** Instagram 9:16 captions stay inside `top > 150px`, `bottom < H - 320px`. To shorten ~20% without dropping photos, remove duplicate morphs/bookends and assert `used_media == all_source_media`.
- **Title Cards:** Opening/closing `titleCard` layers stay crisp until pre-transition clear — remember to clear them **6–8 frames (250–330 ms) before transition start** whenever a narrative blend follows, or use deliberate 0f cuts.

---

## 3. Apple Silicon Render & QA Checklist

- **Workers & Encoding:** Pass `workers=4` with `-preset fast -crf 20` on 8-core Apple Silicon (avoid x264/Python contention). For muted Instagram uploads, remux via `ffmpeg -y -i with_audio.mp4 -c:v copy -an -movflags +faststart muted_ig.mp4`.
- **EXIF, Cover & Sub-Pixel Motion (v10.3.1):** Load stills via `ImageOps.exif_transpose()`, set `scale >= 1.15` on `fit: "cover"` / parallax layers, pass explicit `fitCenter: [cx, cy]` (LANCZOS) for off-center subjects in 9:16 (verify on a quick crop-preflight sheet via `read_file` before rendering), and rely on v10.3.1's floating-point `box` `_paste` fast-path + bilinear `render_depth_parallax_frame` (never integer `int(round(...))` crop+paste on `rotDeg: 0.0`, which causes visible `~0.6 px` crawl).
- **1970s Eastmancolor Grade & Participant Balance:** For 1970s documentary/Reel looks on bright daylight iPhone skies, use `eastman_70s` (`splitStrength: 0.55`, `saturation: 0.82`, `shadowLift: 0.060`, warm amber highlights) and disable `depthDof` on group shots so background faces stay sharp. When balancing screen time across named participants in a personal camera roll, inspect contact sheets visually first and present a quick portrait ID strip to confirm names before locking the edit.
- **Freeze-Sketch Frame-Lock:** On stylized overlay `sketch_v` at `inMs: at_ms`, set `trimStartMs = at_ms` and `freezeFrame = {"atMs": 0, "holdMs": hold_ms + 200}` (never copy `atMs: at_ms`).
- **Long Films (`> 90 s`):** Render per Act into `films/<filmId>/acts_cache/` using `_render_film_chunk_worker` (`max_workers=2, chunk_size=15`, passing full `resolved_clips`/`clip_spans`), then concat losslessly (`-c:v copy`). Always prepend `PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"`; store project scripts in `films/<filmId>/`.
- **Audio Silence Verification:** Run `ffmpeg -hide_banner -ss <start> -t <dur> -i out.mp4 -af volumedetect -f null -` (never `-v error`, which hides stats) to confirm `-91.0 dB` silent stingers.
- **Regression & Browser QA:** Attach `page.on('response', r => r.status() >= 400)` in Playwright UI checks; re-run all `tests/test_v*.py` suites after engine/server edits. Build synthetic test videos with Pillow (`PIL.ImageDraw`), not FFmpeg `drawbox=x='...+n*...'`.
- **Verified Large-File Delivery (`> 100 MB`):** If `gdrive` returns `403 RATE_LIMIT_EXCEEDED`, copy to `~/Library/CloudStorage/GoogleDrive-*/Mit drev/`, verify `shasum -a 256` and exact byte size before `rm`, and confirm `pgrep -il "Google Drive"`.
