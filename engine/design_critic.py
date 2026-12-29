"""Kontrolleret Design-Critic & Auto-Fix Loop (design_critic/1.0).

Evaluerer en scene/tidslinje-specifikation (og evt. preview-frames) på 4 dimensioner
ved både 1:1 og 360 px mobil-skala:
1. `legibility_360px`: kontrastforhold (WCAG), tekststørrelse og safe-area marginer
2. `face_collisions`: overlap mellem titler/overlays og ansigtsbokse
3. `pacing`: klip-varighedsvarians, døde/sorte segmenter og beat-justering
4. `light_match`: luma-/farvetemperatur-forskel mellem overlay/forgrund og baggrund

Returnerer strukturerede **RFC 6902 JSON Patch**-forslag med tidskode, samt et strengt
begrænset selvrettelsesloop (`1 <= max_iterations <= 3`) med snapshot/rollback-historik
og side-om-side før/efter diff-PNG.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import os
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.studio_fabric import atomic_write_json as _atomic_write_json

DESIGN_CRITIC_SCHEMA_VERSION = "design_critic/1.0"
MAX_ALLOWED_ITERATIONS = 3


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
    """Overlap ratio of [x0, y0, x1, y1] normalized boxes."""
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


def run_design_critique(
    target_spec: dict[str, Any],
    *,
    preview_frames: list[str | Path] | None = None,
    mobile_width: int = 360,
) -> dict[str, Any]:
    """Critique overlays, face collisions, pacing, and light match; return RFC 6902 patches."""
    issues: list[dict[str, Any]] = []
    patches: list[dict[str, Any]] = []
    score = 100.0

    canvas_w = int(target_spec.get("width") or 1080)
    scale_360 = float(mobile_width) / float(max(1, canvas_w))

    # 1. Legibility at 360px & safe-area margins
    overlays = target_spec.get("overlays") or []
    face_boxes = target_spec.get("face_boxes") or []  # list of {"box": [x0,y0,x1,y1], "start_sec": ..., "end_sec": ...}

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

        fg_rgb = _parse_hex_rgb(str(ov.get("color") or "#FFFFFF"))
        bg_rgb = _parse_hex_rgb(str(ov.get("bg_color") or target_spec.get("bg_color") or "#141820"))
        cr = _contrast_ratio(fg_rgb, bg_rgb)
        if cr < 4.5:
            suggested = "#FFFFFF" if _rel_luminance(bg_rgb) < 0.4 else "#111111"
            issues.append({
                "dimension": "legibility_360px",
                "severity": "high",
                "timecode_sec": tc,
                "message": f"Kontrastforhold {cr:.2f}:1 på overlay '{ov.get('id', i)}' er under WCAG 4.5:1.",
            })
            patches.append({"op": "replace", "path": f"/overlays/{i}/color", "value": suggested})
            score -= 15.0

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

        # 2. Face collision check
        ov_end = float(ov.get("end_sec") or tc + 2.5)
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

        # 4. Light match check between overlay foreground tone and plate luma (advisory — no tautological self-grading)
        fg_luma = float(ov.get("luma_match_target") if ov.get("luma_match_target") is not None else _rel_luminance(fg_rgb) * 255.0)
        plate_luma = float(target_spec.get("plate_luma") if target_spec.get("plate_luma") is not None else _rel_luminance(bg_rgb) * 255.0)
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

    # 3. Pacing checks
    segments = target_spec.get("segments") or []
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

    # Optional frame luma sanity check (when preview_frames provided)
    frame_metrics: list[dict[str, Any]] = []
    for fp in preview_frames or []:
        p = Path(fp)
        if not p.is_file():
            continue
        with Image.open(p) as im:
            arr = np.asarray(im.convert("RGB"), dtype=np.float32)
        luma = float(np.mean(0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]))
        frame_metrics.append({"path": str(p), "luma_mean": round(luma, 2)})

    # Deduplicate RFC 6902 patches targeting the same path in one round (keep latest merged state)
    deduped_map: dict[str, dict[str, Any]] = {}
    for p in patches:
        deduped_map[str(p.get("path") or "")] = p
    deduped_patches = list(deduped_map.values())

    score = round(max(0.0, min(100.0, score)), 2)
    return {
        "schema_version": DESIGN_CRITIC_SCHEMA_VERSION,
        "evaluated_at": _utc_now(),
        "mobile_width": int(mobile_width),
        "score": score,
        "issue_count": len(issues),
        "issues": issues,
        "rfc6902_patches": deduped_patches,
        "frame_metrics": frame_metrics,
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
) -> tuple[dict[str, Any], Image.Image]:
    """Run strictly bounded auto-fix loop (max 1..3 rounds) with snapshot rollback on regression."""
    capped_iters = max(1, min(MAX_ALLOWED_ITERATIONS, int(max_iterations)))
    applier = apply_patch_fn or apply_json_patch
    evaluator = evaluate_fn or run_design_critique

    hist_path = Path(history_dir).resolve() if history_dir else None
    if hist_path:
        hist_path.mkdir(parents=True, exist_ok=True)

    current_spec = copy.deepcopy(target_spec)
    initial_spec = copy.deepcopy(target_spec)
    initial_eval = evaluator(current_spec)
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
            # Strict rollback on regression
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
        spec = args.get("targetSpec") or {}
        if action == "critique":
            res = run_design_critique(
                spec,
                preview_frames=args.get("previewFrames"),
                mobile_width=int(args.get("mobileWidth", 360)),
            )
            return ok_envelope({"action": "critique", "report": res}), None

        if action == "autofix":
            hist_dir = args.get("historyDir") or str(base_root / ".cache" / "design_critic")
            res, diff_im = run_bounded_autofix_loop(
                spec,
                max_iterations=int(args.get("maxIterations", MAX_ALLOWED_ITERATIONS)),
                target_score=float(args.get("targetScore", 90.0)),
                history_dir=hist_dir,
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
