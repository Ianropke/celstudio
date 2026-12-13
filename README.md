# CelStudio v8.4 — Video Subject Matting, Smart Director UI & Photo-Sketch Fusion (Mac M1, 0 kr.)

CelStudio er et selvstændigt, lokalt 2D-animations- og filmværksted bygget til både **visuel direktion i browseren** og **fuld AI-styret animation via MCP (`mcp_server.py` v8.4.0, 40 værktøjer)** — 100 % lokalt på macOS med Apple Vision, VideoToolbox GPU H.264, NumPy, Pillow og FFmpeg uden betalte runtime-API'er.

## 1-klik opstart på Mac (M1 / M2 / M3 / M4)

1. Dobbeltklik på **`start-mac.command`** (eller kør `./start-mac.command` i Terminal).
2. *(Valgfrit — til lokal RIFE Metal 2×/4× interpolation til subtile mikrobevægelser):*  
   Dobbeltklik på **`install-rife-mac.command`**.
3. *(Anbefalet — til Instagram-klar H.264 `.mp4`, multi-track lydmix, video tracking og chroma-udtræk):*
   ```bash
   brew install ffmpeg
   ```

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
