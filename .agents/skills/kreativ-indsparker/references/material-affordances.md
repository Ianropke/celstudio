# Material Affordances — CelStudio v11.2.0 / CutStudio v2.8.0

Kobling mellem verificerede primitives, filmhistorisk slægtskab, styrker, typiske artefakter og konkrete benspænd.

| Primitive | Filmisk slægtskab | Styrke | Typisk slop / artefakt | Benspænd / modgreb |
|---|---|---|---|---|
| `pencil_sketch` + `line_boil` | *Take On Me*, rotoscoping | Taktil håndlavet uro på `stepped_fps: 8–12` | Fladt filter-udtryk på hele billedet | Brug hybrid FG/BG-split (skitse-FG mod foto-BG) |
| `xerox` / `halftone_mono` | 1980'er UK zine, Factory Records | Brutal kontrast og grafisk ro | For mørke ansigter uden øjencontrast | Kombinér med én skarp `duotone_accent` eller `hsv_color_key` |
| `hsv_color_key` | *Sin City*, *Schindler's List* | Øjeblikkelig øjenstyring i 9:16 | Små støjpixels i hud/baggrund | Vælg ét stærkt rekvisit-hue (`min_sat ≥ 0.28`) og målret 1–2 akter |
| `pixel_sort` (`target_layer`, `edge_randomness_pct`) | Databending, glitch-kunst | Smeltende opløsning af BG omkring skarp FG | Flade "stregkode"-striber ved `0 %` | Sæt `target_layer: "inpainted_bg_only"` + `edge_randomness_pct: 20–40` |
| `digital_glitch` | Digital signalfejl, hyperpop | Skarp 80–150 ms perkussiv markering | Træthed ved konstant brug | Reserver kun til `snare`/`accent` i én akt |
| `vhs_pal` / `film_16mm` | Analog tape, 90'er Wu-Tang 16mm | Fysisk varme, gate-weave, scanning-artefakter | Mudret midtone på mobilskærm | Hold `framed_4x3` eller rene `cut`-overgange for rytmisk stramhed |
| `thermal_flir` / `night_vision_ir` | Found footage, taktisk IR | Umiskendelig stemningsskifte i Akt 3 | Lys tekst forsvinder mod varm himmel | Par med `found_footage_hud` (scrim + `startTimecodeSec`) |
| `frame_echo` (`frames: 2–6`) | Wong Kar-wai step-printing | Drømmende bevægelsesspor på `screen`/`lighten` | Udtværing på stille fotos | Aktivér kun på klip med tydelig `pan_x` eller `scale`-bevægelse |
| `split_2v` (`stacked`) / `pip_stack` | Split-screen-thriller, pop-collage | Kontrapunkt og hurtig ophobning på beat | `split_2h` klippes i 9:16 højre IG-kolonne | Foretræk `split_2v` `stacked` i `universal_ig_2026`-båndet |
| `iris_circle` / `keyhole` / `blinds_bars` | Saul Bass, stumfilm, spion-intro | Stærkt åbnings-benspænd & motiv-maskering | Lukker helt tæt ved høj FG-dækning | Vælg helfigur (`fgCoverage < 0.20`) til `keyhole` + `silhouette` |
| `cutout_world` + `BiRefNet-V2`/`LaMa` | Pop-art, collage-verdener | Ren silhuet + `under_subject` dybde | Perspektivbøjning ved stor parallax | Hold parallax på 10–20 % (10–15 % crop); ≤ 12 % ved gitre |
| `cel_3d_typography` (Blender 5.3 RGBA) | 3D plakat-typografi, Spider-Verse | Ægte ekstruderet cel-shading bag BiRefNet-FG | For lille/bred tekst ved lange ord | Native RGBA (aldrig BiRefNet på 3D), lokal TTF, `universal_ig_2026` |
| `style_atome_stage` (Blender 5.3) | Ligne Claire, grafisk arkitektur | Ren 3D-kamerabane på 60-frame batch | GPv3 LineArt kan være tynd uden tuning | Brug som kort 1–2 s mellemspil med stærk farvekontrast |
| `lyrics_overlay` (`render_scale: 2`) | Kinetisk lyrikvideo, lydløs IG | Knivskarp typografi i `universal_ig_2026` | Kollision med Reels-UI eller hurtig CPS | Brug `stable-ts[mlx]` forced align + scrim + lokal font i `y ∈ [0.547, 0.703]` |
| `StutterEvent` + `whip_left` | Hip-hop/rock montage | Fysisk slagkraft på droppet | Kvalmende gentagelse | Maks. 2 stutters og 1–2 whip-pans pr. 25 s |
| `visual_glue` (`grade_preset`, `grain_amount`, `target_fps`) | 16mm/35mm-print, samlet optik | Binder heterogene fotos/video/3D sammen i ét univers | Støj/flimmer på `proxy` el. dobbelt-grade på HUD | Brug `grade_preset: "none"` + let `grain_amount` (0.12–0.20) ved blandede kilder; hold HUD i `postGrade` |
| `audio_mix` (`voiceover` + `ducking` + `keep_clip_ambient`) | Dokumentar, rejsefilm | Klar tale over musik uden at dræbe rumlyd | Pumpende kompressor eller håndterings-thumps | Sæt `threshold_db: -28`, `reduction_db: -12`, `keep_clip_ambient: true` + `clean_audio_transition_noise` |
| `location_card` / `chapter_card` | Redaktionel rejsefilm, A24-kapitler | Offline, konsistent geografi og kapitelrytme | UI-kollision eller tekstlæk i overgange | Hold i `universal_ig_2026` og sæt indgående `inMs >= incoming_transition_ms + 330` |
| `overlay_layers` (`under_subject`/`over_subject`/`hud`) | Hybrid 2.5D + 3D-grafik | Præcis z-order med `normal`/`screen`/`multiply`/`overlay`/`lighten` | `HUD_TYPES` skubbes foran FG ved `enable_depth: true` | Lever baggrundsgrafik som `rgba_cutout`/`png_sequence`/`blender_3d` (aldrig `webOverlay`) når depth er aktiv |
| `v11.3` Photoreal 3D VFX (Cycles + PnP) | Live-action VFX-integration | Fysisk forankret 3D i håndholdt/nat-video | *"2013 CG spotlights"*, matte-halo, flydende refleksion | `k1=0` + landmark-PnP, målte 3D-lyskilder, `fg_use_plate_rgb=True`, 2-lags våd refleksion m. ray-okklusion, QA-Gate 2 keyframes |
