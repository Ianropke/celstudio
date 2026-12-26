# CelStudio — Lokalt 2D/3D-Animations-, Musikvideo-, Rejsefilm- & VFX-Værksted (0 kr.)

CelStudio er et selvstændigt, lokalt filmværksted på Apple Silicon (8 GB RAM-budget) bygget til både **visuel direktion i browseren (`server.py`)** og **AI-styret produktion via MCP (`mcp_server.py`: 5 kompakte værktøjer som standard, 65+ fulde værktøjer med `STUDIO_MCP_PROFILE=full`)** — 100 % lokalt uden betalte runtime-API'er.

## Hurtigstart & Hands-Off Kommandoer

- **Tjek miljøet før start (Preflight):**
  ```bash
  python scripts/preflight.py
  ```
- **Fra materiale til udkast (genoptagelig multi-variant proxy-pipeline med automatisk QA):**
  ```bash
  python scripts/draft_film.py sommer_udkast --media-dir /sti/til/fotos --audio /sti/til/sang.mp3
  ```
- **Kør test-suiten (auto-discovery + eksplicit skip-rapport):**
  ```bash
  python scripts/run_tests.py
  ```

## Nyeste kapabiliteter (v11.2 – v11.3+)

- **Hands-Off Draft Pipeline (`engine/draft_pipeline.py`, `scripts/draft_film.py`, MCP `draft_film_variants`):** Scouter en mediemappe read-only (`photo_scout`), analyserer valgfri musik (`beats`), bygger 1–3 blueprint-varianter (`travel_watercolor`, `comic_reel`, `event_trailer`), renderer hurtige proxy-MP4'er (540p, `workers=2`) med atomisk genoptagelse (`draft_state.json`) og kører automatisk post-render QA.
- **Deterministisk Post-Render QA (`engine/render_qa.py`, MCP `qa_rendered_video` & `render_cel_project(..., runQa=True)`):** Fanger sorte frames (`blackdetect`), frosne frames (`freezedetect`), lydniveau/klipning (`ebur128` LUFS + True Peak), mulige afskårne ansigter og fletter `validate_scene_qa` safe-zone-tjek ind før du ser filmen.
- **Miljø-Preflight (`engine/preflight.py`, `scripts/preflight.py`, MCP `studio_preflight`):** Verificerer Python, FFmpeg/VideoToolbox, Blender, Chrome, Swift-helpers, CoreML/Whisper-modeller, ledig diskplads og anbefalet worker-antal på 8 GB Apple Silicon.
- **v11.3 Photorealistic 3D VFX Pipeline (`engine/vfx_*.py`, `docs/agents/rules/photoreal_vfx_invariants.md`, `docs/agents/skills/celstudio-photoreal-vfx/SKILL.md`):** Deterministisk VFR→CFR ingest, BiRefNet-V2 + Depth Anything V2 mattes, rotation-first camera matchmove, Blender Cycles Metal multi-pass EXR og lineær float32-compositing.
- **v11.2 Compact MCP, Proxy Render Profile & Hybrid Direction (`engine/direction.py`, `engine/blender_bridge.py`):** 5 kompakte MCP-værktøjer (`STUDIO_MCP_PROFILE=compact`), hurtig `render_profile="proxy"` (540p/15fps + Blender Workbench), samt `world-grounding` MCP (`mcp/world_grounding/`).

## 1-klik opstart på Mac (M1 / M2 / M3 / M4)

1. Dobbeltklik på **`start-mac.command`** (eller kør `./start-mac.command` i Terminal).
2. *(Valgfrit — til lokal RIFE Metal 2×/4× interpolation til subtile mikrobevægelser):*  
   Dobbeltklik på **`install-rife-mac.command`**.
3. *(Anbefalet — til Instagram-klar H.264 `.mp4`, multi-track lydmix, video tracking og chroma-udtræk):*
   ```bash
   brew install ffmpeg
   ```

## Hvad CelStudio v9.1 tilføjer ("Reusable Film Blueprints & 1-Click macOS DMG")

