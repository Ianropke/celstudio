"""Tests for MotionPack 2.0 (motion_pack/2.0) in CelStudio."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server
from engine.motion_pack import (
    MOTION_PACK_PRESETS,
    compile_motion_pack_html,
    render_motion_pack_preview_sheet,
    render_motion_pack_sequence,
)
from engine.studio_fabric import (
    MOTION_PACK_SCHEMA_VERSION,
    MotionPackStore,
    resolve_library_uri,
    validate_motion_pack,
)
from engine.web_overlay import eval_audio_envelopes


def test_motion_pack_store_uri_and_envelopes() -> None:
    with tempfile.TemporaryDirectory() as td:
        lib = Path(td) / "lib"
        store = MotionPackStore(lib)
        pack = validate_motion_pack(MOTION_PACK_PRESETS["music_shader_pulse"])
        assert pack["schemaVersion"] == MOTION_PACK_SCHEMA_VERSION
        assert pack["uri"] == "studio://motion_pack/music_shader_pulse"

        store.save(pack)
        loaded = store.load("studio://motion_pack/music_shader_pulse")
        assert loaded["id"] == "music_shader_pulse"
        uri_p = resolve_library_uri("studio://motion_pack/music_shader_pulse", library_root=lib)
        assert uri_p is not None and uri_p.name == "pack.json" and uri_p.is_file()
        assert len(store.list_packs()) == 1
        assert store.delete("music_shader_pulse") is True

    bm = {"bpm": 120.0, "beats_sec": [0.0, 0.5, 1.0], "kick_hits_sec": [0.0, 0.5], "snare_hits_sec": [0.25, 0.75]}
    e0 = eval_audio_envelopes(bm, 0.0)
    e1 = eval_audio_envelopes(bm, 0.25)
    assert e0["bass"] > 0.7
    assert e1["snare"] > 0.7
    print("[PASS] test_motion_pack_store_uri_and_envelopes")


def test_motion_pack_compile_render_and_anchor() -> None:
    pack = MOTION_PACK_PRESETS["wedding_handdrawn_frame"]
    html = compile_motion_pack_html(pack)
    assert "window.__STUDIO_RENDER_FRAME__" in html
    assert "FOREVER & ALWAYS" in html

    anc = {
        "tracking": {
            "keyframes": [
                {"tSec": 0.0, "x": 0.3, "y": 0.5, "scale": 1.0, "rotationDeg": 0.0, "confidence": 1.0},
                {"tSec": 1.0, "x": 0.7, "y": 0.5, "scale": 1.15, "rotationDeg": 6.0, "confidence": 1.0},
            ]
        }
    }
    res = render_motion_pack_sequence(
        MOTION_PACK_PRESETS["music_shader_pulse"],
        width=360,
        height=640,
        fps=12,
        duration_ms=1000,
        beat_map={"bpm": 120.0, "beats_sec": [0.0, 0.5], "snare_hits_sec": [0.25]},
        motion_anchor=anc,
        frame_indices=[0, 6, 11],
        prefer_chrome=False,
    )
    assert res["anchorBound"] is True
    assert res["frameCount"] == 3
    for fr in res["frames"].values():
        a = np.asarray(fr.getchannel("A"), dtype=np.uint8)
        assert int((a > 10).sum()) > 1000

    meta, sheet = render_motion_pack_preview_sheet(pack, width=320, height=568, prefer_chrome=False)
    assert meta["schemaVersion"] == MOTION_PACK_SCHEMA_VERSION
    assert sheet.size[0] >= 900
    print("[PASS] test_motion_pack_compile_render_and_anchor")


def test_mcp_motion_pack_crud() -> None:
    with tempfile.TemporaryDirectory() as td:
        lib = str(Path(td) / "lib")
        old_prof = os.environ.get("STUDIO_MCP_PROFILE")
        old_lib = os.environ.get("STUDIO_LIBRARY_DIR")
        try:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
            os.environ["STUDIO_LIBRARY_DIR"] = lib
            tools = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
            assert "motion_pack" in {t["name"] for t in tools}

            def _call(args: dict) -> dict:
                return mcp_server.handle_request(
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "motion_pack", "arguments": args}}
                )["result"]

            assert json.loads(_call({"action": "presets"})["content"][0]["text"])["ok"] is True
            r_cr = _call({"action": "create", "pack": MOTION_PACK_PRESETS["editorial_kinetic_ribbon"], "libraryRoot": lib, "width": 320, "height": 568})
            assert json.loads(r_cr["content"][0]["text"])["ok"] is True
            assert len(r_cr["content"]) == 2 and r_cr["content"][1]["type"] == "image"
            assert json.loads(_call({"action": "list", "libraryRoot": lib})["content"][0]["text"])["data"]["count"] == 1
            assert json.loads(_call({"action": "delete", "packId": "editorial_kinetic_ribbon", "libraryRoot": lib})["content"][0]["text"])["data"]["deleted"] is True
        finally:
            if old_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = old_prof
            if old_lib is None:
                os.environ.pop("STUDIO_LIBRARY_DIR", None)
            else:
                os.environ["STUDIO_LIBRARY_DIR"] = old_lib
    print("[PASS] test_mcp_motion_pack_crud")


if __name__ == "__main__":
    test_motion_pack_store_uri_and_envelopes()
    test_motion_pack_compile_render_and_anchor()
    test_mcp_motion_pack_crud()
