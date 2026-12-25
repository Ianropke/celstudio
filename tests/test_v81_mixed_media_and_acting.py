"""Integration tests for CelStudio v8.1: Auto-Landmarks, Acting Presets, Blink, Real-Life Mixed Media, Parallel MP4 & Scene QA."""

import json
import os
import subprocess
import sys
import tempfile
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import mcp_server
from engine.acting import apply_acting_preset
from engine.agent_tools import validate_scene_qa
from engine.lipsync import draw_vector_blink, is_blinking_at
from engine.mixed_media import apply_occlusion_mask, make_foreground_cutout, match_layer_lighting, track_video_point
from engine.preview import SceneRenderer, render_film_mp4
from engine.rig_landmarks import detect_character_anchors, resolve_layer_anchor_world


def _draw_synthetic_character(path: str):
    """Draw a clean 200x400 humanoid silhouette (head + narrow neck + torso + legs)."""
    im = Image.new("RGBA", (200, 400), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Head (y=30..100)
    d.ellipse((72, 30, 128, 100), fill=(235, 195, 165, 255), outline=(20, 20, 24, 255), width=3)
    # Narrow neck (y=100..120)
    d.rectangle((90, 96, 110, 124), fill=(235, 195, 165, 255))
    # Wide torso + arms (y=120..240)
    d.rounded_rectangle((46, 120, 154, 240), radius=14, fill=(40, 90, 160, 255), outline=(20, 20, 24, 255), width=3)
    # Legs (y=240..375)
    d.rectangle((66, 238, 92, 375), fill=(30, 40, 60, 255))
    d.rectangle((108, 238, 134, 375), fill=(30, 40, 60, 255))
    im.save(path)


def test_landmarks_and_eye_blink():
    with tempfile.TemporaryDirectory() as tmp:
        char_p = os.path.join(tmp, "hero.png")
        _draw_synthetic_character(char_p)
        anc = detect_character_anchors(char_p)
        assert anc["ok"]
        px = anc["pixels"]
        assert px["headTop"][1] < px["eyes"][1] < px["mouth"][1] < px["neck"][1] < px["hips"][1] < px["groundY"][1], f"Bad landmarks order: {px}"
        assert px["leftShoulder"][0] < px["chest"][0] < px["rightShoulder"][0]

        # Test organic jittered eye blink: open at t=0, closes briefly mid-cycle, transparent when open
        assert is_blinking_at(0.0) == 0.0
        bl_vals = [is_blinking_at(float(t), interval_ms=3000.0, blink_dur_ms=140.0, seed=7) for t in range(0, 3500, 35)]
        assert max(bl_vals) > 0.75, "Expected at least one strong blink inside 3.5s cycle"
        open_img = draw_vector_blink(0.0, width=90)
        closed_img = draw_vector_blink(0.9, width=90)
        assert open_img.getbbox() is None and closed_img.getbbox() is not None
    print("[PASS] v8.1 Auto-Landmarks & Organic Eye Blink")


def test_mixed_media_lighting_occlusion_and_video_tracker():
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Live-action lighting/color matching: bright warm cutout -> dim blue night plate
        bright_cutout = Image.new("RGBA", (100, 100), (240, 235, 220, 255))
        dark_blue_bg = Image.new("RGB", (400, 400), (28, 36, 68))
        matched = match_layer_lighting(bright_cutout, dark_blue_bg, (200, 200), {"strength": 0.6})
        m_px = matched.getpixel((50, 50))
        b_px = bright_cutout.getpixel((50, 50))
        assert m_px[0] < b_px[0] and m_px[2] >= m_px[0], f"Expected dimmed cool lighting match, got {m_px} vs {b_px}"

        # 2. Foreground occlusion matte: hides lower legs while keeping upper body visible
        warped = Image.new("RGBA", (200, 200), (255, 80, 60, 255))
        occ_path = os.path.join(tmp, "occ.png")
        bg_photo = os.path.join(tmp, "photo.png")
        Image.new("RGB", (200, 200), (20, 40, 80)).save(bg_photo)
        fc = make_foreground_cutout(bg_photo, occ_path, y_split_norm=0.65, feather_px=0)
        assert fc["ok"] and os.path.exists(occ_path)
        occ_im = Image.open(occ_path)
        occluded = apply_occlusion_mask(warped, occ_im)
        assert occluded.getpixel((100, 40))[3] == 255, "Upper body should stay visible"
        assert occluded.getpixel((100, 170))[3] == 0, "Lower body behind table edge should be hidden"

        # 3. Real-video 2D NCC point tracker on synthetic moving textured square (x shifts +5px/frame)
        vid_p = os.path.join(tmp, "moving_box.mp4")
        # 20 frames @ 12 fps, square moves from x=60 to x=155 (y=120)
        from PIL import ImageDraw
        for idx in range(20):
            fr = Image.new("RGB", (240, 320), (34, 51, 68))
            ImageDraw.Draw(fr).rectangle((60 + idx * 5, 120, 60 + idx * 5 + 27, 120 + 27), fill=(255, 216, 77))
            fr.save(os.path.join(tmp, f"trk_{idx:03d}.png"))
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-framerate", "12",
            "-i", os.path.join(tmp, "trk_%03d.png"),
            "-pix_fmt", "yuv420p", vid_p,
        ], check=True)
        # Box center starts at x=60+14=74 (norm ~0.308), y=120+14=134 (norm ~0.419)
        tr = track_video_point(vid_p, x_norm=74 / 240, y_norm=134 / 320, target_w=240, target_h=320, fps=12, patch_r=14, search_r=22)
        assert tr["ok"] and tr["framesTracked"] >= 15
        last_kf = tr["keyframes"][-1]
        expected_x = 74 + (tr["framesTracked"] - 1) * 5
        err_px = abs(last_kf["x"] - expected_x)
        assert err_px <= 8.0 and tr["meanConfidence"] > 0.7, f"Tracker drifted (err={err_px}px, conf={tr['meanConfidence']}, last={last_kf}, exp_x={expected_x})"
    print(f"[PASS] v8.1 Real-Life Mixed Media: lighting match, occlusion matte & 2D NCC video tracker (err={err_px:.1f}px)")


