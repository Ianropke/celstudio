"""CelStudio v8 Agent-First Workflow Tools: Chroma Action Importer, Scene Anchor Continuity & Puppet Rig Builder."""

import json
import os
import shutil
import subprocess
from collections import Counter, deque
import numpy as np
from PIL import Image

from engine.preview import SceneRenderer


def _key_chroma_frame(im: Image.Image, chroma_color: str = "green", despill: bool = True) -> Image.Image:
    """Exterior BFS flood-fill + green/blue/white chroma key with spill suppression."""
    arr = np.asarray(im.convert("RGB"), dtype=np.int16)
    h, w, _ = arr.shape
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mode = str(chroma_color or "green").lower()

    if mode == "blue":
        dom = b - np.maximum(r, g)
        soft_mask = (b > 75) & (dom > 18)
        hard_mask = (b > 110) & (dom > 40)
    elif mode == "white":
        luma = (r + g + b) // 3
        spread = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
        soft_mask = (luma > 235) & (spread < 24)
        hard_mask = np.zeros_like(soft_mask)  # Never erode interior white eyes/teeth on white-BG mode!
        dom = luma - 230
    else:  # green
        dom = g - np.maximum(r, b)
        soft_mask = (g > 75) & (dom > 18)
        hard_mask = (g > 110) & (dom > 40)

    ext = np.zeros((h, w), dtype=bool)
    q = deque()
    for x in range(w):
        if soft_mask[0, x]: ext[0, x] = True; q.append((0, x))
        if soft_mask[h - 1, x]: ext[h - 1, x] = True; q.append((h - 1, x))
    for y in range(1, h - 1):
        if soft_mask[y, 0]: ext[y, 0] = True; q.append((y, 0))
        if soft_mask[y, w - 1]: ext[y, w - 1] = True; q.append((y, w - 1))

    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not ext[ny, nx] and soft_mask[ny, nx]:
                ext[ny, nx] = True
                q.append((ny, nx))

    bg_mask = ext | hard_mask
    dilated = bg_mask.copy()
    dilated[1:, :] |= bg_mask[:-1, :]
    dilated[:-1, :] |= bg_mask[1:, :]
    dilated[:, 1:] |= bg_mask[:, :-1]
    dilated[:, :-1] |= bg_mask[:, 1:]
    edge = dilated & (~bg_mask)

    alpha = np.where(bg_mask, 0, 255).astype(np.uint8)
    edge_soft = edge & (dom > 12)
    alpha[edge_soft] = np.clip(255 - (dom[edge_soft] - 12) * 8, 0, 255).astype(np.uint8)

    out = arr.astype(np.float32)
    if despill and mode == "green":
        spill = edge & (g > np.maximum(r, b))
        max_rb = np.maximum(r, b).astype(np.float32)
        out[:, :, 1] = np.where(spill, np.minimum(out[:, :, 1], max_rb + 6.0), out[:, :, 1])
    elif despill and mode == "blue":
        spill = edge & (b > np.maximum(r, g))
        max_rg = np.maximum(r, g).astype(np.float32)
        out[:, :, 2] = np.where(spill, np.minimum(out[:, :, 2], max_rg + 6.0), out[:, :, 2])

    rgba = np.dstack([np.clip(out, 0, 255).astype(np.uint8), alpha])
    return Image.fromarray(rgba, mode="RGBA")


