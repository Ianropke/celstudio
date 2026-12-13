# CelStudio v8.0 — Lokalt 2D-Animationsstudie, Puppet Engine & Filmværksted (Mac M1, 0 kr.)

CelStudio er et selvstændigt, lokalt 2D-animations- og filmværksted bygget til både **visuel direktion i browseren** og **fuld AI-styret animation via MCP (`mcp_server.py` v8.0, 24 værktøjer)** — 100 % lokalt på macOS uden dyre runtime-API'er.

## 1-klik opstart på Mac (M1 / M2 / M3 / M4)

1. Dobbeltklik på **`start-mac.command`** (eller kør `./start-mac.command` i Terminal).
2. *(Valgfrit — til lokal RIFE Metal 2×/4× interpolation til subtile mikrobevægelser):*  
   Dobbeltklik på **`install-rife-mac.command`**.
3. *(Anbefalet — til Instagram-klar H.264 `.mp4`, multi-track lydmix og chroma-udtræk):*
   ```bash
   brew install ffmpeg
   ```

## Hvad CelStudio v8.0 indeholder

### 1. Ægte 2D-Animationsmotor (`engine/motion.py`)
- **Avancerede Easing-kurver & Buede Baner:** `linear`, `easeIn`, `easeOut`, `easeInOut`, **`backOut`/`overshoot`**, **`elasticOut`**, **`bounceOut`**, **`backIn`** og vilkårlige **`cubic-bezier(x1,y1,x2,y2)`** + både lodret (`arc`) og vandret (`arcX`) parabolsk bevægelsesbue.
- **Leddelte 2D Puppet Rigs (`build_puppet_rig`):** Brugerdefineret omdrejningspunkt (`pivotX`, `pivotY`) pr. kropsdel kombineret med hierarkisk `parent`-kæde, så arme, hoved, krop og props kan animeres selvstændigt ved 30 fps uden AI-genererede mellemframes.
- **"Keeping It Alive" uden ekstra frames:** Stepped **`lineBoil`** (levende 8 fps tuschstreg-mikrovariation), organisk **`breathing`** (bryst-/krop-squash & stretch), **`loopPhaseOffset`** og **`bob`**.
- **Anti-Moonwalking Fodlåsning (`footLock.stridePx`):** Låser gang- og løbecyklusser præcist til karakterens faktiske vandrette bevægelsesdistance.
- **Directional Motion Blur & Smear (`motionBlur` / `autoSmear`):** Automatisk bevægelses-smear ved hurtige bevægelser og ved `skipInterpAfter`-hop.

### 2. Anti-"Sticker" Compositing (`engine/compositor.py`)
- **Kontaktskygge (`contactShadow`):** Blød perspektiv-skygge under karakterer ved `groundY`, der automatisk skrumper og bliver blødere når karakteren hopper op langs `arc`.
- **Multiplane Dybdeskarphed (`fx.dof`):** Automatisk Gaussian blur på fjerne baggrunde og helt tætte forgrundslag relativt til `focusParallax`.
- **Organisk Kamerarespons (`fx.handheld` + `fx.shakeHits` + `fx.cmykHitMs`):** Multi-oktav håndholdt kameradrift kombineret med slag-rystelser og 3-frame CMYK-misregistrering.
- **Ambient Partikellag (`particles` / `fx.ambient`):** Indbyggede deterministiske partikel-presets for **`dust`**, **`embers`**, **`rain`**, **`snow`** og **`steam`**.
- **Global Film Grade (`fx.filmGrade`):** Ensartet post-composite farvegradering, blid vignette og levende 2×2 filmgrain (`sunlit_comic`, `warm_cinema`, `nordic_noir`, `vintage_16mm`).

