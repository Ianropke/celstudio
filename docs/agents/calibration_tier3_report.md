# Tier 3 Kalibreringsrapport — Real-World Grounding (`celstudio`)

**Dato:** 2026-12-25  
**Scope:** Kold Tier 3 `film-critic` Gate 3-audit på tværs af 3 kontrastgenrer efter commit `4c9b798` + teksturmaske og entry-settle-margin i `build_review_strips.py`.

---

## 1. Tvær-genre sammenligningstabel

| Video & Genre | `segment_source` | Scener | Brugte `world-grounding` MCP-kald | Sande / Bevidste / Falske Probe-flags | `film-critic` Gate 3-dom | Depth Anything V2 |
|---|---|---|---|---|---|---|
| **Metro 2027 v10**<br>By / 3D-hybrid (4:5, 24 fps, 43.5 s, silent) | `film_json` (5 klip) | 6 | `get_environment_checklist(urban_transit, winter, blue_hour)` | **0** falske `robot_metronome`; **S5** `loop_reset_flag=false` (nu `SPIKE_ADVISORY(entry)`); **S3** `LOOP_RESET` falsk pos. (`4.15s < 4.5s` entry-indtoning v. `0.26s`); **S4** `PINNED_OVERLAY` falsk pos. (mørk 3D-grid/HUD) + `LIGHT_JUMP` (bevidst); **S6** `LIGHT_JUMP` (bevidst 05:00 daggry) | **`BLOCK`** (S5 grounding/skala/frossen baggrund + S1 `"2027"`-tangent) | **`NO-GO`** (generel) *(kun målrettet overvejelse for S5)* |
| **Man of the Year 2026 v8**<br>Stiliseret 2.5D / musikvideo (9:16, 30 fps, 48.1 s) | `ffmpeg_scene_detect` (5 klip) | 5 probed (`S3` udeladt) | `get_environment_checklist(stage_music_live, summer, night)` | **S1** `CAM=DOM (0.86)` + `robot_metronome=false` (sand/korrekt); **S2/S4** `LOOP_RESET` (sande interne klip / vinkelskift i montage); **S5** `PINNED_OVERLAY` (bevidst fastlåst *TIME*-cover-ramme) + `LIGHT_JUMP` (bevidst); **S6** `LOOP_RESET` falsk pos. (lille nævner `med=0.21 px/f` ved *Ma*-kat-bevægelse) + `LIGHT_JUMP` (bevidst) | **`BLOCK`** (T2 overlay pre-transition fade ved `34.50s`) | **`NO-GO`** (0 okklusionsfejl) |
| **Sydtyskland 2026 16:9**<br>Live-action / natur / rejse (16:9 pillarbox 9:16, 30 fps, 188.1 s) | `ffmpeg_scene_detect` (2 klip) | 3 | `get_lighting_and_sky(47.46, 10.97, 2026-07-15, 14:00, partly cloudy)` → `57.4°`, `5940 K`, `0.64x` | **Alle 3** `pinned_overlay_flag=false` (`0.0%` — teksturmasken ignorerer 75 % beige pillarbox!); **S1–S3** `LOOP_RESET` (under-segmenteret montage); **LAB-median** (`94.51`, `Δ=0`) blændet af pillarbox-margen | **`BLOCK`** (360 px mikro-tekst + T1/T2 overlay pre-transition fade) | **`NO-GO`** (ægte live-action dybde) |

---

## 2. Før / efter på `Metro 2027 v10` (S3, S4, S5 med `film.json`)

| Scene | Metric / Flag | Før (`4c9b798`) | Efter (teksturmaske + entry-margin) | Årsag / Vurdering |
|---|---|---|---|---|
| **S3** (`14.90–19.05 s`, `4.15 s`) | `loop_reset_flag` | `true` (`6.05x`) | `true` (`6.05x @ 0.26s`, `entry_margin_applied=false`) | Scenen er `4.15 s` — lige under `4.5 s` tærskel. Spiken ligger v. `0.26 s` (indgangstekst). |
| **S4** (`20.70–27.55 s`, `6.85 s`) | `pinned_overlay_flag` / `textured_px_pct` | `true` (`37.97%`, ingen teksturmaske) | `true` (`37.97%`, `textured_px_pct=11.8%`) | Mørk 3D-diagram-void indeholder svagt grid + tekstkort, der passerer `1.5 %` teksturkrav. |
| **S4** (`20.70–27.55 s`) | `loop_reset_flag` | `true` (`7.06x`) | `true` (`7.06x @ 5.77s`, `in_entry=false`) | Afslører reelt hurtigt kamerapush/whip (`8.17 px/f`) mellem Blender-faser — *ikke* loop-seam. |
| **S5** (`29.00–35.55 s`, `6.55 s`) | `loop_reset_flag` / `loop_reset_advisory` | `true` (`5.84x`) | **`false`** / `true` (`5.84x @ 0.47s`, `in_entry=true`) | **Løst:** Indgangsanimation på status-card neddæmpet til `SPIKE_ADVISORY(entry)`. |

*(Én mindre UI-rettelse udført efter Kørsel B: banner-etiketten viser nu `SPIKE_ADVISORY(entry)` i stedet for `SPIKE_ADVISORY(unseg)` når `loop_reset_in_entry_window=true`.)*

---

## 3. Go / No-Go for Fase 2 (Depth Anything V2 Small ONNX okklusionsprobe)

### Anbefaling: **`NO-GO`** (som generel/automatisk pipeline-probe)

- **Evidens fra de 3 videoer:**
  - *Sydtyskland 2026*: **0** dybde-/okklusionsfejl (ægte live-action-optagelser).
  - *Man of the Year 2026 v8*: **0** okklusionsfejl (`TIME`-logoet sidder rent bag Ian; eneste lille søm er lysmatch på katten i `S6`).
  - *Metro 2027 v10*: **1** reel kompositeringsfejl i `S5` (cutout står på aktive skinner uden platform/kontakt-skygge/skiftekasse), men **Depth Anything V2 løser ikke** manglende platform, skalamismatch eller manglende skiftekasse — det kræver re-komponering af scenen og ambient baggrundsliv.
- **Konklusion:** Eksisterende `world-grounding` MCP + CV optisk flow/LAB-prober + kold `film-critic`-audit fangede allerede samtlige reelle blokkere (grounding, tangenter, overlay-fade, 360 px læsbarhed) uden ekstra RAM-/model-overhead fra Depth Anything V2.

---

## 4. Planlagte næste små forbedringer (valgfri backlog, ikke blokerende)
1. **Pillarbox auto-crop / active-box mask:** Registrér og beskær ensfarvede side-/top-margener før LAB-median & scene-cut-detektion (løser *Sydtyskland*-blindspot).
2. **Banner-kalibrering:** Ingen tærskelværdier ændret efter Tier 3, da ingen systematisk falsk-positiv-skævhed viste sig på tværs af de 3 genrer. Overvej evt. `entry_min_scene_s = 3.5` hvis flere `~4 s` diagramscener giver start-spikes.
3. **Altid `--film-json` / `--cuts` for montager:** `ffmpeg_scene_detect` alene slår hurtige stiliserede klip sammen (MOTY `S2`, Sydtyskland `S1–S3`).
