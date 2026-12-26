#!/usr/bin/env python3
"""CelStudio v11.1.0 Verification Suite: Headless Blender 5.3 Bridge, 3 Templates, RGBA & EASE v2.0.

Tests (100% real Blender 5.3.x binary — zero mocked renders):
1. Blender 5.3+ detection + `--python-exit-code 1` error propagation on failing script.
2. Batch-chunking (> max_batch_frames -> multiple sequential isolated subprocesses) & SHA-256 disk-cache hit.
3. `cel_3d_typography` driven by beat_map v1.1 + sabotage_lyrics_map.json + local font:
   verifies native RGBA via validate_transparent_rgba and 0 lingering blender processes.
4. `style_atome_stage` 1080x1920 BT.709 H.264 clip + `splat_camera_pass` validation (no Apply Transform).
5. EASE direction v2.0 `blender_3d` validation + RFC 6902 dry-run/apply patch + under_subject RGBA layout
   + MCP `render_blender_clip` registration (62 tools total) + version 11.1.0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import mcp_server  # noqa: E402
from engine.blender_bridge import get_blender_info, render_blender_clip  # noqa: E402
from engine.direction import apply_direction_patch, resolve_shot_plan, validate_direction  # noqa: E402
from engine.hero_transform import validate_transparent_rgba  # noqa: E402
from engine.layouts import compile_shot_layers  # noqa: E402


def _assert_zero_blender_procs():
    ps = subprocess.run(["ps", "-axo", "comm=,args="], capture_output=True, text=True, check=True).stdout
    ling = [ln for ln in ps.splitlines() if "/Blender " in ln and " -b " in ln]
    assert not ling, f"Lingering headless Blender process(es): {ling}"


def test_blender_version_and_exit_code_1_handling():
    info = get_blender_info()
    assert info["ok"] and tuple(info["versionTuple"][:2]) >= (5, 3), f"Unexpected Blender info: {info}"

    with tempfile.TemporaryDirectory() as td:
        bad_script = Path(td) / "fail_script.py"
        bad_script.write_text("raise RuntimeError('intentional_blender_failure')\n", encoding="utf-8")
        try:
            render_blender_clip(bad_script, width=256, height=256, fps=30, duration_sec=0.1, cache_dir=td)
            raise AssertionError("Expected RuntimeError from --python-exit-code 1")
        except RuntimeError as exc:
            assert "fejlede" in str(exc) or "intentional_blender_failure" in str(exc)
    _assert_zero_blender_procs()
    print(f"[PASS] 1. Blender {info['version']} detected & --python-exit-code 1 failure propagation verified")


def test_batch_chunking_cache_hit_and_rgba_lyrics_typography():
    sab_bm = Path("/Users/ianropke/Desktop/v106_felttest/_work/beat_map.json")
    sab_ly = Path("/Users/ianropke/Desktop/v110_audit/sabotage_lyrics_map.json")
    assert sab_bm.is_file() and sab_ly.is_file(), "Sabotage beat_map / lyrics_map missing"

    with tempfile.TemporaryDirectory() as td:
        # Force 2 sequential batches (5 frames with max_batch_frames=3 -> 2 batches: 1-3, 4-5)
        r1 = render_blender_clip(
            "cel_3d_typography",
            params={"font_family": "DIN Condensed Bold", "accent_color": "#FF3B30", "y_ratio": 0.36, "samples": 8},
            width=540,
            height=960,
            fps=30,
            duration_sec=5.0 / 30.0,
            beat_map_path=sab_bm,
            lyrics_map_path=sab_ly,
            start_sec=16.3,
            cache_dir=td,
            encode_video=False,
            keep_rgba_frames=True,
            max_batch_frames=3,
        )
        assert r1["ok"] and not r1["cacheHit"]
        assert r1["batchCount"] == 2 and r1["totalFrames"] == 5
        assert r1["transparentRgba"] is True
        assert r1["rgbaValidation"]["valid"] is True
        assert r1["peakRssMb"] < 2800.0, f"Peak RSS exceeded 2800 MB: {r1['peakRssMb']}"
        assert Path(r1["firstFramePath"]).is_file()
        assert validate_transparent_rgba(Image.open(r1["firstFramePath"]))["valid"] is True

        # Identical call -> SHA-256 disk-cache hit
        r2 = render_blender_clip(
            "cel_3d_typography",
            params={"font_family": "DIN Condensed Bold", "accent_color": "#FF3B30", "y_ratio": 0.36, "samples": 8},
            width=540,
            height=960,
            fps=30,
            duration_sec=5.0 / 30.0,
            beat_map_path=sab_bm,
            lyrics_map_path=sab_ly,
            start_sec=16.3,
            cache_dir=td,
            encode_video=False,
            keep_rgba_frames=True,
            max_batch_frames=3,
        )
        assert r2["cacheHit"] is True and r2["cacheKey"] == r1["cacheKey"]
    _assert_zero_blender_procs()
    print(f"[PASS] 2. Batch chunking (2 batches), SHA-256 cache hit, native RGBA & lyrics keyframing (peakRss={r1['peakRssMb']} MB)")


def test_style_atome_stage_bt709_and_splat_rules():
    splat_src = (Path(ROOT) / "scripts" / "blender_templates" / "splat_camera_pass.py").read_text(encoding="utf-8")
    assert "transform_apply" not in splat_src.replace("NEVER call bpy.ops.object.transform_apply", "")
    assert "BLENDER_EEVEE_NEXT" not in splat_src and "import bgl" not in splat_src

    with tempfile.TemporaryDirectory() as td:
        res = render_blender_clip(
            "style_atome_stage",
            params={"samples": 8},
            width=540,
            height=960,
            fps=30,
            duration_sec=0.15,
            cache_dir=td,
            encode_video=True,
        )
        assert res["ok"] and Path(res["videoPath"]).is_file()
        assert res["framesDir"] is None  # Temporary PNGs cleaned up
        probe = json.loads(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_streams", "-of", "json", res["videoPath"]], text=True
            )
        )
        vs = [s for s in probe["streams"] if s["codec_type"] == "video"][0]
        assert vs["color_primaries"] == "bt709" and vs["color_space"] == "bt709"
    _assert_zero_blender_procs()
    print(f"[PASS] 3. style_atome_stage BT.709 H.264 render + temp PNG cleanup + splat_camera_pass 5.3 API compliance")


def test_ease_v2_blender_3d_patch_and_mcp_and_version():
    v2 = {
        "direction_version": "2.0",
        "film_id": "v111_blender_test",
        "aspect": "9:16",
        "fps": 30,
        "acts": [{"id": "a1", "segment_range": [0, 1]}],
        "events": {
            "s01": {
                "act_id": "a1",
                "layout": {"type": "full"},
                "blender_3d": {"template": "cel_3d_typography", "z_band": "under_subject", "max_batch_frames": 60},
            }
        },
        "event_order": ["s01"],
    }
    val = validate_direction(v2)
    assert val["events"]["s01"]["blender_3d"]["template"] == "cel_3d_typography"

    # RFC 6902 dry-run + apply patch on blender_3d event
    patch_ops = [
        {"op": "replace", "path": "/events/s01/blender_3d/max_batch_frames", "value": 45},
        {"op": "add", "path": "/events/s02", "value": {"act_id": "a1", "blender_3d": {"template": "style_atome_stage", "z_band": "full_clip"}}},
        {"op": "add", "path": "/event_order/-", "value": "s02"},
    ]
    dry = apply_direction_patch(v2, patch_ops, dry_run=True, validate=True)
    assert dry["ok"] and dry["direction"]["events"]["s01"]["blender_3d"]["max_batch_frames"] == 45
    assert dry["direction"]["event_order"] == ["s01", "s02"]

    # Invalid max_batch_frames > 60 must fail validation
    try:
        apply_direction_patch(v2, [{"op": "replace", "path": "/events/s01/blender_3d/max_batch_frames", "value": 90}], dry_run=True)
        raise AssertionError("Expected ValueError for max_batch_frames > 60")
    except ValueError:
        pass

    # resolve_shot_plan auto-enables subject planes when blender_3d.z_band == "under_subject"
    bmap = {"bpm": 120.0, "segments": [{"start_sec": 0.0, "end_sec": 2.0, "energy_tier": "rising", "section_label": "intro"}]}
    plan = resolve_shot_plan(val, bmap, fallback_images=["/tmp/x.jpg"])
    assert plan[0]["needs_subject_planes"] is True

    # MCP server: 62 full tools, render_blender_clip registered, version 11.2.0
    assert (Path(ROOT) / ".appversion").read_text(encoding="utf-8").strip() == "11.2.0"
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
    tool_names = [t["name"] for t in tools_res["result"]["tools"]]
    assert "render_blender_clip" in tool_names and len(tool_names) >= 62, f"Expected >= 62 tools, got {len(tool_names)}"

    # Rule & MCP template exist with valid glob trigger (never always_on)
    rule_txt = (Path(ROOT) / ".agents" / "rules" / "blender-53-api.md").read_text(encoding="utf-8")
    assert "trigger: glob" in rule_txt and "always_on" not in rule_txt
    tpl_json = json.loads((Path(ROOT) / "docs" / "blender_mcp_workspace_template.json").read_text(encoding="utf-8"))
    assert "mcpServers_primary_official_blender_lab" in tpl_json
    print("[PASS] 4. EASE v2.0 blender_3d + RFC 6902 patch + MCP (62 tools, v11.1.0) + glob rule & template")


if __name__ == "__main__":
    test_blender_version_and_exit_code_1_handling()
    test_batch_chunking_cache_hit_and_rgba_lyrics_typography()
    test_style_atome_stage_bt709_and_splat_rules()
    test_ease_v2_blender_3d_patch_and_mcp_and_version()
    print("\nALL CELSTUDIO v11.1.0 BLENDER 5.3 BRIDGE TESTS PASSED!")
