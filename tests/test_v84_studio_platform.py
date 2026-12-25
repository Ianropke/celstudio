"""Automated integration tests for CelStudio v8.4 capabilities (hermetic temp workspace)."""

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.agent_tools import (
    list_open_feedback_pins,
    list_projects_summary,
    resolve_feedback_pin,
)
from engine.audio_mix import build_film_audio_mix, configure_film_audio_ducking
from engine.beats import analyze_music_sections
from engine.preview import _has_videotoolbox, render_film_mp4, render_scene_frame
from engine.video_matte import (
    generate_video_occlusion_matte,
    load_matte_manifest,
    pick_matte_frame_path,
)
import mcp_server


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_sine_wav(path: str, dur_s: float, freq: float, amp: float = 0.8, sr: int = 44100) -> None:
    t = np.linspace(0.0, dur_s, int(sr * dur_s), endpoint=False)
    sig = amp * np.sin(2.0 * math.pi * freq * t)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype("<i2")
    stereo = np.column_stack([pcm, pcm]).tobytes()
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo)


def test_video_matte_and_occlusion_composite():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        sdir = tpath / "scenes" / "sc_vm"
        sdir.mkdir(parents=True, exist_ok=True)

        # Build synthetic 1-second clip with bright subject silhouette moving horizontally
        src_frames = tpath / "src_frames"
        src_frames.mkdir()
        for i in range(10):
            im = Image.new("RGB", (270, 480), (30, 80, 140))
            d = ImageDraw.Draw(im)
            cx = 90 + i * 10
            d.ellipse((cx - 30, 140, cx + 30, 200), fill=(235, 195, 165))
            d.rectangle((cx - 35, 200, cx + 35, 340), fill=(220, 60, 60))
            im.save(src_frames / f"f_{i:04d}.png")

        clip_mp4 = sdir / "clip.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-framerate", "10", "-i", str(src_frames / "f_%04d.png"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip_mp4),
        ], check=True)

        matte_dir = sdir / "mattes" / "clip_fg"
        res = generate_video_occlusion_matte(
            tmp,
            video_path=str(clip_mp4),
            out_dir=str(matte_dir),
            fps=10,
            target_w=270,
            target_h=480,
            mode="foreground",
        )
        assert res["ok"] and res["frameCount"] >= 8
        manifest = load_matte_manifest(str(matte_dir))
        assert manifest is not None
        picked = pick_matte_frame_path(str(matte_dir), manifest, 300.0)
        assert picked and os.path.exists(picked)

        # Now place explicit crisp half-screen matte to verify occlusionMatteDir hides covered pixels
        explicit_matte = sdir / "mattes" / "explicit"
        explicit_matte.mkdir(parents=True, exist_ok=True)
        frames_meta = []
        for idx in range(5):
            m = Image.new("L", (270, 480), 0)
            ImageDraw.Draw(m).rectangle((0, 0, 134, 480), fill=255)  # Left half occluded
            fn = f"matte_{idx:05d}.png"
            m.save(explicit_matte / fn)
            frames_meta.append(fn)
        _write_json(explicit_matte / "manifest.json", {
            "fps": 5,
            "width": 270,
            "height": 480,
            "frameCount": 5,
            "frames": frames_meta,
        })

        # Solid blue bg so banner contrast is clear, plus bright yellow solid banner
        assets_dir = sdir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        bg_im = Image.new("RGBA", (270, 480), (20, 60, 180, 255))
        bg_im.save(assets_dir / "bg.png")
        banner_im = Image.new("RGBA", (240, 100), (255, 220, 40, 255))
        banner_im.save(assets_dir / "banner.png")

        sc = {
            "id": "sc_vm",
            "name": "Matte Occlusion Test",
            "width": 270,
            "height": 480,
            "aspect": "9:16",
            "durationMs": 1000,
            "fps": 10,
            "styleMode": "classic",
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover",
                 "keyframes": [{"t": 0, "x": 135, "y": 240, "scale": 1}]},
                {"id": "overlay", "type": "image", "file": "banner.png",
                 "occlusionMatteDir": "scenes/sc_vm/mattes/explicit",
                 "keyframes": [{"t": 0, "x": 135, "y": 240, "scale": 1}]},
            ],
        }
        out = render_scene_frame(str(tpath), sc, 200.0, width=270)
        # Left side (x=80, y=240) is inside white matte -> occluded -> shows blue bg
        left_px = out.convert("RGB").getpixel((80, 240))
        # Right side (x=190, y=240) is outside matte -> banner visible -> shows yellow
        right_px = out.convert("RGB").getpixel((190, 240))
        assert left_px[2] > 140 and left_px[0] < 60, f"Expected occluded blue bg on left, got {left_px}"
        assert right_px[0] > 200 and right_px[1] > 180, f"Expected visible yellow banner on right, got {right_px}"
    print("[PASS] v8.4 Video matte extraction + occlusionMatteDir occlusion compositing")


