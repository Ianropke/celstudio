"""CelStudio Resumable Draft Pipeline ("Fra materiale til udkast").

Turns a folder of photos/videos + optional song into 1–3 distinct proxy film
drafts in one command, with atomic resumable state (`draft_state.json`) and
automatic post-render QA self-checks.

Steps:
  1. preflight       — verify local tools (FFmpeg, packages, disk)
  2. scout           — read-only media scouting, dedup & sharpness ranking
  3. audio           — optional beat/section analysis when audio_path is given
  4. build_variants  — build 1–3 blueprint variants (resumable per variant)
  5. render_proxies  — render proxy/master MP4s (resumable per variant, 8 GB RAM safe)
  6. qa_check        — deterministic post-render QA per rendered MP4
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from engine.beats import analyze_music_sections
from engine.blueprints import BLUEPRINTS, build_film_from_blueprint
from engine.photo_scout import scout_photo_inbox
from engine.preflight import run_preflight
from engine.preview import render_film_mp4
from engine.render_qa import run_render_qa
from engine.studio_fabric import atomic_write_json, slugify_id, utc_now_iso

DRAFT_SCHEMA = "celstudio_draft_run/1.0"
DRAFT_STEPS = ("preflight", "scout", "audio", "build_variants", "render_proxies", "qa_check")
DEFAULT_VARIANTS = ("travel_watercolor", "comic_reel")


def _state_path(root: Path, draft_id: str) -> Path:
    return root / "films" / "_drafts" / slugify_id(draft_id) / "draft_state.json"


def _compute_input_fingerprint(
    *,
    media_dir: str | Path | None,
    media_paths: list[str] | None,
    audio_path: str | Path | None,
    aspect: str,
    fps: int,
    max_clips: int,
) -> str:
    payload = {
        "media_dir": str(Path(media_dir).expanduser().resolve()) if media_dir else None,
        "media_paths": [str(Path(p).expanduser().resolve()) for p in (media_paths or [])],
        "audio_path": str(Path(audio_path).expanduser().resolve()) if audio_path else None,
        "aspect": str(aspect),
        "fps": int(fps),
        "max_clips": int(max_clips),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _fresh_state(draft_id: str, variants: list[str], render_profile: str, input_fingerprint: str = "") -> dict[str, Any]:
    return {
        "schema": DRAFT_SCHEMA,
        "draft_id": draft_id,
        "render_profile": render_profile,
        "input_fingerprint": input_fingerprint,
        "variants": list(variants),
        "status": "new",
        "runs": 0,
        "steps": {s: {"status": "pending"} for s in DRAFT_STEPS},
        "selected_media": [],
        "variant_results": {v: {} for v in variants},
    }


def _load_state(
    path: Path,
    draft_id: str,
    variants: list[str],
    render_profile: str,
    input_fingerprint: str = "",
) -> dict[str, Any]:
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        prev_fp = data.get("input_fingerprint") or ""
        if input_fingerprint and prev_fp and prev_fp != input_fingerprint:
            raise ValueError(
                f"Draft '{draft_id}' input changed (fingerprint {prev_fp} != {input_fingerprint}); re-run with resume=False."
            )
        if input_fingerprint and not prev_fp:
            data["input_fingerprint"] = input_fingerprint
        # Ensure any newly requested variants exist in state map
        vr = data.setdefault("variant_results", {})
        for v in variants:
            vr.setdefault(v, {})
        data["variants"] = list(variants)
        data["render_profile"] = render_profile
        return data
    return _fresh_state(draft_id, variants, render_profile, input_fingerprint=input_fingerprint)


def _save_state(path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now_iso()
    atomic_write_json(path, state)


def draft_pipeline_status(root: str | Path, draft_id: str) -> dict[str, Any]:
    """Return current saved state for a draft pipeline run."""
    root_p = Path(root).expanduser().resolve()
    did = slugify_id(draft_id)
    path = _state_path(root_p, did)
    if not path.is_file():
        return {"ok": False, "draft_id": did, "status": "not_found", "state_path": str(path)}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"ok": True, "state_path": str(path), **data}


def _select_media_from_scout(manifest: dict[str, Any], max_clips: int) -> list[str]:
    items = list(manifest.get("items") or [])
    non_dups = [it for it in items if not it.get("duplicateOf")]
    pool = non_dups if non_dups else items
    sharp = [it for it in pool if not it.get("isBlurry")]
    chosen = sharp if len(sharp) >= min(2, len(pool)) else pool
    # Preserve chronological / original order while limiting to max_clips
    return [str(it["path"]) for it in chosen[: max(1, int(max_clips))] if it.get("path")]


def run_draft_pipeline(
    root: str | Path,
    draft_id: str,
    *,
    media_dir: str | Path | None = None,
    media_paths: list[str] | None = None,
    title: str = "",
    audio_path: str | Path | None = None,
    variants: list[str] | tuple[str, ...] | None = None,
    aspect: str = "9:16",
    fps: int = 24,
    max_clips: int = 8,
    render_profile: str = "proxy",
    enable_neural_depth: bool = False,
    workers: int = 2,
    hw_accel: bool = True,
    gpu_accel: bool = False,
    resume: bool = True,
    run_qa: bool = True,
) -> dict[str, Any]:
    """Run (or resume) a multi-variant CelStudio draft pipeline from raw media."""
    root_p = Path(root).expanduser().resolve()
    did = slugify_id(draft_id or title or "draft")
    req_variants = [str(v).strip().lower() for v in (variants or DEFAULT_VARIANTS) if str(v).strip()]
    if not req_variants:
        req_variants = list(DEFAULT_VARIANTS)
    for v in req_variants:
        if v not in BLUEPRINTS:
            raise ValueError(f"Ukendt variant/blueprint '{v}'. Gyldige: {', '.join(BLUEPRINTS)}")

    profile = "master" if str(render_profile).strip().lower() == "master" else "proxy"
    draft_dir = root_p / "films" / "_drafts" / did
    draft_dir.mkdir(parents=True, exist_ok=True)
    state_p = _state_path(root_p, did)

    input_fp = _compute_input_fingerprint(
        media_dir=media_dir,
        media_paths=media_paths,
        audio_path=audio_path,
        aspect=aspect,
        fps=fps,
        max_clips=max_clips,
    )
    state = (
        _load_state(state_p, did, req_variants, profile, input_fingerprint=input_fp)
        if resume
        else _fresh_state(did, req_variants, profile, input_fingerprint=input_fp)
    )
    state["runs"] = int(state.get("runs", 0)) + 1
    steps = state["steps"]

    def mark(name: str, status: str, **detail: Any) -> None:
        steps[name] = {"status": status, "at": utc_now_iso(), **detail}
        _save_state(state_p, state)

    def finish(status: str) -> dict[str, Any]:
        state["status"] = status
        _save_state(state_p, state)
        return {"ok": status == "done", "state_path": str(state_p), **state}

    # 1. Preflight
    if steps["preflight"]["status"] != "done":
        pf = run_preflight(root_p)
        if not pf["ok"]:
            mark("preflight", "failed", errors=pf["errors"])
            return finish("failed")
        mark(
            "preflight",
            "done",
            warnings=len(pf["warnings"]),
            recommended_workers=pf["recommended_workers"],
        )

    # 2. Scout media (strictly read-only on source folder)
    if steps["scout"]["status"] != "done" or not state.get("selected_media"):
        if media_paths:
            selected = [str(Path(p).expanduser().resolve()) for p in media_paths if os.path.isfile(p)][: max(1, int(max_clips))]
            if not selected:
                mark("scout", "failed", error="Ingen gyldige mediefiler fundet i media_paths.")
                return finish("failed")
            state["selected_media"] = selected
            mark("scout", "done", mode="explicit_paths", selected_count=len(selected))
        elif media_dir:
            src_dir = Path(media_dir).expanduser().resolve()
            manifest_path = draft_dir / "scout_manifest.json"
            manifest = scout_photo_inbox(
                src_dir,
                out_manifest_path=manifest_path,
                include_videos=True,
                make_contact_sheets=False,
                root=str(root_p),
            )
            selected = _select_media_from_scout(manifest, max_clips=max_clips)
            if not selected:
                mark("scout", "failed", error=f"Ingen billeder/videoer fundet i {src_dir}")
                return finish("failed")
            state["selected_media"] = selected
            mark(
                "scout",
                "done",
                mode="photo_scout",
                total_found=len(manifest.get("items") or []),
                selected_count=len(selected),
                manifest_path=str(manifest_path),
            )
        else:
            mark("scout", "failed", error="Angiv enten media_dir eller media_paths.")
            return finish("failed")

    # 3. Audio analysis (optional)
    abs_audio: str | None = None
    if audio_path and os.path.isfile(str(audio_path)):
        abs_audio = str(Path(audio_path).expanduser().resolve())
    if steps["audio"]["status"] not in ("done", "skipped"):
        if abs_audio:
            try:
                sec = analyze_music_sections(abs_audio, target_bpm=112.0)
                mark(
                    "audio",
                    "done",
                    audio_path=abs_audio,
                    bpm=sec.get("bpm"),
                    sections_count=len(sec.get("sections") or []),
                )
            except Exception as exc:
                mark("audio", "skipped", reason=f"Lydanalyse sprunget over: {exc}")
        else:
            mark("audio", "skipped", reason="Ingen lydfil angivet")

    # 4. Build variants (resumable per variant)
    selected_media = list(state["selected_media"])
    base_title = str(title or did).strip()
    built_now = 0
    for variant in req_variants:
        v_rec = state["variant_results"].setdefault(variant, {})
        film_id = slugify_id(f"{did}_{variant}")
        film_json_path = root_p / "films" / film_id / "film.json"
        if v_rec.get("build_status") == "done" and film_json_path.is_file():
            continue
        bp_res = build_film_from_blueprint(
            root=str(root_p),
            film_id=film_id,
            title=f"{base_title} ({variant})",
            blueprint=variant,
            media_paths=selected_media,
            aspect=aspect,
            audio_path=abs_audio,
            enable_neural_depth=enable_neural_depth,
            max_clips=max_clips,
            fps=fps,
        )
        v_rec.update({
            "film_id": film_id,
            "blueprint": variant,
            "film_json": str(film_json_path),
            "scene_ids": bp_res.get("sceneIds") or [],
            "build_status": "done",
        })
        built_now += 1
        _save_state(state_p, state)
    mark("build_variants", "done", variants_built_this_run=built_now, total_variants=len(req_variants))

    # 5. Render proxy/master MP4s (resumable per variant)
    rendered_now = 0
    eff_workers = max(1, min(4, int(workers)))
    for variant in req_variants:
        v_rec = state["variant_results"][variant]
        film_id = v_rec["film_id"]
        out_mp4 = draft_dir / f"{film_id}_{profile}.mp4"
        if v_rec.get("render_status") == "done" and out_mp4.is_file() and out_mp4.stat().st_size > 0:
            continue
        film_data = json.loads(Path(v_rec["film_json"]).read_text(encoding="utf-8"))
        r_res = render_film_mp4(
            root=str(root_p),
            film=film_data,
            out_mp4_path=str(out_mp4),
            workers=eff_workers,
            hw_accel=hw_accel,
            gpu_accel=gpu_accel,
            render_profile=profile,
        )
        v_rec.update({
            "mp4_path": str(out_mp4),
            "render_status": "done",
            "render_meta": {
                "width": r_res.get("width"),
                "height": r_res.get("height"),
                "fps": r_res.get("fps"),
                "durationMs": r_res.get("durationMs"),
                "profile": profile,
            },
        })
        rendered_now += 1
        _save_state(state_p, state)
    mark("render_proxies", "done", rendered_this_run=rendered_now, total_variants=len(req_variants))

    # 6. Post-render QA self-check
    if not run_qa:
        mark("qa_check", "skipped", reason="run_qa=False")
        return finish("done")

    qa_passed_all = True
    for variant in req_variants:
        v_rec = state["variant_results"][variant]
        mp4_p = Path(v_rec["mp4_path"])
        mp4_sig = f"{mp4_p}:{mp4_p.stat().st_size}:{mp4_p.stat().st_mtime_ns}" if mp4_p.is_file() else ""
        if (
            v_rec.get("qa_status") == "done"
            and isinstance(v_rec.get("qa"), dict)
            and v_rec.get("qa_mp4_sig") == mp4_sig
            and mp4_sig
        ):
            if not v_rec["qa"].get("passed", False):
                qa_passed_all = False
            continue
        qa_res = run_render_qa(
            v_rec["mp4_path"],
            root=root_p,
            film_id=v_rec["film_id"],
        )
        v_rec["qa"] = {
            "passed": qa_res["passed"],
            "summary": qa_res["summary"],
            "issues": qa_res["issues"],
            "recommended_fixes": qa_res["recommended_fixes"],
        }
        v_rec["qa_mp4_sig"] = mp4_sig
        v_rec["qa_status"] = "done"
        if not qa_res["passed"]:
            qa_passed_all = False
        _save_state(state_p, state)

    mark("qa_check", "done", all_passed=qa_passed_all)
    return finish("done")
