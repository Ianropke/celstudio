"""CelStudio v8 Agent-First Workflow Tools: Chroma Action Importer, Scene Anchor Continuity & Puppet Rig Builder."""

import json
import os
import re
import shutil
import subprocess
from collections import Counter, deque
from pathlib import Path
from typing import Any, Dict, List, Optional
import numpy as np
from PIL import Image

from engine.motion import eval_keyframes_v8
from engine.preview import SceneRenderer, _resolve_asset_path
from engine.rig_landmarks import resolve_layer_anchor_world
from engine.web_overlay import probe_web_overlay_qa
from engine.studio_fabric import ALLOWED_FPS, resolve_library_uri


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
    counts = Counter(getattr(q_im, "get_flattened_data", q_im.getdata)())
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


def validate_scene_qa(
    root: str,
    scene_id: str,
    film_id: str | None = None,
    silent_tail_ms: int | None = None,
) -> dict:
    """Pre-render scene QA audit: Instagram Safe Zones, reading speed, face overlap, FPS, silent tail & missing assets."""
    sp = os.path.join(root, "scenes", scene_id, "scene.json")
    if not os.path.exists(sp):
        raise FileNotFoundError(f"Scene not found: {scene_id}")
    sc = json.load(open(sp, encoding="utf-8"))
    W = int(sc.get("width") or 1080)
    H = int(sc.get("height") or 1920)
    dur = float(sc.get("durationMs") or 5000)
    aspect = sc.get("aspect") or ("4:5" if (H > W and abs(W / max(1, H) - 0.8) < 0.05) else ("9:16" if W < H else "16:9"))
    is_4x5 = aspect == "4:5" or (H > W and abs(W / max(1, H) - 0.8) < 0.05)
    li_x0 = int(round(W * 72 / 1080))
    li_x1 = int(round(W * 1008 / 1080))
    li_y0 = int(round(H * 140 / 1350))
    li_y1 = int(round(H * 340 / 1350))
    li_focal_y0 = int(round(H * 135 / 1350))
    li_focal_y1 = int(round(H * 1215 / 1350))

    issues: list[dict] = []
    layers = sc.get("layers") or []

    # 0. FPS contract & optional parent film / planned silent tail check
    sc_fps = sc.get("fps")
    if sc_fps is not None and int(round(float(sc_fps))) not in ALLOWED_FPS:
        issues.append({
            "severity": "warning", "layerId": None, "code": "non_standard_fps",
            "message": f"Scene fps={sc_fps} is outside unified contract {list(ALLOWED_FPS)}.",
        })

    eff_silent_tail = float(silent_tail_ms or 0.0)
    if film_id:
        fp_film = os.path.join(root, "films", _slugify_id(film_id), "film.json")
        if os.path.exists(fp_film):
            fdoc = json.load(open(fp_film, encoding="utf-8"))
            ffps = fdoc.get("fps")
            if ffps is not None and sc_fps is not None and int(round(float(ffps))) != int(round(float(sc_fps))):
                issues.append({
                    "severity": "warning", "layerId": None, "code": "fps_mismatch",
                    "message": f"Scene fps ({sc_fps}) differs from parent film '{film_id}' fps ({ffps}).",
                })
            if silent_tail_ms is None:
                eff_silent_tail = float((fdoc.get("audio") or {}).get("silentTailMs") or fdoc.get("silentTailMs") or 0.0)

    if eff_silent_tail > 0.0:
        cutoff = max(0.0, dur - eff_silent_tail)
        issues.append({
            "severity": "info", "layerId": None, "code": "planned_silent_tail",
            "message": f"Planned silent tail of {int(round(eff_silent_tail))} ms verified (audio cutoff at {int(round(cutoff))} ms).",
        })
        for sfx in sc.get("sfx") or []:
            if sfx.get("enabled", True) is False:
                continue
            at_ms = float(sfx.get("atMs") or 0.0)
            if at_ms >= cutoff:
                issues.append({
                    "severity": "warning", "layerId": sfx.get("id"), "code": "audio_in_silent_tail",
                    "message": f"Scene SFX '{sfx.get('id')}' starts at {int(at_ms)} ms inside planned silent tail (>= {int(cutoff)} ms).",
                })

    # Collect character head boxes to detect dialogue bubble overlap
    head_pts: list[tuple[str, float, float]] = []
    for l in layers:
        if l.get("visible") is False or l.get("type") not in ("character", "image"):
            continue
        lid = l.get("id", "")
        if l.get("type") == "character" or "hero" in lid or "rig" in lid or "ian" in lid:
            pt = resolve_layer_anchor_world(root, sc, lid, "head", float(l.get("inMs") or 0.0))
            if pt:
                head_pts.append((lid, pt[0], pt[1]))

    for l in layers:
        if l.get("visible") is False:
            continue
        lid = l.get("id", "?")
        typ = l.get("type")

        # 1. Missing assets check (including studio:// URIs)
        if typ in ("image", "video") and l.get("file"):
            fref = str(l["file"])
            if fref.startswith("studio://"):
                res_p = resolve_library_uri(fref)
                fp = str(res_p) if res_p else ""
            else:
                fp = _resolve_asset_path(root, scene_id, fref)
            if not fp or not os.path.exists(fp):
                issues.append({"severity": "error", "layerId": lid, "code": "missing_asset", "message": f"Missing file: {l['file']}"})
        if typ == "webOverlay" or (typ == "vectorOverlay" and str(l.get("preset") or "").lower() == "web_overlay"):
            cfg_l = l.get("config") if isinstance(l.get("config"), dict) else {}
            tpl_ref = str(l.get("template") or l.get("templateRef") or l.get("file") or cfg_l.get("template") or "")
            props_l = l.get("props") if isinstance(l.get("props"), dict) else (cfg_l.get("props") if isinstance(cfg_l.get("props"), dict) else {})
            in_t_ms = float(l.get("inMs") or 0.0)
            out_t_ms = float(l["outMs"]) if l.get("outMs") is not None else dur
            ov_dur_ms = max(1.0, out_t_ms - in_t_ms)
            ov_role = str(l.get("role") or "overlay")
            ov_issues = probe_web_overlay_qa(
                template_ref=tpl_ref,
                width=W,
                height=H,
                fps=int(round(float(sc.get("fps") or 30))),
                duration_ms=ov_dur_ms,
                props=props_l,
                cache_dir=os.path.join(root, ".overlay_cache"),
                aspect=str(aspect),
                role=ov_role,
                safe_box=l.get("safeBox") or cfg_l.get("safeBox"),
                require_non_empty=bool(l.get("requireNonEmpty", True)),
                base_dirs=[os.path.join(root, "scenes", scene_id), root],
                layer_id=lid,
            )
            issues.extend(ov_issues)
        if typ == "vectorOverlay" and str(l.get("preset") or "").lower() == "svg":
            svg_ref = l.get("file") or (l.get("config") or {}).get("file")
            if svg_ref:
                fref = str(svg_ref)
                if fref.startswith("studio://"):
                    res_p = resolve_library_uri(fref)
                    fp = str(res_p) if res_p else ""
                elif os.path.isabs(fref):
                    fp = fref
                else:
                    fp = _resolve_asset_path(root, scene_id, fref)
                if not fp or not os.path.exists(fp):
                    issues.append({"severity": "error", "layerId": lid, "code": "missing_asset", "message": f"Missing SVG file: {svg_ref}"})
        if l.get("occlusionMask"):
            mp = _resolve_asset_path(root, scene_id, l["occlusionMask"])
            if not os.path.exists(mp):
                issues.append({"severity": "error", "layerId": lid, "code": "missing_occlusion_mask", "message": f"Missing occlusionMask: {l['occlusionMask']}"})
        if typ == "character" and l.get("charId"):
            for ac in l.get("actionClips") or []:
                aj = os.path.join(root, "library", l["charId"], "actions", ac.get("actionId", ""), "action.json")
                if not os.path.exists(aj):
                    issues.append({"severity": "error", "layerId": lid, "code": "missing_action", "message": f"Missing action: {l['charId']}/{ac.get('actionId')}"})

        # 2. Reading speed & Instagram 9:16 Safe Zones on bubbles
        if typ == "bubble":
            txt = str(l.get("text") or "")
            style = l.get("bubbleStyle") or "speech"
            in_t = float(l.get("inMs") or 0.0)
            out_t = float(l["outMs"]) if l.get("outMs") is not None else dur
            vis_ms = max(0.0, out_t - in_t)
            words = len([w for w in txt.split() if w.strip()])
            if style in ("speech", "thought", "shout", "factBox") and (words > 8 or vis_ms < 1600.0):
                issues.append({
                    "severity": "warning", "layerId": lid, "code": "reading_speed",
                    "message": f"Bubble has {words} words visible for {vis_ms/1000:.2f}s (aim <= 8 words / >= 2.0s).",
                })
            tr = eval_keyframes_v8(l.get("keyframes"), in_t, {"x": W / 2, "y": H / 2})
            bx, by = float(tr["x"]), float(tr["y"])
            if aspect == "9:16" and style != "badge":
                if by < 150 or by > (H - 320) or bx > (W - 120):
                    issues.append({
                        "severity": "warning", "layerId": lid, "code": "ig_safe_zone",
                        "message": f"Bubble center ({int(bx)}, {int(by)}) sits near Instagram 9:16 UI danger zone.",
                    })
            for hid, hx, hy in head_pts:
                if abs(bx - hx) < 110 and abs(by - hy) < 110:
                    issues.append({
                        "severity": "warning", "layerId": lid, "code": "head_overlap",
                        "message": f"Bubble '{lid}' overlaps detected head center of '{hid}'.",
                    })

        # 2b. Subtitle layer Safe-Zone check on 9:16 & 4:5 (LinkedIn)
        if typ == "subtitle" and aspect == "9:16":
            sy = float(l.get("y") or round(H * 0.75))
            if sy < 150 or sy > (H - 320):
                issues.append({
                    "severity": "warning", "layerId": lid, "code": "ig_safe_zone",
                    "message": f"Subtitle vertical position y={int(sy)} sits near Instagram 9:16 danger zone (safe 150..{H - 320}).",
                })
        elif is_4x5 and (
            typ in ("subtitle", "titleCard")
            or (typ == "vectorOverlay" and (str(l.get("preset") or "").lower() == "editorial_caption" or l.get("role") == "caption"))
        ):
            cfg_l = l.get("config") if isinstance(l.get("config"), dict) else {}
            sb = cfg_l.get("safeBox") or l.get("safeBox")
            if isinstance(sb, (list, tuple)) and len(sb) == 4:
                bx0, by0, bx1, by1 = (float(v) for v in sb)
                if bx0 < li_x0 or bx1 > li_x1 or by0 < li_y0 or by1 > li_y1:
                    issues.append({
                        "severity": "warning", "layerId": lid, "code": "linkedin_4x5_safe_zone",
                        "message": f"Caption safeBox ({int(bx0)},{int(by0)},{int(bx1)},{int(by1)}) exceeds LinkedIn 4:5 safe zone ({li_x0}..{li_x1}, {li_y0}..{li_y1}).",
                    })
            cy_raw = cfg_l.get("y", l.get("y"))
            if cy_raw is not None:
                cy_v = float(cy_raw)
                if cy_v < li_y0 or cy_v > li_y1:
                    issues.append({
                        "severity": "warning", "layerId": lid, "code": "linkedin_4x5_safe_zone",
                        "message": f"Caption y={int(cy_v)} sits outside LinkedIn 4:5 safe zone ({li_y0}..{li_y1}).",
                    })
            elif typ == "titleCard" and str(l.get("textPosition") or "bottom").lower() != "top":
                issues.append({
                    "severity": "warning", "layerId": lid, "code": "linkedin_4x5_safe_zone",
                    "message": f"titleCard textPosition='{l.get('textPosition') or 'bottom'}' sits outside LinkedIn 4:5 top safe zone ({li_y0}..{li_y1}).",
                })

        # 2c. Focal / character central 1080x1080 zone check on LinkedIn 4:5
        if is_4x5 and (typ == "character" or l.get("role") in ("focal", "hero") or "ian" in str(lid).lower()):
            tr_f = eval_keyframes_v8(l.get("keyframes"), float(l.get("inMs") or 0.0), {"x": W / 2, "y": H / 2})
            fy = float(tr_f["y"])
            if fy < li_focal_y0 or fy > li_focal_y1:
                issues.append({
                    "severity": "warning", "layerId": lid, "code": "linkedin_4x5_focal_zone",
                    "message": f"Focal/character layer '{lid}' center y={int(fy)} sits outside central 1080x1080 band ({li_focal_y0}..{li_focal_y1}).",
                })

        # 3. Fast lateral motion without motionBlur hint
        kfs = l.get("keyframes") or []
        if typ in ("image", "character") and len(kfs) >= 2 and not l.get("motionBlur"):
            for a, b in zip(kfs, kfs[1:]):
                dt_s = max(0.05, (float(b["t"]) - float(a["t"])) / 1000.0)
                dist = ((float(b.get("x", 0)) - float(a.get("x", 0))) ** 2 + (float(b.get("y", 0)) - float(a.get("y", 0))) ** 2) ** 0.5
                if dist / dt_s > 900.0:
                    issues.append({
                        "severity": "info", "layerId": lid, "code": "fast_motion_no_blur",
                        "message": f"Fast motion ({int(dist/dt_s)} px/s) without motionBlur enabled.",
                    })
                    break

    errs = sum(1 for i in issues if i["severity"] == "error")
    warns = sum(1 for i in issues if i["severity"] == "warning")
    return {"ok": errs == 0, "sceneId": scene_id, "errorCount": errs, "warningCount": warns, "issues": issues}


