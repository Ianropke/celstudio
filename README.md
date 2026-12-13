# CelStudio v5 — Lokalt 2D-tegnefilmsværksted, Multiplane Scene-studie & Kortfilm-klipper (Mac M1, 0 kr.)

CelStudio er et selvstændigt, lokalt 2D-animationsstudie til **håndtegnede karakterer, fler-lags scener og samlede kortfilm / Instagram Reels i klassisk Disney-kvalitet** i samspil med **Nano Banana 3** og lokal **RIFE (Metal)** 2×/4× interpolation.

## 1-klik opstart på Mac (M1 / M2 / M3 / M4)

1. Dobbeltklik på **`start-mac.command`** (eller kør `./start-mac.command` i Terminal).
   - Scriptet opretter automatisk et lokalt Python-miljø i `.venv/` (med `uv` hvis du har det, ellers indbygget `venv`) og installerer `pillow` + `numpy`, så macOS’ `externally-managed-environment` aldrig blokerer opstarten.
2. *(Valgfrit — til lokal 24 fps AI-interpolation med RIFE på Apple Silicon Metal):*  
   Dobbeltklik på **`install-rife-mac.command`**. Scriptet henter `rife-ncnn-vulkan` + modeller, fjerner macOS Gatekeeper-karantæne (`xattr -dr com.apple.quarantine`), auto-detekterer de udpakkede `rife-*`-modeller og kører en rigtig 2-frames smoke-test.
3. *(Anbefalet — til Instagram-klar H.264 `.mp4` og Apple ProRes 4444 `.mov` videoeksport):*
   ```bash
   brew install ffmpeg
   ```

## Hvad CelStudio v5 indeholder

### 1. Karakter-studie
- **Genanvendeligt karakterbibliotek** (`library/<figur>/`) med faste signaturtræk, tegnestil og HEX-palet — inkl. **Kostumeskift-tilstand** i Nano Banana 3-promptbyggeren (låser ansigt og tegnestil 100 % på tværs af outfits).
- **Automatisk Gap Detector:** Marker de 2–3 største bevægelsesspring direkte på `+`-knapperne i filmstrimlen (via maske-IoU + silhuetforskydning).
- **Lokal RIFE 2× / 4× end-to-end (preview, alle eksporter & Scene-studie):** Separat edge-bleed RGB + Alpha-pass (nul hvide/grå glorier), tusch-skærpning, per-overgang **`✂ Spring RIFE over`**, SHA-256 cache-invalidering og automatisk brug i alle eksporter og Scene-studiet.
- **1-klik Disney-timing, sikker stabilisering & Fortryd/Gendan (`Cmd+Z` / `Cmd+Shift+Z`).**

### 2. Scene-studie (Multiplane)
- **Valgfrit billedformat pr. scene:** **`9:16` Instagram Reels (`1080×1920`)**, **`4:5` Instagram Feed (`1080×1350`)**, **`1:1` Kvadrat (`1080×1080`)** og **`16:9` Widescreen (`1280×720`)**.
- **2D-kamera op til 350 % zoom (`3.5×`) & fuld panorering:** Lav dramatiske close-ups direkte på ansigt eller detaljer med fuld Multiplane-dybde.
- **Lag-synlighed (`Ind / Ud` i sekunder) & håndtegnede Talebobler:** Indbygget taleboble-, tænkeboble-, råbe- og magasin-skilt-lag med pegeretning, squash & stretch pop-in, `inMs`/`outMs`-synlighed og fuld **Fastgør til lag (Parenting)**!
- **Afkoblet 60 fps bevægelsesmotor + 1-klik eksport til Instagram MP4 (H.264), WebM eller interaktiv Web-Scene (`.html`).**

### 3. 🎬 Samlet film (Storyboard & Klippebord)
- **Sæt flere scener sammen til én sammenhængende film** (fx 30 sek. Instagram Reel) med 5 realtids-overgange: **Hårdt klip**, **Fade**, **Dyk i sort**, **Tegneserie-wipe** og **Klassisk Disney cirkel-iris**.
- **Reference-lydspor & Beat-markører:** Drop din lokale `.mp3`/`.m4a` ind, lyt i synk, tryk **`B`** for beat-markører, og vælg *"Uden lyd ved eksport"* hvis du lægger sangen på i Instagram.
- **Eksportér hele filmen i ét klik som Instagram-klar H.264 `.mp4` (eller `.webm`).**

## MCP-server & visuel feedback-løkke (v6.2)

CelStudio indeholder en lokal, gratis MCP-server (`mcp_server.py`, ren Python 3 uden eksterne MCP-pakker), så AI-assistenter (fx Antigravity, Claude Desktop eller Cursor) kan styre scener, kamera, talebobler, timing og se kontaktark direkte som PNG-billeder.

### Opsætning i din AI-klient (Mac)
```json
{
  "mcpServers": {
    "celstudio": {
      "command": "/Users/DIT_BRUGERNAVN/CelStudio/.venv/bin/python",
      "args": ["/Users/DIT_BRUGERNAVN/CelStudio/mcp_server.py"]
    }
  }
}
```

### Kontaktark via HTTP (mens appen kører)
- Scene-preview: `http://localhost:8765/api/scenes/<sceneId>/preview.png?t=2500&w=800`
- Scene-kontaktark: `http://localhost:8765/api/scenes/<sceneId>/contact-sheet.png?n=8&cols=4`
- Film-storyboard: `http://localhost:8765/api/films/<filmId>/contact-sheet.png?perClip=3`
- Karakter-frames: `http://localhost:8765/api/characters/<charId>/actions/<actionId>/contact-sheet.png`