- **Genbrugelige Film Blueprints (`engine/blueprints.py`, `+ Blueprint` i UI):** 3 kuraterede skabeloner (`travel_watercolor`, `comic_reel`, `event_trailer`), som automatisk scanner en fotomappe (EXIF/kronologisk sortering), genererer lås-sikrede flerscene-projekter og `film.json`, tilføjer CoreML Depth V2 3D-parallakse/bokeh på hero-skud, Safe Zone-titler samt valgfri macOS-speak + Whisper karaoke-undertekster med `autoDuck`.
- **1-kliks macOS `.dmg` & GitHub Release (`scripts/build_release_dmg.sh`, `.github/workflows/release.yml`):** Kompilerer alle 3 Swift-helpers (`vision_segment`, `depth_anything`, `metal_compositor`), kører samtlige 8 testsuiter og pakker en selv-verificeret, ad-hoc-signeret `CelStudio-v*-macOS.dmg` + UTF-8 `.zip` + `SHA256SUMS.txt` uden brugerdata.
- **48 MCP v9.1.0-værktøjer:** Tilføjer `list_film_blueprints` og `build_film_from_blueprint`.

## Hvad CelStudio v9.0 tilføjer ("Neural Depth, Metal GPU & Local Voice/Subtitles")

- **CoreML Depth Anything V2 (`scripts/depth_anything.swift`, `engine/neural_depth.py`):** Beregner ægte monokulære 3D-dybdekort lokalt på Apple Neural Engine / GPU, driver ægte 3D-dybdeparallakse (`depthParallax`), CoreML-dybdeskarphed (`fx.depthDof`) og Neural 2.5D-slicing (`slice_photo_depth_layers(..., use_neural_depth=True)`).
- **Persistent Metal / CoreImage GPU Compositor (`scripts/metal_compositor.swift`, `engine/gpu_compositor.py`):** Persistent daemon med delt `CIContext` på Metal GPU til batched post-FX (`depthDof`, `paperTexture`, `cmykSplit`, `filmGrade`) via binær stdio — ca. **5,5× hurtigere** på `1080×1920` end CPU Pillow/NumPy.
- **Lokal Whisper.cpp Undertekster & macOS Voiceover (`engine/subtitles.py`):** On-device transskribering (`whisper-cli` + `models/ggml-base.bin`) med ord-tidsstempler + macOS `say` voiceover + `karaoke` / `kinetic` / `comic` / `editorial` undertekster i Instagram Safe Zones.
- **On-Demand Lokale Vægte (`scripts/install_v9_models.sh`):** Downloader `DepthAnythingV2SmallF16.mlpackage` og `ggml-base.bin` idempotent lokalt til `models/` (0 kr., aldrig checket ind i Git).
- **46 MCP v9.0.0-værktøjer & Live UI-Kontrol (`static/index.html`, `static/scene.js`):** Nye UI-toggles (`Metal GPU`, `Captions`, live hardware-badge `#v9HwBadge`) og 6 nye MCP-værktøjer (`estimate_depth_map`, `apply_depth_parallax_fx`, `transcribe_audio_subtitles`, `add_subtitle_track`, `generate_voiceover_and_captions`, `benchmark_metal_compositor`).

## Hvad CelStudio v8.4 tilføjer ("Video Matting & Smart Director Platform")

- **Frame-by-Frame Video Person/Subject Matting (`engine/video_matte.py`, `scripts/vision_segment.swift --batch`):** Udtrækker tidskodede alpha-mattes direkte fra real-life videoklip i én delt `CIContext`-kørsel, så tekst, ruter og 2D-animation kan glide naturligt **bag** bevægelige personer via `occlusionMatteDir`.
- **Hardware-Accelereret H.264 Eksport (`h264_videotoolbox`):** `render_film_mp4(..., hw_accel=True)` bruger Apple Silicon VideoToolbox (`-allow_sw 1`) med automatisk fald tilbage til `libx264`.
- **Automatisk Musik-Ducking & Sektionsanalyse (`engine/audio_mix.py`, `engine/beats.py`):** `autoDuck` dæmper musiksporet dynamisk omkring aktive SFX-/taleboble-vinduer (`duckDb`, `duckAttackMs`, `duckReleaseMs`), og `analyze_music_sections` kortlægger taktslag til `intro`, `buildup`, `drop`, `chorus`, `quiet` og `outro`.
- **Smart Scrub Preview, Projektfilter & Feedback-Pins Loop (`static/scene.js`, `engine/agent_tools.py`):** Pause-scrubbing viser rigtig server-renderet PNG-preview (`Smart Preview`), sidebaren filtrerer scener pr. projekt/film (`/api/projects/summary`), og agenter kan liste/løse fastgjorte feedback-pins via `/api/feedback/open`, `/api/feedback/resolve` og 40 MCP-værktøjer.
- **Én-Kommando Mac App & Git Release Sync (`scripts/release_mac_app.sh` + GitHub Actions CI):** Kompilerer `bin/vision_segment`, kører alle 6 testsuiter (`test_v3`–`test_v84`), synkroniserer runtime til `CelStudio.app` og spejler kildekoden rent til GitHub-klonen.

