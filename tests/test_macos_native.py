"""Portable Linux/FFmpeg encoder fallback tests + native macOS Apple Silicon tests (@pytest.mark.macos_only)."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine import blender_bridge, comic_export, depth_matte, gpu_compositor, neural_depth, preview

try:
    import pytest

    _MACOS_ONLY = pytest.mark.macos_only
except Exception:  # pragma: no cover - allows standalone execution via scripts/run_tests.py without pytest
    pytest = None  # type: ignore[assignment]

    def _MACOS_ONLY(fn):  # type: ignore[no-redef]
        return fn


def test_portable_videotoolbox_fallback_encodes_on_non_macos() -> None:
    """Verificér at blender_bridge, preview og comic_export falder rent tilbage til libx264 uden VideoToolbox."""
    orig_vt = blender_bridge._has_videotoolbox
    try:
        blender_bridge._has_videotoolbox = lambda: False
        with tempfile.TemporaryDirectory(prefix="cel_fb_") as td:
            fdir = Path(td) / "frames"
            fdir.mkdir()
            for i in range(1, 5):
                Image.new("RGB", (160, 90), (24 + i * 10, 48, 86)).save(fdir / f"frame_{i:04d}.png")
            out_mp4 = Path(td) / "master_fb.mp4"
            res = blender_bridge._encode_sequence_ffmpeg(
                fdir, out_mp4, fps=24, render_profile="master"
            )
            assert res.exists() and res.stat().st_size > 1000
    finally:
        blender_bridge._has_videotoolbox = orig_vt

    # Non-darwin må altid returnere False fra _has_videotoolbox()
    if sys.platform != "darwin":
        assert preview._has_videotoolbox() is False
        assert comic_export._has_videotoolbox() is False


@_MACOS_ONLY
def test_macos_native_videotoolbox_and_swift_helpers() -> None:
    if sys.platform != "darwin":
        if pytest is not None:
            pytest.skip("Kræver macOS Apple Silicon")
        return
    assert preview._has_videotoolbox() is True, "Forventede h264_videotoolbox på macOS FFmpeg"
    # Swift helpers (hvis kompileret i lokal runtime/CI)
    root = str(Path(__file__).resolve().parent.parent)
    if os.path.exists(os.path.join(root, "bin", "metal_compositor")):
        info = gpu_compositor.get_metal_info(root)
        assert isinstance(info, dict)
    if os.path.exists(os.path.join(root, "bin", "depth_anything")) and neural_depth.find_depth_model(root):
        with tempfile.TemporaryDirectory(prefix="cel_coreml_") as td:
            src = os.path.join(td, "in.png")
            out = os.path.join(td, "depth.png")
            Image.new("RGB", (256, 256), (40, 80, 140)).save(src)
            dres = neural_depth.estimate_depth_map(src, out, root=root)
            assert dres["backend"] == "coreml_depth_anything_v2"
    if os.path.exists(depth_matte.VISION_BIN):
        assert os.access(depth_matte.VISION_BIN, os.X_OK)


if __name__ == "__main__":
    test_portable_videotoolbox_fallback_encodes_on_non_macos()
    if sys.platform == "darwin":
        test_macos_native_videotoolbox_and_swift_helpers()
    print("[PASS] test_macos_native.py")
