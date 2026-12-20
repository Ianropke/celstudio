#!/usr/bin/env python3
"""CelStudio v10.2 Verification Suite: Exponential Zoom Scaling, zoom_anchor_xy Pass-Through & 24-36f Narrative Defaults."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.preview import (
    _default_transition_ms,
    exp_scale,
    render_film_mp4,
    render_transition_frame,
)


def _quadrant_image(w: int = 240, h: int = 300) -> Image.Image:
    im = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(im)
    hw, hh = w // 2, h // 2
    d.rectangle((0, 0, hw - 1, hh - 1), fill=(220, 40, 40))      # top-left: red
    d.rectangle((hw, 0, w, hh - 1), fill=(40, 200, 60))          # top-right: green
    d.rectangle((0, hh, hw - 1, h), fill=(40, 80, 230))          # bottom-left: blue
    d.rectangle((hw, hh, w, h), fill=(240, 210, 40))             # bottom-right: yellow
    return im


def test_exp_scale_symmetry():
    assert math.isclose(exp_scale(1.0, 3.0, 0.0), 1.0, rel_tol=1e-9)
    assert math.isclose(exp_scale(1.0, 3.0, 1.0), 3.0, rel_tol=1e-9)
    assert math.isclose(exp_scale(1.0, 3.0, 0.5), math.sqrt(3.0), rel_tol=1e-9)
    # Clamping bounds
    assert math.isclose(exp_scale(1.0, 3.0, -0.5), 1.0, rel_tol=1e-9)
    assert math.isclose(exp_scale(1.0, 3.0, 1.5), 3.0, rel_tol=1e-9)

    def smoothstep(x: float) -> float:
        x = max(0.0, min(1.0, x))
        return x * x * (3.0 - 2.0 * x)

    # Verify perceived log-scale velocity is symmetric between frame 6 and frame 18 of a 24-frame zoom
    n = 24
    exp_vals = [exp_scale(1.0, 3.0, smoothstep(i / n)) for i in range(n + 1)]
    log_step_6 = math.log(exp_vals[6] / exp_vals[5])
    log_step_18 = math.log(exp_vals[19] / exp_vals[18])
    exp_ratio = log_step_6 / log_step_18
    assert 0.85 <= exp_ratio <= 1.18, f"Expected symmetric exponential log velocity ratio near 1.0, got {exp_ratio:.3f}"

    # Contrast against linear interpolation (front-loaded speed bias)
    lin_vals = [1.0 + 2.0 * smoothstep(i / n) for i in range(n + 1)]
    lin_ratio = math.log(lin_vals[6] / lin_vals[5]) / math.log(lin_vals[19] / lin_vals[18])
    assert abs(exp_ratio - 1.0) < abs(lin_ratio - 1.0), f"Exponential ({exp_ratio:.3f}) should beat linear ({lin_ratio:.3f})"
    print(f"[PASS] exp_scale midpoint & perceived velocity symmetry (exp_ratio={exp_ratio:.3f} vs lin_ratio={lin_ratio:.3f})")


def test_default_transition_durations_24fps():
    narrative = (
        "window-zoom-cut",
        "cutaway-zoom-dive",
        "motivated-zoom",
        "motivated_zoom",
        "motivated_window_zoom",
        "brow-match-zoom",
        "zoom-through",
        "editorial-zoom-dissolve",
        "dawn-dissolve",
    )
    for tname in narrative:
        ms = _default_transition_ms(tname, fps=24)
        frames = ms * 24.0 / 1000.0
        assert 24.0 <= frames <= 36.0, f"{tname}: expected 24-36f @ 24 fps, got {frames:.2f}f ({ms:.1f}ms)"

    assert _default_transition_ms("cut", fps=24) == 0.0
    assert _default_transition_ms("video-bridge", fps=24) == 1200.0
    for legacy in ("wipeLeft", "watercolor-bleed", "snap-zoom", "fade"):
        assert _default_transition_ms(legacy, fps=24) == 420.0, f"Unexpected default change for {legacy}"
    print("[PASS] Narrative transition defaults are 24-36 frames @ 24 fps (legacy/video-bridge preserved)")


def test_zoom_anchor_xy_and_legacy_signature():
    im_a = _quadrant_image(240, 300)
    im_b = Image.new("RGB", (240, 300), (15, 25, 45))

    # Legacy 6-arg call must remain functional
    legacy_out = render_transition_frame(im_a, im_b, "window-zoom-cut", 0.35, 240, 300)
    assert legacy_out.size == (240, 300)

    # Explicit zoom_anchor_xy should steer crop into top-left (red) vs bottom-right (yellow)
    tl = render_transition_frame(im_a, im_b, "motivated-zoom", 0.40, 240, 300, zoom_anchor_xy=(0.15, 0.15))
    br = render_transition_frame(im_a, im_b, "motivated-zoom", 0.40, 240, 300, zoom_anchor_xy=(0.85, 0.85))
    tl_px = tl.getpixel((120, 150))
    br_px = br.getpixel((120, 150))
    assert tl_px[0] > 180 and tl_px[1] < 80, f"Expected red top-left anchor center, got {tl_px}"
    assert br_px[0] > 180 and br_px[1] > 170 and br_px[2] < 80, f"Expected yellow bottom-right anchor center, got {br_px}"

    # Verify zoom_anchor_in_xy affects landing side on asymmetric img_b
    im_b_quad = _quadrant_image(240, 300)
    in_tl = render_transition_frame(im_a, im_b_quad, "motivated-zoom", 0.70, 240, 300, zoom_anchor_in_xy=(0.15, 0.15))
    in_br = render_transition_frame(im_a, im_b_quad, "motivated-zoom", 0.70, 240, 300, zoom_anchor_in_xy=(0.85, 0.85))
    assert in_tl.getpixel((120, 150)) != in_br.getpixel((120, 150)), "Expected zoom_anchor_in_xy to shift incoming crop"

    # Also test other exponential zoom transitions return valid frames
    for tname in ("cutaway-zoom-dive", "brow-match-zoom", "zoom-through", "snap-zoom", "mango-pan-drop", "editorial-zoom-dissolve"):
        for u in (0.0, 0.25, 0.5, 0.75, 1.0):
            fr = render_transition_frame(im_a, im_b_quad, tname, u, 240, 300, zoom_anchor_xy=(0.3, 0.4), zoom_anchor_in_xy=(0.7, 0.6))
            assert fr.size == (240, 300), f"{tname} u={u}: unexpected size {fr.size}"
    print("[PASS] Legacy 6-arg signature, zoom_anchor_xy & zoom_anchor_in_xy verified across all zoom transitions")


def test_mcp_anchor_passthrough_and_e2e_render():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for sid, col in (("s_a", (30, 60, 120)), ("s_b", (180, 120, 40))):
            sdir = root / "scenes" / sid
            sdir.mkdir(parents=True, exist_ok=True)
            img_path = sdir / "bg.png"
            im = _quadrant_image(216, 270) if sid == "s_a" else Image.new("RGB", (216, 270), col)
            im.save(img_path)
            sc = {
                "id": sid,
                "name": sid,
                "width": 216,
                "height": 270,
                "fps": 24,
                "durationMs": 2000,
                "layers": [
                    {
                        "id": "bg",
                        "type": "image",
                        "file": f"scenes/{sid}/bg.png",
                        "width": 216,
                        "height": 270,
                        "fit": "cover",
                    }
                ],
            }
            (sdir / "scene.json").write_text(json.dumps(sc), encoding="utf-8")

        env = {**os.environ, "CELSTUDIO_ROOT": str(root)}
        reqs = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "create_film",
                    "arguments": {
                        "filmId": "f_exp_test",
                        "aspect": "4:5",
                        "fps": 24,
                        "clips": [
                            {"id": "c1", "sceneId": "s_a", "durationMs": 1500, "transition": "cut", "transitionMs": 0},
                            {
                                "id": "c2",
                                "sceneId": "s_b",
                                "durationMs": 2200,
                                "transition": "motivated-zoom",
                                "zoom_anchor_xy": [0.22, 0.30],
                                "zoom_anchor_in_xy": [0.65, 0.45],
                            },
                        ],
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "update_film_clips",
                    "arguments": {
                        "filmId": "f_exp_test",
                        "fps": 24,
                        "clips": [
                            {"id": "c1", "sceneId": "s_a", "durationMs": 1500, "transition": "cut", "transitionMs": 0},
                            {
                                "id": "c2",
                                "sceneId": "s_b",
                                "durationMs": 2200,
                                "transition": "motivated-zoom",
                                "zoom_anchor_xy": [0.62, 0.44],
                                "zoom_anchor_in_xy": [0.50, 0.50],
                            },
                        ],
                    },
                },
            },
        ]
        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "mcp_server.py")],
            input="\n".join(json.dumps(r) for r in reqs) + "\n",
            capture_output=True,
            text=True,
            env=env,
            check=True,
            timeout=30,
        )
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        assert len(replies) == 2 and all("error" not in r for r in replies), f"MCP errors: {replies}"

        film_path = root / "films" / "f_exp_test" / "film.json"
        film_doc = json.loads(film_path.read_text(encoding="utf-8"))
        c2 = film_doc["clips"][1]
        assert c2.get("zoom_anchor_xy") == [0.62, 0.44], f"zoom_anchor_xy lost: {c2}"
        assert c2.get("zoom_anchor_in_xy") == [0.50, 0.50], f"zoom_anchor_in_xy lost: {c2}"

        # End-to-end 24 fps MP4 render using default narrative duration (30f = 1250 ms)
        film_doc["width"], film_doc["height"] = 216, 270
        film_doc["clips"][1]["transitionMs"] = 0  # exercise default_transition_ms path
        out_mp4 = root / "exp_out.mp4"
        res = render_film_mp4(str(root), film_doc, str(out_mp4), workers=1, hw_accel=False, gpu_accel=False, fps=24)
        assert res["ok"] and out_mp4.exists() and out_mp4.stat().st_size > 2000
        assert res["fps"] == 24
    print("[PASS] MCP create_film/update_film_clips anchor pass-through & hermetic 24 fps MP4 render")


if __name__ == "__main__":
    test_exp_scale_symmetry()
    test_default_transition_durations_24fps()
    test_zoom_anchor_xy_and_legacy_signature()
    test_mcp_anchor_passthrough_and_e2e_render()
    print("ALL v10.2 EXPONENTIAL TRANSITION TESTS PASSED.")
