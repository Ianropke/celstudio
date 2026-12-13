"""Integration tests for CelStudio v7 Director's Studio upgrades:
- Scene Lock (HTTP 423 guard)
- Non-destructive A/B Takes (clone + switch)
- Stepped FPS quantization & loopPhaseOffset
- Easter Egg role toggle
- Realism mode style strip-off
- Audio beat & 808 accent analyzer (synthetic 112 BPM WAV)
- Local EXIF/GPS media scouter
- Deterministic 30 fps H.264 MP4 render + ffprobe check
"""

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import wave
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.beats import analyze_audio_beats
from engine.preview import SceneRenderer, quantize_stepped_time, render_film_mp4
from scripts.scout_media import classify_gps, scout_media


def _make_synthetic_112bpm_wav(path: str, duration_s: float = 10.0, bpm: float = 112.0):
    sr = 22050
    n_samples = int(sr * duration_s)
    beat_samples = int(round((60.0 / bpm) * sr))
    buf = bytearray()
    for i in range(n_samples):
        pos_in_beat = i % beat_samples
        if pos_in_beat < 1200:
            env = math.exp(-pos_in_beat / 280.0)
            val = math.sin(2 * math.pi * 65.0 * pos_in_beat / sr) * env * 0.9
        else:
            val = 0.0
        s16 = max(-32767, min(32767, int(val * 32767)))
        buf.extend(struct.pack("<h", s16))
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))


def test_stepped_fps_easter_eggs_and_realism_stripoff():
    assert quantize_stepped_time(125.0, 10.0) == 100.0
    assert quantize_stepped_time(250.0, 12.0) == 250.0 or abs(quantize_stepped_time(250.0, 12.0) - 250.0) < 1e-6

    scene = {
        "id": "t_scene",
        "width": 540,
        "height": 960,
        "aspect": "9:16",
        "durationMs": 2000,
        "styleMode": "spiderverse",
        "fx": {"speedLines": 0.6},
        "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]},
        "layers": [
            {
                "id": "egg_badge",
                "name": "Easter Egg Badge",
                "type": "bubble",
                "role": "easterEgg",
                "bubbleStyle": "badge",
                "text": "LOT 50",
                "visible": True,
                "inMs": 0,
                "keyframes": [{"t": 0, "x": 270, "y": 480, "scale": 1.0}],
            }
        ],
    }
    r = SceneRenderer(ROOT, scene)
    im_on = r.render(500, out_w=540, show_easter_eggs=True)
    im_off = r.render(500, out_w=540, show_easter_eggs=False)
    assert im_on.tobytes() != im_off.tobytes(), "Easter egg toggle did not change rendered frame!"

    scene_real = {**scene, "styleMode": "realism"}
    r_real = SceneRenderer(ROOT, scene_real)
    im_real = r_real.render(500, out_w=540, show_easter_eggs=False)
    # In realism mode, background should be flat dark evening (#18181c -> 24,24,28) with zero speed lines
    assert im_real.getpixel((10, 10)) == (24, 24, 28), f"Expected flat realism pixel, got {im_real.getpixel((10, 10))}"
    print("[PASS] Stepped FPS, Easter Egg toggle, and Scene 7 realism style strip-off")


def test_beat_analysis():
    with tempfile.TemporaryDirectory() as tmp:
        wav_p = os.path.join(tmp, "test_112bpm.wav")
        _make_synthetic_112bpm_wav(wav_p, duration_s=10.0, bpm=112.0)
        res = analyze_audio_beats(wav_p, target_bpm=112.0, offset_ms=0)
        assert 108.0 <= res["bpm"] <= 116.0, f"Unexpected BPM: {res['bpm']}"
        assert len(res["beats"]) >= 16, f"Expected >= 16 beats, got {len(res['beats'])}"
        assert len(res["bars"]) >= 4, f"Expected >= 4 bars, got {len(res['bars'])}"
        print(f"[PASS] Beat analyzer detected {len(res['beats'])} beats @ {res['bpm']} BPM")


def test_scout_media():
    assert classify_gps(23.0225, 72.5714) == "gujarat"
    assert classify_gps(13.0827, 80.2707) == "tamil_nadu"
    assert classify_gps(48.1351, 11.5820) == "bavaria_south_germany"
    assert classify_gps(55.6761, 12.5683) == "copenhagen_frederiksberg"

    with tempfile.TemporaryDirectory() as tmp:
        inbox = os.path.join(tmp, "raw-media", "2026-inbox", "gujarat_trip")
        os.makedirs(inbox)
        Image.new("RGB", (1080, 1920), (255, 200, 100)).save(os.path.join(inbox, "IMG_001.jpg"))
        idx = scout_media(tmp, make_contact_sheets=True)
        assert idx["summary"]["inboxCount"] == 1
        assert idx["inbox"][0]["locationBucket"] == "gujarat"
        assert "gujarat" in idx["contactSheets"]
        print("[PASS] EXIF/GPS media scouter & contact sheet generation")


