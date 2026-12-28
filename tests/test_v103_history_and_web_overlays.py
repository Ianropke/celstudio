#!/usr/bin/env python3
"""CelStudio v10.3 Verification Suite:
- Goal 1: Non-destructive Scene Versioning, Reversible Rollback, HTTP 423 Lock, Structural + Visual Diff, Cache Pruning
- Goal 2: Deterministic Chrome CDP Web Overlays (4:5/16:9/9:16/1:1), Offline Network Blocking,
          Content-Addressed Caching, StudioLibrary OverlayTemplateStore Relocation Safety,
          Post-Grade Exact Hex Preservation, QA Failure/Empty/Safe-Zone Detection & BT.709 MP4 Export.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import mcp_server
from engine.agent_tools import validate_scene_qa
from engine.preview import SceneRenderer, render_film_mp4
from engine.scene_history import SceneHistoryStore, diff_scenes_structural, render_scene_visual_diff
from engine.studio_fabric import OverlayTemplateStore, StudioLibrary, resolve_library_uri
from engine.web_overlay import (
    find_chrome_bin,
    render_web_overlay_frame,
    render_web_overlay_sequence,
)


def _call_mcp(name: str, args: dict) -> dict:
    resp = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    assert resp is not None
    return resp["result"]


def _parse_text(res: dict) -> dict:
    assert not res.get("isError"), f"Unexpected MCP error: {res}"
    return json.loads(res["content"][0]["text"])


def _rgb_dist(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def test_goal1_scene_history_rollback_lock_diff_and_prune() -> None:
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory(prefix="cel_hist_") as tmp:
            mcp_server.ROOT = tmp
            os.environ["CELSTUDIO_MAX_SCENE_SNAPSHOTS"] = "6"

            # Create scene via MCP
            cr = _parse_text(_call_mcp("create_scene", {
                "sceneId": "demo_hist", "name": "Demo History", "aspect": "4:5", "fps": 30, "durationMs": 2000,
            }))
            assert cr["created"] == "demo_hist"

            # Add colored image asset
            bg_path = Path(tmp) / "scenes" / "demo_hist" / "assets" / "bg.png"
            bg_path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1080, 1350), (30, 50, 80)).save(bg_path)

            _parse_text(_call_mcp("add_layer", {
                "sceneId": "demo_hist", "layerId": "bg", "type": "image", "file": "bg.png", "fit": "cover",
            }))

            # Record edit 2: add bright red badge overlay
            badge_path = Path(tmp) / "scenes" / "demo_hist" / "assets" / "badge.png"
            Image.new("RGBA", (300, 300), (220, 40, 40, 255)).save(badge_path)
            _parse_text(_call_mcp("add_layer", {
                "sceneId": "demo_hist", "layerId": "badge", "type": "image", "file": "badge.png", "x": 540, "y": 675,
            }))

            hist = _parse_text(_call_mcp("scene_history", {"action": "list", "sceneId": "demo_hist", "limit": 20}))
            assert hist["count"] == 2 and [h["layerCount"] for h in hist["history"]] == [1, 0], f"Unexpected history: {hist}"

            # Visual + structural diff (previous vs current)
            diff_out = Path(tmp) / "exports" / "hist_diff.png"
            diff_res = _call_mcp("scene_history", {
                "action": "diff", "sceneId": "demo_hist", "width": 320, "outPath": str(diff_out),
            })
            assert not diff_res.get("isError"), f"Diff error: {diff_res}"
            assert any(c.get("type") == "image" and c.get("mimeType") == "image/png" for c in diff_res["content"])
            diff_json = json.loads(diff_res["content"][0]["text"])
            assert "badge" in diff_json["structuralDiff"]["addedLayers"]
            assert diff_json["visualDiff"]["anyPixelChanged"] is True
            assert diff_json["visualDiff"]["overallChangedPct"] > 1.0
            assert diff_out.is_file()

            # Save artifact copy of visual diff for visual inspection
            insp_dir = Path(ROOT) / "tests"
            if os.environ.get("CELSTUDIO_KEEP_TEST_ARTIFACTS") == "1":
                shutil.copy2(diff_out, insp_dir / "qa_v103_scene_visual_diff.png")

            # Test HTTP 423 lock enforcement on rollback
            sc_path = Path(tmp) / "scenes" / "demo_hist" / "scene.json"
            sc_locked = json.loads(sc_path.read_text(encoding="utf-8"))
            sc_locked["locked"] = True
            sc_path.write_text(json.dumps(sc_locked), encoding="utf-8")

            locked_rb = _call_mcp("scene_history", {"action": "rollback", "sceneId": "demo_hist"})
            assert locked_rb.get("isError") and "423" in locked_rb["content"][0]["text"]

            # Unlock and perform non-destructive rollback
            sc_locked["locked"] = False
            sc_path.write_text(json.dumps(sc_locked), encoding="utf-8")

            rb1 = _parse_text(_call_mcp("scene_history", {"action": "rollback", "sceneId": "demo_hist"}))
            assert rb1["ok"] is True
            sc_after_rb1 = json.loads(sc_path.read_text(encoding="utf-8"))
            assert all(l["id"] != "badge" for l in sc_after_rb1["layers"]), "Rollback should remove badge layer"

            # Reverse the rollback (non-destructive!) using preRollbackSnapshotId
            rb2 = _parse_text(_call_mcp("scene_history", {
                "action": "rollback", "sceneId": "demo_hist", "snapshotId": rb1["preRollbackSnapshotId"],
            }))
            assert rb2["ok"] is True
            sc_after_rb2 = json.loads(sc_path.read_text(encoding="utf-8"))
            assert any(l["id"] == "badge" for l in sc_after_rb2["layers"]), "Reversing rollback must restore badge layer"

            # Bounded retention cap check
            for i in range(10):
                _parse_text(_call_mcp("update_scene_fx", {"sceneId": "demo_hist", "speedLines": float(i) * 0.05}))
            capped = _parse_text(_call_mcp("scene_history", {"action": "list", "sceneId": "demo_hist", "limit": 50}))
            assert capped["count"] <= 6, f"Expected <=6 retained snapshots, got {capped['count']}"

            # prune_caches.py CLI integration test (--history-mb / --overlay-mb)
            dummy_ov = Path(tmp) / ".overlay_cache" / "old_entry"
            dummy_ov.mkdir(parents=True, exist_ok=True)
            (dummy_ov / "blob.bin").write_bytes(b"x" * 2048)
            pr = subprocess.run(
                [sys.executable, os.path.join(ROOT, "scripts", "prune_caches.py"),
                 "--root", tmp, "--history-mb", "1", "--overlay-mb", "1", "--dry-run"],
                capture_output=True, text=True, check=True,
            )
            assert ".scene_history:" in pr.stdout and ".overlay_cache:" in pr.stdout and "PRUNE_OK" in pr.stdout
            print("[PASS] Goal 1 (CelStudio): atomic snapshots, reversible rollback, HTTP 423 lock, visual diff, retention cap & prune_caches.py")
    finally:
        mcp_server.ROOT = orig_root
        os.environ.pop("CELSTUDIO_MAX_SCENE_SNAPSHOTS", None)


def test_goal2_studio_library_overlay_store_and_relocation() -> None:
    orig_env = os.environ.get("STUDIO_LIBRARY_DIR")
    try:
        with tempfile.TemporaryDirectory(prefix="cel_ovlib_") as tmp:
            lib_dir = Path(tmp) / "lib_a"
            os.environ["STUDIO_LIBRARY_DIR"] = str(lib_dir)
            tpl_src = Path(ROOT) / "templates" / "overlays" / "editorial_callout.html"
            store = OverlayTemplateStore()
            doc = store.upsert(
                template_id="editorial_callout",
                name="Editorial Callout",
                entry_html=tpl_src,
                description="Generic starter overlay",
                default_props={"kicker": "TEST", "title": "Hello"},
                copy_files=True,
            )
            assert doc["uri"] == "studio://overlay_template/editorial_callout"
            assert not Path(doc["entryHtml"]).is_absolute()
            assert str(lib_dir) not in (lib_dir / "overlay_templates" / "editorial_callout" / "template.json").read_text(encoding="utf-8")

            # Relocate library dir -> URI must still resolve cleanly!
            moved = Path(tmp) / "lib_b"
            shutil.move(str(lib_dir), str(moved))
            os.environ["STUDIO_LIBRARY_DIR"] = str(moved)
            resolved = resolve_library_uri("studio://overlay_template/editorial_callout")
            assert resolved is not None and resolved.is_file() and str(moved) in str(resolved)

            # Confirm StudioLibrary status counts overlayTemplates separately without breaking ASSET_TYPES
            st = StudioLibrary().status()
            assert st["overlayTemplates"] == 1
            assert set(st["assetCounts"].keys()) == {"character", "prop", "location", "style_preset", "running_gag"}
            print("[PASS] Goal 2 (StudioLibrary): OverlayTemplateStore relative paths & relocation safety")
    finally:
        if orig_env is None:
            os.environ.pop("STUDIO_LIBRARY_DIR", None)
        else:
            os.environ["STUDIO_LIBRARY_DIR"] = orig_env


def test_goal2_cdp_determinism_cache_offline_hex_qa_and_mp4() -> None:
    chrome = find_chrome_bin()
    assert chrome is not None, "Expected local Google Chrome for deterministic CDP overlay tests"

    orig_root = mcp_server.ROOT
    orig_env = os.environ.get("STUDIO_LIBRARY_DIR")
    try:
        with tempfile.TemporaryDirectory(prefix="cel_webov_") as tmp:
            mcp_server.ROOT = tmp
            lib_dir = Path(tmp) / "shared_lib"
            os.environ["STUDIO_LIBRARY_DIR"] = str(lib_dir)
            cache_dir = Path(tmp) / ".overlay_cache"

            # Register starter template in StudioLibrary
            tpl_src = Path(ROOT) / "templates" / "overlays" / "editorial_callout.html"
            OverlayTemplateStore(lib_dir).upsert("editorial_callout", "Editorial Callout", tpl_src)

            # 1. Determinism check: identical PNG bytes across two separate cache dirs + aspect coverage
            props = {
                "kicker": "BENCHMARK",
                "title": "Deterministic Motion",
                "subtitle": "Zero flicker · exact sRGB/BT.709",
                "accentColor": "#E03A2E",
                "surfaceColor": "#141820",
                "textColor": "#F4F7FA",
                "metricLabel": "READINESS",
                "metricValue": 88,
                "staticAtStart": True,
                "solidAccentSwatch": True,
            }
            for aspect, (w, h) in [("4:5", (544, 680)), ("16:9", (640, 360)), ("9:16", (360, 640)), ("1:1", (480, 480))]:
                c1 = Path(tmp) / f"c1_{aspect.replace(':', 'x')}"
                c2 = Path(tmp) / f"c2_{aspect.replace(':', 'x')}"
                r1 = render_web_overlay_sequence(
                    "studio://overlay_template/editorial_callout",
                    w, h, 24, 125, props=props, cache_dir=c1, aspect=aspect,
                )
                r2 = render_web_overlay_sequence(
                    "studio://overlay_template/editorial_callout",
                    w, h, 24, 125, props=props, cache_dir=c2, aspect=aspect,
                )
                assert r1["cacheHit"] is False and r2["cacheHit"] is False
                assert r1["nonEmptyFrames"] == r1["frameCount"]
                assert Path(r1["framePaths"][0]).read_bytes() == Path(r2["framePaths"][0]).read_bytes(), f"Non-deterministic bytes for {aspect}"
                # Cache hit check
                r1_hit = render_web_overlay_sequence(
                    "studio://overlay_template/editorial_callout",
                    w, h, 24, 125, props=props, cache_dir=c1, aspect=aspect,
                )
                assert r1_hit["cacheHit"] is True

            # 2. Offline network blocking check
            net_html = Path(tmp) / "net_probe.html"
            net_html.write_text(
                "<!doctype html><html><body style='margin:0;background:transparent'>"
                "<div id='b' style='width:200px;height:100px;background:#22CC66'></div>"
                "<img src='https://example.invalid/blocked.png' />"
                "<script>window.__STUDIO_RENDER_FRAME__ = () => ({ok:true});</script>"
                "</body></html>",
                encoding="utf-8",
            )
            net_res = render_web_overlay_sequence(str(net_html), 320, 240, 24, 80, cache_dir=cache_dir)
            assert any("example.invalid" in u for u in net_res["blockedNetworkUrls"]), f"Expected blocked URL, got {net_res}"

            # 3. Exact post-grade accent hex preservation under strong warm filmGrade in CelStudio!
            sc_id = "postgrade_ov"
            sc_dir = Path(tmp) / "scenes" / sc_id
            (sc_dir / "assets").mkdir(parents=True, exist_ok=True)
            bg_file = sc_dir / "assets" / "bg.png"
            Image.new("RGB", (544, 680), (40, 60, 120)).save(bg_file)
            sc = {
                "id": sc_id, "name": "Post-Grade WebOverlay", "aspect": "4:5", "width": 544, "height": 680,
                "durationMs": 500, "fps": 24, "styleMode": "classic",
                "fx": {"filmGrade": {"enabled": True, "warmth": 0.65, "contrast": 1.35, "saturation": 0.5, "vignette": 0.45}},
                "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]},
                "layers": [
                    {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover", "visible": True, "opacity": 1.0,
                     "parallax": 1.0, "keyframes": [{"t": 0, "x": 272, "y": 340, "scale": 1.0}]},
                    {"id": "ov", "type": "webOverlay", "template": "studio://overlay_template/editorial_callout",
                     "role": "overlay", "props": props, "visible": True, "opacity": 1.0, "inMs": 0, "outMs": 500,
                     "parallax": 1.0, "keyframes": [{"t": 0, "x": 272, "y": 340, "scale": 1.0}]},
                ],
            }
            (sc_dir / "scene.json").write_text(json.dumps(sc), encoding="utf-8")

            rendered_rgb = SceneRenderer(tmp, sc).render(250, out_w=544, gpu_accel=False)
            if os.environ.get("CELSTUDIO_KEEP_TEST_ARTIFACTS") == "1":
                rendered_rgb.save(Path(ROOT) / "tests" / "qa_v103_cel_web_overlay_4x5.png")

            # Verify exact accent color (#E03A2E -> (224, 58, 46)) exists in rendered frame with <= 1 LSB drift
            arr = np.asarray(rendered_rgb, dtype=np.int16)
            target = np.array([0xE0, 0x3A, 0x2E], dtype=np.int16)
            dists = np.max(np.abs(arr - target), axis=2)
            min_dist = int(dists.min())
            exact_hits = int(np.count_nonzero(dists <= 1))
            assert min_dist <= 1 and exact_hits >= 50, f"Post-grade accent hex shifted! min_dist={min_dist}, hits={exact_hits}"

            # Also verify background was visibly graded (shifted away from (40,60,120))
            bg_px = tuple(int(v) for v in arr[600, 270])
            assert _rgb_dist(bg_px, (40, 60, 120)) >= 8, f"Expected graded background, got {bg_px}"

            # 4. QA checks: healthy, missing template, JS error, empty alpha, LinkedIn 4:5 safe zone
            qa_ok = validate_scene_qa(tmp, sc_id)
            assert qa_ok["ok"] is True, f"Healthy webOverlay failed QA: {qa_ok}"

            broken_js = Path(tmp) / "broken.html"
            broken_js.write_text(
                "<!doctype html><html><body><script>window.__STUDIO_RENDER_FRAME__=()=>{throw new Error('boom');};</script></body></html>",
                encoding="utf-8",
            )
            empty_html = Path(tmp) / "empty.html"
            empty_html.write_text(
                "<!doctype html><html><body style='background:transparent'><script>window.__STUDIO_RENDER_FRAME__=()=>({});</script></body></html>",
                encoding="utf-8",
            )
            bad_sc = json.loads(json.dumps(sc))
            bad_sc["id"] = "qa_bad_ov"
            bad_sc["layers"] = [
                {"id": "missing", "type": "webOverlay", "template": "studio://overlay_template/does_not_exist", "visible": True},
                {"id": "js_err", "type": "webOverlay", "template": str(broken_js), "visible": True},
                {"id": "blank", "type": "webOverlay", "template": str(empty_html), "visible": True, "requireNonEmpty": True},
                {"id": "unsafe", "type": "webOverlay", "template": "studio://overlay_template/editorial_callout",
                 "role": "caption", "props": {**props, "topPx": 500}, "visible": True},
            ]
            bad_dir = Path(tmp) / "scenes" / "qa_bad_ov"
            bad_dir.mkdir(parents=True, exist_ok=True)
            (bad_dir / "scene.json").write_text(json.dumps(bad_sc), encoding="utf-8")
            qa_bad = validate_scene_qa(tmp, "qa_bad_ov")
            codes = {i["code"] for i in qa_bad["issues"]}
            assert qa_bad["ok"] is False
            assert {"missing_overlay_template", "web_overlay_render_failed", "web_overlay_empty_frame", "linkedin_4x5_safe_zone"} <= codes, f"Missing QA codes: {qa_bad}"

            # 5. End-to-end BT.709 4:5 MP4 render (with film pre-warm!)
            out_mp4 = Path(tmp) / "exports" / "webov_4x5.mp4"
            film = {"id": "f_ov", "width": 544, "height": 680, "fps": 24, "clips": [{"id": "c1", "sceneId": sc_id, "durationMs": 500}]}
            render_film_mp4(tmp, film, str(out_mp4), hw_accel=False, gpu_accel=False, workers=1, strip_audio=True)
            assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height,color_space,color_primaries,color_transfer",
                 "-of", "json", str(out_mp4)],
                capture_output=True, text=True, check=True,
            )
            vinfo = json.loads(probe.stdout)["streams"][0]
            assert vinfo["width"] == 544 and vinfo["height"] == 680
            assert vinfo["color_space"] == "bt709", f"Expected bt709 color_space, got {vinfo}"

            # 6. Deterministic virtual clock + requestAnimationFrame flush & zero surviving Chrome processes
            raf_html = Path(tmp) / "raf_clock.html"
            raf_html.write_text(
                "<!doctype html><html><body style='margin:0;background:transparent'>"
                "<canvas id='c' width='320' height='240'></canvas>"
                "<script>"
                "const ctx2 = document.getElementById('c').getContext('2d');"
                "function drawFrame(ts) {"
                "  ctx2.clearRect(0, 0, 320, 240);"
                "  const now = performance.now();"
                "  const x = Math.round(20 + (Math.min(500, Math.max(0, now)) / 500) * 220);"
                "  ctx2.fillStyle = '#E03A2E';"
                "  ctx2.fillRect(x, 80, 48, 80);"
                "}"
                "window.__STUDIO_RENDER_FRAME__ = () => { requestAnimationFrame(drawFrame); return { queued: true }; };"
                "</script></body></html>",
                encoding="utf-8",
            )
            rc1 = Path(tmp) / "raf_c1"
            rc2 = Path(tmp) / "raf_c2"
            rr1 = render_web_overlay_sequence(str(raf_html), 320, 240, 24, 542, cache_dir=rc1, frame_indices=[0, 12])
            rr2 = render_web_overlay_sequence(str(raf_html), 320, 240, 24, 542, cache_dir=rc2, frame_indices=[0, 12])
            assert rr1["nonEmptyFrames"] == 2
            b0_a = Path(rr1["framePaths"][0]).read_bytes()
            b0_b = Path(rr2["framePaths"][0]).read_bytes()
            b12_a = Path(rr1["framePaths"][1]).read_bytes()
            b12_b = Path(rr2["framePaths"][1]).read_bytes()
            assert b0_a == b0_b and b12_a == b12_b, "rAF + performance.now() render must be byte-deterministic"
            assert b0_a != b12_a, "rAF frame at t=0 must differ from t=500ms"

            ps_out = subprocess.run(["ps", "-eo", "pid,command"], capture_output=True, text=True, check=True).stdout
            stray = [ln for ln in ps_out.splitlines() if "studio_cdp_" in ln and "Google Chrome" in ln]
            assert not stray, f"Expected 0 stray Chrome processes after render, found: {stray}"

            print("[PASS] Goal 2 (CelStudio): CDP determinism across 4 aspects, rAF virtual clock, 0 stray Chrome procs, offline block, cache hit, exact post-grade hex, QA failures & BT.709 MP4")
    finally:
        mcp_server.ROOT = orig_root
        if orig_env is None:
            os.environ.pop("STUDIO_LIBRARY_DIR", None)
        else:
            os.environ["STUDIO_LIBRARY_DIR"] = orig_env


if __name__ == "__main__":
    test_goal1_scene_history_rollback_lock_diff_and_prune()
    test_goal2_studio_library_overlay_store_and_relocation()
    test_goal2_cdp_determinism_cache_offline_hex_qa_and_mp4()
    print("\nALL CELSTUDIO v10.3 HISTORY & WEB OVERLAY TESTS PASSED!")
