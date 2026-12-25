# 04 — Photography & Photobooks (5 Stilarter)

Indlæses kun on-demand fra `style-index.md`. Alle primitives er verificerede i `engine/direction.py` (CelStudio v11.1.0 / CutStudio v2.7.1).

---

## `klein-contact`
- **Inspiration:** William Klein (*Life Is Good & Good for You in New York*), bemalede kontaktark — fedtfarve-streger, rastløs gadeglæde, kornet film.
- **Verificerede primitives (maks. 3 bærende):** `layout: filmstrip`, `film_16mm` (`all`), `pencil_sketch` (`fg_only` eller kort `material_swap` på `accent`, evt. med `line_boil` / `stepped_fps: 8`).
- **Typografi:** `Caveat-Variable` (fedt-blyant) eller `Courier New Bold` (`~/StudioLibrary/fonts/`) til håndnummererede kontaktark-frames.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#131313`, Highlight `#EFECE4`, Accent `#E03E1A`.
  `feFuncR tableValues="0.075 0.937"`, `feFuncG tableValues="0.075 0.925"`, `feFuncB tableValues="0.075 0.894"`.
- **Rytme & stilheds-regel:** Rullende `filmstrip`-tempo (`0.4–0.75 s`) med sporadiske `scale_pop` på `kick`. *Stilhed:* `1.8 s` indfrysning på ét udvalgt kontaktark-felt, mens de øvrige felter mørknes ned.
- **45–55 % overhalvdel-okklusion:** Håndskrevet `Caveat-Variable` rammenummer i `z_band: "under_subject"` bag `BiRefNet-V2`-silhuet (45–55 % øvre okklusion som en ægte tuschmarkering bag motivet).
- **9:16 `universal_ig_2026`:** Kør `filmstrip` vertikalt inden for `x ∈ [0.056, 0.880]`, `y ∈ [0.148, 0.781]`; `lyrics_map.json` (`kinetic_line`, `render_scale: 2`) på mørk scrim i `y ∈ [0.547, 0.703]`.

---

## `moriyama-provoke`
- **Inspiration:** Daido Moriyama & *Provoke* (*are, bure, boke* — grov, sløret, ude af fokus) — høj-kontrast natlig asfalt og eksistentiel råhed.
- **Verificerede primitives (maks. 3 bærende):** `xerox` (`all`), `halftone_mono` (`bg_materials`), `beat_triggers`: `shake` (dæmpet, kun på `accent`/`drop`) + `stepped_fps: 8`.
- **Typografi:** `ArchivoBlack-Regular` (`~/StudioLibrary/fonts/`) eller `Helvetica Neue` Bold (macOS) sat hårdt op i hjørne/bund med bred negativ kontrast.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#080808`, Highlight `#DFDDD6`, Accent `#6C6C6C`.
  `feFuncR tableValues="0.031 0.875"`, `feFuncG tableValues="0.031 0.867"`, `feFuncB tableValues="0.031 0.839"`.
- **Rytme & stilheds-regel:** Ujævn gade-rytme (`0.35–1.1 s`) uden polerede dissolves — kun hårde `cut`. *Stilhed:* `2.2 s` næsten abstrakt korn/lygte-flade i breakdown uden `beat_triggers`.
- **45–55 % overhalvdel-okklusion:** Brutal bloktekst i `z_band: "under_subject"` bag stærkt kontrast-skåret ryg/frakke-silhuet (45–55 % øvre okklusion så bogstaverne brænder igennem kornet).
- **9:16 `universal_ig_2026`:** Behold mindst ét læsbart lyspunkt (øjne/refleks) i `y ∈ [0.22, 0.56]` og sæt `lyrics_map.json` på ren sort scrim i `y ∈ [0.547, 0.703]`.

---

## `nan-goldin`
- **Inspiration:** Nan Goldin (*The Ballad of Sexual Dependency*) — rå direkte blitz, rødglødende natlig intimitet, diasshow-ærlighed.
- **Verificerede primitives (maks. 3 bærende):** `film_16mm` (`all`), `duotone_accent` (`shadow_color: "#1B0D10"`, `highlight_color: "#F2D7B6"`, `accent_color: "#C43B31"`, lav `accent_strength: 0.35`), `layout: interlude_card` (sorte diasshow-mellemrum).
- **Typografi:** `Georgia` (macOS) eller `CormorantGaramond-Variable` (`~/StudioLibrary/fonts/`) — nøgtern, intim, ikke-råbende.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#1B0D10`, Highlight `#F2D7B6`, Accent `#C43B31`.
  `feFuncR tableValues="0.106 0.949"`, `feFuncG tableValues="0.051 0.843"`, `feFuncB tableValues="0.063 0.714"`.