def test_videotoolbox_h264_and_sw_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        sdir = tpath / "scenes" / "sc_enc"
        sdir.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (540, 960), (245, 210, 80, 255)).save(sdir / "assets" / "bg.png") if (sdir / "assets").exists() else ((sdir / "assets").mkdir(parents=True, exist_ok=True) or Image.new("RGBA", (540, 960), (245, 210, 80, 255)).save(sdir / "assets" / "bg.png"))
        sc = {
            "id": "sc_enc",
            "name": "Encoder Check",
            "width": 540,
            "height": 960,
            "aspect": "9:16",
            "durationMs": 1000,
            "fps": 15,
            "styleMode": "classic",
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover",
                 "keyframes": [{"t": 0, "x": 270, "y": 480, "scale": 1}]},
            ],
        }
        _write_json(sdir / "scene.json", sc)
        film = {
            "id": "f_enc",
            "width": 540,
            "height": 960,
            "fps": 15,
            "audio": {"muteOnExport": True},
            "clips": [{"id": "c1", "sceneId": "sc_enc", "durationMs": 1000, "transition": "cut"}],
        }

        sw_mp4 = os.path.join(tmp, "out_sw.mp4")
        res_sw = render_film_mp4(tmp, film, sw_mp4, workers=2, hw_accel=False)
        assert res_sw["ok"] and res_sw["encoder"] == "libx264" and os.path.exists(sw_mp4)

        hw_mp4 = os.path.join(tmp, "out_hw.mp4")
        res_hw = render_film_mp4(tmp, film, hw_mp4, workers=2, hw_accel=True)
        expected_enc = "h264_videotoolbox" if _has_videotoolbox() else "libx264"
        assert res_hw["ok"] and res_hw["encoder"] == expected_enc and os.path.exists(hw_mp4)

        pr = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height", "-of", "json", hw_mp4,
        ], capture_output=True, text=True, check=True)
        info = json.loads(pr.stdout)
        assert info["streams"][0]["codec_name"] == "h264"
    print(f"[PASS] v8.4 Encoder check: libx264 fallback + hw_accel={expected_enc}")


def _measure_mean_volume_db(wav_path: str, ss: float, dur: float) -> float:
    proc = subprocess.run([
        "ffmpeg", "-v", "info", "-ss", f"{ss:.2f}", "-t", f"{dur:.2f}",
        "-i", wav_path, "-af", "volumedetect", "-f", "null", "-",
    ], capture_output=True, text=True, check=True)
    m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert m, f"volumedetect output missing mean_volume: {proc.stderr}"
    return float(m.group(1))


