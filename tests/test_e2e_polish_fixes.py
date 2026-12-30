"""Regression tests for PR 5 E2E polish fixes (design_critic dark-frame guard + music_kinetic slash)."""

from __future__ import annotations

import tempfile
from pathlib import Path

from PIL import Image

from engine.design_critic import run_design_critique
from engine.studio_fabric import get_style_pack
from engine.style_packs import build_style_pack_motion_spec


def test_design_critic_skips_dark_frame_for_contrast() -> None:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td).resolve()
        black_p = d / "black.png"
        bright_p = d / "bright.png"
        Image.new("RGB", (180, 320), (0, 0, 0)).save(black_p)
        Image.new("RGB", (180, 320), (245, 245, 245)).save(bright_p)

        report = run_design_critique(
            {
                "width": 1080,
                "height": 1920,
                "overlays": [{
                    "id": "ov1",
                    "text": "HELLO WORLD",
                    "start_sec": 0.0,
                    "end_sec": 3.0,
                    "font_size": 56,
                    "color": "#FFFFFF",
                    "box": [0.1, 0.7, 0.9, 0.9],
                }],
            },
            preview_frames=[black_p, bright_p],
        )
        assert report["frames_sampled"] == 2
        # White text measured against bright frame (245,245,245) must fail contrast (< 4.5:1)
        assert any(i["dimension"] == "legibility_360px" and "Kontrastforhold" in i["message"] for i in report["issues"]), report


def test_music_kinetic_slash_and_subtitle_scrim() -> None:
    pack = get_style_pack("music_kinetic")
    spec = build_style_pack_motion_spec(pack, title="T", subtitle="S")
    by_id = {lay["id"]: lay for lay in spec["layers"]}
    assert by_id["style_shape"]["opacity"] <= 0.6
    assert by_id["style_shape"]["props"]["strokeWidth"] <= 6
    assert by_id["style_subtitle"]["props"].get("bgColor")
    assert by_id["style_subtitle"]["props"].get("yNorm") == 0.68


if __name__ == "__main__":
    test_design_critic_skips_dark_frame_for_contrast()
    test_music_kinetic_slash_and_subtitle_scrim()
    print("[PASS] test_e2e_polish_fixes.py")
