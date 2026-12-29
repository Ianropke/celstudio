"""Regression tests for CelStudio PR 2: Blender templates, hero_3d_catalog, photo_montage depth layers & character occlusion."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import character_engine, hero_3d_catalog, photo_montage  # noqa: E402
from engine.blender_bridge import SUPPORTED_TEMPLATES  # noqa: E402

NEW_TEMPLATES = (
    "photo_montage_3d",
    "hero_3d_typography_lit",
    "audio_reactive_sculpture",
    "transition_3d_prism",
    "glass_refraction_card",
    "floating_emblem_badge",
)


def test_all_six_blender_templates_frame04d_metal_and_cycles() -> None:
    for tid in NEW_TEMPLATES:
        src = (ROOT / "scripts" / "blender_templates" / SUPPORTED_TEMPLATES[tid]).read_text(encoding="utf-8")
        assert "frame_{fi:04d}.png" in src, f"{tid} missing frame_{{fi:04d}}.png"
        assert "frame_{fi:06d}.png" not in src, f"{tid} still uses frame_{{fi:06d}}.png"
        assert 'compute_device_type = "METAL"' in src, f"{tid} missing Metal setup"
        assert '"CYCLES"' in src, f"{tid} missing CYCLES branch"


def test_hero_3d_catalog_blender_kwargs_and_software_out_path() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        frames_dir = tp / "b_frames"
        frames_dir.mkdir()
        for i in range(1, 5):
            Image.new("RGBA", (64, 64), (20, 140, 220, 200)).save(frames_dir / f"frame_{i:04d}.png")
        fake_mp4 = tp / "hero.mp4"
        fake_mp4.write_bytes(b"mp4")

        captured: dict = {}

        def _fake_render(*args, **kwargs):
            captured.update(kwargs)
            return {"framesDir": str(frames_dir), "videoPath": str(fake_mp4)}

        with mock.patch.object(hero_3d_catalog, "find_blender_binary", return_value="/usr/bin/blender"), mock.patch.object(
            hero_3d_catalog, "render_blender_clip", side_effect=_fake_render
        ):
            meta, _sheet = hero_3d_catalog.render_hero_3d_asset(
                "glass_refraction_card",
                width=128,
                height=128,
                fps=12,
                duration_sec=0.4,
                use_blender=True,
                out_path=fake_mp4,
            )
        assert captured.get("render_engine") == "CYCLES", captured
        assert len(meta["framePaths"]) == 4 and meta["outPath"] == str(fake_mp4)

        # Software fallback with out_path must actually encode a video file
        sw_mp4 = tp / "sw_hero.mp4"
        sw_meta, _ = hero_3d_catalog.render_hero_3d_asset(
            "hero_3d_typography_lit",
            width=128,
            height=128,
            fps=12,
            duration_sec=0.4,
            use_blender=False,
            out_path=sw_mp4,
        )
        assert sw_mp4.is_file() and sw_mp4.stat().st_size > 100
        assert sw_meta["outPath"] == str(sw_mp4.resolve())
        assert sw_meta["batches"] == 1


def test_photo_montage_depth_parallax_uses_layer_bg_and_fg() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        # Original blue photo
        blue_p = tp / "orig_blue.png"
        Image.new("RGB", (128, 128), (0, 0, 220)).save(blue_p)
        # Sliced red bg & green opaque fg
        bg_p = tp / "bg_red.png"
        fg_p = tp / "fg_green.png"
        Image.new("RGBA", (128, 128), (220, 0, 0, 255)).save(bg_p)
        Image.new("RGBA", (128, 128), (0, 220, 0, 255)).save(fg_p)

        with mock.patch.object(
            photo_montage,
            "slice_photo_depth_layers",
            return_value={"layerBg": str(bg_p), "layerFg": str(fg_p)},
        ):
            frames_dir = tp / "frames"
            meta, _sheet = photo_montage.render_photo_montage(
                [str(blue_p)],
                mode="depth_parallax_25d",
                width=128,
                height=128,
                fps=12,
                duration_sec=0.5,
                out_dir=frames_dir,
            )
        f0 = Path(sorted(frames_dir.glob("f_*.png"))[0])
        px = np.asarray(Image.open(f0).convert("RGB"))[64, 64]
        assert int(px[1]) > 180 and int(px[2]) < 40, f"Expected composited green fg layer, got {px}"
        assert meta["batches"] == 1

        # Blender backend must request keep_rgba_frames=True and read framesDir/videoPath
        b_dir = tp / "b_montage"
        b_dir.mkdir()
        for i in range(1, 4):
            Image.new("RGB", (128, 128), (200, 100, 50)).save(b_dir / f"frame_{i:04d}.png")
        b_mp4 = tp / "montage.mp4"
        b_mp4.write_bytes(b"mp4")
        captured: dict = {}

        def _fake_blender(*args, **kwargs):
            captured.update(kwargs)
            return {"framesDir": str(b_dir), "videoPath": str(b_mp4)}

        with mock.patch.object(photo_montage, "find_blender_binary", return_value="/usr/bin/blender"), mock.patch.object(
            photo_montage, "render_blender_clip", side_effect=_fake_blender
        ):
            bm, _ = photo_montage.render_photo_montage(
                [str(blue_p)],
                mode="polaroid_wall",
                backend="blender",
                width=128,
                height=128,
                fps=12,
                duration_sec=0.5,
                out_path=b_mp4,
            )
        assert captured.get("keep_rgba_frames") is True
        assert bm["outPath"] == str(b_mp4)


def test_character_engine_reads_occluded_pixel_ratio() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        lib_dir = tp / "lib"
        ref_p = tp / "ref.png"
        Image.new("RGB", (128, 160), (220, 180, 150)).save(ref_p)
        created, _ = character_engine.create_character_from_photos(
            "occ_char", [str(ref_p)], library_root=lib_dir
        )
        bg_mp4 = tp / "bg.mp4"
        import subprocess

        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=black:s=160x160:d=0.6:r=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(bg_mp4),
            ],
            check=True,
        )
        with mock.patch.object(
            character_engine,
            "composite_anchored_layer",
            return_value=(Image.new("RGB", (160, 160), (10, 10, 10)), {"occludedPixelRatio": 0.72}),
        ), mock.patch.object(
            character_engine,
            "MotionAnchorStore",
        ) as mock_store_cls:
            mock_store_cls.return_value.load.return_value = {"id": "a1", "tracking": {"fps": 10}, "lightWrap": {"matchLighting": True}}
            res, _ = character_engine.animate_character_clip(
                created["character"]["id"],
                background_video=str(bg_mp4),
                motion_anchor_id="a1",
                duration_sec=0.5,
                width=160,
                height=160,
                fps=10,
                library_root=lib_dir,
            )
        assert abs(res["meanOccludedRatio"] - 0.72) < 1e-2, res


if __name__ == "__main__":
    test_all_six_blender_templates_frame04d_metal_and_cycles()
    test_hero_3d_catalog_blender_kwargs_and_software_out_path()
    test_photo_montage_depth_parallax_uses_layer_bg_and_fg()
    test_character_engine_reads_occluded_pixel_ratio()
    print("[PASS] test_pr2_blender_montage_character")
