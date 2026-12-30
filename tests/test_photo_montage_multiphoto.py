"""Regression tests for multi-photo depth_parallax_25d rendering and depthBackend reporting."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from engine import photo_montage


def test_depth_parallax_25d_cycles_all_photos_and_reports_depth_backend() -> None:
    with tempfile.TemporaryDirectory() as td:
        d = Path(td).resolve()
        colors = [(220, 40, 40), (40, 200, 60), (40, 90, 230)]
        paths = []
        for idx, rgb in enumerate(colors):
            p = d / f"p{idx}.png"
            Image.new("RGB", (240, 320), rgb).save(p)
            paths.append(p)

        def _fake_slice(image_path: str, out_dir: str, mode: str = "foreground", use_neural_depth: bool = False, depth_map_path: str | None = None) -> dict:
            od = Path(out_dir)
            od.mkdir(parents=True, exist_ok=True)
            with Image.open(image_path) as im:
                bg = im.convert("RGBA")
            bg_p = od / "layer_bg.png"
            bg.save(bg_p)
            return {
                "ok": True,
                "backend": "fake_vision",
                "depthBackend": "coreml_depth_anything_v2" if use_neural_depth else None,
                "layerBg": str(bg_p),
                "layerFg": "",
                "layers": {"background": str(bg_p)},
            }

        with mock.patch.object(photo_montage, "slice_photo_depth_layers", side_effect=_fake_slice):
            meta, sheet = photo_montage.render_photo_montage(
                paths,
                mode="depth_parallax_25d",
                duration_sec=1.5,
                fps=10,
                width=240,
                height=320,
                render_profile="proxy",
            )

        assert meta["photoCount"] == 3
        assert meta["depthBackend"] == "coreml_depth_anything_v2"
        assert meta["backendUsed"] == "coreml_depth_25d"

        # Contact sheet has 3 cells (start, middle, end) across sheet width
        arr = np.asarray(sheet, dtype=np.float32)
        h, w, _ = arr.shape
        cw = w // 3
        means = [
            arr[int(h * 0.25) : int(h * 0.85), c * cw + 20 : (c + 1) * cw - 20].mean(axis=(0, 1))
            for c in range(3)
        ]
        # Each sampled cell must match its distinct dominant color channel (R, G, B)
        assert means[0][0] > means[0][1] + 80 and means[0][0] > means[0][2] + 80, f"cell 0={means[0]}"
        assert means[1][1] > means[1][0] + 80 and means[1][1] > means[1][2] + 80, f"cell 1={means[1]}"
        assert means[2][2] > means[2][0] + 80 and means[2][2] > means[2][1] + 80, f"cell 2={means[2]}"


if __name__ == "__main__":
    test_depth_parallax_25d_cycles_all_photos_and_reports_depth_backend()
    print("[PASS] test_photo_montage_multiphoto.py")
