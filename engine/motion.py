"""CelStudio v8 motion engine: easing curves, curved arcs, line boil, breathing, foot-lock & motion blur."""

import math
import re
import numpy as np
from PIL import Image


_CUBIC_RE = re.compile(
    r"cubic-bezier\(\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*\)"
)


def _solve_cubic_bezier(u: float, x1: float, y1: float, x2: float, y2: float) -> float:
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    cx = 3.0 * x1
    bx = 3.0 * (x2 - x1) - cx
    ax = 1.0 - cx - bx
    cy = 3.0 * y1
    by = 3.0 * (y2 - y1) - cy
    ay = 1.0 - cy - by

    s = u
    for _ in range(6):
        x_s = ((ax * s + bx) * s + cx) * s - u
        dx = (3.0 * ax * s + 2.0 * bx) * s + cx
        if abs(x_s) < 1e-5:
            break
        if abs(dx) < 1e-6:
            break
        s = max(0.0, min(1.0, s - x_s / dx))
    return ((ay * s + by) * s + cy) * s


def eval_ease(t: float, kind: str | None) -> float:
    """Evaluate easing curve at normalized t in [0, 1]."""
    t = max(0.0, min(1.0, float(t)))
    if not kind or kind == "linear":
        return t
    k = str(kind).strip()
    if k == "easeIn":
        return t * t
    if k == "easeOut":
        return 1.0 - (1.0 - t) * (1.0 - t)
    if k == "easeInOut":
        return 2.0 * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 2) / 2.0
    if k in ("backOut", "overshoot"):
        c1 = 1.70158
        c3 = c1 + 1.0
        return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)
    if k == "backIn":
        c1 = 1.70158
        c3 = c1 + 1.0
        return c3 * (t ** 3) - c1 * (t ** 2)
    if k == "backInOut":
        c1 = 1.70158
        c2 = c1 * 1.525
        if t < 0.5:
            return (((2.0 * t) ** 2) * ((c2 + 1.0) * 2.0 * t - c2)) / 2.0
        return ((((2.0 * t - 2.0) ** 2) * ((c2 + 1.0) * (t * 2.0 - 2.0) + c2)) + 2.0) / 2.0
    if k == "elasticOut":
        if t <= 0.0 or t >= 1.0:
            return t
        c4 = (2.0 * math.pi) / 3.0
        return (2.0 ** (-10.0 * t)) * math.sin((t * 10.0 - 0.75) * c4) + 1.0
    if k == "bounceOut":
        n1, d1 = 7.5625, 2.75
        if t < 1.0 / d1:
            return n1 * t * t
        if t < 2.0 / d1:
            t2 = t - 1.5 / d1
            return n1 * t2 * t2 + 0.75
        if t < 2.5 / d1:
            t2 = t - 2.25 / d1
            return n1 * t2 * t2 + 0.9375
        t2 = t - 2.625 / d1
        return n1 * t2 * t2 + 0.984375
    m = _CUBIC_RE.match(k)
    if m:
        x1, y1, x2, y2 = (float(m.group(i)) for i in range(1, 5))
        return _solve_cubic_bezier(t, x1, y1, x2, y2)
    return t


