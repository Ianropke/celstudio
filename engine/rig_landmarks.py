"""CelStudio v8.1 auto-landmarks & anatomical socket-snapping for zero-guesswork 2D rigging & facial FX."""

import json
import math
import os
import numpy as np
from PIL import Image

from engine.motion import eval_keyframes_v8


def _band_center_and_span(alpha: np.ndarray, y0: int, y1: int, fallback_x: float) -> tuple[float, int, int]:
    """Return horizontal center of mass and [x_min, x_max] within row slice [y0, y1)."""
    y0 = max(0, min(alpha.shape[0] - 1, int(y0)))
    y1 = max(y0 + 1, min(alpha.shape[0], int(y1)))
    sl = alpha[y0:y1, :] > 24
    ys, xs = np.nonzero(sl)
    if len(xs) == 0:
        return float(fallback_x), int(fallback_x), int(fallback_x)
    return float(xs.mean()), int(xs.min()), int(xs.max())


def detect_character_anchors(image_path: str) -> dict:
    """Detect anatomical landmarks (head, eyes, mouth, shoulders, hands, feet, groundY) from RGBA PNG."""
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"Character image not found: {image_path}")
    im = Image.open(image_path).convert("RGBA")
    w, h = im.size
    alpha = np.asarray(im.getchannel("A"), dtype=np.uint8)
    mask = alpha > 24
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        raise ValueError(f"Character image is completely transparent: {image_path}")

    bx0, by0, bx1, by1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    bh = max(16, by1 - by0 + 1)
    bw = max(16, bx1 - bx0 + 1)
    row_widths = mask.sum(axis=1).astype(np.float32)

    # Scan upper 14%..36% for neck constriction (minimum torso/head transition width)
    n_scan_0 = by0 + int(round(bh * 0.14))
    n_scan_1 = by0 + int(round(bh * 0.36))
    if n_scan_1 > n_scan_0 + 2:
        sub = row_widths[n_scan_0:n_scan_1]
        pos = np.where(sub > 0)[0]
        if len(pos) > 0:
            rel_idx = pos[int(np.argmin(sub[pos]))]
            neck_y = n_scan_0 + int(rel_idx)
        else:
            neck_y = by0 + int(round(bh * 0.24))
    else:
        neck_y = by0 + int(round(bh * 0.24))

    head_h = max(12, neck_y - by0)
    head_top_y = by0
    eyes_y = by0 + int(round(head_h * 0.42))
    head_cy = by0 + int(round(head_h * 0.48))
    mouth_y = by0 + int(round(head_h * 0.72))

    # Head center X & width across eyes/head band
    head_cx, head_lx, head_rx = _band_center_and_span(alpha, by0 + int(head_h * 0.15), by0 + int(head_h * 0.85), (bx0 + bx1) / 2.0)
    neck_cx, _, _ = _band_center_and_span(alpha, max(by0, neck_y - 3), min(by1 + 1, neck_y + 4), head_cx)

    # Chest / shoulders just below neck
    sh_y = by0 + int(round((neck_y - by0) + bh * 0.08))
    chest_y = by0 + int(round((neck_y - by0) + bh * 0.17))
    torso_cx, sh_lx, sh_rx = _band_center_and_span(alpha, sh_y - 4, sh_y + 10, neck_cx)
    sh_span = max(head_rx - head_lx, (sh_rx - sh_lx) * 0.62)
    l_sh_x = torso_cx - sh_span * 0.48
    r_sh_x = torso_cx + sh_span * 0.48

    # Hands near mid-torso outer extremes (40%..65% down body height)
    hand_y = by0 + int(round(bh * 0.50))
    _, h_lx, h_rx = _band_center_and_span(alpha, by0 + int(bh * 0.36), by0 + int(bh * 0.64), torso_cx)

    hips_y = by0 + int(round(bh * 0.56))
    hips_cx, _, _ = _band_center_and_span(alpha, hips_y - 6, hips_y + 10, torso_cx)

    # Left and right foot clusters near bottom 8% of silhouette
    foot_band0 = max(by0, by1 - int(round(bh * 0.08)))
    foot_y = by1
    f_mask = mask[foot_band0 : by1 + 1, :]
    _, fxs = np.nonzero(f_mask)
    if len(fxs) > 0:
        mid_f = float(fxs.mean())
        l_xs = fxs[fxs <= mid_f]
        r_xs = fxs[fxs >= mid_f]
        l_foot_x = float(l_xs.mean()) if len(l_xs) else float(mid_f)
        r_foot_x = float(r_xs.mean()) if len(r_xs) else float(mid_f)
    else:
        l_foot_x, r_foot_x = hips_cx - bw * 0.12, hips_cx + bw * 0.12

    pts_px = {
        "headTop": (round(head_cx, 1), round(float(head_top_y), 1)),
        "head": (round(head_cx, 1), round(float(head_cy), 1)),
        "eyes": (round(head_cx, 1), round(float(eyes_y), 1)),
        "mouth": (round(head_cx, 1), round(float(mouth_y), 1)),
        "neck": (round(neck_cx, 1), round(float(neck_y), 1)),
        "chest": (round(torso_cx, 1), round(float(chest_y), 1)),
        "leftShoulder": (round(l_sh_x, 1), round(float(sh_y), 1)),
        "rightShoulder": (round(r_sh_x, 1), round(float(sh_y), 1)),
        "leftHand": (round(float(h_lx), 1), round(float(hand_y), 1)),
        "rightHand": (round(float(h_rx), 1), round(float(hand_y), 1)),
        "hips": (round(hips_cx, 1), round(float(hips_y), 1)),
        "leftFoot": (round(l_foot_x, 1), round(float(foot_y), 1)),
        "rightFoot": (round(r_foot_x, 1), round(float(foot_y), 1)),
        "groundY": (round(hips_cx, 1), round(float(foot_y), 1)),
    }
    pts_norm = {
        k: (round(px / max(1, w), 4), round(py / max(1, h), 4))
        for k, (px, py) in pts_px.items()
    }
    return {
        "ok": True,
        "path": image_path,
        "imageSize": [w, h],
        "bbox": [bx0, by0, bx1, by1],
        "groundY": foot_y,
        "headBoxHeight": head_h,
        "pixels": pts_px,
        "normalized": pts_norm,
    }


