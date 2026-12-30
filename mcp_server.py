#!/usr/bin/env python3
"""CelStudio MCP Server v10.3.0 — Scene History/Visual Diff, Deterministic Web Overlays, Vector/SVG Overlays, LinkedIn 4:5 QA, Agentic Comics, Blueprints, Neural Depth, Metal GPU & Voice/Subtitles (JSON-RPC 2.0).

Ingen eksterne MCP-pakker kræves: ren Python 3 stdlib + CelStudios egen Pillow/NumPy/FFmpeg-motor.
Giver AI-assistenter fulde agent-first værktøjer til at:
  - animere ægte lokal 2D-animation (easing, arcs, line boil, breathing, fodlåsning, motion blur, blink, acting presets)
  - integrere animation med real-life fotos & video (live-action lysmatch, 2D punkt-tracker, occlusion mattes)
  - autodetektere karakter-landmarks (øjne, mund, skuldre, hænder, fødder)
  - mixe multi-track lyd, procedurel SFX, J/L-cuts & lokal lip-sync
  - validere QA (Safe Zones, læsehastighed, ansigtsoverlap) & rendere multi-core H.264 MP4
"""

import base64
import json
import os
import re
import sys

ROOT = os.path.abspath(os.environ.get("CELSTUDIO_ROOT") or os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pathlib import Path
from engine.acting import ACTING_PRESETS, apply_acting_preset
from engine.agent_tools import (
    build_puppet_rig,
    extract_scene_anchor,
    import_chroma_action,
    list_open_feedback_pins,
    list_projects_summary,
    resolve_feedback_pin,
    validate_scene_qa,
)
from engine.analysis import apply_timing_preset, compute_gap_scores
from engine.audio_mix import configure_film_audio_ducking
from engine.beats import analyze_music_sections, build_beat_map
from engine.blender_bridge import render_blender_clip as run_render_blender_clip
from engine.blueprints import build_film_from_blueprint, list_blueprints
from engine.direction import (
    apply_direction_patch,
    check_overlay_layers_universal_ig_2026,
    normalize_render_profile,
    upgrade_direction_to_v2,
    validate_direction,
)
from engine.hero_transform import resolve_hero_transforms, transform_hero_image
from engine.lyrics import align_lyrics as run_align_lyrics
from engine.reel_clips import THEME_PRESETS, build_music_video_clips, build_reel_clips
from engine.song_resolver import parse_timecode_or_sec, resolve_song_guide
from engine.bridge import complete_bridge_span, ingest_bridge_span
from engine.comic_book import (
    cast_from_inbox,
    create_comic_book,
    list_comic_books,
    load_comic_book,
    render_comic_preview,
    set_comic_lock,
    upsert_comic_lettering,
    upsert_comic_page,
    upsert_comic_panel,
)
from engine.comic_export import (
    export_comic_bridge_span,
    export_comic_cbz,
    export_comic_pdf,
    export_comic_pngs,
)
from engine.comic_qa import auto_fix_comic_book, validate_comic_book
from engine.depth_matte import extract_ink_contours, slice_photo_depth_layers
from engine.gpu_compositor import benchmark_metal_vs_cpu, get_metal_info
from engine.interpolator import ensure_action_smooth_rife
from engine.lipsync import analyze_lipsync
from engine.mixed_media import track_video_planar, track_video_point
from engine.mcp_envelope import StudioToolError, safe_join_root
from engine.motion_anchor import mcp_motion_anchor as run_mcp_motion_anchor
from engine.character_engine import mcp_character_studio as run_mcp_character_studio
from engine.photo_montage import mcp_photo_montage as run_mcp_photo_montage
from engine.motion_pack import mcp_motion_pack as run_mcp_motion_pack
from engine.hero_3d_catalog import mcp_hero_3d_asset as run_mcp_hero_3d_asset
from engine.flow_bridge import mcp_flow_bridge as run_mcp_flow_bridge
from engine.design_critic import mcp_design_critic as run_mcp_design_critic
from engine.style_packs import mcp_style_pack as run_mcp_style_pack
from engine.neural_depth import estimate_depth_map
from engine.photo_scout import scout_photo_inbox
from engine.preview import (
    action_contact_sheet,
    film_contact_sheet,
    render_film_mp4,
    render_scene_frame,
    scene_contact_sheet,
    to_png_bytes,
)
from engine.rig_landmarks import detect_character_anchors, resolve_layer_anchor_world
from engine.scene_history import (
    SceneHistoryStore,
    diff_scenes_structural,
    render_scene_visual_diff,
)
from engine.headless_history import (
    list_scene_history as hh_list_scene_history,
    rollback_scene as hh_rollback_scene,
)
from engine.render_jobs import (
    cancel_render as rj_cancel_render,
    get_render_status as rj_get_render_status,
    start_render as rj_start_render,
)
from engine.seam_qa import audit_film_seams as sqa_audit_film_seams
from engine.scene_store import SceneLockedError, save_scene as store_save_scene, scene_file_lock
from engine.studio_fabric import (
    ALLOWED_FPS,
    ASSET_TYPES,
    BridgeSpanStore,
    OverlayTemplateStore,
    StudioLibrary,
    atomic_write_json,
    evict_lru_dir_cache,
    validate_fps,
)
from engine.subtitles import generate_voiceover_wav, transcribe_audio_whisper
from engine.video_matte import generate_video_occlusion_matte

ASPECT_PRESETS = {
    "9:16": (1080, 1920),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
    "16:9": (1280, 720),
}


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (s or "").strip().lower()).strip("_")
    if not s:
        raise ValueError("Ugyldigt ID")
    return s


def _safe(base: str, *parts: str) -> str:
    base_abs = os.path.abspath(os.path.join(ROOT, base))
    p = os.path.abspath(os.path.join(base_abs, *parts))
    if not (p == base_abs or p.startswith(base_abs + os.sep)):
        raise ValueError("Sti uden for projektmappen")
    return p


def _read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path: str, data: dict) -> None:
    atomic_write_json(Path(path), data)


def _load_scene(scene_id: str) -> tuple[str, dict]:
    sid = _slug(scene_id)
    p = _safe("scenes", sid, "scene.json")
    if not os.path.exists(p):
        raise ValueError(f"Scenen '{sid}' findes ikke")
    return p, _read_json(p)


def _save_scene(p: str, sc: dict, reason: str = "edit", force: bool = False) -> dict | None:
    """Sync active take, record history snapshot, and atomically write scene.json via engine.scene_store."""
    return store_save_scene(ROOT, p, sc, reason=reason, force=force, check_lock=False, sync_take=True)


def _load_scene_for_edit(scene_id: str, force: bool = False) -> tuple[str, dict]:
    """Centralized Scene Lock guard (HTTP 423 semantics) for all mutating MCP scene tools."""
    p, sc = _load_scene(scene_id)
    if sc.get("locked") is True and not force:
        raise SceneLockedError(
            f"HTTP 423: Scene '{sc.get('id', scene_id)}' is locked. Unlock it before editing (or pass force=True)."
        )
    return p, sc


def _text_res(obj) -> dict:
    txt = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": txt}]}


_ok_text = _text_res


def _img_res(img, summary: str) -> dict:
    b64 = base64.b64encode(to_png_bytes(img)).decode("ascii")
    return {
        "content": [
            {"type": "text", "text": summary},
            {"type": "image", "data": b64, "mimeType": "image/png"},
        ]
    }


# ---------- Værktøjs-implementationer ----------
def tool_list_project(_args: dict) -> dict:
    chars = []
    lib = os.path.join(ROOT, "library")
    if os.path.isdir(lib):
        for cid in sorted(os.listdir(lib)):
            cjson = os.path.join(lib, cid, "character.json")
            if not os.path.exists(cjson):
                continue
            cd = _read_json(cjson)
            acts = []
            adir = os.path.join(lib, cid, "actions")
            if os.path.isdir(adir):
                for aid in sorted(os.listdir(adir)):
                    aj = os.path.join(adir, aid, "action.json")
                    if os.path.exists(aj):
                        ad = _read_json(aj)
                        acts.append({"id": aid, "name": ad.get("name", aid), "frames": len(ad.get("frames", []))})
            chars.append({"id": cid, "name": cd.get("name", cid), "actions": acts})

    scenes = []
    sroot = os.path.join(ROOT, "scenes")
    if os.path.isdir(sroot):
        for sid in sorted(os.listdir(sroot)):
            sj = os.path.join(sroot, sid, "scene.json")
            if os.path.exists(sj):
                sd = _read_json(sj)
                scenes.append({
                    "id": sid,
                    "name": sd.get("name", sid),
                    "aspect": sd.get("aspect", "16:9"),
                    "width": sd.get("width", 1280),
                    "height": sd.get("height", 720),
                    "durationMs": sd.get("durationMs", 5000),
                    "locked": bool(sd.get("locked", False)),
                    "layers": [l.get("id") for l in sd.get("layers", [])],
                })

    films = []
    froot = os.path.join(ROOT, "films")
    if os.path.isdir(froot):
        for fid in sorted(os.listdir(froot)):
            fj = os.path.join(froot, fid, "film.json")
            if os.path.exists(fj):
                fd = _read_json(fj)
                films.append({
                    "id": fid,
                    "name": fd.get("name", fid),
                    "aspect": fd.get("aspect", "16:9"),
                    "clips": len(fd.get("clips", [])),
                    "beats": len(fd.get("beats", [])),
                    "sfxTracks": len(fd.get("sfxTracks", [])),
                })

    return _text_res({
        "ok": True,
        "root": ROOT,
        "characters": chars,
        "scenes": scenes,
        "films": films,
        "studioLibrary": StudioLibrary().status(celstudio_root=ROOT),
    })


def tool_get_scene(args: dict) -> dict:
    _, sc = _load_scene(args["sceneId"])
    return _text_res(sc)


def tool_create_scene(args: dict) -> dict:
    sid = _slug(args.get("sceneId") or args["name"])
    aspect = args.get("aspect", "9:16")
    if aspect not in ASPECT_PRESETS:
        raise ValueError(f"Ukendt billedformat '{aspect}' (brug 9:16, 4:5, 1:1 eller 16:9)")
    fps_val = validate_fps(args.get("fps"), default=30)
    w, h = ASPECT_PRESETS[aspect]
    p = _safe("scenes", sid, "scene.json")
    if os.path.exists(p):
        raise ValueError(f"Scenen '{sid}' findes allerede")
    os.makedirs(_safe("scenes", sid, "assets"), exist_ok=True)
    dur = int(args.get("durationMs", 5000))
    sc = {
        "id": sid,
        "name": args["name"],
        "aspect": aspect,
        "width": w,
        "height": h,
        "durationMs": dur,
        "fps": fps_val,
        "locked": False,
        "styleMode": args.get("styleMode", "spiderverse" if aspect == "9:16" else "classic"),
        "fx": args.get("fx") or {},
        "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0, "ease": "easeInOut"}]},
        "layers": [],
        "comments": [],
    }
    _write_json(p, sc)
    SceneHistoryStore(ROOT).record_snapshot(sid, sc, reason="create")
    return _text_res({"created": sid, "aspect": aspect, "width": w, "height": h, "durationMs": dur, "fps": fps_val})


def _upsert_kf(kfs: list, t: float, patch: dict, snap: int = 90) -> dict:
    kf = next((k for k in kfs if abs(float(k["t"]) - t) <= snap), None)
    if kf is None:
        kf = {"t": round(t)}
        kfs.append(kf)
    for k, v in patch.items():
        if v is not None:
            kf[k] = v
    kfs.sort(key=lambda k: k["t"])
    return kf


