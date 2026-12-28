#!/usr/bin/env python3
"""CelStudio — Local-first 2D Hand-Drawn Animation Studio Server (Mac M1 / Linux).

Zero external web frameworks required: pure Python 3 stdlib + Pillow (+ optional ffmpeg).
Run with: python3 server.py
"""

import base64
import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from PIL import Image

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(ROOT, "static")
LIBRARY_DIR = os.path.join(ROOT, "library")
SCENES_DIR = os.path.join(ROOT, "scenes")
FILMS_DIR = os.path.join(ROOT, "films")
RAW_MEDIA_DIR = os.path.join(ROOT, "raw-media")
EXPORTS_DIR = os.path.join(ROOT, "exports")
SCRIPTS_DIR = os.path.join(ROOT, "scripts")
PROJECT_JSON = os.path.join(ROOT, "project.json")
os.makedirs(LIBRARY_DIR, exist_ok=True)
os.makedirs(SCENES_DIR, exist_ok=True)
os.makedirs(FILMS_DIR, exist_ok=True)
os.makedirs(RAW_MEDIA_DIR, exist_ok=True)
os.makedirs(EXPORTS_DIR, exist_ok=True)

ASPECT_PRESETS = {
    "16:9": (1280, 720),
    "9:16": (1080, 1920),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
}


def resolve_aspect_size(aspect: str | None, width=None, height=None) -> tuple[int, int, str]:
    if aspect in ASPECT_PRESETS:
        w, h = ASPECT_PRESETS[aspect]
        return w, h, aspect
    w = int(width or 1280)
    h = int(height or 720)
    r = w / max(1, h)
    asp = "9:16" if r < 0.7 else ("4:5" if r < 0.9 else ("1:1" if r < 1.15 else "16:9"))
    return w, h, asp

sys.path.insert(0, ROOT)
from engine.caps_alpha import extract_clean_rgba, slice_strip
from engine.pegbar import measure_character, register_frame
from engine.prompt_studio import build_prompt_pack
from engine.scene_engine import build_scene_prompt_pack, export_scene_web_html
from engine.analysis import (
    HAS_NUMPY,
    apply_timing_preset,
    compute_gap_scores,
    lock_stand_foot,
    stabilize_idle_range,
)
from engine.interpolator import build_interpolated_sequence, find_rife_installation
from engine.exporter import (
    build_sprite_atlas,
    export_png_sequence_zip,
    export_prores4444_mov,
    export_web_component_html,
    has_ffmpeg,
    resolve_playback_frames,
)
from engine.preview import (
    action_contact_sheet,
    film_contact_sheet,
    render_film_mp4,
    render_scene_frame,
    scene_contact_sheet,
    to_png_bytes,
)
from engine.acting import apply_acting_preset
from engine.studio_fabric import validate_fps
from engine.agent_tools import (
    build_puppet_rig,
    extract_scene_anchor,
    import_chroma_action,
    list_open_feedback_pins,
    list_projects_summary,
    resolve_feedback_pin,
    validate_scene_qa,
)
from engine.audio_mix import configure_film_audio_ducking
from engine.beats import analyze_audio_beats, analyze_music_sections
from engine.blueprints import build_film_from_blueprint, list_blueprints
from engine.studio_fabric import atomic_write_json
from engine.scene_store import (
    SceneLockedError,
    SceneRevisionConflictError,
    apply_take_to_scene,
    load_scene_for_edit,
    save_scene,
    snapshot_take_fields,
    sync_active_take,
)
from engine.depth_matte import extract_ink_contours, slice_photo_depth_layers
from engine.gpu_compositor import benchmark_metal_vs_cpu, get_metal_info
from engine.lipsync import analyze_lipsync
from engine.mixed_media import track_video_planar, track_video_point
from engine.neural_depth import ensure_depth_binary, estimate_depth_map, find_depth_model
from engine.rig_landmarks import detect_character_anchors
from engine.subtitles import find_whisper_cli, find_whisper_model, generate_voiceover_wav, transcribe_audio_whisper
from engine.video_matte import generate_video_occlusion_matte


def compute_watch_stamp() -> str:
    """Compute lightweight mtime fingerprint across project.json, scenes/, films/, library/ for SSE hot-reload."""
    latest = 0.0
    count = 0
    if os.path.exists(PROJECT_JSON):
        latest = max(latest, os.path.getmtime(PROJECT_JSON))
        count += 1
    for base in (SCENES_DIR, FILMS_DIR, LIBRARY_DIR):
        if not os.path.isdir(base):
            continue
        for dp, _, fns in os.walk(base):
            for fn in fns:
                if fn.endswith((".json", ".png", ".jpg", ".jpeg", ".webp")):
                    p = os.path.join(dp, fn)
                    try:
                        latest = max(latest, os.path.getmtime(p))
                        count += 1
                    except OSError:
                        pass
    return f"{count}:{latest:.3f}"


def list_scenes() -> list[dict]:
    items = []
    if not os.path.isdir(SCENES_DIR):
        return items
    for name in sorted(os.listdir(SCENES_DIR)):
        sdir = os.path.join(SCENES_DIR, name)
        sjson = os.path.join(sdir, "scene.json")
        if os.path.isdir(sdir) and os.path.exists(sjson):
            try:
                data = read_json(sjson)
                w, h, asp = resolve_aspect_size(data.get("aspect"), data.get("width", 1280), data.get("height", 720))
                open_c = sum(1 for c in data.get("comments", []) if not c.get("resolved"))
                items.append({
                    "id": data.get("id", name),
                    "name": data.get("name", name),
                    "width": w,
                    "height": h,
                    "aspect": asp,
                    "durationMs": data.get("durationMs", 7000),
                    "layerCount": len(data.get("layers", [])),
                    "openComments": open_c,
                    "locked": bool(data.get("locked", False)),
                    "activeTake": data.get("activeTake", "A"),
                    "takeKeys": list((data.get("takes") or {}).keys()) or ["A"],
                    "styleMode": data.get("styleMode", "spiderverse" if asp == "9:16" else "classic"),
                })
            except Exception as exc:
                sys.stderr.write(f"[CelStudio] Skipping corrupt scene '{name}': {exc}\n")
    return items


def ensure_default_film():
    """Seed one starter film referencing existing scenes if FILMS_DIR is empty."""
    existing = [
        d for d in os.listdir(FILMS_DIR)
        if os.path.exists(os.path.join(FILMS_DIR, d, "film.json"))
    ] if os.path.isdir(FILMS_DIR) else []
    if existing:
        return
    scenes = list_scenes()
    clips = []
    if scenes:
        s0 = scenes[0]
        clips.append({
            "id": "clip_1",
            "sceneId": s0["id"],
            "durationMs": int(s0.get("durationMs", 7200)),
            "transition": "cut",
            "transitionMs": 450,
        })
    w, h, asp = (scenes[0]["width"], scenes[0]["height"], scenes[0]["aspect"]) if scenes else (1080, 1920, "9:16")
    fdir = os.path.join(FILMS_DIR, "min_kortfilm")
    os.makedirs(os.path.join(fdir, "audio"), exist_ok=True)
    write_json(os.path.join(fdir, "film.json"), {
        "id": "min_kortfilm",
        "name": "Min Samlede Film (Storyboard)",
        "width": w,
        "height": h,
        "aspect": asp,
        "fps": 30,
        "audio": {"file": None, "name": None, "offsetMs": 0, "volume": 0.85, "muteOnExport": True},
        "beats": [],
        "clips": clips,
    })


def list_films() -> list[dict]:
    ensure_default_film()
    items = []
    for name in sorted(os.listdir(FILMS_DIR)):
        fdir = os.path.join(FILMS_DIR, name)
        fjson = os.path.join(fdir, "film.json")
        if os.path.isdir(fdir) and os.path.exists(fjson):
            try:
                data = read_json(fjson)
                w, h, asp = resolve_aspect_size(data.get("aspect"), data.get("width", 1080), data.get("height", 1920))
                clips = data.get("clips", [])
                total_ms = sum(int(c.get("durationMs", 0)) for c in clips)
                items.append({
                    "id": data.get("id", name),
                    "name": data.get("name", name),
                    "width": w,
                    "height": h,
                    "aspect": asp,
                    "clipCount": len(clips),
                    "totalDurationMs": total_ms,
                    "hasAudio": bool((data.get("audio") or {}).get("file")),
                })
            except Exception as exc:
                sys.stderr.write(f"[CelStudio] Skipping corrupt film '{name}': {exc}\n")
    return items


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", text.strip().lower()).strip("_")
    return s or f"item_{int(time.time())}"


def safe_join(base: str, *parts: str) -> str:
    base_real = os.path.realpath(base)
    path_real = os.path.realpath(os.path.join(base_real, *parts))
    try:
        common = os.path.commonpath([base_real, path_real])
    except ValueError as exc:
        raise ValueError("Invalid path") from exc
    if common != base_real:
        raise ValueError("Invalid path")
    return path_real


TAKE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,4}$")


def validate_take_key(key) -> str:
    s = str(key or "")
    if not TAKE_KEY_RE.fullmatch(s):
        raise ValueError("Ugyldig take-nøgle")
    return s


def read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _parse_byte_range(header: str | None, total: int):
    """Parse single HTTP bytes= Range header.

    Returns (start, end), 'unsatisfiable' for HTTP 416, or None to ignore and serve 200.
    """
    if not header or not header.startswith("bytes="):
        return None
    spec = header[6:].split(",", 1)[0].strip()
    m = re.fullmatch(r"(\d*)-(\d*)", spec)
    if not m:
        return None
    s_raw, e_raw = m.group(1), m.group(2)
    if not s_raw and not e_raw:
        return None
    if total <= 0:
        return "unsatisfiable"
    if not s_raw:
        suffix = int(e_raw)
        if suffix <= 0:
            return "unsatisfiable"
        return (max(0, total - suffix), total - 1)
    start = int(s_raw)
    if start >= total:
        return "unsatisfiable"
    end = int(e_raw) if e_raw else total - 1
    if end < start:
        return "unsatisfiable"
    return (start, min(end, total - 1))


def write_json(path: str, data: dict):
    atomic_write_json(Path(path), data)