def _slugify_id(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(s or "").strip()).strip("_").lower() or "item"


def _read_json_file(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_file(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def list_open_feedback_pins(
    root: Path,
    film_id: Optional[str] = None,
    include_resolved: bool = False,
) -> Dict[str, Any]:
    """List scene comment pins across the workspace (optionally filtered by film_id)."""
    root = Path(root)
    scenes_dir = root / "scenes"
    target_sids: Optional[set[str]] = None
    if film_id:
        fid_slug = _slugify_id(film_id)
        fjson = root / "films" / fid_slug / "film.json"
        if not fjson.exists():
            fjson = root / "films" / f"{fid_slug}.json"
        if fjson.exists():
            fdoc = _read_json_file(fjson)
            entries = fdoc.get("clips") or fdoc.get("scenes") or []
            target_sids = {str(e.get("sceneId", "")) for e in entries if e.get("sceneId")}

    pins: List[Dict[str, Any]] = []
    if scenes_dir.exists():
        for d in sorted(scenes_dir.iterdir()):
            if not d.is_dir():
                continue
            sid = d.name
            if target_sids is not None and sid not in target_sids:
                continue
            sjson = d / "scene.json"
            if not sjson.exists():
                continue
            sc = _read_json_file(sjson)
            title = sc.get("name") or sc.get("title") or sid
            for c in sc.get("comments") or []:
                is_res = bool(c.get("resolved", False))
                if not include_resolved and is_res:
                    continue
                pins.append({
                    "sceneId": sid,
                    "sceneTitle": title,
                    "commentId": c.get("id"),
                    "text": c.get("text", ""),
                    "timeMs": c.get("timeMs", 0),
                    "pin": c.get("pin"),
                    "resolved": is_res,
                    "resolutionNote": c.get("resolutionNote"),
                    "createdAt": c.get("createdAt"),
                })
    return {
        "ok": True,
        "count": len(pins),
        "openCount": sum(1 for p in pins if not p["resolved"]),
        "pins": pins,
    }


def resolve_feedback_pin(
    root: Path,
    scene_id: str,
    comment_id: str,
    resolution_note: Optional[str] = None,
) -> Dict[str, Any]:
    """Mark a pinned scene comment resolved (and optionally attach a note)."""
    root = Path(root)
    sid_slug = _slugify_id(scene_id)
    sjson = root / "scenes" / sid_slug / "scene.json"
    if not sjson.exists():
        return {"ok": False, "error": f"Scene not found: {scene_id}"}
    sc = _read_json_file(sjson)
    comments = sc.get("comments") or []
    target = next((c for c in comments if str(c.get("id")) == str(comment_id)), None)
    if not target:
        return {"ok": False, "error": f"Comment not found: {comment_id}"}
    target["resolved"] = True
    if resolution_note is not None:
        target["resolutionNote"] = str(resolution_note)
    _write_json_file(sjson, sc)
    return {"ok": True, "sceneId": sid_slug, "comment": target}


def list_projects_summary(root: Path) -> Dict[str, Any]:
    """Group scenes by film/project and report unassigned scenes + open feedback count."""
    root = Path(root)
    films_dir = root / "films"
    scenes_dir = root / "scenes"
    scene_titles: Dict[str, str] = {}
    open_pins_by_scene: Dict[str, int] = {}

    if scenes_dir.exists():
        for d in sorted(scenes_dir.iterdir()):
            sjson = d / "scene.json"
            if d.is_dir() and sjson.exists():
                sc = _read_json_file(sjson)
                scene_titles[d.name] = sc.get("name") or sc.get("title") or d.name
                open_pins_by_scene[d.name] = sum(
                    1 for c in (sc.get("comments") or []) if not c.get("resolved", False)
                )

    assigned: set[str] = set()
    projects: List[Dict[str, Any]] = []
    if films_dir.exists():
        fpaths = sorted(films_dir.glob("*/film.json")) or sorted(films_dir.glob("*.json"))
        for fpath in fpaths:
            fdoc = _read_json_file(fpath)
            fid = fdoc.get("id") or fpath.parent.name
            sids: List[str] = []
            for entry in (fdoc.get("clips") or fdoc.get("scenes") or []):
                sid = entry.get("sceneId")
                if sid and sid not in sids:
                    sids.append(sid)
                    assigned.add(sid)
            projects.append({
                "id": fid,
                "title": fdoc.get("name") or fdoc.get("title") or fid,
                "sceneIds": sids,
                "sceneCount": len(sids),
                "openFeedbackCount": sum(open_pins_by_scene.get(s, 0) for s in sids),
            })

    unassigned = [sid for sid in sorted(scene_titles) if sid not in assigned]
    return {
        "ok": True,
        "projects": projects,
        "unassignedSceneIds": unassigned,
        "totalScenes": len(scene_titles),
    }
