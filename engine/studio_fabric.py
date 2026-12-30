"""Shared Studio Fabric contract (studio_fabric/1.0) mirrored across CelStudio and CutStudio.

Pure Python standard-library implementation with zero external dependencies so both
CelStudio (Python 3.14, Pillow/NumPy) and CutStudio (Python 3.13, Pydantic v2) can
share identical schemas, relative asset resolution, BridgeSpan manifests, and
8 GB Apple Silicon resource-hygiene primitives without packaging friction.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

FABRIC_SCHEMA_VERSION = "studio_fabric/1.0"
BRIDGE_SCHEMA_VERSION = "bridge_span/1.0"
OVERLAY_TEMPLATE_SCHEMA_VERSION = "overlay_template/1.0"
MOTION_ANCHOR_SCHEMA_VERSION = "motion_anchor/1.0"
CHARACTER_RIG_SCHEMA_VERSION = "character_rig/1.0"
MOTION_PACK_SCHEMA_VERSION = "motion_pack/2.0"
STYLE_PACK_SCHEMA_VERSION = "style_pack/1.0"

STYLE_PACKS: dict[str, dict[str, Any]] = {
    "wedding_editorial": {
        "schemaVersion": STYLE_PACK_SCHEMA_VERSION,
        "id": "wedding_editorial",
        "name": "Wedding Editorial",
        "description": "Varm, tidløs editorialbryllups-æstetik med creme/guld-palet, blød serif-typografi og diskret filmkorn.",
        "palette": {
            "bg": "#F4EFE6",
            "fg": "#241F1C",
            "accent": "#C9A36B",
            "scrim": "#1F1B18",
        },
        "typography": {
            "fontFamily": "baskerville_bold",
            "titleSize": 54,
            "subtitleSize": 24,
            "letterSpacing": 0.14,
        },
        "grade": {
            "lut": "warm_editorial",
            "filmGrain": 2.4,
            "targetLufs": -16.0,
        },
        "overlayTemplate": "editorial_callout",
        "motionPackPreset": "wedding_handdrawn_frame",
        "layout": "editorial_arch",
        "motionStyle": "slow_fade_rise",
        "opticalTitleDefaults": {
            "style": "cinema_70s",
            "fadeInSec": 0.35,
            "fadeOutSec": 0.35,
            "bloom": 0.18,
        },
    },
    "music_kinetic": {
        "schemaVersion": STYLE_PACK_SCHEMA_VERSION,
        "id": "music_kinetic",
        "name": "Music Kinetic",
        "description": "Højenergi beat-synkron stilpakke med dyb kontrast, neon-accent, kinetisk typografi og GLSL-puls.",
        "palette": {
            "bg": "#0F1219",
            "fg": "#FFFFFF",
            "accent": "#FF3366",
            "secondary": "#00D4FF",
            "scrim": "#05070A",
        },
        "typography": {
            "fontFamily": "futura_bold",
            "titleSize": 66,
            "subtitleSize": 26,
            "letterSpacing": 0.08,
        },
        "grade": {
            "lut": "high_contrast_punch",
            "filmGrain": 1.6,
            "targetLufs": -14.0,
        },
        "overlayTemplate": "location_card",
        "motionPackPreset": "music_shader_pulse",
        "layout": "kinetic_diagonal",
        "motionStyle": "punch_scale_snap",
        "opticalTitleDefaults": {
            "style": "default",
            "fadeInSec": 0.12,
            "fadeOutSec": 0.15,
            "bloom": 0.30,
        },
    },
    "youtube_editorial": {
        "schemaVersion": STYLE_PACK_SCHEMA_VERSION,
        "id": "youtube_editorial",
        "name": "YouTube Editorial",
        "description": "Skarp, læsbar 360px-optimeret explainer-stil med høj kontrast, rav-accent og rene kapitelkort.",
        "palette": {
            "bg": "#151922",
            "fg": "#F7F8FA",
            "accent": "#E6B84C",
            "scrim": "#0B0E14",
        },
        "typography": {
            "fontFamily": "helvetica_bold",
            "titleSize": 58,
            "subtitleSize": 26,
            "letterSpacing": 0.04,
        },
        "grade": {
            "lut": "clean_neutral",
            "filmGrain": 0.8,
            "targetLufs": -16.0,
        },
        "overlayTemplate": "chapter_card",
        "motionPackPreset": "editorial_kinetic_ribbon",
        "layout": "chapter_lower_third",
        "motionStyle": "slide_bar_reveal",
        "opticalTitleDefaults": {
            "style": "default",
            "fadeInSec": 0.20,
            "fadeOutSec": 0.22,
            "bloom": 0.08,
        },
    },
}


def list_style_packs() -> list[dict[str, Any]]:
    """Return all canonical style_pack/1.0 definitions."""
    return [json.loads(json.dumps(STYLE_PACKS[k])) for k in sorted(STYLE_PACKS)]


def get_style_pack(pack_id: str) -> dict[str, Any]:
    """Fetch a canonical style pack by ID or raise ValueError."""
    key = str(pack_id or "").strip().lower()
    if key not in STYLE_PACKS:
        raise ValueError(f"Unknown style pack '{pack_id}'. Valid: {', '.join(sorted(STYLE_PACKS))}")
    return json.loads(json.dumps(STYLE_PACKS[key]))


def validate_style_pack(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate minimal contract for a style_pack/1.0 dictionary."""
    if not isinstance(doc, dict):
        raise ValueError("style_pack must be a dict.")
    pid = slugify_id(doc.get("id") or "")
    pal = doc.get("palette") or {}
    typo = doc.get("typography") or {}
    if not isinstance(pal, dict) or not pal.get("bg") or not pal.get("fg"):
        raise ValueError("style_pack.palette must define 'bg' and 'fg'.")
    if not isinstance(typo, dict) or not typo.get("fontFamily"):
        raise ValueError("style_pack.typography must define 'fontFamily'.")
    out = dict(doc)
    out["schemaVersion"] = STYLE_PACK_SCHEMA_VERSION
    out["id"] = pid
    return out
MOTION_PACK_LAYER_TYPES: tuple[str, ...] = (
    "kinetic_type",
    "svg_path",
    "particles",
    "mask",
    "shader_glsl",
    "web_template",
)
CHARACTER_STYLES: tuple[str, ...] = (
    "editorial_ink",
    "cel_pop",
    "watercolor_cutout",
    "comic_halftone",
)
CHARACTER_POSES: tuple[str, ...] = (
    "idle",
    "talk",
    "bounce",
    "point",
    "celebrate",
)
ALLOWED_FPS: tuple[int, ...] = (24, 25, 30)

ASSET_TYPES: tuple[str, ...] = (
    "character",
    "prop",
    "location",
    "style_preset",
    "running_gag",
)

ASSET_DIRS: dict[str, str] = {
    "character": "characters",
    "prop": "props",
    "location": "locations",
    "style_preset": "style_presets",
    "running_gag": "running_gags",
}

_ASSET_ALIASES: dict[str, str] = {
    **{k: k for k in ASSET_TYPES},
    **{v: k for k, v in ASSET_DIRS.items()},
    "style": "style_preset",
    "styles": "style_preset",
    "gag": "running_gag",
    "gags": "running_gag",
}

_PATH_FIELDS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "character": ("identityRefs", "wardrobeRefs", "poseBank", "characterRig"),
    "prop": ("refImages", "cutoutPath"),
    "location": ("refImages",),
    "style_preset": ("paperTexture", "lutPath"),
    "running_gag": ("refImages",),
}

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_GUARD_LOCAL = threading.local()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def slugify_id(raw: str) -> str:
    s = _SLUG_RE.sub("_", str(raw or "").strip().lower()).strip("_")
    if not s:
        raise ValueError("Invalid ID: empty after normalization.")
    return s


def normalize_asset_type(asset_type: str) -> str:
    key = str(asset_type or "").strip().lower()
    norm = _ASSET_ALIASES.get(key)
    if not norm:
        raise ValueError(
            f"Unsupported asset_type '{asset_type}'. Must be one of: {', '.join(ASSET_TYPES)}"
        )
    return norm


