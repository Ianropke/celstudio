"""Non-destructive Scene Versioning, Rollback & Multimodal Visual Diff for CelStudio.

Features:
- Atomic JSON snapshots in `<root>/.scene_history/<scene_id>/` with SHA-256 deduplication.
- Non-destructive, reversible rollback: records the pre-rollback state as a new snapshot
  before restoring any target snapshot, respecting Scene Lock (HTTP 423) semantics.
- Bounded per-scene retention (`CELSTUDIO_MAX_SCENE_SNAPSHOTS`, default 50) + LRU cache eviction.
- Structural JSON diff + 3-column multimodal visual diff sheet (`BEFORE | AFTER | DIFF x4`)
  with changed-pixel percentage, mean absolute delta, max delta, and changed bounding box.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from engine.studio_fabric import evict_lru_dir_cache, utc_now_iso

DEFAULT_MAX_SNAPSHOTS = 50
DEFAULT_MAX_HISTORY_BYTES = 256 * 1024 * 1024
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _slug(raw: str) -> str:
    s = _SLUG_RE.sub("_", str(raw or "").strip().lower()).strip("_")
    if not s:
        raise ValueError("Invalid scene ID for history store.")
    return s


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha256_data(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: dict[str, Any] | list[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for fp in (
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


class SceneHistoryStore:
    """Atomic, bounded, non-destructive snapshot history for CelStudio scenes."""

    def __init__(self, root: str | Path, max_snapshots_per_scene: int | None = None):
        self.root = Path(root).expanduser().resolve()
        self.history_root = self.root / ".scene_history"
        env_cap = os.environ.get("CELSTUDIO_MAX_SCENE_SNAPSHOTS")
        if max_snapshots_per_scene is not None:
            self.max_snapshots = max(2, int(max_snapshots_per_scene))
        elif env_cap and env_cap.isdigit():
            self.max_snapshots = max(2, int(env_cap))
        else:
            self.max_snapshots = DEFAULT_MAX_SNAPSHOTS

    def _scene_dir(self, scene_id: str) -> Path:
        sid = _slug(scene_id)
        d = (self.history_root / sid).resolve()
        if not str(d).startswith(str(self.history_root.resolve()) + os.sep):
            raise ValueError("Invalid history path.")
        return d

    def _index_path(self, scene_id: str) -> Path:
        return self._scene_dir(scene_id) / "index.json"

    def _read_index(self, scene_id: str) -> list[dict[str, Any]]:
        ip = self._index_path(scene_id)
        if not ip.exists():
            return []
        try:
            data = json.loads(ip.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_index(self, scene_id: str, entries: list[dict[str, Any]]) -> None:
        _atomic_write_json(self._index_path(scene_id), entries)

    def _make_snapshot_id(self, existing_ids: set[str]) -> str:
        base = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        sid = base
        counter = 1
        while sid in existing_ids:
            sid = f"{base}_{counter:02d}"
            counter += 1
        return sid

    def record_snapshot(
        self,
        scene_id: str,
        scene_data: dict[str, Any],
        reason: str = "edit",
        rolled_back_from: str | None = None,
        force_record: bool = False,
    ) -> dict[str, Any]:
        sid = _slug(scene_id)
        sdir = self._scene_dir(sid)
        sdir.mkdir(parents=True, exist_ok=True)
        digest = _sha256_data(scene_data)
        entries = self._read_index(sid)

        if not force_record and entries and entries[-1].get("sha256") == digest:
            return {**entries[-1], "deduplicated": True}

        existing_ids = {str(e.get("snapshotId")) for e in entries}
        snap_id = self._make_snapshot_id(existing_ids)
        snap_path = sdir / f"{snap_id}.json"
        _atomic_write_json(snap_path, scene_data)

        meta: dict[str, Any] = {
            "snapshotId": snap_id,
            "sceneId": sid,
            "timestamp": utc_now_iso(),
            "reason": str(reason or "edit"),
            "sha256": digest,
            "layerCount": len(scene_data.get("layers") or []),
            "durationMs": scene_data.get("durationMs"),
            "locked": bool(scene_data.get("locked", False)),
            "bytes": snap_path.stat().st_size if snap_path.exists() else 0,
        }
        if rolled_back_from:
            meta["rolledBackFrom"] = str(rolled_back_from)

        entries.append(meta)
        while len(entries) > self.max_snapshots:
            dropped = entries.pop(0)
            old_p = sdir / f"{dropped.get('snapshotId')}.json"
            if old_p.exists():
                try:
                    old_p.unlink()
                except Exception:
                    pass
        self._write_index(sid, entries)
        return {**meta, "deduplicated": False}

    def list_history(self, scene_id: str, limit: int = 20) -> list[dict[str, Any]]:
        entries = self._read_index(scene_id)
        lim = max(1, int(limit or 20))
        return list(reversed(entries[-lim:]))

    def load_snapshot(self, scene_id: str, snapshot_id: str) -> dict[str, Any]:
        sdir = self._scene_dir(scene_id)
        entries = self._read_index(scene_id)
        target = str(snapshot_id or "").strip().lower()
        match = next((e for e in entries if str(e.get("snapshotId", "")).lower() == target), None)
        fname = f"{match['snapshotId']}.json" if match else f"{_slug(snapshot_id)}.json"
        sp = (sdir / fname).resolve()
        if not str(sp).startswith(str(sdir.resolve()) + os.sep) or not sp.is_file():
            raise FileNotFoundError(f"Snapshot '{snapshot_id}' not found for scene '{scene_id}'.")
        return json.loads(sp.read_text(encoding="utf-8"))

    def resolve_snapshot_id(
        self,
        scene_id: str,
        snapshot_id: str | None = None,
        current_scene: dict[str, Any] | None = None,
    ) -> str:
        entries = self._read_index(scene_id)
        if not entries:
            raise FileNotFoundError(f"No snapshot history exists for scene '{scene_id}'.")
        if snapshot_id:
            target = str(snapshot_id).strip().lower()
            for e in entries:
                if str(e.get("snapshotId", "")).lower() == target:
                    return str(e["snapshotId"])
            raise FileNotFoundError(f"Snapshot '{snapshot_id}' not found for scene '{scene_id}'.")
        if current_scene is not None:
            cur_hash = _sha256_data(current_scene)
            for e in reversed(entries):
                if e.get("sha256") != cur_hash:
                    return str(e["snapshotId"])
        return str(entries[-1]["snapshotId"])

    def rollback_scene(
        self,
        scene_id: str,
        snapshot_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        sid = _slug(scene_id)
        scene_path = (self.root / "scenes" / sid / "scene.json").resolve()
        scenes_base = (self.root / "scenes").resolve()
        if not str(scene_path).startswith(str(scenes_base) + os.sep):
            raise ValueError("Invalid scene path.")
        if not scene_path.is_file():
            raise FileNotFoundError(f"Scene '{sid}' does not exist.")

        from engine.scene_store import scene_file_lock

        with scene_file_lock(scene_path):
            current = json.loads(scene_path.read_text(encoding="utf-8"))
            if current.get("locked") is True and not force:
                raise PermissionError(
                    f"HTTP 423: Scene '{sid}' is locked. Unlock it before rollback (or pass force=True)."
                )

            target_id = self.resolve_snapshot_id(sid, snapshot_id=snapshot_id, current_scene=current)
            target_scene = self.load_snapshot(sid, target_id)

            # Non-destructive: always preserve current state before restoring target!
            pre_meta = self.record_snapshot(
                sid,
                current,
                reason="pre_rollback",
                rolled_back_from=target_id,
                force_record=True,
            )
            _atomic_write_json(scene_path, target_scene)

        return {
            "ok": True,
            "sceneId": sid,
            "restoredSnapshotId": target_id,
            "preRollbackSnapshotId": pre_meta["snapshotId"],
            "historyCount": len(self._read_index(sid)),
            "layerCount": len(target_scene.get("layers") or []),
            "durationMs": target_scene.get("durationMs"),
        }

    def prune_all(self, max_bytes: int = DEFAULT_MAX_HISTORY_BYTES) -> dict[str, Any]:
        if not self.history_root.is_dir():
            return {"removed": 0, "remainingBytes": 0, "maxBytes": max_bytes}
        res = evict_lru_dir_cache(self.history_root, max_bytes)
        # Re-sync index.json files if LRU removed individual snapshot JSONs
        for sdir in sorted(self.history_root.iterdir()):
            if not sdir.is_dir():
                continue
            ip = sdir / "index.json"
            if not ip.exists():
                continue
            try:
                entries = json.loads(ip.read_text(encoding="utf-8"))
                kept = [e for e in entries if (sdir / f"{e.get('snapshotId')}.json").is_file()]
                if len(kept) != len(entries):
                    _atomic_write_json(ip, kept)
            except Exception:
                continue
        return res


# ---------- Structural & Multimodal Visual Diff ----------

def diff_scenes_structural(
    scene_a: dict[str, Any],
    scene_b: dict[str, Any],
    from_label: str = "BEFORE",
    to_label: str = "AFTER",
) -> dict[str, Any]:
    """Compute structured JSON diff between two CelStudio scene dicts."""
    scene_fields_changed: list[str] = []
    for k in sorted(set(scene_a.keys()) | set(scene_b.keys())):
        if k in ("layers", "camera", "fx"):
            continue
        if scene_a.get(k) != scene_b.get(k):
            scene_fields_changed.append(k)

    map_a = {str(l.get("id")): l for l in (scene_a.get("layers") or [])}
    map_b = {str(l.get("id")): l for l in (scene_b.get("layers") or [])}
    added = [lid for lid in map_b if lid not in map_a]
    removed = [lid for lid in map_a if lid not in map_b]
    modified: list[dict[str, Any]] = []
    for lid in map_b:
        if lid not in map_a:
            continue
        la, lb = map_a[lid], map_b[lid]
        changed_keys = sorted(
            k for k in (set(la.keys()) | set(lb.keys())) if la.get(k) != lb.get(k)
        )
        if changed_keys:
            modified.append({"layerId": lid, "changedFields": changed_keys})

    return {
        "from": str(from_label),
        "to": str(to_label),
        "sceneFieldsChanged": scene_fields_changed,
        "cameraChanged": scene_a.get("camera") != scene_b.get("camera"),
        "fxChanged": scene_a.get("fx") != scene_b.get("fx"),
        "addedLayers": added,
        "removedLayers": removed,
        "modifiedLayers": modified,
        "orderChanged": list(map_a.keys()) != list(map_b.keys()) and not added and not removed,
    }


def compute_frame_diff_metrics(
    img_a: Image.Image,
    img_b: Image.Image,
    threshold: int = 4,
    gain: float = 4.0,
) -> tuple[Image.Image, dict[str, Any]]:
    """Return high-contrast amplified pixel-diff visualization and quantitative change metrics."""
    a_rgb = img_a.convert("RGB")
    b_rgb = img_b.convert("RGB")
    if a_rgb.size != b_rgb.size:
        b_rgb = b_rgb.resize(a_rgb.size, Image.Resampling.BILINEAR)

    arr_a = np.asarray(a_rgb, dtype=np.int16)
    arr_b = np.asarray(b_rgb, dtype=np.int16)
    abs_diff = np.abs(arr_b - arr_a)
    max_ch = abs_diff.max(axis=2)
    changed_mask = max_ch > int(threshold)
    total_px = max(1, int(max_ch.size))
    changed_px = int(np.count_nonzero(changed_mask))
    changed_pct = round((changed_px / float(total_px)) * 100.0, 4)
    mean_abs = round(float(abs_diff.mean()), 4)
    max_delta = int(max_ch.max()) if max_ch.size else 0

    # Dimmed grayscale backdrop of AFTER + vivid magenta/red heat highlight scaled by `gain`.
    gray = (0.299 * arr_b[:, :, 0] + 0.587 * arr_b[:, :, 1] + 0.114 * arr_b[:, :, 2]) * 0.28
    out = np.stack([gray, gray, gray], axis=2)
    if changed_px > 0:
        mag = np.clip(max_ch.astype(np.float32) * float(gain), 60.0, 255.0)
        out[changed_mask, 0] = mag[changed_mask]
        out[changed_mask, 1] = np.clip(mag[changed_mask] * 0.14, 0.0, 64.0)
        out[changed_mask, 2] = np.clip(mag[changed_mask] * 0.65, 40.0, 220.0)

    diff_img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGB")
    bbox: list[int] | None = None
    if changed_px > 0:
        ys, xs = np.nonzero(changed_mask)
        bbox = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
        dr = ImageDraw.Draw(diff_img)
        dr.rectangle((bbox[0], bbox[1], max(bbox[0], bbox[2] - 1), max(bbox[1], bbox[3] - 1)), outline=(0, 235, 255), width=2)

    return diff_img, {
        "changedPixels": changed_px,
        "totalPixels": total_px,
        "changedPct": changed_pct,
        "meanAbsDiff": mean_abs,
        "maxDelta": max_delta,
        "changedBbox": bbox,
    }


def _build_diff_strip_sheet(
    rows: list[tuple[str, Image.Image, Image.Image, Image.Image, dict[str, Any]]],
    from_label: str,
    to_label: str,
) -> Image.Image:
    header_h = 34
    pad = 12
    cell_w, cell_h = rows[0][1].size
    total_w = cell_w * 3 + pad * 4
    total_h = sum(r[1].size[1] + header_h + pad for r in rows) + pad
    sheet = Image.new("RGB", (total_w, total_h), (18, 20, 26))
    dr = ImageDraw.Draw(sheet)
    font = _load_font(15)

    y = pad
    for label, im_a, im_b, im_d, metrics in rows:
        pct = metrics["changedPct"]
        mx = metrics["maxDelta"]
        dr.text((pad, y + 6), f"{label} · {from_label}", fill=(220, 224, 232), font=font)
        dr.text((pad * 2 + cell_w, y + 6), f"{label} · {to_label}", fill=(220, 224, 232), font=font)
        col_d = (255, 110, 180) if pct > 0 else (130, 220, 150)
        dr.text((pad * 3 + cell_w * 2, y + 6), f"DIFF x4 · {pct:.2f}% (max {mx})", fill=col_d, font=font)
        y += header_h
        sheet.paste(im_a, (pad, y))
        sheet.paste(im_b, (pad * 2 + cell_w, y))
        sheet.paste(im_d, (pad * 3 + cell_w * 2, y))
        y += im_a.size[1] + pad
    return sheet


def render_scene_visual_diff(
    root: str,
    scene_a: dict[str, Any],
    scene_b: dict[str, Any],
    from_label: str = "BEFORE",
    to_label: str = "AFTER",
    times_ms: list[float] | None = None,
    width: int = 420,
    show_subtitles: bool = True,
) -> tuple[Image.Image, dict[str, Any]]:
    """Render side-by-side 3-column multimodal visual diff sheet for two scene states."""
    from engine.preview import SceneRenderer

    dur = max(
        float(scene_a.get("durationMs") or 5000.0),
        float(scene_b.get("durationMs") or 5000.0),
    )
    fps = max(1.0, float(scene_b.get("fps") or scene_a.get("fps") or 30.0))
    if times_ms:
        pts = [max(0.0, float(t)) for t in times_ms]
    else:
        raw_pts = [0.0, dur * 0.5, max(0.0, dur - 1000.0 / fps)]
        pts = []
        for p in raw_pts:
            if not any(abs(p - existing) < 1.0 for existing in pts):
                pts.append(round(p, 1))

    rend_a = SceneRenderer(root, scene_a)
    rend_b = SceneRenderer(root, scene_b)
    rows = []
    frame_metrics: list[dict[str, Any]] = []
    for t in pts:
        im_a = rend_a.render(t, out_w=width, gpu_accel=False, show_subtitles=show_subtitles)
        im_b = rend_b.render(t, out_w=width, gpu_accel=False, show_subtitles=show_subtitles)
        im_d, m = compute_frame_diff_metrics(im_a, im_b)
        m["tMs"] = round(t, 1)
        frame_metrics.append(m)
        rows.append((f"t={t/1000.0:.2f}s", im_a, im_b, im_d, m))

    sheet = _build_diff_strip_sheet(rows, from_label, to_label)
    overall = round(sum(m["changedPct"] for m in frame_metrics) / max(1, len(frame_metrics)), 4)
    return sheet, {
        "frames": frame_metrics,
        "overallChangedPct": overall,
        "anyPixelChanged": any(m["changedPixels"] > 0 for m in frame_metrics),
        "width": sheet.size[0],
        "height": sheet.size[1],
    }
