"""CelStudio Generic Beat-Reactive Modulation Engine (zero genre hardcoding).

Maps musical events (beat, downbeat, kick, snare, accent, onset, drop) to composable
visual modulations per frame: scale_pop, rgb_shift, invert_flash, shake, material_swap,
material_toggle, pip_push, bg_color_cycle, speed_lines, and interlude_flash.
"""

from __future__ import annotations

import math
from typing import Any


def extract_shot_events_ms(
    beat_map: dict[str, Any] | None,
    shot_start_sec: float,
    shot_end_sec: float,
    handle_pre_ms: float = 0.0,
    handle_post_ms: float = 0.0,
) -> dict[str, list[float]]:
    """Project beat_map event timestamps into local scene milliseconds (including handles)."""
    if not isinstance(beat_map, dict):
        return {k: [] for k in ("beat", "downbeat", "kick", "snare", "accent", "onset", "drop")}

    lo_s = float(shot_start_sec) - (float(handle_pre_ms) / 1000.0) - 0.02
    hi_s = float(shot_end_sec) + (float(handle_post_ms) / 1000.0) + 0.02

    def _proj(raw_secs: list[Any] | None) -> list[float]:
        out: list[float] = []
        for x in raw_secs or []:
            v = float(x)
            if lo_s <= v <= hi_s:
                t_ms = (v - float(shot_start_sec)) * 1000.0 + float(handle_pre_ms)
                if t_ms >= -5.0:
                    out.append(round(max(0.0, t_ms), 2))
        return sorted(out)

    drops_sec = [
        float(sec.get("start_sec", 0.0))
        for sec in (beat_map.get("sections") or [])
        if str(sec.get("label") or "").lower() == "drop"
    ]

    beats = _proj(beat_map.get("beats_sec"))
    kicks = _proj(beat_map.get("kick_hits_sec")) or beats[::2]
    snares = _proj(beat_map.get("snare_hits_sec")) or beats[1::2]

    return {
        "beat": beats,
        "downbeat": _proj(beat_map.get("downbeats_sec")),
        "kick": kicks,
        "snare": snares,
        "accent": _proj(beat_map.get("accents_sec")),
        "onset": _proj(beat_map.get("onsets_sec")),
        "drop": _proj(drops_sec),
    }


