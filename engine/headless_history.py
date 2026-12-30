"""F2-lite: Headless non-destructive scene history listing and rollback."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from engine.mcp_envelope import StudioToolError, ok_envelope, safe_join_root
from engine.scene_history import SceneHistoryStore
from engine.scene_store import (
    SceneLockedError,
    SceneRevisionConflictError,
    load_scene,
    save_scene,
    scene_file_lock,
    sync_active_take,
)

_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _validate_scene_id(scene_id: str) -> str:
    sid = str(scene_id or "").strip()
    if not sid or not _ID_RE.fullmatch(sid):
        raise StudioToolError("INVALID_ARGUMENTS", f"Invalid scene_id: '{scene_id}'")
    return sid


def _flat_diff_keys(before: Any, after: Any, prefix: str = "") -> list[str]:
    """Return sorted flat dot-notation keys that differ between two JSON values."""
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        keys: list[str] = []
        for k in sorted(set(before.keys()) | set(after.keys())):
            if k == "revision":
                continue
            sub = f"{prefix}.{k}" if prefix else str(k)
            if k not in before or k not in after:
                keys.append(sub)
            else:
                keys.extend(_flat_diff_keys(before[k], after[k], sub))
        return keys
    return [prefix] if prefix else ["root"]


def _entry_id(entry: dict[str, Any]) -> str:
    return str(entry.get("snapshotId") or entry.get("id") or "")


def _load_snapshot_json(store: SceneHistoryStore, scene_id: str, entry: dict[str, Any]) -> dict[str, Any]:
    snap_id = _entry_id(entry)
    sdir = store._scene_dir(scene_id)
    fname = entry.get("file") or f"{snap_id}.json"
    snap_path = safe_join_root(sdir, fname)
    if not snap_path.is_file():
        raise StudioToolError(
            "HISTORY_ENTRY_NOT_FOUND",
            f"History snapshot file missing for '{snap_id}'",
            details={"scene_id": scene_id, "history_id": snap_id},
        )
    try:
        data = json.loads(snap_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise StudioToolError(
            "CORRUPT_HISTORY_SNAPSHOT",
            f"Corrupt history snapshot '{snap_id}': {exc}",
            details={"scene_id": scene_id, "history_id": snap_id},
        ) from exc
    if not isinstance(data, dict):
        raise StudioToolError(
            "CORRUPT_HISTORY_SNAPSHOT",
            f"History snapshot '{snap_id}' is not a JSON object",
            details={"scene_id": scene_id, "history_id": snap_id},
        )
    return data


def list_scene_history(
    root: str | Path,
    scene_id: str,
    limit: int = 20,
    include_diff_keys: bool = True,
) -> dict[str, Any]:
    """Return structured envelope listing scene history entries newest-first."""
    try:
        sid = _validate_scene_id(scene_id)
        try:
            lim = max(1, min(100, int(limit)))
        except (TypeError, ValueError) as exc:
            raise StudioToolError("INVALID_ARGUMENTS", f"Invalid limit: {limit!r}") from exc

        sjson = safe_join_root(root, "scenes", sid, "scene.json")
        if not sjson.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"Scene '{sid}' not found", details={"scene_id": sid})
        _, cur_scene = load_scene(root, sid)

        store = SceneHistoryStore(root)
        raw_entries = list(store._read_index(sid))  # oldest -> newest

        out_entries: list[dict[str, Any]] = []
        selected = raw_entries[-lim:]
        start_idx = len(raw_entries) - len(selected)
        for offset, entry in enumerate(selected):
            abs_idx = start_idx + offset
            hid = _entry_id(entry)
            changed_keys: list[str] = []
            rev = None
            active_take = None
            try:
                cur_snap = _load_snapshot_json(store, sid, entry)
                rev = int(cur_snap.get("revision")) if isinstance(cur_snap.get("revision"), int) else None
                active_take = cur_snap.get("activeTake")
                if include_diff_keys:
                    if abs_idx > 0:
                        prev_snap = _load_snapshot_json(store, sid, raw_entries[abs_idx - 1])
                        changed_keys = _flat_diff_keys(prev_snap, cur_snap)
                    else:
                        changed_keys = sorted(k for k in cur_snap.keys() if k != "revision")
            except StudioToolError:
                changed_keys = []

            out_entries.append({
                "history_id": hid,
                "revision": rev,
                "timestamp_utc": entry.get("timestamp") or entry.get("createdAt") or entry.get("timestamp_utc") or "",
                "source": entry.get("reason") or "edit",
                "active_take": active_take,
                "changed_keys": changed_keys,
            })

        out_entries.reverse()  # newest first
        return ok_envelope({
            "scene_id": sid,
            "current_revision": int(cur_scene.get("revision") or 0),
            "locked": bool(cur_scene.get("locked", False)),
            "active_take": cur_scene.get("activeTake"),
            "entries": out_entries,
        })
    except StudioToolError as exc:
        return exc.to_envelope()
    except Exception as exc:
        return StudioToolError("INVALID_ARGUMENTS", str(exc)).to_envelope()


def rollback_scene(
    root: str | Path,
    scene_id: str,
    history_id: str,
    expected_revision: int | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Non-destructively roll back a scene to a stored history snapshot."""
    try:
        sid = _validate_scene_id(scene_id)
        hid = str(history_id or "").strip()
        if not hid:
            raise StudioToolError("INVALID_ARGUMENTS", "Missing history_id")

        sjson = safe_join_root(root, "scenes", sid, "scene.json")
        if not sjson.is_file():
            raise StudioToolError("TARGET_NOT_FOUND", f"Scene '{sid}' not found", details={"scene_id": sid})
        with scene_file_lock(sjson):
            p, cur_scene = load_scene(root, sid)

            if cur_scene.get("locked") is True:
                raise StudioToolError(
                    "SCENE_LOCKED",
                    f"Scene '{sid}' is locked; unlock before rollback.",
                    details={"scene_id": sid},
                )

            prev_rev = int(cur_scene.get("revision") or 0)
            if expected_revision is not None:
                try:
                    exp = int(expected_revision)
                except (TypeError, ValueError) as exc:
                    raise StudioToolError("INVALID_ARGUMENTS", f"Invalid expected_revision: {expected_revision!r}") from exc
                if exp != prev_rev:
                    raise StudioToolError(
                        "REVISION_CONFLICT",
                        f"Expected revision {exp}, current is {prev_rev}",
                        details={"scene_id": sid, "expected_revision": exp, "current_revision": prev_rev},
                    )

            store = SceneHistoryStore(root)
            raw_entries = list(store._read_index(sid))
            target_entry = next((e for e in raw_entries if _entry_id(e) == hid), None)
            if target_entry is None:
                raise StudioToolError(
                    "HISTORY_ENTRY_NOT_FOUND",
                    f"History entry '{hid}' not found for scene '{sid}'",
                    details={"scene_id": sid, "history_id": hid},
                )

            target_snap = _load_snapshot_json(store, sid, target_entry)
            restored = copy.deepcopy(target_snap)
            restored["id"] = sid
            restored["locked"] = False
            sync_active_take(restored)

            changed_keys = _flat_diff_keys(cur_scene, restored)
            save_reason = f"mcp:rollback_scene:{reason}" if reason else "mcp:rollback_scene"

            save_scene(
                root,
                p,
                restored,
                reason=save_reason,
                force=False,
                check_lock=True,
                record_history=True,
                sync_take=True,
                base_revision=expected_revision,
            )

        return ok_envelope({
            "scene_id": sid,
            "restored_from_history_id": hid,
            "previous_revision": prev_rev,
            "new_revision": int(restored.get("revision") or (prev_rev + 1)),
            "active_take": restored.get("activeTake"),
            "restored_keys_changed": changed_keys,
        })
    except SceneLockedError as exc:
        return StudioToolError("SCENE_LOCKED", str(exc)).to_envelope()
    except SceneRevisionConflictError as exc:
        return StudioToolError("REVISION_CONFLICT", str(exc)).to_envelope()
    except StudioToolError as exc:
        return exc.to_envelope()
    except Exception as exc:
        return StudioToolError("INVALID_ARGUMENTS", str(exc)).to_envelope()
