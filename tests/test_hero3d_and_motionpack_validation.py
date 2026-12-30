"""Regression tests for hero_3d_catalog auto-Blender default and kinetic_type validation."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest import mock

from PIL import Image

from engine import hero_3d_catalog
from engine.studio_fabric import validate_motion_pack


def test_hero_3d_auto_uses_blender_when_installed() -> None:
    with tempfile.TemporaryDirectory() as td:
        fdir = Path(td) / "frames"
        fdir.mkdir(parents=True)
        for i in range(1, 4):
            Image.new("RGBA", (64, 64), (200, 180, 120, 255)).save(fdir / f"frame_{i:04d}.png")

        calls: list[dict] = []

        def _fake_render(*args, **kwargs):
            calls.append({"args": args, "kwargs": kwargs})
            return {"framesDir": str(fdir), "framePaths": [str(fdir / f"frame_{i:04d}.png") for i in range(1, 4)]}

        with mock.patch.object(hero_3d_catalog, "find_blender_binary", return_value="/usr/bin/blender"), mock.patch.object(
            hero_3d_catalog, "render_blender_clip", side_effect=_fake_render
        ):
            meta, _sheet = hero_3d_catalog.render_hero_3d_asset(
                "hero_3d_typography_lit",
                width=128,
                height=128,
                duration_sec=0.3,
                fps=10,
                render_profile="proxy",
            )
            assert meta["isFallback"] is False
            assert len(calls) == 1

            # Explicit use_blender=False still forces software fallback
            calls.clear()
            sw_meta, _sw_sheet = hero_3d_catalog.render_hero_3d_asset(
                "hero_3d_typography_lit",
                width=128,
                height=128,
                duration_sec=0.3,
                fps=10,
                render_profile="proxy",
                use_blender=False,
            )
            assert sw_meta["isFallback"] is True
            assert len(calls) == 0


def test_validate_motion_pack_requires_kinetic_type_props_text() -> None:
    # Missing props.text
    try:
        validate_motion_pack({
            "id": "bad_pack_1",
            "layers": [{"id": "t1", "type": "kinetic_type", "props": {}}],
        })
        raise AssertionError("Expected ValueError for missing props.text")
    except ValueError as exc:
        assert "props.text" in str(exc)

    # Top-level text (wrong nesting) must also fail
    try:
        validate_motion_pack({
            "id": "bad_pack_2",
            "layers": [{"id": "t2", "type": "kinetic_type", "text": "HELLO", "props": {}}],
        })
        raise AssertionError("Expected ValueError for top-level text without props.text")
    except ValueError as exc:
        assert "props.text" in str(exc)

    # Whitespace-only props.text must fail
    try:
        validate_motion_pack({
            "id": "bad_pack_3",
            "layers": [{"id": "t3", "type": "kinetic_type", "props": {"text": "   "}}],
        })
        raise AssertionError("Expected ValueError for blank props.text")
    except ValueError as exc:
        assert "props.text" in str(exc)

    # Valid props.text passes
    ok = validate_motion_pack({
        "id": "good_pack",
        "layers": [{"id": "t_ok", "type": "kinetic_type", "props": {"text": "HELLO"}}],
    })
    assert ok["layers"][0]["props"]["text"] == "HELLO"


if __name__ == "__main__":
    test_hero_3d_auto_uses_blender_when_installed()
    test_validate_motion_pack_requires_kinetic_type_props_text()
    print("[PASS] test_hero3d_and_motionpack_validation.py")
