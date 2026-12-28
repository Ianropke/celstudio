"""Fast-tier regression tests for F2-lite headless history & rollback."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import mcp_server  # noqa: E402
from engine.headless_history import list_scene_history, rollback_scene  # noqa: E402
from engine.scene_history import SceneHistoryStore  # noqa: E402
from engine.scene_store import load_scene, save_scene  # noqa: E402


class TestF2HeadlessHistory(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_f2_test_")
        self.root = Path(self._tmp.name)
        (self.root / "scenes" / "sc_hist").mkdir(parents=True, exist_ok=True)
        self.sc_path = self.root / "scenes" / "sc_hist" / "scene.json"
        self.orig_sc = {
            "id": "sc_hist",
            "name": "Hist Scene",
            "locked": False,
            "durationMs": 4000,
            "camera": {"fov": 50},
            "fx": {"blur": 0},
            "styleMode": "classic",
            "activeTake": "A",
            "takes": {"A": {"camera": {"fov": 50}, "fx": {"blur": 0}, "styleMode": "classic", "durationMs": 4000, "layers": []}},
            "layers": [],
        }
        save_scene(self.root, self.sc_path, dict(self.orig_sc), reason="create", record_history=False)

    def tearDown(self):
        self._tmp.cleanup()

    def _mutate(self, patch: dict, reason: str):
        _, cur = load_scene(self.root, "sc_hist")
        cur.update(patch)
        save_scene(self.root, self.sc_path, cur, reason=reason)
        return cur

    def test_list_and_non_destructive_rollback_with_diff_keys(self):
        self._mutate({"camera": {"fov": 65}, "fx": {"blur": 2}}, reason="edit_1")
        self._mutate({"camera": {"fov": 80}, "fx": {"blur": 5}}, reason="edit_2")

        res = list_scene_history(self.root, "sc_hist", limit=20, include_diff_keys=True)
        self.assertTrue(res["ok"], res)
        data = res["data"]
        self.assertEqual(data["scene_id"], "sc_hist")
        self.assertEqual(data["current_revision"], 3)
        self.assertGreaterEqual(len(data["entries"]), 2)
        # Newest entry should report dot-notation changed keys
        newest = data["entries"][0]
        self.assertIn("camera.fov", newest["changed_keys"])
        self.assertIn("fx.blur", newest["changed_keys"])

        oldest_id = data["entries"][-1]["history_id"]
        rb = rollback_scene(self.root, "sc_hist", oldest_id, expected_revision=3, reason="undo_test")
        self.assertTrue(rb["ok"], rb)
        self.assertEqual(rb["data"]["restored_from_history_id"], oldest_id)
        self.assertEqual(rb["data"]["previous_revision"], 3)
        self.assertEqual(rb["data"]["new_revision"], 4)
        self.assertIn("camera.fov", rb["data"]["restored_keys_changed"])

        # Current scene restored AND activeTake synced
        _, after = load_scene(self.root, "sc_hist")
        self.assertEqual(after["camera"]["fov"], 50)
        self.assertEqual(after["takes"]["A"]["camera"]["fov"], 50)
        # Non-destructive: pre-rollback state was recorded too
        after_hist = list_scene_history(self.root, "sc_hist")
        self.assertGreater(len(after_hist["data"]["entries"]), len(data["entries"]))

    def test_rollback_locked_scene_returns_scene_locked(self):
        self._mutate({"durationMs": 6000}, reason="edit_1")
        hid = list_scene_history(self.root, "sc_hist")["data"]["entries"][0]["history_id"]
        _, cur = load_scene(self.root, "sc_hist")
        cur["locked"] = True
        save_scene(self.root, self.sc_path, cur, reason="lock", force=True)

        rb = rollback_scene(self.root, "sc_hist", hid)
        self.assertFalse(rb["ok"])
        self.assertEqual(rb["error"]["code"], "SCENE_LOCKED")
        self.assertFalse(rb["error"]["retryable"])

    def test_rollback_revision_conflict_and_missing_entry(self):
        self._mutate({"durationMs": 6000}, reason="edit_1")
        hid = list_scene_history(self.root, "sc_hist")["data"]["entries"][0]["history_id"]

        c = rollback_scene(self.root, "sc_hist", hid, expected_revision=999)
        self.assertFalse(c["ok"])
        self.assertEqual(c["error"]["code"], "REVISION_CONFLICT")
        self.assertTrue(c["error"]["retryable"])

        m = rollback_scene(self.root, "sc_hist", "does_not_exist")
        self.assertFalse(m["ok"])
        self.assertEqual(m["error"]["code"], "HISTORY_ENTRY_NOT_FOUND")

    def test_corrupt_history_snapshot_returns_structured_error(self):
        self._mutate({"durationMs": 6000}, reason="edit_1")
        store = SceneHistoryStore(self.root)
        entry = store._read_index("sc_hist")[0]
        snap_id = entry["snapshotId"]
        snap_path = store._scene_dir("sc_hist") / f"{snap_id}.json"
        snap_path.write_text("{corrupt-json", encoding="utf-8")

        rb = rollback_scene(self.root, "sc_hist", snap_id)
        self.assertFalse(rb["ok"])
        self.assertEqual(rb["error"]["code"], "CORRUPT_HISTORY_SNAPSHOT")
        self.assertFalse(rb["error"]["retryable"])

    def test_mcp_dispatch_uses_envelope(self):
        self._mutate({"durationMs": 6500}, reason="edit_1")
        orig_root = mcp_server.ROOT
        mcp_server.ROOT = str(self.root)
        try:
            resp = mcp_server.handle_request({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_scene_history", "arguments": {"scene_id": "sc_hist", "limit": 5}},
            })
            payload = json.loads(resp["result"]["content"][0]["text"])
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["data"]["scene_id"], "sc_hist")
        finally:
            mcp_server.ROOT = orig_root


if __name__ == "__main__":
    unittest.main()
