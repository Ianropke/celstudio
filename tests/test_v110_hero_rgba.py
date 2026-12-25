#!/usr/bin/env python3
"""CelStudio v11.0 Milestone 5 Tests: Native RGBA Cutouts via Gemini (opt-in) & Direct Plane Integration.

Tests:
1. validate_transparent_rgba correctly distinguishes true RGBA (alpha==0) from opaque RGB.
2. Offline fallback without GEMINI_API_KEY / GOOGLE_API_KEY produces deterministic RGBA PNG cutout,
   preserves SHA-256 cache key (cache hit on repeat), and enforces max_transforms budget cap.
3. Mocked Gemini API responses:
   - Native RGBA PNG response -> nativeRgba=True, isFallback=False, alpha==0 preserved.
   - Opaque RGB response -> automatically routes through local BiRefNet/matting fallback & marks isFallback=True.
4. Direct RGBA plane insertion into cutout_world and pip_stack layouts inside universal_ig_2026 safe zone.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.hero_transform import (  # noqa: E402
    GEMINI_CUTOUT_MODEL,
    GeminiImageProvider,
    resolve_hero_transforms,
    transform_hero_image,
    validate_transparent_rgba,
)
from engine.layouts import compile_shot_layers  # noqa: E402


def _make_rgba_sticker() -> bytes:
    im = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((48, 48, 208, 208), fill=(255, 60, 90, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_opaque_rgb_png() -> bytes:
    im = Image.new("RGB", (256, 256), (30, 80, 190))
    d = ImageDraw.Draw(im)
    d.ellipse((64, 64, 192, 192), fill=(230, 50, 50))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _fake_urlopen_response(png_bytes: bytes):
    payload = {
        "candidates": [
            {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png_bytes).decode("ascii")}}]}}
        ]
    }
    resp = mock.MagicMock()
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    return resp


def test_rgba_validation_and_offline_fallback_and_budget():
    rgba_im = Image.open(io.BytesIO(_make_rgba_sticker()))
    rgb_im = Image.open(io.BytesIO(_make_opaque_rgb_png()))
    assert validate_transparent_rgba(rgba_im)["valid"] is True
    assert validate_transparent_rgba(rgb_im)["valid"] is False

    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "src.png"
        src.write_bytes(_make_opaque_rgb_png())
        # Ensure offline behavior when no Gemini keys exist
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GOOGLE_API_KEY", None)
            assert GeminiImageProvider().is_available() is False
            r1 = transform_hero_image(
                src, "retro boombox sticker", cache_dir=td, provider="gemini",
                params={"transparent_cutout": True, "quality": "fast"}, allow_fallback=True,
            )
            assert r1["ok"] and r1["isFallback"] is True and r1["actualProvider"] == "local"
            assert not r1["cacheHit"]
            out_im = Image.open(r1["outputPath"])
            assert out_im.mode == "RGBA"
            assert validate_transparent_rgba(out_im)["valid"] is True

            # Cache hit on repeat
            r2 = transform_hero_image(
                src, "retro boombox sticker", cache_dir=td, provider="gemini",
                params={"transparent_cutout": True, "quality": "fast"}, allow_fallback=True,
            )
            assert r2["cacheHit"] is True and r2["cacheKey"] == r1["cacheKey"]

            # Budget cap enforcement
            try:
                resolve_hero_transforms(
                    [{"source_image": str(src), "prompt": f"p{i}"} for i in range(4)],
                    cache_dir=td,
                    max_transforms=2,
                )
                raise AssertionError("Expected budget ValueError")
            except ValueError:
                pass
    print("[PASS] 1. RGBA validation, offline fallback (0 API key), SHA-256 cache & budget cap")


def test_gemini_native_rgba_and_opaque_fallback():
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "src.png"
        src.write_bytes(_make_opaque_rgb_png())
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test_dummy_key"}):
            # Case A: Model returns native RGBA PNG
            with mock.patch("urllib.request.urlopen", return_value=_fake_urlopen_response(_make_rgba_sticker())):
                ra = transform_hero_image(
                    src, "neon lightning bolt", cache_dir=td, provider="gemini",
                    params={"transparent_cutout": True},
                )
                assert ra["ok"] and not ra["isFallback"]
                assert ra["details"]["model"] == GEMINI_CUTOUT_MODEL
                assert ra["details"]["nativeRgba"] is True
                assert validate_transparent_rgba(Image.open(ra["outputPath"]))["valid"] is True

            # Case B: Model returns opaque RGB -> auto local matting fallback + isFallback=True
            with mock.patch("urllib.request.urlopen", return_value=_fake_urlopen_response(_make_opaque_rgb_png())):
                rb = transform_hero_image(
                    src, "opaque fallback test", cache_dir=td, provider="gemini",
                    params={"transparent_cutout": True, "fallback_matting_quality": "fast"},
                )
                assert rb["ok"] and rb["isFallback"] is True
                assert rb["details"]["nativeRgba"] is False
                assert validate_transparent_rgba(Image.open(rb["outputPath"]))["valid"] is True
    print("[PASS] 2. Gemini gemini-nano-banana-3 native RGBA + opaque-RGB auto-matting fallback")


def test_direct_rgba_plane_integration_in_layouts():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        base_img = root / "base.png"
        base_img.write_bytes(_make_opaque_rgb_png())
        cutout_img = root / "sticker.png"
        cutout_img.write_bytes(_make_rgba_sticker())

        for ltype in ("cutout_world", "pip_stack", "collage_zine"):
            spec = {
                "index": 0,
                "energy_tier": "peak",
                "layout": {"type": ltype, "rgba_cutouts": [{"id": "prop_01", "path": str(cutout_img), "parallax": 1.12}]},
                "images": [str(base_img)],
                "beat_start_sec": 0.0,
                "beat_end_sec": 2.0,
                "needs_subject_planes": False,
            }
            layers, _ = compile_shot_layers(spec, 1080, 1920, 2000, assets_dir=root / f"a_{ltype}", root=root)
            prop_layers = [l for l in layers if l.get("id") == "prop_01"]
            assert len(prop_layers) == 1, f"RGBA cutout plane missing in {ltype}"
            assert prop_layers[0]["parallax"] == 1.12
            # Verify copied asset retains RGBA transparency
            copied = Image.open(root / f"a_{ltype}" / prop_layers[0]["file"])
            assert copied.mode == "RGBA" and validate_transparent_rgba(copied)["valid"] is True
    print("[PASS] 3. Direct RGBA plane insertion in cutout_world, pip_stack & collage_zine")


if __name__ == "__main__":
    test_rgba_validation_and_offline_fallback_and_budget()
    test_gemini_native_rgba_and_opaque_fallback()
    test_direct_rgba_plane_integration_in_layouts()
    print("\nALL CELSTUDIO v11.0 HERO RGBA CUTOUT TESTS PASSED!")