def validate_fps(fps: Any, default: int = 25) -> int:
    """Validate project/timeline/bridge frame rate against unified contract (24, 25, 30)."""
    if fps is None:
        return int(default)
    try:
        val = float(fps)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid fps '{fps}': must be 24, 25, or 30.") from exc
    rounded = int(round(val))
    if rounded not in ALLOWED_FPS or abs(val - rounded) > 1e-3:
        raise ValueError(f"Unsupported fps {fps}: allowed values are 24, 25, or 30.")
    return rounded


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def get_library_root(override: str | Path | None = None) -> Path:
    if override is not None and str(override).strip():
        return Path(override).expanduser().resolve()
    env_dir = os.environ.get("STUDIO_LIBRARY_DIR") or os.environ.get("STUDIO_LIBRARY_ROOT")
    if env_dir and env_dir.strip():
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / "StudioLibrary").resolve()


def to_library_relative_path(raw_path: str | Path, library_root: Path) -> str:
    """Convert any path inside library_root into a clean library-relative POSIX path."""
    if not raw_path:
        return ""
    s = str(raw_path).strip()
    if s.startswith("studio://"):
        return s
    lib_abs = Path(library_root).resolve()
    p = Path(s)
    if p.is_absolute():
        p_abs = p.resolve()
        try:
            return p_abs.relative_to(lib_abs).as_posix()
        except ValueError:
            return s
    # Already relative: normalize POSIX separators without leading ./
    cand = (lib_abs / p).resolve()
    try:
        return cand.relative_to(lib_abs).as_posix()
    except ValueError:
        return p.as_posix()


def from_library_relative_path(raw_path: str, library_root: Path) -> str:
    """Resolve a library-relative path to an absolute path at runtime (containment enforced for relative paths)."""
    if not raw_path:
        return ""
    s = str(raw_path).strip()
    if s.startswith("studio://"):
        resolved = resolve_library_uri(s, library_root=library_root)
        return str(resolved) if resolved else s
    p = Path(s)
    if p.is_absolute():
        return str(p)
    lib_abs = Path(library_root).resolve()
    cand = (lib_abs / p).resolve()
    if not cand.is_relative_to(lib_abs):
        raise ValueError(f"Library-relative path escapes library root: {raw_path}")
    return str(cand)


def _walk_and_transform_paths(
    value: Any,
    library_root: Path,
    *,
    to_relative: bool,
    copy_dir: Path | None = None,
) -> Any:
    if isinstance(value, str):
        if to_relative:
            if copy_dir is not None and value and not value.startswith("studio://"):
                src = Path(value)
                if src.is_absolute() and src.exists() and src.is_file():
                    try:
                        src.resolve().relative_to(library_root.resolve())
                    except ValueError:
                        copy_dir.mkdir(parents=True, exist_ok=True)
                        dst = copy_dir / src.name
                        if dst.exists() and sha256_file(dst) != sha256_file(src):
                            stem, suf = src.stem, src.suffix
                            dst = copy_dir / f"{stem}_{sha256_file(src)[:8]}{suf}"
                        if not dst.exists():
                            shutil.copy2(src, dst)
                        value = str(dst)
            return to_library_relative_path(value, library_root)
        return from_library_relative_path(value, library_root)
    if isinstance(value, list):
        return [
            _walk_and_transform_paths(v, library_root, to_relative=to_relative, copy_dir=copy_dir)
            for v in value
        ]
    if isinstance(value, dict):
        return {
            k: _walk_and_transform_paths(v, library_root, to_relative=to_relative, copy_dir=copy_dir)
            for k, v in value.items()
        }
    return value


def _extract_first_media_ref(asset_type: str, doc: dict[str, Any], library_root: Path) -> Path | None:
    candidates: list[str] = []
    if asset_type == "prop":
        if doc.get("cutoutPath"):
            candidates.append(str(doc["cutoutPath"]))
        candidates.extend(str(x) for x in (doc.get("refImages") or []))
    elif asset_type == "character":
        pose = doc.get("poseBank")
        if isinstance(pose, list):
            candidates.extend(str(x) for x in pose)
        elif isinstance(pose, dict):
            candidates.extend(str(v) for v in pose.values())
        candidates.extend(str(x) for x in (doc.get("identityRefs") or []))
        candidates.extend(str(x) for x in (doc.get("wardrobeRefs") or []))
    elif asset_type == "location":
        candidates.extend(str(x) for x in (doc.get("refImages") or []))
    elif asset_type == "style_preset":
        for k in ("lutPath", "paperTexture"):
            if doc.get(k):
                candidates.append(str(doc[k]))
    elif asset_type == "running_gag":
        candidates.extend(str(x) for x in (doc.get("refImages") or []))

    for raw in candidates:
        if not raw:
            continue
        p = Path(from_library_relative_path(raw, library_root))
        if p.exists():
            return p
    return None


def resolve_library_uri(uri: str, library_root: str | Path | None = None) -> Path | None:
    """Resolve `studio://<asset_type>/<id>[/<field>[/<subkey>]]` or `studio://media/<rel>`."""
    if not uri or not str(uri).startswith("studio://"):
        return None
    lib_root = get_library_root(library_root)
    tail = str(uri)[len("studio://") :].strip("/")
    if not tail:
        return None
    parts = [p for p in tail.split("/") if p]
    if parts[0] == "media" and len(parts) >= 2:
        rel = Path(*parts[1:])
        target = (lib_root / "media" / rel).resolve()
        if target.is_relative_to(lib_root.resolve()):
            return target
        return None

    if parts[0] in ("overlay_template", "overlay_templates", "overlay") and len(parts) >= 2:
        tpl_id = slugify_id(parts[1])
        tpl_dir = (lib_root / "overlay_templates" / tpl_id).resolve()
        manifest_p = tpl_dir / "template.json"
        if not tpl_dir.is_relative_to(lib_root.resolve()) or not manifest_p.exists():
            return None
        try:
            doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        except Exception:
            return None
        if len(parts) == 2:
            entry_rel = str(doc.get("entryHtml") or "").strip()
            if not entry_rel:
                return manifest_p
            target = (tpl_dir / entry_rel).resolve()
            if target.is_relative_to(tpl_dir):
                return target
            return None
        sub_rel = Path(*parts[2:])
        target = (tpl_dir / sub_rel).resolve()
        if target.is_relative_to(tpl_dir):
            return target
        return None

    if parts[0] in ("motion_anchor", "motion_anchors", "anchor") and len(parts) >= 2:
        anchor_id = slugify_id(parts[1])
        anchor_dir = (lib_root / "motion_anchors" / anchor_id).resolve()
        manifest_p = anchor_dir / "anchor.json"
        if not anchor_dir.is_relative_to(lib_root.resolve()) or not manifest_p.exists():
            return None
        if len(parts) == 2:
            return manifest_p
        sub_rel = Path(*parts[2:])
        target = (anchor_dir / sub_rel).resolve()
        if target.is_relative_to(anchor_dir):
            return target
        return None

    if parts[0] in ("motion_pack", "motion_packs", "pack") and len(parts) >= 2:
        pack_id = slugify_id(parts[1])
        pack_dir = (lib_root / "motion_packs" / pack_id).resolve()
        manifest_p = pack_dir / "pack.json"
        if not pack_dir.is_relative_to(lib_root.resolve()) or not manifest_p.exists():
            return None
        if len(parts) == 2:
            return manifest_p
        sub_rel = Path(*parts[2:])
        target = (pack_dir / sub_rel).resolve()
        if target.is_relative_to(pack_dir):
            return target
        return None

    asset_type = normalize_asset_type(parts[0])
    if len(parts) < 2:
        return None
    asset_id = slugify_id(parts[1])
    asset_json = lib_root / ASSET_DIRS[asset_type] / f"{asset_id}.json"
    if not asset_json.exists():
        return None
    if len(parts) == 2:
        doc = json.loads(asset_json.read_text(encoding="utf-8"))
        return _extract_first_media_ref(asset_type, doc, lib_root) or asset_json

    doc = json.loads(asset_json.read_text(encoding="utf-8"))
    cur: Any = doc
    for seg in parts[2:]:
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit() and 0 <= int(seg) < len(cur):
            cur = cur[int(seg)]
        else:
            return None
    if isinstance(cur, str):
        return Path(from_library_relative_path(cur, lib_root))
    if isinstance(cur, list) and cur and isinstance(cur[0], str):
        return Path(from_library_relative_path(cur[0], lib_root))
    return None


