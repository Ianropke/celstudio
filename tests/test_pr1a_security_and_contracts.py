"""Regression tests for CelStudio PR 1A: security, path containment, HTML escaping, web_overlay & lyrics contracts."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server  # noqa: E402
from engine.lyrics import build_lyrics_web_overlay, export_lyrics_lrc, parse_lyrics_lrc  # noqa: E402
from engine.motion_anchor import _nearest_map_path  # noqa: E402
from engine.motion_pack import compile_motion_pack_html  # noqa: E402
from engine.studio_fabric import StudioLibrary, from_library_relative_path  # noqa: E402
from engine.web_overlay import (  # noqa: E402
    _handle_fetch_request_paused,
    compute_overlay_cache_key,
    eval_audio_envelopes,
)


def test_eval_audio_envelopes_flat_and_zero_and_cache_key() -> None:
    # Flat arrays (extract_audio_envelopes format) must evaluate properly, not return 0.0
    flat_env = {
        "fps": 25.0,
        "times_sec": [0.0, 0.04, 0.08],
        "bass": [0.1, 0.85, 0.2],
        "snare": [0.0, 0.5, 0.0],
        "high": [0.0, 0.2, 0.4],
        "vocal": [0.3, 0.6, 0.3],
    }
    res = eval_audio_envelopes({"beats_sec": [0.04]}, 0.04, envelopes=flat_env)
    assert abs(res["bass"] - 0.85) < 1e-3, res
    assert abs(res["snare"] - 0.5) < 1e-3, res

    # Explicit zero-envelope must NOT silently fall back to beat_map
    zero_env = {"fps": 25.0, "bass": [0.0, 0.0, 0.0], "snare": [0.0, 0.0, 0.0]}
    z_res = eval_audio_envelopes({"kick_hits_sec": [0.04], "beats_sec": [0.04]}, 0.04, envelopes=zero_env)
    assert z_res == {"bass": 0.0, "snare": 0.0, "high": 0.0, "vocal": 0.0}, z_res

    # compute_overlay_cache_key must incorporate audio_envelopes and motion_anchor
    with tempfile.TemporaryDirectory() as td:
        hp = Path(td) / "tpl.html"
        hp.write_text("<html><body></body></html>", encoding="utf-8")
        k0 = compute_overlay_cache_key(hp, {}, 320, 320, 24, 1000.0)
        k1 = compute_overlay_cache_key(hp, {}, 320, 320, 24, 1000.0, audio_envelopes=flat_env)
        k2 = compute_overlay_cache_key(hp, {}, 320, 320, 24, 1000.0, motion_anchor={"id": "a1", "x": 0.2})
        assert k0 != k1 and k0 != k2 and k1 != k2


def test_cdp_file_url_restriction() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        tpl_dir = base / "tpl"
        fonts_dir = base / "fonts"
        tpl_dir.mkdir()
        fonts_dir.mkdir()
        ok_html = tpl_dir / "index.html"
        ok_html.write_text("ok", encoding="utf-8")
        ok_font = fonts_dir / "f.ttf"
        ok_font.write_text("f", encoding="utf-8")
        secret = base / "secret.txt"
        secret.write_text("secret", encoding="utf-8")

        allow, _ = _handle_fetch_request_paused(ok_html.as_uri(), [tpl_dir, fonts_dir])
        assert allow is True
        allow_f, _ = _handle_fetch_request_paused(ok_font.as_uri(), [tpl_dir, fonts_dir])
        assert allow_f is True
        allow_s, reason_s = _handle_fetch_request_paused(secret.as_uri(), [tpl_dir, fonts_dir])
        assert allow_s is False and reason_s == "AccessDenied"
        allow_http, reason_h = _handle_fetch_request_paused("https://example.com/x.js", [tpl_dir, fonts_dir])
        assert allow_http is False and reason_h == "BlockedByClient"


def test_lyrics_and_motion_pack_escaping_and_hook() -> None:
    evil = "</script><script>alert(1)</script>"
    data = {
        "lines": [
            {
                "id": "l1",
                "text": evil,
                "start_sec": 0.0,
                "end_sec": 2.0,
                "words": [{"word": evil, "start_sec": 0.0, "end_sec": 1.0}],
            }
        ]
    }
    html_lyr = build_lyrics_web_overlay(
        data,
        style='x" onmouseover="alert(1)',
        accent_color="red;background:url(x)",
        text_color="#112233",
    )
    assert "</script><script>alert(1)</script>" not in html_lyr
    assert "window.__STUDIO_RENDER_FRAME__" in html_lyr
    assert "window.__setTime" in html_lyr
    assert 'onmouseover="' not in html_lyr
    assert "background:url" not in html_lyr
    assert "#E6B84C" in html_lyr  # safe fallback for invalid hex

    # LRC roundtrip with unsafe chars and multi-word span
    lrc = export_lyrics_lrc(
        {"lines": [{"start_sec": 0.0, "words": [{"word": "hi\n<x>", "start_sec": 0.5}]}]}
    )
    assert "\n<x>" not in lrc and "<x>" not in lrc
    parsed = parse_lyrics_lrc("[00:00.00] <00:00.50>hello world <00:01.20>again\n")
    assert parsed["lines"][0]["words"][0]["word"] == "hello world"
    assert parsed["lines"][0]["words"][1]["word"] == "again"

    # MotionPack <script> breakout escaping
    pack = {
        "schemaVersion": "motion_pack/2.0",
        "id": "sec_pack",
        "name": evil,
        "layers": [{"id": "t1", "type": "kinetic_type", "props": {"text": evil}}],
    }
    mp_html = compile_motion_pack_html(pack)
    assert "</script><script>alert(1)</script>" not in mp_html


def test_mcp_root_str_and_path_containment() -> None:
    with tempfile.TemporaryDirectory() as td:
        root_p = Path(td) / "studio_root"
        lib_p = Path(td) / "studio_lib"
        outside_p = Path(td) / "outside"
        root_p.mkdir()
        lib_p.mkdir()
        outside_p.mkdir()

        old_root = mcp_server.ROOT
        old_lib = os.environ.get("STUDIO_LIBRARY_DIR")
        old_prof = os.environ.get("STUDIO_MCP_PROFILE")
        try:
            mcp_server.ROOT = str(root_p)  # ROOT is str in production!
            os.environ["STUDIO_LIBRARY_DIR"] = str(lib_p)
            os.environ.pop("STUDIO_MCP_PROFILE", None)

            # F2: omitted outDir/historyDir must NOT crash with TypeError on str / str
            dc_res = mcp_server.handle_request({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "design_critic",
                    "arguments": {
                        "action": "autofix",
                        "targetSpec": {"width": 1080, "height": 1920, "overlays": [{"id": "t1", "text": "Demo", "font_size": 52, "color": "#FFFFFF", "bg_color": "#111111"}]},
                    },
                },
            })["result"]
            dc_env = json.loads(dc_res["content"][0]["text"])
            assert dc_env["ok"] is True, dc_env

            fb_res = mcp_server.handle_request({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "flow_bridge", "arguments": {"action": "prepare"}},
            })["result"]
            fb_env = json.loads(fb_res["content"][0]["text"])
            assert "unsupported operand type" not in fb_env.get("error", {}).get("message", "")

            # F9: path traversal & outside root must return PATH_OUTSIDE_ROOT
            bad_out = mcp_server.handle_request({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "design_critic",
                    "arguments": {"action": "autofix", "historyDir": str(outside_p), "targetSpec": {}},
                },
            })["result"]
            bad_env = json.loads(bad_out["content"][0]["text"])
            assert bad_env["ok"] is False and bad_env["error"]["code"] == "PATH_OUTSIDE_ROOT", bad_env

            bad_rel = mcp_server.handle_request({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "style_pack",
                    "arguments": {"action": "preview_sheet", "outPng": "../../escape.png"},
                },
            })["result"]
            bad_rel_env = json.loads(bad_rel["content"][0]["text"])
            assert bad_rel_env["ok"] is False and bad_rel_env["error"]["code"] == "PATH_OUTSIDE_ROOT", bad_rel_env

            bad_lib = mcp_server.handle_request({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "motion_anchor",
                    "arguments": {"action": "delete", "anchorId": "x", "libraryRoot": str(outside_p)},
                },
            })["result"]
            bad_lib_env = json.loads(bad_lib["content"][0]["text"])
            assert bad_lib_env["ok"] is False and bad_lib_env["error"]["code"] == "PATH_OUTSIDE_ROOT", bad_lib_env
        finally:
            mcp_server.ROOT = old_root
            if old_lib is None:
                os.environ.pop("STUDIO_LIBRARY_DIR", None)
            else:
                os.environ["STUDIO_LIBRARY_DIR"] = old_lib
            if old_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = old_prof


def test_anchor_map_and_studio_fabric_containment() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        anchor_dir = base / "lib" / "motion_anchors" / "a1"
        anchor_dir.mkdir(parents=True)
        secret = base / "secret.png"
        Image.new("L", (4, 4), 255).save(secret)

        # Escaping frameMap path must return None
        assert _nearest_map_path({"0": "../../../secret.png"}, 0.0, 12.0, anchor_dir) is None
        assert _nearest_map_path({"0": str(secret)}, 0.0, 12.0, anchor_dir) is None

        # Relative escape in from_library_relative_path must raise
        try:
            from_library_relative_path("../../etc/passwd", base / "lib")
            raise AssertionError("Expected ValueError for escaping relative path")
        except ValueError:
            pass

        # characterRig nested paths must resolve when resolve_paths=True
        lib = StudioLibrary(base / "lib")
        pb = lib.root / "media" / "characters" / "c1" / "pose.png"
        pb.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(pb)
        lib.upsert("character", {"id": "c1", "name": "C1", "characterRig": {"poseBank": [str(pb)]}})
        got = lib.get("character", "c1", resolve_paths=True)
        assert Path(got["characterRig"]["poseBank"][0]).is_absolute()
        assert Path(got["characterRig"]["poseBank"][0]).resolve() == pb.resolve()


if __name__ == "__main__":
    test_eval_audio_envelopes_flat_and_zero_and_cache_key()
    test_cdp_file_url_restriction()
    test_lyrics_and_motion_pack_escaping_and_hook()
    test_mcp_root_str_and_path_containment()
    test_anchor_map_and_studio_fabric_containment()
    print("[PASS] test_pr1a_security_and_contracts")
