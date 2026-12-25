# 02 — Continuity, Visual Bridges & Exponential Transitions (Read in Gate 0 & 1.5)

Read this guide in **Gate 0** (planning bridges and `zoom_anchor_xy`) and **Gate 1.5** (building and auditing the 0-credit 24 fps Animatic).

---

## 1. The Mute-First Continuity Paradox

- **Edit blindness depends on audio:** Tim J. Smith's *Attentional Theory of Cinematic Continuity (AToCC)* showed viewers miss ~25% of viewpoint cuts (33.3% when synced with motion onset at the same screen location) — *but* Smith & Martin-Portugues Santacreu (2017) demonstrated that **removing audio sharply reduces edit blindness**.
- **Mobile reality:** Industry studies (e.g., Verizon Media/Publicis and LinkedIn autoplay guides) estimate **~85–92%** of mobile/LinkedIn feed views start muted (no peer-reviewed LinkedIn-specific 2026 lab study exists, so treat the exact percentage as directional).
- **Directing rule:** Visual continuity must carry **100%** of coherence **on mute**. Sound J/L-cuts reinforce the cut afterward; they never rescue a broken visual cut.
- **Crosshair Framing / Eye-Trace (George Miller):** Place Scene N+1's focal point (`eye_trace_entry`) at or near where the viewer's gaze already rests at the end of Scene N (`eye_trace_exit`) so the eye avoids spending 3–4 frames reorienting.

---

## 2. The Four Explicit Visual Bridges

Never stitch clips blindly. Assign one explicit bridge to every cut in `storyboard.json`:

1. **`motivated_zoom` (+ Eyeline Match):** Zoom strictly toward the object the protagonist looks at or the subject Scene N+1 depicts. **Mandatory check:** the target object must be **physically visible** at the zoom-start timestamp — never let a train leave frame at 6.5 s before zooming at 7.15 s onto an unrelated tablet.
2. **`match_on_action` (Direction & Energy Continuity):** Preserve movement vector across the cut (e.g., a downward cutaway dive below a station delivers downward energy straight into the underground IT layer).
3. **`graphic_match` (+ Gestalt Similarity):** Bridge distinct locations or abstraction levels by matching silhouette, position, or shape family (e.g., rounded rectangular IT modules in S2 expand directly into rounded rectangular IT nodes in S3).
4. **`thematic_dissolve` (+ Color Script):** Use only for intentional shifts in time, state, or emotional temperature (e.g., focused night control dissolving into warm golden 05:00 dawn).
  - **Translucent Bloom Cap:** Never dip a time-passage dissolve (`dawn-dissolve`) to a 100% opaque solid color fill at midpoint (reads as a blank/dropped flash frame on muted mobile). Cap warm bloom overlays at **`<= 0.32–0.35`** peak opacity (`sin(u * pi) * 0.32`) so outgoing and incoming frames stay continuously visible across `MID 50%`.

---

## 3. Gestalt Shape Language Dictionary

Lock one geometric family per concept inside `world_state_registry.shape_grammar`:

- **Squares / Rounded Rectangles (`rx=12`):** Structure, stability, reliability, IT infrastructure, platforms.
- **Circles / Organic Forms:** Humans, teams, empathy, community, natural motion.
- **Triangles / Sharp Diagonals:** Energy, speed, directional pressure, risk/tension.

**Rule:** Never morph an IT module from a rectangle (S2) into a circle (S3) across a cutaway unless dramatizing an explicit conceptual transformation. Keep stroke weight, fill tone, and semantic accent colors identical.

---

## 4. Transition Duration Budget (24 fps)

Do **not** confuse small UI micro-interactions (150–300 ms) with full-frame cinematic scene transitions, which relocate the entire visual field.

| Transition Role | Frames @ 24 fps | Duration | Notes |
|---|---:|---:|---|
| Hard / smash cut (deliberate) | `0 f` | `0 ms` | Crisp punch or rhythm contrast |
| Narrative zoom / dissolve | `24–36 f` | `1,000–1,500 ms` | Default editorial window (`window-zoom-cut`: 30f, `cutaway-zoom-dive`: 30f, `editorial-zoom-dissolve`: 26f, `dawn-dissolve`: 32f) |
| Major time-passage dissolve | `36–48 f` | `1,500–2,000 ms` | Use sparingly; >2 s risks feeling slideshow-heavy |
| Rushed half-blend | `12–21 f` | `500–900 ms` | **BANNED** for spatial travel (yields only 6–10f per side!) |

