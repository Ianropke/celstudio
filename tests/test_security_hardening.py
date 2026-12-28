"""Regression tests for PR 1 security hardening in CelStudio.

Tests run strictly against isolated temporary directories and an ephemeral
localhost HTTP server; no real workspace data or external network is touched.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import server  # noqa: E402


class TestSecurityHardening(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_sec_test_")
        self.root = Path(self._tmp.name)
        for sub in ("library", "scenes", "films", "exports", "raw-media", "models", ".venv"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        (self.root / "project.json").write_text(json.dumps({"name": "keep"}), encoding="utf-8")
        (self.root / "server.py").write_text("# old server\n", encoding="utf-8")
        (self.root / ".appversion").write_text("1.0.0\n", encoding="utf-8")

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

    def _req(self, method: str, path: str, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode("utf-8")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_host_header_rejects_untrusted_host(self):
        status, _ = self._req("GET", "/api/scenes", headers={"Host": f"example.com:{self.port}"})
        self.assertEqual(status, 403)

    def test_host_header_rejects_wrong_port(self):
        status, _ = self._req("GET", "/api/scenes", headers={"Host": "127.0.0.1:9999"})
        self.assertEqual(status, 403)

    def test_origin_check_rejects_foreign_origin_on_post(self):
        status, _ = self._req(
            "POST",
            "/api/scenes",
            body={"name": "Blocked"},
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Origin": "https://other.example",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 403)

    def test_post_without_origin_and_json_content_type_allowed(self):
        status, data = self._req(
            "POST",
            "/api/scenes",
            body={"name": "CLI Scene"},
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 201, data)

    def test_post_requires_json_content_type(self):
        status, _ = self._req(
            "POST",
            "/api/scenes",
            body=b'{"name":"Bad"}',
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Content-Type": "text/plain",
            },
        )
        self.assertEqual(status, 415)

    def test_convert_mp4_requires_webm_content_type(self):
        status, _ = self._req(
            "POST",
            "/api/convert-mp4",
            body=b"not-webm",
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 415)

    def test_safe_join_blocks_sibling_prefix(self):
        base = str(self.root / "scenes")
        sibling = str(self.root / "scenes_other" / "file.json")
        with self.assertRaises(ValueError):
            server.safe_join(base, sibling)

    def test_tool_route_extract_ink_blocks_outside_workspace(self):
        with tempfile.TemporaryDirectory() as outside_dir:
            outside_out = os.path.join(outside_dir, "out.png")
            status, _ = self._req(
                "POST",
                "/api/tools/extract-ink",
                body={"imagePath": "nonexistent.png", "outPath": outside_out},
                headers={
                    "Host": f"127.0.0.1:{self.port}",
                    "Content-Type": "application/json",
                },
            )
            self.assertIn(status, (400, 403))
            self.assertFalse(os.path.exists(outside_out))

    def test_apply_update_rejects_git_repo(self):
        (self.root / ".git").mkdir()
        with self.assertRaises(ValueError):
            server.apply_update()

    def test_apply_update_validates_tag_and_preserves_user_data(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("celstudio-v1.2.0/server.py", "# new server\n")
            z.writestr("celstudio-v1.2.0/project.json", '{"name":"overwrite"}')
            z.writestr("celstudio-v1.2.0/raw-media/x.txt", "overwrite")
            z.writestr("celstudio-v1.2.0/models/m.bin", "overwrite")
            z.writestr("celstudio-v1.2.0/.venv/bin/python", "overwrite")
            z.writestr("celstudio-v1.2.0/scenes/s/scene.json", "overwrite")
        zip_bytes = buf.getvalue()

        class _FakeResp:
            def __init__(self, payload: bytes):
                self._payload = payload

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # Bad tag must be rejected before download
        with mock.patch.object(
            server,
            "check_update",
            return_value={"available": True, "tag": "v1.2.0/../../other/repo", "latest": "1.2.0"},
        ):
            with self.assertRaises(ValueError):
                server.apply_update()

        # Valid tag updates server.py while preserving user-data dirs and project.json
        with (
            mock.patch.object(
                server,
                "check_update",
                return_value={"available": True, "tag": "v1.2.0", "latest": "1.2.0"},
            ),
            mock.patch("urllib.request.urlopen", return_value=_FakeResp(zip_bytes)),
        ):
            server.apply_update()

        self.assertEqual((self.root / "server.py").read_text(encoding="utf-8"), "# new server\n")
        self.assertEqual((self.root / ".appversion").read_text(encoding="utf-8").strip(), "1.2.0")
        self.assertEqual(json.loads((self.root / "project.json").read_text(encoding="utf-8"))["name"], "keep")
        self.assertFalse((self.root / "raw-media" / "x.txt").exists())
        self.assertFalse((self.root / "models" / "m.bin").exists())
        self.assertFalse((self.root / ".venv" / "bin" / "python").exists())
        self.assertFalse((self.root / "scenes" / "s" / "scene.json").exists())

    def test_take_key_validation_rejects_invalid_keys(self):
        sc_dir = self.root / "scenes" / "demo"
        sc_dir.mkdir(parents=True, exist_ok=True)
        (sc_dir / "scene.json").write_text(
            json.dumps({"id": "demo", "name": "Demo", "activeTake": "A", "takes": {"A": {"layers": []}}}),
            encoding="utf-8",
        )
        status, _ = self._req(
            "POST",
            "/api/scenes/demo/takes",
            body={"action": "clone", "from": "A", "to": "<b>"},
            headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

        status, _ = self._req(
            "PUT",
            "/api/scenes/demo",
            body={"activeTake": "A", "takes": {"<b>": {"layers": []}}},
            headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

    def test_scene_js_escapes_take_keys_in_innerhtml(self):
        text = (REPO_ROOT / "static" / "scene.js").read_text(encoding="utf-8")
        # No raw `<option value="${k}">${k}</option>` anywhere
        self.assertIsNone(re.search(r'<option value="\$\{k\}">\$\{k\}</option>', text))


if __name__ == "__main__":
    unittest.main()
