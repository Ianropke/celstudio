# Style Index — 26 Visuelle Stilarter (CelStudio v11.2.0 + CutStudio v2.8.0)

Kompakt opslagsindeks over 26 film-, typografi-, print-, foto- og glitch-stilarter.
**Progressiv indlæsning:** Læs altid kun denne fil først, og indlæs derefter kun de 1–2 relevante domænefiler (`01`–`05`). Brug kun verificerede `direction.py`-primitives (`halftone_mono`, `duotone_accent`, `xerox`, `frame_echo`, `digital_glitch`, `pixel_sort` m.fl. — aldrig ikke-byggede filtre).

| # | Slug | Domænefil | Kerneudtryk | Typisk tempo | 1-linjes motor-kobling |
|---|---|---|---|---|---|
| 1 | `nouvelle-vague` | `01-film-history.md` | Jump-cuts, fransk kold S/H, rastløst dagslys | 95–130 BPM | `film_16mm` + `halftone_mono` + `cut`/`whip_left` |
| 2 | `la-jetee` | `01-film-history.md` | Fotomontage i holdte stillbilleder & hukommelse | 60–90 BPM | `halftone_mono` + `stepped_fps: 2–4` + `interlude_card` |
| 3 | `noir-caligari` | `01-film-history.md` | Hårde skyggegitter, skrå vinkler, høj kontrast | 75–105 BPM | `silhouette` + `blinds_bars` + `xerox` |
| 4 | `giallo-grindhouse` | `01-film-history.md` | Skarpe primærfarver, 70'er-korn, chokklip | 110–140 BPM | `hsv_color_key` + `film_16mm` + `invert_flash` |
| 5 | `wong-kar-wai` | `01-film-history.md` | Step-printing neon, smægtende bevægelsesspor | 70–100 BPM | `frame_echo` (`screen`, 4–6) + `duotone_accent` + `stepped_fps: 12` |
| 6 | `farocki-surveillance` | `01-film-history.md` | Operativt blik, split-screen, kølig overvågning | 85–120 BPM | `thermal_flir`/`night_vision_ir` + `split_2v` + `found_footage_hud` |
| 7 | `saul-bass` | `02-title-and-motion.md` | Udklippede geometriske flader & stram grafik | 100–132 BPM | `cutout_sticker` + `graphic_backdrop` + `iris_circle` |
| 8 | `pablo-ferro` | `02-title-and-motion.md` | Hektisk split-screen & håndtegnet energi | 115–150 BPM | `split_2v`/`split_3` + `pip_stack` + `speed_lines` |
| 9 | `binder-007` | `02-title-and-motion.md` | Grafisk blændeåbning, silhuet & prik-fokus | 90–124 BPM | `keyhole`/`iris_circle` + `silhouette` + `hsv_color_key` |
| 10 | `kyle-cooper` | `02-title-and-motion.md` | Rå skrabe-tekstur, makabert xerox-rytmeskift | 80–128 BPM | `xerox` + `digital_glitch` + `interlude_flash` |
| 11 | `spider-verse` | `02-title-and-motion.md` | Tegneserie-energi, stepped FPS, 3D-ekstrudering | 105–145 BPM | `spiderverse` + `cel_3d_typography` + `stepped_fps: 12` |
| 12 | `swiss-grid` | `03-graphic-design-print.md` | Asymmetrisk gitter, sans-serif klarhed, ro | 85–118 BPM | `framed_4x3` + `graphic_backdrop` + `lyrics` (`kinetic_line`) |
| 13 | `constructivism-dada` | `03-graphic-design-print.md` | Diagonal kollision, rød/sort agitprop-collage | 110–145 BPM | `diagonal_wipe` + `duotone_accent` + `collage_zine` |
| 14 | `bauhaus-destijl` | `03-graphic-design-print.md` | Primær-rektangler, ortogonal balance, ren form | 95–125 BPM | `grid_2x2` + `graphic_backdrop` + `custom_svg_mask` |
| 15 | `riso-punk-grunge` | `03-graphic-design-print.md` | Post-punk zine, raster-blødning, duotone-chok | 120–160 BPM | `xerox` + `halftone_mono` + `duotone_accent` |
| 16 | `acid-y2k-brutal` | `03-graphic-design-print.md` | Krom/syre-kontrast, rå hud, anti-poleret Y2K | 125–155 BPM | `fisheye` + `digital_glitch` + `rgb_shift` |
| 17 | `klein-contact` | `04-photography-books.md` | Rå kontaktark-energi, blyant-markering, korn | 100–132 BPM | `filmstrip` + `film_16mm` + `pencil_sketch` |
| 18 | `moriyama-provoke` | `04-photography-books.md` | Are-Bure-Boke: grynet, uskarpt, blækket S/H | 85–128 BPM | `xerox` + `halftone_mono` + `shake` |
| 19 | `nan-goldin` | `04-photography-books.md` | Intim blitz-diasshow-varme, rå natlig nærvær | 65–95 BPM | `film_16mm` + `duotone_accent` + `interlude_card` |
| 20 | `avedon-penn` | `04-photography-books.md` | Klinisk studie-isolation, knivskarp silhuet | 70–100 BPM | `photo` + `inpainted_bg_only` + `cutout_world` |
| 21 | `leiter-eggleston` | `04-photography-books.md` | Mættet hverdagsfarve, skæv poetisk beskæring | 68–96 BPM | `hsv_color_key` + `framed_4x3` + `film_16mm` |
| 22 | `asendorf-pixelsort` | `05-glitch-musicvideo.md` | Luminans-sortering der smelter baggrunden | 95–138 BPM | `pixel_sort` (`inpainted_bg_only`, `edge_randomness_pct: 20–40`) |
| 23 | `menkman-glitch` | `05-glitch-musicvideo.md` | Kompressionsbrud, båndfejl, bevidst signalstøj | 115–152 BPM | `digital_glitch` + `vhs_pal` + `material_toggle` |
| 24 | `paik-feedback` | `05-glitch-musicvideo.md` | Analoge video-ekkoer & cyklisk farveskift | 90–130 BPM | `vhs_pal` + `frame_echo` (`lighten`, 5–6) + `bg_color_cycle` |
| 25 | `gondry-odell-mv` | `05-glitch-musicvideo.md` | Håndlavet analog optisk leg & lag-gentagelse | 100–134 BPM | `cutout_world` + `pencil_sketch` (`line_boil`) + `pip_stack` |
| 26 | `a24-ecm-minimal` | `05-glitch-musicvideo.md` | Åndende negativt rum, diskret serif, rolig bue | 55–85 BPM | `photo` + `watercolor` (`fg_only`/svag) + `style_atome_stage` |

## Fælles motor-regler for alle 26 stilarter
- **Direction-format:** Altid `direction_version: "2.0"` (`events` + `event_order`) via `apply_patch.py`.
- **Safe-zone (9:16 `universal_ig_2026`):** Hold grafik/tekst inden for `x ∈ [0.056, 0.880]`, `y ∈ [0.148, 0.781]`; lyrikbånd i `y ∈ [0.547, 0.703]`. Brug `split_2v` (`stacked`) frem for `split_2h`.
- **Okklusionsregel (typografi bag silhuet):** Placér `z_band: "under_subject"` / `cel_3d_typography` så **45–55 % af teksten dækkes af den øverste halvdel** (hår/skulder-linje bryder bogstaverne) — høj læsbarhed uden at flade dybden.
- **Stilheds-regel:** Mindst ét holdt *La Jetée*/*Ma*-moment (1,2–2,5 s) hvor `beat_triggers` pauses og billedet ånder.
