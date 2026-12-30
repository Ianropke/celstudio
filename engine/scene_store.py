"""Unified thread-safe load/save layer for CelStudio scene JSON files.

Single source of truth invariant:
- Top-level fields (`camera`, `layers`, `fx`, `styleMode`, `durationMs`) are
  the working copy of the active take.
- Whenever a scene has a `takes` map, saving syncs those top-level fields into
  `takes[activeTake]` so UI, MCP tools, bridge ingest, and preview/render agree.
- Enforces Scene Lock (SceneLockedError / HTTP 423), records non-destructive
  snapshots via SceneHistoryStore, and writes atomically via
  studio_fabric.atomic_write_json.
"""

from __future__ import annotations

import copy
import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from engine.scene_history import SceneHistoryStore
from engine.studio_fabric import atomic_write_json

TAKE_SYNC_KEYS = ("camera", "layers", "fx", "styleMode", "durationMs")

_LOCK_GUARD = threading.Lock()
_SCENE_LOCKS: dict[str, threading.RLock] = {}
_THREAD_FLOCKS = threading.local()


class SceneLockedError(PermissionError):
    """Raised when attempting to mutate a locked scene without force=True."""


class SceneRevisionConflictError(RuntimeError):
    """Raised when baseRevision does not match the current persisted revision."""