def test_acting_presets_qa_parallel_mp4_and_mcp():
    with tempfile.TemporaryDirectory() as tmp:
        sc_dir = os.path.join(tmp, "scenes", "sc_v81")
        assets = os.path.join(sc_dir, "assets")
        os.makedirs(assets, exist_ok=True)
        os.makedirs(os.path.join(tmp, "films", "f_v81"), exist_ok=True)

        char_p = os.path.join(assets, "hero.png")
        _draw_synthetic_character(char_p)
        bg_p = os.path.join(assets, "bg.jpg")
        Image.new("RGB", (1080, 1920), (45, 52, 74)).save(bg_p)

        sc = {
            "id": "sc_v81", "name": "v8.1 Acting Test", "width": 540, "height": 960, "aspect": "9:16",
            "durationMs": 2200, "fps": 30, "styleMode": "spiderverse",
            "fx": {"liveActionMatch": {"enabled": True, "strength": 0.4}},
            "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]},
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.jpg", "parallax": 0.5, "keyframes": [{"t": 0, "x": 270, "y": 480}]},
                {"id": "hero", "type": "image", "file": "hero.png", "parallax": 1.0, "keyframes": [{"t": 0, "x": 270, "y": 600, "scale": 1.2}]},
                {"id": "bad_bub", "type": "bubble", "bubbleStyle": "speech", "text": "Way too many words inside an Instagram danger zone right here!", "inMs": 0, "outMs": 800, "keyframes": [{"t": 0, "x": 270, "y": 40}]},
            ],
        }
        json.dump(sc, open(os.path.join(sc_dir, "scene.json"), "w"), indent=2)

        # 1. QA catches safe-zone + reading-speed warnings
        qa = validate_scene_qa(tmp, "sc_v81")
        codes = {i["code"] for i in qa["issues"]}
        assert "reading_speed" in codes and "ig_safe_zone" in codes, f"Expected QA warnings, got {qa}"

        # 2. Acting presets + auto eyeBlink attach via MCP v8.1
        orig_root = mcp_server.ROOT
        mcp_server.ROOT = tmp
        prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
        os.environ["STUDIO_MCP_PROFILE"] = "full"
        try:
            lst = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            names = {t["name"] for t in lst["result"]["tools"]}
            assert len(names) >= 29 and {"detect_character_anchors", "apply_acting_preset", "add_eye_blink", "track_video_point", "validate_scene_qa"}.issubset(names)

            r1 = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "apply_acting_preset", "arguments": {"sceneId": "sc_v81", "layerId": "hero", "preset": "enter_squash_hop", "startMs": 0, "durationMs": 1000}
            }})
            assert not r1["result"].get("isError")
            r2 = mcp_server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "apply_acting_preset", "arguments": {"sceneId": "sc_v81", "layerId": "hero", "preset": "hero_talk_cycle", "startMs": 1000, "durationMs": 1200}
            }})
            assert not r2["result"].get("isError")
        finally:
            mcp_server.ROOT = orig_root
            if prev_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = prev_prof

        sc_after = json.load(open(os.path.join(sc_dir, "scene.json")))
        assert any(l.get("type") == "eyeBlink" for l in sc_after["layers"]), "hero_talk_cycle should auto-attach eyeBlink!"
        assert len(sc_after.get("sfx") or []) >= 2, "enter_squash_hop should schedule whoosh + thud SFX!"

        # 3. Parallel multi-core MP4 render (>= 60 frames triggers ProcessPoolExecutor!)
        film = {"id": "f_v81", "width": 540, "height": 960, "fps": 30, "audio": {"muteOnExport": True}, "clips": [{"id": "c1", "sceneId": "sc_v81", "durationMs": 2200, "transition": "cut"}]}
        out_mp4 = os.path.join(tmp, "parallel_v81.mp4")
        res = render_film_mp4(tmp, film, out_mp4, workers=2)
        assert res["ok"] and res["frames"] == 66 and os.path.exists(out_mp4)
        pr = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", out_mp4], capture_output=True, text=True, check=True)
        info = json.loads(pr.stdout)
        assert float(info["format"]["duration"]) >= 2.1
    print("[PASS] v8.1 Acting Presets, Pre-Render QA, Parallel MP4 (workers=2) & MCP v8.1 (29 tools)")


if __name__ == "__main__":
    test_landmarks_and_eye_blink()
    test_mixed_media_lighting_occlusion_and_video_tracker()
    test_acting_presets_qa_parallel_mp4_and_mcp()
    print("\nALL CELSTUDIO v8.1 MIXED-MEDIA & ACTING TESTS PASSED!")
