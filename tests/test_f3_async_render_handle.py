"""Fast-tier regression tests for F3-lite async render handle (stub worker, no Blender)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.render_jobs import (  # noqa: E402
    _compute_target_fingerprint,
    _lock_path,
    cancel_render,
    get_render_status,
    start_render,
)
from engine.studio_fabric import atomic_write_json  # noqa: E402


class TestF3AsyncRenderHandle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_f3_test_")
        self.root = Path(self._tmp.name)
        (self.root / "scenes" / "s1").mkdir(parents=True, exist_ok=True)
        (self.root / "scenes" / "s1" / "scene.json").write_text(
            json.dumps({"id": "s1", "name": "S1", "locked": False}),
            encoding="utf-8",
        )
        (self.root / "exports").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_start_busy_and_cancel_kills_process_group(self):
        # Stub worker spawns a child sleep in the same process group and loops
        stub = [
            sys.executable,
            "-c",
            "import subprocess, sys, time; print('stub-started', flush=True); "
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "time.sleep(30)",
        ]
        t0 = time.monotonic()
        r1 = start_render(self.root, "scene", "s1", profile="draft", worker_cmd=stub)
        elapsed = time.monotonic() - t0
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["data"]["status"], "running")
        self.assertLess(elapsed, 0.5)
        job_id = r1["data"]["job_id"]

        # Second concurrent render must return RENDER_BUSY with active job_id
        r2 = start_render(self.root, "scene", "s1", profile="draft", worker_cmd=stub)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "RENDER_BUSY")
        self.assertTrue(r2["error"]["retryable"])
        self.assertEqual(r2["error"]["details"]["job_id"], job_id)

        time.sleep(0.2)
        st = get_render_status(self.root, job_id, tail_lines=10)
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["data"]["status"], "running")
        self.assertTrue(st["data"]["pid_alive"])
        self.assertIn("stub-started", "\n".join(st["data"]["log_tail"]))

        # Cancel terminates the process group and frees active.lock
        c1 = cancel_render(self.root, job_id, force=False)
        self.assertTrue(c1["ok"], c1)
        self.assertEqual(c1["data"]["status"], "cancelled")
        self.assertFalse(c1["data"]["already_terminal"])
        self.assertFalse(c1["data"]["pid_alive"])
        self.assertFalse(_lock_path(self.root).exists())

        # Cancel is idempotent on terminal jobs
        c2 = cancel_render(self.root, job_id)
        self.assertTrue(c2["ok"])
        self.assertTrue(c2["data"]["already_terminal"])

    def test_cached_draft_skips_worker_spawn(self):
        fp, out_mp4 = _compute_target_fingerprint(self.root, "scene", "s1", "draft", {})
        out_mp4.write_bytes(b"fake-mp4-data")
        out_mp4.with_suffix(".mp4.fp").write_text(fp, encoding="utf-8")

        res = start_render(self.root, "scene", "s1", profile="draft", force=False, worker_cmd=["/nonexistent/bin"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["status"], "cached")
        self.assertEqual(res["data"]["output_path"], str(out_mp4))
        self.assertEqual(res["data"]["input_fingerprint"], fp)

    def test_stale_active_lock_is_cleaned_and_marked_failed(self):
        jobs_d = self.root / ".runtime" / "jobs"
        jobs_d.mkdir(parents=True, exist_ok=True)
        stale_jid = "rj_stale_001"
        dead_pid = 999999
        atomic_write_json(jobs_d / f"{stale_jid}.json", {
            "job_id": stale_jid,
            "status": "running",
            "stage": "rendering",
            "progress_pct": 12.0,
            "pid": dead_pid,
            "pgid": dead_pid,
            "started_at_utc": "2026-12-28T00:00:00Z",
            "output_path": str(self.root / "exports" / "stale.mp4"),
            "log_path": str(jobs_d / f"{stale_jid}.log"),
            "error": None,
        })
        atomic_write_json(_lock_path(self.root), {
            "job_id": stale_jid,
            "pid": dead_pid,
            "pgid": dead_pid,
            "started_at_utc": "2026-12-28T00:00:00Z",
        })

        st = get_render_status(self.root, stale_jid)
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["data"]["status"], "failed")
        self.assertEqual(st["data"]["error"]["code"], "PROCESS_DIED_UNEXPECTEDLY")
        self.assertFalse(st["data"]["pid_alive"])
        self.assertFalse(_lock_path(self.root).exists())

    def test_job_not_found(self):
        res = get_render_status(self.root, "rj_missing")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "JOB_NOT_FOUND")
        self.assertFalse(res["error"]["retryable"])
        self.assertFalse(os.path.exists(self.root / "tests"))


if __name__ == "__main__":
    unittest.main()
