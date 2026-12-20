"""Gap Detector (mask-IoU + silhouette displacement) and Scoped Non-Destructive Stabilizers (Idle Lock & Stand-Foot Lock).

Uses numpy automatically when available for ~10x faster correlation, with a clean pure-Pillow fallback.
"""

import os
from PIL import Image

from engine.exporter import render_composited_frame

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    np = None
    HAS_NUMPY = False


def _alpha_grid(rgba: Image.Image, w: int = 110, h: int = 155):
    small = rgba.getchannel("A").resize((w, h), Image.Resampling.BILINEAR)
    if HAS_NUMPY:
        return (np.asarray(small, dtype=np.uint8) > 96).astype(np.float32)
    data = list(getattr(small, "get_flattened_data", small.getdata)())
    return [1.0 if v > 96 else 0.0 for v in data]


def _luma_band(rgba: Image.Image, y0_frac: float, y1_frac: float, scale_w: int = 140):
    """Extract a masked luminance strip for template alignment (transparent pixels zeroed)."""
    cw, ch = rgba.size
    scale_h = max(16, int(round(ch * (scale_w / cw))))
    sm = rgba.resize((scale_w, scale_h), Image.Resampling.BILINEAR)
    y0 = max(0, min(scale_h - 4, int(scale_h * y0_frac)))
    y1 = max(y0 + 4, min(scale_h, int(scale_h * y1_frac)))
    crop = sm.crop((0, y0, scale_w, y1))
    if HAS_NUMPY:
        arr = np.asarray(crop, dtype=np.float32)
        alpha = arr[:, :, 3] / 255.0
        luma = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]) * alpha
        return luma, alpha, cw / scale_w
    pix = crop.load()
    bw, bh = crop.size
    luma = []
    alpha = []
    for y in range(bh):
        row_l = []
        row_a = []
        for x in range(bw):
            r, g, b, a = pix[x, y]
            af = a / 255.0
            row_a.append(af)
            row_l.append((0.299 * r + 0.587 * g + 0.114 * b) * af)
        luma.append(row_l)
        alpha.append(row_a)
    return luma, alpha, cw / scale_w


def compute_gap_scores(action_dir: str, action: dict) -> list[dict]:
    """Compute motion jump scores (0..100) between consecutive enabled frames.

    Returns one entry per transition (i -> i+1) so the filmstrip can highlight the
    2-3 biggest gaps where hand-drawn Nano Banana 3 inbetweens help the most.
    """
    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))
    frames = action.get("frames", [])

    enabled = [(idx, f) for idx, f in enumerate(frames) if f.get("enabled", True)]
    if len(enabled) < 2:
        return []

    grids = []
    centroids = []
    gw, gh = 110, 155
    for idx, f in enabled:
        fpath = os.path.join(action_dir, "frames", f["file"])
        if not os.path.exists(fpath):
            grids.append(None)
            centroids.append((gw / 2, gh / 2))
            continue
        cel = render_composited_frame(fpath, f, cw, ch, gy)
        g = _alpha_grid(cel, gw, gh)
        grids.append(g)
        if HAS_NUMPY:
            ys, xs = np.nonzero(g > 0.5)
            if len(xs) > 0:
                centroids.append((float(xs.mean()), float(ys.mean())))
            else:
                centroids.append((gw / 2, gh / 2))
        else:
            sx = sy = cnt = 0.0
            for y in range(gh):
                row = y * gw
                for x in range(gw):
                    if g[row + x] > 0.5:
                        sx += x
                        sy += y
                        cnt += 1
            centroids.append((sx / cnt, sy / cnt) if cnt > 0 else (gw / 2, gh / 2))

    gaps = []
    for k in range(len(enabled) - 1):
        idx_a, fa = enabled[k]
        idx_b, fb = enabled[k + 1]
        ga, gb = grids[k], grids[k + 1]
        if ga is None or gb is None:
            continue

        if HAS_NUMPY:
            inter = float(np.minimum(ga, gb).sum())
            union = float(np.maximum(ga, gb).sum())
        else:
            inter = sum(1.0 for a, b in zip(ga, gb) if a > 0.5 and b > 0.5)
            union = sum(1.0 for a, b in zip(ga, gb) if a > 0.5 or b > 0.5)

        iou = inter / max(1.0, union)
        cx_a, cy_a = centroids[k]
        cx_b, cy_b = centroids[k + 1]
        shift_norm = (((cx_a - cx_b) ** 2 + (cy_a - cy_b) ** 2) ** 0.5) / gh
        score = int(round(min(100.0, max(0.0, (1.0 - iou) * 115.0 + shift_norm * 40.0))))

        gaps.append({
            "fromIdx": idx_a,
            "toIdx": idx_b,
            "fromId": fa["id"],
            "toId": fb["id"],
            "score": score,
            "iou": round(iou, 3),
            "level": "low",
            "recommendedInbetweens": 0,
        })

    # Highlight top 2-3 most prominent motion gaps
    ranked = sorted(gaps, key=lambda x: -x["score"])
    top_ids = {(g["fromId"], g["toId"]) for g in ranked[:3] if g["score"] >= 26}
    for g in gaps:
        if (g["fromId"], g["toId"]) in top_ids or g["score"] >= 45:
            g["level"] = "high"
            g["recommendedInbetweens"] = 2 if g["score"] < 62 else 4
        elif g["score"] >= 24:
            g["level"] = "medium"
            g["recommendedInbetweens"] = 1
    return gaps


