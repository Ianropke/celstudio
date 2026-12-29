#!/usr/bin/env python3
"""Hermetic tests for CelStudio Hands-Off Studio Loop:
1. engine/preflight.py (local environment & 8 GB RAM budget checks)
2. engine/render_qa.py (post-render black/freeze/loudness QA detection)
3. engine/draft_pipeline.py (resumable multi-variant proxy draft pipeline)
4. MCP dispatch for the new tools + mirrored v11.3 VFX agent docs
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server  # noqa: E402
from engine.draft_pipeline import draft_pipeline_status, run_draft_pipeline  # noqa: E402
from engine.preflight import run_preflight  # noqa: E402
from engine.render_qa import run_render_qa  # noqa: E402


def _make_photo(path: Path, bg: tuple[int, int, int], fg: tuple[int, int, int], seed: int) -> Path:
    im = Image.new("RGB", (540, 960), bg)
    draw = ImageDraw.Draw(im)
    for i in range(0, 960, 40):
        draw.line((0, i, 540, (i + seed * 37) % 960), fill=fg, width=3)
    draw.ellipse((140, 220, 400, 480), fill=fg, outline=(255, 255, 255), width=6)
    draw.rectangle((120, 560, 420, 820), fill=(240, 230, 210), outline=(30, 30, 35), width=4)
    im.save(path, quality=92)
    return path


def _make_wav(path: Path, dur: float = 2.0, sr: int = 22050, amplitude: float = 0.25) -> Path:
    n = int(sr * dur)
    t = np.arange(n, dtype=np.float32) / sr
    sig = amplitude * np.sin(2.0 * math.pi * 440.0 * t)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_preflight_report_and_disk_threshold() -> None:
    res = run_preflight(ROOT, min_free_gb=0.01)
    assert res["ok"] is True, f"Preflight unexpectedly failed: {res['errors']}"
    assert res["checks"]["python"]["ok"] is True
    assert res["checks"]["ffmpeg"]["ok"] is True
    assert res["checks"]["packages"]["ok"] is True
    assert 1 <= res["recommended_workers"] <= 4

    # Unrealistic free-space requirement must fail cleanly
    fail_res = run_preflight(ROOT, min_free_gb=9_999_999.0)
    assert fail_res["ok"] is False
    assert any("diskplads" in e.lower() for e in fail_res["errors"])
    print("[PASS] test_preflight_report_and_disk_threshold")


def test_render_qa_detects_clean_vs_defective_videos() -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "ffmpeg is required for render QA tests"

    with tempfile.TemporaryDirectory(prefix="cel_rqa_test_") as td:
        td_p = Path(td)

        # 1) Missing file
        miss = run_render_qa(td_p / "does_not_exist.mp4")
        assert miss["passed"] is False
        assert any(i["code"] == "file_missing" for i in miss["issues"])

        # 2) Clean animated video with healthy audio level (-16 LUFS range)
        clean_mp4 = td_p / "clean.mp4"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=2.5",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                "-af", "volume=-14dB",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(clean_mp4),
            ],
            check=True,
            timeout=30,
        )
        qa_clean = run_render_qa(clean_mp4, sample_frames=4)
        assert qa_clean["ok"] is True
        assert qa_clean["passed"] is True, f"Clean video should pass QA, got: {qa_clean['issues']}"
        assert qa_clean["metrics"]["probe"]["has_video"] is True
        assert qa_clean["metrics"]["probe"]["has_audio"] is True
        assert qa_clean["metrics"]["audio"]["integrated_lufs"] is not None

        # 3) Defective video: 2.5s solid black + frozen + silent audio
        bad_mp4 = td_p / "black_frozen_silent.mp4"
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=320x180:r=24:d=2.5",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-t", "2.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(bad_mp4),
            ],
            check=True,
            timeout=30,
        )
        qa_bad = run_render_qa(bad_mp4, black_min_dur=0.25, freeze_min_dur=1.0, sample_frames=3)
        codes = {i["code"] for i in qa_bad["issues"]}
        assert qa_bad["passed"] is False
        assert "black_frames" in codes, f"Expected black_frames in {codes}"
        assert "frozen_frames" in codes, f"Expected frozen_frames in {codes}"
        assert "audio_silent" in codes, f"Expected audio_silent in {codes}"
        assert len(qa_bad["recommended_fixes"]) >= 2

    print("[PASS] test_render_qa_detects_clean_vs_defective_videos")


def test_draft_pipeline_end_to_end_and_resume() -> None:
    with tempfile.TemporaryDirectory(prefix="cel_draft_test_") as td:
        td_p = Path(td)
        studio_root = td_p / "studio"
        media_dir = td_p / "raw_photos"
        studio_root.mkdir()
        media_dir.mkdir()

        _make_photo(media_dir / "01_morning.jpg", (45, 75, 120), (240, 175, 75), seed=1)
        _make_photo(media_dir / "02_afternoon.jpg", (70, 115, 85), (225, 110, 85), seed=2)
        wav = _make_wav(td_p / "track.wav", dur=2.5)

        # First run: builds & renders 2 proxy variants + runs QA
        r1 = run_draft_pipeline(
            root=studio_root,
            draft_id="summer_demo",
            media_dir=media_dir,
            title="Summer Demo",
            audio_path=wav,
            variants=["travel_watercolor", "comic_reel"],
            aspect="9:16",
            fps=24,
            max_clips=2,
            render_profile="proxy",
            enable_neural_depth=False,
            workers=2,
            hw_accel=False,
            gpu_accel=False,
            resume=True,
            run_qa=True,
        )
        assert r1["ok"] is True, f"Draft pipeline failed: {r1}"
        assert r1["runs"] == 1
        assert Path(r1["state_path"]).is_file()
        assert r1["steps"]["build_variants"]["variants_built_this_run"] == 2
        assert r1["steps"]["render_proxies"]["rendered_this_run"] == 2
        for v in ("travel_watercolor", "comic_reel"):
            rec = r1["variant_results"][v]
            assert Path(rec["mp4_path"]).is_file()
            assert Path(rec["mp4_path"]).stat().st_size > 0
            assert rec["qa_status"] == "done"

        # Second run with resume=True: must skip already-built & already-rendered variants
        r2 = run_draft_pipeline(
            root=studio_root,
            draft_id="summer_demo",
            media_dir=media_dir,
            title="Summer Demo",
            audio_path=wav,
            variants=["travel_watercolor", "comic_reel"],
            aspect="9:16",
            fps=24,
            max_clips=2,
            render_profile="proxy",
            workers=2,
            hw_accel=False,
            gpu_accel=False,
            resume=True,
            run_qa=True,
        )
        assert r2["ok"] is True
        assert r2["runs"] == 2
        assert r2["steps"]["build_variants"]["variants_built_this_run"] == 0
        assert r2["steps"]["render_proxies"]["rendered_this_run"] == 0

        st = draft_pipeline_status(studio_root, "summer_demo")
        assert st["ok"] is True and st["status"] == "done"

    print("[PASS] test_draft_pipeline_end_to_end_and_resume")


def test_mcp_dispatch_and_vfx_docs_mirrored() -> None:
    # Mirrored VFX docs exist in repo
    inv_doc = ROOT / "docs" / "agents" / "rules" / "photoreal_vfx_invariants.md"
    skill_doc = ROOT / "docs" / "agents" / "skills" / "celstudio-photoreal-vfx" / "SKILL.md"
    assert inv_doc.is_file() and inv_doc.stat().st_size > 200
    assert skill_doc.is_file() and skill_doc.stat().st_size > 200

    # MCP compact profile exposes exactly 6 tools (incl. motion_anchor) while dispatching new tools
    old_prof = os.environ.get("STUDIO_MCP_PROFILE")
    try:
        os.environ["STUDIO_MCP_PROFILE"] = "compact"
        tools_c = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
        assert len(tools_c) == 11
        assert "motion_anchor" in {t["name"] for t in tools_c}
        assert "character_studio" in {t["name"] for t in tools_c}
        assert "photo_montage" in {t["name"] for t in tools_c}
        assert "motion_pack" in {t["name"] for t in tools_c}
        assert "hero_3d_asset" in {t["name"] for t in tools_c}

        resp = mcp_server.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "studio_preflight", "arguments": {"minFreeGb": 0.01}}}
        )
        assert "error" not in resp
        payload = json.loads(resp["result"]["content"][0]["text"])
        assert payload["ok"] is True

        os.environ["STUDIO_MCP_PROFILE"] = "full"
        tools_f = mcp_server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})["result"]["tools"]
        full_names = {t["name"] for t in tools_f}
        assert {"studio_preflight", "qa_rendered_video", "draft_film_variants"} <= full_names
    finally:
        if old_prof is None:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
        else:
            os.environ["STUDIO_MCP_PROFILE"] = old_prof

    print("[PASS] test_mcp_dispatch_and_vfx_docs_mirrored")


if __name__ == "__main__":
    os.chdir(ROOT)
    test_preflight_report_and_disk_threshold()
    test_render_qa_detects_clean_vs_defective_videos()
    test_draft_pipeline_end_to_end_and_resume()
    test_mcp_dispatch_and_vfx_docs_mirrored()
    print("\nALL HANDS-OFF STUDIO LOOP TESTS PASSED!")
