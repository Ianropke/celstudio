# 01 — Film History (6 Stilarter)

Indlæses kun on-demand fra `style-index.md`. Alle primitives er verificerede i `engine/direction.py` (CelStudio v11.1.0 / CutStudio v2.7.1).

---

## `nouvelle-vague`
- **Inspiration:** Jean-Luc Godard (*À bout de souffle*), François Truffaut — gade-dagslys, bevidste jump-cuts, anti-poleret modernisme.
- **Verificerede primitives (maks. 3 bærende):** `film_16mm` (`all`), `halftone_mono` (`all`), `layout: framed_4x3` + hårde `cut`-overgange; evt. `gemini` (`gemini-nano-banana-3` RGBA) til et enkelt fransk avis-rekvisit.
- **Typografi:** `ArchivoBlack-Regular` (`~/StudioLibrary/fonts/`) eller `Futura` (macOS) til kapitelkort; `IBMPlexMono-Regular` til tidsmarkører og `lyrics_map.json` (`kinetic_line`, `render_scale: 2`).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#17191C`, Mid `#7D8285`, Highlight `#ECE8DF`, Accent `#C82333`.
  `feFuncR tableValues="0.090 0.925"`, `feFuncG tableValues="0.098 0.910"`, `feFuncB tableValues="0.110 0.875"`.
- **Rytme & stilheds-regel:** Hårde jump-cuts i samme rum (`0.35–0.80 s`) på `snare`/`onset`. *Stilhed:* Efter 4 jump-cuts holdes ét profilbillede i `1.8 s` uden `beat_triggers`.
- **45–55 % overhalvdel-okklusion:** Hvid kapitel-overskrift i `z_band: "under_subject"` bag `BiRefNet-V2`-silhuet; overhalvdelen (kasket/skulder) dækker 45–55 % af versalernes bund, så bogstaverne stadig læses sikkert over himmelbåndet.
- **9:16 `universal_ig_2026`:** Kør `framed_4x3` centreret i `y ∈ [0.18, 0.72]` med sort/rå hvid ramme; hold `lyrics_map.json` i `y ∈ [0.547, 0.703]`, `x ∈ [0.056, 0.880]`.

---

## `la-jetee`
- **Inspiration:** Chris Marker (*La Jetée*, 1962) — fotomontage af næsten frosne øjeblikke, hukommelse og voiceover-tyngde.
- **Verificerede primitives (maks. 3 bærende):** `halftone_mono` (`all`), `stepped_fps: 2–4`, `layout: interlude_card` (sorte tekstpauser med diskret scrim); `film_16mm` kun som fin kornstruktur.
- **Typografi:** `CormorantGaramond-Variable` (`~/StudioLibrary/fonts/`) eller `Georgia` (macOS) med let spærret tracking; undertekster via `lyrics_map.json` (`kinetic_line`, `render_scale: 2`).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#0F1012`, Highlight `#E5E0D5`, Accent `#9EA3A8`.
  `feFuncR tableValues="0.059 0.898"`, `feFuncG tableValues="0.063 0.878"`, `feFuncB tableValues="0.071 0.835"`.
- **Rytme & stilheds-regel:** Langsom tonal montage (`1.4–2.5 s` pr. stillbillede) med minimal Ken Burns. *Stilhed:* Ét 2,5 s frossent nærbillede midt i nummerets breakdown — kun ren `photo`/`halftone_mono`, nul `trigger_fx`.
- **45–55 % overhalvdel-okklusion:** Kort erindringsord placeres i `z_band: "under_subject"` bag stående rygfigur, hvor figurens øvre torso dækker 45–55 % af ordets flade.
- **9:16 `universal_ig_2026`:** Behold portrættet centreret i øvre safe-zone (`y ∈ [0.16, 0.64]`), sæt `interlude_card`-tekst i `y ∈ [0.547, 0.703]` og undgå top/bund Reels-UI.

---

## `noir-caligari`
- **Inspiration:** Tysk ekspressionisme (*Das Cabinet des Dr. Caligari*, *The Third Man*) — persienne-skygger, paranoia, skæv kontrast.
- **Verificerede primitives (maks. 3 bærende):** `silhouette` (`fg_only`) eller `xerox` (`all`), `shape_mask: blinds_bars` (med `mask_pulse` på `downbeat`), `duotone_accent` (`shadow_color: "#0A0B0E"`, `highlight_color: "#E4DEC9"`).
- **Typografi:** `BodoniModa-Variable` eller `Bodoni 72 Smallcaps Book` (`~/StudioLibrary/fonts/`), alternativt `Didot` (macOS) for skarpe seriffer.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#0A0B0E`, Highlight `#E4DEC9`, Accent `#B5945B`.
  `feFuncR tableValues="0.039 0.894"`, `feFuncG tableValues="0.043 0.871"`, `feFuncB tableValues="0.055 0.788"`.
- **Rytme & stilheds-regel:** Klip på `downbeat`/`accent` med hårde `cut` og én `diagonal_wipe` ved vendingen. *Stilhed:* Et `1.6 s` skyggekast gennem `blinds_bars`, hvor alt undtagen én svag gade-refleks står stille.
- **45–55 % overhalvdel-okklusion:** Skæve `cel_3d_typography`-versaler (`blender_3d`, `z_band: "under_subject"`, native RGBA) bag hat-/skuldersilhuet med 45–55 % overlap på den øvre halvdel af billedfeltet.
- **9:16 `universal_ig_2026`:** Orientér `blinds_bars` diagonalt gennem `y ∈ [0.148, 0.781]`, så øjne og lyrik i `y ∈ [0.547, 0.703]` aldrig skjules i sort spalte.