def _find_best_shift(ref_luma, ref_alpha, cur_luma, cur_alpha, max_dx: int, max_dy: int) -> tuple[float, float]:
    """Find shift (dx, dy) that best aligns cur onto ref using masked SAD."""
    best_dx = 0
    best_dy = 0
    best_err = float("inf")

    if HAS_NUMPY:
        h, w = ref_luma.shape
        for dy in range(-max_dy, max_dy + 1):
            y0_r = max(0, dy)
            y1_r = min(h, h + dy)
            y0_c = max(0, -dy)
            y1_c = min(h, h - dy)
            if y1_r - y0_r < 4:
                continue
            for dx in range(-max_dx, max_dx + 1):
                x0_r = max(0, dx)
                x1_r = min(w, w + dx)
                x0_c = max(0, -dx)
                x1_c = min(w, w - dx)
                if x1_r - x0_r < 8:
                    continue
                ra = ref_alpha[y0_r:y1_r, x0_r:x1_r]
                ca = cur_alpha[y0_c:y1_c, x0_c:x1_c]
                rl = ref_luma[y0_r:y1_r, x0_r:x1_r]
                cl = cur_luma[y0_c:y1_c, x0_c:x1_c]
                # Combine alpha-silhouette diff + luminance diff (heavily weighted toward foreground)
                weight = np.maximum(ra, ca)
                denom = float(weight.sum()) + 1e-5
                err = float((np.abs(rl - cl) * weight + np.abs(ra - ca) * 140.0).sum()) / denom
                if err < best_err:
                    best_err = err
                    best_dx = dx
                    best_dy = dy
        return float(best_dx), float(best_dy)

    # Pure-Python fallback
    bh = len(ref_luma)
    bw = len(ref_luma[0]) if bh else 0
    for dy in range(-max_dy, max_dy + 1):
        for dx in range(-max_dx, max_dx + 1):
            err = 0.0
            denom = 1e-5
            for y in range(max(0, dy), min(bh, bh + dy)):
                cy = y - dy
                for x in range(max(0, dx), min(bw, bw + dx)):
                    cx = x - dx
                    ra = ref_alpha[y][x]
                    ca = cur_alpha[cy][cx]
                    wgt = ra if ra > ca else ca
                    if wgt > 0.05:
                        denom += wgt
                        err += abs(ref_luma[y][x] - cur_luma[cy][cx]) * wgt + abs(ra - ca) * 140.0
            score = err / denom
            if score < best_err:
                best_err = score
                best_dx = dx
                best_dy = dy
    return float(best_dx), float(best_dy)


