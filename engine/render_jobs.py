"""F3-lite: Single-slot asynchronous render handle for headless CelStudio MCP/CLI.

State layout under `<root>/.runtime/jobs/`:
- `active.lock`   — `{job_id, pid, pgid, started_at_utc}` for the currently running job
- `{job_id}.json` — atomic job record written via `studio_fabric.atomic_write_json`
- `{job_id}.log`  — captured stdout/stderr from the detached worker process group
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from engine.draft_pipeline import _compute_input_fingerprint
from engine.mcp_envelope import StudioToolError, ok_envelope, safe_join_root
from engine.studio_fabric import atomic_write_json, utc_now_iso

_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_TERMINAL_STATES = {"done", "failed", "cancelled", "cached"}
_VALID_TARGETS = {"scene", "film", "draft"}
_VALID_PROFILES = {"draft", "final"}


def _jobs_dir(root: str | Path) -> Path:
    d = safe_join_root(root, ".runtime", "jobs")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _lock_path(root: str | Path) -> Path:
    return _jobs_dir(root) / "active.lock"


def _job_json_path(root: str | Path, job_id: str) -> Path:
    jid = _validate_id(job_id, "job_id")
    return _jobs_dir(root) / f"{jid}.json"


def _validate_id(raw: str, label: str) -> str:
    s = str(raw or "").strip()
    if not s or not _ID_RE.fullmatch(s):
        raise StudioToolError("INVALID_ARGUMENTS", f"Invalid {label}: '{raw}'")
    return s


def _pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Reap if it's our own direct child that already exited (avoid zombie False positive)
    try:
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return False
    except ChildProcessError:
        pass
    # Detect zombie state across processes on Linux / macOS
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            text = proc_stat.read_text(encoding="ascii", errors="ignore")
            rparen = text.rfind(")")
            if rparen != -1 and text[rparen + 2 : rparen + 3] == "Z":
                return False
        except OSError:
            return False
    elif sys.platform == "darwin":
        try:
            ps = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=1,
            )
            if ps.returncode != 0 or ps.stdout.strip().startswith("Z"):
                return False
        except Exception:
            pass
    return True


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _compute_target_fingerprint(
    root: Path,
    target_type: str,
    target_id: str,
    profile: str,
    params: dict[str, Any],
) -> tuple[str, Path]:
    exports_dir = safe_join_root(root, "exports")
    out_mp4 = exports_dir / f"{target_type}_{target_id}_{profile}.mp4"

    if target_type == "draft":
        state_p = safe_join_root(root, "films", "_drafts", target_id, "draft_state.json")
        st = _read_json(state_p) or {}
        if st.get("input_fingerprint"):
            return str(st["input_fingerprint"]), out_mp4
        fp = _compute_input_fingerprint(
            media_dir=params.get("media_dir"),
            media_paths=params.get("media_paths") or st.get("selected_media") or [],
            audio_path=params.get("audio_path"),
            aspect=str(params.get("aspect") or "9:16"),
            fps=int(params.get("fps") or 24),
            max_clips=int(params.get("max_clips") or 8),
        )
        return fp, out_mp4

    if target_type == "scene":
        src_p = safe_join_root(root, "scenes", target_id, "scene.json")
    else:
        src_p = safe_join_root(root, "films", target_id, "film.json")

    src_bytes = src_p.read_bytes() if src_p.is_file() else b""
    extra = json.dumps(
        {"profile": profile, "params": params},
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    digest = hashlib.sha256(src_bytes + b"\x00" + extra).hexdigest()[:16]
    return digest, out_mp4


def _find_cached_output(root: Path, target_type: str, target_id: str, fingerprint: str, out_mp4: Path) -> Path | None:
    if out_mp4.is_file() and out_mp4.stat().st_size > 0:
        sidecar = out_mp4.with_suffix(out_mp4.suffix + ".fp")
        if sidecar.is_file() and sidecar.read_text(encoding="utf-8").strip() == fingerprint:
            return out_mp4
    if target_type == "draft":
        state_p = safe_join_root(root, "films", "_drafts", target_id, "draft_state.json")
        st = _read_json(state_p) or {}
        if st.get("input_fingerprint") == fingerprint:
            for rec in (st.get("variant_results") or {}).values():
                if not isinstance(rec, dict):
                    continue
                mp = Path(str(rec.get("mp4_path") or ""))
                if mp.is_file() and mp.stat().st_size > 0:
                    return mp
    return None


def _reconcile_stale_lock(root: Path) -> dict[str, Any] | None:
    """Return active lock dict if its PID is alive; otherwise clean up stale lock and mark job failed."""
    lp = _lock_path(root)
    lock = _read_json(lp)
    if lock is None:
        if lp.exists():
            try:
                lp.unlink()
            except OSError:
                pass
        return None

    pid = lock.get("pid")
    if _pid_alive(pid):
        return lock

    # Process is dead — mark job failed if it is still recorded as running
    jid = str(lock.get("job_id") or "")
    if jid and _ID_RE.fullmatch(jid):
        jp = _jobs_dir(root) / f"{jid}.json"
        job = _read_json(jp)
        if job and job.get("status") not in _TERMINAL_STATES:
            job["status"] = "failed"
            job["stage"] = "terminated"
            job["finished_at_utc"] = utc_now_iso()
            job["error"] = {
                "code": "PROCESS_DIED_UNEXPECTEDLY",
                "message": f"Worker PID {pid} exited unexpectedly",
                "retryable": True,
                "details": {"pid": pid, "job_id": jid},
            }
            atomic_write_json(jp, job)
    try:
        lp.unlink()
    except OSError:
        pass
    return None


def _elapsed_sec(job: dict[str, Any]) -> float:
    started = job.get("started_at_utc")
    if not started:
        return 0.0
    try:
        t0 = dt.datetime.fromisoformat(str(started).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    ended = job.get("finished_at_utc")
    if ended:
        try:
            t1 = dt.datetime.fromisoformat(str(ended).replace("Z", "+00:00"))
        except ValueError:
            t1 = dt.datetime.now(dt.timezone.utc)
    else:
        t1 = dt.datetime.now(dt.timezone.utc)
    return round(max(0.0, (t1 - t0).total_seconds()), 3)


def _tail_file(path: Path, tail_lines: int) -> list[str]:
    if tail_lines <= 0 or not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-tail_lines:]


def start_render(
    root: str | Path,
    target_type: str,
    target_id: str,
    profile: str = "draft",
    params: dict[str, Any] | None = None,
    force: bool = False,
    worker_cmd: list[str] | None = None,
) -> dict[str, Any]:
    """Start an asynchronous single-slot render job (or return cached draft hit)."""
    try:
        root_p = Path(root).expanduser().resolve()
        ttype = str(target_type or "").strip().lower()
        if ttype not in _VALID_TARGETS:
            raise StudioToolError("INVALID_ARGUMENTS", f"Invalid target_type '{target_type}'")
        prof = str(profile or "draft").strip().lower()
        if prof not in _VALID_PROFILES:
            raise StudioToolError("INVALID_ARGUMENTS", f"Invalid profile '{profile}'")
        tid = _validate_id(target_id, "target_id")
        opts = dict(params or {})

        # Verify target exists unless custom stub worker_cmd is supplied for tests
        if worker_cmd is None:
            if ttype == "scene":
                p_check = safe_join_root(root_p, "scenes", tid, "scene.json")
                if not p_check.is_file():
                    raise StudioToolError("TARGET_NOT_FOUND", f"Scene '{tid}' not found", details={"target_id": tid})
                sc_data = _read_json(p_check) or {}
                if sc_data.get("locked") is True and not force:
                    raise StudioToolError("SCENE_LOCKED", f"Scene '{tid}' is locked", details={"target_id": tid})
            elif ttype == "film":
                p_check = safe_join_root(root_p, "films", tid, "film.json")
                if not p_check.is_file():
                    raise StudioToolError("TARGET_NOT_FOUND", f"Film '{tid}' not found", details={"target_id": tid})
            elif ttype == "draft":
                p_check = safe_join_root(root_p, "films", "_drafts", tid, "draft_state.json")
                if not p_check.is_file() and not opts.get("media_dir") and not opts.get("media_paths"):
                    raise StudioToolError("TARGET_NOT_FOUND", f"Draft '{tid}' not found", details={"target_id": tid})

        fp, out_mp4 = _compute_target_fingerprint(root_p, ttype, tid, prof, opts)
        now_utc = utc_now_iso()

        if prof == "draft" and not force:
            cached_mp4 = _find_cached_output(root_p, ttype, tid, fp, out_mp4)
            if cached_mp4 is not None:
                return ok_envelope({
                    "job_id": None,
                    "status": "cached",
                    "target_type": ttype,
                    "target_id": tid,
                    "profile": prof,
                    "input_fingerprint": fp,
                    "output_path": str(cached_mp4),
                    "log_path": None,
                    "started_at_utc": now_utc,
                })

        active = _reconcile_stale_lock(root_p)
        if active is not None:
            raise StudioToolError(
                "RENDER_BUSY",
                f"Another render job is already running: {active.get('job_id')}",
                retryable=True,
                details={"job_id": active.get("job_id"), "pid": active.get("pid")},
            )

        jobs_d = _jobs_dir(root_p)
        job_id = f"rj_{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}"
        job_path = jobs_d / f"{job_id}.json"
        log_path = jobs_d / f"{job_id}.log"
        tmp_mp4 = out_mp4.with_suffix(".mp4.tmp")
        out_mp4.parent.mkdir(parents=True, exist_ok=True)

        job_doc: dict[str, Any] = {
            "job_id": job_id,
            "status": "running",
            "stage": "starting",
            "progress_pct": 0.0,
            "target_type": ttype,
            "target_id": tid,
            "profile": prof,
            "params": opts,
            "input_fingerprint": fp,
            "output_path": str(out_mp4),
            "tmp_path": str(tmp_mp4),
            "log_path": str(log_path),
            "started_at_utc": now_utc,
            "finished_at_utc": None,
            "pid": None,
            "pgid": None,
            "error": None,
        }
        atomic_write_json(job_path, job_doc)

        cmd = list(worker_cmd) if worker_cmd is not None else [
            sys.executable,
            "-m",
            "engine.render_jobs",
            "--worker",
            str(job_path),
            "--root",
            str(root_p),
        ]
        try:
            log_fh = open(log_path, "ab", buffering=0)
            proc = subprocess.Popen(
                cmd,
                cwd=str(Path(__file__).resolve().parent.parent),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            log_fh.close()
        except Exception as exc:
            job_doc["status"] = "failed"
            job_doc["finished_at_utc"] = utc_now_iso()
            job_doc["error"] = {
                "code": "PROCESS_SPAWN_FAILED",
                "message": str(exc),
                "retryable": True,
                "details": {},
            }
            atomic_write_json(job_path, job_doc)
            raise StudioToolError("PROCESS_SPAWN_FAILED", f"Failed to start worker: {exc}") from exc

        pgid = proc.pid
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pass

        job_doc["pid"] = proc.pid
        job_doc["pgid"] = pgid
        atomic_write_json(job_path, job_doc)
        atomic_write_json(_lock_path(root_p), {
            "job_id": job_id,
            "pid": proc.pid,
            "pgid": pgid,
            "started_at_utc": now_utc,
        })

        return ok_envelope({
            "job_id": job_id,
            "status": "running",
            "target_type": ttype,
            "target_id": tid,
            "profile": prof,
            "input_fingerprint": fp,
            "output_path": str(out_mp4),
            "log_path": str(log_path),
            "started_at_utc": now_utc,
        })
    except StudioToolError as exc:
        return exc.to_envelope()
    except Exception as exc:
        return StudioToolError("INVALID_ARGUMENTS", str(exc)).to_envelope()


def get_render_status(root: str | Path, job_id: str, tail_lines: int = 20) -> dict[str, Any]:
    """Return status, progress, liveness, and log tail for a render job."""
    try:
        root_p = Path(root).expanduser().resolve()
        jid = _validate_id(job_id, "job_id")
        try:
            tail_n = max(0, min(200, int(tail_lines)))
        except (TypeError, ValueError) as exc:
            raise StudioToolError("INVALID_ARGUMENTS", f"Invalid tail_lines: {tail_lines!r}") from exc

        _reconcile_stale_lock(root_p)
        jp = _job_json_path(root_p, jid)
        job = _read_json(jp)
        if job is None:
            raise StudioToolError("JOB_NOT_FOUND", f"Job '{jid}' not found", details={"job_id": jid})

        pid = job.get("pid")
        alive = _pid_alive(pid)
        if job.get("status") == "running" and not alive:
            job["status"] = "failed"
            job["stage"] = "terminated"
            job["finished_at_utc"] = utc_now_iso()
            job["error"] = {
                "code": "PROCESS_DIED_UNEXPECTEDLY",
                "message": f"Worker PID {pid} is no longer alive",
                "retryable": True,
                "details": {"pid": pid, "job_id": jid},
            }
            atomic_write_json(jp, job)
            lp = _lock_path(root_p)
            lock = _read_json(lp)
            if lock and lock.get("job_id") == jid:
                try:
                    lp.unlink()
                except OSError:
                    pass

        log_path = Path(str(job.get("log_path") or (_jobs_dir(root_p) / f"{jid}.log")))
        return ok_envelope({
            "job_id": jid,
            "status": job.get("status"),
            "stage": job.get("stage"),
            "progress_pct": job.get("progress_pct"),
            "elapsed_sec": _elapsed_sec(job),
            "pid_alive": alive,
            "output_path": job.get("output_path"),
            "log_tail": _tail_file(log_path, tail_n),
            "error": job.get("error"),
        })
    except StudioToolError as exc:
        return exc.to_envelope()
    except Exception as exc:
        return StudioToolError("INVALID_ARGUMENTS", str(exc)).to_envelope()


def cancel_render(root: str | Path, job_id: str, force: bool = False) -> dict[str, Any]:
    """Cancel a running render job's entire process group cleanly and idempotently."""
    try:
        root_p = Path(root).expanduser().resolve()
        jid = _validate_id(job_id, "job_id")
        jp = _job_json_path(root_p, jid)
        job = _read_json(jp)
        if job is None:
            raise StudioToolError("JOB_NOT_FOUND", f"Job '{jid}' not found", details={"job_id": jid})

        if job.get("status") in _TERMINAL_STATES:
            return ok_envelope({
                "job_id": jid,
                "status": job.get("status"),
                "already_terminal": True,
                "pid_alive": _pid_alive(job.get("pid")),
            })

        pid = job.get("pid")
        pgid = job.get("pgid") or pid
        if isinstance(pgid, int) and pgid > 0 and _pid_alive(pid):
            sig = signal.SIGKILL if force else signal.SIGTERM
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass

            deadline = time.monotonic() + (1.0 if force else 5.0)
            while time.monotonic() < deadline and _pid_alive(pid):
                time.sleep(0.05)

            if _pid_alive(pid):
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass
                for _ in range(20):
                    if not _pid_alive(pid):
                        break
                    time.sleep(0.05)

        tmp_path_str = job.get("tmp_path")
        if tmp_path_str:
            tmp_p = Path(str(tmp_path_str))
            if tmp_p.exists():
                try:
                    tmp_p.unlink()
                except OSError:
                    pass

        lp = _lock_path(root_p)
        lock = _read_json(lp)
        if lock and lock.get("job_id") == jid:
            try:
                lp.unlink()
            except OSError:
                pass

        job["status"] = "cancelled"
        job["stage"] = "cancelled"
        job["finished_at_utc"] = utc_now_iso()
        atomic_write_json(jp, job)

        return ok_envelope({
            "job_id": jid,
            "status": "cancelled",
            "already_terminal": False,
            "pid_alive": _pid_alive(pid),
        })
    except StudioToolError as exc:
        return exc.to_envelope()
    except Exception as exc:
        return StudioToolError("INVALID_ARGUMENTS", str(exc)).to_envelope()