- **Rytme & stilheds-regel:** Langsom diasshow-puls (`1.2–2.2 s` pr. foto) med et kort sort blink på `downbeat` hver 4. takt. *Stilhed:* `2.4 s` ubevægeligt nærbillede i mørkt rum uden effekter.
- **45–55 % overhalvdel-okklusion:** Diskret hvid sanglinje/titel i `z_band: "under_subject"` bag varm silhuet; 45–55 % okklusion giver dybde som projektion på væggen bag personen.
- **9:16 `universal_ig_2026`:** Brug `framed_4x3` eller blød `full`-beskæring med `y ∈ [0.16, 0.74]`; hold `lyrics_map.json` (`kinetic_line`, `render_scale: 2`) lavt i `y ∈ [0.547, 0.703]`.

---

## `avedon-penn`
- **Inspiration:** Richard Avedon & Irving Penn — nådesløst hvidt/neutralt lærred, isoleret menneskelig tilstedeværelse, skulpturel ro.
- **Verificerede primitives (maks. 3 bærende):** `photo` (`fg_only`, høj skarphed), `graphic_backdrop` (`inpainted_bg_only`, kridhvid/rågrå baggrund), `layout: cutout_world` (lav parallax `10–12 %`).
- **Typografi:** `BodoniModa-Variable` (`~/StudioLibrary/fonts/`) eller `Didot` / `Baskerville` (macOS) med generøs luft omkring hvert ord.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#161616`, Highlight `#F6F5F0`, Accent `#4A4A4A`.
  `feFuncR tableValues="0.086 0.965"`, `feFuncG tableValues="0.086 0.961"`, `feFuncB tableValues="0.086 0.941"`.
- **Rytme & stilheds-regel:** Få, tunge klip (`1.0–2.0 s`), næsten ingen `beat_triggers` (evt. subtil `scale_pop` på `downbeat`). *Stilhed:* `2.5 s` næsten klinisk stilhed mod kridhvidt rum.
- **45–55 % overhalvdel-okklusion:** Monumental serif bag skarp `BiRefNet-V2`-silhuet (`z_band: "under_subject"`), hvor præcis 45–55 % af den øvre bogstavhalvdel dækkes af ansigt/torso — klassisk magasin-forside-spænding.
- **9:16 `universal_ig_2026`:** Centrér portrættet let mod venstre (`x ≈ 0.46`) for at give plads til IG's højre UI; placér sort `lyrics_map.json` i `y ∈ [0.547, 0.703]` uden tung boks.

---

## `leiter-eggleston`
- **Inspiration:** Saul Leiter & William Eggleston — mættet hverdagsfarve, skæve spejl-beskæringer, poetisk stilstand i regn og neon.
- **Verificerede primitives (maks. 3 bærende):** `hsv_color_key` (`min_sat ≥ 0.28`, f.eks. varm gul taxa/rød parasol), `layout: framed_4x3`, `film_16mm` (varm analog kornstruktur).
- **Typografi:** `Optima` (macOS) eller `WorkSans-Variable` (`~/StudioLibrary/fonts/`), meget nedtonet og rolig tracking.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#1E2421`, Highlight `#F2E7CF`, Accent `#D9822B` (plus kodachrome-rød `#B8292F`).
  `feFuncR tableValues="0.118 0.949"`, `feFuncG tableValues="0.141 0.906"`, `feFuncB tableValues="0.129 0.812"`.
- **Rytme & stilheds-regel:** Langsom, observerende rytme (`1.2–2.2 s`) der bevidst klipper *efter* lilletrommen (Chion *delay*). *Stilhed:* `2.0 s` ubevægeligt vindues- eller farveflade-motiv før sidste akts slutskud.
- **45–55 % overhalvdel-okklusion:** Varm cremefarvet tekst (`z_band: "under_subject"`) bag delvis forgrunds-silhuet/rekvisit med 45–55 % øvre dækning.
- **9:16 `universal_ig_2026`:** Udnyt vertikalt dybderum i `framed_4x3` eller høj `full`-ramme i `y ∈ [0.16, 0.76]`; hold `lyrics_map.json` (`kinetic_line`, `render_scale: 2`) sikkert i `y ∈ [0.547, 0.703]`.
