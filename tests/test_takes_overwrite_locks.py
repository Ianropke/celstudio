"""Regression tests for PR 2: takes sync, overwrite 409, and scene lock 423."""

from __future__ import annotations

import http.client
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import server  # noqa: E402
from engine.acting import apply_acting_preset  # noqa: E402
from engine.agent_tools import build_puppet_rig  # noqa: E402
from engine.preview import resolve_scene_take  # noqa: E402
from engine.scene_store import SceneLockedError, save_scene  # noqa: E402
from scripts.audit_takes import audit_takes  # noqa: E402


class TestTakesOverwriteLocks(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_pr2_test_")
        self.root = Path(self._tmp.name)
        for sub in ("library", "scenes", "films", "exports"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        (self.root / "project.json").write_text("{}", encoding="utf-8")

        self._orig_dirs = (
            server.ROOT,
            server.LIBRARY_DIR,
            server.SCENES_DIR,
            server.FILMS_DIR,
            server.EXPORTS_DIR,
            server.PROJECT_JSON,
        )
        server.ROOT = str(self.root)
        server.LIBRARY_DIR = str(self.root / "library")
        server.SCENES_DIR = str(self.root / "scenes")
        server.FILMS_DIR = str(self.root / "films")
        server.EXPORTS_DIR = str(self.root / "exports")
        server.PROJECT_JSON = str(self.root / "project.json")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.CelStudioHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        (
            server.ROOT,
            server.LIBRARY_DIR,
            server.SCENES_DIR,
            server.FILMS_DIR,
            server.EXPORTS_DIR,
            server.PROJECT_JSON,
        ) = self._orig_dirs
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"}
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, json.loads(raw.decode("utf-8")) if raw else {}

    def _make_scene(self, sid: str, *, locked: bool = False, with_takes: bool = True) -> Path:
        sdir = self.root / "scenes" / sid
        sdir.mkdir(parents=True, exist_ok=True)
        sc = {
            "id": sid,
            "name": f"Scene {sid}",
            "width": 1080,
            "height": 1920,
            "durationMs": 5000,
            "fps": 25,
            "locked": locked,
            "camera": {},
            "fx": {},
            "styleMode": "spiderverse",
            "layers": [{"id": "hero", "name": "Hero", "type": "background", "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.0}]}],
        }
        if with_takes:
            sc["activeTake"] = "A"
            sc["takes"] = {
                "A": {
                    "camera": {},
                    "fx": {},
                    "styleMode": "spiderverse",
                    "durationMs": 5000,
                    "layers": [{"id": "hero", "name": "Hero", "type": "background", "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.0}]}],
                }
            }
        p = sdir / "scene.json"
        p.write_text(json.dumps(sc, indent=2), encoding="utf-8")
        return p

    def test_save_scene_syncs_active_take_for_render(self):
        p = self._make_scene("sync_demo", with_takes=True)
        sc = json.loads(p.read_text(encoding="utf-8"))
        sc["durationMs"] = 9000
        sc["layers"].append({"id": "extra", "type": "bubble"})
        save_scene(self.root, p, sc, reason="test")
        reloaded = json.loads(p.read_text(encoding="utf-8"))
        resolved = resolve_scene_take(reloaded)
        self.assertEqual(resolved["durationMs"], 9000)
        self.assertEqual(len(resolved["layers"]), 2)
        self.assertEqual(reloaded["takes"]["A"]["durationMs"], 9000)

    def test_clone_take_syncs_top_level_first(self):
        p = self._make_scene("clone_sync", with_takes=True)
        sc = json.loads(p.read_text(encoding="utf-8"))
        # Simulate stale take A vs newer top-level working copy
        sc["layers"].append({"id": "new_layer", "type": "bubble"})
        sc["durationMs"] = 7777
        p.write_text(json.dumps(sc, indent=2), encoding="utf-8")

        status, data = self._req("POST", "/api/scenes/clone_sync/takes", {"action": "clone", "from": "A", "to": "B"})
        self.assertEqual(status, 200, data)
        saved = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(saved["durationMs"], 7777)
        self.assertEqual(len(saved["layers"]), 2)
        self.assertEqual(saved["takes"]["B"]["durationMs"], 7777)
        self.assertEqual(len(saved["takes"]["B"]["layers"]), 2)

    def test_audit_takes_reports_divergence_without_modifying(self):
        p = self._make_scene("drift_scene", locked=True, with_takes=True)
        sc = json.loads(p.read_text(encoding="utf-8"))
        sc["durationMs"] = 12000
        raw_before = json.dumps(sc, indent=2)
        p.write_text(raw_before, encoding="utf-8")

        findings = audit_takes(self.root)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["sceneId"], "drift_scene")
        self.assertTrue(findings[0]["locked"])
        self.assertIn("durationMs", findings[0]["divergentKeys"])
        self.assertEqual(p.read_text(encoding="utf-8"), raw_before)

    def test_create_endpoints_return_409_on_existing_id(self):
        status, _ = self._req("POST", "/api/scenes", {"name": "DupScene"})
        self.assertEqual(status, 201)
        status, _ = self._req("POST", "/api/scenes", {"name": "DupScene"})
        self.assertEqual(status, 409)

        status, _ = self._req("POST", "/api/films", {"name": "DupFilm"})
        self.assertEqual(status, 201)
        status, _ = self._req("POST", "/api/films", {"name": "DupFilm"})
        self.assertEqual(status, 409)

        status, _ = self._req("POST", "/api/characters", {"name": "DupChar"})
        self.assertEqual(status, 201)
        status, _ = self._req("POST", "/api/characters", {"name": "DupChar"})
        self.assertEqual(status, 409)

    def test_locked_scene_returns_423_across_routes_and_helpers(self):
        self._make_scene("locked_sc", locked=True, with_takes=True)

        # upload-layer
        img = Image.new("RGBA", (8, 8), (255, 0, 0, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        import base64
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        st, _ = self._req("POST", "/api/scenes/locked_sc/upload-layer", {"imageDataUrl": data_url, "removeBg": False})
        self.assertEqual(st, 423)

        # ink-path
        st, _ = self._req("POST", "/api/tools/ink-path", {"sceneId": "locked_sc", "points": [[0, 0], [10, 10]]})
        self.assertEqual(st, 423)

        # freeze-sketch
        st, _ = self._req("POST", "/api/tools/freeze-sketch", {"sceneId": "locked_sc", "layerId": "hero"})
        self.assertEqual(st, 423)

        # puppet-rig
        st, _ = self._req("POST", "/api/tools/puppet-rig", {"sceneId": "locked_sc", "rigId": "r1", "parts": []})
        self.assertEqual(st, 423)

        # acting-preset
        st, _ = self._req("POST", "/api/tools/acting-preset", {"sceneId": "locked_sc", "layerId": "hero", "preset": "walk_across"})
        self.assertEqual(st, 423)

        # Direct helper calls also enforce SceneLockedError
        with self.assertRaises(SceneLockedError):
            build_puppet_rig(str(self.root), "locked_sc", "r1", 500, 500, [])
        with self.assertRaises(SceneLockedError):
            apply_acting_preset(str(self.root), "locked_sc", "hero", "walk_across")


if __name__ == "__main__":
    unittest.main()
