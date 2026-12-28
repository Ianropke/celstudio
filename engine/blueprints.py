"""CelStudio v9.1 Reusable Film Blueprints: 1-call multi-scene generation from local media folders."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional
from PIL import Image, ImageOps

from engine.agent_tools import validate_scene_qa
from engine.beats import analyze_music_sections
from engine.neural_depth import estimate_depth_map
from engine.studio_fabric import validate_fps
from engine.subtitles import generate_voiceover_wav, transcribe_audio_whisper

ASPECT_DIMS = {
    "9:16": (1080, 1920),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
    "16:9": (1280, 720),
}

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VID_EXTS = {".mp4", ".mov"}

BLUEPRINTS: Dict[str, Dict[str, Any]] = {
    "travel_watercolor": {
        "id": "travel_watercolor",
        "name": "Travel Journal · Watercolor & 3D Depth",
        "description": (
            "Warm rice-paper texture, warm_cinema film grade, smooth watercolor-bleed transitions, "
            "CoreML Depth V2 3D parallax + bokeh on hero stills, and torn scrapbook frames."
        ),
        "defaultAspect": "9:16",
        "styleMode": "classic",
        "defaultTransition": "watercolor-bleed",
        "transitionMs": 480,
    },
    "comic_reel": {
        "id": "comic_reel",
        "name": "Sunlit Comic Reel · Beat-Synced 9:16",
        "description": (
            "High-energy Spider-Verse sunlit comic look, 8 fps line-boil Safe Zone headlines, "
            "beat-synced CMYK pulses & speed lines, and punchy snap-zoom / whip-pan cuts."
        ),
        "defaultAspect": "9:16",
        "styleMode": "spiderverse",
        "defaultTransition": "snap-zoom",
        "transitionMs": 320,
    },
    "event_trailer": {
        "id": "event_trailer",
        "name": "Fast Event Trailer · Depth & Karaoke Captions",
        "description": (
            "Rapid 1.8–2.5s trailer cuts with warm cinema grade, CoreML Depth V2 hero parallax, "
            "optional on-device macOS voiceover & Whisper karaoke captions inside Safe Zones."
        ),
        "defaultAspect": "9:16",
        "styleMode": "classic",
        "defaultTransition": "snap-zoom",
        "transitionMs": 280,
    },
}


def list_blueprints() -> List[Dict[str, Any]]:
    """Return metadata for all built-in CelStudio v9.1 Film Blueprints."""
    return [dict(v) for v in BLUEPRINTS.values()]


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(s or "").strip()).strip("_").lower() or "item"


def _exif_sort_key(path: str) -> tuple[str, str]:
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            dt = exif.get(36867) or exif.get(306) or ""
            if dt:
                return (str(dt), os.path.basename(path).lower())
    except Exception:
        pass
    return ("9999", os.path.basename(path).lower())


def _probe_video_meta(path: str) -> tuple[int, int, int]:
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration", "-of", "json", path],
            capture_output=True, text=True, timeout=10, check=True,
        )
        info = json.loads(pr.stdout)
        st = (info.get("streams") or [{}])[0]
        dur = float((info.get("format") or {}).get("duration") or 3.0)
        return int(st.get("width") or 1080), int(st.get("height") or 1920), int(round(dur * 1000))
    except Exception:
        return 1080, 1920, 3000


def scout_media_folder(media_dir: str, max_items: int = 24) -> List[Dict[str, Any]]:
    """Scan a folder for images/videos, sort chronologically by EXIF/filename, and extract dimensions."""
    if not media_dir or not os.path.isdir(media_dir):
        raise FileNotFoundError(f"Media folder not found: {media_dir}")
    cands: list[str] = []
    for name in sorted(os.listdir(media_dir)):
        if name.startswith("."):
            continue
        fp = os.path.join(media_dir, name)
        if not os.path.isfile(fp):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext in IMG_EXTS or ext in VID_EXTS:
            cands.append(fp)

    cands.sort(key=_exif_sort_key)
    out: List[Dict[str, Any]] = []
    for fp in cands[: max(1, int(max_items))]:
        ext = os.path.splitext(fp)[1].lower()
        kind = "video" if ext in VID_EXTS else "image"
        if kind == "video":
            w, h, dur_ms = _probe_video_meta(fp)
            sort_tag = ("vid", os.path.basename(fp))
        else:
            with Image.open(fp) as im:
                tr = ImageOps.exif_transpose(im)
                w, h = tr.size
            dur_ms = 0
            sort_tag = _exif_sort_key(fp)
        out.append({
            "path": os.path.abspath(fp),
            "filename": os.path.basename(fp),
            "kind": kind,
            "width": w,
            "height": h,
            "durationMs": dur_ms,
            "capturedAt": sort_tag[0] if sort_tag[0] != "9999" else None,
        })
    return out


def _inspect_media_list(paths: List[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in paths:
        fp = os.path.abspath(raw)
        if not os.path.isfile(fp):
            raise FileNotFoundError(f"Media file not found: {raw}")
        ext = os.path.splitext(fp)[1].lower()
        if ext in VID_EXTS:
            w, h, dur_ms = _probe_video_meta(fp)
            kind = "video"
        elif ext in IMG_EXTS:
            with Image.open(fp) as im:
                w, h = ImageOps.exif_transpose(im).size
            dur_ms = 0
            kind = "image"
        else:
            continue
        out.append({"path": fp, "filename": os.path.basename(fp), "kind": kind, "width": w, "height": h, "durationMs": dur_ms})
    return out


def _media_ref_for_scene(root: str, scene_dir: Path, abs_path: str) -> str:
    root_real = os.path.realpath(root)
    src_real = os.path.realpath(abs_path)
    if src_real.startswith(os.path.join(root_real, "library") + os.sep):
        return os.path.relpath(src_real, root_real).replace(os.sep, "/")
    if src_real.startswith(os.path.join(root_real, "raw-media") + os.sep):
        return os.path.relpath(src_real, root_real).replace(os.sep, "/")
    # Copy external/scene media cleanly into scenes/<sid>/assets/
    assets = scene_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    dest = assets / os.path.basename(src_real)
    if os.path.realpath(dest) != src_real:
        shutil.copy2(src_real, dest)
    return dest.name


def build_film_from_blueprint(
    root: str,
    film_id: str,
    title: str,
    blueprint: str,
    media_paths: Optional[List[str]] = None,
    media_dir: Optional[str] = None,
    aspect: str = "9:16",
    audio_path: Optional[str] = None,
    voiceover_text: Optional[str] = None,
    voice: str = "Daniel",
    language: str = "en",
    initial_prompt: Optional[str] = None,
    enable_neural_depth: bool = True,
    max_clips: int = 12,
    fps: int = 30,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Build a complete multi-scene CelStudio v9.1 project & film.json from a curated genre blueprint."""
    fps_val = validate_fps(fps, default=30)
    bp_key = str(blueprint or "").strip().lower()
    if bp_key not in BLUEPRINTS:
        raise ValueError(f"Unknown blueprint '{blueprint}'. Choose one of: {', '.join(BLUEPRINTS)}")
    if aspect not in ASPECT_DIMS:
        aspect = BLUEPRINTS[bp_key]["defaultAspect"]
    W, H = ASPECT_DIMS[aspect]
    fid = _slug(film_id or title or bp_key)
    title_clean = str(title or fid).strip()

    existing_film_json = Path(root) / "films" / fid / "film.json"
    if existing_film_json.exists() and not overwrite:
        raise FileExistsError(f"Film '{fid}' already exists (pass overwrite=True to replace)")
    if existing_film_json.exists() and overwrite:
        try:
            from engine.scene_history import SceneHistoryStore
            prev_film = json.loads(existing_film_json.read_text(encoding="utf-8"))
            SceneHistoryStore(root).record_snapshot(f"film_{fid}", prev_film, reason="blueprint_overwrite")
        except Exception:
            pass

    if media_paths:
        items = _inspect_media_list(list(media_paths))[: max(1, int(max_clips))]
    elif media_dir:
        abs_dir = media_dir if os.path.isabs(media_dir) else os.path.join(root, media_dir)
        items = scout_media_folder(abs_dir, max_items=max_clips)
    else:
        raise ValueError("Provide either media_paths or media_dir")

    if not items:
        raise ValueError("No valid photo or video files found for blueprint")

    root_p = Path(root)
    sec_info = None
    if audio_path and os.path.exists(audio_path):
        try:
            sec_info = analyze_music_sections(audio_path, target_bpm=112.0)
        except Exception:
            sec_info = None

    vo_info = None
    vo_cues: List[Dict[str, Any]] = []
    film_audio_dir = root_p / "films" / fid / "audio"
    sfx_tracks: List[Dict[str, Any]] = []
    if voiceover_text and str(voiceover_text).strip():
        film_audio_dir.mkdir(parents=True, exist_ok=True)
        vo_wav = str(film_audio_dir / "blueprint_voiceover.wav")
        vo_info = generate_voiceover_wav(voiceover_text, vo_wav, voice=voice, rate_wpm=168)
        tr_vo = transcribe_audio_whisper(vo_wav, language=language, root=root, initial_prompt=initial_prompt)
        vo_cues = tr_vo.get("cues") or []
        sfx_tracks.append({
            "id": "bp_vo",
            "file": "blueprint_voiceover.wav",
            "atMs": 250,
            "volume": 0.95,
            "duckMusic": True,
            "durationMs": vo_info.get("durationMs", 2500),
        })

    scene_ids: List[str] = []
    skipped_locked: List[str] = []
    clips: List[Dict[str, Any]] = []
    depth_count = 0
    max_depth_heroes = 4 if enable_neural_depth else 0
    acc_ms = 0

    for idx, item in enumerate(items):
        sid = f"{fid}_s{idx + 1:02d}"
        sdir = root_p / "scenes" / sid
        sjson = sdir / "scene.json"
        if sjson.exists():
            try:
                existing = json.loads(sjson.read_text(encoding="utf-8"))
                if existing.get("locked"):
                    skipped_locked.append(sid)
                    dur_ms = int(existing.get("durationMs") or 3000)
                    scene_ids.append(sid)
                    clips.append({"id": f"c_{idx + 1:02d}", "sceneId": sid, "durationMs": dur_ms, "transition": "cut", "transitionMs": 0})
                    acc_ms += dur_ms
                    continue
            except Exception:
                pass

        (sdir / "assets").mkdir(parents=True, exist_ok=True)
        media_ref = _media_ref_for_scene(root, sdir, item["path"])
        is_hero = (idx == 0) or (idx == len(items) - 1) or (idx % 2 == 0)
        is_vid = (item["kind"] == "video")

        if bp_key == "travel_watercolor":
            dur_ms = 3400 if (idx == 0 or idx == len(items) - 1) else (min(3600, max(2200, item["durationMs"] or 2800)) if is_vid else 2800)
            style_mode = "classic"
            trans = "watercolor-bleed" if idx > 0 else "cut"
            trans_ms = 480 if idx > 0 else 0
            fx: Dict[str, Any] = {
                "paperTexture": {"strength": 0.16, "mode": "multiply"},
                "filmGrade": {"preset": "warm_cinema", "vignette": 0.12, "grain": 0.015},
                "handheld": {"enabled": True, "ampPx": 3.0, "freqHz": 0.25, "rotDeg": 0.0},
                "ambient": {"preset": "dust", "count": 16, "opacity": 0.36},
            }
        elif bp_key == "comic_reel":
            dur_ms = 2143  # 1 bar @ 112 BPM
            style_mode = "spiderverse"
            trans = ("whip-pan" if idx % 2 == 1 else "snap-zoom") if idx > 0 else "cut"
            trans_ms = 300 if idx > 0 else 0
            fx = {
                "bassPulse": 0.07,
                "beatHitMs": [0, 536, 1071, 1607],
                "cmykHitMs": [0, 1071] if is_hero else [0],
                "speedLines": 0.38 if is_hero else 0.15,
                "paperTexture": {"strength": 0.10, "mode": "multiply"},
                "filmGrade": {"preset": "sunlit_comic", "vignette": 0.10, "grain": 0.015},
            }
        else:  # event_trailer
            dur_ms = 2200 if idx == 0 else (min(2600, max(1700, item["durationMs"] or 2000)) if is_vid else 2000)
            style_mode = "classic"
            trans = ("snap-zoom" if idx % 2 == 1 else "cut") if idx > 0 else "cut"
            trans_ms = 260 if trans != "cut" else 0
            fx = {
                "filmGrade": {"preset": "warm_cinema", "vignette": 0.12},
                "handheld": {"enabled": True, "ampPx": 2.4, "freqHz": 0.3, "rotDeg": 0.0},
            }

        layers: List[Dict[str, Any]] = []
        base_layer: Dict[str, Any] = {
            "id": "media_bg",
            "name": item["filename"],
            "type": "video" if is_vid else "image",
            "file": media_ref,
            "fit": "cover",
            "parallax": 1.0,
            "keyframes": [
                {"t": 0, "x": W / 2, "y": H / 2, "scale": 1.08, "ease": "easeInOut"},
                {"t": dur_ms, "x": W / 2, "y": H / 2, "scale": 1.15, "ease": "easeInOut"},
            ],
        }
        if is_vid:
            base_layer["videoFps"] = fps_val
            base_layer["targetW"] = W
            base_layer["targetH"] = H

        # CoreML Depth V2 3D Parallax + Bokeh on up to 4 hero stills
        if (not is_vid) and enable_neural_depth and is_hero and depth_count < max_depth_heroes:
            d_rel = "hero_depth.png"
            d_abs = str(sdir / "assets" / d_rel)
            try:
                estimate_depth_map(item["path"], d_abs, root=root)
                base_layer["depthMap"] = d_rel
                base_layer["depthParallax"] = {
                    "shiftX": 0.85 if idx % 2 == 0 else -0.85,
                    "shiftY": 0.25,
                    "focusDepth": 0.58,
                    "maxShiftPx": 24.0,
                }
                if bp_key in ("travel_watercolor", "event_trailer"):
                    fx["depthDof"] = {"depthMap": d_rel, "focusDepth": 0.62, "blurRadius": 5.5, "focusBand": 0.18}
                depth_count += 1
            except Exception:
                pass
        elif (not is_vid) and bp_key == "travel_watercolor" and not is_hero:
            base_layer["photoStyle"] = 0.14
            base_layer["scrapbookFrame"] = {"seed": 17 + idx, "borderPx": 18, "tiltDeg": 1.4 if idx % 2 == 0 else -1.4, "tape": True}

        layers.append(base_layer)

        # Opening & Closing editorial titles / comic callouts inside Safe Zones
        if bp_key in ("travel_watercolor", "event_trailer"):
            if idx == 0:
                layers.append({
                    "id": "open_title",
                    "name": "Opening Title",
                    "type": "titleCard",
                    "title": title_clean.upper(),
                    "subtitle": f"{len(items)} Moments · 2026",
                    "sealLabel": "v9.1",
                    "textPosition": "top",
                    "inMs": 0,
                    "outMs": dur_ms + 200,
                    "keyframes": [{"t": 0, "x": W / 2, "y": round(H * 0.19) if H > W else round(H * 0.24), "scale": 0.94}],
                })
            elif idx == len(items) - 1:
                layers.append({
                    "id": "close_title",
                    "name": "Closing Title",
                    "type": "titleCard",
                    "title": "THE END",
                    "subtitle": title_clean,
                    "sealLabel": "2026",
                    "textPosition": "center",
                    "inMs": 0,
                    "outMs": dur_ms + 200,
                    "keyframes": [{"t": 0, "x": W / 2, "y": round(H * 0.45), "scale": 0.92}],
                })
        elif bp_key == "comic_reel":
            if idx == 0:
                layers.append({
                    "id": "comic_hook",
                    "name": "Hook Callout",
                    "type": "bubble",
                    "bubbleStyle": "comicTitle",
                    "text": title_clean.upper()[:36],
                    "fontSize": 52 if W >= 1080 else 32,
                    "lineBoil": {"ampPx": 1.4, "fps": 8},
                    "inMs": 120,
                    "outMs": dur_ms - 100,
                    "keyframes": [{"t": 0, "x": W / 2, "y": 240 if H > W else round(H * 0.22), "scale": 1.0}],
                })
            elif idx == len(items) - 1:
                layers.append({
                    "id": "comic_outro",
                    "name": "Outro Tag",
                    "type": "bubble",
                    "bubbleStyle": "factBox",
                    "text": "Chapter Complete.",
                    "fontSize": 40 if W >= 1080 else 28,
                    "lineBoil": {"ampPx": 1.2, "fps": 8},
                    "inMs": 150,
                    "outMs": dur_ms - 80,
                    "keyframes": [{"t": 0, "x": W / 2, "y": round(H * 0.72), "scale": 1.0}],
                })

        # Slice voiceover cues matching this clip's global timeline span
        clip_end_ms = acc_ms + dur_ms
        if vo_cues:
            local_cues: List[Dict[str, Any]] = []
            for cue in vo_cues:
                cs = float(cue["startMs"]) + 250.0
                ce = float(cue["endMs"]) + 250.0
                if ce >= acc_ms and cs <= clip_end_ms:
                    local_cues.append({
                        **cue,
                        "startMs": max(0.0, cs - acc_ms),
                        "endMs": min(float(dur_ms), ce - acc_ms),
                        "words": [
                            {
                                **wd,
                                "startMs": max(0.0, float(wd["startMs"]) + 250.0 - acc_ms),
                                "endMs": min(float(dur_ms), float(wd["endMs"]) + 250.0 - acc_ms),
                            }
                            for wd in cue.get("words", [])
                        ],
                    })
            if local_cues:
                layers.append({
                    "id": "vo_subtitles",
                    "name": "Voiceover Subtitles",
                    "type": "subtitle",
                    "style": "karaoke",
                    "fontSize": 48 if W >= 1080 else 30,
                    "cues": local_cues,
                })

        scene_doc = {
            "id": sid,
            "name": f"{title_clean} · #{idx + 1}",
            "width": W,
            "height": H,
            "aspect": aspect,
            "durationMs": dur_ms,
            "fps": fps_val,
            "styleMode": style_mode,
            "fx": fx,
            "layers": layers,
        }
        sjson.write_text(json.dumps(scene_doc, ensure_ascii=False, indent=2), encoding="utf-8")
        scene_ids.append(sid)
        clips.append({"id": f"c_{idx + 1:02d}", "sceneId": sid, "durationMs": dur_ms, "transition": trans, "transitionMs": trans_ms})
        acc_ms += dur_ms

    film_audio: Dict[str, Any] = {
        "file": None,
        "volume": 0.85,
        "muteOnExport": True,
        "autoDuck": True,
        "duckDb": -9.0,
        "duckAttackMs": 120,
        "duckReleaseMs": 300,
    }
    if audio_path and os.path.exists(audio_path):
        film_audio_dir.mkdir(parents=True, exist_ok=True)
        aud_dest = film_audio_dir / os.path.basename(audio_path)
        if os.path.realpath(audio_path) != os.path.realpath(aud_dest):
            shutil.copy2(audio_path, aud_dest)
        film_audio["file"] = aud_dest.name
        film_audio["muteOnExport"] = False

    film_doc = {
        "id": fid,
        "name": title_clean,
        "blueprint": bp_key,
        "width": W,
        "height": H,
        "aspect": aspect,
        "fps": fps_val,
        "bpm": (sec_info or {}).get("bpm") or 112.0,
        "globalEasterEggsVisible": True,
        "audio": film_audio,
        "sfxTracks": sfx_tracks,
        "clips": clips,
    }
    fjson = root_p / "films" / fid / "film.json"
    fjson.parent.mkdir(parents=True, exist_ok=True)
    fjson.write_text(json.dumps(film_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    qa_errs = 0
    for sid in scene_ids:
        qa = validate_scene_qa(root, sid)
        qa_errs += int(qa.get("errorCount") or 0)

    return {
        "ok": True,
        "filmId": fid,
        "blueprint": bp_key,
        "title": title_clean,
        "aspect": aspect,
        "fps": fps_val,
        "sceneIds": scene_ids,
        "skippedLockedScenes": skipped_locked,
        "clipCount": len(clips),
        "totalDurationMs": acc_ms,
        "depthMapsGenerated": depth_count,
        "voiceoverDurationMs": (vo_info or {}).get("durationMs"),
        "qaErrorCount": qa_errs,
    }
