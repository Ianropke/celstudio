# 01 — Narrative ABT, Metaphor & Color Script (Read in Gate 0)

Read this guide **before generating any image or clip** to lock the film's narrative spine, domain precision, human anchor, and `storyboard.json` world-state.

---

## 1. ABT vs. AAA and DHY (Randy Olson)

An editorial film fails into a "slideshow" whenever it lists facts flatly instead of advancing tension and consequence:

- **Avoid AAA (*And, And, And*):** *"Here is Ørestad, AND here is Kongens Nytorv, AND underneath are five nodes, AND here are three layers."* Zero causal momentum — the brain reads it as a slide deck.
- **Avoid DHY (*Despite, However, Yet*):** Too many competing side-conflicts dilute focus and confuse a 45-second muted viewer.
- **Require ABT (*And, But, Therefore*):**
  - **AND (Agreement & human anchor):** Establish a recognizable world, the protagonist, and what already works.
  - **BUT (Contradiction & stakes):** Introduce the single core tension that threatens the status quo.
  - **THEREFORE (Consequence & payoff):** Show the controlled method and calm end-state the audience feels at the close.

Every scene must register a concrete **state change** (e.g., reflection -> systemic dependency -> collaborative architecture -> controlled action -> calm resolution).

---

## 2. Walter Murch's Rule of Six (Prioritization Heuristic)

When choosing where and how to cut, prioritize strictly in Walter Murch's *In the Blink of an Eye* order (a normative editorial craft hierarchy, not lab-measured weights):

1. **Emotion (51%)** — Does the cut honor what the viewer should feel?
2. **Story (23%)** — Does it advance the narrative arc?
3. **Rhythm (10%)** — Does it land on a natural visual/breath beat?
4. **Eye-Trace (7%)** — Does it meet the viewer's gaze where it already rests?
5. **2D Plane (5%)** — Screen-space axis and graphic alignment.
6. **3D Space (4%)** — Physical continuity of room geometry.

Never sacrifice Emotion, Story, or Rhythm to preserve a minor 2D/3D technical proxy metric (Anti-Goodhart).

---

## 3. Andrew Stanton's Four Storytelling Rules

1. **Early promise in the first 2–3 seconds ("Make me care"):** Signal emotionally, intellectually, or aesthetically that the story is going somewhere worth watching.
2. **Build with the ending in mind:** Architect every beat as setup for the closing payoff image.
3. **"2+2" theory (never spoon-feed `4`):** Leave one small inferential link for the viewer. E.g., show a quiet dawn harbor without forcing a literal metro train into the frame so the viewer concludes on their own that invisible operations kept running.
4. **Change is the oxygen of story:** Every shot shifts internal state or external tension; no filler "pretty" beats.

---

## 4. Human Anchoring (B2B / LinkedIn Context)

- *Caveat on benchmarks:* Socialinsider (March 2026, 1.3M posts on company pages) reported average views per video falling **-36% YoY** in 2025 as generic supply surged — differentiation beats volume (personal executive profiles typically see stronger organic distribution than company pages).
- In LinkedIn Creative Labs' platform-reported analysis of 13,000+ paid B2B video ads, only **7%** carried authentic human emotion, yet human experience (**+18%** vs. abstract concepts), a real visible person (**+14%**), and authentic emotion (**+78%**) strongly outperformed sterile graphics.
- **Directing rule:** Open on a recognizable human protagonist in a real moment — never cold-open on an abstract diagram or logo.

---

## 5. Context Layer vs. Domain Layer (One Metaphor per Scene)

Inspired by *Kurzgesagt* / *Vox Explainers*: reuse **one** consistent visual metaphor per concept so viewers remember the idea via the image — and never let copy and metaphor drift apart.

- **Separate Context from Domain:**
  - *Context layer:* The visible world citizens experience (e.g., running metro trains, dawn harbor).
  - *Domain layer:* What is actually changing (e.g., Light Rail IT, separation, controlled cutover, Plan B).
- **3-second domain lock:** Name the real domain unambiguously on screen within the first 2–3 seconds (e.g., *"2027: Three shifts in IT. Zero disruption."*) so IT work is never mistaken for physical civil construction.
- Lock canonical terminology inside `world_state_registry.domain_terms_locked`.

---

## 6. Color Script & Bruce Block's Contrast vs. Affinity

Control all seven visual components (*Space, Line, Shape, Tone, Color, Movement, Rhythm*) along a deliberate arc between **Contrast** (tension/energy) and **Affinity** (cohesion/calm). Plan a film-wide **Color Script** in Gate 0, e.g.:

`S1 cool blue hour (reflection) -> S2–S4 deep technical night blue + crisp accents (complexity & control) -> S5 focused tension -> S6 warm golden 05:00 dawn (calm payoff)`

---

## 7. Gate 0 `storyboard.json` Schema Template

Do not generate a single image until the user approves this structure:

```json
{
  "narrative_abt": {
    "and": "CIO looks out over a running Copenhagen preparing for 2027 IT shifts.",
    "but": "All operations depend on interconnected IT that must be built, separated, and handed over with zero downtime.",
    "therefore": "A controlled cutover with Plan B ready lets the city wake at 05:00 without noticing anything."
  },
  "world_state_registry": {
    "protagonist": "Ian in dark winter coat, consistent eye level and light direction",
    "domain_terms_locked": ["IT", "Light Rail IT", "Controlled cutover", "Plan B"],
    "shape_grammar": {
      "it_module": "rounded rect (rx=12), #0B1A2B fill, 2px semantic accent stroke",
      "data_flow": "soft orthogonal connector with slow telemetry pulses",
      "human_team": "circular/organic icons (strictly distinct from rectangular IT modules)"
    },
    "color_script": "S1 cool blue hour -> S2-S4 deep technical night blue -> S5 focused control -> S6 warm golden 05:00 dawn"
  },
  "scenes": [
    {
      "id": "s01",
      "duration_s": 7.0,
      "abt_role": "AND — human anchor & 2027 promise",
      "acting_beat": "Eyes rest on train -> thought-shift blink (4f/2f/3f) -> hand lowers in soft arc -> gaze returns to train",
      "motion_layers": {
        "primary": "Ian 24 fps cel acting (foreground)",
        "secondary": "3 IT-shift badges stagger in (120 ms) and finish fading out >=300 ms before transition start",
        "ambient": "Driverless metro glides L->R across window (timed visible during zoom start)"
      },
      "eye_trace_exit": { "subject": "metro_train_in_window", "norm_xy": [0.62, 0.44] },
      "transition_out": {
        "type": "motivated_window_zoom",
        "duration_frames": 30,
        "scale_curve": "exponential",
        "zoom_anchor_xy": [0.62, 0.44],
        "overlay_clear_before_transition_start_ms": 300
      },
      "vqqa_reality_checks": [
        "Is the train visibly inside the window anchor (0.62, 0.44) when the transition starts?",
        "Are ALL captions and badges at opacity 0 at least 6–8 frames before transition start?"
      ]
    }
  ]
}
```