_CHARACTER_RIG_PATH_KEYS = (
    "poseBank",
    "identityRefs",
    "wardrobeRefs",
    "refImages",
    "cutoutPath",
    "previewSheetPath",
    "primaryMaskPath",
    "matteDir",
    "depthDir",
)


def _transform_field_paths(
    fld: str,
    val: Any,
    library_root: Path,
    *,
    to_relative: bool,
    copy_dir: Path | None = None,
) -> Any:
    if fld == "characterRig" and isinstance(val, dict):
        out = dict(val)
        for rk in _CHARACTER_RIG_PATH_KEYS:
            if rk in out and out[rk] is not None:
                out[rk] = _walk_and_transform_paths(
                    out[rk], library_root, to_relative=to_relative, copy_dir=copy_dir
                )
        return out
    return _walk_and_transform_paths(val, library_root, to_relative=to_relative, copy_dir=copy_dir)


def _normalize_asset_payload(
    asset_type: str,
    payload: dict[str, Any],
    library_root: Path,
    copy_media: bool = False,
) -> dict[str, Any]:
    norm_type = normalize_asset_type(asset_type)
    aid = slugify_id(payload.get("id") or payload.get("name") or "")
    name = str(payload.get("name") or aid).strip()
    now = utc_now_iso()
    copy_dir = (library_root / "media" / ASSET_DIRS[norm_type] / aid) if copy_media else None

    base: dict[str, Any] = {
        "schemaVersion": FABRIC_SCHEMA_VERSION,
        "assetType": norm_type,
        "id": aid,
        "name": name,
        "tags": list(payload.get("tags") or []),
        "notes": str(payload.get("notes") or ""),
        "updatedAt": now,
    }
    if payload.get("createdAt"):
        base["createdAt"] = str(payload["createdAt"])
    else:
        base["createdAt"] = now

    if norm_type == "character":
        char_doc: dict[str, Any] = {
            "identityRefs": list(payload.get("identityRefs") or []),
            "wardrobeRefs": list(payload.get("wardrobeRefs") or []),
            "poseBank": payload.get("poseBank") if payload.get("poseBank") is not None else [],
            "palette": list(payload.get("palette") or []),
            "signatureMarks": list(payload.get("signatureMarks") or []),
            "voice": payload.get("voice"),
        }
        if isinstance(payload.get("characterRig"), dict):
            char_doc["characterRig"] = dict(payload["characterRig"])
        base.update(char_doc)
    elif norm_type == "prop":
        base.update(
            {
                "refImages": list(payload.get("refImages") or []),
                "cutoutPath": payload.get("cutoutPath"),
                "scaleHint": payload.get("scaleHint"),
                "palette": list(payload.get("palette") or []),
            }
        )
    elif norm_type == "location":
        gps = payload.get("gps")
        if isinstance(gps, dict) and "lat" in gps and "lon" in gps:
            gps = {
                "lat": round(float(gps["lat"]), 6),
                "lon": round(float(gps["lon"]), 6),
                "radiusKm": float(gps.get("radiusKm", 10.0)),
            }
        base.update(
            {
                "gps": gps,
                "refImages": list(payload.get("refImages") or []),
                "lightingProfile": payload.get("lightingProfile") or {},
                "timeOfDay": payload.get("timeOfDay"),
            }
        )
    elif norm_type == "style_preset":
        cam_fps = payload.get("cameraFps")
        if cam_fps is not None:
            cam_fps = validate_fps(cam_fps)
        base.update(
            {
                "palette": dict(payload.get("palette") or {}),
                "steppedFps": int(payload.get("steppedFps", 12)) if payload.get("steppedFps") is not None else None,
                "cameraFps": cam_fps,
                "filmGrade": payload.get("filmGrade"),
                "paperTexture": payload.get("paperTexture"),
                "lutPath": payload.get("lutPath"),
                "cutStudioPreset": payload.get("cutStudioPreset"),
            }
        )
    elif norm_type == "running_gag":
        base.update(
            {
                "motif": str(payload.get("motif") or ""),
                "propIds": [slugify_id(x) for x in (payload.get("propIds") or [])],
                "characterIds": [slugify_id(x) for x in (payload.get("characterIds") or [])],
                "visualCue": str(payload.get("visualCue") or ""),
                "audioCue": str(payload.get("audioCue") or ""),
                "refImages": list(payload.get("refImages") or []),
            }
        )

    for fld in _PATH_FIELDS_BY_TYPE.get(norm_type, ()):
        if fld in base and base[fld] is not None:
            base[fld] = _transform_field_paths(
                fld, base[fld], library_root, to_relative=True, copy_dir=copy_dir
            )

    return base


