"""Automated integration tests for CelStudio v9.1 (Reusable Film Blueprints & macOS DMG Packaging)."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.blueprints import BLUEPRINTS, build_film_from_blueprint, list_blueprints, scout_media_folder
from engine.preview import render_film_mp4
import mcp_server
import server as cel_srv


def _make_sample_photos(folder: Path, count: int = 3) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    colors = [(235, 190, 120), (80, 155, 185), (195, 95, 110), (110, 175, 105)]
    for i in range(count):
        p = folder / f"photo_{i + 1:02d}.jpg"
        im = Image.new("RGB", (540, 960), colors[i % len(colors)])
        ImageDraw.Draw(im).rectangle((60, 560, 480, 880), fill=(45, 70, 55))
        im.save(p, quality=88)
        paths.append(str(p))
    return paths


def test_all_three_blueprints_and_lock_guard():
    bps = list_blueprints()
    assert len(bps) == 3 and {b["id"] for b in bps} == {"travel_watercolor", "comic_reel", "event_trailer"}

    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        media_dir = tpath / "raw_photos"
        _make_sample_photos(media_dir, count=3)

        scouted = scout_media_folder(str(media_dir))
        assert len(scouted) == 3 and scouted[0]["kind"] == "image"

        # 1. travel_watercolor: warm paper, zero stray inkPath, CoreML/fallback depth on hero shots, lock guard
        res_tr = build_film_from_blueprint(
            tmp, film_id="trip_test", title="Bavaria Memory", blueprint="travel_watercolor",
            media_dir=str(media_dir), aspect="9:16", enable_neural_depth=True,
        )
        assert res_tr["ok"] and res_tr["clipCount"] == 3 and res_tr["qaErrorCount"] == 0
        s1 = json.loads((tpath / "scenes" / "trip_test_s01" / "scene.json").read_text(encoding="utf-8"))
        assert not any(l.get("type") == "inkPath" for l in s1["layers"]), "Stray inkPath found in photo blueprint"

        # Lock s01 and rebuild -> s01 must be preserved in skippedLockedScenes
        s1["locked"] = True
        s1["name"] = "LOCKED CUSTOM SCENE"
        (tpath / "scenes" / "trip_test_s01" / "scene.json").write_text(json.dumps(s1), encoding="utf-8")
        res_tr2 = build_film_from_blueprint(
            tmp, film_id="trip_test", title="Should Skip S01", blueprint="travel_watercolor",
            media_dir=str(media_dir), aspect="9:16", enable_neural_depth=False,
            overwrite=True,
        )
        assert "trip_test_s01" in res_tr2["skippedLockedScenes"]
        s1_after = json.loads((tpath / "scenes" / "trip_test_s01" / "scene.json").read_text(encoding="utf-8"))
        assert s1_after["name"] == "LOCKED CUSTOM SCENE"

        # 2. comic_reel: spiderverse styleMode, zero scrapbookFrame
        res_cm = build_film_from_blueprint(
            tmp, film_id="comic_test", title="Swagger Cut", blueprint="comic_reel",
            media_dir=str(media_dir), aspect="9:16", enable_neural_depth=False,
        )
        assert res_cm["ok"] and res_cm["clipCount"] == 3 and res_cm["qaErrorCount"] == 0
        for sid in res_cm["sceneIds"]:
            sc = json.loads((tpath / "scenes" / sid / "scene.json").read_text(encoding="utf-8"))
            assert sc["styleMode"] == "spiderverse"
            assert not any(l.get("scrapbookFrame") for l in sc["layers"]), "scrapbookFrame leaked into comic_reel"

        # 3. event_trailer with local voiceover + Whisper captions + MP4 export check
        res_ev = build_film_from_blueprint(
            tmp, film_id="ev_test", title="Summer Trailer", blueprint="event_trailer",
            media_dir=str(media_dir), aspect="9:16",
            voiceover_text="Summer memories from Bavaria.", voice="Daniel", language="en",
            initial_prompt="Bavaria", enable_neural_depth=False,
        )
        assert res_ev["ok"] and res_ev["voiceoverDurationMs"] >= 800
        film_ev = json.loads((tpath / "films" / "ev_test" / "film.json").read_text(encoding="utf-8"))
        mp4_p = os.path.join(tmp, "ev_preview.mp4")
        mp4_res = render_film_mp4(tmp, film_ev, mp4_p, scene_id=res_ev["sceneIds"][0], hw_accel=True, gpu_accel=True)
        assert mp4_res["ok"] and os.path.exists(mp4_p)
    print("[PASS] v9.1 All 3 Film Blueprints, lock-guard, genre isolation & MP4 render")


def test_blueprint_http_api_and_security():
    srv = cel_srv.ThreadingHTTPServer(("127.0.0.1", 0), cel_srv.CelStudioHandler)
    port = srv.server_address[1]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        with opener.open(base + "/api/blueprints", timeout=10) as r:
            assert r.status == 200
            data = json.loads(r.read().decode("utf-8"))
            assert len(data["blueprints"]) == 3

        # Traversal block on /api/blueprints/build
        req = urllib.request.Request(
            base + "/api/blueprints/build",
            data=json.dumps({"title": "Hack", "blueprint": "travel_watercolor", "mediaDir": "../../etc"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(req, timeout=10)
            assert False, "Expected HTTP 400 traversal error"
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        srv.shutdown()
        srv.server_close()
    print("[PASS] v9.1 Blueprint HTTP GET /api/blueprints & POST traversal protection (400)")


def test_mcp_v91_blueprints():
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            mdir = tpath / "raw"
            _make_sample_photos(mdir, count=2)
            mcp_server.ROOT = tmp
            init_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert init_res["result"]["serverInfo"]["version"] == "11.2.0"
            prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
            os.environ["STUDIO_MCP_PROFILE"] = "full"
            try:
                tools_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            finally:
                if prev_prof is None:
                    os.environ.pop("STUDIO_MCP_PROFILE", None)
                else:
                    os.environ["STUDIO_MCP_PROFILE"] = prev_prof
            tools = {t["name"]: t for t in tools_res["result"]["tools"]}
            assert len(tools) >= 60, f"Expected >= 60 MCP tools, got {len(tools)}"
            assert "list_film_blueprints" in tools and "build_film_from_blueprint" in tools

            b_res = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "build_film_from_blueprint", "arguments": {
                    "title": "Quick MCP Film", "blueprint": "comic_reel", "mediaDir": "raw", "enableNeuralDepth": False,
                }},
            })
            payload = json.loads(b_res["result"]["content"][0]["text"])
            assert payload["ok"] and payload["clipCount"] == 2
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v9.1 MCP 10.0.0 (54 tools) & build_film_from_blueprint")


def test_packaging_scripts_exist_and_syntax():
    for rel in ("scripts/build_release_dmg.sh", "scripts/release_mac_app.sh", ".github/workflows/release.yml"):
        p = os.path.join(ROOT, rel)
        assert os.path.exists(p), f"Missing {rel}"
    for sh in ("scripts/build_release_dmg.sh", "scripts/release_mac_app.sh"):
        proc = subprocess.run(["bash", "-n", os.path.join(ROOT, sh)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Syntax error in {sh}: {proc.stderr}"
    print("[PASS] v9.1 macOS DMG & release packaging scripts bash -n verified")


if __name__ == "__main__":
    test_all_three_blueprints_and_lock_guard()
    test_blueprint_http_api_and_security()
    test_mcp_v91_blueprints()
    test_packaging_scripts_exist_and_syntax()
    print("\nALL CELSTUDIO v9.1 BLUEPRINT & PACKAGING TESTS PASSED!")