def _resolve_layer_sprite_path(root: str, sc: dict, layer: dict) -> tuple[str | None, float, float, float]:
    """Return (image_path, canvas_w, canvas_h, ground_y) for an image or character layer."""
    typ = layer.get("type")
    if typ == "image" and layer.get("file"):
        fref = layer["file"]
        p = os.path.join(root, fref) if fref.startswith(("library/", "raw-media/")) else os.path.join(root, "scenes", sc["id"], "assets", fref)
        if not os.path.exists(p):
            p = os.path.join(root, "library", fref)
        if os.path.exists(p):
            iw, ih = Image.open(p).size
            return p, float(iw), float(ih), float(ih * float(layer.get("pivotY", 0.5)))
    elif typ == "character" and layer.get("charId"):
        clips = layer.get("actionClips") or []
        if clips:
            aid = clips[0].get("actionId")
            adir = os.path.join(root, "library", layer["charId"], "actions", aid)
            aj = os.path.join(adir, "action.json")
            if os.path.exists(aj):
                ad = json.load(open(aj, encoding="utf-8"))
                frames = [f for f in ad.get("frames", []) if f.get("enabled", True) is not False]
                if frames:
                    fp = os.path.join(adir, "frames", frames[0]["file"])
                    if os.path.exists(fp):
                        return fp, float(ad.get("canvasW", 440)), float(ad.get("canvasH", 620)), float(ad.get("groundY", 592))
    return None, 0.0, 0.0, 0.0


def resolve_layer_anchor_world(
    root: str,
    sc: dict,
    parent_layer_id: str,
    anchor_name: str = "mouth",
    t_ms: float = 0.0,
) -> tuple[float, float] | None:
    """Resolve world (x, y) coordinates of an anatomical socket on a layer at time t_ms."""
    layer = next((l for l in sc.get("layers", []) if l.get("id") == parent_layer_id), None)
    if not layer:
        return None
    img_path, cw, ch, gy = _resolve_layer_sprite_path(root, sc, layer)
    if not img_path or cw <= 0:
        return None

    anchors = detect_character_anchors(img_path)
    norm = anchors["normalized"].get(anchor_name) or anchors["normalized"].get("mouth")
    if not norm:
        return None

    iw, ih = anchors["imageSize"]
    # Convert normalized coords inside sprite to sprite-local offset around layer anchor
    if layer.get("type") == "character":
        piv_x_px = cw * float(layer.get("pivotX", 0.5))
        piv_y_px = gy
        lx = (norm[0] * iw) - piv_x_px
        ly = (norm[1] * ih) - piv_y_px
    else:
        piv_x_px = iw * float(layer.get("pivotX", 0.5))
        piv_y_px = ih * float(layer.get("pivotY", 0.5))
        lx = (norm[0] * iw) - piv_x_px
        ly = (norm[1] * ih) - piv_y_px

    if layer.get("flipX"):
        lx = -lx

    W, H = sc.get("width", 1080), sc.get("height", 1920)
    tr = eval_keyframes_v8(layer.get("keyframes"), t_ms, {"x": W / 2, "y": H / 2, "scale": 1.0, "rot": 0.0})
    sc_val = float(tr.get("scale", 1.0))
    lx *= sc_val * float(tr.get("scaleX", 1.0))
    ly *= sc_val * float(tr.get("scaleY", 1.0))
    rad = math.radians(float(tr.get("rot") or 0.0))
    wx = float(tr["x"]) + lx * math.cos(rad) - ly * math.sin(rad)
    wy = float(tr["y"]) + lx * math.sin(rad) + ly * math.cos(rad)
    return round(wx, 1), round(wy, 1)
