---
trigger: model_decision
description: >-
  Non-negotiable cinematic, animation, continuity, and physical-plausibility
  invariants for all animated editorial films (CelStudio, CutStudio, Google Flow,
  LinkedIn 4:5, Reels). Activate whenever planning or storyboarding a film,
  actively producing/animating/editing a film, OR reviewing/auditing an already
  produced MP4, animatic, draft, or still-plate pack.
---

# Film Directing Invariants (Never Override for Technical Proxies)

These 7 invariants govern every animated film, editorial short, and Reel. Technical QA never substitutes for cinematic craft, visual continuity, or physical plausibility.

## 1. Film Over Technical Metrics (Anti-Goodhart Rule)

- Passing technical QA (`0 errors`, `0 greenSpillPx`, `0.0 px` overlay registration, `0 credits`, BT.709 compliance) **never** proves a film works.
- Never disable depth parallax, camera motion, ambient life, or character acting solely to protect a technical proxy metric or save credits without explicit user approval.
- Treat technical checks as a floor (hygiene), never as the optimization target.

## 2. One Cohesive Film — Never Assembled Clips

- Every scene change must declare:
  - An explicit visual bridge: `motivated_zoom`, `match_on_action`, `graphic_match`, or `thematic_dissolve`.
  - A gaze/eye-trace handoff: `eye_trace_exit` -> `eye_trace_entry`.
  - An intentional zoom target that is **visible at the exact moment the zoom starts** and belongs to the incoming scene's primary subject (never zoom toward an unrelated foreground prop or empty middle).
- Visual continuity must carry 100% of coherence **muted** (audio cannot mask broken cuts on mobile autoplay).

## 3. Transition Physics & Overlay Hygiene (24 fps)

- Narrative zoom and dissolve transitions at 24 fps must run **24–36 frames (1.0–1.5 s)** — up to **48 frames (2.0 s)** for major time-passage dissolves — unless an intentional **0-frame** hard/smash cut is chosen. Never use rushed 12–21 frame half-blends for spatial travel.
- All zoom transitions must use **exponential scale interpolation**:
  `s(t) = s0 * (s1 / s0) ** ease(t)`
  Never use linear scale interpolation (which front-loads perceived velocity and stalls at landing).
- **Mandatory pre-transition overlay fade-out:** All captions, badges, and callout labels must finish fading completely to `opacity: 0` at least **6–8 frames (250–330 ms) BEFORE the transition itself starts** — NOT merely before the outgoing scene's end timestamp — so zero overlays linger into the first half of a 24–36 frame blend. Incoming overlays fade in only **8–12 frames (330–500 ms)** after the transition lands.

## 4. Strict Shape & Metaphor Continuity (Gestalt Similarity)

- A recurring conceptual entity (e.g., IT infrastructure modules, human teams, data flows) must keep the **same geometric shape family**, stroke weight, and semantic color code across all scenes.
- Never morph squares/rounded rectangles into circles across a cutaway unless depicting an explicit, intentional conceptual transformation.
- Keep context layers (the visible physical world) clearly separated from domain layers (the system/idea actually changing), and name the domain unambiguously on screen within the first 3 seconds.

## 5. Real Cel Acting & Living Worlds (Zero "Breathing-Scale")

- **Total ban on "breathing-scale" hacks:** Never simulate life by uniformly scaling a static PNG cutout up and down.
- Hero character beats require genuine **16–24 fps keyed cel sequences** (`import_chroma_action`) exhibiting anticipation, arcs, follow-through, motivated blinks at thought shifts (**3–5f down, 1–2f closed, 2–4f up**), eye-lead (eyes move before head/hand), and calm moving holds.
- Every environment scene must implement a **3-layer motion hierarchy**:
  1. **Primary** (max 1 hero action per shot),
  2. **Secondary** (supporting props, steam, telemetry, indicator reaction),
  3. **Ambient Life** (low-contrast living background: trains, cyclists, pedestrians, water shimmer, clouds).
- Build intentional stillness (*Ma*): **0.5–1.0 s** hold (12–24f) after key reveals and **1–2 s** calm poster-frame hold at the end.

## 6. Physical Topology & Tangent Ban (Before Video Credits)

Before spending any video generation credits, every still plate must pass physical reality checks:

- **A-to-B path continuity:** All bike lanes, sidewalks, rail tracks, stairs, and bridges must connect continuously from entry to exit with zero dead ends into railings, walls, or water.
- **Horizon, lighting & grounding:** Consistent horizon line / camera eye level, shared light direction, and clean contact grounding (no floating thigh crops or joint-edge cuts).
- **Zero visual tangents:** No poles, masts, or spires growing out of heads ("antlers"), no background figures kissing the protagonist's shoulder silhouette, and no elements grazing frame edges or other silhouettes.

## 7. Mandatory Gate 1.5 Animatic & Independent Critique

- **Never generate paid Flow video clips** before user approval of a **0-credit 24 fps Animatic (Leica Reel)** rendered on Gate 1 stills with real captions, temp audio, and real exponential transitions.
- Always delegate visual inspection at **Gate 1**, **Gate 1.5**, and **Gate 3** to the independent `film-critic` subagent (`read_file` only) rather than self-approving your own prompts or renders.
- **Reviewing an existing/finished film or MP4:** Use the `film-review` skill to extract transition strips (pre-clear / start / mid / end / post-landing), motion strips, and a 360 px mobile strip, and delegate the verdict strictly to `film-critic` (never self-approve).