def list_characters() -> list[dict]:
    items = []
    if not os.path.isdir(LIBRARY_DIR):
        return items
    for name in sorted(os.listdir(LIBRARY_DIR)):
        cdir = os.path.join(LIBRARY_DIR, name)
        cjson = os.path.join(cdir, "character.json")
        if os.path.isdir(cdir) and os.path.exists(cjson):
            try:
                data = read_json(cjson)
            except Exception as exc:
                sys.stderr.write(f"[CelStudio] Skipping corrupt character '{name}': {exc}\n")
                continue
            actions_dir = os.path.join(cdir, "actions")
            actions = []
            if os.path.isdir(actions_dir):
                for aname in sorted(os.listdir(actions_dir)):
                    ajson = os.path.join(actions_dir, aname, "action.json")
                    if os.path.exists(ajson):
                        try:
                            adata = read_json(ajson)
                        except Exception as exc:
                            sys.stderr.write(f"[CelStudio] Skipping corrupt action '{name}/{aname}': {exc}\n")
                            continue
                        open_comments = sum(1 for c in adata.get("comments", []) if not c.get("resolved"))
                        actions.append({
                            "id": adata.get("id", aname),
                            "name": adata.get("name", aname),
                            "frameCount": len(adata.get("frames", [])),
                            "openComments": open_comments,
                        })
            data["actions"] = actions
            data["hasMaster"] = os.path.exists(os.path.join(cdir, "master.png"))
            items.append(data)
    return items


# ---------- Opdatering (GitHub Releases) ----------
UPDATE_REPO = "Ianropke/celstudio"
UPDATE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")
USER_DATA_DIRS = ("library/", "scenes/", "films/", "raw-media/", "models/", ".venv/")
USER_DATA_FILES = ("project.json",)

def app_version():
    try:
        return open(os.path.join(ROOT, ".appversion")).read().strip() or "0"
    except OSError:
        return "0"

def _vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)) or (0,)

