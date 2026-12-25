# 05 — Glitch, Video Art & Modern Music Video (5 Stilarter)

Indlæses kun on-demand fra `style-index.md`. Alle primitives er verificerede i `engine/direction.py` (CelStudio v11.1.0 / CutStudio v2.7.1).

---

## `asendorf-pixelsort`
- **Inspiration:** Kim Asendorf — luminansbaseret pixelsortering, hvor arkitektur og lys smelter bag skarpe menneskelige kroppe.
- **Verificerede primitives (maks. 3 bærende):** `pixel_sort` (`target_layer: "inpainted_bg_only"`, `edge_randomness_pct: 20–40`, `threshold_low: 0.25`, `threshold_high: 0.85`), `photo` (`fg_only` for skarp silhuet), `beat_triggers`: `material_toggle` på `drop`/`snare`.
- **Typografi:** `SpaceGrotesk-Variable` eller `IBMPlexMono-Regular` (`~/StudioLibrary/fonts/`), alternativt `Menlo` (macOS).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#0C1018`, Highlight `#E7ECF2`, Accent `#38BDF8`.
  `feFuncR tableValues="0.047 0.906"`, `feFuncG tableValues="0.063 0.925"`, `feFuncB tableValues="0.094 0.949"`.
- **Rytme & stilheds-regel:** Rolig optakt der brister i vertikal/horisontal sortering præcis på `drop`; variér `axis: "x"` vs. `"y"` mellem akter (aldrig `edge_randomness_pct: 0`, det giver flade "stregkoder"). *Stilhed:* `1.5 s` pause med ren `photo` uden sortering før næste opbygning.
- **45–55 % overhalvdel-okklusion:** Stram `SpaceGrotesk-Variable` titel i `z_band: "under_subject"` mellem `inpainted_bg_only`-pixelstrømmen og skarp `fg_only`-silhuet (45–55 % øvre okklusion).
- **9:16 `universal_ig_2026`:** Lodret `axis: "y"`-sortering fungerer ekstra stærkt i 9:16; behold `lyrics_map.json` (`kinetic_line`, `render_scale: 2`, let mørk scrim) i `y ∈ [0.547, 0.703]`, `x ∈ [0.056, 0.880]`.

---

## `menkman-glitch`
- **Inspiration:** Rosa Menkman (*A Vernacular of File Formats*) — datatab, kompressionsfejl, bevidst destruktion af billedsignalet.
- **Verificerede primitives (maks. 3 bærende):** `digital_glitch` (80–150 ms kun på `snare`/`accent`), `vhs_pal` (`all`), `beat_triggers`: `material_toggle` + `rgb_shift`.
- **Typografi:** `ShareTechMono-Regular` (`~/StudioLibrary/fonts/`), alternativt `Menlo` (macOS) som skarpe systemfejl-labels.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#09090D`, Highlight `#EEF1F4`, Accent `#FF2A85` (parret med cyan `#00F0FF`).
  `feFuncR tableValues="0.035 0.933"`, `feFuncG tableValues="0.035 0.945"`, `feFuncB tableValues="0.051 0.957"`.
- **Rytme & stilheds-regel:** Perkussiv fejl-markering i én dedikeret akt (reserver `digital_glitch` mod træthed). *Stilhed:* `1.4 s` "dead signal"-pause på et rent frosset stillbillede uden glitch eller `rgb_shift`.
- **45–55 % overhalvdel-okklusion:** Mono-fejlkode (`z_band: "under_subject"`) bag `BiRefNet-V2`-silhuet; 45–55 % øvre okklusion forankrer det digitale rod i kroppen.
- **9:16 `universal_ig_2026`:** Hold `vhs_pal`-overscan og `digital_glitch`-forskydninger væk fra tekstbåndet `y ∈ [0.547, 0.703]` med scrim bag `lyrics_map.json` (`render_scale: 2`).

---

## `paik-feedback`
- **Inspiration:** Nam June Paik — magnetisk CRT-ekko, video-feedback-sløjfer, legende elektronisk farvepuls.
- **Verificerede primitives (maks. 3 bærende):** `vhs_pal` (`all`), `frame_echo` (`frames: 5–6`, `decay: 0.72`, `blend_mode: "lighten"`), `beat_triggers`: `bg_color_cycle` på `downbeat`.
- **Typografi:** `SpaceGrotesk-Variable` eller `Syne-Variable` (`~/StudioLibrary/fonts/`), alternativt `Avenir Next` (macOS).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#100B1C`, Highlight `#F0EDF7`, Accent `#A855F7` (plus fosfor-grøn `#22C55E`).
  `feFuncR tableValues="0.063 0.941"`, `feFuncG tableValues="0.043 0.929"`, `feFuncB tableValues="0.110 0.969"`.