def tool_set_camera_keyframe(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    cam = sc.setdefault("camera", {"keyframes": []})
    for k in ("focalX", "focalY"):
        if args.get(k) is not None:
            cam[k] = float(args[k])
    kfs = cam.setdefault("keyframes", [])
    zoom = args.get("zoom")
    if zoom is not None and not (0.5 <= float(zoom) <= 3.5):
        raise ValueError("zoom skal være mellem 0.5 og 3.5")
    kf = _upsert_kf(kfs, float(args["tMs"]), {
        "x": args.get("x"),
        "y": args.get("y"),
        "zoom": zoom,
        "ease": args.get("ease"),
    })
    _save_scene(p, sc, reason="set_camera_keyframe")
    return _text_res({"sceneId": sc["id"], "cameraKeyframe": kf, "totalKeyframes": len(kfs)})


def tool_upsert_layer_keyframe(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    layer = next((l for l in sc.get("layers", []) if l["id"] == args["layerId"]), None)
    if not layer:
        raise ValueError(f"Laget '{args['layerId']}' findes ikke i '{sc['id']}'")
    kfs = layer.setdefault("keyframes", [])
    kf = _upsert_kf(kfs, float(args["tMs"]), {
        "x": args.get("x"),
        "y": args.get("y"),
        "scale": args.get("scale"),
        "scaleX": args.get("scaleX"),
        "scaleY": args.get("scaleY"),
        "rot": args.get("rot"),
        "arc": args.get("arc"),
        "arcX": args.get("arcX"),
        "opacity": args.get("opacity"),
        "ease": args.get("ease"),
    })
    _save_scene(p, sc, reason="upsert_layer_keyframe")
    return _text_res({"sceneId": sc["id"], "layerId": layer["id"], "keyframe": kf, "totalKeyframes": len(kfs)})


def tool_add_bubble(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    W, H = sc.get("width", 1080), sc.get("height", 1920)
    lid = _slug(args.get("layerId") or f"bubble_{len(sc.get('layers', [])) + 1}")
    style = args.get("bubbleStyle", "speech")
    if style not in ("speech", "thought", "shout", "banner", "comicTitle", "comicSfx", "factBox", "badge"):
        raise ValueError("Ugyldig bubbleStyle")
    layer = {
        "id": lid,
        "name": args.get("name") or f"Boble: {args['text'][:24]}",
        "type": "bubble",
        "text": args["text"],
        "bubbleStyle": style,
        "tailDir": args.get("tailDir", "none" if style in ("banner", "comicTitle", "comicSfx", "factBox", "badge") else "bl"),
        "fontSize": int(args.get("fontSize", 34)),
        "maxWidth": int(args.get("maxWidth", 520)),
        "popAnim": bool(args.get("popAnim", True)),
        "visible": True,
        "opacity": 1.0,
        "parallax": float(args.get("parallax", 1.0)),
        "inMs": args.get("inMs"),
        "outMs": args.get("outMs"),
        "keyframes": [{
            "t": int(args.get("inMs") or 0),
            "x": float(args.get("x", W / 2)),
            "y": float(args.get("y", H * 0.25)),
            "scale": float(args.get("scale", 1.0)),
            "rot": float(args.get("rot", 0.0)),
            "arc": 0,
            "ease": args.get("ease", "backOut"),
        }],
    }
    for extra in ("eyebrow", "bgColor", "textColor", "accentColor", "accentColor2", "lineBoil", "role"):
        if args.get(extra) is not None:
            layer[extra] = args[extra]
    if args.get("parentLayerId"):
        layer["parent"] = {"layerId": args["parentLayerId"], "startMs": int(args.get("inMs") or 0)}
    sc.setdefault("layers", []).append(layer)
    _save_scene(p, sc, reason="add_bubble")
    return _text_res({"added": lid, "layer": layer})


def tool_add_layer(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    W, H = sc.get("width", 1080), sc.get("height", 1920)
    typ = args["type"]
    lid = _slug(args.get("layerId") or f"{typ}_{len(sc.get('layers', [])) + 1}")
    layer = {
        "id": lid,
        "name": args.get("name") or lid,
        "type": typ,
        "visible": bool(args.get("visible", True)),
        "opacity": float(args.get("opacity", 1.0)),
        "parallax": float(args.get("parallax", 1.0)),
        "pivotX": float(args.get("pivotX", 0.5)),
        "pivotY": float(args.get("pivotY", 0.5)),
        "inMs": args.get("inMs"),
        "outMs": args.get("outMs"),
        "keyframes": args.get("keyframes") or [{
            "t": int(args.get("inMs") or 0),
            "x": float(args.get("x", W / 2)),
            "y": float(args.get("y", H / 2)),
            "scale": float(args.get("scale", 1.0)),
            "rot": float(args.get("rot", 0.0)),
            "ease": args.get("ease", "easeOut"),
        }],
    }
    for opt in (
        "file", "charId", "actionClips", "steppedFps", "photoFilter", "trimStartMs",
        "playbackRate", "loop", "videoFps", "targetW", "targetH", "lineBoil", "breathing",
        "contactShadow", "footLock", "motionBlur", "bob", "parent", "config", "preset",
        "role", "loopPhaseOffset", "flipX", "cues", "mouthSize", "visemeFiles",
        "liveActionMatch", "occlusionMask", "occlusionMatteDir", "eyeWidth", "intervalMs", "skinColor", "closedFile", "defaultFile",
        "blendMode", "photoStyle", "watercolorMask", "scrapbookFrame", "freezeFrame", "fit",
        "depthMap", "depthParallax", "style", "maxWordsPerLine", "fontSize", "y",
        "points", "curved", "drawStartMs", "drawEndMs", "color", "width", "arrowEnd", "dashed",
        "markers", "label", "labelAt", "labelOffset", "title", "subtitle", "sealLabel", "caption", "textPosition",
        "svg", "animate", "postGrade", "safeBox", "text", "fadeInMs", "fadeOutMs", "elements",
        "template", "templateRef", "props", "requireNonEmpty", "safeZoneCheck",
    ):
        if args.get(opt) is not None:
            layer[opt] = args[opt]
    sc.setdefault("layers", []).append(layer)
    _save_scene(p, sc, reason="add_layer")
    return _text_res({"added": lid, "layer": layer})


def tool_delete_layer(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    before = len(sc.get("layers", []))
    sc["layers"] = [l for l in sc.get("layers", []) if l.get("id") != args["layerId"]]
    _save_scene(p, sc, reason="delete_layer")
    return _text_res({"sceneId": sc["id"], "deleted": args["layerId"], "removedCount": before - len(sc["layers"])})


def tool_update_layer(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    layer = next((l for l in sc.get("layers", []) if l["id"] == args["layerId"]), None)
    if not layer:
        raise ValueError(f"Laget '{args['layerId']}' findes ikke i '{sc['id']}'")
    allowed = (
        "visible", "opacity", "inMs", "outMs", "parallax", "flipX", "text",
        "bubbleStyle", "tailDir", "fontSize", "popAnim", "parent", "bob",
        "pivotX", "pivotY", "lineBoil", "breathing", "contactShadow",
        "footLock", "motionBlur", "steppedFps", "role", "loopPhaseOffset", "photoFilter",
        "liveActionMatch", "occlusionMask", "occlusionMatteDir", "blendMode", "photoStyle", "watercolorMask",
        "scrapbookFrame", "freezeFrame", "fit", "depthMap", "depthParallax", "style", "maxWordsPerLine", "fontSize", "y",
        "preset", "config", "svg", "animate", "postGrade", "safeBox", "file", "fadeInMs", "fadeOutMs", "elements",
        "template", "templateRef", "props", "requireNonEmpty", "safeZoneCheck",
    )
    for k in allowed:
        if k in args:
            layer[k] = args[k]
    _save_scene(p, sc, reason="update_layer")
    return _text_res({"updated": layer["id"], "layer": layer})


def tool_update_scene_fx(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    if args.get("styleMode"):
        sc["styleMode"] = args["styleMode"]
    if args.get("sfx") is not None:
        sc["sfx"] = args["sfx"]
    fx = sc.setdefault("fx", {})
    for k in ("dof", "handheld", "ambient", "filmGrade", "paperTexture", "liveActionMatch", "shakeHits", "cmykHitMs", "beatHitMs", "speedLines", "bassPulse"):
        if k in args:
            fx[k] = args[k]
    _save_scene(p, sc, reason="update_scene_fx")
    return _text_res({"sceneId": sc["id"], "styleMode": sc.get("styleMode"), "fx": fx, "sfxCount": len(sc.get("sfx") or [])})


def tool_build_puppet_rig(args: dict) -> dict:
    _, prev_sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    SceneHistoryStore(ROOT).record_snapshot(prev_sc["id"], prev_sc, reason="build_puppet_rig")
    res = build_puppet_rig(
        ROOT,
        _slug(args["sceneId"]),
        _slug(args["rigId"]),
        float(args.get("baseX", 540)),
        float(args.get("baseY", 1200)),
        args["parts"],
    )
    return _text_res(res)


def tool_detect_character_anchors(args: dict) -> dict:
    ip = args.get("imagePath")
    if ip:
        if not os.path.isabs(ip):
            ip = _safe(".", ip)
    else:
        cid, aid = _slug(args["charId"]), _slug(args.get("actionId") or "idle")
        fdir = _safe("library", cid, "actions", aid, "frames")
        files = sorted(f for f in os.listdir(fdir) if f.endswith(".png"))
        if not files:
            raise ValueError(f"Ingen frames i {cid}/{aid}")
        ip = os.path.join(fdir, files[0])
    return _text_res(detect_character_anchors(ip))


def tool_apply_acting_preset(args: dict) -> dict:
    _, prev_sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    SceneHistoryStore(ROOT).record_snapshot(prev_sc["id"], prev_sc, reason="apply_acting_preset")
    res = apply_acting_preset(
        ROOT,
        _slug(args["sceneId"]),
        args["layerId"],
        args["preset"],
        start_ms=float(args.get("startMs", 0.0)),
        duration_ms=float(args.get("durationMs", 1600.0)),
        opts=args.get("opts") or {},
    )
    return _text_res(res)


def tool_add_eye_blink(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    pid = args["parentLayerId"]
    t_in = float(args.get("inMs") or 0.0)
    pt = resolve_layer_anchor_world(ROOT, sc, pid, "eyes", t_in)
    if not pt:
        pt = (float(args.get("x", 540)), float(args.get("y", 700)))
    lid = _slug(args.get("layerId") or f"{pid}_eyeblink")
    layer = {
        "id": lid,
        "name": args.get("name") or f"Eye Blink ({pid})",
        "type": "eyeBlink",
        "eyeWidth": int(args.get("eyeWidth") or 92),
        "intervalMs": float(args.get("intervalMs") or 3200.0),
        "skinColor": str(args.get("skinColor") or "#E6B998"),
        "closedFile": args.get("closedFile"),
        "parallax": float(args.get("parallax", 1.0)),
        "visible": True,
        "inMs": round(t_in),
        "outMs": args.get("outMs"),
        "parent": {"layerId": pid, "startMs": round(t_in)},
        "keyframes": [{"t": round(t_in), "x": pt[0], "y": pt[1], "scale": float(args.get("scale", 1.0))}],
    }
    sc["layers"] = [l for l in sc.get("layers", []) if l.get("id") != lid]
    sc["layers"].append(layer)
    _save_scene(p, sc, reason="add_eye_blink")
    return _text_res({"sceneId": sc["id"], "layerId": lid, "snappedTo": pt})


def tool_track_video_point(args: dict) -> dict:
    vp = args["videoPath"]
    if not os.path.isabs(vp):
        vp = _safe(".", vp)
    res = track_video_point(
        vp,
        float(args["xNorm"]),
        float(args["yNorm"]),
        target_w=int(args.get("targetW", 1080)),
        target_h=int(args.get("targetH", 1920)),
        fps=int(args.get("fps", 15)),
        max_frames=int(args.get("maxFrames", 150)),
    )
    if args.get("sceneId") and args.get("layerId"):
        p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
        layer = next((l for l in sc.get("layers", []) if l.get("id") == args["layerId"]), None)
        if not layer:
            raise ValueError(f"Laget '{args['layerId']}' findes ikke i '{sc['id']}'")
        ox, oy = float(args.get("offsetX", 0.0)), float(args.get("offsetY", 0.0))
        t_off = int(args.get("inMs") or 0)
        layer["keyframes"] = [
            {"t": kf["t"] + t_off, "x": round(kf["x"] + ox, 1), "y": round(kf["y"] + oy, 1), "scale": float(args.get("scale", 1.0)), "ease": "linear"}
            for kf in res["keyframes"]
        ]
        _save_scene(p, sc, reason="track_video_point")
        res["appliedToLayer"] = args["layerId"]
    return _text_res(res)


def tool_validate_scene_qa(args: dict) -> dict:
    return _text_res(validate_scene_qa(
        ROOT,
        _slug(args["sceneId"]),
        film_id=args.get("filmId"),
        silent_tail_ms=args.get("silentTailMs"),
    ))


def tool_segment_and_slice_depth(args: dict) -> dict:
    ip = args["imagePath"]
    if not os.path.isabs(ip):
        ip = _safe(".", ip)
    out_dir = args.get("outDir") or os.path.join(ROOT, "library", "depth_slices", _slug(os.path.splitext(os.path.basename(ip))[0]))
    if not os.path.isabs(out_dir):
        out_dir = _safe(".", out_dir)
    res = slice_photo_depth_layers(ip, out_dir, mode=str(args.get("mode", "foreground")))
    return _text_res(res)


def tool_extract_photo_ink(args: dict) -> dict:
    ip = args["imagePath"]
    if not os.path.isabs(ip):
        ip = _safe(".", ip)
    out_p = args["outPath"]
    if not os.path.isabs(out_p):
        out_p = _safe(".", out_p)
    ink = extract_ink_contours(ip, strength=float(args.get("strength", 1.0)), transparent_bg=bool(args.get("transparentBg", True)))
    os.makedirs(os.path.dirname(os.path.abspath(out_p)), exist_ok=True)
    ink.save(out_p, optimize=True)
    return _text_res({"ok": True, "path": out_p, "width": ink.size[0], "height": ink.size[1]})


def tool_track_video_planar(args: dict) -> dict:
    vp = args["videoPath"]
    if not os.path.isabs(vp):
        vp = _safe(".", vp)
    res = track_video_planar(
        vp,
        (float(args["x1Norm"]), float(args["y1Norm"])),
        (float(args["x2Norm"]), float(args["y2Norm"])),
        target_w=int(args.get("targetW", 1080)),
        target_h=int(args.get("targetH", 1920)),
        fps=int(args.get("fps", 15)),
        max_frames=int(args.get("maxFrames", 120)),
    )
    if args.get("sceneId") and args.get("layerId"):
        p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
        layer = next((l for l in sc.get("layers", []) if l.get("id") == args["layerId"]), None)
        if not layer:
            raise ValueError(f"Laget '{args['layerId']}' findes ikke i '{sc['id']}'")
        ox, oy = float(args.get("offsetX", 0.0)), float(args.get("offsetY", 0.0))
        t_off = int(args.get("inMs") or 0)
        base_scale = float(args.get("scale", 1.0))
        layer["keyframes"] = [
            {
                "t": kf["t"] + t_off,
                "x": round(kf["x"] + ox, 1),
                "y": round(kf["y"] + oy, 1),
                "scale": round(kf["scale"] * base_scale, 3),
                "rot": kf["rot"],
                "ease": "linear",
            }
            for kf in res["keyframes"]
        ]
        _save_scene(p, sc, reason="track_video_planar")
        res["appliedToLayer"] = args["layerId"]
    return _text_res(res)


def tool_add_ink_path_layer(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    lid = _slug(args.get("layerId") or f"inkpath_{len(sc.get('layers', [])) + 1}")
    layer = {
        "id": lid,
        "name": args.get("name") or f"Ink Path ({lid})",
        "type": "inkPath",
        "points": args["points"],
        "curved": bool(args.get("curved", True)),
        "color": args.get("color", "#B83B2A"),
        "width": int(args.get("width", 8)),
        "drawStartMs": float(args.get("drawStartMs", 0)),
        "drawEndMs": float(args.get("drawEndMs", 1500)),
        "lineBoil": bool(args.get("lineBoil", True)),
        "arrowEnd": bool(args.get("arrowEnd", False)),
        "dashed": bool(args.get("dashed", False)),
        "markers": args.get("markers") or [],
        "label": args.get("label"),
        "labelAt": float(args.get("labelAt", 0.55)),
        "blendMode": args.get("blendMode", "normal"),
        "visible": True,
        "opacity": float(args.get("opacity", 1.0)),
        "parallax": float(args.get("parallax", 1.05)),
        "inMs": args.get("inMs"),
        "outMs": args.get("outMs"),
    }
    sc["layers"] = [l for l in sc.get("layers", []) if l.get("id") != lid]
    sc["layers"].append(layer)
    _save_scene(p, sc, reason="add_ink_path_layer")
    return _text_res({"sceneId": sc["id"], "added": lid, "layer": layer})


def tool_build_freeze_sketch_beat(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    layer = next((l for l in sc.get("layers", []) if l.get("id") == args["layerId"]), None)
    if not layer:
        raise ValueError(f"Laget '{args['layerId']}' findes ikke i '{sc['id']}'")
    at_ms = float(args.get("atMs", 900.0))
    hold_ms = float(args.get("holdMs", 1100.0))
    layer["freezeFrame"] = {"atMs": at_ms, "holdMs": hold_ms}
    layer["photoStyle"] = {
        "fromStrength": float(args.get("styleStrength", 0.88)),
        "toStrength": float(args.get("styleStrength", 0.88)),
        "startMs": at_ms,
        "endMs": at_ms + hold_ms,
        "inkStrength": float(args.get("inkStrength", 0.85)),
        "warmth": float(args.get("warmth", 0.18)),
    }
    if args.get("doodleText"):
        W, H = int(sc.get("width", 1080)), int(sc.get("height", 1920))
        doodle_id = f"{layer['id']}_freeze_doodle"
        sc["layers"] = [l for l in sc.get("layers", []) if l.get("id") != doodle_id]
        sc["layers"].append({
            "id": doodle_id,
            "name": f"Freeze Note: {args['doodleText'][:20]}",
            "type": "bubble",
            "text": args["doodleText"],
            "bubbleStyle": "thought",
            "tailDir": "bl",
            "fontSize": 32,
            "maxWidth": 420,
            "lineBoil": {"amp": 1.8, "fps": 8},
            "inMs": at_ms + 80,
            "outMs": at_ms + hold_ms,
            "parallax": 1.15,
            "visible": True,
            "opacity": 1.0,
            "keyframes": [{"t": int(at_ms + 80), "x": float(args.get("doodleX", W * 0.56)), "y": float(args.get("doodleY", H * 0.34)), "scale": 1.0, "ease": "backOut"}],
        })
    _save_scene(p, sc, reason="build_freeze_sketch_beat")
    return _text_res({"sceneId": sc["id"], "layerId": layer["id"], "freezeFrame": layer["freezeFrame"], "photoStyle": layer["photoStyle"]})


def tool_import_chroma_action(args: dict) -> dict:
    vp = args["videoPath"]
    if not os.path.isabs(vp):
        vp = _safe(".", vp)
    res = import_chroma_action(
        ROOT,
        vp,
        _slug(args["charId"]),
        _slug(args["actionId"]),
        fps=int(args.get("fps", 24)),
        chroma_color=args.get("chromaColor", "green"),
        despill=bool(args.get("despill", True)),
    )
    return _text_res(res)


def tool_extract_scene_anchor(args: dict) -> dict:
    res = extract_scene_anchor(
        ROOT,
        _slug(args["sceneId"]),
        at=args.get("at", "end"),
        out_path=args.get("outPath"),
        width=args.get("width"),
    )
    return _text_res(res)


def tool_generate_lipsync_layer(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    ap = args["audioPath"]
    if not os.path.isabs(ap):
        ap = os.path.join(ROOT, ap)
    res = analyze_lipsync(ap, fps=int(args.get("fps", 24)))
    lid = _slug(args.get("layerId") or "mouth_sync")
    t_in = int(args.get("inMs") or 0)

    x_val, y_val = args.get("x"), args.get("y")
    if (x_val is None or y_val is None) and args.get("parentLayerId"):
        snapped = resolve_layer_anchor_world(ROOT, sc, args["parentLayerId"], "mouth", t_in)
        if snapped:
            x_val = snapped[0] if x_val is None else x_val
            y_val = snapped[1] if y_val is None else y_val
    x_val = float(x_val if x_val is not None else 540)
    y_val = float(y_val if y_val is not None else 720)

    layer = {
        "id": lid,
        "name": args.get("name") or f"Mouth LipSync ({res['engine']})",
        "type": "mouth",
        "cues": res["cues"],
        "mouthSize": int(args.get("mouthSize", 80)),
        "visemeFiles": args.get("visemeFiles") or {},
        "parallax": float(args.get("parallax", 1.0)),
        "visible": True,
        "inMs": t_in,
        "outMs": args.get("outMs"),
        "keyframes": [{"t": t_in, "x": x_val, "y": y_val, "scale": float(args.get("scale", 1.0)), "rot": 0}],
    }
    if args.get("parentLayerId"):
        layer["parent"] = {"layerId": args["parentLayerId"], "startMs": t_in}
    sc["layers"] = [l for l in sc.get("layers", []) if l.get("id") != lid]
    sc["layers"].append(layer)
    _save_scene(p, sc, reason="generate_lipsync_layer")
    return _text_res({"sceneId": sc["id"], "layerId": lid, "snappedPos": [x_val, y_val], "engine": res["engine"], "cues": len(res["cues"]), "durationMs": res["durationMs"]})


def tool_get_gap_report(args: dict) -> dict:
    cid, aid = _slug(args["charId"]), _slug(args["actionId"])
    adir = _safe("library", cid, "actions", aid)
    ajson = os.path.join(adir, "action.json")
    if not os.path.exists(ajson):
        raise ValueError(f"Handlingen '{cid}/{aid}' findes ikke")
    gaps = compute_gap_scores(adir, _read_json(ajson))
    worst = sorted(gaps, key=lambda g: g.get("score", 0), reverse=True)[:5]
    return _text_res({"charId": cid, "actionId": aid, "topGaps": worst, "allGaps": gaps})


def tool_apply_timing_preset(args: dict) -> dict:
    cid, aid = _slug(args["charId"]), _slug(args["actionId"])
    ajson = _safe("library", cid, "actions", aid, "action.json")
    if not os.path.exists(ajson):
        raise ValueError(f"Handlingen '{cid}/{aid}' findes ikke")
    action = _read_json(ajson)
    apply_timing_preset(action, args["preset"])
    _write_json(ajson, action)
    return _text_res({"charId": cid, "actionId": aid, "preset": args["preset"], "frames": len(action.get("frames", []))})


def tool_run_rife_action(args: dict) -> dict:
    cid, aid = _slug(args["charId"]), _slug(args["actionId"])
    res = ensure_action_smooth_rife(
        ROOT, cid, aid,
        factor=int(args.get("factor", 4)),
        model_name=args.get("modelName", "rife-v4.6"),
        ink_crispness=float(args.get("inkCrispness", 0.45)),
    )
    return _text_res(res)


def tool_create_film(args: dict) -> dict:
    fid = _slug(args["filmId"])
    aspect = args.get("aspect", "4:5")
    if aspect not in ASPECT_PRESETS:
        raise ValueError(f"Ukendt billedformat '{aspect}' (brug 9:16, 4:5, 1:1 eller 16:9)")
    fps_val = validate_fps(args.get("fps"), default=30)
    w, h = ASPECT_PRESETS[aspect]
    fdir = _safe("films", fid)
    fjson = _safe("films", fid, "film.json")
    overwrite = bool(args.get("overwrite", False))
    if os.path.exists(fjson) and not overwrite:
        raise ValueError(f"Filmen '{fid}' findes allerede (brug overwrite=True for at overskrive)")
    clips = []
    for i, c in enumerate(args.get("clips") or [], 1):
        sid = _slug(c["sceneId"])
        if not os.path.exists(_safe("scenes", sid, "scene.json")):
            raise ValueError(f"Scenen '{sid}' findes ikke")
        item = {
            "id": c.get("id") or f"clip_{i}",
            "sceneId": sid,
            "durationMs": int(c.get("durationMs", 4000)),
            "transition": c.get("transition", "cut"),
            "transitionMs": int(c.get("transitionMs", 450)),
        }
        for extra in (
            "transitionVideo", "sceneAudioFile", "audioLeadInMs", "audioTailMs", "sceneAudioVolume",
            "zoom_anchor_xy", "zoomAnchorXy", "zoom_anchor_in_xy", "zoomAnchorInXy",
        ):
            if c.get(extra) is not None:
                item[extra] = c[extra]
        clips.append(item)
    os.makedirs(fdir, exist_ok=True)
    film_doc = {
        "id": fid,
        "name": args.get("name") or fid,
        "aspect": aspect,
        "width": w,
        "height": h,
        "fps": fps_val,
        "clips": clips,
        "audio": dict(args.get("audio") or {}),
        "sfxTracks": list(args.get("sfxTracks") or []),
    }
    _write_json(fjson, film_doc)
    return _text_res({"created": fid, "filmId": fid, "aspect": aspect, "width": w, "height": h, "fps": fps_val, "path": fjson})


def tool_update_film_clips(args: dict) -> dict:
    fid = _slug(args["filmId"])
    fjson = _safe("films", fid, "film.json")
    if not os.path.exists(fjson):
        raise ValueError(f"Filmen '{fid}' findes ikke")
    film = _read_json(fjson)
    clips = []
    for i, c in enumerate(args["clips"], 1):
        sid = _slug(c["sceneId"])
        if not os.path.exists(_safe("scenes", sid, "scene.json")):
            raise ValueError(f"Scenen '{sid}' findes ikke")
        item = {
            "id": c.get("id") or f"clip_{i}",
            "sceneId": sid,
            "durationMs": int(c.get("durationMs", 4000)),
            "transition": c.get("transition", "cut"),
            "transitionMs": int(c.get("transitionMs", 450)),
        }
        for extra in (
            "transitionVideo", "sceneAudioFile", "audioLeadInMs", "audioTailMs", "sceneAudioVolume",
            "zoom_anchor_xy", "zoomAnchorXy", "zoom_anchor_in_xy", "zoomAnchorInXy",
        ):
            if c.get(extra) is not None:
                item[extra] = c[extra]
        clips.append(item)
    film["clips"] = clips
    if "aspect" in args and args["aspect"] in ASPECT_PRESETS:
        film["aspect"] = args["aspect"]
        film["width"], film["height"] = ASPECT_PRESETS[args["aspect"]]
    if args.get("fps") is not None:
        film["fps"] = validate_fps(args["fps"])
    _write_json(fjson, film)
    return _text_res({"filmId": fid, "clips": clips, "fps": film.get("fps", 30), "totalDurationMs": sum(c["durationMs"] for c in clips)})


def tool_update_film_audio_sfx(args: dict) -> dict:
    fid = _slug(args["filmId"])
    fjson = _safe("films", fid, "film.json")
    if not os.path.exists(fjson):
        raise ValueError(f"Filmen '{fid}' findes ikke")
    film = _read_json(fjson)
    if args.get("audio") is not None:
        film["audio"] = dict(args["audio"])
    aud = film.setdefault("audio", {})
    if args.get("audioStartOffsetMs") is not None:
        off_ms = max(0, int(args["audioStartOffsetMs"]))
        aud["offsetMs"] = off_ms
        aud["audioStartOffsetMs"] = off_ms
    if args.get("muteMusicOnExport") is not None:
        m = bool(args["muteMusicOnExport"])
        aud["muteOnExport"] = m
        aud["muteMusicOnExport"] = m
    if args.get("silentTailMs") is not None:
        aud["silentTailMs"] = max(0, int(args["silentTailMs"]))
    if args.get("sfxTracks") is not None:
        film["sfxTracks"] = args["sfxTracks"]
    _write_json(fjson, film)
    return _text_res({"filmId": fid, "audio": film.get("audio"), "sfxTracks": len(film.get("sfxTracks") or [])})


def tool_render_film_mp4(args: dict) -> dict:
    fid = _slug(args["filmId"])
    fjson = _safe("films", fid, "film.json")
    if not os.path.exists(fjson):
        raise ValueError(f"Filmen '{fid}' findes ikke")
    film = _read_json(fjson)
    out_p = args.get("outPath") or os.path.join(ROOT, "exports", f"{fid}_{args.get('sceneId') or 'render'}.mp4")
    if not os.path.isabs(out_p):
        out_p = os.path.join(ROOT, out_p)
    req_fps = validate_fps(args["fps"]) if args.get("fps") is not None else None
    res = render_film_mp4(
        ROOT,
        film,
        out_p,
        scene_id=args.get("sceneId"),
        show_easter_eggs=bool(args.get("showEasterEggs", True)),
        workers=args.get("workers"),
        hw_accel=bool(args.get("hwAccel", True)),
        gpu_accel=bool(args.get("gpuAccel", True)),
        show_subtitles=bool(args.get("showSubtitles", True)),
        mute_music_on_export=args.get("muteMusicOnExport"),
        audio_start_offset_ms=args.get("audioStartOffsetMs"),
        silent_tail_ms=args.get("silentTailMs"),
        strip_audio=bool(args.get("stripAudio", False)),
        fps=req_fps,
    )
    return _text_res(res)


def tool_estimate_depth_map(args: dict) -> dict:
    img_p = args["imagePath"]
    abs_in = img_p if os.path.isabs(img_p) else os.path.join(ROOT, img_p)
    out_p = args.get("outPath") or os.path.join(
        ROOT, "library", "depth_maps", f"{os.path.splitext(os.path.basename(abs_in))[0]}_depth.png"
    )
    abs_out = out_p if os.path.isabs(out_p) else os.path.join(ROOT, out_p)
    return _text_res(estimate_depth_map(abs_in, abs_out, root=ROOT))


def tool_apply_depth_parallax_fx(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    lid = args.get("layerId")
    layer = next((l for l in sc.get("layers", []) if l.get("id") == lid), None) if lid else next(
        (l for l in sc.get("layers", []) if l.get("type") == "image"), None
    )
    if not layer:
        raise ValueError(f"Intet egnet billedlag fundet i '{sc['id']}'")
    img_ref = layer.get("file") or ""
    abs_in = img_ref if os.path.isabs(img_ref) else os.path.join(ROOT, "scenes", sc["id"], "assets", img_ref)
    if not os.path.exists(abs_in) and not os.path.isabs(img_ref):
        abs_in = os.path.join(ROOT, img_ref)
    depth_rel = args.get("depthMapPath") or f"depth_{layer['id']}.png"
    abs_depth = depth_rel if os.path.isabs(depth_rel) else os.path.join(ROOT, "scenes", sc["id"], "assets", depth_rel)
    dres = estimate_depth_map(abs_in, abs_depth, root=ROOT) if os.path.exists(abs_in) else {"backend": "external"}
    layer["depthMap"] = depth_rel
    layer["depthParallax"] = {
        "shiftX": float(args.get("shiftX", 0.9)),
        "shiftY": float(args.get("shiftY", 0.25)),
        "focusDepth": float(args.get("focusDepth", 0.58)),
        "maxShiftPx": float(args.get("maxShiftPx", 26.0)),
    }
    if float(args.get("dofBlurRadius", 0.0)) > 0.0:
        sc.setdefault("fx", {})["depthDof"] = {
            "depthMap": depth_rel,
            "focusDepth": float(args.get("focusDepth", 0.62)),
            "blurRadius": float(args.get("dofBlurRadius", 7.0)),
            "focusBand": float(args.get("focusBand", 0.16)),
        }
    _save_scene(p, sc, reason="apply_depth_parallax_fx")
    return _text_res({"sceneId": sc["id"], "layerId": layer["id"], "depthMap": depth_rel, "depthBackend": dres.get("backend")})


def tool_transcribe_audio_subtitles(args: dict) -> dict:
    aud_p = args["audioPath"]
    abs_aud = aud_p if os.path.isabs(aud_p) else os.path.join(ROOT, aud_p)
    prompt = args.get("initialPrompt") or args.get("prompt")
    return _text_res(transcribe_audio_whisper(
        abs_aud, language=str(args.get("language") or "auto"), root=ROOT, initial_prompt=prompt,
    ))


def tool_add_subtitle_track(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    cues = args.get("cues")
    if cues is None and args.get("audioPath"):
        ap = args["audioPath"]
        abs_ap = ap if os.path.isabs(ap) else os.path.join(ROOT, ap)
        prompt = args.get("initialPrompt") or args.get("prompt")
        cues = transcribe_audio_whisper(
            abs_ap, language=str(args.get("language") or "auto"), root=ROOT, initial_prompt=prompt,
        ).get("cues", [])
    lid = args.get("layerId") or f"sub_{len(sc.get('layers', [])) + 1}"
    layer = {
        "id": lid,
        "name": args.get("name") or "Subtitles (Whisper)",
        "type": "subtitle",
        "style": args.get("style") or "karaoke",
        "fontSize": int(args.get("fontSize") or 48),
        "maxWordsPerLine": int(args.get("maxWordsPerLine") or 4),
        "cues": cues or [],
        "inMs": float(args.get("inMs", 0)),
        "outMs": float(args["outMs"]) if args.get("outMs") is not None else float(sc.get("durationMs") or 5000),
    }
    if args.get("y") is not None:
        layer["y"] = int(args["y"])
    sc.setdefault("layers", []).append(layer)
    _save_scene(p, sc, reason="add_subtitle_track")
    return _text_res({"sceneId": sc["id"], "layerId": lid, "cueCount": len(layer["cues"])})


def tool_generate_voiceover_and_captions(args: dict) -> dict:
    p, sc = _load_scene_for_edit(args["sceneId"], force=bool(args.get("force", False)))
    sid = sc["id"]
    vo_name = args.get("audioFile") or "voiceover_v9.wav"
    out_wav = os.path.join(ROOT, "scenes", sid, "assets", vo_name)
    vo = generate_voiceover_wav(
        args["text"], out_wav,
        voice=str(args.get("voice") or "Daniel"),
        rate_wpm=int(args.get("rateWpm", 175)),
    )
    prompt = args.get("initialPrompt") or args.get("prompt")
    tr = transcribe_audio_whisper(out_wav, language=str(args.get("language") or "en"), root=ROOT, initial_prompt=prompt)
    sfx_entry = {"id": "vo_sfx", "file": vo_name, "atMs": float(args.get("atMs", 150.0)), "volume": 0.95}
    sc.setdefault("sfx", []).append(sfx_entry)
    sub_layer = {
        "id": args.get("layerId") or "vo_subtitles",
        "name": "Voiceover Captions",
        "type": "subtitle",
        "style": args.get("style") or "karaoke",
        "fontSize": int(args.get("fontSize") or 46),
        "cues": [
            {
                **c,
                "startMs": c["startMs"] + float(args.get("atMs", 150.0)),
                "endMs": c["endMs"] + float(args.get("atMs", 150.0)),
                "words": [
                    {**w, "startMs": w["startMs"] + float(args.get("atMs", 150.0)), "endMs": w["endMs"] + float(args.get("atMs", 150.0))}
                    for w in c.get("words", [])
                ],
            }
            for c in tr.get("cues", [])
        ],
    }
    sc.setdefault("layers", []).append(sub_layer)
    _save_scene(p, sc, reason="generate_voiceover_and_captions")
    return _text_res({"sceneId": sid, "voiceover": vo, "whisperBackend": tr.get("backend"), "cueCount": len(sub_layer["cues"])})


def tool_benchmark_metal_compositor(args: dict) -> dict:
    return _text_res(benchmark_metal_vs_cpu(
        ROOT,
        width=int(args.get("width", 1080)),
        height=int(args.get("height", 1920)),
        frames=max(2, min(16, int(args.get("frames", 6)))),
    ))


def tool_list_film_blueprints(args: dict) -> dict:
    return _text_res({"ok": True, "blueprints": list_blueprints()})


def tool_build_film_from_blueprint(args: dict) -> dict:
    abs_paths = None
    if args.get("mediaPaths"):
        abs_paths = [p if os.path.isabs(p) else os.path.join(ROOT, p) for p in args["mediaPaths"]]
    aud_p = args.get("audioPath")
    abs_aud = (aud_p if os.path.isabs(aud_p) else os.path.join(ROOT, aud_p)) if aud_p else None
    mdir = args.get("mediaDir")
    abs_mdir = (mdir if os.path.isabs(mdir) else os.path.join(ROOT, mdir)) if mdir else None
    res = build_film_from_blueprint(
        ROOT,
        film_id=args.get("filmId") or args["title"],
        title=args["title"],
        blueprint=args["blueprint"],
        media_paths=abs_paths,
        media_dir=abs_mdir,
        aspect=str(args.get("aspect") or "9:16"),
        audio_path=abs_aud,
        voiceover_text=args.get("voiceoverText"),
        voice=str(args.get("voice") or "Daniel"),
        language=str(args.get("language") or "en"),
        initial_prompt=args.get("initialPrompt"),
        enable_neural_depth=bool(args.get("enableNeuralDepth", True)),
        max_clips=int(args.get("maxClips", 12)),
        fps=validate_fps(args.get("fps"), default=30),
    )
    return _text_res(res)


def tool_generate_video_matte(args: dict) -> dict:
    src = args["videoPath"]
    out_dir = args["outDir"]
    abs_src = src if os.path.isabs(src) else os.path.join(ROOT, src)
    abs_out = out_dir if os.path.isabs(out_dir) else os.path.join(ROOT, out_dir)
    mode = args.get("mode") or args.get("subjectType") or "person"
    res = generate_video_occlusion_matte(
        ROOT,
        video_path=abs_src,
        out_dir=abs_out,
        fps=int(args.get("fps", 15)),
        target_w=int(args.get("targetW", 1080)),
        target_h=int(args.get("targetH", 1920)),
        max_frames=int(args.get("maxFrames", 180)),
        mode=mode,
        feather_px=int(args.get("featherPx", 3)),
    )
    return _text_res(res)


def tool_resolve_song_guide(args: dict) -> dict:
    out_bm = args.get("outBeatMapPath")
    if out_bm and not os.path.isabs(out_bm):
        out_bm = os.path.join(ROOT, out_bm)
    res = resolve_song_guide(
        args["query"],
        cache_dir=Path(ROOT) / ".audio_cache" / "guides",
        local_search_dirs=[Path(ROOT) / "raw-media", Path.home() / "Music"],
        scout_sections=bool(args.get("scoutSections", True)),
        prefer_full_track=bool(args.get("preferFullTrack", True)),
        section_hint=args.get("sectionHint"),
        start_sec=args.get("startSec"),
        end_sec=args.get("endSec"),
        max_duration_sec=float(args.get("maxDurationSec", 30.0)),
        pacing=str(args.get("pacing", "auto")),
        min_peak_clip_sec=(float(args["minPeakClipSec"]) if args.get("minPeakClipSec") is not None else None),
        build_map=bool(args.get("buildBeatMap", False)),
        out_beat_map_path=out_bm,
        fps=int(args.get("fps", 30)),
    )
    return _text_res(res)


def tool_analyze_music_sections(args: dict) -> dict:
    song_query = args.get("songQuery")
    ap = args.get("audioPath")
    if not ap and not song_query:
        raise ValueError("Angiv enten 'audioPath' eller 'songQuery'.")

    start_val = parse_timecode_or_sec(args.get("startSec"))
    end_val = parse_timecode_or_sec(args.get("endSec"))
    out_bm = args.get("outBeatMapPath")
    if out_bm and not os.path.isabs(out_bm):
        out_bm = os.path.join(ROOT, out_bm)
    exp_aud = args.get("exportAudioPath")
    if exp_aud and not os.path.isabs(exp_aud):
        exp_aud = os.path.join(ROOT, exp_aud)

    if song_query and not ap:
        resolved = resolve_song_guide(
            str(song_query),
            cache_dir=Path(ROOT) / ".audio_cache" / "guides",
            local_search_dirs=[Path(ROOT) / "raw-media", Path.home() / "Music"],
            scout_sections=True,
            prefer_full_track=bool(args.get("preferFullTrack", True)),
            section_hint=args.get("sectionHint"),
            start_sec=start_val,
            end_sec=end_val,
            max_duration_sec=float(args.get("maxDurationSec", 30.0)),
            pacing=str(args.get("pacing", "auto")),
            min_peak_clip_sec=(float(args["minPeakClipSec"]) if args.get("minPeakClipSec") is not None else None),
            build_map=True,
            out_beat_map_path=out_bm,
            fps=int(args.get("fps", 30)),
        )
        if not resolved.get("ok"):
            return _text_res(resolved)
        bmap = resolved["beat_map"]
        if exp_aud:
            from engine.beats import export_audio_excerpt
            export_audio_excerpt(resolved["audio_path"], exp_aud, bmap["original_start_sec"], bmap["duration_sec"])
            bmap["excerpt_audio_path"] = str(Path(exp_aud).resolve())
        legacy = {
            "bpm": bmap["bpm"],
            "beats": [int(round(t * 1000.0)) for t in bmap["beats_sec"]],
            "bars": [int(round(t * 1000.0)) for t in bmap["downbeats_sec"]],
            "accents": [int(round(t * 1000.0)) for t in bmap["accents_sec"]],
            "energyCurve": bmap["energy_curve"],
            "sections": bmap["sections"],
            "beatMap": bmap,
            "songResolution": {k: v for k, v in resolved.items() if k not in ("beat_map", "structure")},
        }
        return _text_res(legacy)

    abs_ap = ap if os.path.isabs(ap) else os.path.join(ROOT, ap)
    use_beat_map = any(
        args.get(k) is not None
        for k in ("startSec", "endSec", "autoBpm", "outBeatMapPath", "exportAudioPath", "maxDurationSec", "sectionHint")
    )
    if use_beat_map:
        raw_bpm = args.get("targetBpm") if args.get("targetBpm") is not None else args.get("bpm")
        t_bpm = None if (args.get("autoBpm") or raw_bpm is None) else float(raw_bpm)
        bmap = build_beat_map(
            abs_ap,
            start_sec=float(start_val if start_val is not None else (args.get("offsetMs") or args.get("startOffsetMs") or 0) / 1000.0),
            end_sec=end_val,
            max_duration_sec=float(args.get("maxDurationSec", 30.0)),
            target_bpm=t_bpm,
            auto_anchor=bool(args.get("autoAnchor", True)),
            fps=int(args.get("fps", 30)),
            pacing=str(args.get("pacing", "auto")),
            min_peak_clip_sec=(float(args["minPeakClipSec"]) if args.get("minPeakClipSec") is not None else None),
            out_path=out_bm,
            export_excerpt_path=exp_aud,
        )
        legacy = {
            "bpm": bmap["bpm"],
            "beats": [int(round(t * 1000.0)) for t in bmap["beats_sec"]],
            "bars": [int(round(t * 1000.0)) for t in bmap["downbeats_sec"]],
            "accents": [int(round(t * 1000.0)) for t in bmap["accents_sec"]],
            "energyCurve": bmap["energy_curve"],
            "sections": bmap["sections"],
            "beatMap": bmap,
        }
        return _text_res(legacy)
    return _text_res(analyze_music_sections(
        abs_ap,
        target_bpm=float(args.get("targetBpm") or args.get("bpm") or 112.0),
        offset_ms=int(args.get("offsetMs") if args.get("offsetMs") is not None else args.get("startOffsetMs", 0)),
        max_duration_s=float(args.get("maxDurationS", 180.0)),
    ))


def tool_build_reel_clips(args: dict) -> dict:
    return _text_res(build_reel_clips(
        ROOT,
        film_id=args["filmId"],
        media_paths=args.get("mediaPaths"),
        media_dir=args.get("mediaDir"),
        beat_map_path=args.get("beatMapPath"),
        beat_map=args.get("beatMap"),
        segment_specs=args.get("segmentSpecs"),
        theme=args.get("theme", "neon_noir"),
        aspect=args.get("aspect", "9:16"),
        fps=int(args.get("fps", 30)),
        handle_pre_ms=int(args.get("handlePreMs", 250)),
        handle_post_ms=int(args.get("handlePostMs", 500)),
        enable_neural_depth=bool(args.get("enableNeuralDepth", True)),
        render_clips=bool(args.get("renderClips", True)),
        out_dir=args.get("outDir"),
        hw_accel=bool(args.get("hwAccel", True)),
        gpu_accel=bool(args.get("gpuAccel", True)),
        workers=args.get("workers"),
    ))


def tool_build_music_video_clips(args: dict) -> dict:
    direction = args.get("direction") if args.get("direction") is not None else args.get("directionPath")
    if direction is None:
        raise ValueError("Angiv enten 'direction' (objekt) eller 'directionPath' (filsti).")
    return _text_res(build_music_video_clips(
        ROOT,
        direction=direction,
        beat_map_path=args.get("beatMapPath"),
        beat_map=args.get("beatMap"),
        media_paths=args.get("mediaPaths"),
        media_dir=args.get("mediaDir"),
        hero_resolved_map=args.get("heroResolvedMap"),
        render_clips=bool(args.get("renderClips", True)),
        out_dir=args.get("outDir"),
        hw_accel=bool(args.get("hwAccel", True)),
        gpu_accel=bool(args.get("gpuAccel", True)),
        workers=args.get("workers"),
    ))


def tool_transform_hero_images(args: dict) -> dict:
    if args.get("specs") is not None:
        return _text_res(resolve_hero_transforms(
            args["specs"],
            root=ROOT,
            max_transforms=int(args.get("maxTransforms", 6)),
        ))
    return _text_res(transform_hero_image(
        args["sourceImage"],
        str(args.get("prompt") or ""),
        root=ROOT,
        provider=str(args.get("provider") or "auto"),
        preserve_subject=bool(args.get("preserveSubject", True)),
        params=args.get("params") if isinstance(args.get("params"), dict) else None,
        allow_fallback=bool(args.get("allowFallback", True)),
    ))


def tool_list_open_feedback_pins(args: dict) -> dict:
    return _text_res(list_open_feedback_pins(
        Path(ROOT),
        film_id=args.get("filmId"),
        include_resolved=bool(args.get("includeResolved", False)),
    ))


def tool_resolve_feedback_pin(args: dict) -> dict:
    return _text_res(resolve_feedback_pin(
        Path(ROOT),
        scene_id=args["sceneId"],
        comment_id=args["commentId"],
        resolution_note=args.get("resolutionNote"),
    ))


def tool_list_projects_summary(args: dict) -> dict:
    return _text_res(list_projects_summary(Path(ROOT)))


def tool_configure_audio_ducking(args: dict) -> dict:
    return _text_res(configure_film_audio_ducking(
        Path(ROOT),
        film_id=_slug(args["filmId"]),
        enabled=bool(args.get("enabled", True)),
        duck_db=float(args.get("duckDb", -8.0)),
        attack_ms=int(args.get("attackMs", 120)),
        release_ms=int(args.get("releaseMs", 350)),
    ))


def _save_preview_if_requested(img, args: dict) -> str | None:
    out_p = args.get("outPath")
    if not out_p:
        return None
    abs_p = out_p if os.path.isabs(str(out_p)) else os.path.join(ROOT, str(out_p))
    os.makedirs(os.path.dirname(os.path.abspath(abs_p)), exist_ok=True)
    img.save(abs_p, "PNG")
    return abs_p


def _img_res_with_path(img, caption: str, out_p: str | None) -> dict:
    res = _img_res(img, caption + (f" -> {out_p}" if out_p else ""))
    if out_p:
        res["outPath"] = out_p
    return res


def tool_render_scene_preview(args: dict) -> dict:
    _, sc = _load_scene(args["sceneId"])
    t = float(args.get("tMs", 0))
    w = min(1600, max(240, int(args.get("width", 720))))
    img = render_scene_frame(
        ROOT, sc, t, width=w,
        show_subtitles=bool(args.get("showSubtitles", True)),
        hide_layer_ids=args.get("hideLayerIds"),
        hide_roles=args.get("hideRoles"),
    )
    saved = _save_preview_if_requested(img, args)
    return _img_res_with_path(img, f"Scene '{sc['id']}' ved {t/1000:.2f}s ({img.size[0]}×{img.size[1]} px)", saved)


def tool_render_scene_contact_sheet(args: dict) -> dict:
    _, sc = _load_scene(args["sceneId"])
    n = min(16, max(2, int(args.get("frames", 8))))
    cols = min(n, max(1, int(args.get("cols", 4))))
    w = min(1800, max(240, int(args.get("width", 1400))))
    img = scene_contact_sheet(
        ROOT, sc, n=n, width=w, cols=cols,
        show_subtitles=bool(args.get("showSubtitles", True)),
        hide_layer_ids=args.get("hideLayerIds"),
        hide_roles=args.get("hideRoles"),
    )
    saved = _save_preview_if_requested(img, args)
    return _img_res_with_path(img, f"Kontaktark for '{sc['id']}' ({n} billeder over {sc.get('durationMs', 0)/1000:.2f}s)", saved)


def tool_render_film_storyboard(args: dict) -> dict:
    fid = _slug(args["filmId"])
    fjson = _safe("films", fid, "film.json")
    if not os.path.exists(fjson):
        raise ValueError(f"Filmen '{fid}' findes ikke")
    film = _read_json(fjson)
    per = min(6, max(1, int(args.get("perClip", 3))))
    w = min(1800, max(240, int(args.get("width", 1400))))
    img = film_contact_sheet(
        ROOT, film, per_clip=per, width=w, cols=min(6, per * max(1, len(film.get("clips", [])))),
        show_subtitles=bool(args.get("showSubtitles", True)),
        hide_layer_ids=args.get("hideLayerIds"),
        hide_roles=args.get("hideRoles"),
    )
    saved = _save_preview_if_requested(img, args)
    return _img_res_with_path(img, f"Storyboard for filmen '{fid}' ({len(film.get('clips', []))} klip)", saved)


def tool_render_action_contact_sheet(args: dict) -> dict:
    cid, aid = _slug(args["charId"]), _slug(args["actionId"])
    w = min(1800, max(480, int(args.get("width", 1400))))
    cols = min(10, max(2, int(args.get("cols", 6))))
    img = action_contact_sheet(ROOT, cid, aid, width=w, cols=cols)
    return _img_res(img, f"Frame-kontaktark for {cid}/{aid} ({img.size[0]}×{img.size[1]} px)")


def tool_list_scene_history(args: dict) -> dict:
    return _text_res(hh_list_scene_history(
        ROOT,
        str(args.get("scene_id") or ""),
        limit=args.get("limit", 20),
        include_diff_keys=bool(args.get("include_diff_keys", True)),
    ))


def tool_rollback_scene(args: dict) -> dict:
    return _text_res(hh_rollback_scene(
        ROOT,
        str(args.get("scene_id") or ""),
        str(args.get("history_id") or ""),
        expected_revision=args.get("expected_revision"),
        reason=str(args.get("reason") or ""),
    ))


def tool_start_render(args: dict) -> dict:
    return _text_res(rj_start_render(
        ROOT,
        str(args.get("target_type") or ""),
        str(args.get("target_id") or ""),
        profile=str(args.get("profile") or "draft"),
        params=args.get("params") or None,
        force=bool(args.get("force", False)),
    ))


def tool_get_render_status(args: dict) -> dict:
    return _text_res(rj_get_render_status(
        ROOT,
        str(args.get("job_id") or ""),
        tail_lines=args.get("tail_lines", 20),
    ))


def tool_cancel_render(args: dict) -> dict:
    return _text_res(rj_cancel_render(
        ROOT,
        str(args.get("job_id") or ""),
        force=bool(args.get("force", False)),
    ))


_NEW_TOOL_WRITE_PATH_KEYS = ("outPath", "outDir", "outMp4", "outPng", "historyDir")


def _validate_path_in_allowed_roots(raw_path: str, allowed_roots: list[Path], key: str) -> str:
    s = str(raw_path or "").strip()
    if not s:
        return s
    cand = Path(s).expanduser()
    if cand.is_absolute():
        resolved = cand.resolve()
        for ar in allowed_roots:
            try:
                if resolved.is_relative_to(ar.resolve()):
                    return str(resolved)
            except (OSError, ValueError):
                continue
        raise StudioToolError("PATH_OUTSIDE_ROOT", f"{key} escapes allowed studio roots: {raw_path}")
    # Relative path: resolve strictly against studio ROOT via safe_join_root.
    return str(safe_join_root(ROOT, s))


def _validate_new_tool_args(args: dict) -> dict:
    """Enforce path containment on all 8 new production MCP dispatchers."""
    safe_args = dict(args or {})
    allowed_roots: list[Path] = [Path(ROOT).resolve()]
    env_lib = os.environ.get("STUDIO_LIBRARY_DIR") or os.environ.get("STUDIO_LIBRARY_ROOT")
    cfg_lib = Path(env_lib).expanduser().resolve() if (env_lib and env_lib.strip()) else (Path.home() / "StudioLibrary").resolve()
    allowed_roots.append(cfg_lib)

    lib_override = safe_args.get("libraryRoot")
    if lib_override is not None and str(lib_override).strip():
        safe_args["libraryRoot"] = _validate_path_in_allowed_roots(str(lib_override), allowed_roots, "libraryRoot")

    for k in _NEW_TOOL_WRITE_PATH_KEYS:
        val = safe_args.get(k)
        if val is not None and str(val).strip():
            safe_args[k] = _validate_path_in_allowed_roots(str(val), allowed_roots, k)

    return safe_args


def _wrap_new_tool(fn, args: dict) -> dict:
    try:
        safe_args = _validate_new_tool_args(args)
    except StudioToolError as exc:
        return _text_res(exc.to_envelope())
    env, preview_im = fn(safe_args, root=ROOT)
    if preview_im is not None:
        return _img_res(preview_im, json.dumps(env, ensure_ascii=False, indent=2))
    return _text_res(env)


def tool_motion_anchor(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_motion_anchor, args)


def tool_character_studio(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_character_studio, args)


def tool_photo_montage(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_photo_montage, args)


def tool_motion_pack(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_motion_pack, args)


def tool_hero_3d_asset(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_hero_3d_asset, args)


def tool_flow_bridge(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_flow_bridge, args)


def tool_design_critic(args: dict) -> dict:
    a = dict(args or {})
    if a.get("sceneId") and not a.get("targetSpec"):
        sid = str(a["sceneId"]).strip()
        if not sid or "/" in sid or ".." in sid:
            return _text_res(StudioToolError("INVALID_ARGUMENTS", f"Ugyldigt sceneId: {sid}").to_envelope())
        sjson = Path(ROOT) / "scenes" / sid / "scene.json"
        if not sjson.is_file():
            return _text_res(StudioToolError("TARGET_NOT_FOUND", f"Scene '{sid}' findes ikke.").to_envelope())
        a["targetSpec"] = json.loads(sjson.read_text(encoding="utf-8"))
    return _wrap_new_tool(run_mcp_design_critic, a)


def tool_style_pack(args: dict) -> dict:
    return _wrap_new_tool(run_mcp_style_pack, args)


def tool_audit_film_seams(args: dict) -> dict:
    return _text_res(sqa_audit_film_seams(
        ROOT,
        film_id=args.get("film_id"),
        video_path=args.get("video_path"),
        cut_timestamps_sec=args.get("cut_timestamps_sec"),
        thresholds=args.get("thresholds"),
        generate_contact_sheet=bool(args.get("generate_contact_sheet", False)),
    ))


def tool_scene_history(args: dict) -> dict:
    action = str(args.get("action") or "list").strip().lower()
    hist = SceneHistoryStore(ROOT)
    if action == "prune":
        max_mb = max(1, int(args.get("maxHistoryMb") or os.environ.get("CELSTUDIO_HISTORY_MAX_MB", "256")))
        res = hist.prune_all(max_bytes=max_mb * 1024 * 1024)
        return _text_res({"ok": True, "maxHistoryMb": max_mb, **res})

    sid = _slug(args["sceneId"])
    if action == "list":
        items = hist.list_history(sid, limit=int(args.get("limit") or 20))
        return _text_res({"ok": True, "sceneId": sid, "count": len(items), "history": items})
    if action == "rollback":
        res = hist.rollback_scene(
            sid,
            snapshot_id=args.get("snapshotId"),
            force=bool(args.get("force", False)),
        )
        return _text_res(res)
    if action == "diff":
        _, cur_sc = _load_scene(sid)
        from_snap = args.get("fromSnapshotId")
        to_snap = args.get("toSnapshotId")
        if from_snap:
            sc_a = hist.load_snapshot(sid, from_snap)
            lbl_a = str(from_snap)
        else:
            lbl_a = hist.resolve_snapshot_id(sid, current_scene=cur_sc)
            sc_a = hist.load_snapshot(sid, lbl_a)
        if to_snap:
            sc_b = hist.load_snapshot(sid, to_snap)
            lbl_b = str(to_snap)
        else:
            sc_b = cur_sc
            lbl_b = "current"

        struct_diff = diff_scenes_structural(sc_a, sc_b, from_label=lbl_a, to_label=lbl_b)
        times_ms = args.get("timesMs")
        sheet, vis_metrics = render_scene_visual_diff(
            ROOT,
            sc_a,
            sc_b,
            from_label=lbl_a,
            to_label=lbl_b,
            times_ms=times_ms,
            width=int(args.get("width") or 420),
            show_subtitles=bool(args.get("showSubtitles", True)),
        )
        out_path = args.get("outPath")
        if out_path:
            dest = out_path if os.path.isabs(out_path) else _safe(".", out_path)
            os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
            sheet.save(dest, format="PNG")
            vis_metrics["outPath"] = dest
        payload = {"ok": True, "sceneId": sid, "structuralDiff": struct_diff, "visualDiff": vis_metrics}
        return _img_res(sheet, json.dumps(payload, ensure_ascii=False, indent=2))
    raise ValueError(f"Ukendt scene_history action: '{action}'")


def tool_studio_library(args: dict) -> dict:
    action = str(args.get("action") or "status").strip().lower()
    lib = StudioLibrary(args.get("libraryRoot"))
    ov_store = OverlayTemplateStore(args.get("libraryRoot"))
    if action == "status":
        return _text_res(lib.status(celstudio_root=ROOT))
    if action == "list":
        items = lib.list_assets(
            asset_type=args.get("assetType"),
            query=args.get("query"),
            resolve_paths=bool(args.get("resolvePaths", False)),
        )
        return _text_res({"ok": True, "count": len(items), "items": items})
    if action == "get":
        return _text_res(lib.get(
            args["assetType"],
            args["assetId"],
            resolve_paths=bool(args.get("resolvePaths", True)),
        ))
    if action == "upsert":
        doc = lib.upsert(
            args["assetType"],
            args["payload"],
            copy_media=bool(args.get("copyMedia", False)),
        )
        return _text_res({"ok": True, "asset": doc})
    if action == "delete":
        removed = lib.delete(args["assetType"], args["assetId"])
        return _text_res({"ok": True, "deleted": removed})
    if action == "list_overlays":
        items = ov_store.list_templates(query=args.get("query"), resolve_paths=bool(args.get("resolvePaths", False)))
        return _text_res({"ok": True, "count": len(items), "items": items})
    if action == "get_overlay":
        return _text_res(ov_store.get(args["templateId"], resolve_paths=bool(args.get("resolvePaths", True))))
    if action == "upsert_overlay":
        pl = args.get("payload") or {}
        doc = ov_store.upsert(
            template_id=args.get("templateId") or pl.get("id") or pl.get("name"),
            name=pl.get("name") or args.get("templateId"),
            entry_html=args.get("entryHtml") or pl.get("entryHtml"),
            description=pl.get("description") or "",
            default_props=pl.get("defaultProps"),
            assets=pl.get("assets"),
            copy_files=bool(args.get("copyMedia", True)),
        )
        return _text_res({"ok": True, "template": doc})
    if action == "delete_overlay":
        return _text_res({"ok": True, "deleted": ov_store.delete(args["templateId"])})
    if action == "resolve":
        return _text_res(lib.resolve_ref(args["uri"]))
    if action == "prune_cache":
        max_mb = max(64, int(args.get("maxVideoCacheMb") or os.environ.get("CELSTUDIO_VIDEO_CACHE_MAX_MB", "2048")))
        max_hist_mb = max(1, int(args.get("maxHistoryCacheMb") or os.environ.get("CELSTUDIO_HISTORY_MAX_MB", "256")))
        max_ov_mb = max(1, int(args.get("maxOverlayCacheMb") or os.environ.get("CELSTUDIO_OVERLAY_CACHE_MAX_MB", "512")))
        ev = evict_lru_dir_cache(os.path.join(ROOT, ".video_cache"), max_mb * 1024 * 1024)
        ev_hist = SceneHistoryStore(ROOT).prune_all(max_bytes=max_hist_mb * 1024 * 1024)
        ev_ov = evict_lru_dir_cache(os.path.join(ROOT, ".overlay_cache"), max_ov_mb * 1024 * 1024)
        return _text_res({
            "ok": True,
            "maxVideoCacheMb": max_mb,
            **ev,
            "sceneHistory": {"maxHistoryCacheMb": max_hist_mb, **ev_hist},
            "overlayCache": {"maxOverlayCacheMb": max_ov_mb, **ev_ov},
        })
    raise ValueError(f"Ukendt studio_library action: '{action}'")


def tool_bridge_span(args: dict) -> dict:
    action = str(args.get("action") or "status").strip().lower()
    lib_root = args.get("libraryRoot")
    if action == "ingest":
        return _text_res(ingest_bridge_span(
            ROOT,
            args["spanId"],
            scene_id=args.get("sceneId"),
            film_id=args.get("filmId"),
            take=args.get("take"),
            force=bool(args.get("force", False)),
            library_root=lib_root,
        ))
    if action == "complete":
        return _text_res(complete_bridge_span(
            ROOT,
            args["spanId"],
            film_id=args.get("filmId"),
            scene_id=args.get("sceneId"),
            mute_music_on_export=bool(args.get("muteMusicOnExport", True)),
            audio_start_offset_ms=args.get("audioStartOffsetMs"),
            silent_tail_ms=int(args.get("silentTailMs", 0)),
            strip_audio=bool(args.get("stripAudio", False)),
            hw_accel=bool(args.get("hwAccel", True)),
            gpu_accel=bool(args.get("gpuAccel", True)),
            workers=args.get("workers"),
            library_root=lib_root,
        ))
    store = BridgeSpanStore(lib_root)
    if action == "list":
        spans = store.list_spans(status=args.get("status"), project_id=args.get("projectId"))
        return _text_res({"ok": True, "count": len(spans), "spans": spans})
    if action == "status":
        if args.get("spanId"):
            return _text_res({"ok": True, "span": store.load_span(args["spanId"])})
        spans = store.list_spans(status=args.get("status"), project_id=args.get("projectId"))
        return _text_res({"ok": True, "count": len(spans), "spans": spans})
    raise ValueError(f"Ukendt bridge_span action: '{action}'")


def tool_scout_photo_inbox(args: dict) -> dict:
    mdir = args["mediaDir"]
    abs_mdir = mdir if os.path.isabs(mdir) else os.path.join(ROOT, mdir)
    out_m = args.get("outManifestPath")
    abs_out = (out_m if os.path.isabs(out_m) else os.path.join(ROOT, out_m)) if out_m else None
    cdir = args.get("contactSheetDir")
    abs_cdir = (cdir if os.path.isabs(cdir) else os.path.join(ROOT, cdir)) if cdir else None
    res = scout_photo_inbox(
        abs_mdir,
        out_manifest_path=abs_out,
        library_root=args.get("libraryRoot"),
        cluster_radius_km=float(args.get("clusterRadiusKm", 25.0)),
        blur_threshold=float(args.get("blurThreshold", 45.0)),
        dup_hamming_max=int(args.get("dupHammingMax", 6)),
        make_contact_sheets=bool(args.get("makeContactSheets", False)),
        contact_sheet_dir=abs_cdir,
        include_videos=bool(args.get("includeVideos", False)),
        root=ROOT,
    )
    return _text_res(res)


def tool_comic_book(args: dict) -> dict:
    action = str(args.get("action") or "list").strip().lower()
    lib_root = args.get("libraryRoot")
    force = bool(args.get("force", False))

    if action == "list":
        books = list_comic_books(ROOT)
        return _text_res({"ok": True, "count": len(books), "books": books})
    if action == "get":
        return _text_res({"ok": True, "book": load_comic_book(ROOT, args["bookId"])})
    if action == "create":
        return _text_res(create_comic_book(
            ROOT,
            book_id=args.get("bookId"),
            title=str(args.get("title") or "Untitled Comic"),
            page_preset=str(args.get("pagePreset") or "web_portrait"),
            layout_template=str(args.get("layoutTemplate") or "style_atome_4"),
            style_preset=str(args.get("stylePreset") or "style_atome"),
            style_preset_ref=args.get("stylePresetRef"),
            cast=args.get("cast"),
            overwrite=bool(args.get("overwrite", False)),
        ))
    if action == "cast_from_inbox":
        mdir = args["mediaDir"]
        abs_mdir = mdir if os.path.isabs(mdir) else os.path.join(ROOT, mdir)
        return _text_res(cast_from_inbox(
            ROOT,
            args["bookId"],
            abs_mdir,
            library_root=lib_root,
            layout_template=args.get("layoutTemplate"),
            panels_per_page=args.get("panelsPerPage"),
            max_panels=args.get("maxPanels"),
            style_preset=args.get("stylePreset"),
            style_preset_ref=args.get("stylePresetRef"),
            cast=args.get("cast"),
            force=force,
        ))
    if action == "set_lock":
        return _text_res(set_comic_lock(
            ROOT,
            args["bookId"],
            bool(args.get("locked", True)),
            page_id=args.get("pageId"),
        ))
    if action == "upsert_page":
        page_data = dict(args.get("page") or {})
        if args.get("pageId") and not page_data.get("id"):
            page_data["id"] = args["pageId"]
        return _text_res(upsert_comic_page(ROOT, args["bookId"], page_data, force=force))
    if action == "upsert_panel":
        return _text_res(upsert_comic_panel(
            ROOT,
            args["bookId"],
            args["pageId"],
            args["panelId"],
            artwork=args.get("artwork"),
            lettering=args.get("lettering"),
            rect=args.get("rect"),
            order=args.get("order"),
            border_px=args.get("borderPx"),
            force=force,
        ))
    if action == "upsert_lettering":
        return _text_res(upsert_comic_lettering(
            ROOT,
            args["bookId"],
            args["pageId"],
            args["panelId"],
            list(args.get("bubbles") or []),
            force=force,
        ))
    if action == "render_preview":
        out_p = args.get("outPath")
        abs_out = (out_p if os.path.isabs(out_p) else os.path.join(ROOT, out_p)) if out_p else None
        return _text_res(render_comic_preview(
            ROOT,
            args["bookId"],
            page_id=args.get("pageId"),
            out_path=abs_out,
            library_root=lib_root,
            include_lettering=bool(args.get("includeLettering", True)),
            max_cache_mb=int(args.get("maxCacheMb", 512)),
        ))
    raise ValueError(f"Ukendt comic_book action: '{action}'")


def tool_comic_qa(args: dict) -> dict:
    action = str(args.get("action") or "validate").strip().lower()
    lib_root = args.get("libraryRoot")
    detect_subj = bool(args.get("detectSubjects", True))
    if action == "validate":
        return _text_res(validate_comic_book(
            ROOT,
            args["bookId"],
            page_id=args.get("pageId"),
            library_root=lib_root,
            detect_subjects=detect_subj,
            min_font_px=int(args.get("minFontPx", 10)),
            max_words_per_bubble=int(args.get("maxWordsPerBubble", 32)),
            subject_overlap_threshold=float(args.get("subjectOverlapThreshold", 0.15)),
        ))
    if action == "auto_fix":
        return _text_res(auto_fix_comic_book(
            ROOT,
            args["bookId"],
            page_id=args.get("pageId"),
            max_retries=int(args.get("maxRetries", 2)),
            library_root=lib_root,
            detect_subjects=detect_subj,
            force=bool(args.get("force", False)),
        ))
    raise ValueError(f"Ukendt comic_qa action: '{action}'")


def tool_comic_export(args: dict) -> dict:
    action = str(args.get("action") or "pdf").strip().lower()
    lib_root = args.get("libraryRoot")
    enforce_qa = bool(args.get("enforceQa", True))
    page_ids = args.get("pageIds")
    max_cache_mb = int(args.get("maxCacheMb", 512))
    out_raw = args.get("outPath") or args.get("outDir")
    abs_out = (out_raw if os.path.isabs(out_raw) else os.path.join(ROOT, out_raw)) if out_raw else None

    if action == "png":
        return _text_res(export_comic_pngs(
            ROOT,
            args["bookId"],
            out_dir=abs_out,
            page_ids=page_ids,
            enforce_qa=enforce_qa,
            library_root=lib_root,
            max_cache_mb=max_cache_mb,
        ))
    if action == "pdf":
        return _text_res(export_comic_pdf(
            ROOT,
            args["bookId"],
            out_path=abs_out,
            page_ids=page_ids,
            enforce_qa=enforce_qa,
            jpeg_quality=int(args.get("jpegQuality", 92)),
            library_root=lib_root,
            max_cache_mb=max_cache_mb,
        ))
    if action == "cbz":
        return _text_res(export_comic_cbz(
            ROOT,
            args["bookId"],
            out_path=abs_out,
            page_ids=page_ids,
            enforce_qa=enforce_qa,
            library_root=lib_root,
            max_cache_mb=max_cache_mb,
        ))
    if action == "bridge_span":
        return _text_res(export_comic_bridge_span(
            ROOT,
            args["bookId"],
            span_id=args.get("spanId"),
            page_ids=page_ids,
            panel_ids=args.get("panelIds"),
            fps=args.get("fps"),
            aspect=args.get("aspect"),
            sec_per_panel=float(args.get("secPerPanel", 2.0)),
            take=str(args.get("take") or "A"),
            enforce_qa=enforce_qa,
            strip_audio=bool(args.get("stripAudio", False)),
            audio_start_offset_ms=int(args.get("audioStartOffsetMs", 0)),
            silent_tail_ms=int(args.get("silentTailMs", 0)),
            hw_accel=bool(args.get("hwAccel", True)),
            library_root=lib_root,
            max_cache_mb=max_cache_mb,
            allow_fps_override=bool(args.get("allowFpsOverride", False)),
        ))
    raise ValueError(f"Ukendt comic_export action: '{action}'")


# ---------- MCP værktøjs-katalog (55 tools) ----------
def tool_align_lyrics(args: dict) -> dict:
    audio_path = args.get("audioPath")
    if not audio_path:
        raise ValueError("audioPath er påkrævet.")
    res = run_align_lyrics(
        audio_path,
        lyrics_text=args.get("lyricsText"),
        lyrics_file=args.get("lyricsFile"),
        model_name=str(args.get("modelName") or "base"),
        language=str(args.get("language") or "en"),
        cache_dir=args.get("cacheDir"),
        root=ROOT,
        out_path=args.get("outPath"),
    )
    return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))


def tool_render_blender_clip(args: dict) -> dict:
    tpl = args.get("template")
    if not tpl:
        raise ValueError("template er påkrævet (cel_3d_typography, style_atome_stage, splat_camera_pass eller scriptsti).")
    res = run_render_blender_clip(
        tpl,
        params=args.get("params") if isinstance(args.get("params"), dict) else None,
        width=int(args.get("width", 1080)),
        height=int(args.get("height", 1920)),
        fps=int(args.get("fps", 30)),
        duration_sec=float(args.get("durationSec", 2.0)),
        transparent_rgba=args.get("transparentRgba"),
        beat_map=args.get("beatMap"),
        beat_map_path=args.get("beatMapPath"),
        lyrics_map=args.get("lyricsMap"),
        lyrics_map_path=args.get("lyricsMapPath"),
        start_sec=float(args.get("startSec", 0.0)),
        root=ROOT,
        cache_dir=args.get("cacheDir"),
        out_path=args.get("outPath"),
        encode_video=bool(args.get("encodeVideo", True)),
        keep_rgba_frames=args.get("keepRgbaFrames"),
        max_batch_frames=int(args.get("maxBatchFrames", 60)),
        render_profile=normalize_render_profile(args.get("renderProfile")),
    )
    return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))


# ---------- Compact MCP Profile (v11.2.0: 5 high-level tools) ----------
def tool_analyze_audio_and_lyrics(args: dict) -> dict:
    has_audio = bool(args.get("audioPath") or args.get("songQuery"))
    has_lyrics = bool(args.get("lyricsText") or args.get("lyricsFile") or args.get("alignLyrics"))
    if not has_audio and not has_lyrics:
        raise ValueError("Angiv enten 'audioPath'/'songQuery' eller 'lyricsText'/'lyricsFile'.")

    audio_payload = None
    if has_audio:
        if args.get("songQuery") and not args.get("audioPath") and args.get("buildBeatMap") is False:
            raw_res = tool_resolve_song_guide({"query": args["songQuery"], **args})
        else:
            raw_res = tool_analyze_music_sections(args)
        audio_payload = json.loads(raw_res["content"][0]["text"])

    lyrics_payload = None
    if has_lyrics:
        ap = args.get("audioPath")
        if not ap and isinstance(audio_payload, dict):
            bm = audio_payload.get("beatMap") or {}
            ap = bm.get("excerpt_audio_path") or bm.get("source_audio_path") or (audio_payload.get("songResolution") or {}).get("audio_path")
        if not ap:
            raise ValueError("alignLyrics kræver 'audioPath' (eller en løst 'songQuery').")
        lyrics_payload = run_align_lyrics(
            ap,
            lyrics_text=args.get("lyricsText"),
            lyrics_file=args.get("lyricsFile"),
            model_name=str(args.get("modelName") or "base"),
            language=str(args.get("language") or "en"),
            cache_dir=args.get("cacheDir"),
            root=ROOT,
            out_path=args.get("lyricsOutPath") or args.get("outPath"),
        )

    out = {"ok": True}
    if audio_payload is not None:
        out["audio"] = audio_payload
    if lyrics_payload is not None:
        out["lyrics"] = lyrics_payload
    return _ok_text(json.dumps(out, ensure_ascii=False, indent=2))


def tool_build_contact_sheet(args: dict) -> dict:
    if args.get("sceneId"):
        return tool_render_scene_contact_sheet(args)
    if args.get("filmId"):
        return tool_render_film_storyboard(args)
    media_dir = args.get("mediaDir")
    if not media_dir:
        raise ValueError("Angiv 'mediaDir', 'sceneId' eller 'filmId'.")

    from PIL import Image, ImageDraw, ImageFont, ImageOps
    import math

    mdir = Path(media_dir)
    if not mdir.is_absolute():
        mdir = Path(ROOT) / mdir
    mdir = mdir.resolve()
    if not mdir.is_dir():
        raise FileNotFoundError(f"Fotomappe ikke fundet: {mdir}")

    exts = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
    files = sorted(p for p in mdir.iterdir() if p.is_file() and p.suffix.lower() in exts and not p.name.startswith("."))
    if not files:
        raise ValueError(f"Ingen billeder fundet i: {mdir}")

    limit = max(1, int(args.get("maxItems", 24)))
    if len(files) > limit:
        step = len(files) / float(limit)
        files = [files[min(len(files) - 1, int(round(i * step)))] for i in range(limit)]
    cols = max(1, min(8, int(args.get("cols", 4))))
    rows = math.ceil(len(files) / float(cols))
    cw, ch = int(args.get("cellW", 270)), int(args.get("cellH", 360))
    sheet = Image.new("RGB", (cols * cw, rows * ch), (14, 14, 18))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    items = []
    for idx, fp in enumerate(files, 1):
        with Image.open(fp) as raw:
            im = ImageOps.exif_transpose(raw).convert("RGB")
            thumb = ImageOps.fit(im, (cw, ch), method=Image.Resampling.LANCZOS)
        col, row = (idx - 1) % cols, (idx - 1) // cols
        x, y = col * cw, row * ch
        sheet.paste(thumb, (x, y))
        draw.rectangle([x, y, x + cw, y + 22], fill=(8, 8, 12))
        draw.text((x + 6, y + 4), f"#{idx:02d} {fp.name[:22]}", fill=(255, 240, 120), font=font)
        items.append({"index": idx, "name": fp.name, "path": str(fp)})

    saved = _save_preview_if_requested(sheet, args)
    payload = json.dumps(
        {
            "ok": True,
            "count": len(items),
            "mediaDir": str(mdir),
            "width": sheet.size[0],
            "height": sheet.size[1],
            "outPath": saved,
            "items": items,
        },
        ensure_ascii=False,
        indent=2,
    )
    return _img_res_with_path(sheet, payload, saved)


def tool_validate_or_patch_direction(args: dict) -> dict:
    action = str(args.get("action") or ("patch" if (args.get("patch") or args.get("ops")) else "validate")).strip().lower()
    target = args.get("direction") if args.get("direction") is not None else args.get("directionPath")
    if target is None:
        raise ValueError("Angiv enten 'direction' (objekt) eller 'directionPath' (filsti).")
    if isinstance(target, (str, Path)) and not os.path.isabs(str(target)):
        target = os.path.join(ROOT, str(target))

    if action == "patch":
        ops = list(args.get("patch") if args.get("patch") is not None else (args.get("ops") or []))
        res = apply_direction_patch(
            target,
            ops,
            dry_run=bool(args.get("dryRun", True)),
            validate=bool(args.get("validate", True)),
        )
        return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))

    if isinstance(target, (str, Path)):
        raw_doc = _read_json(str(target))
    else:
        raw_doc = dict(target)

    if action == "upgrade":
        upgraded = upgrade_direction_to_v2(raw_doc)
        val = validate_direction(upgraded) if bool(args.get("validate", True)) else upgraded
        ig_issues = check_overlay_layers_universal_ig_2026(val)
        return _ok_text(json.dumps({"ok": True, "direction": val, "ig2026Issues": ig_issues}, ensure_ascii=False, indent=2))

    if action in ("validate", "check_ig_2026"):
        val = validate_direction(raw_doc)
        ig_issues = check_overlay_layers_universal_ig_2026(val)
        return _ok_text(json.dumps({
            "ok": len(ig_issues) == 0 if action == "check_ig_2026" else True,
            "valid": True,
            "direction": val,
            "ig2026Issues": ig_issues,
        }, ensure_ascii=False, indent=2))

    raise ValueError(f"Ukendt validate_or_patch_direction action: '{action}'")


def tool_render_cel_project(args: dict) -> dict:
    eff_profile = normalize_render_profile(args.get("renderProfile"))
    if args.get("blueprint"):
        bp_res = json.loads(tool_build_film_from_blueprint(args)["content"][0]["text"])
        if not bool(args.get("renderFilm", False)) and not args.get("outPath"):
            return _ok_text(json.dumps(bp_res, ensure_ascii=False, indent=2))
        fid = bp_res["filmId"]
        fjson = _safe("films", _slug(fid), "film.json")
        film = _read_json(fjson)
        out_p = args.get("outPath") or os.path.join(ROOT, "exports", f"{_slug(fid)}_render.mp4")
        if not os.path.isabs(out_p):
            out_p = os.path.join(ROOT, out_p)
        rf = render_film_mp4(
            ROOT, film, out_p,
            hw_accel=bool(args.get("hwAccel", True)),
            gpu_accel=bool(args.get("gpuAccel", True)),
            workers=args.get("workers"),
            strip_audio=bool(args.get("stripAudio", False)),
            render_profile=eff_profile,
            dual_export=bool(args.get("dualExport", False)),
            silent_out_mp4=args.get("silentOutPath"),
        )
        return _ok_text(json.dumps({"ok": True, "blueprint": bp_res, "render": rf}, ensure_ascii=False, indent=2))

    direction = args.get("direction") if args.get("direction") is not None else args.get("directionPath")
    if direction is not None:
        if isinstance(direction, (str, Path)) and not os.path.isabs(str(direction)):
            direction = os.path.join(ROOT, str(direction))
        bm_path = args.get("beatMapPath")
        if bm_path and not os.path.isabs(str(bm_path)):
            bm_path = os.path.join(ROOT, str(bm_path))
        mv_res = build_music_video_clips(
            ROOT,
            direction=direction,
            beat_map_path=bm_path,
            beat_map=args.get("beatMap"),
            media_paths=args.get("mediaPaths"),
            media_dir=args.get("mediaDir"),
            hero_resolved_map=args.get("heroResolvedMap"),
            render_clips=bool(args.get("renderClips", not bool(args.get("renderFilm", False)))),
            out_dir=args.get("outDir"),
            hw_accel=bool(args.get("hwAccel", True)),
            gpu_accel=bool(args.get("gpuAccel", True)),
            workers=args.get("workers"),
            render_profile=eff_profile,
        )
        if bool(args.get("renderFilm", False)) or args.get("outPath"):
            film = _read_json(mv_res["filmJsonPath"])
            out_p = args.get("outPath") or os.path.join(ROOT, "exports", f"{_slug(mv_res['filmId'])}_{eff_profile}.mp4")
            if not os.path.isabs(out_p):
                out_p = os.path.join(ROOT, out_p)
            rf = render_film_mp4(
                ROOT, film, out_p,
                hw_accel=bool(args.get("hwAccel", True)),
                gpu_accel=bool(args.get("gpuAccel", True)),
                workers=args.get("workers"),
                strip_audio=bool(args.get("stripAudio", False)),
                render_profile=eff_profile,
                dual_export=bool(args.get("dualExport", False)),
                silent_out_mp4=args.get("silentOutPath"),
            )
            mv_res["render"] = rf
        return _ok_text(json.dumps(mv_res, ensure_ascii=False, indent=2))

    fid_raw = args.get("filmId")
    if not fid_raw:
        raise ValueError("Angiv 'direction'/'directionPath', 'blueprint' eller 'filmId'.")
    fid = _slug(fid_raw)
    fjson = _safe("films", fid, "film.json")
    if not os.path.exists(fjson):
        raise ValueError(f"Filmen '{fid}' findes ikke")
    film = _read_json(fjson)
    out_p = args.get("outPath") or os.path.join(ROOT, "exports", f"{fid}_{args.get('sceneId') or eff_profile}.mp4")
    if not os.path.isabs(out_p):
        out_p = os.path.join(ROOT, out_p)
    req_fps = validate_fps(args["fps"]) if args.get("fps") is not None else None
    rf = render_film_mp4(
        ROOT, film, out_p,
        scene_id=args.get("sceneId"),
        show_easter_eggs=bool(args.get("showEasterEggs", True)),
        workers=args.get("workers"),
        hw_accel=bool(args.get("hwAccel", True)),
        gpu_accel=bool(args.get("gpuAccel", True)),
        show_subtitles=bool(args.get("showSubtitles", True)),
        mute_music_on_export=args.get("muteMusicOnExport"),
        audio_start_offset_ms=args.get("audioStartOffsetMs"),
        silent_tail_ms=args.get("silentTailMs"),
        strip_audio=bool(args.get("stripAudio", False)),
        fps=req_fps,
        render_profile=eff_profile,
        dual_export=bool(args.get("dualExport", False)),
        silent_out_mp4=args.get("silentOutPath"),
    )
    if args.get("runQa") and isinstance(rf, dict) and rf.get("path"):
        from engine.render_qa import run_render_qa
        rf["qa"] = run_render_qa(rf["path"], root=ROOT, film_id=args.get("filmId"), scene_id=args.get("sceneId"))
    return _ok_text(json.dumps(rf, ensure_ascii=False, indent=2))


def tool_studio_preflight(args: dict) -> dict:
    from engine.preflight import run_preflight
    res = run_preflight(root=ROOT, min_free_gb=float(args.get("minFreeGb", 2.0)))
    return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))


def tool_qa_rendered_video(args: dict) -> dict:
    from engine.render_qa import run_render_qa
    mp4 = args.get("mp4Path") or args.get("path")
    if not mp4:
        raise ValueError("mp4Path er påkrævet.")
    res = run_render_qa(
        mp4,
        root=ROOT,
        scene_id=args.get("sceneId"),
        film_id=args.get("filmId"),
        black_min_dur=float(args.get("blackMinDur", 0.25)),
        freeze_min_dur=float(args.get("freezeMinDur", 1.5)),
        sample_frames=int(args.get("sampleFrames", 6)),
    )
    return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))


def tool_draft_film_variants(args: dict) -> dict:
    from engine.draft_pipeline import draft_pipeline_status, run_draft_pipeline
    draft_id = str(args.get("draftId") or args.get("title") or "draft")
    if args.get("statusOnly"):
        res = draft_pipeline_status(ROOT, draft_id)
        return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))
    res = run_draft_pipeline(
        root=ROOT,
        draft_id=draft_id,
        media_dir=args.get("mediaDir"),
        media_paths=args.get("mediaPaths"),
        title=str(args.get("title") or draft_id),
        audio_path=args.get("audioPath"),
        variants=args.get("variants"),
        aspect=str(args.get("aspect") or "9:16"),
        fps=int(args.get("fps") or 24),
        max_clips=int(args.get("maxClips") or 8),
        render_profile=str(args.get("renderProfile") or "proxy"),
        enable_neural_depth=bool(args.get("enableNeuralDepth", False)),
        workers=int(args.get("workers") or 2),
        hw_accel=bool(args.get("hwAccel", True)),
        gpu_accel=bool(args.get("gpuAccel", False)),
        resume=bool(args.get("resume", True)),
        run_qa=bool(args.get("runQa", True)),
    )
    return _ok_text(json.dumps(res, ensure_ascii=False, indent=2))


TOOLS = [
    ("list_project", "Vis oversigt over alle karakterer, handlinger, scener og film i CelStudio.",
     {"type": "object", "properties": {}}, tool_list_project),
    ("get_scene", "Hent alle detaljer (lag, keyframes, kamera, fx, billedformat) for en scene.",
     {"type": "object", "required": ["sceneId"], "properties": {"sceneId": {"type": "string"}}}, tool_get_scene),
    ("create_scene", "Opret en ny scene i valgfrit billedformat (9:16, 4:5, 1:1 eller 16:9) og fps (24, 25, 30).",
     {"type": "object", "required": ["name"], "properties": {
         "name": {"type": "string"}, "sceneId": {"type": "string"},
         "aspect": {"type": "string", "enum": ["9:16", "4:5", "1:1", "16:9"]},
         "durationMs": {"type": "integer"}, "fps": {"type": "integer", "enum": list(ALLOWED_FPS)},
         "styleMode": {"type": "string"}, "fx": {"type": "object"}}}, tool_create_scene),
    ("set_camera_keyframe", "Sæt kamera-keyframe (pan x/y, zoom 0.5–3.5×, focalX/Y og easing-kurve).",
     {"type": "object", "required": ["sceneId", "tMs"], "properties": {
         "sceneId": {"type": "string"}, "tMs": {"type": "number"},
         "x": {"type": "number"}, "y": {"type": "number"}, "zoom": {"type": "number"},
         "focalX": {"type": "number"}, "focalY": {"type": "number"},
         "ease": {"type": "string"}}}, tool_set_camera_keyframe),
    ("upsert_layer_keyframe", "Sæt bevægelses-keyframe (x, y, scale, scaleX/Y, rot, arc, arcX, opacity, ease/cubic-bezier).",
     {"type": "object", "required": ["sceneId", "layerId", "tMs"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"}, "tMs": {"type": "number"},
         "x": {"type": "number"}, "y": {"type": "number"}, "scale": {"type": "number"},
         "scaleX": {"type": "number"}, "scaleY": {"type": "number"}, "rot": {"type": "number"},
         "arc": {"type": "number"}, "arcX": {"type": "number"}, "opacity": {"type": "number"},
         "ease": {"type": "string"}}}, tool_upsert_layer_keyframe),
    ("add_bubble", "Tilføj taleboble, tænkeboble, råb, comicTitle, comicSfx, factBox eller badge.",
     {"type": "object", "required": ["sceneId", "text"], "properties": {
         "sceneId": {"type": "string"}, "text": {"type": "string"}, "layerId": {"type": "string"},
         "bubbleStyle": {"type": "string"}, "tailDir": {"type": "string"},
         "x": {"type": "number"}, "y": {"type": "number"}, "fontSize": {"type": "integer"},
         "inMs": {"type": "number"}, "outMs": {"type": "number"}, "eyebrow": {"type": "string"},
         "parentLayerId": {"type": "string"}, "popAnim": {"type": "boolean"}, "lineBoil": {"type": ["boolean", "object"]}}}, tool_add_bubble),
    ("add_layer", "Tilføj lag (image, video, character, particles, mouth, eyeBlink, expression, vectorOverlay, webOverlay, inkPath, titleCard, subtitle).",
     {"type": "object", "required": ["sceneId", "type"], "properties": {
         "sceneId": {"type": "string"}, "type": {"type": "string", "enum": ["image", "video", "character", "particles", "mouth", "eyeBlink", "expression", "vectorOverlay", "webOverlay", "inkPath", "titleCard", "subtitle"]},
         "layerId": {"type": "string"}, "name": {"type": "string"}, "file": {"type": "string"},
         "charId": {"type": "string"}, "actionClips": {"type": "array"}, "config": {"type": "object"},
         "preset": {"type": "string"}, "svg": {"type": "string"}, "animate": {"type": "object"},
         "template": {"type": "string"}, "templateRef": {"type": "string"}, "props": {"type": "object"},
         "requireNonEmpty": {"type": "boolean"}, "safeZoneCheck": {"type": "boolean"},
         "postGrade": {"type": "boolean"}, "role": {"type": "string"}, "safeBox": {"type": "array"},
         "text": {"type": "string"}, "fadeInMs": {"type": "number"}, "fadeOutMs": {"type": "number"},
         "elements": {"type": "array"},
         "x": {"type": "number"}, "y": {"type": "number"}, "scale": {"type": "number"},
         "pivotX": {"type": "number"}, "pivotY": {"type": "number"}, "parallax": {"type": "number"},
         "blendMode": {"type": "string"}, "photoStyle": {"type": ["number", "object"]},
         "watercolorMask": {"type": "object"}, "scrapbookFrame": {"type": ["boolean", "object"]},
         "freezeFrame": {"type": "object"}, "fit": {"type": "string"},
         "depthMap": {"type": "string"}, "depthParallax": {"type": ["boolean", "object"]},
         "style": {"type": "string"}, "fontSize": {"type": "integer"}, "maxWordsPerLine": {"type": "integer"}, "cues": {"type": "array"},
         "liveActionMatch": {"type": ["boolean", "object"]}, "occlusionMask": {"type": "string"}, "occlusionMatteDir": {"type": ["string", "null"]},
         "inMs": {"type": "number"}, "outMs": {"type": "number"}}}, tool_add_layer),
    ("delete_layer", "Fjern et lag fra en scene.",
     {"type": "object", "required": ["sceneId", "layerId"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"}}}, tool_delete_layer),
    ("update_layer", "Opdatér pivot, lineBoil, breathing, contactShadow, liveActionMatch, occlusionMask, footLock, motionBlur m.m.",
     {"type": "object", "required": ["sceneId", "layerId"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"},
         "visible": {"type": "boolean"}, "opacity": {"type": "number"},
         "inMs": {"type": ["number", "null"]}, "outMs": {"type": ["number", "null"]},
         "parallax": {"type": "number"}, "flipX": {"type": "boolean"}, "text": {"type": "string"},
         "pivotX": {"type": "number"}, "pivotY": {"type": "number"},
         "lineBoil": {"type": ["boolean", "object", "null"]}, "breathing": {"type": ["boolean", "object", "null"]},
         "contactShadow": {"type": ["boolean", "object", "null"]}, "footLock": {"type": ["object", "null"]},
         "motionBlur": {"type": ["boolean", "object", "null"]}, "liveActionMatch": {"type": ["boolean", "object", "null"]},
         "occlusionMask": {"type": ["string", "null"]}, "occlusionMatteDir": {"type": ["string", "null"]}, "parent": {"type": ["object", "null"]}, "bob": {"type": "object"},
         "preset": {"type": "string"}, "config": {"type": "object"}, "svg": {"type": "string"},
         "animate": {"type": "object"}, "postGrade": {"type": ["boolean", "null"]}, "safeBox": {"type": "array"},
         "template": {"type": "string"}, "templateRef": {"type": "string"}, "props": {"type": "object"},
         "requireNonEmpty": {"type": "boolean"}, "safeZoneCheck": {"type": "boolean"},
         "file": {"type": "string"}, "elements": {"type": "array"}}}, tool_update_layer),
    ("update_scene_fx", "Konfigurér Multiplane DOF, liveActionMatch, handheld kameradrift, ambient partikler, filmGrade og scene-SFX.",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "styleMode": {"type": "string"},
         "dof": {"type": ["object", "null"]}, "handheld": {"type": ["boolean", "object", "null"]},
         "ambient": {"type": ["object", "null"]}, "filmGrade": {"type": ["boolean", "object", "null"]},
         "liveActionMatch": {"type": ["boolean", "object", "null"]},
         "sfx": {"type": "array"}, "speedLines": {"type": "number"}}}, tool_update_scene_fx),
    ("build_puppet_rig", "Byg et leddelt 2D puppet-rig med pivots, parent-kæde, kontaktskygge og vejrtrækning.",
     {"type": "object", "required": ["sceneId", "rigId", "parts"], "properties": {
         "sceneId": {"type": "string"}, "rigId": {"type": "string"},
         "baseX": {"type": "number"}, "baseY": {"type": "number"},
         "parts": {"type": "array"}}}, tool_build_puppet_rig),
    ("detect_character_anchors", "Autodetektér head, eyes, mouth, shoulders, hands, feet og groundY på en karakter-PNG.",
     {"type": "object", "properties": {
         "imagePath": {"type": "string"}, "charId": {"type": "string"}, "actionId": {"type": "string"}}}, tool_detect_character_anchors),
    ("apply_acting_preset", f"Anvend 1-kalds skuespil-preset på et lag: {', '.join(ACTING_PRESETS)}.",
     {"type": "object", "required": ["sceneId", "layerId", "preset"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"},
         "preset": {"type": "string", "enum": list(ACTING_PRESETS)},
         "startMs": {"type": "number"}, "durationMs": {"type": "number"}, "opts": {"type": "object"}}}, tool_apply_acting_preset),
    ("add_eye_blink", "Tilføj organisk øjenblink-lag automatisk snappet til karakterens eyes-landmark.",
     {"type": "object", "required": ["sceneId", "parentLayerId"], "properties": {
         "sceneId": {"type": "string"}, "parentLayerId": {"type": "string"}, "layerId": {"type": "string"},
         "eyeWidth": {"type": "integer"}, "intervalMs": {"type": "number"}, "skinColor": {"type": "string"},
         "inMs": {"type": "number"}, "outMs": {"type": "number"}}}, tool_add_eye_blink),
    ("track_video_point", "Track et objekt i real-life video (NCC 2D-tracker) og generér/tilknyt keyframes.",
     {"type": "object", "required": ["videoPath", "xNorm", "yNorm"], "properties": {
         "videoPath": {"type": "string"}, "xNorm": {"type": "number"}, "yNorm": {"type": "number"},
         "sceneId": {"type": "string"}, "layerId": {"type": "string"},
         "targetW": {"type": "integer"}, "targetH": {"type": "integer"}, "fps": {"type": "integer"},
         "offsetX": {"type": "number"}, "offsetY": {"type": "number"}, "inMs": {"type": "number"}}}, tool_track_video_point),
    ("validate_scene_qa", "Kør pre-render QA-kontrol: Instagram Safe Zones, læsehastighed, ansigtsoverlap, FPS, silent tail og manglende filer.",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "filmId": {"type": "string"}, "silentTailMs": {"type": "integer"}}}, tool_validate_scene_qa),
    ("segment_and_slice_depth", "Split foto i 2.5D dybdelag (bg, mid, fg) + geometri-låst ink overlay via Apple Vision.",
     {"type": "object", "required": ["imagePath"], "properties": {
         "imagePath": {"type": "string"}, "outDir": {"type": "string"}, "mode": {"type": "string"}}}, tool_segment_and_slice_depth),
    ("extract_photo_ink", "Udtræk ren håndtegnet blækkontur (RGBA) med præcis samme geometri som et foto.",
     {"type": "object", "required": ["imagePath", "outPath"], "properties": {
         "imagePath": {"type": "string"}, "outPath": {"type": "string"},
         "strength": {"type": "number"}, "transparentBg": {"type": "boolean"}}}, tool_extract_photo_ink),
    ("track_video_planar", "Track 2 punkter i video (position, rotation og skala) så tegninger følger håndholdte skud.",
     {"type": "object", "required": ["videoPath", "x1Norm", "y1Norm", "x2Norm", "y2Norm"], "properties": {
         "videoPath": {"type": "string"}, "x1Norm": {"type": "number"}, "y1Norm": {"type": "number"},
         "x2Norm": {"type": "number"}, "y2Norm": {"type": "number"},
         "sceneId": {"type": "string"}, "layerId": {"type": "string"},
         "targetW": {"type": "integer"}, "targetH": {"type": "integer"}, "fps": {"type": "integer"},
         "offsetX": {"type": "number"}, "offsetY": {"type": "number"}, "scale": {"type": "number"}, "inMs": {"type": "number"}}}, tool_track_video_planar),
    ("add_ink_path_layer", "Tilføj animeret selvtegnende blæk-rute, pil eller rejse-doodle med markører.",
     {"type": "object", "required": ["sceneId", "points"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"}, "points": {"type": "array"},
         "curved": {"type": "boolean"}, "color": {"type": "string"}, "width": {"type": "integer"},
         "drawStartMs": {"type": "number"}, "drawEndMs": {"type": "number"},
         "arrowEnd": {"type": "boolean"}, "markers": {"type": "array"}, "label": {"type": "string"}, "parallax": {"type": "number"}}}, tool_add_ink_path_layer),
    ("build_freeze_sketch_beat", "Tilføj Freeze-Sketch beat på et videolag: frys video -> akvarel/blæk -> note -> tilbage til video.",
     {"type": "object", "required": ["sceneId", "layerId"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"},
         "atMs": {"type": "number"}, "holdMs": {"type": "number"}, "styleStrength": {"type": "number"},
         "doodleText": {"type": "string"}, "doodleX": {"type": "number"}, "doodleY": {"type": "number"}}}, tool_build_freeze_sketch_beat),
    ("import_chroma_action", "Udtræk frames fra video og frilæg chroma-baggrund (green/blue/white) til lokal CelStudio action.",
     {"type": "object", "required": ["videoPath", "charId", "actionId"], "properties": {
         "videoPath": {"type": "string"}, "charId": {"type": "string"}, "actionId": {"type": "string"},
         "fps": {"type": "integer"}, "chromaColor": {"type": "string", "enum": ["green", "blue", "white"]},
         "despill": {"type": "boolean"}}}, tool_import_chroma_action),
    ("extract_scene_anchor", "Udtræk start/slut-frame + farve/lysprofil fra Scene N som anker til Scene N+1 / Flow.",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "at": {"type": ["string", "number"]},
         "outPath": {"type": "string"}, "width": {"type": "integer"}}}, tool_extract_scene_anchor),
    ("generate_lipsync_layer", "Analysér tale-lyd og opret automatisk lip-sync mouth-lag (auto-snapper til mouth-landmark).",
     {"type": "object", "required": ["sceneId", "audioPath"], "properties": {
         "sceneId": {"type": "string"}, "audioPath": {"type": "string"}, "layerId": {"type": "string"},
         "x": {"type": "number"}, "y": {"type": "number"}, "mouthSize": {"type": "integer"},
         "parentLayerId": {"type": "string"}, "fps": {"type": "integer"}, "inMs": {"type": "number"}}}, tool_generate_lipsync_layer),
    ("get_gap_report", "Kør Gap Detector på en karakterhandling for at finde hakkende overgange.",
     {"type": "object", "required": ["charId", "actionId"], "properties": {
         "charId": {"type": "string"}, "actionId": {"type": "string"}}}, tool_get_gap_report),
    ("apply_timing_preset", "Anvend timing-preset (12fps, 24fps, ease, disney) på en karakterhandling.",
     {"type": "object", "required": ["charId", "actionId", "preset"], "properties": {
         "charId": {"type": "string"}, "actionId": {"type": "string"},
         "preset": {"type": "string"}}}, tool_apply_timing_preset),
    ("run_rife_action", "Generér lokal Metal RIFE 2x/4x interpolation for en karakterhandling.",
     {"type": "object", "required": ["charId", "actionId"], "properties": {
         "charId": {"type": "string"}, "actionId": {"type": "string"},
         "factor": {"type": "integer"}, "modelName": {"type": "string"}}}, tool_run_rife_action),
    ("create_film", "Opret en tom eller forudfyldt film.json i valgfrit format (9:16, 4:5, 1:1, 16:9) og fps (24/25/30).",
     {"type": "object", "required": ["filmId"], "properties": {
         "filmId": {"type": "string"}, "name": {"type": "string"},
         "aspect": {"type": "string", "enum": ["9:16", "4:5", "1:1", "16:9"]},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS)},
         "clips": {"type": "array"}, "audio": {"type": "object"},
         "sfxTracks": {"type": "array"}, "overwrite": {"type": "boolean"}}}, tool_create_film),
    ("update_film_clips", "Sæt klip-rækkefølge, varighed, fps (24/25/30), overgange (inkl. video-bridge) og J/L-cut lydoverlap i film.json.",
     {"type": "object", "required": ["filmId", "clips"], "properties": {
         "filmId": {"type": "string"}, "aspect": {"type": "string", "enum": ["9:16", "4:5", "1:1", "16:9"]},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS)}, "clips": {"type": "array"}}}, tool_update_film_clips),
    ("update_film_audio_sfx", "Opdatér hovedmusik, audioStartOffsetMs, muteMusicOnExport, silentTailMs og film-SFX i en film.",
     {"type": "object", "required": ["filmId"], "properties": {
         "filmId": {"type": "string"}, "audio": {"type": "object"}, "sfxTracks": {"type": "array"},
         "audioStartOffsetMs": {"type": "integer"}, "muteMusicOnExport": {"type": "boolean"},
         "silentTailMs": {"type": "integer"}}}, tool_update_film_audio_sfx),
    ("render_film_mp4", "Eksportér hel film eller enkelt scene som multi-core H.264 MP4 inkl. VideoToolbox + Metal GPU-acceleration.",
     {"type": "object", "required": ["filmId"], "properties": {
         "filmId": {"type": "string"}, "sceneId": {"type": "string"},
         "outPath": {"type": "string"}, "showEasterEggs": {"type": "boolean"},
         "workers": {"type": "integer"}, "hwAccel": {"type": "boolean"},
         "gpuAccel": {"type": "boolean"}, "showSubtitles": {"type": "boolean"},
         "muteMusicOnExport": {"type": "boolean"}, "audioStartOffsetMs": {"type": "integer"},
         "silentTailMs": {"type": "integer"}, "stripAudio": {"type": "boolean"},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS)}}}, tool_render_film_mp4),
    ("render_scene_preview", "Render et stillbillede af en scene ved tidspunkt tMs (returnerer PNG-billede og gemmer evt. til outPath).",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "tMs": {"type": "number"}, "width": {"type": "integer"},
         "showSubtitles": {"type": "boolean"}, "hideLayerIds": {"type": "array"},
         "hideRoles": {"type": "array"}, "outPath": {"type": "string"}}}, tool_render_scene_preview),
    ("render_scene_contact_sheet", "Render et kontaktark med N jævnt fordelte billeder af en scene (PNG).",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "frames": {"type": "integer"},
         "cols": {"type": "integer"}, "width": {"type": "integer"},
         "showSubtitles": {"type": "boolean"}, "hideLayerIds": {"type": "array"},
         "hideRoles": {"type": "array"}, "outPath": {"type": "string"}}}, tool_render_scene_contact_sheet),
    ("render_film_storyboard", "Render et storyboard-kontaktark for hele filmen på tværs af klip (PNG).",
     {"type": "object", "required": ["filmId"], "properties": {
         "filmId": {"type": "string"}, "perClip": {"type": "integer"}, "width": {"type": "integer"},
         "showSubtitles": {"type": "boolean"}, "hideLayerIds": {"type": "array"},
         "hideRoles": {"type": "array"}, "outPath": {"type": "string"}}}, tool_render_film_storyboard),
    ("render_action_contact_sheet", "Render et kontaktark over alle tegnede frames i en karakterhandling (PNG).",
     {"type": "object", "required": ["charId", "actionId"], "properties": {
         "charId": {"type": "string"}, "actionId": {"type": "string"},
         "cols": {"type": "integer"}, "width": {"type": "integer"}}}, tool_render_action_contact_sheet),
    ("generate_video_matte", "Ekstrahér frame-for-frame Apple Vision forgrunds-/person-mattesekvens fra en real-life video til dynamisk occlusionMask.",
     {"type": "object", "required": ["videoPath", "outDir"], "properties": {
         "videoPath": {"type": "string"}, "outDir": {"type": "string"},
         "fps": {"type": "integer"}, "mode": {"type": "string", "enum": ["person", "foreground"]},
         "subjectType": {"type": "string", "enum": ["person", "foreground"]},
         "targetW": {"type": "integer"}, "targetH": {"type": "integer"},
         "maxFrames": {"type": "integer"}, "featherPx": {"type": "integer"}}}, tool_generate_video_matte),
    ("resolve_song_guide", "Slå sangnavn op (lokal -> yt-dlp fuldt studiemaster -> officiel 30s preview fallback), mål BPM fra bølgeformen og udtræk hele sangens sektioner + anbefalede Reel-udsnit.",
     {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string"}, "scoutSections": {"type": "boolean"},
         "preferFullTrack": {"type": "boolean"}, "sectionHint": {"type": "string"},
         "startSec": {"type": ["number", "string"]}, "endSec": {"type": ["number", "string"]},
         "maxDurationSec": {"type": "number"}, "buildBeatMap": {"type": "boolean"},
         "outBeatMapPath": {"type": "string"}, "fps": {"type": "integer", "enum": list(ALLOWED_FPS)}}}, tool_resolve_song_guide),
    ("analyze_music_sections", "Analysér taktslag, energikurve, musikalske sektioner samt evt. komplet beat_map.json v1.0 fra lokal lydfil eller songQuery.",
     {"type": "object", "properties": {
         "audioPath": {"type": "string"}, "songQuery": {"type": "string"},
         "sectionHint": {"type": "string"}, "preferFullTrack": {"type": "boolean"},
         "targetBpm": {"type": "number"}, "bpm": {"type": "number"},
         "offsetMs": {"type": "integer"}, "startOffsetMs": {"type": "integer"},
         "maxDurationS": {"type": "number"}, "startSec": {"type": ["number", "string"]},
         "endSec": {"type": ["number", "string"]}, "maxDurationSec": {"type": "number"},
         "autoBpm": {"type": "boolean"}, "autoAnchor": {"type": "boolean"},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS)},
         "outBeatMapPath": {"type": "string"}, "exportAudioPath": {"type": "string"}}}, tool_analyze_music_sections),
    ("build_reel_clips", f"Byg konsistent tematiserede 9:16 CelStudio Reel-scener og handle-paddede MP4-klip (min. 0,5 s handles). Tema-presets: {', '.join(THEME_PRESETS)}.",
     {"type": "object", "required": ["filmId"], "properties": {
         "filmId": {"type": "string"}, "mediaPaths": {"type": "array", "items": {"type": "string"}},
         "mediaDir": {"type": "string"}, "beatMapPath": {"type": "string"},
         "beatMap": {"type": "object"}, "segmentSpecs": {"type": "array"},
         "theme": {"type": ["string", "object"]}, "aspect": {"type": "string", "enum": ["9:16", "4:5", "1:1", "16:9"]},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS)},
         "handlePreMs": {"type": "integer"}, "handlePostMs": {"type": "integer"},
         "enableNeuralDepth": {"type": "boolean"}, "renderClips": {"type": "boolean"},
         "outDir": {"type": "string"}, "hwAccel": {"type": "boolean"},
         "gpuAccel": {"type": "boolean"}, "workers": {"type": "integer"}}}, tool_build_reel_clips),
    ("build_music_video_clips", "Kompilér en struktureret MusicVideoDirection (direction.json) + beat_map til multi-lag grafiske musikvideo-scener og handle-paddede MP4-klip (layouts, FG/BG-materialer, breakout, behind-subject typografi og beat-triggers).",
     {"type": "object", "properties": {
         "direction": {"type": "object"}, "directionPath": {"type": "string"},
         "beatMapPath": {"type": "string"}, "beatMap": {"type": "object"},
         "mediaPaths": {"type": "array", "items": {"type": "string"}}, "mediaDir": {"type": "string"},
         "heroResolvedMap": {"type": "object"}, "renderClips": {"type": "boolean"},
         "outDir": {"type": "string"}, "hwAccel": {"type": "boolean"},
         "gpuAccel": {"type": "boolean"}, "workers": {"type": "integer"}}}, tool_build_music_video_clips),
    ("transform_hero_images", "Pluggable indholds-, miljø-, lys- og stilændring af udvalgte hero-billeder med SHA-256 cache, budgetloft og lokal 0-kr fallback (providers: auto, local, flow, gemini).",
     {"type": "object", "properties": {
         "specs": {"type": "array"}, "maxTransforms": {"type": "integer"},
         "sourceImage": {"type": "string"}, "prompt": {"type": "string"},
         "provider": {"type": "string", "enum": ["auto", "local", "flow", "gemini"]},
         "preserveSubject": {"type": "boolean"}, "params": {"type": "object"},
         "allowFallback": {"type": "boolean"}}}, tool_transform_hero_images),
    ("list_open_feedback_pins", "List alle åbne (eller alle) fastgjorte brugerkommentarer/feedback-pins på tværs af scener.",
     {"type": "object", "properties": {
         "filmId": {"type": "string"}, "includeResolved": {"type": "boolean"}}}, tool_list_open_feedback_pins),
    ("resolve_feedback_pin", "Markér en feedback-pin som løst og gem valgfri løsningsnote.",
     {"type": "object", "required": ["sceneId", "commentId"], "properties": {
         "sceneId": {"type": "string"}, "commentId": {"type": "string"},
         "resolutionNote": {"type": "string"}}}, tool_resolve_feedback_pin),
    ("list_projects_summary", "Gruppér alle scener pr. projekt/film og vis åbne feedback-tællere.",
     {"type": "object", "properties": {}}, tool_list_projects_summary),
    ("configure_audio_ducking", "Aktivér/justér automatisk musik-ducking under SFX/voiceover i en film (film.json).",
     {"type": "object", "required": ["filmId"], "properties": {
         "filmId": {"type": "string"}, "enabled": {"type": "boolean"},
         "duckDb": {"type": "number"}, "attackMs": {"type": "integer"},
         "releaseMs": {"type": "integer"}}}, tool_configure_audio_ducking),
    ("estimate_depth_map", "Beregn ægte 3D-dybdekort (CoreML Depth Anything V2 på ANE/GPU) for et foto.",
     {"type": "object", "required": ["imagePath"], "properties": {
         "imagePath": {"type": "string"}, "outPath": {"type": "string"}}}, tool_estimate_depth_map),
    ("apply_depth_parallax_fx", "Beregn Depth V2 dybdekort og aktivér 3D parallax + dybdeskarphed (depthDof) på et billedlag.",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "layerId": {"type": "string"},
         "depthMapPath": {"type": "string"}, "shiftX": {"type": "number"},
         "shiftY": {"type": "number"}, "focusDepth": {"type": "number"},
         "maxShiftPx": {"type": "number"}, "dofBlurRadius": {"type": "number"}}}, tool_apply_depth_parallax_fx),
    ("transcribe_audio_subtitles", "Transskribér tale fra lyd/video lokalt via Whisper.cpp (ggml-base) med ord-tidsstempler.",
     {"type": "object", "required": ["audioPath"], "properties": {
         "audioPath": {"type": "string"}, "language": {"type": "string"}, "initialPrompt": {"type": "string"}}}, tool_transcribe_audio_subtitles),
    ("add_subtitle_track", "Tilføj karaoke-, kinetic-, comic- eller editorial-undertekster til en scene fra lyd eller cues.",
     {"type": "object", "required": ["sceneId"], "properties": {
         "sceneId": {"type": "string"}, "audioPath": {"type": "string"},
         "language": {"type": "string"}, "initialPrompt": {"type": "string"}, "cues": {"type": "array"},
         "style": {"type": "string", "enum": ["karaoke", "kinetic", "comic", "editorial"]},
         "fontSize": {"type": "integer"}, "maxWordsPerLine": {"type": "integer"},
         "y": {"type": "integer"}, "inMs": {"type": "number"}, "outMs": {"type": "number"}}}, tool_add_subtitle_track),
    ("generate_voiceover_and_captions", "Generér lokal macOS voiceover-speak + auto-transskriberede karaoke-undertekster i én kommando.",
     {"type": "object", "required": ["sceneId", "text"], "properties": {
         "sceneId": {"type": "string"}, "text": {"type": "string"},
         "voice": {"type": "string"}, "rateWpm": {"type": "integer"},
         "language": {"type": "string"}, "style": {"type": "string"},
         "atMs": {"type": "number"}, "fontSize": {"type": "integer"}}}, tool_generate_voiceover_and_captions),
    ("benchmark_metal_compositor", "Mål Metal CoreImage GPU-hastighed vs. CPU Pillow/NumPy ved 1080p multi-FX.",
     {"type": "object", "properties": {
         "width": {"type": "integer"}, "height": {"type": "integer"}, "frames": {"type": "integer"}}}, tool_benchmark_metal_compositor),
    ("list_film_blueprints", "List alle genbrugelige v9.1 film-skabeloner (travel_watercolor, comic_reel, event_trailer).",
     {"type": "object", "properties": {}}, tool_list_film_blueprints),
    ("build_film_from_blueprint", "Byg komplet flerscene-projekt & film.json ud fra en mappe med fotos/video og valgt blueprint-genre.",
     {"type": "object", "required": ["title", "blueprint"], "properties": {
         "filmId": {"type": "string"}, "title": {"type": "string"},
         "blueprint": {"type": "string", "enum": ["travel_watercolor", "comic_reel", "event_trailer"]},
         "mediaDir": {"type": "string"}, "mediaPaths": {"type": "array", "items": {"type": "string"}},
         "aspect": {"type": "string", "enum": ["9:16", "4:5", "1:1", "16:9"]},
         "audioPath": {"type": "string"}, "voiceoverText": {"type": "string"},
         "voice": {"type": "string"}, "language": {"type": "string"},
         "initialPrompt": {"type": "string"}, "enableNeuralDepth": {"type": "boolean"},
         "maxClips": {"type": "integer"}, "fps": {"type": "integer", "enum": list(ALLOWED_FPS)}}}, tool_build_film_from_blueprint),
    ("list_scene_history", "Headless scene history listing (newest first, flat dot-notation diff keys, standard ok/error envelope).",
     {"type": "object", "required": ["scene_id"], "properties": {
         "scene_id": {"type": "string"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100},
         "include_diff_keys": {"type": "boolean"}}}, tool_list_scene_history),
    ("rollback_scene", "Headless non-destructive scene rollback (respects lock 423 and optional expected_revision, syncs activeTake, standard ok/error envelope).",
     {"type": "object", "required": ["scene_id", "history_id"], "properties": {
         "scene_id": {"type": "string"},
         "history_id": {"type": "string"},
         "expected_revision": {"type": "integer"},
         "reason": {"type": "string"}}}, tool_rollback_scene),
    ("start_render", "F3-lite async single-slot render handle (returns job_id in <500ms or status=cached for matching draft fingerprint).",
     {"type": "object", "required": ["target_type", "target_id"], "properties": {
         "target_type": {"type": "string", "enum": ["scene", "film", "draft"]},
         "target_id": {"type": "string"},
         "profile": {"type": "string", "enum": ["draft", "final"]},
         "params": {"type": "object"},
         "force": {"type": "boolean"}}}, tool_start_render),
    ("get_render_status", "Poll F3-lite async render job status, progress, liveness, and log tail.",
     {"type": "object", "required": ["job_id"], "properties": {
         "job_id": {"type": "string"},
         "tail_lines": {"type": "integer", "minimum": 0, "maximum": 200}}}, tool_get_render_status),
    ("cancel_render", "Cancel F3-lite async render job process group cleanly and idempotently.",
     {"type": "object", "required": ["job_id"], "properties": {
         "job_id": {"type": "string"},
         "force": {"type": "boolean"}}}, tool_cancel_render),
    ("audit_film_seams", "F1 read-only video seam QA (black runs, BT.709 luma jumps, 1-frame bounces, freeze runs, audio silence/clipping, optional 3-col contact sheet in .cache/qa/).",
     {"type": "object", "properties": {
         "film_id": {"type": "string"},
         "video_path": {"type": "string"},
         "cut_timestamps_sec": {"type": "array", "items": {"type": "number"}},
         "thresholds": {"type": "object"},
         "generate_contact_sheet": {"type": "boolean"}}}, tool_audit_film_seams),
    ("scene_history", "Ikke-destruktiv scene-historik: list, rollback (reversibel m. pre_rollback-snapshot & HTTP 423-lås), multimodal visual diff (PNG + JSON) og LRU-prune.",
     {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["list", "rollback", "diff", "prune"]},
         "sceneId": {"type": "string"}, "limit": {"type": "integer"},
         "snapshotId": {"type": "string"}, "fromSnapshotId": {"type": "string"}, "toSnapshotId": {"type": "string"},
         "timesMs": {"type": "array", "items": {"type": "number"}}, "width": {"type": "integer"},
         "showSubtitles": {"type": "boolean"}, "outPath": {"type": "string"},
         "force": {"type": "boolean"}, "maxHistoryMb": {"type": "integer"}}}, tool_scene_history),
    ("studio_library", "Administrér Shared Studio Library (~/StudioLibrary) på tværs af CelStudio og CutStudio inkl. overlay-skabeloner og disk-cache/resource-status.",
     {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["status", "list", "get", "upsert", "delete", "resolve", "prune_cache", "list_overlays", "get_overlay", "upsert_overlay", "delete_overlay"]},
         "assetType": {"type": "string", "enum": list(ASSET_TYPES)},
         "assetId": {"type": "string"}, "templateId": {"type": "string"}, "entryHtml": {"type": "string"},
         "payload": {"type": "object"},
         "query": {"type": "string"}, "uri": {"type": "string"},
         "copyMedia": {"type": "boolean"}, "resolvePaths": {"type": "boolean"},
         "libraryRoot": {"type": "string"}, "maxVideoCacheMb": {"type": "integer"},
         "maxHistoryCacheMb": {"type": "integer"}, "maxOverlayCacheMb": {"type": "integer"}}}, tool_studio_library),
    ("bridge_span", "Tovejs BridgeSpan-kontrakt mellem CutStudio og CelStudio (ingest, complete, status, list) med Scene Lock & FPS-paritet.",
     {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["ingest", "complete", "status", "list"]},
         "spanId": {"type": "string"}, "sceneId": {"type": "string"}, "filmId": {"type": "string"},
         "take": {"type": "string"}, "force": {"type": "boolean"},
         "muteMusicOnExport": {"type": "boolean"}, "audioStartOffsetMs": {"type": "integer"},
         "silentTailMs": {"type": "integer"}, "stripAudio": {"type": "boolean"},
         "hwAccel": {"type": "boolean"}, "gpuAccel": {"type": "boolean"}, "workers": {"type": "integer"},
         "status": {"type": "string"}, "projectId": {"type": "string"}, "libraryRoot": {"type": "string"}}}, tool_bridge_span),
    ("scout_photo_inbox", "Lokal read-only fotoscanning (ImageIO EXIF/GPS-klyngedannelse, slørscore, dhash-dubletter, kontaktark) til casting.",
     {"type": "object", "required": ["mediaDir"], "properties": {
         "mediaDir": {"type": "string"}, "outManifestPath": {"type": "string"},
         "libraryRoot": {"type": "string"}, "clusterRadiusKm": {"type": "number"},
         "blurThreshold": {"type": "number"}, "dupHammingMax": {"type": "integer"},
         "makeContactSheets": {"type": "boolean"}, "contactSheetDir": {"type": "string"},
         "includeVideos": {"type": "boolean"}}}, tool_scout_photo_inbox),
    ("comic_book", "Agentic Comics v10.0: create, cast_from_inbox, get, list, upsert_page, upsert_panel, upsert_lettering, set_lock (HTTP 423) & render_preview.",
     {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["create", "cast_from_inbox", "get", "list", "upsert_page", "upsert_panel", "upsert_lettering", "set_lock", "render_preview"]},
         "bookId": {"type": "string"}, "title": {"type": "string"}, "pageId": {"type": "string"},
         "panelId": {"type": "string"}, "mediaDir": {"type": "string"}, "pagePreset": {"type": "string"},
         "layoutTemplate": {"type": "string"}, "stylePreset": {"type": "string"}, "stylePresetRef": {"type": "string"},
         "panelsPerPage": {"type": "integer"}, "maxPanels": {"type": "integer"}, "cast": {"type": "object"},
         "page": {"type": "object"}, "artwork": {"type": "object"}, "lettering": {"type": "object"},
         "bubbles": {"type": "array"}, "rect": {"type": "array"}, "order": {"type": "integer"},
         "borderPx": {"type": "integer"}, "locked": {"type": "boolean"}, "force": {"type": "boolean"},
         "overwrite": {"type": "boolean"}, "includeLettering": {"type": "boolean"},
         "outPath": {"type": "string"}, "maxCacheMb": {"type": "integer"}, "libraryRoot": {"type": "string"}}}, tool_comic_book),
    ("comic_qa", "Deterministisk tegneserie-QA (afklippet tekst, overlap, ansigt/motiv, læserækkefølge, studio://-refs) & begrænset auto_fix m. HTTP 423-lås.",
     {"type": "object", "required": ["action", "bookId"], "properties": {
         "action": {"type": "string", "enum": ["validate", "auto_fix"]},
         "bookId": {"type": "string"}, "pageId": {"type": "string"}, "maxRetries": {"type": "integer"},
         "detectSubjects": {"type": "boolean"}, "minFontPx": {"type": "integer"},
         "maxWordsPerBubble": {"type": "integer"}, "subjectOverlapThreshold": {"type": "number"},
         "force": {"type": "boolean"}, "libraryRoot": {"type": "string"}}}, tool_comic_qa),
    ("comic_export", "Eksportér tegneserie som side-PNG, O(1)-RAM streaming PDF, CBZ eller motion-comic bridge_span/1.0 (24/25/30 fps) til CutStudio.",
     {"type": "object", "required": ["action", "bookId"], "properties": {
         "action": {"type": "string", "enum": ["png", "pdf", "cbz", "bridge_span"]},
         "bookId": {"type": "string"}, "outPath": {"type": "string"}, "outDir": {"type": "string"},
         "pageIds": {"type": "array"}, "panelIds": {"type": "array"}, "enforceQa": {"type": "boolean"},
         "jpegQuality": {"type": "integer"}, "spanId": {"type": "string"},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS)}, "aspect": {"type": "string"},
         "secPerPanel": {"type": "number"}, "take": {"type": "string"},
         "stripAudio": {"type": "boolean"}, "audioStartOffsetMs": {"type": "integer"},
         "silentTailMs": {"type": "integer"}, "hwAccel": {"type": "boolean"},
         "allowFpsOverride": {"type": "boolean"}, "maxCacheMb": {"type": "integer"},
         "libraryRoot": {"type": "string"}}}, tool_comic_export),
    ("align_lyrics", "Lokal ord- og linje-synkronisering af sangtekster via stable-ts[mlx] (forced alignment eller auto-transskription) i isoleret subproces med disk-cache.",
     {"type": "object", "required": ["audioPath"], "properties": {
         "audioPath": {"type": "string"},
         "lyricsText": {"type": "string"},
         "lyricsFile": {"type": "string"},
         "modelName": {"type": "string", "default": "base"},
         "language": {"type": "string", "default": "en"},
         "outPath": {"type": "string"},
         "cacheDir": {"type": "string"}}}, tool_align_lyrics),
    ("render_blender_clip", "Render deterministiske 3D-klip eller native RGBA-lag headless via lokal Blender 5.3 (EEVEE cel-shading, Grease Pencil, 3D-typografi, Gaussian Splats) med 60-frame batching og SHA-256 cache.",
     {"type": "object", "required": ["template"], "properties": {
         "template": {"type": "string"},
         "params": {"type": "object"},
         "width": {"type": "integer", "default": 1080},
         "height": {"type": "integer", "default": 1920},
         "fps": {"type": "integer", "default": 30},
         "durationSec": {"type": "number", "default": 2.0},
         "transparentRgba": {"type": "boolean"},
         "beatMap": {"type": "object"},
         "beatMapPath": {"type": "string"},
         "lyricsMap": {"type": "object"},
         "lyricsMapPath": {"type": "string"},
         "startSec": {"type": "number", "default": 0.0},
         "outPath": {"type": "string"},
         "cacheDir": {"type": "string"},
         "encodeVideo": {"type": "boolean", "default": True},
         "keepRgbaFrames": {"type": "boolean"},
         "maxBatchFrames": {"type": "integer", "default": 60},
         "renderProfile": {"type": "string", "enum": ["proxy", "master"], "default": "master"}}}, tool_render_blender_clip),
    ("studio_preflight", "Kør preflight-tjek af Python, FFmpeg/VideoToolbox, Blender, Chrome, Swift-helpers, modeller, diskplads og 8 GB RAM-budget.",
     {"type": "object", "properties": {
         "minFreeGb": {"type": "number", "default": 2.0}}}, tool_studio_preflight),
    ("qa_rendered_video", "Kør deterministisk post-render QA på en MP4 (sorte/frosne frames, LUFS/True Peak lydniveau, visuel framing og safe-zones).",
     {"type": "object", "required": ["mp4Path"], "properties": {
         "mp4Path": {"type": "string"},
         "sceneId": {"type": "string"},
         "filmId": {"type": "string"},
         "blackMinDur": {"type": "number", "default": 0.25},
         "freezeMinDur": {"type": "number", "default": 1.5},
         "sampleFrames": {"type": "integer", "default": 6}}}, tool_qa_rendered_video),
    ("draft_film_variants", "Genoptagelig 'fra materiale til udkast'-pipeline: scouter medier read-only, bygger 1–3 blueprint-varianter, renderer proxy-MP4 og kører automatisk post-render QA.",
     {"type": "object", "required": ["draftId"], "properties": {
         "draftId": {"type": "string"},
         "mediaDir": {"type": "string"},
         "mediaPaths": {"type": "array", "items": {"type": "string"}},
         "title": {"type": "string"},
         "audioPath": {"type": "string"},
         "variants": {"type": "array", "items": {"type": "string"}},
         "aspect": {"type": "string", "enum": ["9:16", "4:5", "1:1", "16:9"], "default": "9:16"},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS), "default": 24},
         "maxClips": {"type": "integer", "default": 8},
         "renderProfile": {"type": "string", "enum": ["proxy", "master"], "default": "proxy"},
         "workers": {"type": "integer", "default": 2},
         "resume": {"type": "boolean", "default": True},
         "runQa": {"type": "boolean", "default": True},
         "statusOnly": {"type": "boolean", "default": False}}}, tool_draft_film_variants),
    ("motion_anchor", "Universal MotionAnchor (motion_anchor/1.0): samlet point/planar tracking, Apple Vision person-matte, CoreML Depth V2 & light-wrap til live-action okklusion m. 3-frame kontaktark.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["create", "preview", "get", "list", "delete"], "default": "list"},
         "anchorId": {"type": "string"},
         "videoPath": {"type": "string"},
         "mode": {"type": "string", "enum": ["point", "planar"], "default": "point"},
         "xNorm": {"type": "number"}, "yNorm": {"type": "number"},
         "p1Norm": {"type": "array", "items": {"type": "number"}},
         "p2Norm": {"type": "array", "items": {"type": "number"}},
         "occlusionMode": {"type": "string", "enum": ["none", "person_matte", "depth", "person_and_depth"], "default": "person_matte"},
         "trackFps": {"type": "integer", "default": 12},
         "maxFrames": {"type": "integer", "default": 90},
         "strideFrames": {"type": "integer", "default": 2},
         "depthPlane": {"type": "number"}, "depthSoftness": {"type": "number"},
         "featherPx": {"type": "number"}, "invertOcclusion": {"type": "boolean"},
         "lightWrapEnabled": {"type": "boolean"}, "lightWrapStrength": {"type": "number"},
         "lightWrapSigmaPx": {"type": "number"}, "matchLighting": {"type": "boolean"},
         "lightingStrength": {"type": "number"},
         "overlayPath": {"type": "string"}, "titleText": {"type": "string"},
         "outPath": {"type": "string"}, "query": {"type": "string"},
         "name": {"type": "string"}, "description": {"type": "string"},
         "resolvePaths": {"type": "boolean"}, "libraryRoot": {"type": "string"}}}, tool_motion_anchor),
    ("character_studio", "Egen karakter-motor (character_rig/1.0): opret konsistent stiliseret karakter fra 1-3 fotos i StudioLibrary, animér beat-synkront/lip-sync & kompositér i live-action m. lysmatch og MotionAnchor okklusion.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["create", "animate", "preview", "get", "list", "delete"], "default": "list"},
         "characterId": {"type": "string"},
         "name": {"type": "string"},
         "photoPaths": {"type": "array", "items": {"type": "string"}},
         "wardrobeRefs": {"type": "array", "items": {"type": "string"}},
         "style": {"type": "string", "enum": ["editorial_ink", "cel_pop", "watercolor_cutout", "comic_halftone"], "default": "editorial_ink"},
         "durationSec": {"type": "number", "default": 2.0},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS), "default": 24},
         "width": {"type": "integer", "default": 720},
         "height": {"type": "integer", "default": 1280},
         "actingPreset": {"type": "string", "default": "hero_talk_cycle"},
         "beatMap": {"type": "object"},
         "audioPath": {"type": "string"},
         "lipsyncCues": {"type": "array", "items": {"type": "object"}},
         "backgroundVideo": {"type": "string"},
         "motionAnchorId": {"type": "string"},
         "matchLighting": {"type": "boolean", "default": True},
         "contactShadow": {"type": "boolean", "default": True},
         "scaleRatio": {"type": "number", "default": 0.56},
         "renderProfile": {"type": "string", "enum": ["proxy", "master"], "default": "proxy"},
         "outPath": {"type": "string"},
         "query": {"type": "string"},
         "resolvePaths": {"type": "boolean"},
         "libraryRoot": {"type": "string"}}}, tool_character_studio),
    ("photo_montage", "2.5D & 3D Fotomontage-motor (photo_montage/1.0): depth_parallax_25d, polaroid_wall (Pillow 3D / Blender 5.3 Metal) og portal_zoom ind i video m. 60-frame batching og kontaktark.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["presets", "preview", "render"], "default": "presets"},
         "photoPaths": {"type": "array", "items": {"type": "string"}},
         "mode": {"type": "string", "enum": ["depth_parallax_25d", "polaroid_wall", "portal_zoom"], "default": "depth_parallax_25d"},
         "captions": {"type": "array", "items": {"type": "string"}},
         "portalVideoPath": {"type": "string"},
         "cameraMove": {"type": "string", "enum": ["push_in", "pull_out", "pan_lr", "orbit_soft"], "default": "push_in"},
         "durationSec": {"type": "number", "default": 3.0},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS), "default": 24},
         "width": {"type": "integer", "default": 1080},
         "height": {"type": "integer", "default": 1920},
         "renderProfile": {"type": "string", "enum": ["proxy", "master"], "default": "proxy"},
         "backend": {"type": "string", "enum": ["auto", "25d", "blender"], "default": "auto"},
         "maxBatchFrames": {"type": "integer", "default": 60},
         "outPath": {"type": "string"},
         "outDir": {"type": "string"}}}, tool_photo_montage),
    ("motion_pack", "MotionPack 2.0 (motion_pack/2.0): multi-layer HTML/SVG/Canvas/GLSL-shader kompositioner bundet deterministisk til audio-envelopes og MotionAnchor m. 3-frame kontaktark.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["presets", "create", "preview", "render", "get", "list", "delete"], "default": "presets"},
         "packId": {"type": "string"},
         "pack": {"type": "object"},
         "width": {"type": "integer", "default": 540},
         "height": {"type": "integer", "default": 960},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS), "default": 24},
         "durationMs": {"type": "number", "default": 2000},
         "beatMap": {"type": "object"},
         "audioEnvelopes": {"type": "object"},
         "motionAnchor": {"type": ["string", "object"]},
         "preferChrome": {"type": "boolean", "default": True},
         "outDir": {"type": "string"},
         "query": {"type": "string"},
         "libraryRoot": {"type": "string"}}}, tool_motion_pack),
    ("hero_3d_asset", "Procedural 3D Hero-Asset katalog (hero_3d_catalog/1.0): 5 parametriske Blender 5.3+ templates som transparente RGBA-lag m. 60-frame batching og proxy/master-profil.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["catalog", "preview", "render"], "default": "catalog"},
         "templateId": {"type": "string", "enum": ["hero_3d_typography_lit", "audio_reactive_sculpture", "transition_3d_prism", "glass_refraction_card", "floating_emblem_badge"]},
         "params": {"type": "object"},
         "width": {"type": "integer", "default": 540},
         "height": {"type": "integer", "default": 960},
         "fps": {"type": "integer", "enum": list(ALLOWED_FPS), "default": 24},
         "durationSec": {"type": "number", "default": 2.0},
         "beatMap": {"type": "object"},
         "lighting": {"type": "object"},
         "renderProfile": {"type": "string", "enum": ["proxy", "master"], "default": "proxy"},
         "transparentRgba": {"type": "boolean", "default": True},
         "maxBatchFrames": {"type": "integer", "default": 60},
         "useBlender": {"type": "boolean", "default": False},
         "allowFallback": {"type": "boolean", "default": True},
         "outPath": {"type": "string"},
         "outDir": {"type": "string"}}}, tool_hero_3d_asset),
    ("flow_bridge", "Hybrid Flow-Bro Orkestrator (flow_bridge/1.0): udtræk eksakte BT.709 ankerframes, kalibrér luma/kontrast/korn og verificér < 0,5 px sømhop via seam_metrics.json + søm-stribe.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["prepare", "calibrate", "verify", "run_all"], "default": "prepare"},
         "incomingVideo": {"type": "string"},
         "outgoingVideo": {"type": "string"},
         "bridgeMp4": {"type": "string"},
         "exitAnchorPng": {"type": "string"},
         "entryAnchorPng": {"type": "string"},
         "exitTimeSec": {"type": "number"},
         "entryTimeSec": {"type": "number", "default": 0.0},
         "fps": {"type": "number"},
         "targetFps": {"type": "number"},
         "targetDurationSec": {"type": "number"},
         "matchGrain": {"type": "boolean", "default": True},
         "maxJumpPx": {"type": "number", "default": 0.5},
         "maxDluma": {"type": "number", "default": 3.0},
         "promptHint": {"type": "string"},
         "outDir": {"type": "string"},
         "outMp4": {"type": "string"}}}, tool_flow_bridge),
    ("design_critic", "Design-Critic & Auto-Fix (design_critic/1.0): 360px/ansigts/pacing/lysmatch QA m. RFC 6902 patches, maks. 3 runder, rollback og før/efter diff-PNG.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["critique", "autofix", "rollback"], "default": "critique"},
         "sceneId": {"type": "string"},
         "targetSpec": {"type": "object"},
         "previewFrames": {"type": "array", "items": {"type": "string"}},
         "mobileWidth": {"type": "integer", "default": 360},
         "maxIterations": {"type": "integer", "default": 3},
         "targetScore": {"type": "number", "default": 90.0},
         "historyDir": {"type": "string"},
         "round": {"type": "integer", "default": 0}}}, tool_design_critic),
    ("style_pack", "Stilpakker (style_pack/1.0): wedding_editorial, music_kinetic, youtube_editorial via fælles motion_pack/2.0-renderer m. 3-frame kontaktark og 1-kalds Lookbook A/B.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "get", "preview_sheet", "lookbook_ab", "apply"], "default": "list"},
         "packId": {"type": "string"}, "packA": {"type": "string"}, "packB": {"type": "string"},
         "title": {"type": "string"}, "subtitle": {"type": "string"},
         "platePath": {"type": "string"}, "preferChrome": {"type": "boolean", "default": True}, "outPng": {"type": "string"}}}, tool_style_pack),
]