**Transition budget:** Use only **2–4** prominent motivated zoom/shape transitions in a 45-second film. Never use a dissolve to hide a clumsy cut inside the same scene.

---

## 5. Exponential Scale Formula (Why Linear Zoom Feels Broken)

Human vision perceives scale **logarithmically** (percent change per frame, not raw delta). Interpolating `1.0× -> 3.0×` linearly — even with smoothstep easing — peaks perceived speed too early (frame 8/24) and moves **1.86× faster** at frame 6 than at frame 18, causing a rushed launch and stalled landing.

Always use **exponential scale interpolation** (`engine.preview.exp_scale`):

```python
s(t) = s0 * (s1 / s0) ** ease(t)
```

With exponential scaling, perceived velocity peaks symmetrically at midpoint (frame 13/24; frame 6 vs. frame 18 ratio ≈ **0.89** instead of 1.86).

---

## 6. Overlay Hygiene — Mandatory Fade-Out BEFORE Transition Start

> **CRITICAL TIMING RULE:** All captions, badges, and callout labels must finish fading completely to **`opacity: 0` at least 6–8 frames (250–330 ms) BEFORE the transition itself starts** — NOT merely before the outgoing scene's end timestamp.

Because CelStudio renders transitions inside the incoming clip's `[0, trans_ms)` window (or when an outgoing script triggers zoom near the end of Scene N), fading out at `scene_dur - 180 ms` leaves text actively **ghosting, stretching, and colliding** during the first half of a 24–36 frame blend.

### Concrete Calculation Check (Mandatory in Gate 0 & 1.5)
- Let `t_trans_start` = exact timestamp (in ms) when the outgoing transition begins motion or blending.
- **Outgoing overlays (`captions`, `badges`, `labels`):**
  - `opacity == 0.0` at `t <= t_trans_start - 300 ms` (6–8 frames @ 24 fps = 250–333 ms safety clearance).
  - Example (zoom starts inside incoming clip at `7,000 ms`, or starts on an outgoing ramp at `5,750 ms`):
    - If ramp/transition starts at **`t_trans_start = 5,750 ms`** → outgoing text must be fully gone (`opacity: 0`) by **`5,450 ms`**.
    - If transition runs at clip boundary **`t_trans_start = 7,000 ms`** → outgoing text on Scene N must be fully gone (`opacity: 0`) by **`6,700 ms`**.
- **Incoming overlays on Scene N+1:**
  - Remain at `opacity: 0` through the entire transition `[0, trans_ms)`.
  - Begin fading in only at **`t >= trans_ms + 330..500 ms`** (8–12 frames after landing) so the eye settles on the new composition before reading.
- **Persistent Diegetic Zoom Anchors (Maps & Diagrams):** When clearing text/infographic cards 300 ms before a `zoom-dissolve` over a dark map or diagram, keep a **text-free diegetic vector marker** (glowing corridor hub, switch pin, or node silhouette) at `opacity: 1.0` on `zoom_anchor_xy` / `zoom_anchor_in_xy` so the camera never zooms into blank space while overlays stay 100% cleared.
- **Closing Poster Caption (`fadeOutMs: 0`):** On the final scene's closing headline held through the end of the film, set `fadeOutMs: 0` so default caption fade-out (`160 ms`) does not cause an abrupt opacity drop in the final 2–4 frames of the closing *Ma* hold.

---

## 7. Audio J-Cuts & L-Cuts (For Sound-On Viewers)

After mute-first visuals hold together completely, layer subtle **J-cuts** (incoming ambience leads visual cut by **12–36 frames / 0.5–1.5 s**, e.g., warm morning harbor ambience entering 18–24f before a dawn dissolve) and **L-cuts** (outgoing audio trails under incoming shot). Use `audioLeadInMs` / `audioTailMs` in `film.json` with `autoDuck: true` on music stems.
