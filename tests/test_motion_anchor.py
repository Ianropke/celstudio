"""Tests for Universal MotionAnchor & Live-Action Occlusion (motion_anchor/1.0) in CelStudio."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server
from engine.motion_anchor import build_motion_anchor, composite_anchored_layer
from engine.studio_fabric import (
    MOTION_ANCHOR_SCHEMA_VERSION,
    MotionAnchorStore,
    interpolate_motion_anchor_pose,
    resolve_library_uri,
    validate_motion_anchor,
)


def _make_moving_square_video(dst: Path, width: int = 320, height: int = 180, fps: int = 12, frames: int = 14) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cel_ma_src_") as td:
        for i in range(frames):
            im = Image.new("RGB", (width, height), (36, 48, 62))
            dr = ImageDraw.Draw(im)
            # Textured moving marker moving smoothly left -> right
            cx = 70 + i * 10
            cy = height // 2
            dr.rectangle([cx - 24, cy - 24, cx + 24, cy + 24], fill=(235, 195, 65), outline=(20, 20, 20), width=4)
            dr.line([cx - 16, cy - 16, cx + 16, cy + 16], fill=(180, 45, 35), width=4)
            dr.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], fill=(250, 250, 250))
            im.save(Path(td) / f"f_{i:04d}.png")
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(fps), "-i", str(Path(td) / "f_%04d.png"),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p",
                str(dst),
            ],
            check=True,
        )
    return dst


def test_motion_anchor_contract_store_and_uri_resolution() -> None:
    with tempfile.TemporaryDirectory() as td:
        lib_dir = Path(td) / "lib"
        store = MotionAnchorStore(lib_dir)
        doc = validate_motion_anchor({
            "id": "Hero Track 01",
            "source": {"videoPath": "/tmp/a.mp4", "width": 1080, "height": 1920, "fps": 30, "durationSec": 2.0},
            "tracking": {
                "mode": "planar",
                "fps": 12,
                "keyframes": [
                    {"tSec": 0.0, "x": 0.2, "y": 0.5, "scale": 1.0, "rotationDeg": 0.0, "confidence": 0.9},
                    {"tSec": 1.0, "x": 0.6, "y": 0.5, "scale": 1.2, "rotationDeg": 10.0, "confidence": 0.8},
                ],
            },
            "occlusion": {"mode": "person_matte"},
            "lightWrap": {"enabled": True, "strength": 0.2, "sigmaPx": 8.0},
        })
        assert doc["schemaVersion"] == MOTION_ANCHOR_SCHEMA_VERSION
        assert doc["id"] == "hero_track_01"
        assert doc["uri"] == "studio://motion_anchor/hero_track_01"

        mid = interpolate_motion_anchor_pose(doc, 0.5)
        assert abs(mid["x"] - 0.4) < 1e-4 and abs(mid["scale"] - 1.1) < 1e-4 and abs(mid["rotationDeg"] - 5.0) < 1e-3

        store.save(doc)
        loaded = store.load("studio://motion_anchor/hero_track_01", resolve_paths=True)
        assert loaded["id"] == "hero_track_01"
        resolved = resolve_library_uri("studio://motion_anchor/hero_track_01", library_root=lib_dir)
        assert resolved is not None and resolved.name == "anchor.json" and resolved.is_file()
        assert len(store.list_anchors()) == 1
        assert store.delete("hero_track_01") is True
        assert len(store.list_anchors()) == 0


def test_build_motion_anchor_point_planar_and_occlusion_composite() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        lib_dir = tp / "lib"
        vp = _make_moving_square_video(tp / "clip.mp4")

        # 1) Point + person_matte
        data_pt, sheet_pt = build_motion_anchor(
            vp,
            "pt_anchor",
            mode="point",
            x_norm=70 / 320.0,
            y_norm=0.5,
            occlusion_mode="person_matte",
            track_fps=12,
            max_frames=14,
            stride_frames=3,
            library_root=lib_dir,
        )
        anc = data_pt["anchor"]
        kfs = anc["tracking"]["keyframes"]
        assert len(kfs) >= 10
        assert kfs[-1]["x"] > kfs[0]["x"] + 0.15, f"Expected rightward motion, got {kfs[0]['x']} -> {kfs[-1]['x']}"
        assert Path(data_pt["previewSheetPath"]).is_file()
        assert sheet_pt.size[0] >= 1080 and sheet_pt.size[1] >= 180
        assert len(anc["occlusion"]["frameMap"]) >= 2

        # 2) Planar + person_and_depth
        data_pl, _ = build_motion_anchor(
            vp,
            "pl_anchor",
            mode="planar",
            p1_norm=(54 / 320.0, 0.5),
            p2_norm=(86 / 320.0, 0.5),
            occlusion_mode="person_and_depth",
            track_fps=12,
            max_frames=14,
            stride_frames=5,
            library_root=lib_dir,
        )
        assert data_pl["anchor"]["tracking"]["mode"] == "planar"
        assert len(data_pl["anchor"]["occlusion"]["depthMap"]) >= 2

        # 3) Explicit pixel verification of occlusion + light-wrap
        plate = Image.new("RGB", (200, 120), (20, 40, 180))  # pure blue plate
        overlay = Image.new("RGBA", (120, 60), (255, 0, 0, 255))  # bright red overlay
        m_dir = tp / "custom_matte"
        m_dir.mkdir(parents=True, exist_ok=True)
        m_arr = np.zeros((120, 200), dtype=np.uint8)
        m_arr[:, 100:] = 255  # right half occluded by foreground plate
        Image.fromarray(m_arr, mode="L").save(m_dir / "matte_0000.png")

        test_anc = validate_motion_anchor({
            "id": "occ_px",
            "source": {"videoPath": str(vp), "width": 200, "height": 120, "fps": 12, "durationSec": 1.0},
            "tracking": {"mode": "point", "fps": 12, "keyframes": [{"tSec": 0.0, "x": 0.5, "y": 0.5, "scale": 1.0, "rotationDeg": 0.0, "confidence": 1.0}]},
            "occlusion": {"mode": "person_matte", "featherPx": 0.0, "frameMap": {"0": str(m_dir / "matte_0000.png")}},
            "lightWrap": {"enabled": True, "strength": 0.15, "sigmaPx": 6.0, "matchLighting": False},
        })
        comp, metrics = composite_anchored_layer(plate, overlay, test_anc, 0.0)
        arr = np.asarray(comp, dtype=np.float32)
        left_px = arr[60, 75]   # overlay visible (red)
        right_px = arr[60, 125] # occluded by foreground plate (blue)
        assert left_px[0] > 200 and left_px[2] < 40, f"Expected red unoccluded pixel, got {left_px}"
        assert right_px[2] > 150 and right_px[0] < 40, f"Expected blue occluded pixel, got {right_px}"
        assert 0.35 <= metrics["occludedPixelRatio"] <= 0.65
        assert metrics["lightWrapApplied"] is True


def test_mcp_motion_anchor_roundtrip_default_profile() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        lib_dir = tp / "lib"
        vp = _make_moving_square_video(tp / "clip_mcp.mp4")
        old_prof = os.environ.get("STUDIO_MCP_PROFILE")
        old_lib = os.environ.get("STUDIO_LIBRARY_DIR")
        try:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
            os.environ["STUDIO_LIBRARY_DIR"] = str(lib_dir)
            listed = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
            assert "motion_anchor" in {t["name"] for t in listed}

            res_create = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {
                    "name": "motion_anchor",
                    "arguments": {
                        "action": "create",
                        "anchorId": "mcp_ma_1",
                        "videoPath": str(vp),
                        "xNorm": 70 / 320.0,
                        "yNorm": 0.5,
                        "occlusionMode": "person_matte",
                        "maxFrames": 10,
                        "strideFrames": 4,
                        "libraryRoot": str(lib_dir),
                    },
                },
            })["result"]
            assert any(c.get("type") == "image" for c in res_create["content"])
            env_c = json.loads(res_create["content"][0]["text"])
            assert env_c["ok"] is True and env_c["data"]["anchor"]["uri"] == "studio://motion_anchor/mcp_ma_1"

            res_prev = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {
                    "name": "motion_anchor",
                    "arguments": {
                        "action": "preview",
                        "anchorId": "mcp_ma_1",
                        "titleText": "LOCKED",
                        "libraryRoot": str(lib_dir),
                    },
                },
            })["result"]
            assert any(c.get("type") == "image" for c in res_prev["content"])
            assert json.loads(res_prev["content"][0]["text"])["ok"] is True

            res_list = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "motion_anchor", "arguments": {"action": "list", "libraryRoot": str(lib_dir)}},
            })["result"]
            assert json.loads(res_list["content"][0]["text"])["data"]["count"] == 1

            res_del = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "motion_anchor", "arguments": {"action": "delete", "anchorId": "mcp_ma_1", "libraryRoot": str(lib_dir)}},
            })["result"]
            assert json.loads(res_del["content"][0]["text"])["data"]["deleted"] is True
        finally:
            if old_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = old_prof
            if old_lib is None:
                os.environ.pop("STUDIO_LIBRARY_DIR", None)
            else:
                os.environ["STUDIO_LIBRARY_DIR"] = old_lib


if __name__ == "__main__":
    test_motion_anchor_contract_store_and_uri_resolution()
    print("[PASS] test_motion_anchor_contract_store_and_uri_resolution")
    test_build_motion_anchor_point_planar_and_occlusion_composite()
    print("[PASS] test_build_motion_anchor_point_planar_and_occlusion_composite")
    test_mcp_motion_anchor_roundtrip_default_profile()
    print("[PASS] test_mcp_motion_anchor_roundtrip_default_profile")
    print("ALL MOTION ANCHOR TESTS PASSED")
