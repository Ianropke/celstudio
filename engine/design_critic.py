"""Kontrolleret Design-Critic & Auto-Fix Loop (design_critic/1.0).

Evaluerer en rigtig tidslinje/scene-specifikation (og evt. renderede preview-frames) på:
1. `legibility_360px`: tekststørrelse ved mobilskala, WCAG-kontrast (målt direkte mod frame-pixels
   når `preview_frames` er angivet) og safe-area marginer
2. `reading_time`: tilstrækkelig læsetid (`max(1.2, ord/3.0)` sek.) pr. tekst-overlay/title_card
3. `face_collisions`: overlap mellem titler/overlays og ansigtsbokse (manuelt eller via Apple Vision)
4. `pacing`: klip-varighedsvarians og alt for korte/lange segmenter
5. `light_match`: rådgivende luma-match mellem forgrund og baggrund

Ukendt eller tomt input rejser altid `StudioToolError("INVALID_ARGUMENTS")` — aldrig 100 point.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.studio_fabric import atomic_write_json as _atomic_write_json

DESIGN_CRITIC_SCHEMA_VERSION = "design_critic/1.0"
MAX_ALLOWED_ITERATIONS = 3
_EVALUABLE_KEYS = (
    "overlays",
    "segments",
    "v1_segments",
    "v2_titles",
    "title_cards",
    "v2_optical_titles",
    "v2_overlays",
    "overlay_layers",
    "layers",
)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _load_font(size: int = 14) -> ImageFont.ImageFont:
    for p in (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size=max(10, int(size)))
            except Exception:
                pass
    return ImageFont.load_default()


def _parse_hex_rgb(val: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def _rel_luminance(rgb: tuple[int, int, int]) -> float:
    def _lin(c: int) -> float:
        x = max(0.0, min(1.0, float(c) / 255.0))
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])


def _contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = _rel_luminance(fg)
    l2 = _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _iou(box_a: list[float], box_b: list[float]) -> float:
    """Overlap ratio of [x0, y0, x1, y1] normalized boxes relative to box_a area."""
    ax0, ay0, ax1, ay1 = box_a
    bx0, by0, bx1, by1 = box_b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1e-6, (ax1 - ax0) * (ay1 - ay0))
    return inter / area_a


def _position_to_box(pos: Any, default_y: tuple[float, float] = (0.76, 0.90)) -> list[float]:
    p = str(pos or "").strip().lower()
    if p == "top":
        return [0.08, 0.08, 0.92, 0.24]
    if p in ("center", "middle"):
        return [0.08, 0.40, 0.92, 0.60]
    if p == "bottom":
        return [0.08, 0.74, 0.92, 0.90]
    return [0.08, default_y[0], 0.92, default_y[1]]


def _normalize_target_spec(raw_spec: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Normalize canonical critic specs, CutStudio Timeline dicts, and CelStudio scene.json dicts."""
    if any(raw_spec.get(k) for k in ("overlays", "segments")):
        return raw_spec, "design_critic"

    norm: dict[str, Any] = {
        "width": int(raw_spec.get("width") or 1080),
        "height": int(raw_spec.get("height") or 1920),
        "bg_color": raw_spec.get("bg_color") or "#141820",
        "overlays": [],
        "segments": [],
        "face_boxes": list(raw_spec.get("face_boxes") or []),
    }
    w = float(max(1, norm["width"]))
    h = float(max(1, norm["height"]))

    # CutStudio Timeline format
    if any(raw_spec.get(k) for k in ("v1_segments", "v2_titles", "title_cards", "v2_optical_titles", "v2_overlays")):
        for si, seg in enumerate(raw_spec.get("v1_segments") or []):
            if not isinstance(seg, dict):
                continue
            spd = max(0.1, float(seg.get("speed") or 1.0))
            dur = max(0.0, (float(seg.get("out_sec") or 0.0) - float(seg.get("in_sec") or 0.0)) / spd)
            norm["segments"].append({"id": seg.get("id") or f"seg_{si}", "duration_sec": round(dur, 3)})

        for ti, card in enumerate([*(raw_spec.get("v2_titles") or []), *(raw_spec.get("title_cards") or [])]):
            if not isinstance(card, dict):
                continue
            st = float(card.get("start_sec") or 0.0)
            dur = float(card.get("duration_sec") or 0.0)
            txt = " ".join(x for x in (str(card.get("title") or "").strip(), str(card.get("subtitle") or "").strip()) if x)
            norm["overlays"].append({
                "id": card.get("id") or f"title_{ti}",
                "text": txt,
                "start_sec": st,
                "end_sec": st + max(0.0, dur),
                "font_size": float(card.get("title_size") or card.get("font_size") or 54.0),
                "color": str(card.get("text_color") or card.get("color") or "#FFFFFF"),
                "bg_color": str(card.get("bg_color") or norm["bg_color"]),
                "box": card.get("box") if isinstance(card.get("box"), list) else _position_to_box(card.get("position")),
            })

        for oi, ot in enumerate(raw_spec.get("v2_optical_titles") or []):
            if not isinstance(ot, dict):
                continue
            st = float(ot.get("start_sec") or 0.0)
            dur = float(ot.get("duration_sec") or 0.0)
            txt = " ".join(x for x in (str(ot.get("line1") or "").strip(), str(ot.get("line2") or "").strip(), str(ot.get("text") or "").strip()) if x)
            yn = float(ot.get("y_norm") if ot.get("y_norm") is not None else 0.48)
            norm["overlays"].append({
                "id": ot.get("id") or f"optical_{oi}",
                "text": txt,
                "start_sec": st,
                "end_sec": st + max(0.0, dur),
                "font_size": float(ot.get("font_size") or 56.0),
                "color": str(ot.get("text_color") or ot.get("color") or "#F5EFE2"),
                "bg_color": str(ot.get("bg_color") or norm["bg_color"]),
                "box": [0.08, max(0.06, yn - 0.10), 0.92, min(0.94, yn + 0.10)],
            })

        for wi, ov in enumerate(raw_spec.get("v2_overlays") or []):
            if not isinstance(ov, dict):
                continue
            st = float(ov.get("start_sec") or 0.0)
            dur = float(ov.get("duration_sec") or 0.0)
            props = ov.get("props") if isinstance(ov.get("props"), dict) else {}
            txt = " ".join(x for x in (str(props.get("title") or "").strip(), str(props.get("text") or "").strip()) if x)
            sb = ov.get("safe_box")
            if isinstance(sb, list) and len(sb) == 4:
                box = [sb[0] / w, sb[1] / h, sb[2] / w, sb[3] / h]
            else:
                box = [0.08, 0.72, 0.92, 0.90]
            norm["overlays"].append({
                "id": ov.get("id") or f"overlay_{wi}",
                "text": txt,
                "start_sec": st,
                "end_sec": st + max(0.0, dur),
                "font_size": float(props.get("fontSize") or props.get("font_size") or 48.0),
                "color": str(props.get("color") or "#FFFFFF"),
                "bg_color": str(props.get("bgColor") or norm["bg_color"]),
                "box": box,
            })
        return norm, "cutstudio_timeline"

    # CelStudio scene.json or generic layers/overlay_layers format
    scene_layers = list(raw_spec.get("layers") or []) + list(raw_spec.get("overlay_layers") or [])
    dur_ms = float(raw_spec.get("durationMs") or 0.0)
    if dur_ms > 0.0:
        norm["segments"].append({"id": str(raw_spec.get("id") or "scene_0"), "duration_sec": round(dur_ms / 1000.0, 3)})

    for li, lay in enumerate(scene_layers):
        if not isinstance(lay, dict):
            continue
        props = lay.get("props") if isinstance(lay.get("props"), dict) else {}
        txt = str(lay.get("text") or props.get("text") or props.get("title") or "").strip()
        ltype = str(lay.get("type") or "").strip().lower()
        if not txt and ltype not in ("text", "title", "bubble", "speech_bubble", "kinetic_type", "overlay"):
            continue
        t0 = float(lay.get("inMs") if lay.get("inMs") is not None else (float(lay.get("start_sec") or 0.0) * 1000.0)) / 1000.0
        if lay.get("outMs") is not None:
            t1 = float(lay["outMs"]) / 1000.0
        elif lay.get("duration_sec") is not None:
            t1 = t0 + float(lay["duration_sec"])
        elif dur_ms > 0.0:
            t1 = dur_ms / 1000.0
        else:
            t1 = t0 + 2.5
        xn = float(lay.get("xNorm") if lay.get("xNorm") is not None else (props.get("xNorm") if props.get("xNorm") is not None else 0.5))
        yn = float(lay.get("yNorm") if lay.get("yNorm") is not None else (props.get("yNorm") if props.get("yNorm") is not None else 0.5))
        box = lay.get("box") if isinstance(lay.get("box"), list) else [
            max(0.05, xn - 0.35),
            max(0.06, yn - 0.08),
            min(0.95, xn + 0.35),
            min(0.94, yn + 0.08),
        ]
        norm["overlays"].append({
            "id": lay.get("id") or f"layer_{li}",
            "text": txt,
            "start_sec": t0,
            "end_sec": t1,
            "font_size": float(lay.get("fontSize") or props.get("fontSize") or lay.get("font_size") or 48.0),
            "color": str(lay.get("color") or props.get("color") or "#FFFFFF"),
            "bg_color": str(lay.get("bgColor") or props.get("bgColor") or norm["bg_color"]),
            "box": box,
        })
    return norm, "celstudio_scene"


