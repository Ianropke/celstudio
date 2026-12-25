# 03 — Cel Acting, Living Worlds & *Ma* (Read in Gate 2)

Read this guide **after Gate 1.5 Animatic approval** when generating character cel sequences (`import_chroma_action`) and living 24 fps environment plates. Remember Ed Hooks' core distinction: never ship *"moving illustrations"* — direct *"the illusion of life."*

---

## 1. Eight Core Disney Principles Translated to Editorial Cel Animation

Johnston & Thomas' principles (*The Illusion of Life*) govern perceived weight, intent, and clarity even in restrained Nordic editorial illustration:

| Principle | What the Viewer Reads | Common AI/Slideshow Failure | CelStudio / Flow Requirement |
|---|---|---|---|
| **Staging & Silhouette** | Intent readable in 1 glance at 360 px | Busy background / text crossing figure | Pass **Silhouette Test**: main pose reads as pure black silhouette |
| **Anticipation** | Physical weight & prep before action | 1-frame 2-state jump (zero setup) | **6–12 frames** preparation (grip tightens, shoulder drops) before primary action |
| **Follow-Through & Overlapping** | Connected parts settle at different times | Whole body freezes dead on 1 frame | Coat, wrist, shoulders, and steam settle **4–8 frames** after main stop |
| **Arcs** | Organic, human movement | Straight-line robotic hand/prop slide | Prompt explicit curved arm/head arcs and Bezier curves |
| **Slow In / Slow Out** | Inertia and natural deceleration | Linear interpolation ("cheap/mechanical") | Ease-out on entry, ease-in on exit, ease-in-out on state shifts |
| **Timing & Spacing** | Timing = rhythm; Spacing = weight | Uniform mechanical tempo all film | Contrast calm thinking holds against crisp, heavy mechanical beats (e.g., relay click) |
| **Secondary Action** | Nuance without stealing focus | Zero supporting motion OR chaotic clutter | Coffee steam, subtle shoulder shift, dim telemetry pulses — subordinate to Primary |
| **Solid Drawing** | Stable 3D mass & anatomy | Uniform PNG "breathing-scale" bobbing | **Total ban** on uniform scaling of static cutouts to fake life |

---

## 2. Zero "Breathing-Scale" — Use Moving Holds Instead

Uniformly scaling a flat PNG cutout up and down breaks *Solid Drawing*: the brain sees a cardboard cutout moving toward and away from the lens, not a human breathing.

- **Replace static holds with Moving Holds:** Keep a crisp primary silhouette while adding minimal, anatomically anchored life — a motivated blink, gentle shoulder/weight shift, eye dart, subtle coat hem drift, or rising coffee steam.
- **Note on legacy `breathing` key:** Never enable CelStudio's uniform `breathing` scaling transform on character layers.

---

## 3. Frame-Rate Modulation (`16–24 fps` Cels vs. On Twos)

- **Hero character acting & camera motion (`16–24 unique cels/s`):** Required for micro-expressions, hand/arm arcs, lever pulls, coffee sips, and any shot with camera zoom/pan. Generate locked-camera greenscreen (`#00FF00`) video in Flow → extract transparent PNG cels via `import_chroma_action` (`groundY = canvasH // 2`, `totalGreenSpillPx = 0`).
- **On twos (`12 unique cels/s`):** Allowed only as a deliberate stylistic choice for simple locked-camera head turns or graphic punches — **never** during camera zooms or pans (causes visible judder).
- **Single static cutout + code tween:** Permitted **only** for diagram cards/icons, never as protagonist acting.
- **Full-Body Weight & Monotonic Lock-Trim (Flow Greenscreen Cels):**
  - Never prompt single-limb movement alone ("raises cup", "pulls lever"), which produces mannequin-stiff torsos. Explicitly specify full-body mechanics: torso lean/rotation (`~15–20°`), knee bend, counterbalance free arm or hand-in-pocket, coat hem sway, matching scene rim-light direction, or a `0–2.4 s` walk-in stride paired with grounded CelStudio keyframe translation + slight perspective scale-up (keeping bottom crop flush `>= H`).
  - **One-way mechanical throws (switches, levers, latches):** Flow video models often rebound back toward the starting pose in the second half of a 6 s clip. Inspect a dense `2–4 f` lock-window strip via `read_file`, trim `action.json` to `f_001..f_lock` (`loop: false`) at the monotonic peak frame, and compute `speed = t_lock_native_ms / target_lock_ms` so the mechanical stop lands dead-on the audio click with zero rebound.
  - **Grounded foreground props:** When a character cel includes a ground-bolted prop (e.g., switch pedestal), lock the background layer scale at `1.00` (avoiding background push-in slide relative to the pedestal) and verify the prop's exact pixel footprint stays inside the walkway/floor margin (`y_bot >= H` for trouser flushness).