## Hvad CelStudio v8.2 tilføjer ("Photo-Sketch Fusion")

### 1. Blend Modes, Akvarel-Masker & Fysisk Papir (`engine/sketch_fusion.py`)
- **Blend Modes pr. lag (`blendMode`):** `normal`, `multiply`, `soft_light`, `overlay` og `screen` med Porter-Duff alfa-komposition — så håndtegnet blæk lader fotoets farver skinne igennem.
- **Våd Akvarel- & Revne Kanter (`watercolorMask` & `watercolor-bleed` overgang):** Erstatter skarpe rektangler og spøgelses-crossfades med organiske akvarelkanter + pigment-bloom langs våde rande.
- **Global Papirtekstur (`fx.paperTexture` / `Paper Texture`-knap):** Binder rigtige fotos, video og håndtegnede elementer ind i samme fysiske rispapir-/akvarelkorn.
- **Skitsebogs-Collage (`scrapbookFrame` & `titleCard`):** Organiske revne fotoark med blød skygge, halvgennemsigtig washi-tape og redaktionel serif-typografi i Instagram Safe Zones.

### 2. Lokal Apple Vision Dybde-Slicing & Geometri-Låst Ink (`engine/depth_matte.py`, `scripts/vision_segment.swift`)
- **2.5D Dybde-Slicing (`segment_and_slice_depth`):** Splitter et enkelt foto i `layer_bg.png`, `layer_mid.png`, `layer_fg.png` (via `VNGenerateForegroundInstanceMaskRequest` / `VNGeneratePersonSegmentationRequest`) og `layer_ink.png` så ruter og 2D-figurer kan bevæge sig bag bjerge og forgrundsobjekter med ægte parallakse.
- **Geometri-Låst `photoStyle` & `extract_photo_ink`:** Animerer ethvert foto eller videoklip glidende `0–100%` mellem håndtegnet blækskitse/akvarel og ægte foto uden dobbelte "spøgelses-bjerge".

### 3. Selvtegnende Blæk-Ruter, Freeze-Sketch & 2-Punkts Video Tracker (`engine/mixed_media.py`)
- **Animeret `inkPath` (`add_ink_path_layer`):** Catmull-Rom blækstreger, pile og rejsenoter (`markers`) med 8 fps `lineBoil`, der tegner sig selv frem langs ruten eller ind i videoklip.
- **Freeze-Sketch Beats (`freezeFrame` + `photoStyle` / `build_freeze_sketch_beat`):** Fryser rigtig video midlertidigt, forvandler øjeblikket til akvarel+blæk med en håndtegnet note og tøer derefter glidende op igen.
- **2-Punkts Planær Video Tracker (`track_video_planar`):** Sporer både position, rotation (`deg`) og relativ skala hen over håndholdte iPhone-optagelser.

### 4. Fuldt Animations-, Lyd- & QA-Fundament fra v8.0/v8.1
- **Auto-Landmarks (`detect_character_anchors`)**, **Acting Presets (`apply_acting_preset`)**, **Organisk Øjenblink (`eyeBlink`)** og **2D Puppet Rigs (`build_puppet_rig`)**.
- **Anti-"Sticker" Compositing (`engine/compositor.py`):** Kontaktskygger, Multiplane DOF, handheld kameradrift, 5 partikelpresets og global `filmGrade`.
- **Multi-Core H.264 MP4**, **FFmpeg Multi-Track Lyd (`audio_mix.py`)**, **Lokal Lip-Sync (`lipsync.py`)**, **`validate_scene_qa`** og **34 MCP v8.2-værktøjer (`mcp_server.py`)**.