def apply_json_patch(doc: dict[str, Any], ops: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply a safe subset of RFC 6902 JSON Patch (`replace`, `add`, `remove`) on a deep copy."""
    out = copy.deepcopy(doc)
    for op_obj in ops:
        op = str(op_obj.get("op") or "").lower()
        path_str = str(op_obj.get("path") or "")
        if not path_str.startswith("/"):
            raise StudioToolError("INVALID_ARGUMENTS", f"RFC 6902 path skal starte med '/': {path_str}")
        tokens = [t.replace("~1", "/").replace("~0", "~") for t in path_str.lstrip("/").split("/")]
        parent: Any = out
        for tok in tokens[:-1]:
            if isinstance(parent, list):
                parent = parent[int(tok)]
            elif isinstance(parent, dict):
                if tok not in parent and op == "add":
                    parent[tok] = {}
                parent = parent[tok]
            else:
                raise StudioToolError("INVALID_ARGUMENTS", f"Ugyldig RFC 6902 sti: {path_str}")
        leaf = tokens[-1]
        if op in ("replace", "add"):
            if isinstance(parent, list):
                if op == "add" and leaf == "-":
                    parent.append(copy.deepcopy(op_obj.get("value")))
                else:
                    idx = int(leaf)
                    if op == "replace":
                        if not (0 <= idx < len(parent)):
                            raise StudioToolError("INVALID_ARGUMENTS", f"RFC 6902 replace index uden for rækkevidde: {path_str}")
                        parent[idx] = copy.deepcopy(op_obj.get("value"))
                    else:
                        parent.insert(idx, copy.deepcopy(op_obj.get("value")))
            elif isinstance(parent, dict):
                if op == "replace" and leaf not in parent:
                    raise StudioToolError("INVALID_ARGUMENTS", f"RFC 6902 replace kræver eksisterende nøgle: {path_str}")
                parent[leaf] = copy.deepcopy(op_obj.get("value"))
        elif op == "remove":
            if isinstance(parent, list):
                parent.pop(int(leaf))
            elif isinstance(parent, dict) and leaf in parent:
                del parent[leaf]
        else:
            raise StudioToolError("INVALID_ARGUMENTS", f"Ikke-understøttet RFC 6902 op: {op}")
    return out


def _detect_faces_from_frames(frame_paths: list[Path]) -> list[dict[str, Any]]:
    """Optional Apple Vision face detection when running inside CutStudio on macOS."""
    try:
        from cutstudio.vision_faces import detect_faces_in_images  # type: ignore[import-not-found]
    except Exception:
        return []
    try:
        res = detect_faces_in_images(frame_paths)
        if res.get("backend") != "apple_vision_faces" or res.get("isFallback"):
            return []
        boxes: list[dict[str, Any]] = []
        for item in res.get("results") or []:
            for fb in item.get("faces") or []:
                b = fb.get("box")
                if isinstance(b, list) and len(b) == 4:
                    boxes.append({"box": b, "start_sec": 0.0, "end_sec": 9999.0, "source": "apple_vision_faces"})
        return boxes
    except Exception:
        return []


def run_design_critique(
    target_spec: dict[str, Any],
    *,
    preview_frames: list[str | Path] | None = None,
    mobile_width: int = 360,
) -> dict[str, Any]:
    """Critique overlays, reading time, contrast on rendered frames, face collisions, pacing, and light match."""
    if not isinstance(target_spec, dict):
        raise StudioToolError("INVALID_ARGUMENTS", "targetSpec skal være et JSON-objekt.")

    valid_frame_paths = [Path(fp) for fp in (preview_frames or []) if fp and Path(fp).is_file()]
    has_evaluable_content = any(bool(target_spec.get(k)) for k in _EVALUABLE_KEYS)
    if not has_evaluable_content and not valid_frame_paths:
        raise StudioToolError(
            "INVALID_ARGUMENTS",
            "targetSpec er tomt eller indeholder ingen kendte tidslinje-/overlay-felter eller gyldige previewFrames.",
        )

    spec, source_format = _normalize_target_spec(target_spec)
    issues: list[dict[str, Any]] = []
    patches: list[dict[str, Any]] = []
    score = 100.0

    canvas_w = int(spec.get("width") or 1080)
    scale_360 = float(mobile_width) / float(max(1, canvas_w))

    # Load rendered preview frames once for pixel-level contrast & Vision face detection
    frame_arrays: list[np.ndarray] = []
    frame_metrics: list[dict[str, Any]] = []
    for p in valid_frame_paths:
        with Image.open(p) as im:
            arr = np.asarray(im.convert("RGB"), dtype=np.float32)
        frame_arrays.append(arr)
        luma = float(np.mean(0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]))
        frame_metrics.append({"path": str(p), "luma_mean": round(luma, 2)})

    overlays = spec.get("overlays") or []
    face_boxes = list(spec.get("face_boxes") or [])
    if not face_boxes and valid_frame_paths:
        face_boxes = _detect_faces_from_frames(valid_frame_paths)

    for i, ov in enumerate(overlays):
        tc = float(ov.get("start_sec") or 0.0)
        font_px = float(ov.get("font_size") or 48.0)
        eff_360_px = font_px * scale_360
        if eff_360_px < 12.0:
            new_font = math.ceil(13.0 / max(0.05, scale_360))
            issues.append({
                "dimension": "legibility_360px",
                "severity": "high",
                "timecode_sec": tc,
                "message": f"Overlay '{ov.get('id', i)}' er kun {eff_360_px:.1f}px høj ved {mobile_width}px mobilbredde.",
            })
            patches.append({"op": "replace", "path": f"/overlays/{i}/font_size", "value": new_font})
            score -= 14.0

        box_raw = ov.get("box")
        if box_raw is None:
            box = [0.1, 0.78, 0.9, 0.90]
        elif isinstance(box_raw, (list, tuple)) and len(box_raw) == 4:
            try:
                box = [float(v) for v in box_raw]
            except (TypeError, ValueError) as exc:
                raise StudioToolError("INVALID_ARGUMENTS", f"Overlay '{ov.get('id', i)}' box skal indeholde 4 tal.") from exc
        else:
            raise StudioToolError("INVALID_ARGUMENTS", f"Overlay '{ov.get('id', i)}' box skal have præcis 4 koordinater [x0,y0,x1,y1].")

        fg_rgb = _parse_hex_rgb(str(ov.get("color") or "#FFFFFF"))
        measured_from_frame = False
        if frame_arrays:
            sel_idx = min(len(frame_arrays) - 1, i)
            if len(frame_arrays) > 1 and float(frame_metrics[sel_idx]["luma_mean"]) < 12.0:
                sel_idx = max(range(len(frame_metrics)), key=lambda idx: float(frame_metrics[idx]["luma_mean"]))
            fr = frame_arrays[sel_idx]
            fh, fw, _ = fr.shape
            px0 = max(0, min(fw - 1, int(box[0] * fw)))
            px1 = max(px0 + 1, min(fw, int(box[2] * fw)))
            py0 = max(0, min(fh - 1, int(box[1] * fh)))
            py1 = max(py0 + 1, min(fh, int(box[3] * fh)))
            region = fr[py0:py1, px0:px1]
            bg_rgb = tuple(int(round(float(v))) for v in np.median(region.reshape(-1, 3), axis=0))  # type: ignore[assignment]
            measured_from_frame = True
        else:
            bg_rgb = _parse_hex_rgb(str(ov.get("bg_color") or spec.get("bg_color") or "#141820"))

        cr = _contrast_ratio(fg_rgb, bg_rgb)
        if cr < 4.5:
            suggested = "#FFFFFF" if _rel_luminance(bg_rgb) < 0.4 else "#111111"
            src_note = " (målt mod renderet frame)" if measured_from_frame else ""
            issues.append({
                "dimension": "legibility_360px",
                "severity": "high",
                "timecode_sec": tc,
                "measured_from_frame": measured_from_frame,
                "message": f"Kontrastforhold {cr:.2f}:1 på overlay '{ov.get('id', i)}'{src_note} er under WCAG 4.5:1.",
            })
            patches.append({"op": "replace", "path": f"/overlays/{i}/color", "value": suggested})
            score -= 15.0

        # Reading time check for overlays with text & duration
        txt_val = str(ov.get("text") or "").strip()
        ov_end = float(ov.get("end_sec")) if ov.get("end_sec") is not None else (
            tc + float(ov["duration_sec"]) if ov.get("duration_sec") is not None else tc + 2.5
        )
        if txt_val and (ov.get("end_sec") is not None or ov.get("duration_sec") is not None):
            ov_dur = max(0.0, ov_end - tc)
            words = len(txt_val.split())
            min_read_sec = max(1.2, round(words / 3.0, 2))
            if 0.0 < ov_dur < min_read_sec:
                issues.append({
                    "dimension": "reading_time",
                    "severity": "medium",
                    "timecode_sec": tc,
                    "message": f"Læsetid {ov_dur:.2f}s for overlay '{ov.get('id', i)}' ({words} ord) er under minimum {min_read_sec:.2f}s.",
                })
                patches.append({"op": "replace", "path": f"/overlays/{i}/end_sec", "value": round(tc + min_read_sec, 2)})
                score -= 10.0

        if box[1] < 0.06 or box[3] > 0.94 or box[0] < 0.04 or box[2] > 0.96:
            new_box = [
                round(max(0.05, min(0.85, float(box[0]))), 3),
                round(max(0.08, min(0.82, float(box[1]))), 3),
                round(max(0.15, min(0.95, float(box[2]))), 3),
                round(max(0.14, min(0.92, float(box[3]))), 3),
            ]
            issues.append({
                "dimension": "legibility_360px",
                "severity": "medium",
                "timecode_sec": tc,
                "message": f"Overlay '{ov.get('id', i)}' bryder mobil safe-area marginer.",
            })
            patches.append({"op": "replace", "path": f"/overlays/{i}/box", "value": new_box})
            score -= 8.0
            box = new_box

        # Face collision check (manual face_boxes or Apple Vision detections from preview frames)
        for fb in face_boxes:
            fb_box = fb.get("box")
            if not fb_box or len(fb_box) != 4:
                continue
            fs = float(fb.get("start_sec") or 0.0)
            fe = float(fb.get("end_sec") or 9999.0)
            if ov_end < fs or tc > fe:
                continue
            overlap = _iou(box, fb_box)
            if overlap > 0.08:
                bh = max(0.08, box[3] - box[1])
                new_y0 = 0.78 if fb_box[3] < 0.72 else 0.08
                new_y1 = min(0.92, new_y0 + bh)
                issues.append({
                    "dimension": "face_collisions",
                    "severity": "high",
                    "timecode_sec": tc,
                    "message": f"Overlay '{ov.get('id', i)}' overlapper ansigtsregion ({overlap * 100:.0f}%).",
                })
                patches.append({
                    "op": "replace",
                    "path": f"/overlays/{i}/box",
                    "value": [round(float(box[0]), 3), round(new_y0, 3), round(float(box[2]), 3), round(new_y1, 3)],
                })
                score -= 18.0
                break

        # Advisory light match check
        fg_luma = float(ov.get("luma_match_target") if ov.get("luma_match_target") is not None else _rel_luminance(fg_rgb) * 255.0)
        plate_luma = float(spec.get("plate_luma") if spec.get("plate_luma") is not None else _rel_luminance(bg_rgb) * 255.0)
        if ov.get("requires_light_match"):
            delta = abs(fg_luma - plate_luma)
            if delta > 40.0:
                issues.append({
                    "dimension": "light_match",
                    "severity": "medium",
                    "timecode_sec": tc,
                    "message": f"Lysmatch-delta {delta:.1f} på lag '{ov.get('id', i)}' overstiger tærskel 40.0 (anbefaling: justér visuel farve/opacity).",
                    "advisory": True,
                })
                suggested_fg = "#EFEAE0" if plate_luma < 128.0 else "#181A20"
                if "color" in ov:
                    patches.append({"op": "replace", "path": f"/overlays/{i}/color", "value": suggested_fg})
                score -= 10.0

    # Pacing checks
    segments = spec.get("segments") or []
    t_cursor = 0.0
    for si, seg in enumerate(segments):
        dur = float(seg.get("duration_sec") or 0.0)
        if dur > 8.0:
            issues.append({
                "dimension": "pacing",
                "severity": "medium",
                "timecode_sec": round(t_cursor, 2),
                "message": f"Segment '{seg.get('id', si)}' varer {dur:.1f}s (langsomt tempo > 8.0s).",
            })
            patches.append({"op": "replace", "path": f"/segments/{si}/duration_sec", "value": 6.0})
            score -= 8.0
        elif 0.0 < dur < 0.35:
            issues.append({
                "dimension": "pacing",
                "severity": "medium",
                "timecode_sec": round(t_cursor, 2),
                "message": f"Segment '{seg.get('id', si)}' er meget kort ({dur:.2f}s < 0.35s).",
            })
            patches.append({"op": "replace", "path": f"/segments/{si}/duration_sec", "value": 0.5})
            score -= 6.0
        t_cursor += max(0.0, dur)

    deduped_map: dict[str, dict[str, Any]] = {}
    for p in patches:
        deduped_map[str(p.get("path") or "")] = p
    deduped_patches = list(deduped_map.values())

    score = round(max(0.0, min(100.0, score)), 2)
    return {
        "schema_version": DESIGN_CRITIC_SCHEMA_VERSION,
        "source_format": source_format,
        "evaluated_at": _utc_now(),
        "mobile_width": int(mobile_width),
        "score": score,
        "issue_count": len(issues),
        "issues": issues,
        "rfc6902_patches": deduped_patches,
        "frame_metrics": frame_metrics,
        "frames_sampled": len(frame_arrays),
        "face_box_count": len(face_boxes),
    }


def _render_spec_card(spec: dict[str, Any], score: float, label: str, size: tuple[int, int] = (360, 420)) -> Image.Image:
    w, h = size
    bg = _parse_hex_rgb(str(spec.get("bg_color") or "#141820"))
    im = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(im)
    f_hdr = _load_font(14)
    f_txt = _load_font(12)

    draw.rectangle([0, 0, w, 34], fill=(16, 18, 24))
    draw.text((10, 9), f"{label} | score={score:.1f}", fill=(240, 232, 200), font=f_hdr)

    for fb in spec.get("face_boxes") or []:
        b = fb.get("box")
        if b and len(b) == 4:
            draw.rectangle([b[0] * w, 34 + b[1] * (h - 34), b[2] * w, 34 + b[3] * (h - 34)], outline=(80, 220, 140), width=2)
            draw.text((b[0] * w + 4, 34 + b[1] * (h - 34) + 2), "FACE", fill=(80, 220, 140), font=f_txt)

    for ov in spec.get("overlays") or []:
        b = ov.get("box") or [0.1, 0.78, 0.9, 0.90]
        fg = _parse_hex_rgb(str(ov.get("color") or "#FFFFFF"))
        x0, y0 = b[0] * w, 34 + b[1] * (h - 34)
        x1, y1 = b[2] * w, 34 + b[3] * (h - 34)
        draw.rectangle([x0, y0, x1, y1], outline=fg, width=2)
        txt = str(ov.get("text") or ov.get("id") or "Title")[:28]
        draw.text((x0 + 6, y0 + 6), txt, fill=fg, font=f_txt)
    return im


def build_before_after_diff_png(
    before_spec: dict[str, Any],
    before_score: float,
    after_spec: dict[str, Any],
    after_score: float,
) -> Image.Image:
    left = _render_spec_card(before_spec, before_score, "BEFORE")
    right = _render_spec_card(after_spec, after_score, "AFTER")
    pad = 12
    canvas = Image.new("RGB", (left.width + right.width + 3 * pad, left.height + 2 * pad), (24, 26, 32))
    canvas.paste(left, (pad, pad))
    canvas.paste(right, (left.width + 2 * pad, pad))
    return canvas


def run_bounded_autofix_loop(
    target_spec: dict[str, Any],
    *,
    apply_patch_fn: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]] | None = None,
    evaluate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    max_iterations: int = MAX_ALLOWED_ITERATIONS,
    target_score: float = 90.0,
    history_dir: str | Path | None = None,
    preview_frames: list[str | Path] | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Run strictly bounded auto-fix loop (max 1..3 rounds) with snapshot rollback on regression."""
    capped_iters = max(1, min(MAX_ALLOWED_ITERATIONS, int(max_iterations)))
    applier = apply_patch_fn or apply_json_patch
    evaluator = evaluate_fn or (lambda s: run_design_critique(s, preview_frames=preview_frames))

    hist_path = Path(history_dir).resolve() if history_dir else None
    if hist_path:
        hist_path.mkdir(parents=True, exist_ok=True)

    current_spec = copy.deepcopy(target_spec)
    initial_spec = copy.deepcopy(target_spec)
    initial_eval = evaluator(current_spec)
    if evaluate_fn is None and initial_eval.get("source_format") in ("cutstudio_timeline", "celstudio_scene"):
        current_spec, _ = _normalize_target_spec(current_spec)
        initial_spec = copy.deepcopy(current_spec)
    best_spec = copy.deepcopy(current_spec)
    best_eval = initial_eval

    history: list[dict[str, Any]] = [{
        "round": 0,
        "score": initial_eval["score"],
        "issue_count": initial_eval["issue_count"],
        "applied_patches": [],
        "rolled_back": False,
    }]
    if hist_path:
        _atomic_write_json(hist_path / "round_0.json", {"round": 0, "spec": current_spec, "eval": initial_eval})

    stop_reason = "max_iterations_reached"
    cur_eval = initial_eval

    for r in range(1, capped_iters + 1):
        if cur_eval["score"] >= float(target_score):
            stop_reason = "target_score_reached"
            break
        patches = list(cur_eval.get("rfc6902_patches") or [])
        if not patches:
            stop_reason = "no_patches_proposed"
            break

        cand_spec = applier(current_spec, patches)
        cand_eval = evaluator(cand_spec)

        if cand_eval["score"] < cur_eval["score"]:
            history.append({
                "round": r,
                "score": cand_eval["score"],
                "issue_count": cand_eval["issue_count"],
                "applied_patches": patches,
                "rolled_back": True,
            })
            if hist_path:
                _atomic_write_json(hist_path / f"round_{r}_rolled_back.json", {"round": r, "spec": cand_spec, "eval": cand_eval})
            current_spec = copy.deepcopy(best_spec)
            cur_eval = best_eval
            stop_reason = "rollback_on_regression"
            break

        current_spec = cand_spec
        cur_eval = cand_eval
        if cur_eval["score"] >= best_eval["score"]:
            best_spec = copy.deepcopy(current_spec)
            best_eval = cur_eval

        history.append({
            "round": r,
            "score": cur_eval["score"],
            "issue_count": cur_eval["issue_count"],
            "applied_patches": patches,
            "rolled_back": False,
        })
        if hist_path:
            _atomic_write_json(hist_path / f"round_{r}.json", {"round": r, "spec": current_spec, "eval": cur_eval})

        if cur_eval["score"] >= float(target_score):
            stop_reason = "target_score_reached"
            break

    diff_png = build_before_after_diff_png(initial_spec, initial_eval["score"], best_spec, best_eval["score"])
    if hist_path:
        diff_png.save(hist_path / "before_after_diff.png")

    result = {
        "schema_version": DESIGN_CRITIC_SCHEMA_VERSION,
        "max_iterations": capped_iters,
        "rounds_executed": max(0, len(history) - 1),
        "stop_reason": stop_reason,
        "initial_score": initial_eval["score"],
        "final_score": best_eval["score"],
        "final_spec": best_spec,
        "final_eval": best_eval,
        "rollback_history": history,
        "diff_png_path": str(hist_path / "before_after_diff.png") if hist_path else None,
    }
    return result, diff_png


def mcp_design_critic(args: dict[str, Any], *, root: str | Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    """Unified MCP dispatcher for `design_critic`."""
    action = str(args.get("action") or "critique").strip().lower()
    try:
        base_root = Path(root) if root else Path.cwd()
        spec = args.get("targetSpec")
        if action == "critique":
            res = run_design_critique(
                spec if spec is not None else {},
                preview_frames=args.get("previewFrames"),
                mobile_width=int(args.get("mobileWidth", 360)),
            )
            return ok_envelope({"action": "critique", "report": res}), None

        if action == "autofix":
            hist_dir = args.get("historyDir") or str(base_root / ".cache" / "design_critic")
            res, diff_im = run_bounded_autofix_loop(
                spec if spec is not None else {},
                max_iterations=int(args.get("maxIterations", MAX_ALLOWED_ITERATIONS)),
                target_score=float(args.get("targetScore", 90.0)),
                history_dir=hist_dir,
                preview_frames=args.get("previewFrames"),
            )
            return ok_envelope({"action": "autofix", "result": res}), diff_im

        if action == "rollback":
            hist_dir = Path(args.get("historyDir") or base_root / ".cache" / "design_critic").resolve()
            rnd = int(args.get("round", 0))
            snap = hist_dir / f"round_{rnd}.json"
            if not snap.is_file():
                raise StudioToolError("HISTORY_ENTRY_NOT_FOUND", f"Snapshot round_{rnd}.json findes ikke i {hist_dir}")
            data = json.loads(snap.read_text(encoding="utf-8"))
            return ok_envelope({"action": "rollback", "snapshot": data}), None

        return err_envelope("INVALID_ARGUMENTS", f"Ukendt design_critic action: {action}"), None
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