def test_auto_audio_ducking_and_music_sections():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        fdir = tpath / "films" / "f_duck"
        adir = fdir / "audio"
        adir.mkdir(parents=True, exist_ok=True)
        music_wav = str(adir / "music.wav")
        sfx_wav = str(adir / "cue.wav")
        _write_sine_wav(music_wav, 4.0, 440.0, amp=0.75)
        # Very quiet SFX cue that requests music ducking
        _write_sine_wav(sfx_wav, 0.9, 1200.0, amp=0.02)

        film = {
            "id": "f_duck",
            "name": "Duck Test",
            "fps": 30,
            "audio": {
                "file": "music.wav",
                "volume": 0.9,
                "muteOnExport": False,
                "autoDuck": False,
                "duckDb": -12.0,
            },
            "sfxTracks": [
                {"id": "cue1", "file": "cue.wav", "atMs": 1500, "volume": 0.05, "duckMusic": True}
            ],
            "clips": [],
        }
        _write_json(fdir / "film.json", film)

        cfg = configure_film_audio_ducking(tpath, "f_duck", enabled=True, duck_db=-12.0, attack_ms=80, release_ms=100)
        assert cfg["ok"] and cfg["audio"]["autoDuck"] is True
        film_loaded = json.loads((fdir / "film.json").read_text(encoding="utf-8"))

        out_wav = os.path.join(tmp, "mixed.wav")
        build_film_audio_mix(tmp, film_loaded, [], 4000.0, out_wav)
        v_before = _measure_mean_volume_db(out_wav, 0.2, 0.8)
        v_during = _measure_mean_volume_db(out_wav, 1.7, 0.5)
        drop_db = v_before - v_during
        assert drop_db >= 6.0, f"Expected >= 6 dB music ducking attenuation, got {drop_db:.2f} dB ({v_before} vs {v_during})"

        # Test analyze_music_sections on shaped audio (quiet intro -> loud drop -> quiet outro)
        sr = 22050
        seg1 = 0.08 * np.sin(2 * math.pi * 220 * np.linspace(0, 4.0, sr * 4, False))
        seg2 = 0.85 * np.sin(2 * math.pi * 220 * np.linspace(0, 6.0, sr * 6, False))
        seg3 = 0.06 * np.sin(2 * math.pi * 220 * np.linspace(0, 4.0, sr * 4, False))
        full_sig = np.concatenate([seg1, seg2, seg3])
        pcm = np.clip(full_sig * 32767.0, -32767, 32767).astype("<i2")
        sec_wav = os.path.join(tmp, "sections.wav")
        with wave.open(sec_wav, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(np.column_stack([pcm, pcm]).tobytes())

        sec_res = analyze_music_sections(sec_wav, target_bpm=120.0)
        labels = [s["label"] for s in sec_res.get("sections", [])]
        assert len(sec_res.get("energyCurve", [])) >= 5
        assert any(lbl in ("drop", "chorus") for lbl in labels), f"Expected drop/chorus section, got {labels}"
        assert any(lbl in ("intro", "quiet", "outro") for lbl in labels), f"Expected intro/quiet/outro section, got {labels}"
    print("[PASS] v8.4 Auto music ducking (volumedetect verified) & musical section analysis")


def test_feedback_pins_project_summary_and_mcp_v84():
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            _write_json(tpath / "films" / "f_alpha" / "film.json", {
                "id": "f_alpha",
                "name": "Alpha Reel",
                "clips": [{"id": "c1", "sceneId": "sc_1", "durationMs": 2000}],
            })
            _write_json(tpath / "scenes" / "sc_1" / "scene.json", {
                "id": "sc_1",
                "name": "Scene One",
                "comments": [
                    {"id": "c_open", "text": "Adjust title shadow", "timeMs": 400, "pin": {"x": 540, "y": 400}, "resolved": False},
                    {"id": "c_done", "text": "Already fixed", "timeMs": 800, "pin": {"x": 200, "y": 300}, "resolved": True},
                ],
            })
            _write_json(tpath / "scenes" / "sc_orphan" / "scene.json", {
                "id": "sc_orphan",
                "name": "Orphan Scene",
                "comments": [],
            })

            summary = list_projects_summary(tpath)
            assert summary["ok"] and summary["totalScenes"] == 2
            assert summary["projects"][0]["id"] == "f_alpha"
            assert summary["projects"][0]["openFeedbackCount"] == 1
            assert summary["unassignedSceneIds"] == ["sc_orphan"]

            open_res = list_open_feedback_pins(tpath, film_id="f_alpha")
            assert open_res["count"] == 1 and open_res["pins"][0]["commentId"] == "c_open"

            mcp_server.ROOT = tmp
            init_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            ver_tuple = tuple(int(x) for x in init_res["result"]["serverInfo"]["version"].split(".")[:2])
            assert ver_tuple >= (8, 4), f"Expected MCP server >= 8.4, got {init_res['result']['serverInfo']['version']}"
            prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
            os.environ["STUDIO_MCP_PROFILE"] = "full"
            try:
                tools_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            finally:
                if prev_prof is None:
                    os.environ.pop("STUDIO_MCP_PROFILE", None)
                else:
                    os.environ["STUDIO_MCP_PROFILE"] = prev_prof
            tools = {t["name"]: t for t in tools_res["result"]["tools"]}
            assert len(tools) >= 40, f"Expected >= 40 MCP tools, got {len(tools)}"
            for name in (
                "generate_video_matte", "analyze_music_sections",
                "list_open_feedback_pins", "resolve_feedback_pin",
                "list_projects_summary", "configure_audio_ducking",
            ):
                assert name in tools, f"Missing MCP tool {name}"
            assert "occlusionMatteDir" in tools["add_layer"]["inputSchema"]["properties"]
            assert "hwAccel" in tools["render_film_mp4"]["inputSchema"]["properties"]

            res_call = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "resolve_feedback_pin", "arguments": {
                    "sceneId": "sc_1", "commentId": "c_open", "resolutionNote": "Shadow darkened in v8.4",
                }},
            })
            payload = json.loads(res_call["result"]["content"][0]["text"])
            assert payload["ok"] and payload["comment"]["resolved"] is True
            assert list_open_feedback_pins(tpath, film_id="f_alpha")["count"] == 0
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v8.4 Feedback pins open/resolve, project summary & MCP v8.4 (40 tools)")


if __name__ == "__main__":
    test_video_matte_and_occlusion_composite()
    test_videotoolbox_h264_and_sw_fallback()
    test_auto_audio_ducking_and_music_sections()
    test_feedback_pins_project_summary_and_mcp_v84()
    print("\nALL CELSTUDIO v8.4 STUDIO PLATFORM TESTS PASSED!")