- **Rytme & stilheds-regel:** Flydende loops (`0.8–1.5 s`) med `pan_x`/`scale`-bevægelse, så `frame_echo` danner lysende slør (sluk på stille billeder). *Stilhed:* `1.8 s` neddrosling hvor `frame_echo` lukkes helt og ét roligt CRT-billede står rent.
- **45–55 % overhalvdel-okklusion:** Farvetekst i `z_band: "under_subject"` bag `BiRefNet-V2`-silhuet; de `lighten`-baserede ekkoer svøber sig rundt om den 45–55 % dækkede øvre bogstavhalvdel.
- **9:16 `universal_ig_2026`:** Brug vertikale bevægelser i `frame_echo` for at fylde 9:16 uden at udviske ansigtet; lås `lyrics_map.json` i `y ∈ [0.547, 0.703]`, `x ∈ [0.056, 0.880]`.

---

## `gondry-odell-mv`
- **Inspiration:** Michel Gondry (*Around the World*, *Fell in Love with a Girl*) & Tom Odell / håndlavede videoer — taktil optisk leg, papir-udklip, gentagelse.
- **Verificerede primitives (maks. 3 bærende):** `layout: cutout_world` (eller `pip_stack`), `pencil_sketch` (`fg_only`, `stepped_fps: 8–12`), `gemini` (`gemini-nano-banana-3` RGBA-rekvisit) med `parallax: 10–15 %` (≤ 12 % ved perspective-gitre).
- **Typografi:** `Caveat-Variable` eller `WorkSans-Variable` (`~/StudioLibrary/fonts/`), alternativt `American Typewriter` (macOS).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#1F1D1A`, Highlight `#F4EFE2`, Accent `#E07A5F` (plus varm okker `#F2CC8F`).
  `feFuncR tableValues="0.122 0.957"`, `feFuncG tableValues="0.114 0.937"`, `feFuncB tableValues="0.102 0.886"`.
- **Rytme & stilheds-regel:** Legende sync med `beat`/`onset` gennem skiftende skala og `pip_push`. *Stilhed:* `1.6 s` håndtegnet skitse-hold i pausen før hele papirverdenen klapper ud igen.
- **45–55 % overhalvdel-okklusion:** Håndskrevet `Caveat-Variable` rekvisit-tekst i `z_band: "under_subject"` bag `cutout_world`-figuren med 45–55 % overlap på den øvre halvdel af billedfeltet.
- **9:16 `universal_ig_2026`:** Stable `pip_stack`- eller `split_2v`-paneler vertikalt i `x ∈ [0.056, 0.880]`, `y ∈ [0.148, 0.781]`; hold `lyrics_map.json` (`word_pop`, `render_scale: 2`) i `y ∈ [0.547, 0.703]`.

---

## `a24-ecm-minimal`
- **Inspiration:** A24-stemningsfilm & ECM Records-covers — åndende nordisk tåge, negativt rum, tilbageholdt musikalsk værdighed.
- **Verificerede primitives (maks. 3 bærende):** `photo` (`all` med subtil `film_grade`), `watercolor` (`fg_only` eller meget svag tekstur), `blender_3d` (`template: "style_atome_stage"`, 1–2 s mellemspil, `max_batch_frames: 60`).
- **Typografi:** `CormorantGaramond-Variable` (`~/StudioLibrary/fonts/`) eller `Baskerville` / `Optima` (macOS) i ultratynd, rolig spærring.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#171D20`, Highlight `#EAE6DF`, Accent `#6B7F82` (tåget skifer).
  `feFuncR tableValues="0.090 0.918"`, `feFuncG tableValues="0.114 0.902"`, `feFuncB tableValues="0.125 0.875"`.
- **Rytme & stilheds-regel:** Brede, kontemplative varigheder (`1.5–2.5 s`) med blide `cut`-overgange; ingen `shake`, `digital_glitch` eller `stutter`. *Stilhed:* `2.5 s` åbent landskab/himmelbånd i *Ma*-stilhed hvor `beat_triggers` er helt slukkede.
- **45–55 % overhalvdel-okklusion:** Diskret spærret `CormorantGaramond-Variable` titel i `z_band: "under_subject"` bag fjerntliggende figur (`45–55 %` overhalvdel dækket af silhuetten mod himlen).
- **9:16 `universal_ig_2026`:** Giv motivet rigeligt negativt rum i øvre tredjedel (`y ∈ [0.16, 0.48]`) og sæt lyrikken (`kinetic_line`, `render_scale: 2`) roligt og lavkontrast-elegant i `y ∈ [0.547, 0.703]`.
