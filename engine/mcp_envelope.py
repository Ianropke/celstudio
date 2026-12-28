"""Shared MCP response envelope, error codes, and safe path helpers.

Contract for F1 / F2-lite / F3-lite headless tools:
- Success: {"ok": True, "data": {...}}
- Error:   {"ok": False, "error": {"code": "...", "message": "...", "retryable": bool, "details": {...}}}
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

RETRYABLE_DEFAULT: dict[str, bool] = {
    "PATH_OUTSIDE_ROOT": False,
    "INVALID_ARGUMENTS": False,
    "TARGET_NOT_FOUND": False,
    "INVALID_MEDIA": False,
    "RENDER_BUSY": True,
    "JOB_NOT_FOUND": False,
    "PROCESS_SPAWN_FAILED": True,
    "PROCESS_DIED_UNEXPECTEDLY": True,
    "SCENE_LOCKED": False,
    "REVISION_CONFLICT": True,
    "HISTORY_ENTRY_NOT_FOUND": False,
    "CORRUPT_HISTORY_SNAPSHOT": False,
}


class StudioToolError(RuntimeError):
    """Structured error carrying a contract error code, retryable flag, and details."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = RETRYABLE_DEFAULT.get(code, False) if retryable is None else bool(retryable)
        self.details = dict(details or {})

    def to_envelope(self) -> dict[str, Any]:
        return err_envelope(self.code, self.message, retryable=self.retryable, details=self.details)


def ok_envelope(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def err_envelope(
    code: str,
    message: str,
    *,
    retryable: bool | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    flag = RETRYABLE_DEFAULT.get(code, False) if retryable is None else bool(retryable)
    return {
        "ok": False,
        "error": {
            "code": str(code),
            "message": str(message),
            "retryable": flag,
            "details": dict(details or {}),
        },
    }


def safe_join_root(root: str | Path, *parts: str) -> Path:
    """Resolve path under root using realpath + commonpath; raise PATH_OUTSIDE_ROOT on escape."""
    base_real = os.path.realpath(str(root))
    target_real = os.path.realpath(os.path.join(base_real, *parts))
    try:
        common = os.path.commonpath([base_real, target_real])
    except ValueError as exc:
        raise StudioToolError("PATH_OUTSIDE_ROOT", f"Path escapes studio root: {parts}") from exc
    if common != base_real:
        raise StudioToolError("PATH_OUTSIDE_ROOT", f"Path escapes studio root: {parts}")
    return Path(target_real)
