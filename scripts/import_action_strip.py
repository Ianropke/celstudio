"""Slice a 4-frame horizontal sprite strip on #FFFFFF into clean RGBA CelStudio character action frames."""

from collections import deque
import json
import os
from PIL import Image
from engine.caps_alpha import slice_strip


def clean_cutout_preserve_whites(im: Image.Image, min_hole_area: int = 1200) -> Image.Image:
    """Outer floodfill + large enclosed-hole removal only, preserving teeth, eyes, and white shirts."""
    rgb = im.convert("RGB")
    w, h = rgb.size
    pix = rgb.load()

    def is_bg(r: int, g: int, b: int) -> bool:
        return r > 235 and g > 235 and b > 235 and (max(r, g, b) - min(r, g, b)) < 18

    bg = bytearray(w * h)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            if not bg[y * w + x] and is_bg(*pix[x, y]):
                bg[y * w + x] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            if not bg[y * w + x] and is_bg(*pix[x, y]):
                bg[y * w + x] = 1
                q.append((x, y))

    while q:
        cx, cy = q.popleft()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not bg[idx] and is_bg(*pix[nx, ny]):
                    bg[idx] = 1
                    q.append((nx, ny))

    if min_hole_area:
        vis = bytearray(w * h)
        for y in range(h):
            for x in range(w):
                idx = y * w + x
                if not bg[idx] and not vis[idx]:
                    r, g, b = pix[x, y]
                    if r > 243 and g > 243 and b > 243 and (max(r, g, b) - min(r, g, b)) < 10:
                        hq = deque([(x, y)])
                        vis[idx] = 1
                        pts = []
                        while hq:
                            cx, cy = hq.popleft()
                            pts.append((cx, cy))
                            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                                nx, ny = cx + dx, cy + dy
                                if 0 <= nx < w and 0 <= ny < h:
                                    nidx = ny * w + nx
                                    if not bg[nidx] and not vis[nidx]:
                                        nr, ng, nb = pix[nx, ny]
                                        if nr > 243 and ng > 243 and nb > 243 and (max(nr, ng, nb) - min(nr, ng, nb)) < 10:
                                            vis[nidx] = 1
                                            hq.append((nx, ny))
                        if len(pts) >= min_hole_area:
                            for px, py in pts:
                                bg[py * w + px] = 1

    rgba = rgb.convert("RGBA")
    rpix = rgba.load()
    for y in range(h):
        for x in range(w):
            if bg[y * w + x]:
                rpix[x, y] = (0, 0, 0, 0)
            else:
                nb_bg = any(
                    0 <= x + dx < w and 0 <= y + dy < h and bg[(y + dy) * w + (x + dx)]
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1))
                )
                if nb_bg:
                    r, g, b = pix[x, y]
                    if r > 205 and g > 205 and b > 205:
                        rpix[x, y] = (r, g, b, 90)
    return rgba


def import_strip_to_action(
    root_dir: str,
    char_id: str,
    char_name: str,
    action_id: str,
    action_name: str,
    strip_path: str,
    frame_durations: list[int] | None = None,
    canvas_w: int = 560,
    canvas_h: int = 760,
    ground_y: int = 720,
    expected_count: int = 4,
    anchor: str = "bottom",
) -> dict:
    """Slice a horizontal sprite strip and save a clean CelStudio character action."""
    cdir = os.path.join(root_dir, "library", char_id)
    adir = os.path.join(cdir, "actions", action_id)
    fdir = os.path.join(adir, "frames")
    os.makedirs(fdir, exist_ok=True)

    cjson = os.path.join(cdir, "character.json")
    if not os.path.exists(cjson):
        with open(cjson, "w", encoding="utf-8") as f:
            json.dump({"id": char_id, "name": char_name, "description": char_name, "signatureMarks": [], "palette": []}, f, indent=2)

    raw_strip = Image.open(strip_path)
    from engine.caps_alpha import has_real_transparency
    if has_real_transparency(raw_strip):
        cleaned = raw_strip.convert("RGBA")
    else:
        cleaned = clean_cutout_preserve_whites(raw_strip.convert("RGB"), min_hole_area=1000)

    # Slice using connected-component slicer first; if count != expected_count, split into equal quarters
    cells = slice_strip(cleaned, expected_count=expected_count)
    if len(cells) != expected_count:
        w, h = cleaned.size
        cw_cell = w // expected_count
        cells = []
        for i in range(expected_count):
            crop = cleaned.crop((i * cw_cell, 0, (i + 1) * cw_cell if i < expected_count - 1 else w, h))
            bbox = crop.getbbox()
            cells.append(crop.crop(bbox) if bbox else crop)

    # Compute uniform scale across all cells so character height stays consistent
    max_h = max(c.height for c in cells) or 1
    max_w = max(c.width for c in cells) or 1
    target_h = int(ground_y * 0.90)
    target_w = int(canvas_w * 0.88)
    uni_scale = min(target_h / max_h, target_w / max_w)

    durations = frame_durations or [180] * len(cells)
    frames_meta = []
    for idx, cell in enumerate(cells):
        bbox = cell.getbbox()
        if bbox:
            cell = cell.crop(bbox)
        nw = max(1, int(round(cell.width * uni_scale)))
        nh = max(1, int(round(cell.height * uni_scale)))
        resized = cell.resize((nw, nh), Image.Resampling.LANCZOS)

        cel = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        px = (canvas_w - nw) // 2
        py = (ground_y - nh) if anchor == "bottom" else ((canvas_h - nh) // 2)
        cel.alpha_composite(resized, (px, max(0, py)))

        fname = f"{idx + 1:02d}_pose.png"
        cel.save(os.path.join(fdir, fname), format="PNG", optimize=True)
        frames_meta.append({
            "id": f"f_{idx + 1:02d}",
            "file": fname,
            "label": f"Pose {idx + 1}",
            "durationMs": int(durations[idx] if idx < len(durations) else 180),
            "enabled": True,
            "offsetX": 0,
            "offsetY": 0,
            "scale": 1.0,
            "rotation": 0.0,
        })

    action_obj = {
        "id": action_id,
        "name": action_name,
        "canvasW": canvas_w,
        "canvasH": canvas_h,
        "groundY": ground_y,
        "defaultSpeed": 1.0,
        "loopMode": "loop",
        "frames": frames_meta,
    }
    with open(os.path.join(adir, "action.json"), "w", encoding="utf-8") as f:
        json.dump(action_obj, f, indent=2)
    return action_obj
