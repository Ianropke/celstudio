"""CAPS-inspired alpha matting & connected-component strip slicer for hand-drawn 2D cel animation.

Handles both:
1. Native transparent RGBA PNGs (e.g., direct transparent assets from Nano Banana 3)
2. Hand-drawn cel strips on pure white / light uniform backgrounds (outer floodfill,
   enclosed neutral-white pocket removal that protects eye sclera and warm lantern cores,
   and 2px anti-aliased fringe decontamination so dark backgrounds have zero white halos).
"""

from collections import deque
from PIL import Image


def has_real_transparency(img: Image.Image) -> bool:
    """Detect whether an image already has a clean transparent background."""
    if img.mode not in ("RGBA", "LA"):
        return False
    rgba = img.convert("RGBA")
    w, h = rgba.size
    pix = rgba.load()
    border_transparent = 0
    border_total = 0
    step_x = max(1, w // 40)
    step_y = max(1, h // 40)
    for x in range(0, w, step_x):
        for y in (0, h - 1):
            border_total += 1
            if pix[x, y][3] < 20:
                border_transparent += 1
    for y in range(0, h, step_y):
        for x in (0, w - 1):
            border_total += 1
            if pix[x, y][3] < 20:
                border_transparent += 1
    return border_total > 0 and (border_transparent / border_total) > 0.65


def extract_clean_rgba(img: Image.Image, prop_mode: bool = False) -> Image.Image:
    """Convert a single character or prop image into a crisp, halo-free RGBA cel.

    When prop_mode=True (e.g., ships with rigging/railings), enclosed pure-white pockets
    anywhere in the image (>= 5 px) are cleared to transparent while preserving warm
    cream sails and glowing cabin windows.
    """
    if has_real_transparency(img):
        return img.convert("RGBA")

    rgb = img.convert("RGB")
    w, h = rgb.size
    pix = rgb.load()

    def is_outer_bg(r: int, g: int, b: int) -> bool:
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if r > 235 and g > 235 and b > 235 and (max(r, g, b) - min(r, g, b)) < 18:
            return True
        # Faint warm glow bled onto white outside the ink outline
        if lum > 224 and r > 236 and g > 224 and b > 188:
            return True
        return False

    bg = bytearray(w * h)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            idx = y * w + x
            if not bg[idx] and is_outer_bg(*pix[x, y]):
                bg[idx] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            idx = y * w + x
            if not bg[idx] and is_outer_bg(*pix[x, y]):
                bg[idx] = 1
                q.append((x, y))

    while q:
        cx, cy = q.popleft()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if not bg[nidx] and is_outer_bg(*pix[nx, ny]):
                    bg[nidx] = 1
                    q.append((nx, ny))

    # Enclosed background pockets (between legs/arms, or ship rigging/railings in prop_mode)
    def is_pure_white_hole(r: int, g: int, b: int) -> bool:
        if prop_mode:
            return r > 236 and g > 236 and b > 236 and (max(r, g, b) - min(r, g, b)) < 14
        return r > 243 and g > 243 and b > 243 and (max(r, g, b) - min(r, g, b)) < 8

    visited_hole = bytearray(w * h)
    for y in range(h):
        for x in range(w):
            idx = y * w + x
            if not bg[idx] and not visited_hole[idx]:
                r, g, b = pix[x, y]
                if is_pure_white_hole(r, g, b):
                    hq = deque([(x, y)])
                    visited_hole[idx] = 1
                    pts = []
                    ysum = 0
                    borders_warm = 0
                    while hq:
                        cx, cy = hq.popleft()
                        pts.append((cx, cy))
                        ysum += cy
                        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                            nx, ny = cx + dx, cy + dy
                            if 0 <= nx < w and 0 <= ny < h:
                                nidx = ny * w + nx
                                if not bg[nidx] and not visited_hole[nidx]:
                                    nr, ng, nb = pix[nx, ny]
                                    if is_pure_white_hole(nr, ng, nb):
                                        visited_hole[nidx] = 1
                                        hq.append((nx, ny))
                                    else:
                                        if nr > 205 and ng > 170 and (nr - nb) > 30:
                                            borders_warm += 1
                    avg_y = ysum / len(pts)
                    if prop_mode:
                        if len(pts) >= 5 and borders_warm < max(4, len(pts) * 0.25):
                            for px, py in pts:
                                bg[py * w + px] = 1
                    else:
                        if borders_warm == 0 and ((avg_y > 0.22 * h and len(pts) >= 24) or len(pts) > 250):
                            for px, py in pts:
                                bg[py * w + px] = 1

    # 1..3 px distance map from background for CAPS edge decontamination
    dist_bg = [99] * (w * h)
    dq = deque()
    for y in range(h):
        row = y * w
        for x in range(w):
            idx = row + x
            if bg[idx]:
                dist_bg[idx] = 0
                dq.append((x, y))
    while dq:
        cx, cy = dq.popleft()
        d = dist_bg[cy * w + cx]
        if d >= 3:
            continue
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if dist_bg[nidx] > d + 1:
                    dist_bg[nidx] = d + 1
                    dq.append((nx, ny))

    rgba = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rpix = rgba.load()
    for y in range(h):
        row = y * w
        for x in range(w):
            idx = row + x
            if bg[idx]:
                rpix[x, y] = (0, 0, 0, 0)
            else:
                r, g, b = pix[x, y]
                d = dist_bg[idx]
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                sat = max(r, g, b) - min(r, g, b)
                if d <= 2 and lum > 125 and sat < 60:
                    a = max(0.0, min(1.0, (242.0 - lum) / (242.0 - 45.0)))
                    if a < 0.08:
                        rpix[x, y] = (0, 0, 0, 0)
                    else:
                        cr = int(max(0, min(255, (r - 255.0 * (1.0 - a)) / a)))
                        cg = int(max(0, min(255, (g - 255.0 * (1.0 - a)) / a)))
                        cb = int(max(0, min(255, (b - 255.0 * (1.0 - a)) / a)))
                        rpix[x, y] = (cr, cg, cb, int(round(a * 255)))
                else:
                    rpix[x, y] = (r, g, b, 255)
    return rgba


def _find_components(strong: bytearray, w: int, h: int):
    comp_id = [-1] * (w * h)
    comps = []
    cid = 0
    for y in range(h):
        for x in range(w):
            idx = y * w + x
            if strong[idx] and comp_id[idx] == -1:
                q = deque([(x, y)])
                comp_id[idx] = cid
                pts = []
                minx = maxx = x
                miny = maxy = y
                while q:
                    cx, cy = q.popleft()
                    pts.append((cx, cy))
                    if cx < minx:
                        minx = cx
                    if cx > maxx:
                        maxx = cx
                    if cy < miny:
                        miny = cy
                    if cy > maxy:
                        maxy = cy
                    for dy in (-1, 0, 1):
                        ny = cy + dy
                        if 0 <= ny < h:
                            nrow = ny * w
                            for dx in (-1, 0, 1):
                                nx = cx + dx
                                if 0 <= nx < w:
                                    nidx = nrow + nx
                                    if strong[nidx] and comp_id[nidx] == -1:
                                        comp_id[nidx] = cid
                                        q.append((nx, ny))
                comps.append((cid, len(pts), minx, miny, maxx, maxy, pts))
                cid += 1
    return comps


def slice_strip(
    img: Image.Image,
    expected_count: int = 0,
    ink_thresh: int = 216,
    vcuts=(),
) -> list[Image.Image]:
    """Slice a horizontal animation strip (1..N figures) into individual clean RGBA frames.

    If expected_count == 1, returns the single cleaned RGBA frame directly.
    If expected_count == 0 (auto), detects all main figures (>= 2% of image area) left-to-right.
    If two figures barely kiss in a strip, automatically finds the narrowest vertical seam
    to sever them cleanly without clipping scarves or props.
    """
    if expected_count == 1:
        return [extract_clean_rgba(img)]

    is_trans = has_real_transparency(img)
    rgba_src = img.convert("RGBA")
    w, h = rgba_src.size
    pix = rgba_src.load()

    strong = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            r, g, b, a = pix[x, y]
            if is_trans:
                if a > 40:
                    strong[row + x] = 1
            else:
                if r < ink_thresh or g < ink_thresh or b < ink_thresh:
                    strong[row + x] = 1

    for vx, vy0, vy1 in vcuts:
        for y in range(max(0, vy0), min(h, vy1)):
            for dx in (-1, 0, 1):
                if 0 <= vx + dx < w:
                    strong[y * w + vx + dx] = 0

    comps = _find_components(strong, w, h)
    min_body_px = max(3500, int(w * h * 0.012))
    bodies = [c for c in comps if c[1] >= min_body_px]

    # Auto-split wide merged bodies if expected_count > len(bodies)
    while expected_count > 1 and len(bodies) < expected_count:
        # Pick widest component and find vertical minimum-density column near its middle
        bodies.sort(key=lambda c: -(c[4] - c[2]))
        widest = bodies[0]
        minx, maxx = widest[2], widest[4]
        if maxx - minx < 120:
            break
        mid_l = minx + int((maxx - minx) * 0.35)
        mid_r = minx + int((maxx - minx) * 0.65)
        best_x = (mid_l + mid_r) // 2
        best_col = 10**9
        for x in range(mid_l, mid_r + 1):
            col_cnt = sum(1 for y in range(h) if strong[y * w + x])
            if col_cnt < best_col:
                best_col = col_cnt
                best_x = x
        for y in range(h):
            for dx in (-1, 0, 1):
                if 0 <= best_x + dx < w:
                    strong[y * w + best_x + dx] = 0
        comps = _find_components(strong, w, h)
        bodies = [c for c in comps if c[1] >= min_body_px]

    if not bodies:
        return [extract_clean_rgba(img)]

    if expected_count > 0 and len(bodies) > expected_count:
        bodies.sort(key=lambda c: -c[1])
        bodies = bodies[:expected_count]

    # Sort reading order: top-to-bottom rows (if multi-row grid), then left-to-right
    avg_h = sum(c[5] - c[3] for c in bodies) / len(bodies)
    bodies.sort(key=lambda c: (int(((c[3] + c[5]) / 2) // max(1, avg_h * 0.6)), (c[2] + c[4]) / 2))

    body_ids = {c[0] for c in bodies}
    centers = [((c[2] + c[4]) / 2, (c[3] + c[5]) / 2) for c in bodies]

    owner = [-1] * (w * h)
    q = deque()
    for i, c in enumerate(bodies):
        for cx, cy in c[6]:
            idx = cy * w + cx
            owner[idx] = i
            q.append((cx, cy, i, 0))

    # Attach tiny nearby fragments (floating button/shoe detail) to nearest body
    for c in comps:
        if c[0] not in body_ids and c[1] > 8:
            mx = (c[2] + c[4]) / 2
            my = (c[3] + c[5]) / 2
            best_i = min(range(len(bodies)), key=lambda i: (mx - centers[i][0]) ** 2 + (my - centers[i][1]) ** 2)
            if abs(mx - centers[best_i][0]) < max(180, w / max(2, len(bodies)) * 0.6):
                for cx, cy in c[6]:
                    idx = cy * w + cx
                    owner[idx] = best_i
                    q.append((cx, cy, best_i, 0))

    # 6px BFS expansion to capture anti-aliased edges belonging to each figure
    while q:
        cx, cy, fig_i, dist = q.popleft()
        if dist >= 6:
            continue
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if owner[nidx] == -1:
                    r, g, b, a = pix[nx, ny]
                    if (is_trans and a > 5) or (not is_trans and (r < 252 or g < 252 or b < 252)):
                        owner[nidx] = fig_i
                        q.append((nx, ny, fig_i, dist + 1))

    results = []
    for i in range(len(bodies)):
        minx, miny, maxx, maxy = w, h, 0, 0
        for y in range(h):
            row = y * w
            for x in range(w):
                if owner[row + x] == i:
                    if x < minx:
                        minx = x
                    if x > maxx:
                        maxx = x
                    if y < miny:
                        miny = y
                    if y > maxy:
                        maxy = y
        if maxx < minx or maxy < miny:
            continue
        pad = 16
        cw = (maxx - minx + 1) + 2 * pad
        ch = (maxy - miny + 1) + 2 * pad
        if is_trans:
            out = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            opix = out.load()
            for y in range(miny, maxy + 1):
                row = y * w
                for x in range(minx, maxx + 1):
                    if owner[row + x] == i:
                        opix[x - minx + pad, y - miny + pad] = pix[x, y]
            results.append(out)
        else:
            out = Image.new("RGB", (cw, ch), (255, 255, 255))
            opix = out.load()
            for y in range(miny, maxy + 1):
                row = y * w
                for x in range(minx, maxx + 1):
                    if owner[row + x] == i:
                        r, g, b, _ = pix[x, y]
                        opix[x - minx + pad, y - miny + pad] = (r, g, b)
            results.append(extract_clean_rgba(out))
    return results
