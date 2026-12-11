"""Disney Peg-Bar Registration: locks foot baseline and horizontal center while preserving true squash & stretch."""

from PIL import Image


def measure_character(rgba: Image.Image) -> dict:
    """Measure tight silhouette metrics + optional warm light/prop anchor."""
    w, h = rgba.size
    pix = rgba.load()
    minx, miny, maxx, maxy = w, h, 0, 0
    for y in range(h):
        for x in range(w):
            if pix[x, y][3] > 128:
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    if maxx < minx or maxy < miny:
        return {
            "bbox": (0, 0, w - 1, h - 1),
            "height": h,
            "width": w,
            "head_cx": w / 2,
            "torso_cx": w / 2,
            "foot_y": h - 1,
            "glow_anchor": None,
        }

    fig_h = maxy - miny + 1
    fig_w = maxx - minx + 1
    hx_sum = hx_cnt = tx_sum = tx_cnt = 0
    for y in range(miny, min(h, miny + int(fig_h * 0.16))):
        for x in range(minx, maxx + 1):
            if pix[x, y][3] > 128:
                hx_sum += x
                hx_cnt += 1
    for y in range(miny + int(fig_h * 0.25), min(h, miny + int(fig_h * 0.55))):
        for x in range(minx, maxx + 1):
            if pix[x, y][3] > 128:
                tx_sum += x
                tx_cnt += 1

    # Detect bright warm prop glow (e.g., lantern/candle/magic orb) for optional dynamic lighting & arc tracking
    lx_sum = ly_sum = l_cnt = 0
    for y in range(miny + int(fig_h * 0.25), min(h, miny + int(fig_h * 0.80))):
        for x in range(minx, maxx + 1):
            r, g, b, a = pix[x, y]
            if a > 200 and r > 235 and g > 215 and b < 175:
                lx_sum += x
                ly_sum += y
                l_cnt += 1

    glow_anchor = None
    if l_cnt > 12:
        glow_anchor = {"x": lx_sum / l_cnt, "y": ly_sum / l_cnt}

    return {
        "bbox": (minx, miny, maxx, maxy),
        "height": fig_h,
        "width": fig_w,
        "head_cx": hx_sum / max(1, hx_cnt),
        "torso_cx": tx_sum / max(1, tx_cnt),
        "foot_y": maxy,
        "glow_anchor": glow_anchor,
    }


def register_frame(
    rgba: Image.Image,
    canvas_w: int = 440,
    canvas_h: int = 620,
    ground_y: int = 592,
    target_stand_h: float = 532.0,
    ref_height: float | None = None,
    depth_scale: float = 1.0,
) -> tuple[Image.Image, dict]:
    """Place a cleaned RGBA frame onto a standardized cel canvas locked to peg-bar ground_y.

    Passing a shared strip `ref_height` preserves genuine Disney squash & stretch
    instead of flattening every pose to identical height.
    """
    m = measure_character(rgba)
    base_h = ref_height if (ref_height and ref_height > 20) else m["height"]
    scale = (target_stand_h / max(1.0, base_h)) * depth_scale
    # Guard against extreme overflow
    max_scale_w = (canvas_w - 20) / max(1.0, m["width"])
    max_scale_h = (ground_y - 16) / max(1.0, m["height"])
    scale = min(scale, max_scale_w, max_scale_h)

    nw = max(1, int(round(rgba.width * scale)))
    nh = max(1, int(round(rgba.height * scale)))
    scaled = rgba.resize((nw, nh), Image.Resampling.LANCZOS)

    anchor_x = (0.65 * m["head_cx"] + 0.35 * m["torso_cx"]) * scale
    anchor_y = m["foot_y"] * scale
    px = int(round(canvas_w * 0.50 - anchor_x))
    py = int(round(ground_y - anchor_y))

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    canvas.alpha_composite(scaled, (px, py))

    glow = None
    if m["glow_anchor"]:
        glow = {
            "x": round(px + m["glow_anchor"]["x"] * scale, 1),
            "y": round(py + m["glow_anchor"]["y"] * scale, 1),
        }

    return canvas, {
        "scaleApplied": round(scale, 4),
        "measuredHeight": m["height"],
        "glowAnchor": glow,
    }
