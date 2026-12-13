"""CelStudio v8.1 Acting Presets: one-call 30 fps choreography verbs with overshoot, SFX & landmark snapping."""

import json
import os

from engine.motion import eval_keyframes_v8
from engine.rig_landmarks import resolve_layer_anchor_world


ACTING_PRESETS = (
    "enter_squash_hop",
    "double_take",
    "point_and_shout",
    "hero_talk_cycle",
    "dramatic_reveal",
    "walk_across",
)


def _upsert_kf(kfs: list, t: float, patch: dict, snap: int = 45) -> None:
    kf = next((k for k in kfs if abs(float(k["t"]) - t) <= snap), None)
    if kf is None:
        kf = {"t": round(t)}
        kfs.append(kf)
    for k, v in patch.items():
        if v is not None:
            kf[k] = v
    kfs.sort(key=lambda k: k["t"])


def apply_acting_preset(
    root: str,
    scene_id: str,
    layer_id: str,
    preset: str,
    start_ms: float = 0.0,
    duration_ms: float = 1600.0,
    opts: dict | None = None,
) -> dict:
    """Apply a complete 30 fps acting verb (keyframes + easing + squash + SFX + blink/camera) onto a layer."""
    opts = opts or {}
    p = os.path.join(root, "scenes", scene_id, "scene.json")
    if not os.path.exists(p):
        raise FileNotFoundError(f"Scene not found: {scene_id}")
    sc = json.load(open(p, encoding="utf-8"))
    layer = next((l for l in sc.get("layers", []) if l.get("id") == layer_id), None)
    if not layer:
        raise ValueError(f"Layer '{layer_id}' not found in '{scene_id}'")

    W, H = int(sc.get("width", 1080)), int(sc.get("height", 1920))
    t0 = max(0.0, float(start_ms))
    dur = max(300.0, float(duration_ms))
    t_end = t0 + dur

    kfs = layer.setdefault("keyframes", [])
    cur = eval_keyframes_v8(kfs, t0, {"x": W / 2, "y": H * 0.72, "scale": 1.0, "rot": 0.0})
    cx, cy, csc = float(cur["x"]), float(cur["y"]), float(cur["scale"])
    sfx = sc.setdefault("sfx", [])
    fx = sc.setdefault("fx", {})
    layers = sc.setdefault("layers", [])

    kind = str(preset or "").strip()
    if kind not in ACTING_PRESETS:
        raise ValueError(f"Unknown acting preset '{kind}'. Choose from: {ACTING_PRESETS}")

    if kind == "enter_squash_hop":
        from_side = str(opts.get("fromSide", "left")).lower()
        target_x = float(opts.get("targetX", cx))
        target_y = float(opts.get("targetY", cy))
        start_x = float(opts.get("startX", -W * 0.22 if from_side == "left" else W * 1.22))
        arc_h = -abs(float(opts.get("arcHeight", 190.0)))
        t_land = t0 + dur * 0.68
        t_settle = t0 + dur * 0.88
        layer["contactShadow"] = layer.get("contactShadow") or {"opacity": 0.38, "blur": 12}
        layer["motionBlur"] = layer.get("motionBlur") or {"strength": 0.55}
        _upsert_kf(kfs, t0, {"x": start_x, "y": target_y, "scale": csc * 0.94, "scaleX": 0.92, "scaleY": 1.08, "rot": -8 if from_side == "left" else 8, "ease": "easeOut"})
        _upsert_kf(kfs, t_land, {"x": target_x, "y": target_y, "scale": csc, "scaleX": 1.12, "scaleY": 0.88, "rot": 0, "arc": arc_h, "ease": "easeIn"})
        _upsert_kf(kfs, t_settle, {"x": target_x, "y": target_y, "scale": csc, "scaleX": 0.97, "scaleY": 1.04, "rot": 0, "ease": "backOut"})
        _upsert_kf(kfs, t_end, {"x": target_x, "y": target_y, "scale": csc, "scaleX": 1.0, "scaleY": 1.0, "rot": 0, "ease": "easeOut"})
        sfx.append({"preset": "whoosh", "atMs": round(t0 + 40), "volume": 0.72})
        sfx.append({"preset": "thud", "atMs": round(t_land), "volume": 0.80})

    elif kind == "double_take":
        recoil = float(opts.get("recoilPx", 38.0))
        _upsert_kf(kfs, t0, {"x": cx, "y": cy, "scale": csc, "rot": 0, "ease": "linear"})
        _upsert_kf(kfs, t0 + dur * 0.22, {"x": cx - recoil, "y": cy - 12, "scale": csc * 1.06, "scaleX": 0.94, "scaleY": 1.08, "rot": -7, "ease": "backOut"})
        _upsert_kf(kfs, t0 + dur * 0.52, {"x": cx + recoil * 0.4, "y": cy, "scale": csc * 1.03, "scaleX": 1.04, "scaleY": 0.97, "rot": 4, "ease": "backOut"})
        _upsert_kf(kfs, t_end, {"x": cx, "y": cy, "scale": csc, "scaleX": 1.0, "scaleY": 1.0, "rot": 0, "ease": "easeOut"})
        fx.setdefault("shakeHits", []).append({"t": round(t0 + dur * 0.22), "durationMs": 180, "amp": 10})
        sfx.append({"preset": "pop", "atMs": round(t0 + dur * 0.20), "volume": 0.85})
        if opts.get("text") is not False:
            head_pt = resolve_layer_anchor_world(root, sc, layer_id, "headTop", t0 + dur * 0.3) or (cx + 120, cy - 320)
            bid = f"{layer_id}_dtake_bub"
            layers[:] = [l for l in layers if l.get("id") != bid]
            layers.append({
                "id": bid, "type": "bubble", "bubbleStyle": "shout", "text": str(opts.get("text") or "?!"),
                "fontSize": 42, "bgColor": "#FFD84D", "textColor": "#141418",
                "inMs": round(t0 + dur * 0.20), "outMs": round(t_end),
                "parent": {"layerId": layer_id, "startMs": round(t0 + dur * 0.20)},
                "keyframes": [{"t": round(t0 + dur * 0.20), "x": head_pt[0] + 95, "y": max(190.0, head_pt[1] - 40), "scale": 1.0, "ease": "backOut"}],
            })

    elif kind == "point_and_shout":
        _upsert_kf(kfs, t0, {"x": cx, "y": cy, "scale": csc, "rot": 0, "ease": "easeOut"})
        _upsert_kf(kfs, t0 + dur * 0.25, {"x": cx + 18, "y": cy - 16, "scale": csc * 1.08, "rot": -4, "ease": "backOut"})
        _upsert_kf(kfs, t_end, {"x": cx, "y": cy, "scale": csc, "rot": 0, "ease": "easeInOut"})
        fx["speedLines"] = max(float(fx.get("speedLines") or 0), 0.38)
        fx.setdefault("shakeHits", []).append({"t": round(t0 + dur * 0.25), "durationMs": 220, "amp": 14})
        sfx.append({"preset": "slam", "atMs": round(t0 + dur * 0.22), "volume": 0.82})
        head_pt = resolve_layer_anchor_world(root, sc, layer_id, "headTop", t0 + dur * 0.25) or (cx + 140, cy - 360)
        bid = f"{layer_id}_shout_bub"
        layers[:] = [l for l in layers if l.get("id") != bid]
        layers.append({
            "id": bid, "type": "bubble", "bubbleStyle": "shout", "text": str(opts.get("text") or "LET'S GO!"),
            "fontSize": int(opts.get("fontSize") or 38), "bgColor": "#FFD84D", "textColor": "#141418",
            "lineBoil": True, "inMs": round(t0 + dur * 0.18), "outMs": round(t_end),
            "keyframes": [{"t": round(t0 + dur * 0.18), "x": min(W - 220.0, head_pt[0] + 120), "y": max(210.0, head_pt[1] - 30), "scale": 1.0, "ease": "backOut"}],
        })

    elif kind == "hero_talk_cycle":
        layer["breathing"] = layer.get("breathing") or {"amp": 0.025, "freqHz": 0.38}
        layer["lineBoil"] = layer.get("lineBoil") or {"amp": 1.35, "fps": 8.0}
        layer["bob"] = layer.get("bob") or {"amp": 5.0, "freq": 1.3}
        eyes_pt = resolve_layer_anchor_world(root, sc, layer_id, "eyes", t0) or (cx, cy - 180)
        blink_id = f"{layer_id}_eyeblink"
        layers[:] = [l for l in layers if l.get("id") != blink_id]
        layers.append({
            "id": blink_id, "name": f"{layer_id} Eye Blink", "type": "eyeBlink",
            "eyeWidth": int(opts.get("eyeWidth") or 92),
            "intervalMs": float(opts.get("intervalMs") or 3200.0),
            "skinColor": str(opts.get("skinColor") or "#E6B998"),
            "parallax": float(layer.get("parallax", 1.0)),
            "inMs": round(t0), "outMs": opts.get("outMs"),
            "parent": {"layerId": layer_id, "startMs": round(t0)},
            "keyframes": [{"t": round(t0), "x": eyes_pt[0], "y": eyes_pt[1], "scale": 1.0}],
        })

    elif kind == "dramatic_reveal":
        head_pt = resolve_layer_anchor_world(root, sc, layer_id, "eyes", t0) or (cx, cy - 220)
        cam = sc.setdefault("camera", {"keyframes": []})
        cam["focalX"] = round(max(0.15, min(0.85, head_pt[0] / W)), 3)
        cam["focalY"] = round(max(0.15, min(0.85, head_pt[1] / H)), 3)
        ckfs = cam.setdefault("keyframes", [])
        _upsert_kf(ckfs, t0, {"x": 0, "y": 0, "zoom": 1.0, "ease": "easeOut"})
        _upsert_kf(ckfs, t0 + dur * 0.35, {"x": 0, "y": 0, "zoom": float(opts.get("zoom", 1.38)), "ease": "backOut"})
        _upsert_kf(ckfs, t_end, {"x": 0, "y": 0, "zoom": float(opts.get("endZoom", 1.15)), "ease": "easeInOut"})
        fx.setdefault("dof", {"enabled": True, "focusParallax": float(layer.get("parallax", 1.0)), "strength": 7.0, "maxBlur": 6.0})
        sfx.append({"preset": "whoosh", "atMs": round(t0), "volume": 0.72})

    elif kind == "walk_across":
        start_x = float(opts.get("startX", W * 0.16))
        end_x = float(opts.get("endX", W * 0.84))
        stride = float(opts.get("stridePx", 140.0))
        layer["footLock"] = {"enabled": True, "stridePx": stride}
        layer["contactShadow"] = layer.get("contactShadow") or {"opacity": 0.36, "blur": 10}
        layer["bob"] = layer.get("bob") or {"amp": 6.5, "freq": 3.4, "rotAmp": 1.4}
        _upsert_kf(kfs, t0, {"x": start_x, "y": cy, "scale": csc, "ease": "linear"})
        _upsert_kf(kfs, t_end, {"x": end_x, "y": cy, "scale": csc, "ease": "linear"})

    with open(p, "w", encoding="utf-8") as f:
        json.dump(sc, f, indent=2, ensure_ascii=False)

    return {"ok": True, "sceneId": scene_id, "layerId": layer_id, "preset": kind, "t0": t0, "tEnd": t_end}
