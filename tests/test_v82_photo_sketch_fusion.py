"""Automated integration tests for CelStudio v8.2 Photo-Sketch Fusion capabilities."""

import json
import math
import os
import subprocess
import sys
import tempfile
import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.depth_matte import extract_ink_contours, slice_photo_depth_layers
from engine.mixed_media import track_video_planar
from engine.preview import SceneRenderer, render_transition_frame
from engine.sketch_fusion import (
    apply_paper_texture_overlay,
    apply_scrapbook_frame,
    apply_watercolor_bleed_mask,
    blend_rgba,
    draw_editorial_title_card,
    draw_ink_path_layer,
    stylize_photo_watercolor,
)
import mcp_server


def test_blend_masks_and_paper():
    base = Image.new("RGBA", (200, 200), (240, 220, 190, 255))
    ink = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(ink).rectangle((40, 40, 160, 160), fill=(120, 120, 120, 255))

    for mode in ("multiply", "soft_light", "overlay", "screen"):
        out = blend_rgba(base, ink, mode=mode)
        assert out.size == (200, 200) and out.mode == "RGBA"
    mult = blend_rgba(base, ink, mode="multiply")
    # Multiply darkens warm canvas inside the square
    assert mult.getpixel((100, 100))[0] < base.getpixel((100, 100))[0]

    # Torn & reveal watercolor masks
    photo = Image.new("RGBA", (240, 320), (80, 150, 200, 255))
    torn = apply_watercolor_bleed_mask(photo, mode="torn", border_inset=0.08, seed=11)
    assert torn.getpixel((2, 2))[3] == 0
    assert torn.getpixel((120, 160))[3] >= 240

    rev_early = apply_watercolor_bleed_mask(photo, progress=0.25, mode="reveal", seed=11)
    rev_late = apply_watercolor_bleed_mask(photo, progress=0.85, mode="reveal", seed=11)
    assert np.asarray(rev_late)[:, :, 3].mean() > np.asarray(rev_early)[:, :, 3].mean()

    textured = apply_paper_texture_overlay(base, paper_path=None, strength=0.25, mode="multiply")
    assert textured.size == (200, 200)

    # Watercolor-bleed transition
    im_a = Image.new("RGB", (240, 320), (200, 160, 120))
    im_b = Image.new("RGB", (240, 320), (40, 120, 210))
    mid_tr = render_transition_frame(im_a, im_b, "watercolor-bleed", 0.5, 240, 320)
    assert mid_tr.size == (240, 320)
    print("[PASS] v8.2 Blend Modes, Watercolor Bleed Masks, Paper Texture & Transition")


def test_depth_slicing_ink_and_scrapbook():
    with tempfile.TemporaryDirectory() as tmp:
        # Create crisp synthetic mountain + lake scene with foreground hiker
        im = Image.new("RGB", (300, 400), (140, 195, 240))
        d = ImageDraw.Draw(im)
        d.polygon([(0, 220), (120, 95), (260, 190), (300, 140), (300, 260), (0, 260)], fill=(70, 95, 110))
        d.rectangle((0, 250, 300, 400), fill=(35, 115, 125))
        d.ellipse((115, 175, 185, 340), fill=(210, 70, 45))
        src_p = os.path.join(tmp, "scene.png")
        im.save(src_p)

        res = slice_photo_depth_layers(src_p, os.path.join(tmp, "slices"))
        assert res["ok"]
        for key in ("subjectMask", "layerBg", "layerMid", "layerFg", "layerInk"):
            assert os.path.exists(res[key]), f"Missing {key}"

        ink = extract_ink_contours(im, strength=1.2, transparent_bg=True)
        assert int((np.asarray(ink)[:, :, 3] > 20).sum()) > 100

        styled = stylize_photo_watercolor(im, ink_strength=0.8, warmth=0.2)
        assert styled.size == (300, 400)

        sb = apply_scrapbook_frame(im.convert("RGBA"), {"tape": True, "shadow": True, "seed": 7})
        assert sb.size[0] > 300 and sb.size[1] > 400
    print("[PASS] v8.2 Depth Slicing, Geometry-Locked Ink, photoStyle & Scrapbook Framing")