def import_chroma_action(
    root: str,
    video_path: str,
    char_id: str,
    action_id: str,
    fps: int = 24,
    chroma_color: str = "green",
    despill: bool = True,
    max_frames: int = 240,
) -> dict:
    """Extract video frames, strip chroma background cleanly, crop to tight union bbox, and register CelStudio action."""
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")
    fps = max(6, min(30, int(fps)))
    char_dir = os.path.join(root, "library", char_id)
    char_json = os.path.join(char_dir, "character.json")
    if not os.path.exists(char_json):
        os.makedirs(char_dir, exist_ok=True)
        json.dump({"id": char_id, "name": char_id.title(), "style": "Sunlit Spider-Verse comic"}, open(char_json, "w"), indent=2)

    act_dir = os.path.join(char_dir, "actions", action_id)
    frm_dir = os.path.join(act_dir, "frames")
    tmp_dir = os.path.join(act_dir, "_tmp_chroma")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    shutil.rmtree(frm_dir, ignore_errors=True)
    os.makedirs(tmp_dir, exist_ok=True)
    os.makedirs(frm_dir, exist_ok=True)

    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-vf", f"fps={fps}", "-frames:v", str(max_frames), os.path.join(tmp_dir, "raw_%04d.png")],
            check=True,
        )
        raw_files = sorted(f for f in os.listdir(tmp_dir) if f.endswith(".png"))
        if not raw_files:
            raise RuntimeError("No frames extracted from video")

        keyed_imgs = []
        ux0, uy0, ux1, uy1 = 10**6, 10**6, 0, 0
        src_w, src_h = 0, 0
        for idx, fn in enumerate(raw_files):
            im = Image.open(os.path.join(tmp_dir, fn))
            src_w, src_h = im.size
            kd = _key_chroma_frame(im, chroma_color=chroma_color, despill=despill)
            bb = kd.getbbox()
            if bb:
                ux0 = min(ux0, bb[0]); uy0 = min(uy0, bb[1])
                ux1 = max(ux1, bb[2]); uy1 = max(uy1, bb[3])
            keyed_imgs.append((f"f_{idx + 1:03d}.png", kd))

        if ux1 <= ux0 or uy1 <= uy0:
            ux0, uy0, ux1, uy1 = 0, 0, src_w, src_h
        else:
            ux0 = max(0, ux0 - 14); uy0 = max(0, uy0 - 14)
            ux1 = min(src_w, ux1 + 14); uy1 = min(src_h, uy1 + 14)
        cw, ch = ux1 - ux0, uy1 - uy0
        dur_ms = max(20, int(round(1000.0 / fps)))

        frames_meta = []
        for idx, (out_fn, im) in enumerate(keyed_imgs):
            im.crop((ux0, uy0, ux1, uy1)).save(os.path.join(frm_dir, out_fn), optimize=True)
            frames_meta.append({
                "id": f"f_{idx + 1:03d}",
                "file": out_fn,
                "label": f"F{idx + 1}",
                "durationMs": dur_ms,
                "enabled": True,
                "offsetX": 0,
                "offsetY": 0,
                "scale": 1.0,
                "rotation": 0.0,
            })

        action = {
            "id": action_id,
            "name": f"{action_id} ({fps}fps Chroma)",
            "canvasW": cw,
            "canvasH": ch,
            "groundY": max(1, ch - 16),
            "defaultSpeed": 1.0,
            "loopMode": "clamp",
            "frames": frames_meta,
        }
        with open(os.path.join(act_dir, "action.json"), "w", encoding="utf-8") as f:
            json.dump(action, f, indent=2)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "ok": True,
        "charId": char_id,
        "actionId": action_id,
        "frames": len(frames_meta),
        "fps": fps,
        "canvasW": cw,
        "canvasH": ch,
        "actionPath": os.path.join(act_dir, "action.json"),
    }