def eval_keyframes_v8(kfs: list | None, t: float, defaults: dict) -> dict:
    """Evaluate v8 keyframes with overshoot/bezier easing + parabolic vertical (arc) & horizontal (arcX) arcs."""
    if not kfs:
        return dict(defaults)
    s = sorted(kfs, key=lambda k: k["t"])
    if t <= s[0]["t"]:
        return {**defaults, **s[0]}
    if t >= s[-1]["t"]:
        return {**defaults, **s[-1]}
    for a, b in zip(s, s[1:]):
        if a["t"] <= t <= b["t"]:
            raw = (t - a["t"]) / max(1.0, float(b["t"] - a["t"]))
            ease_kind = b.get("ease") or a.get("ease") or "easeInOut"
            u = eval_ease(raw, ease_kind)
            out = {**defaults, "ease": ease_kind, "arc": b.get("arc", 0), "arcX": b.get("arcX", 0)}
            for key in ("x", "y", "scale", "scaleX", "scaleY", "rot", "zoom", "focalX", "focalY", "opacity"):
                if key in a or key in b:
                    va = float(a.get(key, defaults.get(key, 1.0 if "scale" in key or key in ("zoom", "opacity") else 0.0)))
                    vb = float(b.get(key, defaults.get(key, 1.0 if "scale" in key or key in ("zoom", "opacity") else 0.0)))
                    out[key] = va + (vb - va) * u
            arc = float(b.get("arc") or 0.0)
            if arc:
                out["y"] = out.get("y", defaults.get("y", 0.0)) + 4.0 * raw * (1.0 - raw) * arc
            arc_x = float(b.get("arcX") or 0.0)
            if arc_x:
                out["x"] = out.get("x", defaults.get("x", 0.0)) + 4.0 * raw * (1.0 - raw) * arc_x
            return out
    return dict(defaults)


def apply_line_boil(
    sprite: Image.Image,
    t_ms: float,
    amp: float = 1.6,
    fps: float = 8.0,
    seed: int = 0,
) -> Image.Image:
    """Apply subtle stepped hand-drawn line boil displacement to keep static cel layers alive."""
    amp = float(amp or 0.0)
    if amp <= 0.05:
        return sprite
    w, h = sprite.size
    if w < 8 or h < 8:
        return sprite

    step = int(math.floor((float(t_ms) / 1000.0) * max(1.0, float(fps or 8.0))))
    phase = (step * 1.91 + seed * 3.17) % (2.0 * math.pi * 100.0)

    arr = np.asarray(sprite.convert("RGBA"))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = amp * np.sin(yy * 0.065 + phase) * np.cos(xx * 0.052 - phase * 0.7)
    dy = amp * np.cos(yy * 0.058 - phase * 0.8) * np.sin(xx * 0.069 + phase * 1.1)

    sx = np.clip(np.rint(xx + dx).astype(np.int32), 0, w - 1)
    sy = np.clip(np.rint(yy + dy).astype(np.int32), 0, h - 1)
    warped = arr[sy, sx]
    return Image.fromarray(warped, mode="RGBA")


def compute_breathing(t_ms: float, cfg: dict | bool | None) -> tuple[float, float]:
    """Return (scaleX_mult, scaleY_mult) organic breathing squash & stretch."""
    if not cfg:
        return 1.0, 1.0
    if isinstance(cfg, bool):
        amp, freq_hz, phase_ms = 0.022, 0.36, 0.0
    else:
        amp = float(cfg.get("amp", 0.022))
        freq_hz = float(cfg.get("freqHz", cfg.get("freq", 0.36)))
        phase_ms = float(cfg.get("phaseMs", 0.0))
    if amp <= 0.0:
        return 1.0, 1.0
    ph = ((float(t_ms) + phase_ms) / 1000.0) * freq_hz * 2.0 * math.pi
    s = math.sin(ph)
    return 1.0 - s * amp * 0.55, 1.0 + s * amp


def compute_foot_locked_ms(layer: dict, t_ms: float, sc: dict, cycle_dur_ms: float) -> float | None:
    """Lock action cycle phase directly to horizontal travel distance to prevent moonwalking."""
    fl = layer.get("footLock")
    if not isinstance(fl, dict) or not fl.get("enabled", True):
        return None
    stride_px = float(fl.get("stridePx") or 0.0)
    if stride_px <= 0.0 or cycle_dur_ms <= 0.0:
        return None
    W, H = sc.get("width", 1080), sc.get("height", 1920)
    defaults = {"x": W / 2, "y": H / 2, "scale": 1.0, "rot": 0.0}
    kfs = layer.get("keyframes")
    if not kfs or len(kfs) < 2:
        return None

    t_end = max(0.0, float(t_ms))
    in_off = float(layer.get("inMs") or 0.0)
    if t_end <= in_off:
        return 0.0
    n_steps = max(10, min(80, int((t_end - in_off) / 45.0) + 1))
    dist = 0.0
    prev_x = float(eval_keyframes_v8(kfs, in_off, defaults)["x"])
    for i in range(1, n_steps + 1):
        ti = in_off + (t_end - in_off) * (i / n_steps)
        cur_x = float(eval_keyframes_v8(kfs, ti, defaults)["x"])
        dist += abs(cur_x - prev_x)
        prev_x = cur_x
    if fl.get("phaseOffsetPx"):
        dist += float(fl["phaseOffsetPx"])
    return (dist / stride_px) * cycle_dur_ms


