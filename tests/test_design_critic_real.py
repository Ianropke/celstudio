"""Red-green tests for Point 2: design_critic rejects empty/unknown input & evaluates real scene + rendered frames."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.design_critic import mcp_design_critic, run_design_critique
from engine.mcp_envelope import StudioToolError


def test_empty_and_unknown_input_fail_instead_of_100() -> None:
    for bad in ({}, {"foo": "bar"}, {"overlays": [], "segments": []}):
        raised = False
        try:
            res = run_design_critique(bad)
            raise AssertionError(f"Expected INVALID_ARGUMENTS for {bad}, got score={res.get('score')}")
        except StudioToolError as exc:
            assert exc.code == "INVALID_ARGUMENTS"
            raised = True
        assert raised

    env, _ = mcp_design_critic({"action": "critique", "targetSpec": {}})
    assert env["ok"] is False and env["error"]["code"] == "INVALID_ARGUMENTS"
    print("[PASS] test_empty_and_unknown_input_fail_instead_of_100")


def test_real_scene_and_rendered_frame_checks() -> None:
    with tempfile.TemporaryDirectory() as td:
        frame_p = Path(td) / "frame.png"
        # Bright white background frame so white text has ~1.0:1 contrast!
        im = Image.new("RGB", (360, 640), (245, 245, 245))
        ImageDraw.Draw(im).rectangle([0, 0, 360, 640], fill=(245, 245, 245))
        im.save(frame_p)

        scene_doc = {
            "id": "sc_test",
            "durationMs": 4000,
            "width": 1080,
            "height": 1920,
            "layers": [
                {
                    "id": "lbl_tiny_fast",
                    "type": "text",
                    "text": "Dette er en alt for lang tekst til et kort klip",
                    "inMs": 0,
                    "outMs": 600,
                    "fontSize": 22,  # 22 * (360/1080) = 7.3px < 12px
                    "color": "#FFFFFF",  # ~1.0:1 on white rendered frame!
                    "xNorm": 0.5,
                    "yNorm": 0.5,
                }
            ],
        }
        rep = run_design_critique(scene_doc, preview_frames=[frame_p], mobile_width=360)
        dims = {i["dimension"] for i in rep["issues"]}
        assert rep["score"] < 70.0, f"Expected low score for defective scene, got {rep['score']}"
        assert "legibility_360px" in dims, dims
        assert "reading_time" in dims, dims
        assert any("Kontrast" in i["message"] or "kontrast" in i["message"] for i in rep["issues"]), rep["issues"]
        assert len(rep["rfc6902_patches"]) >= 2
    print("[PASS] test_real_scene_and_rendered_frame_checks")


if __name__ == "__main__":
    test_empty_and_unknown_input_fail_instead_of_100()
    test_real_scene_and_rendered_frame_checks()
    print("ALL DESIGN_CRITIC REAL TESTS PASSED")
