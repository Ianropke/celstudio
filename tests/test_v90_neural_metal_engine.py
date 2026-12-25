"""Automated integration tests for CelStudio v9.0 (CoreML Depth V2, Metal GPU Compositor, Whisper Subtitles & MCP 9.0)."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.agent_tools import validate_scene_qa
from engine.depth_matte import slice_photo_depth_layers
from engine.gpu_compositor import benchmark_metal_vs_cpu, get_metal_client, get_metal_info
from engine.neural_depth import (
    apply_depth_aware_bokeh,
    estimate_depth_map,
    find_depth_model,
    render_depth_parallax_frame,
)
from engine.preview import render_film_mp4, render_scene_frame
from engine.subtitles import (
    draw_subtitle_overlay,
    find_whisper_cli,
    find_whisper_model,
    generate_voiceover_wav,
    transcribe_audio_whisper,
)
import mcp_server


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def test_coreml_depth_and_parallax():
    real_photo = os.path.join(ROOT, "library", "bavaria_2026", "selected-media", "reel", "06_eibsee_vista.jpg")
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        if not os.path.exists(real_photo):
            synth = tpath / "synth_landscape.jpg"
            im = Image.new("RGB", (360, 640), (140, 190, 240))
            dr = ImageDraw.Draw(im)
            dr.rectangle((0, 420, 360, 640), fill=(40, 90, 45))
            for x in range(16, 350, 32):
                dr.rectangle((x, 440, x + 12, 620), fill=(210, 185, 95))
            im.save(synth)
            real_photo = str(synth)

        depth_png = str(tpath / "depth_out.png")
        dres = estimate_depth_map(real_photo, depth_png, root=ROOT)
        assert dres["ok"] and os.path.exists(depth_png)
        if sys.platform == "darwin" and find_depth_model(ROOT):
            assert dres["backend"] == "coreml_depth_anything_v2", f"Expected CoreML backend, got {dres}"

        with Image.open(real_photo) as src_im, Image.open(depth_png) as dim:
            rgb = src_im.convert("RGB").resize((360, 480))
            dl = dim.convert("L").resize((360, 480))
            darr = np.asarray(dl, dtype=np.float32)
            assert darr.max() > darr.min() + 30.0
            # Verify foreground bottom row averages brighter (closer) than far sky top row
            assert darr[-80:, :].mean() > darr[:80, :].mean() + 10.0

            warped_l = render_depth_parallax_frame(rgb, dl, shift_x=-1.0, shift_y=0.0, max_shift_px=20.0)
            warped_r = render_depth_parallax_frame(rgb, dl, shift_x=1.0, shift_y=0.0, max_shift_px=20.0)
            diff_fg = np.abs(np.asarray(warped_l, dtype=np.int16)[-80:] - np.asarray(warped_r, dtype=np.int16)[-80:]).mean()
            assert diff_fg > 2.5, f"Expected parallax shift on near plane, got mean diff {diff_fg}"

            bokeh = apply_depth_aware_bokeh(rgb, dl, focus_depth=0.75, blur_radius=6.0)
            assert bokeh.size == rgb.size

        slice_dir = str(tpath / "sliced")
        sres = slice_photo_depth_layers(real_photo, slice_dir, use_neural_depth=True, depth_map_path=depth_png)
        assert sres["ok"] and os.path.exists(sres["layerFg"]) and sres.get("depthMap") == depth_png
    print("[PASS] v9.0 CoreML Depth Anything V2, 3D Parallax, Bokeh & Neural Depth Slicing")


def test_metal_gpu_compositor_and_benchmark():
    info = get_metal_info(ROOT)
    im = Image.new("RGBA", (270, 480), (45, 95, 160, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 270, 90), fill=(235, 65, 55, 255))
    draw.rectangle((80, 180, 190, 320), fill=(245, 215, 70, 255))
    depth = Image.fromarray(np.linspace(0, 255, 480, dtype=np.uint8)[:, None].repeat(270, axis=1), mode="L")
    paper = Image.new("RGB", (270, 480), (242, 236, 222))

    cli = get_metal_client(ROOT)
    out_im, st = cli.process_postfx(
        im,
        {"dofRadius": 6.0, "focusDepth": 0.75, "paperStrength": 0.2, "cmykOffset": 4, "warmth": 0.15, "vignette": 0.2},
        depth_im=depth,
        paper_im=paper,
    )
    assert out_im.size == (270, 480)
    if sys.platform == "darwin" and info.get("metal"):
        assert st.get("backend") == "metal_gpu", f"Expected Metal GPU backend, got {st}"
        # Zero vertical flip check: red top band remains redder than blue bottom band
        assert out_im.getpixel((135, 35))[0] > out_im.getpixel((135, 420))[0] + 60

    bench = benchmark_metal_vs_cpu(ROOT, width=540, height=960, frames=3)
    assert bench["ok"] and bench["cpuMsPerFrame"] > 0

    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        sdir = tpath / "scenes" / "sc_gpu"
        (sdir / "assets").mkdir(parents=True, exist_ok=True)
        im.save(sdir / "assets" / "plate.png")
        depth.save(sdir / "assets" / "depth.png")
        _write_json(sdir / "scene.json", {
            "id": "sc_gpu",
            "name": "Metal GPU Scene",
            "width": 540,
            "height": 960,
            "aspect": "9:16",
            "durationMs": 800,
            "fps": 15,
            "styleMode": "spiderverse",
            "fx": {
                "depthDof": {"depthMap": "depth.png", "focusDepth": 0.75, "blurRadius": 6.0},
                "paperTexture": {"strength": 0.20, "mode": "multiply"},
                "filmGrade": {"warmth": 0.14, "contrast": 1.08, "saturation": 1.10, "vignette": 0.14},
            },
            "layers": [
                {"id": "plate", "type": "image", "file": "plate.png", "fit": "cover",
                 "depthMap": "depth.png", "depthParallax": {"shiftX": 0.8, "maxShiftPx": 16.0},
                 "keyframes": [{"t": 0, "x": 270, "y": 480, "scale": 1.0}]},
            ],
        })
        film = {
            "id": "f_gpu",
            "width": 540,
            "height": 960,
            "fps": 15,
            "audio": {"muteOnExport": True},
            "clips": [{"id": "c1", "sceneId": "sc_gpu", "durationMs": 800, "transition": "cut"}],
        }
        mp4_p = os.path.join(tmp, "gpu_out.mp4")
        res = render_film_mp4(tmp, film, mp4_p, workers=2, hw_accel=True, gpu_accel=True)
        assert res["ok"] and os.path.exists(mp4_p) and res["gpuAccel"] == bool(info.get("metal"))
    print(f"[PASS] v9.0 Metal GPU Compositor & 9:16 Depth+Metal Render (device={info.get('device')})")


def test_whisper_subtitles_and_voiceover_roundtrip():
    with tempfile.TemporaryDirectory() as tmp:
        wav_p = os.path.join(tmp, "vo_test.wav")
        vo = generate_voiceover_wav("Welcome to Bavaria twenty twenty six.", wav_p, voice="Daniel", rate_wpm=175)
        assert vo["ok"] and os.path.exists(wav_p) and vo["durationMs"] >= 1000

        tr = transcribe_audio_whisper(wav_p, language="en", root=ROOT)
        assert tr["ok"] and len(tr["cues"]) >= 1
        if find_whisper_cli() and find_whisper_model(ROOT):
            assert tr["backend"] == "whisper_cpp"
            assert "bavaria" in tr["text"].lower(), f"Expected 'bavaria' in Whisper output, got: {tr['text']}"

        sub_layer = {
            "id": "sub1",
            "type": "subtitle",
            "style": "karaoke",
            "fontSize": 48,
            "cues": tr["cues"],
        }
        ov = draw_subtitle_overlay(1080, 1920, sub_layer, float(tr["cues"][0]["startMs"] + 200))
        arr = np.asarray(ov)
        # Ensure non-empty caption graphics inside IG Safe Zone (y ~ 75% -> 1440px, above bottom 320px margin)
        safe_slice = arr[1200:1600, :, 3]
        bottom_danger = arr[1650:, :, 3]
        assert (safe_slice > 50).sum() > 500, "Expected crisp subtitle pixels in safe band"
        assert (bottom_danger > 50).sum() == 0, "Subtitles leaked into Instagram bottom danger zone"

        # Verify validate_scene_qa catches subtitle safe-zone violations if placed too low
        tpath = Path(tmp)
        _write_json(tpath / "scenes" / "sc_sub" / "scene.json", {
            "id": "sc_sub", "aspect": "9:16", "width": 1080, "height": 1920, "durationMs": 3000,
            "layers": [{"id": "bad_sub", "type": "subtitle", "y": 1750, "cues": tr["cues"]}],
        })
        qa = validate_scene_qa(tmp, "sc_sub")
        assert any(i["code"] == "ig_safe_zone" for i in qa["issues"])
    print("[PASS] v9.0 macOS Voiceover -> Whisper.cpp Word-Timed Karaoke Subtitles & IG Safe-Zone QA")


def test_mcp_v90_and_system_caps():
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            _write_json(tpath / "scenes" / "sc_mcp9" / "scene.json", {
                "id": "sc_mcp9", "name": "MCP v9 Scene", "aspect": "9:16", "width": 1080, "height": 1920,
                "durationMs": 3000, "fps": 30, "layers": [],
            })
            mcp_server.ROOT = tmp
            init_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            ver_tuple = tuple(int(x) for x in init_res["result"]["serverInfo"]["version"].split(".")[:2])
            assert ver_tuple >= (9, 0), f"Expected MCP >= 9.0, got {init_res['result']['serverInfo']['version']}"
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
            assert len(tools) >= 46, f"Expected >= 46 MCP tools, got {len(tools)}"
            for name in (
                "estimate_depth_map", "apply_depth_parallax_fx",
                "transcribe_audio_subtitles", "add_subtitle_track",
                "generate_voiceover_and_captions", "benchmark_metal_compositor",
            ):
                assert name in tools, f"Missing v9 MCP tool {name}"
            assert "subtitle" in tools["add_layer"]["inputSchema"]["properties"]["type"]["enum"]
            assert "gpuAccel" in tools["render_film_mp4"]["inputSchema"]["properties"]

            sub_call = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "generate_voiceover_and_captions", "arguments": {
                    "sceneId": "sc_mcp9",
                    "text": "Alpine highlights from Bavaria.",
                    "style": "karaoke",
                }},
            })
            payload = json.loads(sub_call["result"]["content"][0]["text"])
            assert payload["cueCount"] >= 1
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v9.0 MCP Server (9.0.0, 46 tools) & one-call voiceover+captions tool")


def test_metal_fork_safety_and_warmth_parity():
    info = get_metal_info(ROOT)
    # 1. Warmth polarity check: positive warmth MUST raise R and lower B on neutral gray
    if sys.platform == "darwin" and info.get("metal"):
        gray = Image.new("RGBA", (128, 128), (128, 128, 128, 255))
        cli = get_metal_client(ROOT)
        warm_out, st = cli.process_postfx(gray, {"warmth": 0.25})
        assert st.get("backend") == "metal_gpu"
        px = warm_out.getpixel((64, 64))
        assert px[0] > 128 and px[2] < 128 and (px[0] - px[2]) >= 5, f"Expected positive warmth to boost R over B, got {px}"

    # 2. Fork-safety stress test: parent client already warm -> 66-frame workers=4 fork() render!
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        sdir = tpath / "scenes" / "sc_fork"
        (sdir / "assets").mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (360, 640), (60, 120, 180, 255)).save(sdir / "assets" / "bg.png")
        _write_json(sdir / "scene.json", {
            "id": "sc_fork",
            "name": "Fork Safe Metal Test",
            "width": 360,
            "height": 640,
            "aspect": "9:16",
            "durationMs": 2200,
            "fps": 30,
            "styleMode": "spiderverse",
            "fx": {
                "paperTexture": {"strength": 0.16, "mode": "multiply"},
                "filmGrade": {"preset": "warm_cinema", "vignette": 0.12},
            },
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover",
                 "keyframes": [{"t": 0, "x": 180, "y": 320, "scale": 1.0}]},
            ],
        })
        film = {
            "id": "f_fork",
            "width": 360,
            "height": 640,
            "fps": 30,
            "audio": {"muteOnExport": True},
            "clips": [{"id": "c1", "sceneId": "sc_fork", "durationMs": 2200, "transition": "cut"}],
        }
        mp4_p = os.path.join(tmp, "fork_safe.mp4")
        res = render_film_mp4(tmp, film, mp4_p, workers=4, hw_accel=True, gpu_accel=True)
        assert res["ok"] and res["frames"] == 66 and os.path.exists(mp4_p)
    print("[PASS] v9.0 Metal warmth polarity + 66-frame workers=4 fork() safety verified")


def test_depth_dof_preserves_sharp_hud_overlays():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        sdir = tpath / "scenes" / "sc_hud"
        (sdir / "assets").mkdir(parents=True, exist_ok=True)
        bg = Image.new("RGBA", (540, 960), (40, 95, 165, 255))
        ImageDraw.Draw(bg).rectangle((100, 100, 440, 400), fill=(220, 235, 250, 255))
        bg.save(sdir / "assets" / "bg.png")
        # Depth map = 0 at top where titleCard sits (far sky -> max blur on world layer!)
        depth = Image.fromarray(np.linspace(0, 255, 960, dtype=np.uint8)[:, None].repeat(540, axis=1), mode="L")
        depth.save(sdir / "assets" / "depth.png")

        base_scene = {
            "id": "sc_hud",
            "name": "HUD Sharpness Over DepthDof",
            "width": 540,
            "height": 960,
            "aspect": "9:16",
            "durationMs": 1000,
            "fps": 30,
            "styleMode": "classic",
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover",
                 "keyframes": [{"t": 0, "x": 270, "y": 480, "scale": 1.0}]},
                {"id": "hdr", "type": "titleCard", "title": "EIBSEE · BAVARIA", "subtitle": "Razor Sharp",
                 "sealLabel": "v9.0", "textPosition": "top",
                 "keyframes": [{"t": 0, "x": 270, "y": 220, "scale": 1.0}]},
            ],
        }
        r_plain = np.asarray(render_scene_frame(tmp, base_scene, 200.0, width=540, gpu_accel=True).convert("L"), dtype=np.float32)
        dof_scene = {
            **base_scene,
            "fx": {"depthDof": {"depthMap": "depth.png", "focusDepth": 0.90, "blurRadius": 12.0, "focusBand": 0.10}},
        }
        r_dof = np.asarray(render_scene_frame(tmp, dof_scene, 200.0, width=540, gpu_accel=True).convert("L"), dtype=np.float32)

        def _grad_energy(crop: np.ndarray) -> float:
            gx = np.abs(np.diff(crop, axis=1)).mean()
            gy = np.abs(np.diff(crop, axis=0)).mean()
            return float(gx + gy)

        e_plain = _grad_energy(r_plain[120:320, 80:460])
        e_dof = _grad_energy(r_dof[120:320, 80:460])
        assert e_dof >= e_plain * 0.85, f"HUD titleCard blurred under depthDof: plain={e_plain:.2f}, dof={e_dof:.2f}"
    print("[PASS] v9.0 HUD overlays stay razor-sharp above fx.depthDof world blur")


def test_whisper_prompt_and_danish_roundtrip():
    if not (find_whisper_cli() and find_whisper_model(ROOT)):
        print("[SKIP] Whisper CLI/model unavailable; prompt/Danish check skipped")
        return
    with tempfile.TemporaryDirectory() as tmp:
        vo_en = os.path.join(tmp, "eibsee_en.wav")
        generate_voiceover_wav("Eibsee Bavaria, pure alpine magic in twenty twenty six.", vo_en, voice="Daniel", rate_wpm=165)
        tr_en = transcribe_audio_whisper(vo_en, language="en", root=ROOT, initial_prompt="Eibsee, Alps, Germany.")
        assert "eibsee" in tr_en["text"].lower(), f"Expected 'eibsee' with prompt hint, got: {tr_en['text']}"

        vo_da = os.path.join(tmp, "bayern_da.wav")
        generate_voiceover_wav("Velkommen til Bayern i 2026.", vo_da, voice="Sara", rate_wpm=165)
        tr_da = transcribe_audio_whisper(vo_da, language="da", root=ROOT, initial_prompt="Bayern, Tyskland.")
        txt_da = tr_da["text"].lower()
        assert "velkommen" in txt_da or "bayern" in txt_da, f"Expected Danish Whisper recognition, got: {tr_da['text']}"
    print("[PASS] v9.0 Whisper --prompt proper nouns ('Eibsee') + Danish voiceover roundtrip ('Sara')")


def test_server_v9_security_and_error_codes():
    import threading
    import urllib.error
    import urllib.request
    import server as cel_srv

    srv = cel_srv.ThreadingHTTPServer(("127.0.0.1", 0), cel_srv.CelStudioHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _req(path: str, payload: dict | None = None):
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            headers = {"Content-Type": "application/json"} if payload is not None else {}
            r = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if payload is not None else "GET")
            try:
                with opener.open(r, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "ignore")
                try:
                    return e.code, json.loads(raw)
                except Exception:
                    return e.code, {"error": raw}

        st_trav, body_trav = _req("/api/tools/depth-map", {"imagePath": "../../etc/passwd"})
        assert st_trav == 400 and "escapes workspace" in body_trav.get("error", "").lower(), f"Expected 400 traversal block, got {st_trav} {body_trav}"

        st_miss, body_miss = _req("/api/tools/transcribe", {"audioPath": "library/does_not_exist_v9_qa.wav"})
        assert st_miss == 404, f"Expected 404 for missing file, got {st_miss} {body_miss}"

        st_bench, body_bench = _req("/api/tools/benchmark-metal?w=99999&h=99999&frames=2")
        assert st_bench == 200 and body_bench.get("width", 99999) <= 2160 and body_bench.get("height", 99999) <= 2160
    finally:
        srv.shutdown()
        srv.server_close()
    print("[PASS] v9.0 HTTP security: traversal blocked (400), missing file (404), benchmark bounds clamped (<=2160)")


if __name__ == "__main__":
    test_coreml_depth_and_parallax()
    test_metal_gpu_compositor_and_benchmark()
    test_whisper_subtitles_and_voiceover_roundtrip()
    test_mcp_v90_and_system_caps()
    test_metal_fork_safety_and_warmth_parity()
    test_depth_dof_preserves_sharp_hud_overlays()
    test_whisper_prompt_and_danish_roundtrip()
    test_server_v9_security_and_error_codes()
    print("\nALL CELSTUDIO v9.0 NEURAL DEPTH, METAL GPU & SUBTITLE TESTS PASSED!")
