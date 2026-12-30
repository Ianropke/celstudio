# Generative Alchemy (`Nano Banana 3` + Google Flow + CelStudio/CutStudio)

> On-demand reference for `kreativ-indsparker` og `vildskud-ideator`. Ingen always-on tokens — indlæs kun når billed-/videomaterialet skal løftes ud over klassisk klipning og 2D/3D-grafik.

## 1. 6 Hybrid Craft Primitives

| Greb | Motor / Pipeline | Hvad det gør | Hvornår det overrasker |
|---|---|---|---|
| **Reality-to-Print Fracture** | `Nano Banana 3` (2K) → CelStudio / CutStudio | Forvandler et rigtigt foto til taktil trykkunst (fx vintage indisk *matchbox art*, botanisk krydderitavle, risografi, træsnit) og flash-klipper 2–4 frames eller lægger udklip mod fotoet. | Når en hverdagsting pludselig afslører sin grafiske sjæl på ét lydslag. |
| **Portal Morph (First→Last Frame Bridge)** | `Omni 1.2 Flash` / `Veo 3.1` (`5–6 s`) | Bruger to rigtige fotos som `first_frame` og `last_frame`, så damp, glas, dørlys eller en sauce-swirl fysisk morpher én lokation/ret ind i den næste. Trim ease-out halen i CutStudio. | Når seeren ikke kan se klippet mellem rum eller retter. |
| **Living Still / Macro Alchemy** | `Omni 1.2 Flash` (`4.0 s`, `1080p`, låst foto-anker) | Vækker ét knivskarpt stillfoto til live med ultrasubtil fysisk bevægelse: damp, olie-glans, levende lys eller krydderistøv. | Når et "foto" pludselig ånder uden at ligne AI-video. |
| **Tactile Artifact Frame** | `Nano Banana 3` (2K) → CelStudio `overlay_layers` / `web_overlays` | Omsætter en rigtig menu, regning, ølbrik eller tændstikæske til en håndtegnet/scannet grafisk ramme eller titelkort, der binder filmens kapitler sammen. | Når selve stedets artefakter bliver filmens grafiske system. |
| **Scale-Shift World-Flip** | `Nano Banana 3` + `Omni 1.2 Flash` → råt hard-cut | Genfortolker et lodret overhead-foto som belyst miniature-landskab (fx skåle som kratere/bydel i aftentåge) og klipper hårdt tilbage til rå håndholdt virkelighed. | Når hyper-poetisk kunst møder et uperfekt menneskeligt øjeblik. |
| **Place-Locked Set Extension** | `flow_agent_images` (`kind: "place"`) | Holder arkitektur, prop-layout og lys konsistent på tværs af flere kameravinkler i samme miljø/lokation. | Når du mangler et establishing- eller modskud i samme rum. |

## 2. Hårde Tekniske & Regionale Guardrails (matcher `google-flow-studio`)

- **Modeller:** Brug **`Nano Banana 3`** (2K default; **aldrig** pensioneret `Nano Banana Pro`) til billeder/stilskift og **`Omni 1.2 Flash`** (`3–15 s`, `720p`+) eller **`Veo 3.1`** (`4`/`6`/`8 s`) til video.
- **EU/EEA (Danmark):** Upload **aldrig** eksterne videoer til redigering og brug **aldrig** Flow Avatars. Generér altid video fra prompts eller start/slut-keyframes (`first_frame` / `last_frame`), og byg video-karakterer via `flow_character` (`describe`).
- **Batch-sikkerhed:** Sæt altid `variants: 1` pr. scene entry ved `1080p`/upscaled Flow-kald (undgår `720 s` timeout). Kør 2–3 separate `variants: 1` kald, hvis der skal sammenlignes takes.
- **8 fps motion QA:** Inspicér kandidat-broer som **8 fps contact strips** (`read_file`) for ansigts-/skulder-morphing, interne frame-jumps (`f=4→5`) og flipped reveals før et take låses.
- **Solid foreground occlusion & variationskrav:** Bed aldrig Flow om at opløse tøj eller skuldre i gelændere/vægge ved `x=0`/`x=W`. Variér bro-mekanismen mellem kapitler (linse, dørkarm, damp, lys-halation, materiale) i stedet for at gentage samme overgang.
- **Budget:** `0 DKK` i rigtige penge (ingen betalte eksterne API'er). Rigelige Flow-credits = optimer for **visuel kvalitet** (kør dog altid `flow_status` først).

## 3. Anti-Slideshow Kill-List (Hård Pre-Production Gate)

En Reel, short eller billedbåret video **må ikke** godkendes til produktion, hvis den bryder disse regler:

1. **Maks. 2 rå stillfotos i træk** uden enten et rigtigt videoklip, en Flow-bro (`Portal Morph` / `Living Still`), en `Nano Banana 3`-transformation eller et bevidst grafisk/lydmæssigt brud.
2. **Obligatorisk 0–3 s hook:** Åbningen skal indeholde ét *"hvordan fanden gjorde du det?"*-øjeblik (visuelt brud, match-cut, morph eller stærk fysisk kontrast).
3. **Mindst ét Generative Alchemy- eller taktilt håndværksgreb** når Flow / `Nano Banana 3` er tilgængeligt (undtagen når brugeren eksplicit vælger ren dokumentar i `Rute A`).
4. **Lyd-forankring:** Ingen væg-til-væg generisk stock-musik + ensartede 2-sekunders klip. Brug **diegetisk lyd** (syden, knas, skål, gadelyd) som rytmespor eller bevidst Chion-kontrapunkt.
5. **Menneskelig/taktil kontrast:** Sæt stiliserede AI-/trykkunst-frames op mod rå, uperfekte, ægte øjeblikke — så resultatet aldrig føles som glat "AI-slop".
