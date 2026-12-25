# 04 — 4:5 Composition, Physical Topology & Reality QA (Read in Gate 1 & 3)

Read this guide when generating and reviewing **Gate 1 stills** and **Gate 3 final renders / strips**, and pass these exact criteria to the `film-critic` subagent.

---

## 1. 4:5 Vertical Grammar (1080 × 1350)

4:5 is **not** a cropped 16:9 frame. Where widescreen arranges relationships side-by-side horizontally, vertical 4:5 tells stories along the **depth axis**:

- **3-plane depth stacking:** Arrange every shot explicitly as **Foreground** (protagonist/anchor) → **Midground** (window frame, desk, harbor quay, diagram frame) → **Background** (moving metro, skyline, ambient commuters).
- **Tighter headroom (~20%):** Keep ~20% less empty space above the head than in classic 16:9 TV; place the protagonist's **eye line in the upper third** (y ≈ 0.28–0.36).
- **Architectural framing:** Use vertical lines (window mullions, columns, doorways, pilings) to reinforce the upright canvas and guide gaze toward the active subject.
- **Camera moves for 4:5:** Prefer calm **push-ins**, **pull-backs**, and vertical **tilts** over wide lateral pans or handheld shake.

---

## 2. Physical Topology & Grounding Audit (Before Any Video Credits)

Diffusion models texture surfaces convincingly without maintaining an internal physics model. Audit every Gate 1 plate strictly for **reality**, not aesthetics:

- **A-to-B path continuity:** Trace every bike lane, sidewalk, rail track, stair, bridge, and doorway from edge to edge. Reject and regenerate any plate where a path terminates blindly into a railing, wall, pillar, or water.
- **Obstacle-free trajectories:** Ensure moving background actors (cyclists, trains, pedestrians) have a clear lane to enter, travel, and exit without clipping poles/railings, teleporting, or jumping scale.
- **Horizon line = camera eye level:** Chroma-keyed protagonist cutouts and background figures on the same ground plane must share the exact same horizon line, perspective scale, and **light direction**.
- **Clean grounding:** Use soft contact shadows for visible feet or intentional waist/chest crops at the bottom frame edge — **never** awkward floating thigh crops.

---

## 3. Visual Tangent Checklist (Walt Stanchfield & Chris Schweizer)

Tangents flatten 3D depth instantly and scream amateur AI composite. Eliminate all four before Gate 1 approval:

1. **Antlers:** Vertical poles, lampposts, masts, spires, or trees appearing to sprout out of the protagonist's head.
2. **Shoulder-kissing / peeking background actors:** Pedestrians or cyclists grazing behind the protagonist's shoulder or ear silhouette (either create clean negative space around the silhouette or establish a decisive, high-contrast overlap).
3. **Bump-up / fused edges:** Hands, coffee cups, shoulders, or callout boxes barely touching the frame border or another object's contour.
4. **Joint crops:** Framing cuts slicing right through knees, elbows, ankles, or wrists — shift crop cleanly mid-thigh, mid-forearm, or full figure.

---

## 4. Cognitive Load & Mute-First Caption Budget (360 px Mobile)

Richard Mayer's *Cognitive Theory of Multimedia Learning (CTML)* warns against **split-attention** (forcing eyes to jump between dense captions and complex moving diagrams simultaneously) and redundant copy. Short, well-paced captions help both muted mobile viewers and L2 (non-native English) LinkedIn audiences — *if* reading speed stays calm.

### Hard Mobile Caption Limits
- **Max line length:** **42 characters per line** (prefer shorter ~25–35 chars when pairing with diagram labels).
- **Max lines:** **2 lines** simultaneous.
- **Reading speed ceiling:** **<= 15–17 CPS** (chars/sec; ~2 words/sec for one-handed mobile scroll; Netflix English ceiling is 17–20 CPS, mobile mute-first best practice is 15–17 CPS).
- **Minimum on-screen duration:** **>= 20 frames** (0.83 s @ 24 fps).
- **Pre-transition clearance:** Fade completely to `opacity: 0` at least **6–8 frames (250–330 ms) BEFORE transition start**; incoming captions wait **8–12 frames (330–500 ms)** after landing.

### Net Visual "Look Time" Check
Always compute remaining visual absorption time per scene:

`net_look_s = scene_dur_s - (caption_chars / 15.0) - pre_transition_buffer_s - post_landing_buffer_s`

Target **>= 2.0–3.0 s** of net look time per scene so viewers both read the line and absorb the visual storytelling, acting, and ambient motion.

---

## 5. Gate 3 Strip Pack (Required Before Final `film-critic` Audit)

Export and inspect via `film-critic` (`read_file` only):

1. **Transition strips** for **every** scene boundary: 3–5 frames spanning **pre-clear (`t_trans_start - 300 ms`)**, **start**, **mid (50%)**, **end**, and **post-landing (`+350 ms`)**. Verify `opacity: 0` overlays through the entire blend, motivated visible zoom target, smooth exponential framing, and Gestalt shape match.
2. **Motion strips** from the rendered MP4 (not raw stills) sampling protagonist cel acting, secondary reactions, and ambient life trajectories.
3. **360 px mobile-width mute strip** verifying silhouette clarity, zero tangent collisions, caption legibility, and one-sentence ABT comprehension without sound.
