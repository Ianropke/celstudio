#!/usr/bin/env python3
"""Fail-closed PreToolUse validator for *direction*.json (CelStudio v11.2.0 / CutStudio v2.8.0).

Antigravity workspace hooks fail OPEN on crash or non-zero exit code. Therefore this script wraps
ALL logic in a top-level try/except BaseException and ALWAYS exits with code 0, printing strict
protojson: {"decision": "allow"} or {"decision": "deny", "reason": "..."}.
"""

from __future__ import annotations

import fnmatch
import json
import sys
from pathlib import Path
from typing import Any

# universal_ig_2026 safe zones (1080x1920)
IG26_X_MIN, IG26_X_MAX = 0.056, 0.880
IG26_Y_MIN, IG26_Y_MAX = 0.148, 0.781
IG26_TEXT_Y_MIN, IG26_TEXT_Y_MAX = 0.547, 0.703
IG26_HOOK_Y_MIN = 0.156


def _emit(decision: str, reason: str | None = None) -> None:
    payload: dict[str, str] = {"decision": decision}
    if reason:
        payload["reason"] = reason
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _is_direction_file(raw_path: str) -> bool:
    name = Path(raw_path).name.lower()
    return fnmatch.fnmatch(name, "*direction*.json")


def _load_engine_direction():
    script_root = Path(__file__).resolve().parents[4]
    for cand in (script_root, Path.home() / "CelStudio", Path.home() / "dev" / "celstudio"):
        if (cand / "engine" / "direction.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            from engine.direction import validate_direction  # type: ignore
            return validate_direction
    raise RuntimeError("Kunne ikke finde engine/direction.py til validering.")


def _check_ratio_pair(
    container: dict[str, Any],
    ctx_label: str,
    errors: list[str],
    *,
    is_text_band: bool = False,
    is_hook: bool = False,
    check_xy: bool = False,
) -> None:
    # Support snake_case, camelCase, and normalized x/y keys on overlay_layers/transforms
    y_raw = container.get("y_ratio") if container.get("y_ratio") is not None else container.get("yRatio")
    x_raw = container.get("x_ratio") if container.get("x_ratio") is not None else container.get("xRatio")
    if check_xy:
        if x_raw is None and container.get("x") is not None:
            x_raw = container.get("x")
        if y_raw is None and container.get("y") is not None:
            y_raw = container.get("y")
    if x_raw is not None:
        x = float(x_raw)
        if x < IG26_X_MIN - 0.004 or x > IG26_X_MAX + 0.004:
            errors.append(
                f"{ctx_label}.x_ratio={x:.3f} uden for universal_ig_2026 [{IG26_X_MIN}, {IG26_X_MAX}] (60–950 px)."
            )
    if y_raw is not None:
        y = float(y_raw)
        if y < IG26_Y_MIN - 0.004 or y > IG26_Y_MAX + 0.004:
            errors.append(
                f"{ctx_label}.y_ratio={y:.3f} uden for universal_ig_2026 [{IG26_Y_MIN}, {IG26_Y_MAX}] (285–1500 px)."
            )
        elif is_text_band and (y < IG26_TEXT_Y_MIN - 0.02 or y > IG26_TEXT_Y_MAX + 0.02):
            errors.append(
                f"{ctx_label}.y_ratio={y:.3f} uden for universal_ig_2026 primær tekst-/lyrics-zone [{IG26_TEXT_Y_MIN}, {IG26_TEXT_Y_MAX}]."
            )
        elif is_hook and y < IG26_HOOK_Y_MIN - 0.004:
            errors.append(
                f"{ctx_label}.y_ratio={y:.3f} over universal_ig_2026 hook-grænse {IG26_HOOK_Y_MIN} (300 px)."
            )
    sb = container.get("safe_box")
    if isinstance(sb, list) and len(sb) == 4:
        x0, y0, x1, y1 = [float(v) for v in sb]
        if x0 < IG26_X_MIN - 0.004 or x1 > IG26_X_MAX + 0.004 or y0 < IG26_Y_MIN - 0.004 or y1 > IG26_Y_MAX + 0.004:
            errors.append(
                f"{ctx_label}.safe_box={sb} overskrider universal_ig_2026 [{IG26_X_MIN}, {IG26_Y_MIN}, {IG26_X_MAX}, {IG26_Y_MAX}]."
            )


def _check_universal_ig_2026(doc: dict[str, Any]) -> list[str]:
    aspect = str(doc.get("aspect") or "9:16")
    if aspect != "9:16":
        return []
    errors: list[str] = []

    if isinstance(doc.get("lyrics"), dict):
        _check_ratio_pair(doc["lyrics"], "lyrics", errors, is_text_band=True)

    # Check both EASE v2.0 events and legacy v1.0 shots
    shot_items: list[tuple[str, dict[str, Any]]] = []
    if isinstance(doc.get("events"), dict):
        for eid, ev in doc["events"].items():
            if isinstance(ev, dict):
                shot_items.append((f"events.{eid}", ev))
    elif isinstance(doc.get("shots"), list):
        for i, sh in enumerate(doc["shots"]):
            if isinstance(sh, dict):
                shot_items.append((f"shots[{i}]", sh))

    for label, sh in shot_items:
        for ti, tcfg in enumerate(sh.get("typography") or []):
            if not isinstance(tcfg, dict):
                continue
            tpl = str(tcfg.get("template") or "").lower()
            role = str(tcfg.get("role") or "").lower()
            is_lyrics = ("lyrics" in tpl) or (role in ("lyrics", "subtitle", "subtitles", "caption"))
            is_hook = role in ("hook", "opening_hook", "title_hook")
            _check_ratio_pair(tcfg, f"{label}.typography[{ti}]", errors, is_text_band=is_lyrics, is_hook=is_hook)
            if isinstance(tcfg.get("props"), dict):
                _check_ratio_pair(tcfg["props"], f"{label}.typography[{ti}].props", errors, is_text_band=is_lyrics, is_hook=is_hook)
        if isinstance(sh.get("blender_3d"), dict) and isinstance(sh["blender_3d"].get("params"), dict):
            _check_ratio_pair(sh["blender_3d"]["params"], f"{label}.blender_3d.params", errors)
        for ci, cspec in enumerate(sh.get("rgba_cutouts") or []):
            if isinstance(cspec, dict):
                _check_ratio_pair(cspec, f"{label}.rgba_cutouts[{ci}]", errors)
        for oi, ov in enumerate(sh.get("overlay_layers") or []):
            if not isinstance(ov, dict) or bool(ov.get("full_canvas", False)):
                continue
            _check_ratio_pair(ov, f"{label}.overlay_layers[{oi}]", errors, check_xy=True)
            for tkey in ("transform_start", "transform_end"):
                if isinstance(ov.get(tkey), dict):
                    _check_ratio_pair(ov[tkey], f"{label}.overlay_layers[{oi}].{tkey}", errors, check_xy=True)
            for ki, kf in enumerate(ov.get("keyframes") or []):
                if isinstance(kf, dict):
                    _check_ratio_pair(kf, f"{label}.overlay_layers[{oi}].keyframes[{ki}]", errors, check_xy=True)
            if isinstance(ov.get("blender_3d"), dict) and isinstance(ov["blender_3d"].get("params"), dict):
                _check_ratio_pair(ov["blender_3d"]["params"], f"{label}.overlay_layers[{oi}].blender_3d.params", errors, check_xy=True)
        for wi, wov in enumerate(sh.get("web_overlays") or []):
            if isinstance(wov, dict):
                role = str(wov.get("role") or "").lower()
                is_lyrics = ("lyrics" in str(wov.get("template") or "").lower()) or (role in ("lyrics", "subtitle", "caption"))
                _check_ratio_pair(wov, f"{label}.web_overlays[{wi}]", errors, is_text_band=is_lyrics)
                if isinstance(wov.get("props"), dict):
                    _check_ratio_pair(wov["props"], f"{label}.web_overlays[{wi}].props", errors, is_text_band=is_lyrics)

    for oi, ov in enumerate(doc.get("global_overlays") or []):
        if isinstance(ov, dict):
            role = str(ov.get("role") or "").lower()
            is_lyrics = ("lyrics" in str(ov.get("template") or "").lower()) or (role in ("lyrics", "subtitle", "caption"))
            _check_ratio_pair(ov, f"global_overlays[{oi}]", errors, is_text_band=is_lyrics)
            if isinstance(ov.get("props"), dict):
                _check_ratio_pair(ov["props"], f"global_overlays[{oi}].props", errors, is_text_band=is_lyrics)

    return errors


def _reconstruct_content(tool_name: str, args: dict[str, Any], path_str: str) -> str:
    if tool_name == "write_file":
        content = args.get("Content")
        if content is None:
            content = args.get("content")
        if not isinstance(content, str):
            raise ValueError("write_file mangler streng-indhold ('Content').")
        if args.get("Append") is True and Path(path_str).is_file():
            return Path(path_str).read_text(encoding="utf-8") + content
        return content

    if tool_name == "edit_file":
        p = Path(path_str)
        if not p.is_file():
            raise FileNotFoundError(f"edit_file målfil findes ikke: {p}")
        text = p.read_text(encoding="utf-8")
        edits = args.get("Edits")
        if isinstance(edits, list):
            for ed in edits:
                if not isinstance(ed, dict):
                    raise ValueError("edit_file.Edits skal indeholde objekter.")
                tgt = str(ed.get("Target", ""))
                rep = str(ed.get("Replacement", ""))
                if tgt not in text:
                    raise ValueError("edit_file Target findes ikke i filen.")
                text = text.replace(tgt, rep)
            return text
        tgt = args.get("Target")
        rep = args.get("Replacement")
        if not isinstance(tgt, str) or not isinstance(rep, str):
            raise ValueError("edit_file mangler Target/Replacement eller Edits.")
        if tgt not in text:
            raise ValueError("edit_file Target findes ikke i filen.")
        return text.replace(tgt, rep)

    raise ValueError(f"Ikke-understøttet hook tool: {tool_name}")


def _validate_payload(raw_stdin: str) -> tuple[str, str | None]:
    if not raw_stdin or not raw_stdin.strip():
        return "deny", "Tomt hook-input (fail-closed)."
    payload = json.loads(raw_stdin)
    if not isinstance(payload, dict):
        return "deny", "Hook-input skal være et JSON-objekt (fail-closed)."

    # Allow simulated exception tests explicitly
    if payload.get("__simulate_error__"):
        raise RuntimeError(str(payload["__simulate_error__"]))

    tc = payload.get("toolCall")
    if not isinstance(tc, dict):
        return "deny", "Hook-input mangler toolCall-objekt (fail-closed)."

    tool_name = str(tc.get("name") or "").strip().lower()
    args = tc.get("args")
    if not isinstance(args, dict):
        return "deny", "toolCall.args skal være et objekt (fail-closed)."

    if tool_name not in ("write_file", "edit_file"):
        return "allow", None

    raw_path = args.get("Path") or args.get("path") or args.get("file_path") or ""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return "allow", None
    if not _is_direction_file(raw_path):
        return "allow", None

    proposed_text = _reconstruct_content(tool_name, args, raw_path)
    doc = json.loads(proposed_text)
    if not isinstance(doc, dict):
        return "deny", "direction.json skal være et JSON-objekt."

    validate_direction = _load_engine_direction()
    validated = validate_direction(doc)
    zone_errors = _check_universal_ig_2026(doc)
    if zone_errors:
        return "deny", "universal_ig_2026 safe-zone-brud: " + " | ".join(zone_errors)
    # Also guard validated normalized doc in case defaults mutated anything
    zone_errors_norm = _check_universal_ig_2026(validated)
    if zone_errors_norm:
        return "deny", "universal_ig_2026 safe-zone-brud: " + " | ".join(zone_errors_norm)
    return "allow", None


def main() -> int:
    try:
        raw = sys.stdin.read()
        decision, reason = _validate_payload(raw)
        _emit(decision, reason)
    except BaseException as exc:
        _emit("deny", f"Fail-closed hook error: {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