def test_planar_tracker_inkpath_and_freeze():
    with tempfile.TemporaryDirectory() as tmp:
        vid_p = os.path.join(tmp, "planar.mp4")
        # 14 frames @ 14 fps: two tracked squares shift +4px/frame right, scale out slightly & rotate ~10 deg
        cx0, cy0 = 120.0, 160.0
        for idx in range(14):
            fr = Image.new("RGB", (280, 360), (38, 52, 66))
            dr = ImageDraw.Draw(fr)
            ang = math.radians(idx * 0.9)
            sc = 1.0 + idx * 0.015
            cx = cx0 + idx * 3.5
            cy = cy0 + idx * 1.0
            for sign in (-1, 1):
                px = cx + sign * 42.0 * sc * math.cos(ang)
                py = cy + sign * 42.0 * sc * math.sin(ang)
                dr.rectangle((px - 10, py - 10, px + 10, py + 10), fill=(255, 210, 60) if sign < 0 else (70, 220, 240))
            fr.save(os.path.join(tmp, f"pl_{idx:03d}.png"))

        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-framerate", "14",
            "-i", os.path.join(tmp, "pl_%03d.png"),
            "-pix_fmt", "yuv420p", vid_p,
        ], check=True)

        # Normalized coords at frame 0: p1 = (120-42, 160), p2 = (120+42, 160)
        tr = track_video_planar(
            vid_p,
            ((120.0 - 42.0) / 280.0, 160.0 / 360.0),
            ((120.0 + 42.0) / 280.0, 160.0 / 360.0),
            target_w=280,
            target_h=360,
            fps=14,
            patch_r=12,
            search_r=16,
        )
        assert tr["ok"] and tr["framesTracked"] >= 12
        last = tr["keyframes"][-1]
        exp_cx = cx0 + (tr["framesTracked"] - 1) * 3.5
        assert abs(last["x"] - exp_cx) <= 8.0, f"Planar X drift: {last['x']} vs {exp_cx}"
        assert last["rot"] > 4.0 and last["scale"] > 1.05, f"Expected rot>4 & scale>1.05, got {last}"

        # InkPath trim progression + TitleCard
        layer_ink = {
            "id": "route", "type": "inkPath",
            "points": [[0.15, 0.25], [0.5, 0.5], [0.85, 0.80]],
            "drawStartMs": 0, "drawEndMs": 1000,
            "arrowEnd": True,
            "markers": [{"at": 0.0, "label": "Start"}, {"at": 1.0, "label": "Alps"}],
        }
        mid_ov = draw_ink_path_layer(300, 400, layer_ink, 350.0)
        end_ov = draw_ink_path_layer(300, 400, layer_ink, 1000.0)
        assert int((np.asarray(end_ov)[:, :, 3] > 30).sum()) > int((np.asarray(mid_ov)[:, :, 3] > 30).sum())

        tc = draw_editorial_title_card(300, 400, {"title": "Eibsee", "subtitle": "August 2026", "sealLabel": "2026"}, 500.0)
        assert int((np.asarray(tc)[:, :, 3] > 30).sum()) > 200

        # Video Freeze-Sketch beat via SceneRenderer
        sc = {
            "id": "t_freeze", "width": 280, "height": 360, "fps": 14, "durationMs": 1200, "styleMode": "spiderverse",
            "fx": {"paperTexture": {"strength": 0.16, "mode": "multiply"}},
            "layers": [{
                "id": "vid1", "type": "video", "file": vid_p, "videoFps": 14, "targetW": 280, "targetH": 360,
                "freezeFrame": {"atMs": 200, "holdMs": 500},
                "photoStyle": {"fromStrength": 0.0, "toStrength": 0.9, "startMs": 200, "endMs": 450},
                "keyframes": [{"t": 0, "x": 140, "y": 180, "scale": 1.0}],
            }],
        }
        # Note: make absolute path resolve inside SceneRenderer
        os.makedirs(os.path.join(tmp, "scenes", "t_freeze", "assets"), exist_ok=True)
        sc["layers"][0]["file"] = "planar.mp4"
        os.replace(vid_p, os.path.join(tmp, "scenes", "t_freeze", "assets", "planar.mp4"))
        sr = SceneRenderer(tmp, sc)
        f_a = sr.render(250.0)
        f_b = sr.render(600.0)
        assert f_a.size == (280, 360) and f_b.size == (280, 360)

        # Verify MCP v8.2+ tools
        init_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
        os.environ["STUDIO_MCP_PROFILE"] = "full"
        try:
            tools_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        finally:
            if prev_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = prev_prof
        ver_tuple = tuple(int(x) for x in init_res["result"]["serverInfo"]["version"].split(".")[:2])
        assert ver_tuple >= (8, 2), f"Expected MCP server >= 8.2, got {init_res['result']['serverInfo']['version']}"
        tnames = [t["name"] for t in tools_res["result"]["tools"]]
        assert len(tnames) >= 34, f"Expected >= 34 MCP tools, got {len(tnames)}"
        for req_t in ("segment_and_slice_depth", "extract_photo_ink", "track_video_planar", "add_ink_path_layer", "build_freeze_sketch_beat"):
            assert req_t in tnames
    print("[PASS] v8.2 Planar Video Tracker, InkPath Trim, Freeze-Sketch & MCP v8.2 (34 tools)")


if __name__ == "__main__":
    test_blend_masks_and_paper()
    test_depth_slicing_ink_and_scrapbook()
    test_planar_tracker_inkpath_and_freeze()
    print("\nALL CELSTUDIO v8.2 PHOTO-SKETCH FUSION TESTS PASSED!")
