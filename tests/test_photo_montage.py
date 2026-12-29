"""Tests for CelStudio 2.5D & 3D Photo Montage Engine (photo_montage/1.0)."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server
from engine.blender_bridge import SUPPORTED_TEMPLATES
from engine.photo_montage import MONTAGE_SCHEMA_VERSION, render_photo_montage


def _make_photo(dst: Path, bg: tuple[int, int, int], accent: tuple[int, int, int]) -> Path:
    im = Image.new("RGB", (480, 640), bg)
    dr = ImageDraw.Draw(im)
    dr.ellipse((140, 120, 340, 320), fill=accent, outline=(22, 22, 24), width=4)
    dr.rectangle((120, 330, 360, 560), fill=(242, 236, 220), outline=(22, 22, 24), width=4)
    im.save(dst)
    return dst


def _make_portal_video(dst: Path, w: int = 360, h: int = 640, fps: int = 12, dur: float = 1.2) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=0x2a6f97:s={w}x{h}:r={fps}:d={dur}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "19", "-pix_fmt", "yuv420p",
            str(dst),
        ],
        check=True,
    )
    return dst


def test_blender_template_syntax_and_registration() -> None:
    assert "photo_montage_3d" in SUPPORTED_TEMPLATES
    script = ROOT / "scripts" / "blender_templates" / SUPPORTED_TEMPLATES["photo_montage_3d"]
    assert script.is_file()
    ast.parse(script.read_text(encoding="utf-8"))
    print("[PASS] test_blender_template_syntax_and_registration")


def test_all_three_montage_modes_and_batching() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        p1 = _make_photo(tp / "p1.png", (42, 62, 88), (235, 185, 70))
        p2 = _make_photo(tp / "p2.png", (76, 48, 62), (96, 200, 175))
        p3 = _make_photo(tp / "p3.png", (48, 72, 54), (220, 110, 92))
        portal_mp4 = _make_portal_video(tp / "portal.mp4")

        # 1) depth_parallax_25d
        d1, s1 = render_photo_montage([p1], mode="depth_parallax_25d", duration_sec=1.0, fps=12, width=360, height=640, render_profile="proxy")
        assert d1["schemaVersion"] == MONTAGE_SCHEMA_VERSION
        assert d1["mode"] == "depth_parallax_25d"
        assert d1["frameCount"] >= 10
        assert s1.size[0] >= 1000

        # 2) polaroid_wall with >60 frames to verify batching metadata
        out_wall = tp / "wall.mp4"
        d2, s2 = render_photo_montage(
            [p1, p2, p3],
            mode="polaroid_wall",
            captions=["København", "Aarhus", "Skagen"],
            duration_sec=5.0,
            fps=15,
            width=360,
            height=640,
            max_batch_frames=60,
            out_path=out_wall,
            render_profile="proxy",
        )
        assert d2["batches"] == 2
        assert out_wall.is_file() and out_wall.stat().st_size > 2000
        assert s2.size[0] >= 1000

        # 3) portal_zoom into real video
        out_port = tp / "portal_out.mp4"
        d3, s3 = render_photo_montage(
            [p1, p2],
            mode="portal_zoom",
            portal_video_path=portal_mp4,
            duration_sec=1.2,
            fps=12,
            width=360,
            height=640,
            out_path=out_port,
            render_profile="proxy",
        )
        assert out_port.is_file() and out_port.stat().st_size > 2000
        assert d3["seamDriftPx"] is not None
        assert s3.size[0] >= 1000
    print("[PASS] test_all_three_montage_modes_and_batching")


def test_mcp_photo_montage() -> None:
    with tempfile.TemporaryDirectory() as td:
        p1 = str(_make_photo(Path(td) / "a.png", (30, 40, 50), (240, 190, 80)))
        old_prof = os.environ.get("STUDIO_MCP_PROFILE")
        try:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
            tools = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
            assert "photo_montage" in {t["name"] for t in tools}

            r_pre = mcp_server.handle_request(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "photo_montage", "arguments": {"action": "presets"}}}
            )["result"]
            assert json.loads(r_pre["content"][0]["text"])["ok"] is True

            r_pv = mcp_server.handle_request(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "photo_montage", "arguments": {"action": "preview", "photoPaths": [p1], "mode": "polaroid_wall", "durationSec": 0.8, "width": 320, "height": 480}}}
            )["result"]
            assert json.loads(r_pv["content"][0]["text"])["ok"] is True
            assert len(r_pv["content"]) == 2 and r_pv["content"][1]["type"] == "image"
        finally:
            if old_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = old_prof
    print("[PASS] test_mcp_photo_montage")


if __name__ == "__main__":
    test_blender_template_syntax_and_registration()
    test_all_three_montage_modes_and_batching()
    test_mcp_photo_montage()