def compute_layer_velocity(layer: dict, t_ms: float, sc: dict, dt_ms: float = 33.3) -> tuple[float, float]:
    """Estimate screen-space layer velocity (px per 33ms frame)."""
    kfs = layer.get("keyframes")
    if not kfs or len(kfs) < 2:
        return 0.0, 0.0
    W, H = sc.get("width", 1080), sc.get("height", 1920)
    defaults = {"x": W / 2, "y": H / 2, "scale": 1.0, "rot": 0.0}
    p1 = eval_keyframes_v8(kfs, t_ms, defaults)
    p0 = eval_keyframes_v8(kfs, max(0.0, t_ms - dt_ms), defaults)
    return float(p1["x"]) - float(p0["x"]), float(p1["y"]) - float(p0["y"])


def apply_directional_motion_blur(
    sprite: Image.Image,
    vx: float,
    vy: float,
    strength: float = 0.55,
    min_speed: float = 4.0,
) -> Image.Image:
    """Apply directional smear / motion blur along (vx, vy) on fast motion or RIFE-skip jumps."""
    spd = math.hypot(vx, vy)
    strength = float(strength or 0.0)
    if spd < min_speed or strength <= 0.01:
        return sprite
    arr = np.asarray(sprite.convert("RGBA"), dtype=np.float32)
    h, w, _ = arr.shape
    # Work in premultiplied alpha so RGB stored in transparent (alpha=0) pixels (e.g. chroma green) never bleeds!
    a_norm = arr[:, :, 3:4] / 255.0
    pm = np.concatenate([arr[:, :, :3] * a_norm, arr[:, :, 3:4]], axis=2)

    taps = 6
    max_shift = min(42.0, spd * strength)
    ux, uy = -vx / spd, -vy / spd

    acc = np.zeros_like(pm)
    total_w = 0.0
    for i in range(taps):
        frac = i / max(1, taps - 1)
        weight = 1.0 - 0.65 * frac
        dx = int(round(ux * max_shift * frac))
        dy = int(round(uy * max_shift * frac))
        if dx == 0 and dy == 0:
            shifted = pm
        else:
            shifted = np.zeros_like(pm)
            x0_dst = max(0, dx)
            x1_dst = min(w, w + dx)
            y0_dst = max(0, dy)
            y1_dst = min(h, h + dy)
            x0_src = max(0, -dx)
            x1_src = x0_src + (x1_dst - x0_dst)
            y0_src = max(0, -dy)
            y1_src = y0_src + (y1_dst - y0_dst)
            if x1_dst > x0_dst and y1_dst > y0_dst:
                shifted[y0_dst:y1_dst, x0_dst:x1_dst] = pm[y0_src:y1_src, x0_src:x1_src]
        acc += shifted * weight
        total_w += weight

    pm_out = acc / max(1e-5, total_w)
    out_a = np.clip(pm_out[:, :, 3:4], 0.0, 255.0)
    safe_a = np.maximum(out_a / 255.0, 1e-4)
    out_rgb = np.where(out_a > 1.0, pm_out[:, :, :3] / safe_a, 0.0)
    out = np.clip(np.concatenate([out_rgb, out_a], axis=2), 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode="RGBA")
