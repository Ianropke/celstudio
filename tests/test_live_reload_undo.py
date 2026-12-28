"""Regression tests for PR 3: revision-based live-reload and undo/redo FX+styleMode."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import server  # noqa: E402


class TestLiveReloadAndUndo(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_pr3_test_")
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

    def test_scene_put_increments_revision_and_rejects_stale_base_revision(self):
        st, created = self._req("POST", "/api/scenes", {"name": "RevScene"})
        self.assertEqual(st, 201)
        sid = created["scene"]["id"]

        st, r1 = self._req("PUT", f"/api/scenes/{sid}", {"durationMs": 6000})
        self.assertEqual(st, 200)
        rev1 = r1["scene"]["revision"]
        self.assertGreaterEqual(rev1, 1)

        st, r2 = self._req("PUT", f"/api/scenes/{sid}", {"durationMs": 7000, "baseRevision": rev1})
        self.assertEqual(st, 200)
        self.assertEqual(r2["scene"]["revision"], rev1 + 1)

        st, _ = self._req("PUT", f"/api/scenes/{sid}", {"durationMs": 8000, "baseRevision": rev1})
        self.assertEqual(st, 409)

    def test_film_put_increments_revision_and_rejects_stale_base_revision(self):
        st, created = self._req("POST", "/api/films", {"name": "RevFilm"})
        self.assertEqual(st, 201)
        fid = created["film"]["id"]

        st, r1 = self._req("PUT", f"/api/films/{fid}", {"name": "RevFilm 1"})
        self.assertEqual(st, 200)
        rev1 = r1["film"].get("revision")
        self.assertIsNotNone(rev1)

        st, r2 = self._req("PUT", f"/api/films/{fid}", {"name": "RevFilm 2", "baseRevision": rev1})
        self.assertEqual(st, 200)
        self.assertEqual(r2["film"]["revision"], rev1 + 1)

        st, _ = self._req("PUT", f"/api/films/{fid}", {"name": "Stale", "baseRevision": rev1})
        self.assertEqual(st, 409)

    def test_scene_js_resets_save_timer_and_includes_fx_style_in_undo(self):
        js = (REPO_ROOT / "static" / "scene.js").read_text(encoding="utf-8")
        # saveTimer cleared in scheduleSceneSave
        self.assertIn("sceneState.saveTimer = null", js)
        self.assertIn("baseRevision", js)
        # captureSceneSnapshot includes fx and styleMode
        cap = js.split("function captureSceneSnapshot()", 1)[1].split("function pushSceneUndo", 1)[0]
        self.assertIn("fx:", cap)
        self.assertIn("styleMode:", cap)
        # restoreSceneSnapshot restores fx and styleMode
        res = js.split("async function restoreSceneSnapshot", 1)[1].split("window.undoScene", 1)[0]
        self.assertIn("sceneState.scene.fx =", res)
        self.assertIn("sceneState.scene.styleMode =", res)
        # hot reload listens for SSE reconnect and skips own revision
        hr = js.split("function initHotReload()", 1)[1].split("initBlueprintModal", 1)[0]
        self.assertIn("lastSavedRevision", hr)
        self.assertIn("onopen", hr)

    def test_film_js_resets_save_timer_and_sends_base_revision(self):
        js = (REPO_ROOT / "static" / "film.js").read_text(encoding="utf-8")
        self.assertIn("filmState.saveTimer = null", js)
        self.assertIn("baseRevision", js)


if __name__ == "__main__":
    unittest.main()