def extract_scene_anchor(
    root: str,
    scene_id: str,
    at: str | float = "end",
    out_path: str | None = None,
    width: int | None = None,
    show_easter_eggs: bool = True,
) -> dict:
    """Render exact boundary frame + color/lighting continuity profile from Scene N for Scene N+1 / Flow."""
    sp = os.path.join(root, "scenes", scene_id, "scene.json")
    if not os.path.exists(sp):
        raise FileNotFoundError(f"Scene not found: {scene_id}")
    sc = json.load(open(sp, encoding="utf-8"))
    dur = float(sc.get("durationMs") or 5000)
    if at == "start":
        t_ms = 0.0
    elif at == "end":
        t_ms = dur
    else:
        t_ms = max(0.0, min(dur, float(at)))

    out_w = int(width or sc.get("width") or 1080)
    img = SceneRenderer(root, sc).render(t_ms, out_w=out_w, show_easter_eggs=show_easter_eggs)

    if not out_path:
        tag = at if isinstance(at, str) else f"{int(round(t_ms))}ms"
        out_path = os.path.join(root, "library", "locations", f"anchor_{scene_id}_{tag}.png")
    elif not os.path.isabs(out_path):
        out_path = os.path.join(root, out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img.save(out_path)

    # Lighting & palette continuity summary
    thumb = img.resize((64, 64), Image.Resampling.BILINEAR)
    arr = np.asarray(thumb, dtype=np.float32)
    mean_rgb = [round(float(x), 1) for x in arr.mean(axis=(0, 1))]
    brightness = round((0.299 * mean_rgb[0] + 0.587 * mean_rgb[1] + 0.114 * mean_rgb[2]) / 255.0, 3)
    warmth = round((mean_rgb[0] - mean_rgb[2]) / 255.0, 3)

    q_im = thumb.quantize(colors=5, method=Image.Quantize.MEDIANCUT).convert("RGB")
    counts = Counter(q_im.getdata())
    palette_hex = [f"#{r:02X}{g:02X}{b:02X}" for (r, g, b), _ in counts.most_common(5)]

    return {
        "ok": True,
        "sceneId": scene_id,
        "tMs": t_ms,
        "width": img.size[0],
        "height": img.size[1],
        "path": out_path,
        "lighting": {
            "meanRgb": mean_rgb,
            "brightness": brightness,
            "warmth": warmth,
            "paletteHex": palette_hex,
        },
    }


def build_puppet_rig(
    root: str,
    scene_id: str,
    rig_id: str,
    base_x: float,
    base_y: float,
    parts: list[dict],
) -> dict:
    """Create a hierarchical articulated 2D cutout rig (pivots + parent links + contactShadow/breathing/lineBoil)."""
    sp = os.path.join(root, "scenes", scene_id, "scene.json")
    if not os.path.exists(sp):
        raise FileNotFoundError(f"Scene not found: {scene_id}")
    sc = json.load(open(sp, encoding="utf-8"))
    layers = [l for l in sc.get("layers", []) if not str(l.get("id", "")).startswith(f"{rig_id}__")]

    created_ids = []
    for i, part in enumerate(parts):
        pid = part.get("id") or f"part_{i}"
        lid = f"{rig_id}__{pid}"
        parent_ref = part.get("parentPart")
        rel_x = float(part.get("offsetX", 0.0))
        rel_y = float(part.get("offsetY", 0.0))
        if parent_ref:
            # Resolve world position relative to root body
            parent_obj = next((p for p in parts if (p.get("id") or "") == parent_ref), None)
            px = base_x + float(parent_obj.get("offsetX", 0.0)) if parent_obj else base_x
            py = base_y + float(parent_obj.get("offsetY", 0.0)) if parent_obj else base_y
            wx, wy = px + rel_x, py + rel_y
        else:
            wx, wy = base_x + rel_x, base_y + rel_y

        kfs = part.get("keyframes")
        if not kfs:
            kfs = [{"t": 0, "x": wx, "y": wy, "scale": float(part.get("scale", 1.0)), "rot": float(part.get("rot", 0.0)), "ease": "backOut"}]

        layer = {
            "id": lid,
            "name": part.get("name") or f"{rig_id}: {pid}",
            "type": part.get("type", "image"),
            "file": part.get("file", ""),
            "parallax": float(part.get("parallax", 1.0)),
            "opacity": float(part.get("opacity", 1.0)),
            "visible": True,
            "pivotX": float(part.get("pivotX", 0.5)),
            "pivotY": float(part.get("pivotY", 0.5)),
            "inMs": part.get("inMs"),
            "outMs": part.get("outMs"),
            "keyframes": kfs,
        }
        if parent_ref:
            layer["parent"] = {"layerId": f"{rig_id}__{parent_ref}", "startMs": int(part.get("parentStartMs") or 0)}
        for opt in ("breathing", "lineBoil", "contactShadow", "bob", "motionBlur", "steppedFps"):
            if part.get(opt) is not None:
                layer[opt] = part[opt]
        layers.append(layer)
        created_ids.append(lid)

    sc["layers"] = layers
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(sc, f, indent=2, ensure_ascii=False)

    return {"ok": True, "sceneId": scene_id, "rigId": rig_id, "layersCreated": created_ids}