class StudioLibrary:
    """File-first shared asset & continuity library (`~/StudioLibrary` by default)."""

    def __init__(self, library_root: str | Path | None = None):
        self.root = get_library_root(library_root)
        self.manifest_path = self.root / "manifest.json"

    def ensure_layout(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        for d in (*ASSET_DIRS.values(), "bridges", "media", "overlay_templates", ".runtime"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        if not self.manifest_path.exists():
            atomic_write_json(
                self.manifest_path,
                {
                    "schemaVersion": FABRIC_SCHEMA_VERSION,
                    "createdAt": utc_now_iso(),
                    "updatedAt": utc_now_iso(),
                },
            )
        return self.root

    def _asset_path(self, asset_type: str, asset_id: str) -> Path:
        norm = normalize_asset_type(asset_type)
        aid = slugify_id(asset_id)
        return self.root / ASSET_DIRS[norm] / f"{aid}.json"

    def upsert(
        self,
        asset_type: str,
        payload: dict[str, Any],
        copy_media: bool = False,
    ) -> dict[str, Any]:
        self.ensure_layout()
        norm_type = normalize_asset_type(asset_type)
        aid = slugify_id(payload.get("id") or payload.get("name") or "")
        p = self._asset_path(norm_type, aid)
        merged = dict(payload)
        merged["id"] = aid
        if p.exists() and not merged.get("createdAt"):
            try:
                old = json.loads(p.read_text(encoding="utf-8"))
                if old.get("createdAt"):
                    merged["createdAt"] = old["createdAt"]
            except Exception:
                pass
        doc = _normalize_asset_payload(norm_type, merged, self.root, copy_media=copy_media)
        atomic_write_json(p, doc)
        self._touch_manifest()
        return doc

    def _touch_manifest(self) -> None:
        manifest = {"schemaVersion": FABRIC_SCHEMA_VERSION, "updatedAt": utc_now_iso()}
        if self.manifest_path.exists():
            try:
                old = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                if old.get("createdAt"):
                    manifest["createdAt"] = old["createdAt"]
            except Exception:
                pass
        manifest.setdefault("createdAt", manifest["updatedAt"])
        atomic_write_json(self.manifest_path, manifest)

    _RESERVED_LIB_DIRS = {
        "characters",
        "props",
        "locations",
        "style_presets",
        "running_gags",
        "motion_anchors",
        "motion_packs",
        "overlay_templates",
        "bridge_spans",
        "style_packs",
        "assets",
        ".cache",
    }

    def _load_legacy_character(self, char_dir: Path, resolve_paths: bool = False) -> dict[str, Any] | None:
        if not char_dir.is_dir() or char_dir.name in self._RESERVED_LIB_DIRS:
            return None
        meta_path = char_dir / "character.json"
        if not meta_path.is_file():
            return None
        try:
            doc = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(doc, dict):
            return None
        cid = slugify_id(doc.get("id") or char_dir.name)
        doc["id"] = cid
        doc["assetType"] = "character"
        doc["legacyFormat"] = True
        doc["uri"] = f"studio://character/{cid}"
        if not doc.get("poseBank"):
            pose_bank: dict[str, str] = {}
            master_png = char_dir / "master.png"
            if master_png.is_file():
                pose_bank["idle"] = (
                    str(master_png.resolve())
                    if resolve_paths
                    else to_library_relative_path(master_png, self.root)
                )
            actions_dir = char_dir / "actions"
            if actions_dir.is_dir():
                for act_sub in sorted(actions_dir.iterdir()):
                    if not act_sub.is_dir():
                        continue
                    pngs = sorted(act_sub.glob("*.png"))
                    if pngs:
                        pose_key = slugify_id(act_sub.name)
                        pose_bank[pose_key] = (
                            str(pngs[0].resolve())
                            if resolve_paths
                            else to_library_relative_path(pngs[0], self.root)
                        )
            if pose_bank:
                doc["poseBank"] = pose_bank
        return doc

    def get(self, asset_type: str, asset_id: str, resolve_paths: bool = False) -> dict[str, Any]:
        norm = normalize_asset_type(asset_type)
        p = self._asset_path(norm, asset_id)
        if not p.exists():
            if norm == "character":
                legacy = self._load_legacy_character(self.root / slugify_id(asset_id), resolve_paths=resolve_paths)
                if legacy is not None:
                    return legacy
            raise FileNotFoundError(f"Library asset not found: {asset_type}/{asset_id}")
        doc = json.loads(p.read_text(encoding="utf-8"))
        if resolve_paths:
            for fld in _PATH_FIELDS_BY_TYPE.get(norm, ()):
                if fld in doc and doc[fld] is not None:
                    doc[fld] = _transform_field_paths(
                        fld, doc[fld], self.root, to_relative=False
                    )
        return doc

    def list_assets(
        self,
        asset_type: str | None = None,
        query: str | None = None,
        resolve_paths: bool = False,
    ) -> list[dict[str, Any]]:
        types = [normalize_asset_type(asset_type)] if asset_type else list(ASSET_TYPES)
        q = (query or "").strip().lower()
        out: list[dict[str, Any]] = []
        seen_char_ids: set[str] = set()
        for t in types:
            d = self.root / ASSET_DIRS[t]
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.json")):
                try:
                    doc = json.loads(f.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if t == "character" and isinstance(doc, dict) and doc.get("id"):
                    try:
                        seen_char_ids.add(slugify_id(doc["id"]))
                    except ValueError:
                        pass
                if q:
                    blob = json.dumps(doc, ensure_ascii=False).lower()
                    if q not in blob:
                        continue
                if resolve_paths:
                    for fld in _PATH_FIELDS_BY_TYPE.get(t, ()):
                        if fld in doc and doc[fld] is not None:
                            doc[fld] = _transform_field_paths(
                                fld, doc[fld], self.root, to_relative=False
                            )
                out.append(doc)
        if "character" in types and self.root.is_dir():
            for child in sorted(self.root.iterdir()):
                if not child.is_dir() or child.name in self._RESERVED_LIB_DIRS:
                    continue
                legacy = self._load_legacy_character(child, resolve_paths=resolve_paths)
                if legacy is None or legacy["id"] in seen_char_ids:
                    continue
                if q:
                    blob = json.dumps(legacy, ensure_ascii=False).lower()
                    if q not in blob:
                        continue
                seen_char_ids.add(legacy["id"])
                out.append(legacy)
        return out

    def delete(self, asset_type: str, asset_id: str) -> bool:
        p = self._asset_path(asset_type, asset_id)
        if not p.exists():
            return False
        p.unlink()
        self._touch_manifest()
        return True

    def resolve_ref(self, uri: str) -> dict[str, Any]:
        resolved = resolve_library_uri(uri, library_root=self.root)
        return {
            "uri": uri,
            "libraryRoot": str(self.root),
            "resolvedPath": str(resolved) if resolved else None,
            "exists": bool(resolved and resolved.exists()),
        }

    def status(
        self,
        celstudio_root: str | Path | None = None,
        cutstudio_workspace: str | Path | None = None,
    ) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for t in ASSET_TYPES:
            d = self.root / ASSET_DIRS[t]
            counts[t] = len(list(d.glob("*.json"))) if d.is_dir() else 0
        bridges_dir = self.root / "bridges"
        bridge_count = len(list(bridges_dir.glob("*.json"))) if bridges_dir.is_dir() else 0
        ov_dir = self.root / "overlay_templates"
        ov_count = (
            sum(1 for d in ov_dir.iterdir() if d.is_dir() and (d / "template.json").exists())
            if ov_dir.is_dir()
            else 0
        )

        caches: dict[str, Any] = {}
        if celstudio_root:
            cr = Path(celstudio_root)
            vc = cr / ".video_cache"
            ac = cr / ".audio_cache"
            caches["celstudio_video_cache_mb"] = round(dir_size_bytes(vc) / (1024 * 1024), 2)
            caches["celstudio_audio_cache_mb"] = round(dir_size_bytes(ac) / (1024 * 1024), 2)
            caches["celstudio_overlay_cache_mb"] = round(dir_size_bytes(cr / ".overlay_cache") / (1024 * 1024), 2)
            caches["celstudio_scene_history_mb"] = round(dir_size_bytes(cr / ".scene_history") / (1024 * 1024), 2)
        if cutstudio_workspace:
            cw = Path(cutstudio_workspace)
            tc = cw / ".thumb_cache"
            caches["cutstudio_thumb_cache_mb"] = round(dir_size_bytes(tc) / (1024 * 1024), 2)

        return {
            "ok": True,
            "schemaVersion": FABRIC_SCHEMA_VERSION,
            "libraryRoot": str(self.root),
            "exists": self.root.exists(),
            "assetCounts": counts,
            "overlayTemplates": ov_count,
            "bridgeSpansCount": bridge_count,
            "systemMemoryGb": get_system_memory_gb(),
            "recommendedWorkers": recommended_render_workers(),
            "heavyComputeLock": read_lock_status(self.root),
            "caches": caches,
        }


class BridgeSpanStore:
    """Filesystem manifest store for bidirectional CutStudio <-> CelStudio BridgeSpans."""

    def __init__(self, library_root: str | Path | None = None):
        self.library = StudioLibrary(library_root)
        self.root = self.library.root
        self.bridges_dir = self.root / "bridges"

    def span_path(self, span_id: str) -> Path:
        return self.bridges_dir / f"{slugify_id(span_id)}.json"

    def create_span(
        self,
        source: dict[str, Any],
        spec: dict[str, Any],
        span_id: str | None = None,
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.library.ensure_layout()
        fps = validate_fps(spec.get("fps"), default=25)
        sid = slugify_id(
            span_id
            or f"{source.get('projectId', 'proj')}_{source.get('segmentId', 'seg')}_{int(time.time())}"
        )
        now = utc_now_iso()
        manifest: dict[str, Any] = {
            "schemaVersion": BRIDGE_SCHEMA_VERSION,
            "spanId": sid,
            "status": "exported",
            "createdAt": now,
            "updatedAt": now,
            "source": dict(source),
            "spec": {**dict(spec), "fps": fps},
            "target": dict(target or {}),
            "delivery": {},
            "history": [
                {
                    "timestamp": now,
                    "event": "exported",
                    "studio": source.get("studio", "cutstudio"),
                    "fps": fps,
                }
            ],
        }
        atomic_write_json(self.span_path(sid), manifest)
        return manifest

    def load_span(self, span_id: str) -> dict[str, Any]:
        p = self.span_path(span_id)
        if not p.exists():
            raise FileNotFoundError(f"BridgeSpan '{span_id}' not found at {p}")
        return json.loads(p.read_text(encoding="utf-8"))

    def save_span(self, manifest: dict[str, Any]) -> Path:
        self.library.ensure_layout()
        sid = slugify_id(manifest["spanId"])
        manifest["updatedAt"] = utc_now_iso()
        p = self.span_path(sid)
        atomic_write_json(p, manifest)
        return p

    def append_history(
        self,
        manifest: dict[str, Any],
        event: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        hist = manifest.setdefault("history", [])
        entry = {"timestamp": utc_now_iso(), "event": event}
        if details:
            entry.update(details)
        hist.append(entry)
        return manifest

    def list_spans(
        self,
        status: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.bridges_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for f in sorted(self.bridges_dir.glob("*.json")):
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if status and doc.get("status") != status:
                continue
            if project_id and (doc.get("source") or {}).get("projectId") != project_id:
                continue
            out.append(doc)
        return out


class OverlayTemplateStore:
    """Relocation-safe store for deterministic web/SVG overlay templates in ~/StudioLibrary."""

    def __init__(self, library_root: str | Path | None = None):
        self.library = StudioLibrary(library_root)
        self.root = self.library.root
        self.templates_dir = self.root / "overlay_templates"

    def template_dir(self, template_id: str) -> Path:
        return self.templates_dir / slugify_id(template_id)

    def manifest_path(self, template_id: str) -> Path:
        return self.template_dir(template_id) / "template.json"

    def upsert(
        self,
        template_id: str,
        name: str,
        entry_html: str | Path,
        description: str = "",
        default_props: dict[str, Any] | None = None,
        assets: list[str | Path] | None = None,
        copy_files: bool = True,
    ) -> dict[str, Any]:
        self.library.ensure_layout()
        tid = slugify_id(template_id)
        tdir = self.template_dir(tid)
        tdir.mkdir(parents=True, exist_ok=True)
        src_html = Path(entry_html).expanduser().resolve()
        if not src_html.exists():
            raise FileNotFoundError(f"Overlay template HTML not found: {src_html}")

        if copy_files:
            dst_html = tdir / src_html.name
            if dst_html.resolve() != src_html:
                shutil.copy2(src_html, dst_html)
            entry_rel = src_html.name
        else:
            try:
                entry_rel = src_html.relative_to(tdir.resolve()).as_posix()
            except ValueError:
                entry_rel = str(src_html)

        asset_rels: list[str] = []
        for raw_a in assets or []:
            src_a = Path(raw_a).expanduser().resolve()
            if not src_a.exists():
                raise FileNotFoundError(f"Overlay template asset not found: {src_a}")
            if copy_files:
                dst_a = tdir / src_a.name
                if dst_a.resolve() != src_a:
                    shutil.copy2(src_a, dst_a)
                asset_rels.append(src_a.name)
            else:
                try:
                    asset_rels.append(src_a.relative_to(tdir.resolve()).as_posix())
                except ValueError:
                    asset_rels.append(str(src_a))

        now = utc_now_iso()
        mp = self.manifest_path(tid)
        created_at = now
        if mp.exists():
            try:
                old = json.loads(mp.read_text(encoding="utf-8"))
                created_at = str(old.get("createdAt") or now)
            except Exception:
                pass

        doc: dict[str, Any] = {
            "schemaVersion": OVERLAY_TEMPLATE_SCHEMA_VERSION,
            "id": tid,
            "name": str(name or tid),
            "description": str(description or ""),
            "entryHtml": entry_rel,
            "assets": asset_rels,
            "defaultProps": dict(default_props or {}),
            "uri": f"studio://overlay_template/{tid}",
            "createdAt": created_at,
            "updatedAt": now,
        }
        atomic_write_json(mp, doc)
        self.library._touch_manifest()
        return doc

    def get(self, template_id: str, resolve_paths: bool = True) -> dict[str, Any]:
        tid = slugify_id(template_id)
        mp = self.manifest_path(tid)
        if not mp.exists():
            raise FileNotFoundError(f"Overlay template not found: {tid}")
        doc = json.loads(mp.read_text(encoding="utf-8"))
        if resolve_paths:
            tdir = self.template_dir(tid).resolve()
            entry_val = str(doc.get("entryHtml") or "")
            if entry_val and not Path(entry_val).is_absolute():
                doc["resolvedEntryHtml"] = str((tdir / entry_val).resolve())
            else:
                doc["resolvedEntryHtml"] = entry_val
            doc["resolvedAssets"] = [
                str((tdir / a).resolve()) if (a and not Path(a).is_absolute()) else str(a)
                for a in (doc.get("assets") or [])
            ]
        return doc

    def list_templates(self, query: str | None = None, resolve_paths: bool = False) -> list[dict[str, Any]]:
        if not self.templates_dir.is_dir():
            return []
        q = (query or "").strip().lower()
        out: list[dict[str, Any]] = []
        for sub in sorted(self.templates_dir.iterdir()):
            if not sub.is_dir():
                continue
            mp = sub / "template.json"
            if not mp.exists():
                continue
            try:
                doc = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                continue
            if q and q not in json.dumps(doc, ensure_ascii=False).lower():
                continue
            if resolve_paths:
                doc = self.get(doc.get("id", sub.name), resolve_paths=True)
            out.append(doc)
        return out

    def delete(self, template_id: str) -> bool:
        tdir = self.template_dir(template_id)
        if not tdir.exists():
            return False
        shutil.rmtree(tdir)
        self.library._touch_manifest()
        return True


# ---------- Universal MotionAnchor Contract (motion_anchor/1.0) ----------

MOTION_ANCHOR_TRACK_MODES: tuple[str, ...] = ("point", "planar")
MOTION_ANCHOR_OCCLUSION_MODES: tuple[str, ...] = ("none", "person_matte", "depth", "person_and_depth")


def _clamp01(v: Any, default: float = 0.5) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, f))


def validate_motion_anchor(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a motion_anchor/1.0 manifest document (pure stdlib)."""
    if not isinstance(doc, dict):
        raise ValueError("MotionAnchor document must be a JSON object.")

    aid = slugify_id(str(doc.get("id") or "anchor"))
    src_in = dict(doc.get("source") or {})
    video_path = str(src_in.get("videoPath") or "").strip()
    if not video_path:
        raise ValueError("MotionAnchor source.videoPath is required.")
    src_w = max(1, int(src_in.get("width") or 1))
    src_h = max(1, int(src_in.get("height") or 1))
    src_fps = max(1.0, float(src_in.get("fps") or 25.0))
    src_dur = max(0.0, float(src_in.get("durationSec") or 0.0))
    source: dict[str, Any] = {
        "videoPath": video_path,
        "width": src_w,
        "height": src_h,
        "fps": round(src_fps, 4),
        "durationSec": round(src_dur, 4),
    }
    if src_in.get("sha256"):
        source["sha256"] = str(src_in["sha256"])

    tr_in = dict(doc.get("tracking") or {})
    t_mode = str(tr_in.get("mode") or "point").strip().lower()
    if t_mode not in MOTION_ANCHOR_TRACK_MODES:
        raise ValueError(f"Unsupported tracking.mode '{t_mode}' (use {MOTION_ANCHOR_TRACK_MODES}).")
    t_fps = max(1.0, min(60.0, float(tr_in.get("fps") or 12.0)))
    raw_kfs = tr_in.get("keyframes") or []
    kfs: list[dict[str, float]] = []
    for kf in raw_kfs:
        if not isinstance(kf, dict):
            continue
        kfs.append({
            "tSec": round(max(0.0, float(kf.get("tSec", kf.get("t_sec", 0.0)) or 0.0)), 4),
            "x": round(_clamp01(kf.get("x", 0.5), 0.5), 5),
            "y": round(_clamp01(kf.get("y", 0.5), 0.5), 5),
            "scale": round(max(0.1, min(8.0, float(kf.get("scale", 1.0) or 1.0))), 4),
            "rotationDeg": round(max(-360.0, min(360.0, float(kf.get("rotationDeg", kf.get("rot", 0.0)) or 0.0))), 3),
            "confidence": round(_clamp01(kf.get("confidence", 1.0), 1.0), 4),
        })
    kfs.sort(key=lambda p: p["tSec"])
    mean_conf = (
        float(tr_in["meanConfidence"])
        if tr_in.get("meanConfidence") is not None
        else (sum(p["confidence"] for p in kfs) / max(1, len(kfs)) if kfs else 0.0)
    )
    tracking: dict[str, Any] = {
        "mode": t_mode,
        "fps": round(t_fps, 3),
        "meanConfidence": round(_clamp01(mean_conf, 0.0), 4),
        "keyframes": kfs,
    }

    occ_in = dict(doc.get("occlusion") or {})
    o_mode = str(occ_in.get("mode") or "none").strip().lower()
    if o_mode not in MOTION_ANCHOR_OCCLUSION_MODES:
        raise ValueError(f"Unsupported occlusion.mode '{o_mode}' (use {MOTION_ANCHOR_OCCLUSION_MODES}).")
    depth_soft = max(0.002, float(occ_in.get("depthSoftness", 0.08) or 0.08))
    occlusion: dict[str, Any] = {
        "mode": o_mode,
        "matteDir": str(occ_in.get("matteDir") or ""),
        "depthDir": str(occ_in.get("depthDir") or ""),
        "matteBackend": str(occ_in.get("matteBackend") or "none"),
        "depthBackend": str(occ_in.get("depthBackend") or "none"),
        "depthPlane": round(_clamp01(occ_in.get("depthPlane", 0.55), 0.55), 4),
        "depthSoftness": round(depth_soft, 4),
        "featherPx": round(max(0.0, min(64.0, float(occ_in.get("featherPx", 2.0) or 0.0))), 3),
        "invert": bool(occ_in.get("invert", False)),
        "strideFrames": max(1, int(occ_in.get("strideFrames", 2) or 2)),
        "frameMap": {str(k): str(v) for k, v in dict(occ_in.get("frameMap") or {}).items()},
        "depthMap": {str(k): str(v) for k, v in dict(occ_in.get("depthMap") or {}).items()},
    }

    lw_in = dict(doc.get("lightWrap") or {})
    light_wrap: dict[str, Any] = {
        "enabled": bool(lw_in.get("enabled", True)),
        "strength": round(_clamp01(lw_in.get("strength", 0.14), 0.14), 4),
        "sigmaPx": round(max(0.0, min(64.0, float(lw_in.get("sigmaPx", 10.0) or 0.0))), 3),
        "matchLighting": bool(lw_in.get("matchLighting", True)),
        "lightingStrength": round(_clamp01(lw_in.get("lightingStrength", 0.35), 0.35), 4),
    }

    now = utc_now_iso()
    norm: dict[str, Any] = {
        "schemaVersion": MOTION_ANCHOR_SCHEMA_VERSION,
        "id": aid,
        "name": str(doc.get("name") or aid),
        "description": str(doc.get("description") or ""),
        "source": source,
        "tracking": tracking,
        "occlusion": occlusion,
        "lightWrap": light_wrap,
        "uri": f"studio://motion_anchor/{aid}",
        "createdAt": str(doc.get("createdAt") or now),
        "updatedAt": now,
    }
    if doc.get("previewSheetPath"):
        norm["previewSheetPath"] = str(doc["previewSheetPath"])
    return norm


def interpolate_motion_anchor_pose(anchor_doc: dict[str, Any], t_sec: float) -> dict[str, float]:
    """Linearly interpolate normalized MotionAnchor pose at t_sec (safe for 0/1 keyframes)."""
    kfs = list((anchor_doc.get("tracking") or {}).get("keyframes") or [])
    if not kfs:
        return {"tSec": float(max(0.0, t_sec)), "x": 0.5, "y": 0.5, "scale": 1.0, "rotationDeg": 0.0, "confidence": 0.0}
    pts = sorted(kfs, key=lambda p: float(p.get("tSec", 0.0)))
    t = max(0.0, float(t_sec))
    if t <= float(pts[0].get("tSec", 0.0)) or len(pts) == 1:
        p0 = pts[0]
        return {
            "tSec": t,
            "x": float(p0.get("x", 0.5)),
            "y": float(p0.get("y", 0.5)),
            "scale": float(p0.get("scale", 1.0)),
            "rotationDeg": float(p0.get("rotationDeg", 0.0)),
            "confidence": float(p0.get("confidence", 1.0)),
        }
    if t >= float(pts[-1].get("tSec", 0.0)):
        p1 = pts[-1]
        return {
            "tSec": t,
            "x": float(p1.get("x", 0.5)),
            "y": float(p1.get("y", 0.5)),
            "scale": float(p1.get("scale", 1.0)),
            "rotationDeg": float(p1.get("rotationDeg", 0.0)),
            "confidence": float(p1.get("confidence", 1.0)),
        }
    for a, b in zip(pts, pts[1:]):
        ta = float(a.get("tSec", 0.0))
        tb = float(b.get("tSec", 0.0))
        if ta <= t <= tb:
            u = (t - ta) / max(1e-6, tb - ta)
            return {
                "tSec": t,
                "x": float(a.get("x", 0.5)) + (float(b.get("x", 0.5)) - float(a.get("x", 0.5))) * u,
                "y": float(a.get("y", 0.5)) + (float(b.get("y", 0.5)) - float(a.get("y", 0.5))) * u,
                "scale": float(a.get("scale", 1.0)) + (float(b.get("scale", 1.0)) - float(a.get("scale", 1.0))) * u,
                "rotationDeg": float(a.get("rotationDeg", 0.0)) + (float(b.get("rotationDeg", 0.0)) - float(a.get("rotationDeg", 0.0))) * u,
                "confidence": float(a.get("confidence", 1.0)) + (float(b.get("confidence", 1.0)) - float(a.get("confidence", 1.0))) * u,
            }
    p_last = pts[-1]
    return {
        "tSec": t,
        "x": float(p_last.get("x", 0.5)),
        "y": float(p_last.get("y", 0.5)),
        "scale": float(p_last.get("scale", 1.0)),
        "rotationDeg": float(p_last.get("rotationDeg", 0.0)),
        "confidence": float(p_last.get("confidence", 1.0)),
    }


class MotionAnchorStore:
    """Shared versioned MotionAnchor store under <library_root>/motion_anchors/<id>/anchor.json."""

    def __init__(self, library_root: str | Path | None = None) -> None:
        self.library = StudioLibrary(library_root)
        self.root = self.library.root
        self.anchors_dir = self.root / "motion_anchors"

    def _norm_anchor_id(self, anchor_id: str) -> str:
        raw = str(anchor_id or "").strip()
        if raw.startswith("studio://"):
            parts = [p for p in raw[len("studio://"):].strip("/").split("/") if p]
            raw = parts[1] if (len(parts) >= 2 and parts[0] in ("motion_anchor", "motion_anchors", "anchor")) else parts[-1]
        return slugify_id(raw)

    def anchor_dir(self, anchor_id: str) -> Path:
        return self.anchors_dir / self._norm_anchor_id(anchor_id)

    def manifest_path(self, anchor_id: str) -> Path:
        return self.anchor_dir(anchor_id) / "anchor.json"

    def _to_anchor_rel(self, raw: str, adir: Path) -> str:
        if not raw or raw.startswith("studio://"):
            return raw
        p = Path(raw)
        if p.is_absolute():
            try:
                return p.resolve().relative_to(adir.resolve()).as_posix()
            except ValueError:
                return to_library_relative_path(raw, self.root)
        return raw

    def _from_anchor_rel(self, raw: str, adir: Path) -> str:
        if not raw or raw.startswith("studio://"):
            return from_library_relative_path(raw, self.root)
        p = Path(raw)
        adir_abs = adir.resolve()
        lib_abs = self.root.resolve()
        if p.is_absolute():
            p_abs = p.resolve()
            if p_abs.is_relative_to(adir_abs) or p_abs.is_relative_to(lib_abs):
                return str(p_abs)
            raise ValueError(f"MotionAnchor path escapes anchor/library root: {raw}")
        cand = (adir_abs / p).resolve()
        if not cand.is_relative_to(adir_abs) and not cand.is_relative_to(lib_abs):
            raise ValueError(f"MotionAnchor path escapes anchor/library root: {raw}")
        if cand.exists():
            return str(cand)
        return from_library_relative_path(raw, self.root)

    def save(self, doc: dict[str, Any]) -> dict[str, Any]:
        norm = validate_motion_anchor(doc)
        aid = norm["id"]
        adir = self.anchor_dir(aid)
        adir.mkdir(parents=True, exist_ok=True)
        mp = self.manifest_path(aid)
        if mp.exists():
            try:
                old = json.loads(mp.read_text(encoding="utf-8"))
                if old.get("createdAt"):
                    norm["createdAt"] = str(old["createdAt"])
            except Exception:
                pass
        occ = norm["occlusion"]
        if occ.get("matteDir"):
            occ["matteDir"] = self._to_anchor_rel(occ["matteDir"], adir)
        if occ.get("depthDir"):
            occ["depthDir"] = self._to_anchor_rel(occ["depthDir"], adir)
        if occ.get("frameMap"):
            occ["frameMap"] = {k: self._to_anchor_rel(v, adir) for k, v in occ["frameMap"].items()}
        if occ.get("depthMap"):
            occ["depthMap"] = {k: self._to_anchor_rel(v, adir) for k, v in occ["depthMap"].items()}
        if norm.get("previewSheetPath"):
            norm["previewSheetPath"] = self._to_anchor_rel(norm["previewSheetPath"], adir)
        atomic_write_json(mp, norm)
        self.library._touch_manifest()
        return norm

    def load(self, anchor_id: str, resolve_paths: bool = True) -> dict[str, Any]:
        aid = self._norm_anchor_id(anchor_id)
        mp = self.manifest_path(aid)
        if not mp.exists():
            raise FileNotFoundError(f"MotionAnchor not found: {aid}")
        doc = json.loads(mp.read_text(encoding="utf-8"))
        if resolve_paths:
            adir = self.anchor_dir(aid).resolve()
            doc["anchorDir"] = str(adir)
            occ = dict(doc.get("occlusion") or {})
            if occ.get("matteDir"):
                occ["resolvedMatteDir"] = self._from_anchor_rel(occ["matteDir"], adir)
            if occ.get("depthDir"):
                occ["resolvedDepthDir"] = self._from_anchor_rel(occ["depthDir"], adir)
            if occ.get("frameMap"):
                occ["resolvedFrameMap"] = {k: self._from_anchor_rel(v, adir) for k, v in occ["frameMap"].items()}
            if occ.get("depthMap"):
                occ["resolvedDepthMap"] = {k: self._from_anchor_rel(v, adir) for k, v in occ["depthMap"].items()}
            doc["occlusion"] = occ
            if doc.get("previewSheetPath"):
                doc["resolvedPreviewSheetPath"] = self._from_anchor_rel(doc["previewSheetPath"], adir)
        return doc

    def list_anchors(self, query: str | None = None, resolve_paths: bool = False) -> list[dict[str, Any]]:
        if not self.anchors_dir.is_dir():
            return []
        q = (query or "").strip().lower()
        out: list[dict[str, Any]] = []
        for sub in sorted(self.anchors_dir.iterdir()):
            if not sub.is_dir():
                continue
            mp = sub / "anchor.json"
            if not mp.exists():
                continue
            try:
                doc = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                continue
            if q and q not in json.dumps(doc, ensure_ascii=False).lower():
                continue
            if resolve_paths:
                doc = self.load(doc.get("id", sub.name), resolve_paths=True)
            out.append(doc)
        return out

    def delete(self, anchor_id: str) -> bool:
        adir = self.anchor_dir(anchor_id)
        if not adir.exists():
            return False
        shutil.rmtree(adir)
        self.library._touch_manifest()
        return True


def validate_character_rig(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a character_rig/1.0 descriptor stored on a StudioLibrary character."""
    if not isinstance(doc, dict):
        raise ValueError("character_rig must be a dict.")
    cid = slugify_id(doc.get("id") or doc.get("name") or "")
    style = str(doc.get("style") or "editorial_ink").strip().lower()
    if style not in CHARACTER_STYLES:
        raise ValueError(
            f"Unsupported character style '{style}'. Allowed: {', '.join(CHARACTER_STYLES)}"
        )
    id_refs = [str(p) for p in (doc.get("identityRefs") or []) if str(p).strip()]
    if not (1 <= len(id_refs) <= 3):
        raise ValueError(f"character_rig requires 1 to 3 identityRefs, got {len(id_refs)}.")
    pose_bank = doc.get("poseBank")
    if isinstance(pose_bank, dict):
        norm_poses: dict[str, str] = {str(k): str(v) for k, v in pose_bank.items() if str(v).strip()}
    elif isinstance(pose_bank, list):
        norm_poses = {f"pose_{i}": str(v) for i, v in enumerate(pose_bank) if str(v).strip()}
    else:
        norm_poses = {}
    if not norm_poses:
        raise ValueError("character_rig requires a non-empty poseBank.")
    landmarks = doc.get("landmarks") if isinstance(doc.get("landmarks"), dict) else {}
    palette = [str(c) for c in (doc.get("palette") or []) if str(c).strip()]
    return {
        "schemaVersion": CHARACTER_RIG_SCHEMA_VERSION,
        "id": cid,
        "name": str(doc.get("name") or cid).strip(),
        "style": style,
        "identityRefs": id_refs,
        "wardrobeRefs": [str(p) for p in (doc.get("wardrobeRefs") or []) if str(p).strip()],
        "poseBank": norm_poses,
        "landmarks": landmarks,
        "palette": palette,
        "groundY": float(doc.get("groundY", 0.92)),
        "segmentationBackend": str(doc.get("segmentationBackend") or "unknown"),
        "updatedAt": str(doc.get("updatedAt") or utc_now_iso()),
    }


def _norm_pack_id(raw_id: str) -> str:
    s = str(raw_id or "").strip()
    for pfx in ("studio://motion_pack/", "studio://motion_packs/", "studio://pack/"):
        if s.startswith(pfx):
            s = s[len(pfx) :]
            break
    return slugify_id(s.split("/", 1)[0])


def validate_motion_pack(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a versioned motion_pack/2.0 multi-layer composition."""
    if not isinstance(doc, dict):
        raise ValueError("motion_pack must be a dict.")
    pid = _norm_pack_id(doc.get("id") or doc.get("name") or "")
    raw_layers = doc.get("layers")
    if not isinstance(raw_layers, list) or not raw_layers:
        raise ValueError("motion_pack requires a non-empty 'layers' list.")
    layers: list[dict[str, Any]] = []
    for i, lay in enumerate(raw_layers):
        if not isinstance(lay, dict):
            raise ValueError(f"motion_pack layer[{i}] must be a dict.")
        ltype = str(lay.get("type") or "").strip().lower()
        if ltype not in MOTION_PACK_LAYER_TYPES:
            raise ValueError(
                f"Unsupported motion_pack layer type '{ltype}'. Allowed: {', '.join(MOTION_PACK_LAYER_TYPES)}"
            )
        lid = slugify_id(lay.get("id") or f"{ltype}_{i + 1}")
        in_ms = max(0.0, float(lay.get("inMs", 0.0) or 0.0))
        out_raw = lay.get("outMs")
        out_ms = float(out_raw) if out_raw is not None else None
        if out_ms is not None and out_ms <= in_ms:
            raise ValueError(f"motion_pack layer '{lid}' outMs must be > inMs.")
        bindings = dict(lay.get("bindings") or {})
        props = dict(lay.get("props") or {})
        if ltype == "kinetic_type" and not str(props.get("text") or "").strip():
            raise ValueError(f"motion_pack kinetic_type layer '{lid}' requires non-empty props.text.")
        layers.append({
            "id": lid,
            "type": ltype,
            "inMs": round(in_ms, 2),
            "outMs": round(out_ms, 2) if out_ms is not None else None,
            "opacity": max(0.0, min(1.0, float(lay.get("opacity", 1.0) if lay.get("opacity") is not None else 1.0))),
            "props": props,
            "bindings": bindings,
        })
    return {
        "schemaVersion": MOTION_PACK_SCHEMA_VERSION,
        "id": pid,
        "uri": f"studio://motion_pack/{pid}",
        "name": str(doc.get("name") or pid).strip(),
        "description": str(doc.get("description") or "").strip(),
        "aspect": str(doc.get("aspect") or "9:16"),
        "defaultDurationMs": max(100.0, float(doc.get("defaultDurationMs", 2500.0) or 2500.0)),
        "layers": layers,
        "tags": [str(t) for t in (doc.get("tags") or [])],
        "updatedAt": str(doc.get("updatedAt") or utc_now_iso()),
    }


class MotionPackStore:
    """File-first StudioLibrary store for versioned motion_pack/2.0 packages."""

    def __init__(self, library_root: str | Path | None = None) -> None:
        self.library = StudioLibrary(library_root)
        self.packs_dir = self.library.root / "motion_packs"

    def pack_dir(self, pack_id: str) -> Path:
        return self.packs_dir / _norm_pack_id(pack_id)

    def save(self, doc: dict[str, Any]) -> dict[str, Any]:
        norm = validate_motion_pack(doc)
        norm["updatedAt"] = utc_now_iso()
        pdir = self.pack_dir(norm["id"])
        pdir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(pdir / "pack.json", norm)
        self.library._touch_manifest()
        return norm

    def load(self, pack_id: str) -> dict[str, Any]:
        pdir = self.pack_dir(pack_id)
        mp = pdir / "pack.json"
        if not mp.is_file():
            raise FileNotFoundError(f"MotionPack '{pack_id}' not found at {mp}")
        return validate_motion_pack(json.loads(mp.read_text(encoding="utf-8")))

    def list_packs(self, query: str | None = None) -> list[dict[str, Any]]:
        if not self.packs_dir.is_dir():
            return []
        q = (query or "").strip().lower()
        out: list[dict[str, Any]] = []
        for sub in sorted(self.packs_dir.iterdir()):
            mp = sub / "pack.json"
            if not sub.is_dir() or not mp.is_file():
                continue
            try:
                doc = validate_motion_pack(json.loads(mp.read_text(encoding="utf-8")))
            except Exception:
                continue
            if q and q not in json.dumps(doc, ensure_ascii=False).lower():
                continue
            out.append(doc)
        return out

    def delete(self, pack_id: str) -> bool:
        pdir = self.pack_dir(pack_id)
        if not pdir.exists():
            return False
        shutil.rmtree(pdir)
        self.library._touch_manifest()
        return True


# ---------- 8 GB Apple Silicon Resource Hygiene ----------

def get_system_memory_gb() -> float:
    """Return physical host memory in GB (macOS sysctl, POSIX sysconf fallback)."""
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=2,
                check=True,
            )
            mem_bytes = int(proc.stdout.strip())
            return round(mem_bytes / (1024 ** 3), 2)
        except Exception:
            pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_sz = os.sysconf("SC_PAGE_SIZE")
        return round((pages * page_sz) / (1024 ** 3), 2)
    except Exception:
        return 8.0


def recommended_render_workers(
    requested: int | None = None,
    studio: str = "celstudio",
) -> int:
    """Clamp default parallel workers cleanly for 8 GB Apple Silicon Macs."""
    mem_gb = get_system_memory_gb()
    if requested is not None:
        w = max(1, min(4, int(requested)))
        return min(w, 2) if (mem_gb <= 8.5 and w > 2 and studio == "auto") else w
    if mem_gb <= 8.5:
        return 2
    cores = os.cpu_count() or 4
    return min(4 if studio == "celstudio" else 2, max(1, cores // 2))


def _lock_path(library_root: str | Path | None = None) -> Path:
    root = get_library_root(library_root)
    rt = root / ".runtime"
    rt.mkdir(parents=True, exist_ok=True)
    return rt / "heavy_compute.lock"


def read_lock_status(library_root: str | Path | None = None) -> dict[str, Any]:
    lp = _lock_path(library_root)
    if not lp.exists():
        return {"locked": False, "lockFile": str(lp)}
    try:
        fh = open(lp, "r+", encoding="utf-8")
    except OSError:
        return {"locked": False, "lockFile": str(lp)}
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            return {"locked": False, "lockFile": str(lp)}
        except BlockingIOError:
            fh.seek(0)
            raw = fh.read().strip()
            meta = json.loads(raw) if raw else {}
            return {"locked": True, "lockFile": str(lp), "holder": meta}
    except Exception:
        return {"locked": False, "lockFile": str(lp)}
    finally:
        fh.close()


@contextmanager
def heavy_compute_guard(
    operation: str,
    studio: str = "celstudio",
    library_root: str | Path | None = None,
    timeout_sec: float = 120.0,
) -> Iterator[dict[str, Any]]:
    """Cross-process advisory flock guard preventing simultaneous heavy local AI models."""
    lp = _lock_path(library_root)
    depths = getattr(_GUARD_LOCAL, "depths", None)
    if depths is None:
        depths = {}
        _GUARD_LOCAL.depths = depths
    lock_key = (os.getpid(), str(lp))
    depth = depths.get(lock_key, 0)
    if depth > 0:
        depths[lock_key] = depth + 1
        try:
            yield {"reentrant": True, "depth": depth + 1, "operation": operation, "studio": studio}
        finally:
            cur = depths.get(lock_key, 1) - 1
            if cur <= 0:
                depths.pop(lock_key, None)
            else:
                depths[lock_key] = cur
        return

    fh = open(lp, "a+", encoding="utf-8")
    deadline = time.monotonic() + max(0.2, float(timeout_sec))
    waited = 0.0
    t0 = time.monotonic()
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out waiting {timeout_sec:.1f}s for shared heavy_compute.lock ({operation})."
                    )
                time.sleep(0.05)

        waited = round(time.monotonic() - t0, 3)
        lease = {
            "pid": os.getpid(),
            "studio": studio,
            "operation": operation,
            "startedAt": utc_now_iso(),
        }
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps(lease))
        fh.flush()
        depths[lock_key] = 1
        yield {**lease, "waitedSec": waited, "reentrant": False, "depth": 1}
    finally:
        if acquired:
            depths.pop(lock_key, None)
            try:
                fh.seek(0)
                fh.truncate()
                fh.flush()
            except OSError:
                pass
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def dir_size_bytes(path: Path | str) -> int:
    p = Path(path)
    if not p.exists():
        return 0
    if p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    total = 0
    for root_d, _, files in os.walk(p):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root_d, fn))
            except OSError:
                pass
    return total


def _entry_lru_mtime_ns(entry: Path) -> int:
    if entry.is_file():
        return entry.stat().st_mtime_ns
    done = entry / ".done"
    if done.exists():
        return done.stat().st_mtime_ns
    return entry.stat().st_mtime_ns


def evict_lru_dir_cache(cache_dir: Path | str, max_bytes: int) -> dict[str, Any]:
    """Evict oldest top-level files or cache subdirectories until cache_dir <= max_bytes."""
    cdir = Path(cache_dir)
    if not cdir.is_dir():
        return {"removed": 0, "remainingBytes": 0}
    items: list[tuple[int, int, Path]] = []
    total = 0
    for entry in cdir.iterdir():
        if entry.name.startswith("."):
            continue
        try:
            sz = dir_size_bytes(entry)
            mt = _entry_lru_mtime_ns(entry)
        except OSError:
            continue
        items.append((mt, sz, entry))
        total += sz

    if total <= max_bytes:
        return {"removed": 0, "remainingBytes": total}

    items.sort(key=lambda x: x[0])
    removed = 0
    for _, sz, entry in items:
        if total <= max_bytes:
            break
        try:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            total -= sz
            removed += 1
        except OSError:
            pass
    return {"removed": removed, "remainingBytes": max(0, total)}