---

## 4. Acting Mechanics: Eyes Lead Everything

From Ed Hooks (*Acting for Animators*): *"Thinking leads to conclusions; emotion leads to action — and audiences empathize only with emotion."*

- **Eye-Lead Rule:** Every thought and gesture starts in the eyes (*"always lead with the eyes or the head"*). Gaze moves **before** the hand lowers to a tablet or lifts a cup.
- **Blink for a Reason (ILM Lead Animator Shawn Kelly):** Never blink on a robotic 2-second metronome. Blink strictly at:
  1. A **thought shift / realization** (contemplation -> decision),
  2. Mid-way through a **head turn**, or
  3. An **emotional shift**.
- **Natural Blink & Eye-Dart Timing (24 fps):**
  - **Blink:** **3–5 frames** closing, **1–2 frames** closed, **2–4 frames** opening (slower for reflection/calm, faster for tension).
  - **Eye dart:** **3–4 frames** saccade revealing an active thinking mind.

---

## 5. The 3-Layer Motion Hierarchy (Studio Ghibli / Multiplane)

Never leave real-world backdrops as frozen "wallpaper." Separate every environment scene into three disciplined layers:

1. **Primary Motion (MAX 1 per shot):** The protagonist's acting beat or the decisive mechanical/graphic shift (e.g., pulling the cutover lever). Competing primary actions split attention and cause AI video generators to break one of them.
2. **Secondary Motion:** Direct physical/systemic reactions — coffee steam, telemetry pulses along connectors, indicator light turning green with a slight recoil on lever lock.
3. **Ambient Life (low contrast, calm tempo):** A living world running independently — metro train gliding outside the window, cyclists pedaling continuously along an unobstructed bike lane, distant pedestrians walking, soft water shimmer, drifting clouds, distant traffic glow.

Use locked-camera Flow video plates (`type: "video"`, 9:16 vertical-padded and cropped to 4:5 when needed) for ambient life so foreground cels and vector overlays stay crisp and razor-locked.
- **Seamless 9:16 Vertical Padding & FFmpeg 8 Strips:** Pad `4:5` stills to `9:16` by stretching the top 1 px row upward and bottom 1 px row downward (preventing black letterbox bleed into Omni 1.2 Flash), and use `-fps_mode vfr` (not removed `-vsync vfr`) with `select=` strip extraction.

---

## 6. Intentional Stillness — Hayao Miyazaki's *Ma* (間)

Living motion is **not** constant busyness. As Miyazaki explained to Roger Ebert: *"If you just have nonstop action with no breathing space at all, it's just busyness."*

- **Post-reveal *Ma*:** Hold **0.5–1.0 s (12–24 frames)** of calm, breathing stillness (ambient shimmer + moving hold) after a decisive reveal or mechanical beat (e.g., after a relay click / cutover lock).
- **Closing poster-frame *Ma*:** Hold **1.0–2.0 s** of calm, quiet ambient life at the film's end (rising steam, water glint, warm dawn light) so the final impression lands instead of clipping off mid-blink.
