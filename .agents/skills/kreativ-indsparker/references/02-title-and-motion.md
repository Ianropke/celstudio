# 02 — Title Design & Motion (5 Stilarter)

Indlæses kun on-demand fra `style-index.md`. Alle primitives er verificerede i `engine/direction.py` (CelStudio v11.1.0 / CutStudio v2.7.1).

---

## `saul-bass`
- **Inspiration:** Saul Bass (*Vertigo*, *Anatomy of a Murder*, *Man with the Golden Arm*) — udklippede papirformer, skarpe blokflader, metaforisk ikonografi.
- **Verificerede primitives (maks. 3 bærende):** `cutout_sticker` (`fg_only`) mod `graphic_backdrop` (`bg_materials`), `shape_mask: iris_circle` eller `diagonal_wipe`, evt. `gemini` (`gemini-nano-banana-3` RGBA) til et enkelt geometrisk symbol.
- **Typografi:** `ArchivoBlack-Regular` eller `Jost-Variable` (`~/StudioLibrary/fonts/`), alternativt `Avenir Next Condensed` (macOS) med let skæv vinkel.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#121212`, Highlight `#F2EAD3`, Accent `#D83A26`.
  `feFuncR tableValues="0.071 0.949"`, `feFuncG tableValues="0.071 0.918"`, `feFuncB tableValues="0.071 0.827"`.
- **Rytme & stilheds-regel:** Rytmisk blok-forskydning på `downbeat` og `snare`; maks. 1–2 `mask_pulse`-beats pr. takt. *Stilhed:* Ét holdt `1.5 s` plakatbillede, hvor silhuet og titel hviler urørt før næste akt.
- **45–55 % overhalvdel-okklusion:** Stor udklippet overskrift i `z_band: "under_subject"` bag `cutout_sticker`-silhuetten; 45–55 % af typografiens midter-/overzone skæres rent af figurens overkrop.
- **9:16 `universal_ig_2026`:** Centrér motiv + farveflade i `x ∈ [0.056, 0.880]`, `y ∈ [0.16, 0.76]`; placér `lyrics_map.json` (`word_pop`, `render_scale: 2`) på kontrasterende farvebjælke i `y ∈ [0.547, 0.703]`.

---

## `pablo-ferro`
- **Inspiration:** Pablo Ferro (*The Thomas Crown Affair*, *Dr. Strangelove*) — frenetiske multi-paneler, håndskreven charme, komisk timing.
- **Verificerede primitives (maks. 3 bærende):** `layout: split_2v` (`stacked`) / `split_3` / `pip_stack`, `beat_triggers`: `pip_push` + `speed_lines` på `accent`/`snare`, `cutout_sticker` på skæve nøglebilleder.
- **Typografi:** `Caveat-Variable` (håndskrevet kontrast) eller `SpaceGrotesk-Variable` (`~/StudioLibrary/fonts/`); backup `American Typewriter` (macOS).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#181818`, Highlight `#F7F4EA`, Accent `#E76F00`.
  `feFuncR tableValues="0.094 0.969"`, `feFuncG tableValues="0.094 0.957"`, `feFuncB tableValues="0.094 0.918"`.
- **Rytme & stilheds-regel:** Ophobende panel-byge (`0.25–0.5 s`) der vokser i tæthed gennem buildup. *Stilhed:* Øjeblikkelig kollaps til én ren `full`-ramme i `1.4 s` lige efter droppet.
- **45–55 % overhalvdel-okklusion:** Håndskreven `Caveat-Variable` linje bag midter-figuren (`z_band: "under_subject"`), dækket 45–55 % i øvre halvdel af et fremhoppende `pip_stack`- eller FG-lag.
- **9:16 `universal_ig_2026`:** Brug `split_2v` (`stacked`) og vertikale `pip_stack`-trin i `x ∈ [0.056, 0.880]`; aldrig `split_2h` hvor højre panel spises af Reels-ikoner.

---

## `binder-007`
- **Inspiration:** Maurice Binder (*Dr. No*, *Goldfinger*) — ikonisk nøglehul/blænde, farvemættede silhuetter, elegant spion-minimalisme.
- **Verificerede primitives (maks. 3 bærende):** `shape_mask: keyhole` eller `iris_circle`, `silhouette` (`fg_only`, kræver helfigur `fgCoverage < 0.20`), `hsv_color_key` eller `duotone_accent` (`accent_mode: "highlights"`).
- **Typografi:** `Jost-Variable` eller `WorkSans-Variable` (`~/StudioLibrary/fonts/`), alternativt `Gill Sans` / `Futura` (macOS) i stram uppercase.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#09090B`, Highlight `#F1ECE1`, Accent `#C1121F` (alternativ `#D4AF37`).
  `feFuncR tableValues="0.035 0.945"`, `feFuncG tableValues="0.035 0.925"`, `feFuncB tableValues="0.043 0.882"`.
