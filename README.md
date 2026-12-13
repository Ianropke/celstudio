# CelStudio v8.1 — Lokalt 2D-Animationsstudie, Real-Life Mixed-Media & Agent-First Engine (Mac M1, 0 kr.)

CelStudio er et selvstændigt, lokalt 2D-animations- og filmværksted bygget til både **visuel direktion i browseren** og **fuld AI-styret animation via MCP (`mcp_server.py` v8.1, 29 værktøjer)** — 100 % lokalt på macOS uden dyre runtime-API'er.

## 1-klik opstart på Mac (M1 / M2 / M3 / M4)

1. Dobbeltklik på **`start-mac.command`** (eller kør `./start-mac.command` i Terminal).
2. *(Valgfrit — til lokal RIFE Metal 2×/4× interpolation til subtile mikrobevægelser):*  
   Dobbeltklik på **`install-rife-mac.command`**.
3. *(Anbefalet — til Instagram-klar H.264 `.mp4`, multi-track lydmix, video point-tracking og chroma-udtræk):*
   ```bash
   brew install ffmpeg
   ```

## Hvad CelStudio v8.1 indeholder

### 1. Ægte 2D-Animationsmotor & Skuespil-Presets (`engine/motion.py`, `engine/acting.py`, `engine/rig_landmarks.py`)
- **Avancerede Easing-kurver & Buede Baner:** `linear`, `easeIn`, `easeOut`, `easeInOut`, **`backOut`/`overshoot`**, **`elasticOut`**, **`bounceOut`**, **`backIn`** og vilkårlige **`cubic-bezier(x1,y1,x2,y2)`** + både lodret (`arc`) og vandret (`arcX`) parabolsk bevægelsesbue.
- **Auto-Landmarks & Socket-Snapping (`detect_character_anchors`):** Finder automatisk `headTop`, `head`, `eyes`, `mouth`, `neck`, `shoulders`, `hands`, `hips`, `feet` og `groundY` på en karakter-PNG — så lip-sync-mund, øjenblink og talebobler snapper millimeterpræcist uden gætteri.
- **Genanvendelige "Acting Presets" (`apply_acting_preset`):** 1-kalds 30 fps skuespil-mønstre (`enter_squash_hop`, `double_take`, `point_and_shout`, `hero_talk_cycle`, `dramatic_reveal`, `walk_across`) med squash & stretch, SFX og kamerarespons.
- **Organisk Øjenblink & Ansigtsudtryk (`eyeBlink`, `expression`):** Naturlige jitter-timede øjenblink (`135ms`), `lineBoil` (8 fps tusch-variation), `breathing` og `footLock.stridePx` mod moonwalking.
- **Leddelte 2D Puppet Rigs (`build_puppet_rig`)** og **Premultiplied-Alpha Motion Blur**.

### 2. Real-Life Foto & Video Mixed-Media Integration (`engine/mixed_media.py`, `engine/compositor.py`)
- **Live-Action Lighting & Color Match (`liveActionMatch`):** Harmoniserer automatisk sortniveau, kontrast og farvetemperatur på 2D-karakterer efter det virkelige foto/videoklip bag dem (*Roger Rabbit* / *Spider-Verse*-blending).
- **2D NCC Video Point Tracker (`track_video_point`):** Tracker et punkt eller håndholdt kamerabevægelse i ægte iPhone-video (pure FFmpeg + NumPy) og skriver bevægelses-keyframes direkte til talebobler, skilte eller karakterer.
- **Forgrunds-Okklusion (`occlusionMask` & `make_foreground_cutout`):** Lader animerede karakterer bevæge sig naturligt *bag ved* virkelige borde, sofaer eller personer.
- **Anti-"Sticker" Compositing:** Blød `contactShadow` ved `groundY`, Multiplane `dof`, `handheld`-kameradrift, 5 partikel-presets (`dust`, `steam`, `embers`, `rain`, `snow`) og global `filmGrade`.

### 3. Multi-Core MP4, Multi-Track Lyd, Lip-Sync & Pre-Render QA (`engine/preview.py`, `engine/audio_mix.py`, `engine/lipsync.py`, `engine/agent_tools.py`)
- **Multi-Core H.264 MP4-Renderer + Cachede Masker:** Parallelt render via `ProcessPoolExecutor` + cachede radialvignetter skærer eksporttiden markant på Apple Silicon.
- **FFmpeg Multi-Track Lydmixer & J/L-Cuts:** Mixer musik + `sfxTracks` + `scene.sfx` + procedurelle lydeffekter (`pop`, `whoosh`, `thud`, `slam`, `ding`, `spark`, `click`) + lyd-overlap over klip.
- **Lokal Lip-Sync (`analyze_lipsync`)**, **Chroma-Key Action Importer (`import_chroma_action`)**, **Scene Anchor Continuity (`extract_scene_anchor`)** og **`validate_scene_qa`** (advarer om Instagram Safe Zones, læsehastighed, ansigtsoverlap og manglende filer før eksport).
- **29 MCP v8.1-værktøjer (`mcp_server.py`)** + live **Camera & FX**-kontroller i browser-studiet.