def _scene_lock(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _LOCK_GUARD:
        lock = _SCENE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SCENE_LOCKS[key] = lock
        return lock


def _resolve_scene_path(root_or_path: str | Path, scene_id: str | None = None) -> Path:
    if scene_id is not None:
        return scene_json_path(root_or_path, str(scene_id))
    return Path(root_or_path)


@contextlib.contextmanager
def scene_file_lock(root_or_path: str | Path, scene_id: str | None = None) -> Iterator[Path]:
    """Re-entrant cross-process exclusive lock (`RLock` + `fcntl.flock(LOCK_EX)`) around a scene's read-modify-write."""
    p = _resolve_scene_path(root_or_path, scene_id)
    key = str(p.resolve())
    rlock = _scene_lock(p)
    with rlock:
        held: dict[str, tuple[int, int]] = getattr(_THREAD_FLOCKS, "held", None) or {}
        _THREAD_FLOCKS.held = held
        if key in held:
            fd, depth = held[key]
            held[key] = (fd, depth + 1)
            try:
                yield p
            finally:
                held[key] = (fd, depth)
            return

        if fcntl is None:
            yield p
            return

        lock_path = p.parent / ".scene.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            held[key] = (fd, 1)
            yield p
        finally:
            held.pop(key, None)
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def snapshot_take_fields(scene: dict[str, Any]) -> dict[str, Any]:
    """Deep-copy the working-copy fields that belong to a take."""
    return {
        "camera": copy.deepcopy(scene.get("camera", {})),
        "layers": copy.deepcopy(scene.get("layers", [])),
        "fx": copy.deepcopy(scene.get("fx", {})),
        "styleMode": copy.deepcopy(scene.get("styleMode", "spiderverse")),
        "durationMs": copy.deepcopy(scene.get("durationMs", 5000)),
    }


def sync_active_take(scene: dict[str, Any]) -> dict[str, Any]:
    """Sync top-level working-copy fields into takes[activeTake] if takes exist."""
    takes = scene.get("takes")
    if isinstance(takes, dict) and takes:
        ak = scene.get("activeTake") or "A"
        if ak in takes or len(takes) > 0:
            scene["activeTake"] = ak
            takes[ak] = snapshot_take_fields(scene)
    return scene


def apply_take_to_scene(scene: dict[str, Any], take_key: str) -> dict[str, Any]:
    """Copy fields from takes[take_key] onto the scene's top-level working copy."""
    takes = scene.get("takes")
    if not isinstance(takes, dict) or take_key not in takes:
        raise KeyError(f"Take '{take_key}' not found")
    src = takes[take_key]
    if isinstance(src, dict):
        for k in TAKE_SYNC_KEYS:
            if k in src:
                scene[k] = copy.deepcopy(src[k])
    scene["activeTake"] = take_key
    return scene


def scene_json_path(root: str | Path, scene_id: str) -> Path:
    return Path(root) / "scenes" / scene_id / "scene.json"


def load_scene(root: str | Path, scene_id: str) -> tuple[Path, dict[str, Any]]:
    p = scene_json_path(root, scene_id)
    if not p.exists():
        raise FileNotFoundError(f"Scene not found: {scene_id}")
    with scene_file_lock(p):
        data = json.loads(p.read_text(encoding="utf-8"))
    return p, data


def load_scene_for_edit(root: str | Path, scene_id: str, force: bool = False) -> tuple[Path, dict[str, Any]]:
    p, sc = load_scene(root, scene_id)
    if sc.get("locked") is True and not force:
        raise SceneLockedError(
            f"HTTP 423: Scene '{sc.get('id', scene_id)}' is locked. Unlock it before editing (or pass force=True)."
        )
    return p, sc


def save_scene(
    root: str | Path,
    path_or_id: str | Path,
    scene: dict[str, Any],
    *,
    reason: str = "edit",
    force: bool = False,
    check_lock: bool = True,
    record_history: bool = True,
    sync_take: bool = True,
    base_revision: int | None = None,
) -> dict[str, Any] | None:
    """Validate lock/revision, sync active take, snapshot history, and atomically write scene.json."""
    if isinstance(path_or_id, Path) or "/" in str(path_or_id) or str(path_or_id).endswith(".json"):
        p = Path(path_or_id)
    else:
        p = scene_json_path(root, str(path_or_id))

    with scene_file_lock(p):
        prev: dict[str, Any] | None = None
        if p.exists():
            try:
                prev = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                prev = None

        if prev is not None:
            if check_lock and prev.get("locked") is True and not force:
                sid = prev.get("id") or p.parent.name
                raise SceneLockedError(
                    f"HTTP 423: Scene '{sid}' is locked. Unlock it before editing (or pass force=True)."
                )
            cur_rev = int(prev.get("revision") or 0)
            if base_revision is not None and int(base_revision) != cur_rev:
                raise SceneRevisionConflictError(
                    f"Scene revision conflict: expected {base_revision}, current {cur_rev}"
                )
            scene["revision"] = cur_rev + 1
        else:
            scene["revision"] = int(scene.get("revision") or 0) + 1

        if sync_take:
            sync_active_take(scene)

        snap = None
        if record_history and prev is not None:
            try:
                sid = str(scene.get("id") or prev.get("id") or p.parent.name)
                snap = SceneHistoryStore(root).record_snapshot(sid, prev, reason=reason)
            except Exception:
                snap = None

        atomic_write_json(p, scene)
        return snap


def mutate_scene(
    root: str | Path,
    path_or_id: str | Path,
    mutator_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    reason: str = "edit",
    force: bool = False,
    check_lock: bool = True,
    record_history: bool = True,
    sync_take: bool = True,
    base_revision: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Atomically execute read -> modify -> write under cross-process `fcntl.flock`."""
    if isinstance(path_or_id, Path) or "/" in str(path_or_id) or str(path_or_id).endswith(".json"):
        p = Path(path_or_id)
    else:
        p = scene_json_path(root, str(path_or_id))

    with scene_file_lock(p):
        if not p.exists():
            raise FileNotFoundError(f"Scene not found: {path_or_id}")
        scene = json.loads(p.read_text(encoding="utf-8"))
        if check_lock and scene.get("locked") is True and not force:
            sid = scene.get("id") or p.parent.name
            raise SceneLockedError(
                f"HTTP 423: Scene '{sid}' is locked. Unlock it before editing (or pass force=True)."
            )
        cur_rev = int(scene.get("revision") or 0)
        if base_revision is not None and int(base_revision) != cur_rev:
            raise SceneRevisionConflictError(
                f"Scene revision conflict: expected {base_revision}, current {cur_rev}"
            )
        res = mutator_fn(scene)
        updated = res if isinstance(res, dict) else scene
        snap = save_scene(
            root,
            p,
            updated,
            reason=reason,
            force=force,
            check_lock=check_lock,
            record_history=record_history,
            sync_take=sync_take,
            base_revision=base_revision,
        )
        return updated, snap