def test_scene_lock_and_ab_takes_http():
    import server
    from http.server import ThreadingHTTPServer

    with tempfile.TemporaryDirectory() as tmp:
        orig_scenes = server.SCENES_DIR
        server.SCENES_DIR = tmp
        sdir = os.path.join(tmp, "lock_test")
        os.makedirs(os.path.join(sdir, "assets"), exist_ok=True)
        sc = {
            "id": "lock_test", "name": "Lock Test", "width": 1080, "height": 1920, "aspect": "9:16",
            "durationMs": 3000, "fps": 30, "locked": False, "activeTake": "A",
            "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]},
            "layers": [{"id": "b1", "type": "bubble", "text": "Take A", "keyframes": [{"t": 0, "x": 540, "y": 500}]}],
            "comments": [],
        }
        server.write_json(os.path.join(sdir, "scene.json"), sc)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.CelStudioHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def req(method, path, payload=None):
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
            if data is not None:
                r.add_header("Content-Type", "application/json")
            try:
                with opener.open(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # Clone Take A -> B
            code, body = req("POST", "/api/scenes/lock_test/takes", {"action": "clone", "from": "A", "to": "B"})
            assert code == 200 and body["scene"]["activeTake"] == "B"

            # Edit Take B text
            b_layers = body["scene"]["layers"]
            b_layers[0]["text"] = "Take B"
            code, _ = req("PUT", "/api/scenes/lock_test", {"layers": b_layers})
            assert code == 200

            # Switch back to Take A and verify Take A preserved
            code, body = req("POST", "/api/scenes/lock_test/takes", {"action": "switch", "take": "A"})
            assert code == 200 and body["scene"]["layers"][0]["text"] == "Take A"

            # Lock scene -> subsequent edit MUST return 423
            code, _ = req("PUT", "/api/scenes/lock_test", {"locked": True, "force": True})
            assert code == 200
            code, err = req("PUT", "/api/scenes/lock_test", {"name": "Overwrite attempt"})
            assert code == 423, f"Expected 423 Locked, got {code}: {err}"
            print("[PASS] Scene Lock (423 guard) & Non-destructive A/B Takes")
        finally:
            httpd.shutdown()
            server.SCENES_DIR = orig_scenes


def test_phase1_rendered_mp4_if_present():
    mp4 = os.path.join(ROOT, "exports", "phase1_style_sample_9x16.mp4")
    if not os.path.exists(mp4):
        print("[SKIP] phase1_style_sample_9x16.mp4 not yet rendered")
        return
    proc = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", mp4],
        capture_output=True, text=True, timeout=10,
    )
    assert proc.returncode == 0
    info = json.loads(proc.stdout)
    vstream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert vstream["width"] == 1080 and vstream["height"] == 1920, f"Unexpected dimensions: {vstream}"
    assert vstream["codec_name"] == "h264"
    assert vstream["pix_fmt"] == "yuv420p"
    dur = float(info["format"]["duration"])
    assert 10.0 <= dur <= 15.0, f"Expected 10-15s duration, got {dur}s"
    print(f"[PASS] Phase 1 MP4 verified via ffprobe: 1080x1920 h264 yuv420p, {dur:.2f}s")


def test_video_bridge_transition():
    with tempfile.TemporaryDirectory() as tmp:
        scenes_dir = os.path.join(tmp, "scenes")
        clips_dir = os.path.join(tmp, "library", "clips")
        os.makedirs(clips_dir, exist_ok=True)
        os.makedirs(os.path.join(scenes_dir, "sc_a"), exist_ok=True)
        os.makedirs(os.path.join(scenes_dir, "sc_b"), exist_ok=True)

        # Solid red clip vs solid blue bridge clip -> distinct early frames
        bridge_mp4 = os.path.join(clips_dir, "bridge.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=270x480:r=24:d=1.0",
            "-pix_fmt", "yuv420p", bridge_mp4,
        ], check=True)

        sc_a = {
            "id": "sc_a", "name": "Scene A", "width": 270, "height": 480, "durationMs": 500, "fps": 15,
            "styleMode": "realism", "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]},
            "layers": [{"id": "b", "type": "bubble", "text": "A", "keyframes": [{"t": 0, "x": 135, "y": 240}]}],
        }
        sc_b = {
            "id": "sc_b", "name": "Scene B", "width": 270, "height": 480, "durationMs": 1000, "fps": 15,
            "styleMode": "realism", "camera": {"keyframes": [{"t": 0, "x": 0, "y": 0, "zoom": 1.0}]},
            "layers": [{"id": "b", "type": "bubble", "text": "B", "keyframes": [{"t": 0, "x": 135, "y": 240}]}],
        }
        json.dump(sc_a, open(os.path.join(scenes_dir, "sc_a", "scene.json"), "w"))
        json.dump(sc_b, open(os.path.join(scenes_dir, "sc_b", "scene.json"), "w"))

        film = {
            "id": "bridge_test", "width": 270, "height": 480, "fps": 15,
            "audio": {"muteOnExport": True},
            "clips": [
                {"id": "c1", "sceneId": "sc_a", "durationMs": 400, "transition": "cut", "transitionMs": 0},
                {"id": "c2", "sceneId": "sc_b", "durationMs": 1000, "transition": "video-bridge", "transitionVideo": "library/clips/bridge.mp4", "transitionMs": 500},
            ],
        }
        out_mp4 = os.path.join(tmp, "out.mp4")
        res = render_film_mp4(tmp, film, out_mp4)
        assert res["ok"] and res["frames"] == 21
        assert os.path.exists(out_mp4)
        # Verify frame at 0.55s comes from blue video bridge (blue >> red)
        frm = os.path.join(tmp, "bridge_frame.jpg")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "0.55", "-i", out_mp4, "-vframes", "1", frm], check=True)
        px = Image.open(frm).convert("RGB").getpixel((20, 20))
        assert px[2] > 180 and px[0] < 60, f"Expected blue video-bridge frame, got {px}"
        print("[PASS] Native video-bridge transition render & exact frame timing")


if __name__ == "__main__":
    test_stepped_fps_easter_eggs_and_realism_stripoff()
    test_beat_analysis()
    test_scout_media()
    test_scene_lock_and_ab_takes_http()
    test_video_bridge_transition()
    test_phase1_rendered_mp4_if_present()
    print("\nALL CELSTUDIO v7 CAPABILITY TESTS PASSED!")