def _run_worker(job_path: Path, root: Path) -> int:
    job = _read_json(job_path)
    if not job:
        return 1
    jid = job["job_id"]
    ttype = job["target_type"]
    tid = job["target_id"]
    profile = job["profile"]
    opts = dict(job.get("params") or {})
    out_mp4 = Path(job["output_path"])
    tmp_mp4 = Path(job.get("tmp_path") or out_mp4.with_suffix(".mp4.tmp"))

    def update(**patch: Any) -> None:
        cur = _read_json(job_path) or job
        cur.update(patch)
        atomic_write_json(job_path, cur)

    try:
        from engine.draft_pipeline import run_draft_pipeline
        from engine.preview import render_film_mp4

        update(stage="rendering", progress_pct=10.0)
        if ttype == "draft":
            res = run_draft_pipeline(
                root,
                tid,
                media_dir=opts.get("media_dir"),
                media_paths=opts.get("media_paths"),
                audio_path=opts.get("audio_path"),
                aspect=str(opts.get("aspect") or "9:16"),
                fps=int(opts.get("fps") or 24),
                max_clips=int(opts.get("max_clips") or 8),
                render_profile="master" if profile == "final" else "proxy",
                resume=bool(opts.get("resume", True)),
            )
            if not res.get("ok"):
                raise RuntimeError(f"Draft pipeline failed: {res.get('status')}")
        else:
            if ttype == "scene":
                film = {"id": f"scene_{tid}", "clips": [{"id": "c1", "sceneId": tid, "transition": "cut"}]}
            else:
                film = json.loads((root / "films" / tid / "film.json").read_text(encoding="utf-8"))
            render_film_mp4(
                str(root),
                film,
                str(tmp_mp4),
                render_profile="master" if profile == "final" else "proxy",
            )
            if tmp_mp4.is_file():
                os.replace(tmp_mp4, out_mp4)
                out_mp4.with_suffix(out_mp4.suffix + ".fp").write_text(
                    str(job.get("input_fingerprint") or ""),
                    encoding="utf-8",
                )

        update(status="done", stage="done", progress_pct=100.0, finished_at_utc=utc_now_iso())
        return 0
    except Exception as exc:
        update(
            status="failed",
            stage="failed",
            finished_at_utc=utc_now_iso(),
            error={
                "code": "PROCESS_DIED_UNEXPECTEDLY",
                "message": str(exc),
                "retryable": True,
                "details": {"job_id": jid},
            },
        )
        return 1
    finally:
        lp = _lock_path(root)
        lock = _read_json(lp)
        if lock and lock.get("job_id") == jid:
            try:
                lp.unlink()
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", required=True)
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    return _run_worker(Path(args.worker), Path(args.root))


if __name__ == "__main__":
    raise SystemExit(main())
