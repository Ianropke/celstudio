"""Red-green parity tests for MotionPack 2.0: Chrome default, geometry parity, and selectable fonts."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.motion_pack import (
    MOTION_PACK_PRESETS,
    compile_motion_pack_html,
    mcp_motion_pack,
    render_motion_pack_sequence,
)
from engine.web_overlay import find_chrome_bin


def _alpha_iou(img_a, img_b, thresh: int = 24) -> float:
    aa = np.asarray(img_a.convert("RGBA"))[:, :, 3] >= thresh
    ab = np.asarray(img_b.convert("RGBA"))[:, :, 3] >= thresh
    union = int(np.sum(aa | ab))
    if union == 0:
        return 1.0
    return float(np.sum(aa & ab)) / float(union)


def test_motion_pack_mcp_defaults_to_chrome_when_available() -> None:
    if not find_chrome_bin():
        print("[SKIP] test_motion_pack_mcp_defaults_to_chrome_when_available (no Chrome)")
        return
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        old_lib = os.environ.get("STUDIO_LIBRARY_DIR")
        os.environ["STUDIO_LIBRARY_DIR"] = str(tmp_path / "lib")
        try:
            env, sheet = mcp_motion_pack({
                "action": "preview",
                "packId": "wedding_handdrawn_frame",
                "width": 270,
                "height": 480,
                "durationMs": 2000,
                "libraryRoot": str(tmp_path / "lib"),
            })
            assert env["ok"] is True
            assert env["data"]["backend"] == "chrome_cdp", f"Expected chrome_cdp default, got {env['data']['backend']} ({env['data'].get('fallbackReason')})"
            assert sheet is not None
        finally:
            if old_lib is None:
                os.environ.pop("STUDIO_LIBRARY_DIR", None)
            else:
                os.environ["STUDIO_LIBRARY_DIR"] = old_lib
    print("[PASS] test_motion_pack_mcp_defaults_to_chrome_when_available")


def test_motion_pack_font_family_changes_rendered_pixels() -> None:
    base_layers = [
        {"id": "t1", "type": "kinetic_type", "inMs": 0, "props": {"text": "FOREVER LOVE", "color": "#FFFFFF", "fontSize": 64, "yNorm": 0.5}},
    ]
    p_serif = {"id": "f_serif", "name": "Serif", "aspect": "9:16", "defaultDurationMs": 1000, "layers": [{**base_layers[0], "props": {**base_layers[0]["props"], "fontFamily": "baskerville_bold"}}]}
    p_sans = {"id": "f_sans", "name": "Sans", "aspect": "9:16", "defaultDurationMs": 1000, "layers": [{**base_layers[0], "props": {**base_layers[0]["props"], "fontFamily": "futura_bold"}}]}

    r_serif = render_motion_pack_sequence(p_serif, width=360, height=640, fps=24, duration_ms=1000, frame_indices=[12], prefer_chrome=False)
    r_sans = render_motion_pack_sequence(p_sans, width=360, height=640, fps=24, duration_ms=1000, frame_indices=[12], prefer_chrome=False)

    a_serif = np.asarray(r_serif["frames"][12].convert("RGBA"), dtype=np.float32)
    a_sans = np.asarray(r_sans["frames"][12].convert("RGBA"), dtype=np.float32)
    mean_diff = float(np.mean(np.abs(a_serif - a_sans)))
    assert mean_diff > 0.5, f"fontFamily had negligible effect in software renderer: mean_diff={mean_diff}"

    html_serif = compile_motion_pack_html(p_serif)
    assert "Baskerville" in html_serif
    print("[PASS] test_motion_pack_font_family_changes_rendered_pixels")


def test_motion_pack_chrome_and_software_geometry_parity() -> None:
    if not find_chrome_bin():
        print("[SKIP] test_motion_pack_chrome_and_software_geometry_parity (no Chrome)")
        return
    pack = {
        "id": "parity_arch",
        "name": "Parity Arch",
        "aspect": "9:16",
        "defaultDurationMs": 2000,
        "layers": [
            {"id": "arch", "type": "svg_path", "inMs": 0, "props": {"color": "#FFFFFF", "strokeWidth": 16, "shape": "arch"}},
            {"id": "m", "type": "mask", "inMs": 0, "props": {"shape": "radial_open"}},
        ],
    }
    res_sw = render_motion_pack_sequence(pack, width=270, height=480, fps=24, duration_ms=2000, frame_indices=[36], prefer_chrome=False)
    res_ch = render_motion_pack_sequence(pack, width=270, height=480, fps=24, duration_ms=2000, frame_indices=[36], prefer_chrome=True)
    assert res_ch["backend"] == "chrome_cdp"
    assert res_sw["backend"] == "software_compositor"

    iou = _alpha_iou(res_sw["frames"][36], res_ch["frames"][36], thresh=24)
    assert iou >= 0.55, f"Chrome vs software arch silhouette IoU too low: {iou:.3f}"

    ch_arr = np.asarray(res_ch["frames"][36].convert("RGBA"))
    assert ch_arr[4, 4, 3] == 0

    html = compile_motion_pack_html(MOTION_PACK_PRESETS["music_shader_pulse"])
    assert "neon_rings" in html
    print(f"[PASS] test_motion_pack_chrome_and_software_geometry_parity (IoU={iou:.3f})")


if __name__ == "__main__":
    test_motion_pack_mcp_defaults_to_chrome_when_available()
    test_motion_pack_font_family_changes_rendered_pixels()
    test_motion_pack_chrome_and_software_geometry_parity()
    print("ALL MOTION_PACK PARITY TESTS PASSED")