def check_update():
    import urllib.request
    req = urllib.request.Request(
        f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
        headers={"User-Agent": "CelStudio", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        rel = json.loads(r.read())
    raw_tag = str(rel.get("tag_name") or "")
    tag = raw_tag.lstrip("v")
    cur = app_version()
    return {"current": cur, "latest": tag, "available": bool(tag) and _vkey(tag) > _vkey(cur),
            "notes": (rel.get("body") or "")[:1500], "tag": raw_tag}

def _is_protected_update_path(rel: str) -> bool:
    norm = rel.replace("\\", "/").lstrip("/")
    if norm in USER_DATA_FILES:
        return True
    if norm.startswith(USER_DATA_DIRS):
        return True
    first = norm.split("/", 1)[0]
    return first in (".venv", "raw-media", "models", "library", "scenes", "films", ".git")

def apply_update():
    import shutil, tempfile, urllib.request, zipfile
    if os.path.exists(os.path.join(ROOT, ".git")):
        raise ValueError("Automatisk opdatering er slået fra i et git-repository")
    info_rel = check_update()
    if not info_rel.get("available"):
        raise ValueError("Ingen ny opdatering tilgængelig")
    tag = str(info_rel.get("tag") or "")
    if not UPDATE_TAG_RE.fullmatch(tag):
        raise ValueError("Ugyldigt release-tag")
    url = f"https://github.com/{UPDATE_REPO}/archive/refs/tags/{tag}.zip"
    req = urllib.request.Request(url, headers={"User-Agent": "CelStudio"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    root_real = os.path.realpath(ROOT)
    with tempfile.TemporaryDirectory(prefix="celstudio_update_") as tmp_dir:
        stage_dir = os.path.join(tmp_dir, "stage")
        backup_dir = os.path.join(tmp_dir, "backup")
        os.makedirs(stage_dir, exist_ok=True)
        os.makedirs(backup_dir, exist_ok=True)
        staged_rels = []
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for zinfo in z.infolist():
                parts = zinfo.filename.replace("\\", "/").split("/")[1:]
                rel = "/".join(parts)
                if zinfo.is_dir() or not rel or ".." in parts or rel.startswith((".", "build/")) and rel != ".appversion":
                    continue
                if parts[0] in ("", ".") or rel.startswith("/"):
                    continue
                if _is_protected_update_path(rel):
                    continue
                # Skip symlinks in archive
                if (zinfo.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                dest = safe_join(stage_dir, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(z.read(zinfo))
                staged_rels.append(rel)
        if "server.py" not in staged_rels:
            raise ValueError("Opdateringspakken mangler server.py")
        backed_up = []
        written = []
        try:
            for rel in staged_rels:
                target = safe_join(root_real, rel)
                if os.path.exists(target):
                    bak = safe_join(backup_dir, rel)
                    os.makedirs(os.path.dirname(bak), exist_ok=True)
                    shutil.copy2(target, bak)
                    backed_up.append(rel)
            for rel in staged_rels:
                src = safe_join(stage_dir, rel)
                target = safe_join(root_real, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(src, target)
                if rel.endswith(".command") or rel in ("server.py", "mcp_server.py"):
                    os.chmod(target, 0o755)
                written.append(rel)
        except Exception:
            for rel in written:
                bak = safe_join(backup_dir, rel)
                target = safe_join(root_real, rel)
                if rel in backed_up and os.path.exists(bak):
                    shutil.copy2(bak, target)
                elif os.path.exists(target):
                    try:
                        os.unlink(target)
                    except OSError:
                        pass
            raise
    with open(os.path.join(root_real, ".appversion"), "w", encoding="utf-8") as f:
        f.write(tag.lstrip("v") + "\n")
    return {"ok": True, "version": tag.lstrip("v")}

def restart_soon():
    import threading
    def _r():
        time.sleep(0.8)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    threading.Thread(target=_r, daemon=True).start()


class CelStudioHandler(BaseHTTPRequestHandler):
    server_version = "CelStudio/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[CelStudio] {self.address_string()} - {fmt % args}\n")

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200, filename: str | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status=status)

    def _read_body_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _allowed_hosts(self) -> set[str]:
        hosts = {"127.0.0.1", "localhost", "::1"}
        env_host = (os.environ.get("CELSTUDIO_HOST") or "").strip().lower().strip("[]")
        if env_host:
            hosts.add(env_host)
        return hosts

    def _validate_host_header(self) -> bool:
        raw = (self.headers.get("Host") or "").strip()
        if not raw:
            self._send_json({"error": "Forbidden"}, 403)
            return False
        parsed = urllib.parse.urlsplit(f"//{raw}")
        try:
            port = parsed.port
        except ValueError:
            self._send_json({"error": "Forbidden"}, 403)
            return False
        host = (parsed.hostname or "").lower()
        if host not in self._allowed_hosts() or port != self.server.server_port:
            self._send_json({"error": "Forbidden"}, 403)
            return False
        return True

    def _validate_mutation_headers(self, expected_ctype: str) -> bool:
        if not self._validate_host_header():
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parsed = urllib.parse.urlsplit(origin)
            try:
                port = parsed.port
            except ValueError:
                self._send_json({"error": "Forbidden"}, 403)
                return False
            host = (parsed.hostname or "").lower()
            if parsed.scheme != "http" or host not in self._allowed_hosts() or port != self.server.server_port:
                self._send_json({"error": "Forbidden"}, 403)
                return False
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != expected_ctype:
            self._send_json({"error": f"Unsupported Content-Type (expected {expected_ctype})"}, 415)
            return False
        return True

    @staticmethod
    def _resolve_safe_workspace_path(rel_or_abs: str) -> str:
        raw = str(rel_or_abs or "").strip()
        if not raw:
            raise ValueError("Missing path parameter")
        root_real = os.path.realpath(ROOT)
        cand = raw if os.path.isabs(raw) else os.path.join(root_real, raw)
        resolved = os.path.realpath(cand)
        try:
            common = os.path.commonpath([root_real, resolved])
        except ValueError as exc:
            raise ValueError(f"Path escapes workspace: {rel_or_abs}") from exc
        if common != root_real:
            raise ValueError(f"Path escapes workspace: {rel_or_abs}")
        return resolved

    def do_GET(self):
        if not self._validate_host_header():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/favicon.ico":
                return self._send_bytes(b"", "image/x-icon", status=204)

            if path == "/api/update/check":
                try:
                    return self._send_json(check_update())
                except Exception as e:
                    return self._send_json({"error": "Kunne ikke tjekke opdateringer (offline?): %s" % e, "available": False, "current": app_version()})

            if path == "/api/system":
                import PIL
                return self._send_json({
                    "app": "CelStudio",
                    "version": app_version(),
                    "python": sys.version.split()[0],
                    "pillow": PIL.__version__,
                    "numpy": HAS_NUMPY,
                    "ffmpeg": has_ffmpeg(),
                    "rife": find_rife_installation(ROOT),
                    "libraryDir": LIBRARY_DIR,
                    "metalGpu": get_metal_info(ROOT),
                    "coremlDepth": {
                        "binary": bool(ensure_depth_binary(ROOT)),
                        "model": find_depth_model(ROOT) is not None,
                    },
                    "whisper": {
                        "cli": find_whisper_cli() is not None,
                        "model": find_whisper_model(ROOT) is not None,
                    },
                })

            if path == "/api/characters":
                return self._send_json({"characters": list_characters()})

            # GET /api/characters/<cid>/master.png
            m = re.match(r"^/api/characters/([^/]+)/master\.png$", path)
            if m:
                cid = slugify(m.group(1))
                p = safe_join(LIBRARY_DIR, cid, "master.png")
                if not os.path.exists(p):
                    return self._send_json({"error": "Master image not found"}, 404)
                return self._send_bytes(open(p, "rb").read(), "image/png")

            # GET /api/characters/<cid>/actions/<aid>
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                ajson = safe_join(LIBRARY_DIR, cid, "actions", aid, "action.json")
                if not os.path.exists(ajson):
                    return self._send_json({"error": "Action not found"}, 404)
                return self._send_json(read_json(ajson))

            # GET /api/characters/<cid>/actions/<aid>/gaps — Gap Detector scores
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/gaps$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                ajson = os.path.join(adir, "action.json")
                if not os.path.exists(ajson):
                    return self._send_json({"error": "Action not found"}, 404)
                action = read_json(ajson)
                return self._send_json({"gaps": compute_gap_scores(adir, action)})

            # GET /api/characters/<cid>/actions/<aid>/frames/<fname>
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/frames/([^/]+)$", path)
            if m:
                cid, aid, fname = slugify(m.group(1)), slugify(m.group(2)), os.path.basename(m.group(3))
                fpath = safe_join(LIBRARY_DIR, cid, "actions", aid, "frames", fname)
                if not os.path.exists(fpath):
                    return self._send_json({"error": "Frame not found"}, 404)
                return self._send_bytes(open(fpath, "rb").read(), "image/png")

            # GET /api/characters/<cid>/actions/<aid>/frames_rife/<fname>
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/frames_rife/([^/]+)$", path)
            if m:
                cid, aid, fname = slugify(m.group(1)), slugify(m.group(2)), os.path.basename(m.group(3))
                fpath = safe_join(LIBRARY_DIR, cid, "actions", aid, "frames_rife", fname)
                if not os.path.exists(fpath):
                    return self._send_json({"error": "Interpolated frame not found"}, 404)
                return self._send_bytes(open(fpath, "rb").read(), "image/png")

            # GET /api/characters/<cid>/actions/<aid>/anchor/<frame_id> (clean white-bg PNG for Nano Banana 3!)
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/anchor/([^/]+)$", path)
            if m:
                cid, aid, fid = slugify(m.group(1)), slugify(m.group(2)), m.group(3)
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                action = read_json(os.path.join(adir, "action.json"))
                f = next((x for x in action.get("frames", []) if x["id"] == fid), None)
                if not f:
                    return self._send_json({"error": "Frame not found"}, 404)
                im = Image.open(os.path.join(adir, "frames", f["file"])).convert("RGBA")
                bg = Image.new("RGB", im.size, (255, 255, 255))
                bg.paste(im, (0, 0), im)
                buf = io.BytesIO()
                bg.save(buf, format="PNG")
                return self._send_bytes(buf.getvalue(), "image/png", filename=f"{cid}_{fid}_anchor.png")

            # GET /api/characters/<cid>/actions/<aid>/playback — Resolved frames (originals or active validated RIFE 2x/4x) for Scene-studie
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/playback$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                ajson = os.path.join(adir, "action.json")
                if not os.path.exists(ajson):
                    return self._send_json({"error": "Action not found"}, 404)
                action = read_json(ajson)
                frames, factor = resolve_playback_frames(adir, action, root_dir=ROOT, use_rife=True)
                out_frames = [
                    {
                        "id": f["id"],
                        "label": f["label"],
                        "url": f"/api/characters/{cid}/actions/{aid}/{f['relUrlSubdir']}/{urllib.parse.quote(f['filename'])}",
                        "durationMs": f["durationMs"],
                        "glowAnchor": f["glowAnchor"],
                        "isHold": f["isHold"],
                        "isInterpolated": f["isInterpolated"],
                        "offsetX": f["offsetX"],
                        "offsetY": f["offsetY"],
                        "scale": f["scale"],
                        "rotation": f["rotation"],
                    }
                    for f in frames
                ]
                return self._send_json({
                    "id": aid,
                    "name": action.get("name", aid),
                    "canvasW": action.get("canvasW", 440),
                    "canvasH": action.get("canvasH", 620),
                    "groundY": action.get("groundY", 592),
                    "rifeFactor": factor,
                    "frames": out_frames,
                })

            # GET /api/characters/<cid>/actions/<aid>/export/<fmt>
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/export/([^/]+)$", path)
            if m:
                cid, aid, fmt = slugify(m.group(1)), slugify(m.group(2)), m.group(3)
                qs = urllib.parse.parse_qs(parsed.query)
                use_rife = qs.get("rife", ["1"])[0] != "0"
                cdir = safe_join(LIBRARY_DIR, cid)
                adir = safe_join(cdir, "actions", aid)
                character = read_json(os.path.join(cdir, "character.json"))
                action = read_json(os.path.join(adir, "action.json"))
                if fmt == "spritesheet.png":
                    atlas, _ = build_sprite_atlas(adir, action, root_dir=ROOT, use_rife=use_rife)
                    buf = io.BytesIO()
                    atlas.save(buf, format="PNG", optimize=True)
                    return self._send_bytes(buf.getvalue(), "image/png", filename=f"{cid}_{aid}_spritesheet.png")
                if fmt == "atlas.json":
                    _, meta = build_sprite_atlas(adir, action, root_dir=ROOT, use_rife=use_rife)
                    return self._send_bytes(
                        json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8",
                        filename=f"{cid}_{aid}_atlas.json",
                    )
                if fmt == "frames.zip":
                    zbytes = export_png_sequence_zip(adir, action, root_dir=ROOT, use_rife=use_rife)
                    return self._send_bytes(zbytes, "application/zip", filename=f"{cid}_{aid}_png_sequence.zip")
                if fmt == "web-component.html":
                    hbytes = export_web_component_html(adir, action, character, root_dir=ROOT, use_rife=use_rife)
                    return self._send_bytes(hbytes, "text/html; charset=utf-8", filename=f"{cid}_{aid}_web_sprite.html")
                if fmt == "prores4444.mov":
                    mov = export_prores4444_mov(adir, action, root_dir=ROOT, use_rife=use_rife)
                    return self._send_bytes(mov, "video/quicktime", filename=f"{cid}_{aid}_prores4444.mov")
                return self._send_json({"error": f"Unknown export format: {fmt}"}, 400)

            # GET /api/characters/<cid>/actions/<aid>/contact-sheet.png
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/contact-sheet\.png$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                qs = urllib.parse.parse_qs(parsed.query)
                w = int(qs.get("w", ["1600"])[0])
                cols = int(qs.get("cols", ["6"])[0])
                img = action_contact_sheet(ROOT, cid, aid, width=w, cols=cols)
                return self._send_bytes(to_png_bytes(img), "image/png")

            # GET /api/events — Server-Sent Events live hot-reload stream
            if path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                last_stamp = compute_watch_stamp()
                try:
                    self.wfile.write(f"event: ready\ndata: {json.dumps({'stamp': last_stamp})}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    for _ in range(120):
                        time.sleep(0.6)
                        cur_stamp = compute_watch_stamp()
                        if cur_stamp != last_stamp:
                            last_stamp = cur_stamp
                            self.wfile.write(f"event: reload\ndata: {json.dumps({'stamp': cur_stamp})}\n\n".encode("utf-8"))
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            # GET /api/project — Unified file-first project.json
            if path == "/api/project":
                if not os.path.exists(PROJECT_JSON):
                    return self._send_json({"exists": False, "project": None})
                return self._send_json({"exists": True, "project": read_json(PROJECT_JSON)})

            # GET /api/library/<subpath> — Serve shared library assets (locations, props, styles, characters)
            if path.startswith("/api/library/"):
                rel_lib = urllib.parse.unquote(path[len("/api/library/"):]).lstrip("/")
                fpath = safe_join(LIBRARY_DIR, rel_lib)
                if not os.path.isfile(fpath):
                    return self._send_json({"error": "Library asset not found"}, 404)
                ctype, _ = mimetypes.guess_type(fpath)
                return self._send_bytes(open(fpath, "rb").read(), ctype or "application/octet-stream")

            # GET /api/exports/<fname> — Download rendered MP4 exports
            m = re.match(r"^/api/exports/([^/]+)$", path)
            if m:
                fname = os.path.basename(m.group(1))
                fpath = safe_join(EXPORTS_DIR, fname)
                if not os.path.isfile(fpath):
                    return self._send_json({"error": "Export not found"}, 404)
                return self._send_bytes(open(fpath, "rb").read(), "video/mp4", filename=fname)

            # GET /api/scenes
            if path == "/api/scenes":
                return self._send_json({"scenes": list_scenes()})

            # GET /api/scenes/<sid>
            m = re.match(r"^/api/scenes/([^/]+)$", path)
            if m:
                sid = slugify(m.group(1))
                sjson = safe_join(SCENES_DIR, sid, "scene.json")
                if not os.path.exists(sjson):
                    return self._send_json({"error": "Scene not found"}, 404)
                return self._send_json(read_json(sjson))

            # GET /api/scenes/<sid>/preview.png?t=<ms>&w=<px>
            m = re.match(r"^/api/scenes/([^/]+)/preview\.png$", path)
            if m:
                sid = slugify(m.group(1))
                sjson = safe_join(SCENES_DIR, sid, "scene.json")
                if not os.path.exists(sjson):
                    return self._send_json({"error": "Scene not found"}, 404)
                qs = urllib.parse.parse_qs(parsed.query)
                t_ms = float(qs.get("t", ["0"])[0])
                w = max(64, min(2160, int(qs.get("w", ["800"])[0])))
                show_ee = qs.get("showEasterEggs", ["1"])[0] != "0"
                gpu_accel = qs.get("gpu", ["1"])[0] != "0"
                show_sub = qs.get("showSubtitles", ["1"])[0] != "0"
                img = render_scene_frame(
                    ROOT, read_json(sjson), t_ms, width=w,
                    show_easter_eggs=show_ee, gpu_accel=gpu_accel, show_subtitles=show_sub,
                )
                return self._send_bytes(to_png_bytes(img), "image/png")

            # GET /api/scenes/<sid>/contact-sheet.png?n=8&w=1600&cols=4
            m = re.match(r"^/api/scenes/([^/]+)/contact-sheet\.png$", path)
            if m:
                sid = slugify(m.group(1))
                sjson = safe_join(SCENES_DIR, sid, "scene.json")
                if not os.path.exists(sjson):
                    return self._send_json({"error": "Scene not found"}, 404)
                qs = urllib.parse.parse_qs(parsed.query)
                n = int(qs.get("n", ["8"])[0])
                w = int(qs.get("w", ["1600"])[0])
                cols = int(qs.get("cols", ["4"])[0])
                img = scene_contact_sheet(ROOT, read_json(sjson), n=n, width=w, cols=cols)
                return self._send_bytes(to_png_bytes(img), "image/png")

            # GET /api/scenes/<sid>/assets/<fname_or_rel> (supports library/ fallback matching engine/preview.py)
            m = re.match(r"^/api/scenes/([^/]+)/assets/(.+)$", path)
            if m:
                sid = slugify(m.group(1))
                rel = urllib.parse.unquote(m.group(2)).lstrip("/")
                if ".." in rel.split("/"):
                    return self._send_json({"error": "Invalid asset path"}, 400)
                fpath = safe_join(SCENES_DIR, sid, "assets", rel)
                if not os.path.exists(fpath):
                    fpath = safe_join(ROOT, rel) if rel.startswith("library/") else safe_join(LIBRARY_DIR, rel)
                if not os.path.exists(fpath):
                    return self._send_json({"error": "Asset not found"}, 404)
                ctype, _ = mimetypes.guess_type(fpath)
                return self._send_bytes(open(fpath, "rb").read(), ctype or "image/png")

            # GET /api/scenes/<sid>/export/web-scene.html
            m = re.match(r"^/api/scenes/([^/]+)/export/web-scene\.html$", path)
            if m:
                sid = slugify(m.group(1))
                sdir = safe_join(SCENES_DIR, sid)
                scene = read_json(os.path.join(sdir, "scene.json"))
                html_bytes = export_scene_web_html(sdir, scene, LIBRARY_DIR)
                return self._send_bytes(html_bytes, "text/html; charset=utf-8", filename=f"{sid}_multiplane_scene.html")

            # GET /api/films — List storyboard films
            if path == "/api/films":
                return self._send_json({"films": list_films()})

            # GET /api/films/<fid>
            m = re.match(r"^/api/films/([^/]+)$", path)
            if m:
                fid = slugify(m.group(1))
                fjson = safe_join(FILMS_DIR, fid, "film.json")
                if not os.path.exists(fjson):
                    return self._send_json({"error": "Film not found"}, 404)
                return self._send_json(read_json(fjson))

            # GET /api/films/<fid>/contact-sheet.png?perClip=3&w=1600&cols=6
            m = re.match(r"^/api/films/([^/]+)/contact-sheet\.png$", path)
            if m:
                fid = slugify(m.group(1))
                fjson = safe_join(FILMS_DIR, fid, "film.json")
                if not os.path.exists(fjson):
                    return self._send_json({"error": "Film not found"}, 404)
                qs = urllib.parse.parse_qs(parsed.query)
                per = int(qs.get("perClip", ["3"])[0])
                w = int(qs.get("w", ["1600"])[0])
                cols = int(qs.get("cols", ["6"])[0])
                img = film_contact_sheet(ROOT, read_json(fjson), per_clip=per, width=w, cols=cols)
                return self._send_bytes(to_png_bytes(img), "image/png")

            # GET /api/films/<fid>/audio/<fname> (with Range support for smooth audio seeking)
            m = re.match(r"^/api/films/([^/]+)/audio/([^/]+)$", path)
            if m:
                fid, fname = slugify(m.group(1)), os.path.basename(m.group(2))
                fpath = safe_join(FILMS_DIR, fid, "audio", fname)
                if not os.path.exists(fpath):
                    return self._send_json({"error": "Audio not found"}, 404)
                ctype, _ = mimetypes.guess_type(fpath)
                ctype = ctype or "audio/mpeg"
                data = open(fpath, "rb").read()
                total = len(data)
                rng = self.headers.get("Range")
                byte_range = _parse_byte_range(rng, total)
                if byte_range == "unsatisfiable":
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if byte_range is not None:
                    start, end = byte_range
                    chunk = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self.wfile.write(data)
                return

            # GET /api/scenes/<sid>/qa — Pre-render scene QA audit (Safe zones, reading speed, overlap)
            m = re.match(r"^/api/scenes/([^/]+)/qa$", path)
            if m:
                sid = slugify(m.group(1))
                return self._send_json(validate_scene_qa(ROOT, sid))

            # GET /api/feedback/open — All open (or all) pinned user comments across scenes
            if path == "/api/feedback/open":
                qs = urllib.parse.parse_qs(parsed.query)
                film_id = (qs.get("filmId") or [None])[0]
                inc = (qs.get("includeResolved") or ["0"])[0] in ("1", "true", "yes")
                return self._send_json(list_open_feedback_pins(Path(ROOT), film_id=film_id, include_resolved=inc))

            # GET /api/projects/summary — Film/project scene grouping + open pin counts
            if path == "/api/projects/summary":
                return self._send_json(list_projects_summary(Path(ROOT)))

            # GET /api/blueprints — Reusable v9.1 film genre blueprints
            if path == "/api/blueprints":
                return self._send_json({"ok": True, "blueprints": list_blueprints()})

            # GET /api/tools/benchmark-metal — Measure Metal GPU vs CPU post-FX frame timing
            if path == "/api/tools/benchmark-metal":
                qs = urllib.parse.parse_qs(parsed.query)
                bw = max(64, min(2160, int(qs.get("w", ["1080"])[0])))
                bh = max(64, min(2160, int(qs.get("h", ["1920"])[0])))
                bf = max(2, min(20, int(qs.get("frames", ["6"])[0])))
                return self._send_json(benchmark_metal_vs_cpu(ROOT, width=bw, height=bh, frames=bf))

            # Static files
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            fpath = safe_join(STATIC_DIR, rel)
            if os.path.isfile(fpath):
                ctype, _ = mimetypes.guess_type(fpath)
                return self._send_bytes(open(fpath, "rb").read(), ctype or "application/octet-stream")

            return self._send_json({"error": "Not found"}, 404)

        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        expected_ctype = "video/webm" if path == "/api/convert-mp4" else "application/json"
        if not self._validate_mutation_headers(expected_ctype):
            return

        try:
            if path == "/api/update/apply":
                res = apply_update()
                restart_soon()
                return self._send_json(res)

            # POST /api/convert-mp4 — Convert recorded WebM blob to Instagram-ready H.264 MP4 via local ffmpeg
            if path == "/api/convert-mp4":
                if not has_ffmpeg():
                    return self._send_json(
                        {"error": "ffmpeg mangler på din Mac — installér gratis med: brew install ffmpeg (du kan stadig gemme .webm!)"},
                        400,
                    )
                qs = urllib.parse.parse_qs(parsed.query)
                fname = re.sub(r"[^a-zA-Z0-9_.-]+", "_", qs.get("name", ["celstudio_reel.mp4"])[0])
                if not fname.endswith(".mp4"):
                    fname += ".mp4"
                film_id = qs.get("filmId", [None])[0]
                include_audio = qs.get("includeAudio", ["0"])[0] == "1"
                audio_offset_ms = float(qs.get("audioOffsetMs", ["0"])[0] or 0)
                length = int(self.headers.get("Content-Length", "0"))
                raw_webm = self.rfile.read(length) if length > 0 else b""
                if not raw_webm:
                    return self._send_json({"error": "Tom videofil modtaget"}, 400)

                audio_path = None
                if include_audio and film_id:
                    fjson = safe_join(FILMS_DIR, slugify(film_id), "film.json")
                    if os.path.exists(fjson):
                        fdata = read_json(fjson)
                        afile = (fdata.get("audio") or {}).get("file")
                        if afile:
                            cand = safe_join(FILMS_DIR, slugify(film_id), "audio", os.path.basename(afile))
                            if os.path.exists(cand):
                                audio_path = cand

                with tempfile.TemporaryDirectory() as tmp:
                    in_p = os.path.join(tmp, "in.webm")
                    out_p = os.path.join(tmp, "out.mp4")
                    open(in_p, "wb").write(raw_webm)
                    cmd = ["ffmpeg", "-y", "-i", in_p]
                    if audio_path:
                        if audio_offset_ms > 0:
                            cmd += ["-ss", f"{audio_offset_ms / 1000.0:.3f}"]
                        cmd += ["-i", audio_path, "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k", "-shortest"]
                    else:
                        cmd += ["-an"]
                    # Ensure even dimensions + yuv420p + faststart for 100% Instagram/iOS compatibility!
                    cmd += [
                        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_p,
                    ]
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                    if proc.returncode != 0 or not os.path.exists(out_p):
                        return self._send_json({"error": f"ffmpeg fejl: {proc.stderr[-300:]}"}, 500)
                    mp4_bytes = open(out_p, "rb").read()
                return self._send_bytes(mp4_bytes, "video/mp4", filename=fname)

            body = self._read_body_json()

            # POST /api/characters — Create new reusable character
            if path == "/api/characters":
                name = (body.get("name") or "Ny Karakter").strip()
                cid = slugify(body.get("id") or name)
                cdir = safe_join(LIBRARY_DIR, cid)
                if os.path.exists(os.path.join(cdir, "character.json")):
                    return self._send_json({"error": f"Character '{cid}' already exists"}, 409)
                os.makedirs(os.path.join(cdir, "actions"), exist_ok=True)
                char_data = {
                    "id": cid,
                    "name": name,
                    "description": body.get("description", ""),
                    "stylePrompt": body.get("stylePrompt", "Classic 1990s Disney and European 2D feature animation, warm dark-sepia ink outlines with variable lineweight, flat rich colors with crisp one-step cel shading"),
                    "signatureMarks": body.get("signatureMarks", []),
                    "palette": body.get("palette", {}),
                    "sequences": body.get("sequences", []),
                    "createdAt": int(time.time()),
                }
                write_json(os.path.join(cdir, "character.json"), char_data)
                if body.get("masterDataUrl"):
                    raw = base64.b64decode(body["masterDataUrl"].split(",", 1)[-1])
                    im = Image.open(io.BytesIO(raw)).convert("RGBA")
                    im.save(os.path.join(cdir, "master.png"))
                # Create default idle action
                aid = "idle"
                adir = os.path.join(cdir, "actions", aid)
                os.makedirs(os.path.join(adir, "frames"), exist_ok=True)
                write_json(os.path.join(adir, "action.json"), {
                    "id": aid,
                    "name": "Idle / Grundstilling",
                    "canvasW": 440,
                    "canvasH": 620,
                    "groundY": 592,
                    "defaultSpeed": 1.35,
                    "loopMode": "loop",
                    "frames": [],
                    "comments": [],
                })
                return self._send_json({"character": char_data, "characters": list_characters()}, 201)

            # POST /api/characters/<cid>/actions — Create new action for character
            m = re.match(r"^/api/characters/([^/]+)/actions$", path)
            if m:
                cid = slugify(m.group(1))
                cdir = safe_join(LIBRARY_DIR, cid)
                aname = (body.get("name") or "Ny handling").strip()
                aid = slugify(body.get("id") or aname)
                adir = safe_join(cdir, "actions", aid)
                os.makedirs(os.path.join(adir, "frames"), exist_ok=True)
                adata = {
                    "id": aid,
                    "name": aname,
                    "canvasW": 440,
                    "canvasH": 620,
                    "groundY": 592,
                    "defaultSpeed": 1.35,
                    "loopMode": "loop",
                    "frames": [],
                    "comments": [],
                }
                write_json(os.path.join(adir, "action.json"), adata)
                return self._send_json({"action": adata, "characters": list_characters()}, 201)

            # POST /api/characters/<cid>/actions/<aid>/import-strip
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/import-strip$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                ajson = os.path.join(adir, "action.json")
                action = read_json(ajson)
                frames_dir = os.path.join(adir, "frames")
                strips_dir = os.path.join(adir, "strips")
                os.makedirs(frames_dir, exist_ok=True)
                os.makedirs(strips_dir, exist_ok=True)

                data_url = body.get("imageDataUrl", "")
                if not data_url:
                    return self._send_json({"error": "Mangler billede"}, 400)
                raw = base64.b64decode(data_url.split(",", 1)[-1])
                src_img = Image.open(io.BytesIO(raw))

                # Archive original uploaded Nano Banana 3 strip
                ts = int(time.time() * 1000)
                src_img.save(os.path.join(strips_dir, f"strip_{ts}.png"))

                expected = int(body.get("expectedCount", 0))
                insert_mode = body.get("insertMode", "append")  # append | insert_after | replace
                target_idx = int(body.get("targetIdx", max(0, len(action["frames"]) - 1)))
                default_dur = int(body.get("durationMs", 110))
                label_prefix = (body.get("labelPrefix") or "Ny frame").strip()

                raw_cels = slice_strip(src_img, expected_count=expected)
                # Use tallest cel in strip as strip ref_height so squash & stretch is preserved!
                heights = [measure_character(c)["height"] for c in raw_cels]
                ref_h = max(heights) if heights else 500.0

                cw = int(action.get("canvasW", 440))
                ch = int(action.get("canvasH", 620))
                gy = int(action.get("groundY", 592))
                new_entries = []
                for idx, cel in enumerate(raw_cels):
                    reg_img, info = register_frame(cel, canvas_w=cw, canvas_h=ch, ground_y=gy, ref_height=ref_h)
                    fid = f"f_{ts}_{idx+1}"
                    fname = f"{fid}.png"
                    reg_img.save(os.path.join(frames_dir, fname), optimize=True)
                    new_entries.append({
                        "id": fid,
                        "label": f"{label_prefix} {idx+1}" if len(raw_cels) > 1 else label_prefix,
                        "note": "Importeret fra Nano Banana 3",
                        "file": fname,
                        "durationMs": default_dur,
                        "offsetX": 0,
                        "offsetY": 0,
                        "scale": 1.0,
                        "rotation": 0.0,
                        "enabled": True,
                        "status": "draft",
                        "isHold": False,
                        "glowAnchor": info.get("glowAnchor"),
                    })

                frames = action.get("frames", [])
                if insert_mode == "replace" and 0 <= target_idx < len(frames) and new_entries:
                    # Keep old frame timing/label if replacing single frame
                    old = frames[target_idx]
                    new_entries[0]["label"] = old.get("label", new_entries[0]["label"])
                    new_entries[0]["durationMs"] = old.get("durationMs", default_dur)
                    frames[target_idx : target_idx + 1] = new_entries
                elif insert_mode == "insert_after" and 0 <= target_idx < len(frames):
                    frames[target_idx + 1 : target_idx + 1] = new_entries
                else:
                    frames.extend(new_entries)

                action["frames"] = frames
                write_json(ajson, action)
                return self._send_json({"addedCount": len(new_entries), "action": action})

            # POST /api/characters/<cid>/actions/<aid>/prompt-pack
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/prompt-pack$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                cdir = safe_join(LIBRARY_DIR, cid)
                adir = safe_join(cdir, "actions", aid)
                character = read_json(os.path.join(cdir, "character.json"))
                action = read_json(os.path.join(adir, "action.json"))
                pack = build_prompt_pack(
                    character=character,
                    action=action,
                    mode=body.get("mode", "inbetweens"),
                    frame_a_idx=int(body.get("frameAIdx", 0)),
                    frame_b_idx=body.get("frameBIdx"),
                    count=int(body.get("count", 4)),
                    user_direction=body.get("direction", ""),
                    transparent_native=bool(body.get("transparentNative", False)),
                    allow_costume_change=bool(body.get("allowCostumeChange", False)),
                )
                return self._send_json(pack)

            # POST /api/characters/<cid>/actions/<aid>/stabilize — Scoped Idle Lock, Stand-Foot Lock, or Reset Offsets
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/stabilize$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                ajson = os.path.join(adir, "action.json")
                action = read_json(ajson)
                mode = body.get("mode", "idle_range")
                result = {}
                if mode == "idle_range":
                    start_i = int(body.get("startIdx", 0))
                    end_i = int(body.get("endIdx", start_i))
                    anc_i = body.get("anchorIdx")
                    changes = stabilize_idle_range(adir, action, start_i, end_i, anchor_idx=anc_i)
                    result = {"mode": mode, "changes": changes}
                elif mode == "stand_foot":
                    fi = int(body.get("frameIdx", 0))
                    ri = body.get("refIdx")
                    change = lock_stand_foot(adir, action, fi, ref_idx=ri)
                    result = {"mode": mode, "change": change}
                elif mode == "reset_offsets":
                    scope = body.get("scope", "all")
                    fi = int(body.get("frameIdx", 0))
                    frames = action.get("frames", [])
                    if scope == "frame" and 0 <= fi < len(frames):
                        frames[fi]["offsetX"] = 0
                        frames[fi]["offsetY"] = 0
                    else:
                        for f in frames:
                            f["offsetX"] = 0
                            f["offsetY"] = 0
                    result = {"mode": mode, "scope": scope}
                else:
                    return self._send_json({"error": f"Unknown stabilize mode: {mode}"}, 400)
                write_json(ajson, action)
                return self._send_json({**result, "action": action, "gaps": compute_gap_scores(adir, action)})

            # POST /api/characters/<cid>/actions/<aid>/timing-preset — Apply 12fps / 24fps / ease_in_out curve
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/timing-preset$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                ajson = os.path.join(adir, "action.json")
                action = read_json(ajson)
                preset = body.get("preset", "ease_in_out")
                apply_timing_preset(action, preset)
                write_json(ajson, action)
                return self._send_json({"preset": preset, "action": action})

            # POST /api/characters/<cid>/actions/<aid>/interpolate — Non-destructive RIFE 2x/4x cache
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)/interpolate$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                adir = safe_join(LIBRARY_DIR, cid, "actions", aid)
                ajson = os.path.join(adir, "action.json")
                action = read_json(ajson)
                factor = int(body.get("factor", 2))
                model_name = body.get("model")
                crisp = float(body.get("inkCrispness", 0.35))
                manifest = build_interpolated_sequence(
                    root_dir=ROOT,
                    action_dir=adir,
                    action=action,
                    factor=factor,
                    model_name=model_name,
                    ink_crispness=crisp,
                )
                if body.get("saveActive", True):
                    action["rifeExportFactor"] = factor
                    action["rifeModel"] = manifest.get("model")
                    action["rifeInkCrispness"] = crisp
                    write_json(ajson, action)
                return self._send_json(manifest)

            # POST /api/scenes — Create a new Multiplane scene (9:16 Reels, 4:5, 1:1, or 16:9)
            if path == "/api/scenes":
                name = (body.get("name") or "New Scene").strip()
                sid = slugify(body.get("id") or name)
                sdir = safe_join(SCENES_DIR, sid)
                if os.path.exists(os.path.join(sdir, "scene.json")):
                    return self._send_json({"error": f"Scene '{sid}' already exists"}, 409)
                os.makedirs(os.path.join(sdir, "assets"), exist_ok=True)
                w, h, asp = resolve_aspect_size(body.get("aspect"), body.get("width"), body.get("height"))
                dur = int(body.get("durationMs", 8000))
                fps_val = validate_fps(body.get("fps"), default=(30 if asp == "9:16" else 24))
                style_mode = body.get("styleMode") or ("spiderverse" if asp == "9:16" else "classic")
                sdata = {
                    "id": sid,
                    "name": name,
                    "width": w,
                    "height": h,
                    "aspect": asp,
                    "durationMs": dur,
                    "fps": fps_val,
                    "locked": False,
                    "styleMode": style_mode,
                    "activeTake": "A",
                    "fx": {"bassPulse": 0.0, "cmykHitMs": [], "shakeHits": [], "speedLines": 0.0},
                    "camera": {
                        "focalX": 0.5,
                        "focalY": 0.5,
                        "keyframes": [
                            {"t": 0, "x": 0, "y": 0, "zoom": 1.0, "ease": "easeInOut"},
                            {"t": dur, "x": 0, "y": 0, "zoom": 1.0, "ease": "easeOut"},
                        ]
                    },
                    "layers": [],
                    "comments": [],
                }
                write_json(os.path.join(sdir, "scene.json"), sdata)
                return self._send_json({"scene": sdata, "scenes": list_scenes()}, 201)

            # POST /api/scenes/<sid>/takes — Non-destructive A/B takes (clone or switch)
            m = re.match(r"^/api/scenes/([^/]+)/takes$", path)
            if m:
                sid = slugify(m.group(1))
                sjson = safe_join(SCENES_DIR, sid, "scene.json")
                if not os.path.exists(sjson):
                    return self._send_json({"error": "Scene not found"}, 404)
                cur = read_json(sjson)
                if cur.get("locked") and not body.get("force"):
                    return self._send_json({"error": "Scene is locked. Unlock it before editing takes."}, 423)
                takes = cur.get("takes") or {}
                if "A" not in takes:
                    takes["A"] = snapshot_take_fields(cur)
                cur["takes"] = takes
                if cur.get("activeTake") in takes:
                    sync_active_take(cur)
                action_kind = body.get("action", "switch")
                if action_kind == "clone":
                    src = validate_take_key(body.get("from", cur.get("activeTake", "A")))
                    dst = validate_take_key(body.get("to", "B" if src == "A" else "A"))
                    if src not in takes:
                        return self._send_json({"error": f"Source take '{src}' not found"}, 404)
                    takes[dst] = json.loads(json.dumps(takes[src]))
                    cur["takes"] = takes
                    apply_take_to_scene(cur, dst)
                else:
                    target = validate_take_key(body.get("take", "A"))
                    if target not in takes:
                        return self._send_json({"error": f"Take '{target}' not found"}, 404)
                    apply_take_to_scene(cur, target)
                save_scene(ROOT, sjson, cur, reason=f"take_{action_kind}", force=bool(body.get("force")))
                return self._send_json({"ok": True, "scene": cur, "scenes": list_scenes()})

            # POST /api/scenes/<sid>/quick-render — Fast deterministic MP4 render of a single scene
            m = re.match(r"^/api/scenes/([^/]+)/quick-render$", path)
            if m:
                if not has_ffmpeg():
                    return self._send_json({"error": "ffmpeg is not installed (run: brew install ffmpeg)"}, 400)
                sid = slugify(m.group(1))
                sjson = safe_join(SCENES_DIR, sid, "scene.json")
                if not os.path.exists(sjson):
                    return self._send_json({"error": "Scene not found"}, 404)
                sc = read_json(sjson)
                show_ee = bool(body.get("showEasterEggs", True))
                w = int(body.get("width") or sc.get("width") or 1080)
                h = int(body.get("height") or sc.get("height") or 1920)
                fps = validate_fps(body["fps"]) if body.get("fps") is not None else int(sc.get("fps") or 30)
                out_name = f"quick_{sid}.mp4"
                out_path = safe_join(EXPORTS_DIR, out_name)
                film_stub = {"id": f"quick_{sid}", "width": w, "height": h, "fps": fps, "audio": {"muteOnExport": True}, "clips": [{"sceneId": sid}]}
                res = render_film_mp4(ROOT, film_stub, out_path, scene_id=sid, show_easter_eggs=show_ee)
                return self._send_json({**res, "downloadUrl": f"/api/exports/{out_name}", "filename": out_name})

            # POST /api/scout-media — Run local EXIF/GPS media scouter
            if path == "/api/scout-media":
                from scripts.scout_media import scout_media
                make_sheets = bool(body.get("contactSheets", False))
                idx = scout_media(ROOT, make_contact_sheets=make_sheets)
                return self._send_json(idx)

            # POST /api/scenes/<sid>/upload-layer — Upload background/prop/foreground image layer
            m = re.match(r"^/api/scenes/([^/]+)/upload-layer$", path)
            if m:
                sid = slugify(m.group(1))
                sdir = safe_join(SCENES_DIR, sid)
                sjson_p, scene = load_scene_for_edit(ROOT, sid, force=bool(body.get("force")))
                sjson = str(sjson_p)
                sw = int(scene.get("width", 1280) or 1280)
                sh = int(scene.get("height", 720) or 720)
                assets_dir = os.path.join(sdir, "assets")
                os.makedirs(assets_dir, exist_ok=True)

                data_url = body.get("imageDataUrl", "")
                if not data_url:
                    return self._send_json({"error": "Mangler billede"}, 400)
                raw = base64.b64decode(data_url.split(",", 1)[-1])
                im = Image.open(io.BytesIO(raw))
                remove_bg = bool(body.get("removeBg", True))
                layer_name = (body.get("name") or "Nyt billed-lag").strip()
                parallax = float(body.get("parallax", 0.75 if remove_bg else 0.45))

                ts = int(time.time() * 1000)
                if remove_bg:
                    im = extract_clean_rgba(im, prop_mode=True)
                    bbox = im.getbbox()
                    if bbox:
                        im = im.crop(bbox)
                    fname = f"layer_{ts}.png"
                    im.save(os.path.join(assets_dir, fname), format="PNG", optimize=True)
                    init_scale = min(1.0, (sw * 0.45) / max(1, im.width))
                else:
                    im = im.convert("RGB")
                    fname = f"bg_{ts}.jpg"
                    im.save(os.path.join(assets_dir, fname), format="JPEG", quality=92)
                    init_scale = max(float(sw) / max(1, im.width), float(sh) / max(1, im.height)) * 1.08

                new_layer = {
                    "id": f"l_{ts}",
                    "name": layer_name,
                    "type": "image",
                    "file": fname,
                    "parallax": parallax,
                    "visible": True,
                    "opacity": 1.0,
                    "inMs": 0,
                    "outMs": None,
                    "clipBottom": 0.0,
                    "bob": {"amp": 0, "freq": 1.5, "rotAmp": 0},
                    "keyframes": [
                        {"t": 0, "x": sw // 2, "y": sh // 2, "scale": round(init_scale, 3), "rot": 0, "arc": 0, "ease": "easeInOut"}
                    ],
                }
                if not remove_bg:
                    scene["layers"].insert(0, new_layer)
                else:
                    scene["layers"].append(new_layer)
                write_json(sjson, scene)
                return self._send_json({"layer": new_layer, "scene": scene})

            # POST /api/scenes/<sid>/prompt-pack — Generate style-locked Nano Banana 3 scene prompt
            m = re.match(r"^/api/scenes/([^/]+)/prompt-pack$", path)
            if m:
                sid = slugify(m.group(1))
                scene = read_json(safe_join(SCENES_DIR, sid, "scene.json"))
                cid = body.get("charId")
                character = None
                if cid:
                    cpath = safe_join(LIBRARY_DIR, slugify(cid), "character.json")
                    if os.path.exists(cpath):
                        character = read_json(cpath)
                pack = build_scene_prompt_pack(
                    scene=scene,
                    character=character,
                    asset_kind=body.get("kind", "prop"),
                    direction=body.get("direction", ""),
                )
                return self._send_json(pack)

            # POST /api/films — Create a new Storyboard / Reel film
            if path == "/api/films":
                name = (body.get("name") or "Ny Film").strip()
                fid = slugify(body.get("id") or name)
                fdir = safe_join(FILMS_DIR, fid)
                if os.path.exists(os.path.join(fdir, "film.json")):
                    return self._send_json({"error": f"Film '{fid}' already exists"}, 409)
                os.makedirs(os.path.join(fdir, "audio"), exist_ok=True)
                w, h, asp = resolve_aspect_size(body.get("aspect", "9:16"), body.get("width"), body.get("height"))
                fdata = {
                    "id": fid,
                    "name": name,
                    "width": w,
                    "height": h,
                    "aspect": asp,
                    "fps": validate_fps(body.get("fps"), default=30),
                    "audio": {"file": None, "name": None, "offsetMs": 0, "volume": 0.85, "muteOnExport": True},
                    "beats": [],
                    "clips": body.get("clips", []),
                }
                write_json(os.path.join(fdir, "film.json"), fdata)
                return self._send_json({"film": fdata, "films": list_films()}, 201)

            # POST /api/films/<fid>/upload-audio — Attach local reference audio or video clip (.mp3/.m4a/.wav/.ogg/.mov/.mp4)
            m = re.match(r"^/api/films/([^/]+)/upload-audio$", path)
            if m:
                fid = slugify(m.group(1))
                fdir = safe_join(FILMS_DIR, fid)
                fjson = os.path.join(fdir, "film.json")
                if not os.path.exists(fjson):
                    return self._send_json({"error": "Film not found"}, 404)
                film = read_json(fjson)
                data_url = body.get("audioDataUrl", "")
                orig_name = os.path.basename(body.get("name") or "music.mp3")
                if not data_url:
                    return self._send_json({"error": "Missing audio file"}, 400)
                ext = os.path.splitext(orig_name)[1].lower()
                if ext not in (".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac", ".mov", ".mp4"):
                    ext = ".mp3"
                raw_audio = base64.b64decode(data_url.split(",", 1)[-1])
                audio_dir = os.path.join(fdir, "audio")
                os.makedirs(audio_dir, exist_ok=True)
                ts_ms = int(time.time() * 1000)
                if ext in (".mov", ".mp4") and has_ffmpeg():
                    with tempfile.TemporaryDirectory() as tmp:
                        vid_p = os.path.join(tmp, f"in{ext}")
                        open(vid_p, "wb").write(raw_audio)
                        fname = f"ref_{ts_ms}.m4a"
                        out_p = os.path.join(audio_dir, fname)
                        proc = subprocess.run(
                            ["ffmpeg", "-y", "-v", "error", "-i", vid_p, "-vn", "-c:a", "aac", "-b:a", "192k", out_p],
                            capture_output=True, text=True, timeout=60,
                        )
                        if proc.returncode != 0 or not os.path.exists(out_p):
                            return self._send_json({"error": f"Could not extract audio from video: {proc.stderr[-200:]}"}, 400)
                else:
                    fname = f"ref_{ts_ms}{ext}"
                    open(os.path.join(audio_dir, fname), "wb").write(raw_audio)
                cur_audio = film.get("audio") or {}
                cur_audio.update({
                    "file": fname,
                    "name": orig_name,
                    "offsetMs": int(cur_audio.get("offsetMs", 0)),
                    "volume": float(cur_audio.get("volume", 0.85)),
                    "muteOnExport": bool(cur_audio.get("muteOnExport", True)),
                })
                film["audio"] = cur_audio
                write_json(fjson, film)
                return self._send_json({"film": film, "films": list_films()})

            # POST /api/films/<fid>/analyze-beats — Analyze reference audio beats & 808 accents
            m = re.match(r"^/api/films/([^/]+)/analyze-beats$", path)
            if m:
                fid = slugify(m.group(1))
                fdir = safe_join(FILMS_DIR, fid)
                fjson = os.path.join(fdir, "film.json")
                if not os.path.exists(fjson):
                    return self._send_json({"error": "Film not found"}, 404)
                film = read_json(fjson)
                aud = film.get("audio") or {}
                afile = aud.get("file")
                if not afile:
                    return self._send_json({"error": "No reference audio uploaded for this film"}, 400)
                cand = safe_join(fdir, "audio", os.path.basename(afile))
                if not os.path.exists(cand):
                    cand = os.path.join(ROOT, afile)
                if not os.path.exists(cand):
                    return self._send_json({"error": "Reference audio file missing on disk"}, 404)
                target_bpm = float(body.get("targetBpm") or film.get("bpm") or 112.0)
                off_ms = int(body.get("offsetMs") if body.get("offsetMs") is not None else (aud.get("offsetMs") or 0))
                res = analyze_audio_beats(cand, target_bpm=target_bpm, offset_ms=off_ms)
                film["bpm"] = res["bpm"]
                film["beats"] = res["beats"]
                film["bars"] = res["bars"]
                film["accents"] = res["accents"]
                aud["offsetMs"] = off_ms
                film["audio"] = aud
                write_json(fjson, film)
                return self._send_json({"ok": True, "analysis": res, "film": film})

            # POST /api/films/<fid>/render-mp4 — Deterministic 30fps H.264 MP4 render
            m = re.match(r"^/api/films/([^/]+)/render-mp4$", path)
            if m:
                if not has_ffmpeg():
                    return self._send_json({"error": "ffmpeg is not installed (run: brew install ffmpeg)"}, 400)
                fid = slugify(m.group(1))
                fjson = safe_join(FILMS_DIR, fid, "film.json")
                if not os.path.exists(fjson):
                    return self._send_json({"error": "Film not found"}, 404)
                film = read_json(fjson)
                if "muteOnExport" in body:
                    film.setdefault("audio", {})["muteOnExport"] = bool(body["muteOnExport"])
                show_ee = bool(body.get("showEasterEggs", True))
                out_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", body.get("filename") or f"{fid}_9x16.mp4")
                if not out_name.endswith(".mp4"):
                    out_name += ".mp4"
                out_path = safe_join(EXPORTS_DIR, out_name)
                res = render_film_mp4(ROOT, film, out_path, show_easter_eggs=show_ee)
                return self._send_json({**res, "downloadUrl": f"/api/exports/{out_name}", "filename": out_name})

            # POST /api/tools/import-chroma — Chroma-key extract video into local character action
            if path == "/api/tools/import-chroma":
                if not has_ffmpeg():
                    return self._send_json({"error": "ffmpeg mangler på din Mac"}, 400)
                vp = self._resolve_safe_workspace_path(body.get("videoPath", ""))
                res = import_chroma_action(
                    ROOT, vp, slugify(body["charId"]), slugify(body["actionId"]),
                    fps=int(body.get("fps", 24)),
                    chroma_color=body.get("chromaColor", "green"),
                    despill=bool(body.get("despill", True)),
                )
                return self._send_json(res)

            # POST /api/tools/extract-anchor — Scene N -> N+1 continuity anchor + lighting profile
            if path == "/api/tools/extract-anchor":
                raw_out = body.get("outPath")
                out_p = self._resolve_safe_workspace_path(raw_out) if raw_out else None
                res = extract_scene_anchor(
                    ROOT, slugify(body["sceneId"]),
                    at=body.get("at", "end"),
                    out_path=out_p,
                    width=body.get("width"),
                )
                return self._send_json(res)

            # POST /api/tools/lipsync — Analyze local speech audio & attach mouth layer
            if path == "/api/tools/lipsync":
                ap = self._resolve_safe_workspace_path(body.get("audioPath", ""))
                res = analyze_lipsync(ap, fps=int(body.get("fps", 24)))
                return self._send_json({"ok": True, **res})

            # POST /api/tools/puppet-rig — Build articulated 2D cutout puppet hierarchy
            if path == "/api/tools/puppet-rig":
                res = build_puppet_rig(
                    ROOT, slugify(body["sceneId"]), slugify(body.get("rigId") or "puppet"),
                    float(body.get("baseX", 540)), float(body.get("baseY", 1200)),
                    body.get("parts") or [],
                    force=bool(body.get("force")),
                )
                return self._send_json(res)

            # POST /api/tools/detect-anchors — Auto-detect anatomical character landmarks
            if path == "/api/tools/detect-anchors":
                ip = self._resolve_safe_workspace_path(body.get("imagePath", ""))
                return self._send_json(detect_character_anchors(ip))

            # POST /api/tools/acting-preset — One-call choreography preset on a layer
            if path == "/api/tools/acting-preset":
                res = apply_acting_preset(
                    ROOT, slugify(body["sceneId"]), body["layerId"], body["preset"],
                    start_ms=float(body.get("startMs", 0.0)),
                    duration_ms=float(body.get("durationMs", 1600.0)),
                    opts=body.get("opts") or {},
                    force=bool(body.get("force")),
                )
                return self._send_json(res)

            # POST /api/tools/track-video — 2D NCC point tracking across real-life video
            if path == "/api/tools/track-video":
                if not has_ffmpeg():
                    return self._send_json({"error": "ffmpeg mangler på din Mac"}, 400)
                vp = self._resolve_safe_workspace_path(body.get("videoPath", ""))
                res = track_video_point(
                    vp, float(body["xNorm"]), float(body["yNorm"]),
                    target_w=int(body.get("targetW", 1080)),
                    target_h=int(body.get("targetH", 1920)),
                    fps=int(body.get("fps", 15)),
                )
                return self._send_json(res)

            # POST /api/tools/depth-slice — Apple Vision 2.5D depth planes + geometry-locked ink
            if path == "/api/tools/depth-slice":
                ip = self._resolve_safe_workspace_path(body.get("imagePath", ""))
                raw_od = body.get("outDir")
                od = (
                    self._resolve_safe_workspace_path(raw_od)
                    if raw_od
                    else safe_join(LIBRARY_DIR, "depth_slices", slugify(os.path.splitext(os.path.basename(ip))[0]))
                )
                return self._send_json(slice_photo_depth_layers(ip, od, mode=str(body.get("mode", "foreground"))))

            # POST /api/tools/extract-ink — Geometry-locked photo ink contour extraction
            if path == "/api/tools/extract-ink":
                ip = self._resolve_safe_workspace_path(body.get("imagePath", ""))
                op = self._resolve_safe_workspace_path(body.get("outPath", ""))
                ink = extract_ink_contours(ip, strength=float(body.get("strength", 1.0)), transparent_bg=bool(body.get("transparentBg", True)))
                os.makedirs(os.path.dirname(os.path.abspath(op)), exist_ok=True)
                ink.save(op, optimize=True)
                return self._send_json({"ok": True, "path": op, "width": ink.size[0], "height": ink.size[1]})

            # POST /api/tools/track-planar — 2-point planar video tracker (pos, rot, scale)
            if path == "/api/tools/track-planar":
                if not has_ffmpeg():
                    return self._send_json({"error": "ffmpeg mangler på din Mac"}, 400)
                vp = self._resolve_safe_workspace_path(body.get("videoPath", ""))
                res = track_video_planar(
                    vp,
                    (float(body["x1Norm"]), float(body["y1Norm"])),
                    (float(body["x2Norm"]), float(body["y2Norm"])),
                    target_w=int(body.get("targetW", 1080)),
                    target_h=int(body.get("targetH", 1920)),
                    fps=int(body.get("fps", 15)),
                )
                return self._send_json(res)

            # POST /api/tools/ink-path — Append animated trim-path ink stroke layer to scene
            if path == "/api/tools/ink-path":
                sid = slugify(body["sceneId"])
                sjson_p, sc = load_scene_for_edit(ROOT, sid, force=bool(body.get("force")))
                sjson = str(sjson_p)
                lid = slugify(body.get("layerId") or f"inkpath_{len(sc.get('layers', [])) + 1}")
                layer = {
                    "id": lid,
                    "name": body.get("name") or lid,
                    "type": "inkPath",
                    "points": body["points"],
                    "curved": bool(body.get("curved", True)),
                    "color": body.get("color", "#B83B2A"),
                    "width": int(body.get("width", 8)),
                    "drawStartMs": float(body.get("drawStartMs", 0)),
                    "drawEndMs": float(body.get("drawEndMs", 1500)),
                    "lineBoil": bool(body.get("lineBoil", True)),
                    "arrowEnd": bool(body.get("arrowEnd", False)),
                    "markers": body.get("markers") or [],
                    "label": body.get("label"),
                    "visible": True,
                    "opacity": float(body.get("opacity", 1.0)),
                    "parallax": float(body.get("parallax", 1.05)),
                }
                sc["layers"] = [l for l in sc.get("layers", []) if l.get("id") != lid]
                sc["layers"].append(layer)
                save_scene(ROOT, sjson, sc, reason="ink_path", force=bool(body.get("force")))
                return self._send_json({"ok": True, "added": lid, "layer": layer})

            # POST /api/tools/freeze-sketch — Freeze video -> watercolor wash -> unfreeze
            if path == "/api/tools/freeze-sketch":
                sid = slugify(body["sceneId"])
                sjson_p, sc = load_scene_for_edit(ROOT, sid, force=bool(body.get("force")))
                sjson = str(sjson_p)
                layer = next((l for l in sc.get("layers", []) if l.get("id") == body["layerId"]), None)
                if not layer:
                    return self._send_json({"error": "Layer not found"}, 404)
                at_ms = float(body.get("atMs", 900.0))
                hold_ms = float(body.get("holdMs", 1100.0))
                layer["freezeFrame"] = {"atMs": at_ms, "holdMs": hold_ms}
                layer["photoStyle"] = {
                    "fromStrength": float(body.get("styleStrength", 0.88)),
                    "toStrength": float(body.get("styleStrength", 0.88)),
                    "startMs": at_ms,
                    "endMs": at_ms + hold_ms,
                    "inkStrength": float(body.get("inkStrength", 0.85)),
                    "warmth": float(body.get("warmth", 0.18)),
                }
                save_scene(ROOT, sjson, sc, reason="freeze_sketch", force=bool(body.get("force")))
                return self._send_json({"ok": True, "layerId": layer["id"], "freezeFrame": layer["freezeFrame"]})

            # POST /api/feedback/resolve — Mark a pinned comment resolved
            if path == "/api/feedback/resolve":
                sid = body.get("sceneId") or ""
                cid = body.get("commentId") or ""
                note = body.get("resolutionNote")
                res = resolve_feedback_pin(Path(ROOT), sid, cid, resolution_note=note)
                return self._send_json(res, 200 if res.get("ok") else 404)

            # POST /api/tools/video-matte — Generate per-frame Apple Vision occlusion matte sequence
            if path == "/api/tools/video-matte":
                src = body.get("videoPath") or ""
                out_dir = body.get("outDir") or ""
                abs_src = self._resolve_safe_workspace_path(src)
                abs_out = self._resolve_safe_workspace_path(out_dir)
                mode = body.get("mode") or body.get("subjectType") or "person"
                res = generate_video_occlusion_matte(
                    ROOT,
                    video_path=abs_src,
                    out_dir=abs_out,
                    fps=int(body.get("fps", 15)),
                    target_w=int(body.get("targetW", 1080)),
                    target_h=int(body.get("targetH", 1920)),
                    max_frames=int(body.get("maxFrames", 180)),
                    mode=mode,
                    feather_px=int(body.get("featherPx", 3)),
                )
                return self._send_json(res, 200 if res.get("ok") else 400)

            # POST /api/tools/music-sections — Musical energy curve & labeled structure (intro/drop/chorus)
            if path == "/api/tools/music-sections":
                audio_p = body.get("audioPath") or ""
                abs_audio = self._resolve_safe_workspace_path(audio_p)
                res = analyze_music_sections(
                    abs_audio,
                    target_bpm=float(body.get("targetBpm") or body.get("bpm") or 112.0),
                    offset_ms=int(body.get("offsetMs") if body.get("offsetMs") is not None else body.get("startOffsetMs", 0)),
                    max_duration_s=float(body.get("maxDurationS", 180.0)),
                )
                return self._send_json(res)

            # POST /api/tools/audio-ducking — Configure automatic music ducking in film.json
            if path == "/api/tools/audio-ducking":
                fid = slugify(body.get("filmId") or "")
                res = configure_film_audio_ducking(
                    Path(ROOT),
                    fid,
                    enabled=bool(body.get("enabled", True)),
                    duck_db=float(body.get("duckDb", -8.0)),
                    attack_ms=int(body.get("attackMs", 120)),
                    release_ms=int(body.get("releaseMs", 350)),
                )
                return self._send_json(res, 200 if res.get("ok") else 404)

            # POST /api/tools/depth-map — Run CoreML Depth Anything V2 on an image
            if path == "/api/tools/depth-map":
                img_p = body.get("imagePath") or ""
                out_p = body.get("outPath") or ""
                abs_in = self._resolve_safe_workspace_path(img_p)
                if not out_p:
                    stem = os.path.splitext(os.path.basename(abs_in))[0]
                    abs_out = os.path.join(ROOT, "library", "depth_maps", f"{stem}_depth.png")
                else:
                    abs_out = self._resolve_safe_workspace_path(out_p)
                return self._send_json(estimate_depth_map(abs_in, abs_out, root=ROOT))

            # POST /api/tools/transcribe — Local Whisper.cpp transcription with word timestamps
            if path == "/api/tools/transcribe":
                aud_p = body.get("audioPath") or ""
                abs_aud = self._resolve_safe_workspace_path(aud_p)
                lang = str(body.get("language") or "auto")
                prompt = body.get("initialPrompt") or body.get("prompt")
                return self._send_json(transcribe_audio_whisper(abs_aud, language=lang, root=ROOT, initial_prompt=prompt))

            # POST /api/tools/voiceover — Local macOS `say` voiceover WAV + optional Whisper cues
            if path == "/api/tools/voiceover":
                txt = body.get("text") or ""
                out_w = body.get("outPath") or os.path.join(ROOT, ".audio_cache", "voiceover.wav")
                abs_w = self._resolve_safe_workspace_path(out_w)
                vo_res = generate_voiceover_wav(
                    txt, abs_w,
                    voice=str(body.get("voice") or "Daniel"),
                    rate_wpm=int(body.get("rateWpm", 175)),
                )
                if body.get("transcribe", True):
                    prompt = body.get("initialPrompt") or body.get("prompt")
                    tr = transcribe_audio_whisper(abs_w, language=str(body.get("language") or "en"), root=ROOT, initial_prompt=prompt)
                    vo_res["cues"] = tr.get("cues", [])
                    vo_res["whisperBackend"] = tr.get("backend")
                return self._send_json(vo_res)

            # POST /api/blueprints/build — Generate multi-scene film & project from a curated blueprint
            if path == "/api/blueprints/build":
                m_paths = None
                if body.get("mediaPaths"):
                    m_paths = [self._resolve_safe_workspace_path(p) for p in body["mediaPaths"]]
                m_dir = self._resolve_safe_workspace_path(body["mediaDir"]) if body.get("mediaDir") else None
                aud_p = self._resolve_safe_workspace_path(body["audioPath"]) if body.get("audioPath") else None
                res = build_film_from_blueprint(
                    ROOT,
                    film_id=body.get("filmId") or body.get("title") or "blueprint_film",
                    title=body.get("title") or "Untitled Blueprint Film",
                    blueprint=body.get("blueprint") or "travel_watercolor",
                    media_paths=m_paths,
                    media_dir=m_dir,
                    aspect=str(body.get("aspect") or "9:16"),
                    audio_path=aud_p,
                    voiceover_text=body.get("voiceoverText"),
                    voice=str(body.get("voice") or "Daniel"),
                    language=str(body.get("language") or "en"),
                    initial_prompt=body.get("initialPrompt") or body.get("prompt"),
                    enable_neural_depth=bool(body.get("enableNeuralDepth", True)),
                    max_clips=int(body.get("maxClips", 12)),
                    fps=validate_fps(body.get("fps"), default=30),
                )
                return self._send_json(res, 201)

            return self._send_json({"error": "Not found"}, 404)
        except SceneLockedError as exc:
            return self._send_json({"error": str(exc)}, 423)
        except (SceneRevisionConflictError, FileExistsError) as exc:
            return self._send_json({"error": str(exc)}, 409)
        except FileNotFoundError as exc:
            return self._send_json({"error": str(exc)}, 404)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)

    def do_PUT(self):
        if not self._validate_mutation_headers("application/json"):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_body_json()

            # PUT /api/characters/<cid> — Update character blueprint or sequences
            m = re.match(r"^/api/characters/([^/]+)$", path)
            if m:
                cid = slugify(m.group(1))
                cjson = safe_join(LIBRARY_DIR, cid, "character.json")
                if not os.path.exists(cjson):
                    return self._send_json({"error": "Character not found"}, 404)
                cur = read_json(cjson)
                for key in ("name", "description", "stylePrompt", "signatureMarks", "palette", "sequences"):
                    if key in body:
                        cur[key] = body[key]
                write_json(cjson, cur)
                return self._send_json({"character": cur, "characters": list_characters()})

            # PUT /api/characters/<cid>/actions/<aid> — Save frames, timings, offsets, comments & review status
            m = re.match(r"^/api/characters/([^/]+)/actions/([^/]+)$", path)
            if m:
                cid, aid = slugify(m.group(1)), slugify(m.group(2))
                ajson = safe_join(LIBRARY_DIR, cid, "actions", aid, "action.json")
                if not os.path.exists(ajson):
                    return self._send_json({"error": "Action not found"}, 404)
                cur = read_json(ajson)
                for key in ("name", "defaultSpeed", "loopMode", "frames", "comments", "lightAngle", "glowEnabled", "rifeExportFactor", "rifeModel", "rifeInkCrispness"):
                    if key in body:
                        cur[key] = body[key]
                write_json(ajson, cur)
                return self._send_json({"ok": True, "action": cur})

            # PUT /api/project — Update unified project.json
            if path == "/api/project":
                write_json(PROJECT_JSON, body)
                return self._send_json({"ok": True, "project": body})

            # PUT /api/scenes/<sid> — Save full Multiplane scene (enforcing Scene Lock!)
            m = re.match(r"^/api/scenes/([^/]+)$", path)
            if m:
                sid = slugify(m.group(1))
                sjson = safe_join(SCENES_DIR, sid, "scene.json")
                if not os.path.exists(sjson):
                    return self._send_json({"error": "Scene not found"}, 404)
                cur = read_json(sjson)
                edit_keys = ("name", "width", "height", "aspect", "durationMs", "fps", "camera", "layers", "comments", "styleMode", "fx", "activeTake", "takes")
                is_content_edit = any(k in body for k in edit_keys)
                if cur.get("locked") is True and is_content_edit and not body.get("force"):
                    return self._send_json({"error": "Scene is locked. Unlock it before editing."}, 423)

                if "activeTake" in body and body["activeTake"] is not None:
                    validate_take_key(body["activeTake"])
                if "takes" in body and isinstance(body["takes"], dict):
                    for tk in body["takes"].keys():
                        validate_take_key(tk)
                for key in (*edit_keys, "locked"):
                    if key in body:
                        cur[key] = validate_fps(body[key]) if key == "fps" else body[key]
                base_rev = body.get("baseRevision")
                save_scene(
                    ROOT,
                    sjson,
                    cur,
                    reason="ui_save",
                    force=bool(body.get("force")),
                    check_lock=is_content_edit,
                    base_revision=int(base_rev) if base_rev is not None else None,
                )
                return self._send_json({"ok": True, "scene": cur})

            # PUT /api/films/<fid> — Save Storyboard film clips, transitions, beats & audio settings
            m = re.match(r"^/api/films/([^/]+)$", path)
            if m:
                fid = slugify(m.group(1))
                fjson = safe_join(FILMS_DIR, fid, "film.json")
                if not os.path.exists(fjson):
                    return self._send_json({"error": "Film not found"}, 404)
                cur = read_json(fjson)
                cur_rev = int(cur.get("revision") or 0)
                base_rev = body.get("baseRevision")
                if base_rev is not None and int(base_rev) != cur_rev:
                    return self._send_json(
                        {"error": f"Film revision conflict: expected {base_rev}, current {cur_rev}"},
                        409,
                    )
                for key in ("name", "width", "height", "aspect", "fps", "bpm", "audio", "beats", "bars", "accents", "clips", "globalEasterEggsVisible"):
                    if key in body:
                        cur[key] = validate_fps(body[key]) if key == "fps" else body[key]
                cur["revision"] = cur_rev + 1
                write_json(fjson, cur)
                return self._send_json({"ok": True, "film": cur})

            return self._send_json({"error": "Not found"}, 404)
        except SceneLockedError as exc:
            return self._send_json({"error": str(exc)}, 423)
        except SceneRevisionConflictError as exc:
            return self._send_json({"error": str(exc)}, 409)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)


def main():
    port = int(os.environ.get("CELSTUDIO_PORT", "8765"))
    host = os.environ.get("CELSTUDIO_HOST", "127.0.0.1")
    httpd = ThreadingHTTPServer((host, port), CelStudioHandler)
    print(f"CelStudio kører lokalt på http://{host}:{port}")
    print(f"Karakterbibliotek: {LIBRARY_DIR}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nLukker CelStudio...")


if __name__ == "__main__":
    main()
