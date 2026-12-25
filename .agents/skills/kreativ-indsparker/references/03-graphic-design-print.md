# 03 — Graphic Design & Print (5 Stilarter)

Indlæses kun on-demand fra `style-index.md`. Alle primitives er verificerede i `engine/direction.py` (CelStudio v11.1.0 / CutStudio v2.7.1).

---

## `swiss-grid`
- **Inspiration:** Josef Müller-Brockmann, International Typographic Style — streng modulær orden, asymmetrisk balance, hvid luft.
- **Verificerede primitives (maks. 3 bærende):** `layout: framed_4x3` (på ren `graphic_backdrop`), `photo` (let `film_grade` neutral), `lyrics` (`mode: "kinetic_line"`, `render_scale: 2`).
- **Typografi:** `Inter-Variable` eller `WorkSans-Variable` (`~/StudioLibrary/fonts/`), alternativt `Helvetica Neue` (macOS) med tydelig vægtkontrast.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#111111`, Highlight `#F4F3EE`, Accent `#D92B2B`.
  `feFuncR tableValues="0.067 0.957"`, `feFuncG tableValues="0.067 0.953"`, `feFuncB tableValues="0.067 0.933"`.
- **Rytme & stilheds-regel:** Præcise metriske klip på hver 2. eller 4. `beat`; ingen `shake` eller `digital_glitch`. *Stilhed:* `1.8 s` ren gitter-pause med kun ét rødt datapunkt og et roligt fotografi.
- **45–55 % overhalvdel-okklusion:** Stram venstrestillet bloktekst (`z_band: "under_subject"`) der skæres af et skarpt arkitektonisk FG-udsnit i den øvre halvdel (45–55 % dækning).
- **9:16 `universal_ig_2026`:** Definer et 4-kolonners vertikalt gitter præcis inde i `x ∈ [0.056, 0.880]`, `y ∈ [0.148, 0.781]`; lås `lyrics_map.json` i fast baseline i `y ∈ [0.547, 0.703]`.

---

## `constructivism-dada`
- **Inspiration:** Aleksandr Rodtjenko, El Lissitzky, Hannah Höch — diagonal kraft, rød/sort agitprop, skæv fotomontage.
- **Verificerede primitives (maks. 3 bærende):** `layout: collage_zine`, `duotone_accent` (`shadow_color: "#111010"`, `highlight_color: "#EDE3CF"`, `accent_color: "#D01C1F"`, `accent_mode: "tint_edges"` eller `"highlights"`), `shape_mask: diagonal_wipe`.
- **Typografi:** `DIN Condensed Bold` eller `Anton-Regular` (`~/StudioLibrary/fonts/`), alternativt `Impact` (macOS) roteret let for dynamik.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#111010`, Highlight `#EDE3CF`, Accent `#D01C1F`.
  `feFuncR tableValues="0.067 0.929"`, `feFuncG tableValues="0.063 0.890"`, `feFuncB tableValues="0.063 0.812"`.
- **Rytme & stilheds-regel:** Aggressiv diagonal kollision på `snare`/`accent` via `material_swap` (mellem rød og S/H). *Stilhed:* `1.5 s` ren rød kile over stillestående sort/hvid collage-figur uden blink.
- **45–55 % overhalvdel-okklusion:** Diagonalt banner (`z_band: "under_subject"`) bag `BiRefNet-V2`-skuldersilhuet, så 45–55 % af den øvre halve typografiflade bærer motivet som en trykt plakat.
- **9:16 `universal_ig_2026`:** Hold alle diagonale bjælker og `collage_zine`-lag inden for `x ∈ [0.056, 0.880]`; brug `split_2v` (`stacked`) til duale slogan-rammer.

---

## `bauhaus-destijl`
- **Inspiration:** Piet Mondrian, Herbert Bayer, László Moholy-Nagy — primærfarver, ortogonale felter, klar funktionel geometri.
- **Verificerede primitives (maks. 3 bærende):** `layout: grid_2x2` (eller `split_2v` `stacked`), `graphic_backdrop` med skiftende primærflader (`bg_color_cycle` på `downbeat`), `shape_mask: custom_svg_mask`.
- **Typografi:** `Jost-Variable` (`~/StudioLibrary/fonts/`), alternativt `Futura` (macOS) — rent geometrisk sans uden pynt.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#141414`, Highlight `#F5F2EB`, Accent `#0047AB` (suppleret af `#E63946` og `#F4C430`).
  `feFuncR tableValues="0.078 0.961"`, `feFuncG tableValues="0.078 0.949"`, `feFuncB tableValues="0.078 0.922"`.