---

## `giallo-grindhouse`
- **Inspiration:** Dario Argento (*Suspiria*, *Profondo Rosso*), 70'er-exploit-film — giftig farvespænding, groft korn, chok-skift.
- **Verificerede primitives (maks. 3 bærende):** `hsv_color_key` (`min_sat ≥ 0.28`, rød/amber rekvisit), `film_16mm`, `beat_triggers`: `invert_flash` eller `rgb_shift` kun på `snare`/`drop`.
- **Typografi:** `Anton-Regular` (`~/StudioLibrary/fonts/`) eller `Impact` (macOS) i stram blokstil med tynd sort scrim.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#12060A`, Highlight `#F2E5C6`, Accent `#D90429` (plus nødfarve `#2EC4B6`).
  `feFuncR tableValues="0.071 0.949"`, `feFuncG tableValues="0.024 0.898"`, `feFuncB tableValues="0.039 0.776"`.
- **Rytme & stilheds-regel:** Aggressiv klipning (`0.25–0.65 s`) i omkvæd med maks. 2 `StutterEvent`s pr. 25 s. *Stilhed:* `1.4 s` ubevægelig rød dør/skygge før `drop`, ingen `invert_flash`.
- **45–55 % overhalvdel-okklusion:** Stor rød titel i `z_band: "under_subject"` bag tæt profil-silhuet (45–55 % overhalvdel dækkes af ansigtskontur, venstre/højre kant af bogstaver står knivskarpt).
- **9:16 `universal_ig_2026`:** Brug `split_2v` (`stacked`) til duale chok-reaktioner; undgå `split_2h`. Hold titel og `lyrics_map.json` i `x ∈ [0.056, 0.880]`, `y ∈ [0.547, 0.703]`.

---

## `wong-kar-wai`
- **Inspiration:** Wong Kar-wai / Christopher Doyle (*Chungking Express*, *In the Mood for Love*) — step-printed neon-slør, længsel, natregn.
- **Verificerede primitives (maks. 3 bærende):** `frame_echo` (`frames: 4–6`, `decay: 0.68`, `blend_mode: "screen"`), `duotone_accent` (`shadow_color: "#0F2421"`, `highlight_color: "#F3D9B1"`, `accent_color: "#C93B2B"`), `stepped_fps: 12`.
- **Typografi:** `CormorantGaramond-Variable` eller `BodoniModa-Variable` (`~/StudioLibrary/fonts/`), alternativt `Palatino` (macOS) med diskret varm glød.
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#0F2421`, Highlight `#F3D9B1`, Accent `#C93B2B`.
  `feFuncR tableValues="0.059 0.953"`, `feFuncG tableValues="0.141 0.851"`, `feFuncB tableValues="0.129 0.694"`.
- **Rytme & stilheds-regel:** Flydende 12 fps step-printing på klip med `pan_x`/`scale`-bevægelse (sluk `frame_echo` på helt stille fotos). *Stilhed:* `2.0 s` natlig stilhed uden `beat_triggers`, kun langsom zoom-out mod neonlys.
- **45–55 % overhalvdel-okklusion:** Dæmpet poesi-linje i `z_band: "under_subject"` bag skulder/nakke-silhuet; dæk 45–55 % i øvre halvdel så ekko-lysene flyder rundt om bogstaverne.
- **9:16 `universal_ig_2026`:** Udnyt vertikalt negativt rum over hovedet til `frame_echo`-spor; fastgør undertekster (`lyrics_map.json`, `kinetic_line`, `render_scale: 2`) i `y ∈ [0.547, 0.703]`.

---

## `farocki-surveillance`
- **Inspiration:** Harun Farocki — "operative billeder", termo/IR-overvågning, klinisk sammenligning mellem to synspunkter.
- **Verificerede primitives (maks. 3 bærende):** `thermal_flir` eller `night_vision_ir` (`inpainted_bg_only` eller `all`), `layout: split_2v` (`stacked`), `found_footage_hud` med scrim + kontinuerlig `startTimecodeSec`.
- **Typografi:** `ShareTechMono-Regular` eller `IBMPlexMono-Regular` (`~/StudioLibrary/fonts/`), alternativt `Menlo` (macOS).
- **Hex-palet & SVG `feComponentTransfer`:** Shadow `#081210`, Highlight `#9CF6D6`, Accent `#FF6B35` (termisk spids).
  `feFuncR tableValues="0.031 0.612"`, `feFuncG tableValues="0.071 0.965"`, `feFuncB tableValues="0.063 0.839"`.
- **Rytme & stilheds-regel:** Mekanisk metrisk klipning (`0.75–1.0 s`) synkroniseret med `beat`/`onset`. *Stilhed:* Et `1.8 s` låst overvågningsbillede hvor kun tidskoden tæller videre uden nye klip.
- **45–55 % overhalvdel-okklusion:** Stort kamera-ID / koordinat i `z_band: "under_subject"` bag `BiRefNet-V2`-figur (45–55 % øvre okklusion); `found_footage_hud` forbliver skarpt i `z_band: "hud"`.
- **9:16 `universal_ig_2026`:** Altid `split_2v` (`stacked`, øverste/nederste felt i `y ∈ [0.148, 0.781]`) så begge billedspor er ulåste af IG's højre knapkolonne.
