#!/usr/bin/env python3
"""CelStudio v11.0 Milestone 4 Tests: Local Lyrics Alignment (stable-ts[mlx]), Offline Fonts & 2x CDP Overlays.

Tests:
1. Forced alignment via stable-ts[mlx] in an isolated subprocess on Beastie Boys - Sabotage (or local audio),
   verifying lyrics_map.json schema, word/line timestamps, cache hit, active backend logging, and 0 lingering subprocesses.
2. Offline font discovery + Chrome CDP render_scale=2 supersampled rendering with 0 blocked external URLs,
   different local fonts rendering distinct glyph bitmaps, and subtractive PNG QA inside universal_ig_2026.
3. Word-switch timing accuracy across frames in lyrics_overlay (kinetic_line / word_pop / karaoke_fill)
   and MCP align_lyrics tool registration.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import mcp_server  # noqa: E402
from engine.lyrics import align_lyrics  # noqa: E402
from engine.web_overlay import (  # noqa: E402
    discover_offline_fonts,
    render_web_overlay_frame,
    run_subtractive_overlay_qa,
)


def test_lyrics_forced_alignment_and_cache():
    sab = Path("/Users/ianropke/Desktop/v106_felttest/_work/sabotage_25s.m4a")
    assert sab.is_file(), f"Sabotage excerpt missing: {sab}"
    lyrics = "I can't stand it, I know you planned it\nI'm gonna set it straight, this Watergate"
    with tempfile.TemporaryDirectory() as td:
        out_json = Path(td) / "lyrics_map.json"
        r1 = align_lyrics(sab, lyrics_text=lyrics, model_name="base", language="en", cache_dir=td, out_path=out_json)
        assert r1["ok"] and not r1["cacheHit"]
        assert r1["schemaVersion"] == "lyrics_map/1.0"
        assert r1["mode"] == "forced_align"
        assert "stable_ts_mlx" in r1["backend"], f"Expected MLX backend, got {r1['backend']}"
        assert r1["lineCount"] >= 2 and r1["wordCount"] >= 10
        assert out_json.is_file()

        # Monotonic timestamps
        for ln in r1["lines"]:
            assert ln["end_sec"] > ln["start_sec"]
            for w in ln["words"]:
                assert w["end_sec"] > w["start_sec"]

        # Cache hit on identical call
        r2 = align_lyrics(sab, lyrics_text=lyrics, model_name="base", language="en", cache_dir=td)
        assert r2["cacheHit"] is True and r2["cacheKey"] == r1["cacheKey"]

        # Zero lingering lyrics subprocesses
        ps = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True, check=True).stdout
        assert "engine.lyrics" not in ps, "Lingering engine.lyrics subprocess detected!"
    print(f"[PASS] 1. stable-ts[mlx] forced alignment ({r1['backend']}, {r1['wordCount']} words, wall={r1['wallSec']}s, peakRss={r1['peakRssMb']} MB, 0 lingering)")


def test_offline_fonts_render_scale_2_and_subtractive_qa():
    fonts = discover_offline_fonts()
    names = [f["family"] for f in fonts]
    assert len(names) >= 2, f"Expected >=2 offline fonts in ~/StudioLibrary/fonts/, got {names}"

    sample_lines = [
        {
            "id": "l01",
            "text": "I can't stand it, I know you planned it",
            "start_sec": 0.0,
            "end_sec": 3.0,
            "words": [
                {"word": "I", "start_sec": 0.0, "end_sec": 0.3},
                {"word": "can't", "start_sec": 0.3, "end_sec": 0.7},
                {"word": "stand", "start_sec": 0.7, "end_sec": 1.2},
                {"word": "it,", "start_sec": 1.2, "end_sec": 1.6},
                {"word": "I", "start_sec": 1.6, "end_sec": 1.9},
                {"word": "know", "start_sec": 1.9, "end_sec": 2.3},
                {"word": "you", "start_sec": 2.3, "end_sec": 2.6},
                {"word": "planned", "start_sec": 2.6, "end_sec": 2.85},
                {"word": "it", "start_sec": 2.85, "end_sec": 3.0},
            ],
        }
    ]
    with tempfile.TemporaryDirectory() as td:
        im_f1, res1 = render_web_overlay_frame(
            "studio://overlay_template/lyrics_overlay",
            1080,
            1920,
            30,
            t_ms=800.0,
            duration_ms=3000.0,
            props={"lines": sample_lines, "font_family": names[0], "mode": "kinetic_line", "scrim": True},
            cache_dir=td,
            render_scale=2,
            require_non_empty=True,
        )
        im_f2, res2 = render_web_overlay_frame(
            "studio://overlay_template/lyrics_overlay",
            1080,
            1920,
            30,
            t_ms=800.0,
            duration_ms=3000.0,
            props={"lines": sample_lines, "font_family": names[-1], "mode": "kinetic_line", "scrim": True},
            cache_dir=td,
            render_scale=2,
            require_non_empty=True,
        )
        # Word switch timing: t=400ms ("can't") vs t=2100ms ("know") must render distinct highlight frames
        im_w1, _ = render_web_overlay_frame(
            "studio://overlay_template/lyrics_overlay",
            1080,
            1920,
            30,
            t_ms=400.0,
            duration_ms=3000.0,
            props={"lines": sample_lines, "font_family": names[0], "mode": "word_pop", "scrim": True},
            cache_dir=td,
            render_scale=2,
            require_non_empty=True,
        )
        im_w2, _ = render_web_overlay_frame(
            "studio://overlay_template/lyrics_overlay",
            1080,
            1920,
            30,
            t_ms=2100.0,
            duration_ms=3000.0,
            props={"lines": sample_lines, "font_family": names[0], "mode": "word_pop", "scrim": True},
            cache_dir=td,
            render_scale=2,
            require_non_empty=True,
        )
        assert im_f1.size == (1080, 1920)
        assert res1["renderScale"] == 2
        assert not res1["blockedNetworkUrls"] and not res2["blockedNetworkUrls"]
        assert names[0] in res1["loadedFonts"]

        font_diff = float(np.abs(np.asarray(im_f1, dtype=np.float32) - np.asarray(im_f2, dtype=np.float32)).mean())
        assert font_diff > 0.25, f"Different local fonts produced identical pixels ({names[0]} vs {names[-1]}, diff={font_diff:.3f})"

        word_diff = float(np.abs(np.asarray(im_w1, dtype=np.float32) - np.asarray(im_w2, dtype=np.float32)).mean())
        assert word_diff > 0.3, f"Word switch timing did not change rendered frame (diff={word_diff:.3f})"

        qa1 = run_subtractive_overlay_qa(im_f1, role="lyrics", safe_zone_profile="universal_ig_2026")
        assert qa1["ok"] and qa1["issues"] == [], f"Subtractive PNG QA failed: {qa1}"

        # MCP tool registration check
        prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
        os.environ["STUDIO_MCP_PROFILE"] = "full"
        try:
            tools_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        finally:
            if prev_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = prev_prof
        tool_names = {t["name"] for t in tools_res["result"]["tools"]}
        assert "align_lyrics" in tool_names
    print(f"[PASS] 2. Offline fonts ({len(names)}), render_scale=2 (0 blocked URLs), word-switch & subtractive QA (bbox={qa1['stats']['bboxNorm']})")


if __name__ == "__main__":
    test_lyrics_forced_alignment_and_cache()
    test_offline_fonts_render_scale_2_and_subtractive_qa()
    print("\nALL CELSTUDIO v11.0 LYRICS, OFFLINE FONTS & 2X OVERLAY TESTS PASSED!")
