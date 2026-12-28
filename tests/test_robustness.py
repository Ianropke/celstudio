"""Regression tests for PR 4: atomic writes, corrupt JSON, Range, draft fingerprint, packaging."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import server  # noqa: E402
from engine import draft_pipeline  # noqa: E402


class TestRobustness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_pr4_test_")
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

    def _get(self, path: str, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        conn.request("GET", path, headers=hdrs)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), body

    def test_concurrent_write_json_uses_unique_tmp_files(self):
        target = self.root / "concurrent.json"
        errors: list[Exception] = []

        def worker(idx: int):
            try:
                for j in range(15):
                    server.write_json(str(target), {"worker": idx, "iter": j})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertIn("worker", data)

    def test_corrupt_json_skipped_in_lists(self):
        (self.root / "scenes" / "bad").mkdir()
        (self.root / "scenes" / "bad" / "scene.json").write_text("{corrupt", encoding="utf-8")
        (self.root / "scenes" / "good").mkdir()
        (self.root / "scenes" / "good" / "scene.json").write_text(json.dumps({"id": "good", "name": "Good"}), encoding="utf-8")

        (self.root / "films" / "badf").mkdir()
        (self.root / "films" / "badf" / "film.json").write_text("{corrupt", encoding="utf-8")

        (self.root / "library" / "badc").mkdir()
        (self.root / "library" / "badc" / "character.json").write_text("{corrupt", encoding="utf-8")

        st, _, raw = self._get("/api/scenes")
        self.assertEqual(st, 200)
        self.assertEqual([s["id"] for s in json.loads(raw)["scenes"]], ["good"])

        st, _, _ = self._get("/api/films")
        self.assertEqual(st, 200)

        st, _, _ = self._get("/api/characters")
        self.assertEqual(st, 200)

    def test_range_header_suffix_416_and_malformed(self):
        adir = self.root / "films" / "f1" / "audio"
        adir.mkdir(parents=True)
        (adir / "clip.mp3").write_bytes(b"0123456789")

        # Suffix range bytes=-4 -> b"6789"
        st, hdrs, body = self._get("/api/films/f1/audio/clip.mp3", {"Range": "bytes=-4"})
        self.assertEqual(st, 206)
        self.assertEqual(body, b"6789")
        self.assertEqual(hdrs.get("Content-Range"), "bytes 6-9/10")

        # Out-of-range -> 416
        st, hdrs, _ = self._get("/api/films/f1/audio/clip.mp3", {"Range": "bytes=50-60"})
        self.assertEqual(st, 416)
        self.assertEqual(hdrs.get("Content-Range"), "bytes */10")

        # Malformed -> ignored, returns 200 with full body
        st, _, body = self._get("/api/films/f1/audio/clip.mp3", {"Range": "bytes=abc-def"})
        self.assertEqual(st, 200)
        self.assertEqual(body, b"0123456789")

    def test_draft_pipeline_fingerprint_and_qa_bound_to_mp4(self):
        media = self.root / "a.png"
        media.write_bytes(b"fake")
        st_path = draft_pipeline._state_path(self.root, "d1")
        st_path.parent.mkdir(parents=True, exist_ok=True)
        fp1 = draft_pipeline._compute_input_fingerprint(
            media_dir=None, media_paths=[str(media)], audio_path=None, aspect="9:16", fps=24, max_clips=4
        )
        st_path.write_text(
            json.dumps(draft_pipeline._fresh_state("d1", ["comic_reel"], "proxy", input_fingerprint=fp1)),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            draft_pipeline._load_state(
                st_path, "d1", ["comic_reel"], "proxy", input_fingerprint="different_fp"
            )

        # Ensure QA runs again when mp4 signature changes (e.g. master after proxy)
        mp4 = st_path.parent / "d1_comic_reel_master.mp4"
        mp4.write_bytes(b"new-master-mp4")
        fjson = self.root / "films" / "d1_comic_reel" / "film.json"
        fjson.parent.mkdir(parents=True, exist_ok=True)
        fjson.write_text("{}", encoding="utf-8")
        state = {
            "schema": draft_pipeline.DRAFT_SCHEMA,
            "draft_id": "d1",
            "render_profile": "master",
            "input_fingerprint": fp1,
            "variants": ["comic_reel"],
            "status": "done",
            "runs": 1,
            "steps": {
                "preflight": {"status": "done"},
                "scout": {"status": "done"},
                "audio": {"status": "skipped"},
                "build_variants": {"status": "done"},
                "render_proxies": {"status": "done"},
                "qa_check": {"status": "done"},
            },
            "selected_media": [str(media)],
            "variant_results": {
                "comic_reel": {
                    "film_id": "d1_comic_reel",
                    "film_json": str(fjson),
                    "build_status": "done",
                    "render_status": "done",
                    "mp4_path": str(mp4),
                    "qa_status": "done",
                    "qa_mp4_sig": "old-proxy-sig",
                    "qa": {"passed": True, "summary": "old", "issues": [], "recommended_fixes": []},
                }
            },
        }
        st_path.write_text(json.dumps(state), encoding="utf-8")
        with mock.patch.object(
            draft_pipeline,
            "run_render_qa",
            return_value={"passed": True, "summary": "fresh", "issues": [], "recommended_fixes": []},
        ) as qa_mock:
            res = draft_pipeline.run_draft_pipeline(
                self.root,
                "d1",
                media_paths=[str(media)],
                variants=["comic_reel"],
                aspect="9:16",
                fps=24,
                max_clips=4,
                render_profile="master",
                resume=True,
                run_qa=True,
            )
            qa_mock.assert_called_once()
            self.assertEqual(res["variant_results"]["comic_reel"]["qa"]["summary"], "fresh")

    def test_build_script_and_ci_config(self):
        dmg = (REPO_ROOT / "scripts" / "build_release_dmg.sh").read_text(encoding="utf-8")
        self.assertIn("templates/", dmg)
        self.assertIn("scripts/run_tests.py", dmg)
        self.assertIn("ruff check .", dmg)
        ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn(".[dev,vfx]", ci)


if __name__ == "__main__":
    unittest.main()