### 3. Multi-Track Lyd, SFX & Lokal Lip-Sync (`engine/audio_mix.py`, `engine/lipsync.py`)
- **FFmpeg Multi-Track Lydmixer (`build_film_audio_mix`):** Mixer hovedmusik + filmens `sfxTracks` + scenebundne `scene.sfx` + overlappende stemmer/ambience med **`J`- og `L`-cuts** (`audioLeadInMs` / `audioTailMs`).
- **Indbygget Procedurel SFX-Synthesizer (`synth_sfx_wav`):** 7 nul-afhængigheds lydeffekter (`pop`, `whoosh`, `thud`, `slam`, `ding`, `spark`, `click`) der kan trigges direkte ved navn i `sfx`-tidslinjen.
- **Lokal Lip-Sync (`analyze_lipsync` + `mouth`-lag):** Bruger `rhubarb` hvis installeret — ellers automatisk lokal NumPy spektral viseme-analyse (`X, A, B, C, D, F`) med enten brugerdefinerede mund-PNG'er eller indbygget tegneserie-vektormund.

### 4. Agent-First Workflow & Kontinuitetsværktøjer (`engine/agent_tools.py`, `mcp_server.py` v8.0)
- **Indbygget Chroma-Key Action Importer (`import_chroma_action`):** Udtrækker 24 fps PNG-frames fra `#00FF00`/`#0000FF`/`#FFFFFF` videoer med exterior BFS-floodfill og green-spill-suppression direkte ind i `library/<figur>/actions/`.
- **Scene N → N+1 Kontinuitetsanker (`extract_scene_anchor`):** Udtrækker præcis start/slut-frame plus lys-/farveprofil (`meanRgb`, `brightness`, `warmth`, `paletteHex`), så næste scene eller Flow `video-bridge` matcher lysretning og farver 100 %.
- **Native Video-Bridge Overgange (`transition: "video-bridge"`):** Integrerer korte pixellåste overgangsklip direkte mellem scener i både server-eksport og live storyboard-preview.
- **24 MCP v8.0-værktøjer:** Fuld AI-adgang til at oprette scener, bygge puppet-rigs, sætte kamera/keyframes/easing, tilføje partikler/bobler/lip-sync, importere chroma-actions, udtrække ankre, opdatere multi-track SFX/J-L-cuts og rendere færdige H.264 `.mp4`-film.

## Projektstruktur
```
CelStudio/
├── server.py               # Lokal HTTP-server, SSE hot-reload & REST API
├── mcp_server.py           # MCP v8.0 server (24 agent-first værktøjer over stdio)
├── engine/
│   ├── motion.py           # Easing, cubic-bezier, arcX, lineBoil, breathing, footLock, motionBlur
│   ├── compositor.py       # Contact shadows, Multiplane DOF, handheld drift, particles, filmGrade
│   ├── audio_mix.py        # Procedurel SFX + FFmpeg multi-track mixer & J/L-cuts
│   ├── lipsync.py          # Rhubarb / NumPy viseme lip-sync & comic mouth sprites
│   ├── agent_tools.py      # Chroma Action Importer, Scene Anchor Extractor & Puppet Rig Builder
│   ├── preview.py          # Multiplane compositor, video-bridge & H.264 MP4 eksport
│   ├── spiderverse.py      # Sunlit Pop Comic filter, CMYK split, speech/SFX/banner/TIME cover
│   ├── interpolator.py     # Lokal Metal RIFE 2x/4x interpolation m. edge-bleed alpha
│   ├── analysis.py         # Gap Detector, timing presets & stand-foot lock
│   ├── exporter.py         # Sprite atlas, PNG ZIP, ProRes 4444 MOV & HTML export
│   └── beats.py            # Audio BPM, bar & 808 accent analyzer
├── static/                 # Scene Studio, Storyboard Film & Character Studio UI
├── scenes/                 # Scene-JSON + lokale assets
├── films/                  # Multi-scene film.json, beats & lydspor
├── library/                # Genanvendelige karakterer, actions, lokationer & props
└── tests/                  # Automatiserede integrationstests (v3, v7, v8)
```