- **Rytme & stilheds-regel:** Glidende blændeåbning til takt med `downbeat` (`mask_toggle` på overgang mellem akter). *Stilhed:* `1.8 s` statisk nøglehul over helt ren farveflade før motivet bevæger sig.
- **45–55 % overhalvdel-okklusion:** Stor typografisk kredit-blok i `z_band: "under_subject"` inde i `iris_circle`, hvor figurens hoved/skuldre bryder 45–55 % af midterlinjen.
- **9:16 `universal_ig_2026`:** Centrér `keyhole`/`iris_circle` i `x ≈ 0.468`, `y ∈ [0.22, 0.68]` (kompenseret for IG's højre margen `0.880`); lyrikbånd i `y ∈ [0.547, 0.703]`.

---

## `kyle-cooper`
- **Inspiration:** Kyle Cooper (*Se7en*) — analog skrabet celluloid, overeksponerede blitz-klip, uro og rå typografi.
- **Verificerede primitives (maks. 3 bærende):** `xerox` (`all`), `digital_glitch` (80–150 ms kun på `snare`/`accent`), `beat_triggers`: `interlude_flash` + `shake` (begrænset til én akt).
- **Typografi:** `IBMPlexMono-Bold` eller `Courier New Bold` (`~/StudioLibrary/fonts/`), alternativt `American Typewriter` (macOS) med rå hånd-rykket offset.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#0E0D0C`, Highlight `#DBD5C5`, Accent `#8B1E1E`.
  `feFuncR tableValues="0.055 0.859"`, `feFuncG tableValues="0.051 0.835"`, `feFuncB tableValues="0.047 0.773"`.
- **Rytme & stilheds-regel:** Uregelmæssige choksæt (3 korte `0.2–0.35 s` blitz fulgt af ét `1.1 s` hold). *Stilhed:* `2.0 s` næsten tomt `xerox`-kornbillede i stilhed før sidste akts eksplosion.
- **45–55 % overhalvdel-okklusion:** Knækket mono-ord (`z_band: "under_subject"`) bag kontraststærk skulder-/ansigtssilhuet; 45–55 % dækning skaber ubehagelig læsbarhed uden at drukne teksten.
- **9:16 `universal_ig_2026`:** Sørg for mørk scrim under hvide `lyrics_map.json`-linjer (`render_scale: 2`, `y ∈ [0.547, 0.703]`); `digital_glitch` må ikke skubbe tekst ud over `x = 0.880`.

---

## `spider-verse`
- **Inspiration:** *Into the Spider-Verse* — grafisk pop-kineticism, skiftende framerate på karakter/baggrund, ekstruderet 3D-tekst.
- **Verificerede primitives (maks. 3 bærende):** `spiderverse` (`fg_only` eller `all`), `blender_3d` (`template: "cel_3d_typography"`, `z_band: "under_subject"`, native RGBA, `max_batch_frames: 60`), `stepped_fps: 12` (evt. `8` på heltespring).
- **Typografi:** `ArchivoBlack-Regular` / `Syne-Variable` (`~/StudioLibrary/fonts/`) som kildefont til `cel_3d_typography` og `lyrics_map.json` (`word_pop`, `render_scale: 2`).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#130D2E`, Highlight `#F7F7F2`, Accent `#FF2E63` (sekundær `#00E5FF`).
  `feFuncR tableValues="0.075 0.969"`, `feFuncG tableValues="0.051 0.969"`, `feFuncB tableValues="0.180 0.949"`.
- **Rytme & stilheds-regel:** Energi-skift mellem `stepped_fps: 12` på action og `scale_pop` på `kick`/`drop`; maks. 2 `StutterEvent`s og 1–2 `whip_left` pr. 25 s. *Stilhed:* Ét `1.3 s` tegneserie-frys med ren `cel_3d_typography` før droppet udløses.
- **45–55 % overhalvdel-okklusion:** Ekstruderet `cel_3d_typography` (native RGBA — aldrig BiRefNet på 3D) placeres direkte i `z_band: "under_subject"` bag `BiRefNet-V2`-FG, så 45–55 % af den øvre halve linjehøjde dækkes af kasket/hår/skuldre.
- **9:16 `universal_ig_2026`:** Hold korte 1–2 ords 3D-ord inden for `x ∈ [0.08, 0.84]` og `y ∈ [0.18, 0.56]`, så de aldrig klipper mod IG-ikoner eller `lyrics_map.json` (`y ∈ [0.547, 0.703]`).