FULL_TOOLS = TOOLS

COMPACT_TOOLS = [
    ("analyze_audio_and_lyrics", "Analysér musik (beat_map/sections/songQuery) og/eller align sangtekster (lyrics_map.json) i ét kald.",
     {"type": "object", "properties": {
         "audioPath": {"type": "string"}, "songQuery": {"type": "string"},
         "lyricsText": {"type": "string"}, "lyricsFile": {"type": "string"},
         "alignLyrics": {"type": "boolean"}, "modelName": {"type": "string"}, "language": {"type": "string"},
         "startSec": {"type": ["number", "string"]}, "endSec": {"type": ["number", "string"]},
         "maxDurationSec": {"type": "number"}, "fps": {"type": "integer", "enum": list(ALLOWED_FPS)},
         "pacing": {"type": "string"}, "sectionHint": {"type": "string"}, "buildBeatMap": {"type": "boolean"},
         "outBeatMapPath": {"type": "string"}, "exportAudioPath": {"type": "string"},
         "lyricsOutPath": {"type": "string"}, "cacheDir": {"type": "string"}}}, tool_analyze_audio_and_lyrics),
    ("build_contact_sheet", "Generér nummereret kontaktark fra fotomappe, scene-kontaktark eller film-storyboard.",
     {"type": "object", "properties": {
         "mediaDir": {"type": "string"}, "sceneId": {"type": "string"}, "filmId": {"type": "string"},
         "maxItems": {"type": "integer", "default": 24}, "cols": {"type": "integer", "default": 4},
         "frames": {"type": "integer"}, "perClip": {"type": "integer"}, "width": {"type": "integer"},
         "cellW": {"type": "integer"}, "cellH": {"type": "integer"}, "outPath": {"type": "string"}}}, tool_build_contact_sheet),
    ("validate_or_patch_direction", "Validér direction.json (v1/v2 + universal_ig_2026), opgradér til EASE v2.0 eller påfør RFC 6902 patch med dryRun.",
     {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["validate", "patch", "upgrade", "check_ig_2026"], "default": "validate"},
         "direction": {"type": "object"}, "directionPath": {"type": "string"},
         "patch": {"type": "array"}, "ops": {"type": "array"},
         "dryRun": {"type": "boolean", "default": True}, "validate": {"type": "boolean", "default": True}}}, tool_validate_or_patch_direction),
    next(t for t in FULL_TOOLS if t[0] == "render_blender_clip"),
    next(t for t in FULL_TOOLS if t[0] == "motion_anchor"),
    next(t for t in FULL_TOOLS if t[0] == "character_studio"),
    next(t for t in FULL_TOOLS if t[0] == "photo_montage"),
    next(t for t in FULL_TOOLS if t[0] == "motion_pack"),
    next(t for t in FULL_TOOLS if t[0] == "hero_3d_asset"),
    next(t for t in FULL_TOOLS if t[0] == "flow_bridge"),
    next(t for t in FULL_TOOLS if t[0] == "design_critic"),
    next(t for t in FULL_TOOLS if t[0] == "style_pack"),
    next(t for t in FULL_TOOLS if t[0] == "scene_history"),
    ("render_cel_project", "Kompilér og render CelStudio-film (fra direction/directionPath, blueprint eller filmId) i proxy (540p/15fps) eller master.",
     {"type": "object", "properties": {
         "direction": {"type": "object"}, "directionPath": {"type": "string"},
         "beatMap": {"type": "object"}, "beatMapPath": {"type": "string"},
         "mediaDir": {"type": "string"}, "mediaPaths": {"type": "array"},
         "blueprint": {"type": "string"}, "title": {"type": "string"}, "filmId": {"type": "string"}, "sceneId": {"type": "string"},
         "renderProfile": {"type": "string", "enum": ["proxy", "master"], "default": "master"},
         "renderClips": {"type": "boolean"}, "renderFilm": {"type": "boolean"},
         "dualExport": {"type": "boolean", "default": False}, "stripAudio": {"type": "boolean"},
         "outDir": {"type": "string"}, "outPath": {"type": "string"}, "silentOutPath": {"type": "string"},
         "workers": {"type": "integer"}, "hwAccel": {"type": "boolean"}, "gpuAccel": {"type": "boolean"},
         "runQa": {"type": "boolean", "default": False}}}, tool_render_cel_project),
]

