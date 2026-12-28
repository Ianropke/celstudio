"""CelStudio <-> CutStudio Bidirectional BridgeSpan engine (bridge_span/1.0)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from engine.agent_tools import validate_scene_qa
from engine.preview import render_film_mp4
from engine.scene_store import save_scene
from engine.studio_fabric import (
    BridgeSpanStore,
    atomic_write_json,
    sha256_file,
    slugify_id,
    utc_now_iso,
    validate_fps,
)


def _probe_mp4_meta(mp4_path: str) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate,avg_frame_rate:format=duration",
                "-of", "json", mp4_path,
            ],
            capture_output=True, text=True, timeout=10, check=True,
        )
        data = json.loads(proc.stdout)
        st = (data.get("streams") or [{}])[0]
        fmt = data.get("format") or {}
        r_rate = st.get("r_frame_rate") or st.get("avg_frame_rate") or "30/1"
        if "/" in str(r_rate):
            num, den = str(r_rate).split("/", 1)
            fps_val = float(num) / max(1.0, float(den))
        else:
            fps_val = float(r_rate)
        return {
            "width": int(st.get("width") or 0),
            "height": int(st.get("height") or 0),
            "fps": round(fps_val, 3),
            "durationMs": int(round(float(fmt.get("duration") or 0.0) * 1000)),
        }
    except Exception:
        return {}


def ingest_bridge_span(
    root: str,
    span_id: str,
    *,
    scene_id: str | None = None,
    film_id: str | None = None,
    take: str | None = None,
    force: bool = False,
    library_root: str | Path | None = None,
) -> dict[str, Any]:
    """Ingest a CutStudio BridgeSpan manifest into a CelStudio scene (respecting HTTP 423 lock)."""
    store = BridgeSpanStore(library_root)
    manifest = store.load_span(span_id)
    spec = manifest.get("spec") or {}
    src = manifest.get("source") or {}

    _aspect_dims = {
        "16:9": (1920, 1080),
        "9:16": (1080, 1920),
        "4:5": (1080, 1350),
        "1:1": (1080, 1080),
    }
    raw_aspect = spec.get("aspectRatio")
    def_w, def_h = _aspect_dims.get(raw_aspect, (1920, 1080))
    fps = validate_fps(spec.get("fps"), default=25)
    w = int(spec.get("width") or def_w)
    h = int(spec.get("height") or def_h)
    aspect = raw_aspect or ("4:5" if (h > w and abs(w / max(1, h) - 0.8) < 0.05) else ("9:16" if h > w else ("1:1" if w == h else "16:9")))

    dur_sec = float(src.get("durationSec") or 0.0)
    if dur_sec <= 0.0:
        dur_sec = max(0.2, float(src.get("outSec", 2.0)) - float(src.get("inSec", 0.0))) / max(0.05, float(src.get("speed", 1.0)))
    dur_ms = max(100, int(round(dur_sec * 1000.0)))

    sid = slugify_id(scene_id or (manifest.get("target") or {}).get("sceneId") or f"bridge_{manifest['spanId']}")
    sdir = Path(root) / "scenes" / sid
    sjson = sdir / "scene.json"
    assets_dir = sdir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    existing: dict[str, Any] | None = None
    if sjson.exists():
        existing = json.loads(sjson.read_text(encoding="utf-8"))
        if existing.get("locked") is True and not force:
            raise PermissionError(
                f"HTTP 423: Scene '{sid}' is locked. Unlock it before ingesting BridgeSpan (or pass force=True)."
            )

    anchor_src = spec.get("anchorImagePath")
    anchor_rel: str | None = None
    if anchor_src and os.path.exists(str(anchor_src)):
        anchor_name = f"bridge_{manifest['spanId']}_anchor{Path(str(anchor_src)).suffix or '.png'}"
        dst_anchor = assets_dir / anchor_name
        if os.path.realpath(str(anchor_src)) != os.path.realpath(str(dst_anchor)):
            shutil.copy2(str(anchor_src), str(dst_anchor))
        anchor_rel = anchor_name

    lighting = spec.get("lighting") or {}
    take_key = str(take or (existing.get("activeTake") if existing else None) or "A").strip()[:4] or "A"

    if existing is None:
        layers: list[dict[str, Any]] = []
        if anchor_rel:
            layers.append(
                {
                    "id": "bridge_anchor",
                    "name": f"Bridge Anchor ({src.get('segmentId', sid)})",
                    "type": "image",
                    "file": anchor_rel,
                    "fit": "cover",
                    "parallax": 1.0,
                    "visible": True,
                    "opacity": 1.0,
                    "inMs": 0,
                    "outMs": dur_ms,
                    "keyframes": [{"t": 0, "x": w / 2, "y": h / 2, "scale": 1.0}],
                }
            )
        fx: dict[str, Any] = {}
        if lighting:
            fx["liveActionMatch"] = {
                "enabled": True,
                "meanRgb": lighting.get("meanRgb"),
                "brightness": lighting.get("brightness"),
                "warmth": lighting.get("warmth"),
                "paletteHex": lighting.get("paletteHex"),
            }
        scene_doc: dict[str, Any] = {
            "id": sid,
            "name": f"Bridge · {src.get('projectId', 'cutstudio')} / {src.get('segmentId', sid)}",
            "aspect": aspect,
            "width": w,
            "height": h,
            "durationMs": dur_ms,
            "fps": fps,
            "locked": False,
            "bridgeSpanId": manifest["spanId"],
            "activeTake": take_key,
            "takes": {take_key: {"camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]}, "layers": layers, "fx": fx, "durationMs": dur_ms}},
            "styleMode": "classic",
            "fx": fx,
            "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0, "ease": "easeInOut"}]},
            "layers": layers,
            "comments": [],
        }
    else:
        scene_doc = dict(existing)
        scene_doc["aspect"] = aspect
        scene_doc["width"] = w
        scene_doc["height"] = h
        scene_doc["fps"] = fps
        scene_doc["durationMs"] = dur_ms
        scene_doc["bridgeSpanId"] = manifest["spanId"]
        scene_doc["activeTake"] = take_key
        if lighting:
            scene_doc.setdefault("fx", {})["liveActionMatch"] = {
                "enabled": True,
                "meanRgb": lighting.get("meanRgb"),
                "brightness": lighting.get("brightness"),
                "warmth": lighting.get("warmth"),
                "paletteHex": lighting.get("paletteHex"),
            }
        if anchor_rel and not any(l.get("id") == "bridge_anchor" for l in scene_doc.get("layers") or []):
            scene_doc.setdefault("layers", []).insert(
                0,
                {
                    "id": "bridge_anchor",
                    "name": f"Bridge Anchor ({src.get('segmentId', sid)})",
                    "type": "image",
                    "file": anchor_rel,
                    "fit": "cover",
                    "parallax": 1.0,
                    "visible": True,
                    "opacity": 1.0,
                    "inMs": 0,
                    "outMs": dur_ms,
                    "keyframes": [{"t": 0, "x": w / 2, "y": h / 2, "scale": 1.0}],
                },
            )
        takes_dict = scene_doc.setdefault("takes", {})
        takes_dict[take_key] = {
            "camera": scene_doc.get("camera"),
            "layers": scene_doc.get("layers"),
            "fx": scene_doc.get("fx"),
            "durationMs": dur_ms,
        }

    save_scene(root, sjson, scene_doc, reason="bridge_ingest", force=force, sync_take=True)

    target_meta = dict(manifest.get("target") or {})
    take_hist = list(target_meta.get("takeHistory") or [])
    if take_key not in take_hist:
        take_hist.append(take_key)
    target_meta.update(
        {
            "studio": "celstudio",
            "filmId": film_id or target_meta.get("filmId"),
            "sceneId": sid,
            "activeTake": take_key,
            "takeHistory": take_hist,
            "lockedAtIngest": bool(scene_doc.get("locked", False)),
        }
    )
    manifest["target"] = target_meta
    manifest["status"] = "ingested"
    store.append_history(
        manifest,
        "ingested",
        {"studio": "celstudio", "sceneId": sid, "take": take_key, "fps": fps},
    )
    store.save_span(manifest)
    return {
        "ok": True,
        "spanId": manifest["spanId"],
        "sceneId": sid,
        "take": take_key,
        "fps": fps,
        "width": w,
        "height": h,
        "durationMs": dur_ms,
        "anchorFile": anchor_rel,
        "manifestPath": str(store.span_path(manifest["spanId"])),
    }


def complete_bridge_span(
    root: str,
    span_id: str,
    *,
    film_id: str | None = None,
    scene_id: str | None = None,
    mute_music_on_export: bool = True,
    audio_start_offset_ms: int | None = None,
    silent_tail_ms: int = 0,
    strip_audio: bool = False,
    hw_accel: bool = True,
    gpu_accel: bool = True,
    workers: int | None = None,
    library_root: str | Path | None = None,
) -> dict[str, Any]:
    """Validate QA, render CelStudio scene/film at exact span FPS, and update BridgeSpan delivery."""
    store = BridgeSpanStore(library_root)
    manifest = store.load_span(span_id)
    spec = manifest.get("spec") or {}
    target = manifest.get("target") or {}

    sid = slugify_id(scene_id or target.get("sceneId") or f"bridge_{manifest['spanId']}")
    sjson = Path(root) / "scenes" / sid / "scene.json"
    if not sjson.exists():
        raise FileNotFoundError(f"Bridge target scene '{sid}' not found; run bridge_span(action='ingest') first.")
    sc = json.loads(sjson.read_text(encoding="utf-8"))

    fps = validate_fps(spec.get("fps") or sc.get("fps"), default=25)
    w = int(spec.get("width") or sc.get("width") or 1080)
    h = int(spec.get("height") or sc.get("height") or 1920)
    dur_ms = int(sc.get("durationMs") or 4000)

    eff_film_id = film_id or target.get("filmId")
    qa = validate_scene_qa(root, sid, film_id=eff_film_id, silent_tail_ms=silent_tail_ms)
    if not qa.get("ok"):
        raise ValueError(f"Scene QA failed for '{sid}': {json.dumps(qa.get('issues'), ensure_ascii=False)}")

    if eff_film_id:
        fjson = Path(root) / "films" / slugify_id(eff_film_id) / "film.json"
        if fjson.exists():
            film_doc = json.loads(fjson.read_text(encoding="utf-8"))
        else:
            film_doc = {"id": slugify_id(eff_film_id), "width": w, "height": h, "fps": fps, "clips": [{"id": "bridge", "sceneId": sid, "durationMs": dur_ms, "transition": "cut"}]}
    else:
        film_doc = {
            "id": f"bridge_{manifest['spanId']}",
            "width": w,
            "height": h,
            "fps": fps,
            "audio": {"muteOnExport": bool(mute_music_on_export)},
            "clips": [{"id": "bridge", "sceneId": sid, "durationMs": dur_ms, "transition": "cut"}],
        }

    # Ensure exact BridgeSpan geometry & timebase on the rendered film wrapper
    film_doc["width"] = w
    film_doc["height"] = h
    film_doc["fps"] = fps

    take_key = str(sc.get("activeTake") or target.get("activeTake") or "A")
    bridges_out_dir = Path(root) / "exports" / "bridges"
    bridges_out_dir.mkdir(parents=True, exist_ok=True)
    ver_num = 1
    while (bridges_out_dir / f"{manifest['spanId']}_take_{take_key}_v{ver_num}.mp4").exists():
        ver_num += 1
    out_mp4 = str(bridges_out_dir / f"{manifest['spanId']}_take_{take_key}_v{ver_num}.mp4")

    render_res = render_film_mp4(
        root,
        film_doc,
        out_mp4,
        scene_id=sid,
        workers=workers,
        hw_accel=hw_accel,
        gpu_accel=gpu_accel,
        mute_music_on_export=mute_music_on_export,
        audio_start_offset_ms=audio_start_offset_ms,
        silent_tail_ms=silent_tail_ms,
        strip_audio=strip_audio,
        fps=fps,
    )

    render_sha = sha256_file(out_mp4)
    probed = _probe_mp4_meta(out_mp4)
    delivery = {
        "renderPath": out_mp4,
        "renderSha256": render_sha,
        "take": take_key,
        "version": ver_num,
        "fps": probed.get("fps") or fps,
        "width": probed.get("width") or w,
        "height": probed.get("height") or h,
        "durationMs": probed.get("durationMs") or dur_ms,
        "mutedMusic": bool(mute_music_on_export),
        "audioStartOffsetMs": int(audio_start_offset_ms or 0),
        "silentTailMs": int(silent_tail_ms or 0),
        "qaPassed": True,
        "completedAt": utc_now_iso(),
    }
    manifest["delivery"] = delivery
    manifest["status"] = "rendered"
    store.append_history(
        manifest,
        "rendered",
        {"studio": "celstudio", "sceneId": sid, "take": take_key, "version": ver_num, "renderPath": out_mp4, "renderSha256": render_sha},
    )
    store.save_span(manifest)
    return {
        "ok": True,
        "spanId": manifest["spanId"],
        "sceneId": sid,
        "qa": qa,
        "render": render_res,
        "delivery": delivery,
        "manifestPath": str(store.span_path(manifest["spanId"])),
    }