def evaluate_beat_triggers(
    triggers: list[dict[str, Any]] | None,
    events_ms: dict[str, list[float]] | None,
    t_ms: float,
    *,
    fps: float = 30.0,
) -> dict[str, Any]:
    """Evaluate all generic beat-trigger bindings at frame time `t_ms`."""
    res: dict[str, Any] = {
        "scale_pop_add": 0.0,
        "rgb_shift_px": 0,
        "invert_amount": 0.0,
        "shake_dx": 0.0,
        "shake_dy": 0.0,
        "speed_lines": 0.0,
        "material_swaps": {},
        "pip_count": 0,
        "bg_color_step": 0,
        "interlude_flash": None,
        "digital_glitch": None,
        "mask_progress": None,
    }
    if not triggers or not events_ms:
        return res

    frame_ms = 1000.0 / max(1.0, float(fps or 30.0))
    t = float(t_ms)

    for trig in triggers:
        if not isinstance(trig, dict) or trig.get("enabled", True) is False:
            continue
        ev_name = str(trig.get("on") or "beat").strip().lower()
        fx_name = str(trig.get("fx") or "").strip().lower()
        evs = events_ms.get(ev_name) or []
        if not evs:
            continue

        every_n = max(1, int(trig.get("every_n", 1)))
        phase_off = int(trig.get("offset", 0))
        filtered = [e for idx, e in enumerate(evs) if (idx - phase_off) % every_n == 0]
        if not filtered:
            continue

        # Count how many events have occurred at or before t_ms
        fired_count = 0
        dt_last: float | None = None
        for e in filtered:
            if e <= t + 0.5:
                fired_count += 1
                dt_last = max(0.0, t - e)
            else:
                break

        if fx_name == "pip_push":
            res["pip_count"] = max(res["pip_count"], fired_count)
            continue

        if fx_name == "bg_color_cycle":
            res["bg_color_step"] = max(res["bg_color_step"], fired_count)
            continue

        if fx_name == "mask_toggle":
            closed_p = max(0.0, min(1.0, float(trig.get("closed_progress", 0.28))))
            open_p = max(0.0, min(1.0, float(trig.get("open_progress", 0.96))))
            is_open = (fired_count % 2) == 1
            morph_ms = float(trig.get("morph_ms", 120.0))
            if morph_ms > 1.0 and dt_last is not None and dt_last < morph_ms:
                u = max(0.0, min(1.0, dt_last / morph_ms))
                u_s = u * u * (3.0 - 2.0 * u)
                val = (closed_p + (open_p - closed_p) * u_s) if is_open else (open_p + (closed_p - open_p) * u_s)
            else:
                val = open_p if is_open else closed_p
            res["mask_progress"] = round(float(val), 4)
            continue

        if fx_name == "mask_pulse":
            base_p = max(0.0, min(1.0, float(trig.get("base_progress", 0.35))))
            peak_p = max(0.0, min(1.0, float(trig.get("peak_progress", 0.95))))
            decay_ms = max(40.0, float(trig.get("decay_ms", 220.0)))
            if dt_last is not None and dt_last < decay_ms:
                u = dt_last / decay_ms
                val = base_p + (peak_p - base_p) * ((1.0 - u) ** 1.8)
            else:
                val = base_p
            res["mask_progress"] = round(float(val), 4)
            continue

        if fx_name == "material_toggle":
            target = str(trig.get("target") or "fg").strip().lower()
            is_alt = (fired_count % 2) == 1
            morph_ms = float(trig.get("morph_ms", 0.0))
            if morph_ms > 1.0 and dt_last is not None and dt_last < morph_ms:
                u = max(0.0, min(1.0, dt_last / morph_ms))
                prog = u if is_alt else (1.0 - u)
            else:
                prog = 1.0 if is_alt else 0.0
            res["material_swaps"][target] = {
                "active": prog > 0.005,
                "progress": prog,
                "mode": str(trig.get("morph_mode", "snap" if morph_ms <= 1.0 else "blend")),
                "alt_materials": trig.get("alt_materials") or [{"op": "photo"}],
            }
            continue

        if dt_last is None:
            continue

        if fx_name == "scale_pop":
            decay_ms = max(40.0, float(trig.get("decay_ms", 170.0)))
            if dt_last < decay_ms:
                strength = float(trig.get("strength", 0.12))
                u = dt_last / decay_ms
                # Snappy overshoot impulse that decays cleanly to 0
                impulse = ((1.0 - u) ** 2.1) * (1.0 + 0.25 * math.sin(u * math.pi * 2.0))
                res["scale_pop_add"] = max(res["scale_pop_add"], strength * max(0.0, impulse))

        elif fx_name == "rgb_shift":
            decay_ms = max(40.0, float(trig.get("decay_ms", 130.0)))
            if dt_last < decay_ms:
                max_px = float(trig.get("strength", trig.get("offset_px", 14.0)))
                px = int(round(max_px * (1.0 - dt_last / decay_ms)))
                res["rgb_shift_px"] = max(res["rgb_shift_px"], px)

        elif fx_name == "invert_flash":
            frames = max(1, int(trig.get("frames", 1)))
            dur_ms = float(trig.get("duration_ms", frames * frame_ms * 1.05))
            if dt_last < dur_ms:
                strength = max(0.0, min(1.0, float(trig.get("strength", 1.0))))
                res["invert_amount"] = max(res["invert_amount"], strength)

        elif fx_name == "shake":
            dur_ms = max(40.0, float(trig.get("duration_ms", 180.0)))
            if dt_last < dur_ms:
                amp = float(trig.get("amp", trig.get("strength", 16.0))) * (1.0 - dt_last / dur_ms)
                res["shake_dx"] += math.sin(dt_last * 0.31) * amp
                res["shake_dy"] += math.cos(dt_last * 0.39) * amp * 0.78

        elif fx_name == "speed_lines":
            dur_ms = max(50.0, float(trig.get("duration_ms", 200.0)))
            if dt_last < dur_ms:
                st = float(trig.get("strength", 0.45)) * (1.0 - dt_last / dur_ms)
                res["speed_lines"] = max(res["speed_lines"], st)

        elif fx_name == "material_swap":
            hold_ms = max(frame_ms, float(trig.get("hold_ms", 200.0)))
            morph_ms = max(0.0, float(trig.get("morph_ms", 45.0)))
            if dt_last < hold_ms + morph_ms:
                target = str(trig.get("target") or "fg").strip().lower()
                if dt_last <= hold_ms:
                    prog = 1.0
                else:
                    prog = max(0.0, 1.0 - (dt_last - hold_ms) / max(1.0, morph_ms))
                res["material_swaps"][target] = {
                    "active": prog > 0.005,
                    "progress": prog,
                    "mode": str(trig.get("morph_mode", "blend")),
                    "alt_materials": trig.get("alt_materials") or [{"op": "photo"}],
                }

        elif fx_name == "digital_glitch":
            dur_ms = max(frame_ms, float(trig.get("duration_ms", 140.0)))
            if dt_last < dur_ms:
                u = 1.0 - (dt_last / dur_ms)
                st = max(0.1, min(1.0, float(trig.get("strength", 0.85)) * (0.45 + 0.55 * u)))
                res["digital_glitch"] = {
                    "strength": round(st, 3),
                    "slices": int(trig.get("slices", 14)),
                    "max_shift_px": int(trig.get("max_shift_px", 52)),
                    "block_size": int(trig.get("block_size", 28)),
                    "corrupt_blocks": int(trig.get("corrupt_blocks", 10)),
                    "rgb_tear_px": int(trig.get("rgb_tear_px", 18)),
                    "seed": int(trig.get("seed", 2001)),
                }

        elif fx_name == "interlude_flash":
            frames = max(1, int(trig.get("frames", 3)))
            dur_ms = float(trig.get("duration_ms", frames * frame_ms * 1.05))
            if dt_last < dur_ms:
                texts = trig.get("texts")
                if isinstance(texts, list) and texts:
                    txt = str(texts[(fired_count - 1) % len(texts)])
                else:
                    txt = str(trig.get("text") or "HIT")
                res["interlude_flash"] = {
                    "text": txt,
                    "subtext": str(trig.get("subtext") or ""),
                    "style": str(trig.get("style") or "brutalist"),
                    "bg_color": trig.get("bg_color", "#101012"),
                    "text_color": trig.get("text_color", "#F4F0E6"),
                    "accent_color": trig.get("accent_color", "#E61E3C"),
                }

    return res