PRODUCTION_TOOLS = list(COMPACT_TOOLS)

TOOL_MAP = {name: fn for name, _, _, fn in [*FULL_TOOLS, *COMPACT_TOOLS, *PRODUCTION_TOOLS]}


def _active_tools_for_profile() -> list[tuple]:
    profile = os.environ.get("STUDIO_MCP_PROFILE", "production").strip().lower()
    if profile == "full":
        return FULL_TOOLS
    if profile == "compact":
        return COMPACT_TOOLS
    return PRODUCTION_TOOLS


def _send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


_SCENE_LOCKED_TOOLS = frozenset({
    "set_camera_keyframe",
    "upsert_layer_keyframe",
    "add_bubble",
    "add_layer",
    "delete_layer",
    "update_layer",
    "update_scene_fx",
    "build_puppet_rig",
    "apply_acting_preset",
    "add_eye_blink",
    "track_video_point",
    "track_video_planar",
    "add_ink_path_layer",
    "build_freeze_sketch_beat",
    "generate_lipsync_layer",
    "apply_depth_parallax_fx",
    "add_subtitle_track",
    "generate_voiceover_and_captions",
    "scene_history",
    "rollback_scene",
})


def handle_request(req: dict) -> dict | None:
    mid = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized" or mid is None:
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "celstudio", "version": "11.2.0"},
            },
        }
    if method == "tools/list":
        active = _active_tools_for_profile()
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {"name": n, "description": d, "inputSchema": s}
                    for n, d, s, _ in active
                ]
            },
        }
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        fn = TOOL_MAP.get(name)
        if not fn:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Ukendt værktøj: {name}"}}
        try:
            sid = args.get("sceneId") or args.get("scene_id")
            if name in _SCENE_LOCKED_TOOLS and isinstance(sid, str) and sid.strip() and "/" not in sid and ".." not in sid:
                with scene_file_lock(ROOT, sid.strip()):
                    res = fn(args)
            else:
                res = fn(args)
            return {"jsonrpc": "2.0", "id": mid, "result": res}
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"isError": True, "content": [{"type": "text", "text": f"Fejl: {e}"}]},
            }
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Ukendt metode: {method}"}}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(e)}})
            continue
        resp = handle_request(req)
        if resp is not None:
            _send(resp)


if __name__ == "__main__":
    main()