- **Rytme & stilheds-regel:** Tydelig 4/4-takt med farvefeltskifte (`bg_color_cycle`) kun på `downbeat`. *Stilhed:* `1.6 s` pause hvor tre felter er ensfarvede og kun ét rum bærer et roligt motiv.
- **45–55 % overhalvdel-okklusion:** Geometrisk `Jost-Variable` blok i `z_band: "under_subject"` bag `cutout_sticker`-profil (45–55 % overlap på den øvre halvdel af billedfeltet).
- **9:16 `universal_ig_2026`:** Tilpas `grid_2x2`-felterne med en asymmetrisk højre margen, så intet nøglemotiv rammer `x > 0.880`; hold `lyrics_map.json` centreret i `y ∈ [0.547, 0.703]`.

---

## `riso-punk-grunge`
- **Inspiration:** 1980'er UK post-punk zines, Factory Records, risografi — hård kopimaskine-kontrast, rasterprikker, én neon-accent.
- **Verificerede primitives (maks. 3 bærende):** `xerox` (`all`), `halftone_mono` (`bg_materials`), `duotone_accent` (`accent_mode: "highlights"`, f.eks. neon pink eller syre-grøn).
- **Typografi:** `Archivo-Variable` eller `Arial Black` (`~/StudioLibrary/fonts/`), parret med `IBMPlexMono-Bold` til rå zine-labels og `lyrics_map.json`.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#16121A`, Highlight `#F0EAD6`, Accent `#FF006E` (risografi-fluo).
  `feFuncR tableValues="0.086 0.941"`, `feFuncG tableValues="0.071 0.918"`, `feFuncB tableValues="0.102 0.839"`.
- **Rytme & stilheds-regel:** Skarp `0.25–0.55 s` punk-klipning med `rgb_shift` kun på `snare` i én akt. *Stilhed:* `1.3 s` rå fotokopi-side (`interlude_card`) uden triggers som overgang til sidste vers.
- **45–55 % overhalvdel-okklusion:** Tyk sort/fluo overskrift i `z_band: "under_subject"` bag `xerox`-FG, hvor 45–55 % af toppen brydes af hoved/hårkant for taktil zine-dybde.
- **9:16 `universal_ig_2026`:** Sørg for tydelig øjencontrast i `xerox`-ansigter (evt. lokal `duotone_accent` maskering) og lås `lyrics_map.json` med scrim i `y ∈ [0.547, 0.703]`.

---

## `acid-y2k-brutal`
- **Inspiration:** Late-90's/Y2K rave flyers, brutalisme, vidvinkel-skatevideo — kromfornemmelse, forvrænget rum, ironisk glitch.
- **Verificerede primitives (maks. 3 bærende):** `fisheye` (`all`), `digital_glitch` (`snare`/`accent`, 80–120 ms), `beat_triggers`: `rgb_shift` + `material_toggle` (mellem `photo` og `halftone_mono`).
- **Typografi:** `Syne-Variable` (`~/StudioLibrary/fonts/`) til ekstrabrede overskrifter + `ShareTechMono-Regular` til metadata/BPM-hud.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#090C0E`, Highlight `#DCE6E9`, Accent `#B8FF00` (acid lime).
  `feFuncR tableValues="0.035 0.863"`, `feFuncG tableValues="0.047 0.902"`, `feFuncB tableValues="0.055 0.914"`.
- **Rytme & stilheds-regel:** Hyper-kinetisk omkvæd med `0.25–0.45 s` klip og maks. 2 `StutterEvent`s pr. 25 s. *Stilhed:* `1.4 s` rent `fisheye`-still i breakdown før `rgb_shift` slår til igen.
- **45–55 % overhalvdel-okklusion:** Ekstrabred `Syne-Variable` bag vidvinkel-FG (`z_band: "under_subject"`) med 45–55 % okklusion i øvre halvdel, så teksten buler visuelt uden om personen.
- **9:16 `universal_ig_2026`:** Hold `fisheye`-vignette åben i centeret og hold alle syre-farvede badges og `lyrics_map.json` (`word_pop`, `render_scale: 2`) inden for `x ∈ [0.056, 0.880]`, `y ∈ [0.547, 0.703]`.