def stabilize_idle_range(
    action_dir: str,
    action: dict,
    start_idx: int,
    end_idx: int,
    anchor_idx: int | None = None,
) -> list[dict]:
    """Non-destructively stabilize frames [start_idx..end_idx] to anchor_idx using ONLY head+upper-torso band.

    Explicitly excludes lower coat hems, trailing scarves, and held props so long coats
    never pull the alignment off-center. Only updates offsetX/offsetY on frames in range.
    """
    frames = action.get("frames", [])
    n = len(frames)
    if n < 2:
        return []
    s = max(0, min(n - 1, int(start_idx)))
    e = max(s, min(n - 1, int(end_idx)))
    anc = s if anchor_idx is None else max(0, min(n - 1, int(anchor_idx)))

    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))

    # Render anchor with its current transforms
    anc_f = frames[anc]
    anc_im = render_composited_frame(os.path.join(action_dir, "frames", anc_f["file"]), anc_f, cw, ch, gy)
    # Upper head + shoulders band (0.08..0.42 of canvas height) — immune to coat/scarf/props!
    ref_l, ref_a, px_per_unit = _luma_band(anc_im, 0.08, 0.42, scale_w=132)

    changes = []
    for idx in range(s, e + 1):
        if idx == anc:
            continue
        f = frames[idx]
        # Compute against unshifted raw frame (respecting scale/rotation) so repeated runs are idempotent!
        base_meta = {**f, "offsetX": 0, "offsetY": 0}
        cur_im = render_composited_frame(os.path.join(action_dir, "frames", f["file"]), base_meta, cw, ch, gy)
        cur_l, cur_a, _ = _luma_band(cur_im, 0.08, 0.42, scale_w=132)
        dx_s, dy_s = _find_best_shift(ref_l, ref_a, cur_l, cur_a, max_dx=6, max_dy=5)
        ox = int(round(max(-24, min(24, dx_s * px_per_unit))))
        oy = int(round(max(-18, min(18, dy_s * px_per_unit))))
        f["offsetX"] = ox
        f["offsetY"] = oy
        changes.append({"idx": idx, "id": f["id"], "offsetX": ox, "offsetY": oy})
    return changes


def lock_stand_foot(action_dir: str, action: dict, frame_idx: int, ref_idx: int | None = None) -> dict:
    """Non-destructively lock ONLY the selected frame's standing foot X-position against ref_idx (default: previous frame).

    Inspects exclusively the bottom boot contact band (last ~8% above ground_y) so upper coat/scarf motion
    never disturbs the foot pin.
    """
    frames = action.get("frames", [])
    n = len(frames)
    if n < 2 or not (0 <= frame_idx < n):
        return {"offsetX": 0}
    r_idx = (frame_idx - 1) if ref_idx is None else int(ref_idx)
    if not (0 <= r_idx < n) or r_idx == frame_idx:
        return {"offsetX": frames[frame_idx].get("offsetX", 0)}

    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))

    rf = frames[r_idx]
    cf = frames[frame_idx]
    ref_im = render_composited_frame(os.path.join(action_dir, "frames", rf["file"]), rf, cw, ch, gy)
    cur_im = render_composited_frame(os.path.join(action_dir, "frames", cf["file"]), {**cf, "offsetX": 0}, cw, ch, gy)

    # Boot contact band right above ground_y
    y1_frac = min(0.99, (gy + 6) / ch)
    y0_frac = max(0.80, (gy - 48) / ch)
    ref_l, ref_a, px_per_unit = _luma_band(ref_im, y0_frac, y1_frac, scale_w=160)
    cur_l, cur_a, _ = _luma_band(cur_im, y0_frac, y1_frac, scale_w=160)
    dx_s, _ = _find_best_shift(ref_l, ref_a, cur_l, cur_a, max_dx=10, max_dy=0)
    ox = int(round(max(-32, min(32, dx_s * px_per_unit))))
    cf["offsetX"] = ox
    return {"idx": frame_idx, "refIdx": r_idx, "id": cf["id"], "offsetX": ox}


def apply_timing_preset(action: dict, preset: str) -> list[int]:
    """Apply a classic Disney timing preset directly to an action's frame durations (ms)."""
    frames = action.get("frames", [])
    n = len(frames)
    if n == 0:
        return []
    if preset == "24fps":
        for f in frames:
            f["durationMs"] = 42
    elif preset == "12fps":
        for f in frames:
            f["durationMs"] = 83
    elif preset == "ease_in_out":
        # Classic Disney Ease-in / Ease-out bell curve:
        # Longer holds at start/end & hold-flagged frames, crisp brisk 75-95ms in peak mid-action!
        for i, f in enumerate(frames):
            t = i / max(1, n - 1)
            # Distance from midpoint (0 at center, 1 at ends)
            edge = abs(2.0 * t - 1.0) ** 1.7
            if f.get("isHold"):
                f["durationMs"] = int(round(420 + 480 * edge))
            else:
                f["durationMs"] = int(round(76 + 135 * edge))
    return [int(f["durationMs"]) for f in frames]
