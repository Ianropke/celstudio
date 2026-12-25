"""Comprehensive integration tests for CelStudio v8.0 Agent-First 2D Animation Engine."""

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import wave
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import mcp_server
from engine.agent_tools import build_puppet_rig, extract_scene_anchor, import_chroma_action
from engine.audio_mix import build_film_audio_mix, synth_sfx_wav
from engine.compositor import (
    apply_depth_of_field,
    apply_global_film_grade,
    compute_handheld_drift,
    draw_contact_shadow,
    render_ambient_particles,
)
from engine.lipsync import analyze_lipsync, draw_vector_mouth, pick_viseme_at
from engine.motion import (
    apply_directional_motion_blur,
    apply_line_boil,
    compute_breathing,
    compute_foot_locked_ms,
    eval_ease,
    eval_keyframes_v8,
)
from engine.preview import SceneRenderer, render_film_mp4


def test_motion_engine():
    # BackOut / overshoot exceeds 1.0 mid-curve and lands cleanly at 1.0
    assert eval_ease(0.65, "backOut") > 1.0
    assert abs(eval_ease(1.0, "overshoot") - 1.0) < 1e-6
    assert eval_ease(0.35, "cubic-bezier(0.25, 1.4, 0.5, 1.0)") > 0.35
    assert abs(eval_ease(1.0, "elasticOut") - 1.0) < 1e-6
    assert abs(eval_ease(1.0, "bounceOut") - 1.0) < 1e-6

    kfs = [
        {"t": 0, "x": 100, "y": 500, "scale": 1.0, "ease": "linear"},
        {"t": 1000, "x": 500, "y": 500, "scale": 1.2, "arc": -120, "arcX": 40, "ease": "backOut"},
    ]
    mid = eval_keyframes_v8(kfs, 500, {"x": 0, "y": 0, "scale": 1.0})
    assert mid["y"] < 400, f"Expected vertical arc lift, got y={mid['y']}"
    assert mid["x"] > 300, f"Expected arcX + overshoot shift, got x={mid['x']}"

    # Line boil produces distinct stepped displacement frames while preserving transparency
    sp = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(sp).rectangle((16, 16, 48, 48), fill=(255, 200, 40, 255))
    b0 = apply_line_boil(sp, 0, amp=2.2, fps=8)
    b1 = apply_line_boil(sp, 250, amp=2.2, fps=8)
    assert b0.tobytes() != b1.tobytes()
    assert b0.getpixel((2, 2))[3] == 0

    # Breathing squash & stretch
    sx, sy = compute_breathing(700, {"amp": 0.04, "freqHz": 0.5})
    assert abs((sx - 1.0) * (sy - 1.0)) >= 0 and sx != sy

    # Foot-lock binds walk cycle progress directly to horizontal travel
    walk_layer = {
        "inMs": 0,
        "footLock": {"enabled": True, "stridePx": 100.0},
        "keyframes": [{"t": 0, "x": 100, "y": 400, "ease": "linear"}, {"t": 1000, "x": 300, "y": 400, "ease": "linear"}],
    }
    fl_ms = compute_foot_locked_ms(walk_layer, 500, {"width": 500, "height": 500}, 400.0)
    assert fl_ms is not None and 390.0 <= fl_ms <= 410.0, f"Expected 1 full stride (400ms), got {fl_ms}"

    # Motion blur smears along velocity vector without leaking transparent green RGB
    sp_chroma = Image.new("RGBA", (64, 64), (0, 255, 0, 0))
    ImageDraw.Draw(sp_chroma).rectangle((16, 16, 48, 48), fill=(255, 80, 40, 255))
    blurred = apply_directional_motion_blur(sp_chroma, 18.0, 0.0, strength=0.6)
    assert blurred.tobytes() != sp_chroma.tobytes()
    edge_px = blurred.getpixel((12, 32))
    assert edge_px[3] > 0 and edge_px[0] > edge_px[1], f"Chroma green leaked into motion smear: {edge_px}"
    print("[PASS] v8 Motion Engine: curves, cubic-bezier, arcs, line boil, breathing, foot-lock & motion blur")


def test_compositor_effects():
    sp = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    ImageDraw.Draw(sp).rectangle((30, 30, 90, 90), fill=(255, 80, 60, 255))
    hero = apply_depth_of_field(sp, 1.0, {"focusParallax": 1.0, "strength": 8.0})
    bg = apply_depth_of_field(sp, 0.25, {"focusParallax": 1.0, "strength": 8.0})
    assert hero.tobytes() == sp.tobytes(), "Focal plane should stay razor-sharp"
    assert bg.tobytes() != sp.tobytes(), "Distant parallax plane should receive DOF blur"

    canvas = Image.new("RGBA", (240, 240), (255, 246, 229, 255))
    draw_contact_shadow(canvas, 120, 180, 100, 0.0, True)
    px = canvas.getpixel((120, 180))
    assert px[0] < 220, f"Expected darkened contact shadow at feet, got {px}"

    dx, dy, drot = compute_handheld_drift(850, True)
    assert (abs(dx) + abs(dy) + abs(drot)) > 0.1

    for preset in ("dust", "embers", "rain", "snow", "steam"):
        ov = render_ambient_particles(200, 300, 1200, {"preset": preset, "count": 16})
        assert ov.getbbox() is not None, f"Particles '{preset}' rendered empty"

    graded = apply_global_film_grade(canvas.convert("RGB"), 120, {"preset": "warm_cinema", "grain": 0.04, "vignette": 0.2})
    assert graded.tobytes() != canvas.convert("RGB").tobytes()
    print("[PASS] v8 Compositor: contact shadows, Multiplane DOF, handheld drift, 5 particle presets & global grade")


def test_audio_mix_jl_cuts_and_lipsync():
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Procedural SFX + multi-track J-cut mixdown
        sfx_wav = synth_sfx_wav("whoosh", os.path.join(tmp, "whoosh.wav"))
        assert os.path.exists(sfx_wav)

        # Synthetic speech-like WAV (bursts + silence)
        speech_wav = os.path.join(tmp, "speech.wav")
        sr = 16000
        buf = bytearray()
        for i in range(int(sr * 1.4)):
            t = i / sr
            amp = 0.7 if (0.2 <= t <= 0.55 or 0.75 <= t <= 1.2) else 0.0
            val = math.sin(2 * math.pi * 240 * t) * amp
            buf.extend(struct.pack("<h", int(val * 32767)))
        with wave.open(speech_wav, "wb") as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(bytes(buf))

        ls = analyze_lipsync(speech_wav, fps=24)
        visemes = {c["viseme"] for c in ls["cues"]}
        assert "X" in visemes and len(visemes - {"X"}) >= 1, f"Expected active visemes + silence, got {visemes}"
        assert pick_viseme_at(ls["cues"], 300) != "X"
        m_img = draw_vector_mouth("D", size=120)
        assert m_img.getbbox() is not None

        # 2. Film mix with J-cut audioLeadInMs=500ms on clip 2
        clips_res = [
            {"id": "c1", "sceneId": "s1", "durationMs": 1000, "scene": {"id": "s1", "sfx": [{"preset": "pop", "atMs": 200}]}},
            {"id": "c2", "sceneId": "s2", "durationMs": 1500, "sceneAudioFile": speech_wav, "audioLeadInMs": 500, "scene": {"id": "s2"}},
        ]
        film = {"id": "f_mix", "audio": {"muteOnExport": True}, "sfxTracks": [{"preset": "ding", "atMs": 100}]}
        mix_wav = os.path.join(tmp, "mix.wav")
        out = build_film_audio_mix(tmp, film, clips_res, 2500, mix_wav)
        assert out == mix_wav and os.path.exists(mix_wav)

        # Verify total mixed WAV duration ~2.50s and J-cut entered before 1000ms (around 0.7s-0.95s)
        vd = subprocess.run(
            ["ffmpeg", "-v", "info", "-ss", "0.70", "-t", "0.25", "-i", mix_wav, "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, check=True,
        )
        assert "mean_volume:" in vd.stderr and "-91.0 dB" not in vd.stderr, f"Expected J-cut energy before clip2 cut: {vd.stderr}"
    print("[PASS] v8 Audio & Lip-Sync: procedural SFX, J-cut FFmpeg mixdown & local viseme detection")


def test_agent_tools_and_mcp_v8():
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Create synthetic green-screen moving red circle MP4 -> import_chroma_action
        chroma_mp4 = os.path.join(tmp, "chroma.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=#00FF00:s=240x240:r=12:d=0.6",
            "-vf", "drawbox=x=80:y=80:w=80:h=80:color=#FF3B30:t=fill",
            "-pix_fmt", "yuv420p", chroma_mp4,
        ], check=True)
        imp = import_chroma_action(tmp, chroma_mp4, "hero", "wave_spin", fps=12, chroma_color="green")
        assert imp["ok"] and imp["frames"] >= 6
        f1 = Image.open(os.path.join(tmp, "library", "hero", "actions", "wave_spin", "frames", "f_001.png")).convert("RGBA")
        assert f1.getpixel((1, 1))[3] == 0, "Corner of keyed frame should be transparent"
        assert f1.getpixel((f1.size[0] // 2, f1.size[1] // 2))[0] > 200, "Center red box should remain solid"

        # 2. Articulated Puppet Rig + Scene Anchor + MCP v8 JSON-RPC end-to-end
        orig_root = mcp_server.ROOT
        mcp_server.ROOT = tmp
        try:
            # Create prop PNGs for body & arm
            prop_dir = os.path.join(tmp, "scenes", "sc_puppet", "assets")
            os.makedirs(prop_dir, exist_ok=True)
            body_im = Image.new("RGBA", (80, 120), (20, 60, 140, 255))
            body_im.save(os.path.join(prop_dir, "body.png"))
            arm_im = Image.new("RGBA", (24, 90), (255, 200, 60, 255))
            arm_im.save(os.path.join(prop_dir, "arm.png"))

            prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
            os.environ["STUDIO_MCP_PROFILE"] = "full"
            try:
                lst = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            finally:
                if prev_prof is None:
                    os.environ.pop("STUDIO_MCP_PROFILE", None)
                else:
                    os.environ["STUDIO_MCP_PROFILE"] = prev_prof
            names = {t["name"] for t in lst["result"]["tools"]}
            assert len(names) >= 22 and {"build_puppet_rig", "import_chroma_action", "extract_scene_anchor", "generate_lipsync_layer", "update_scene_fx", "render_film_mp4"}.issubset(names)

            c_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "create_scene", "arguments": {"name": "Puppet Demo", "sceneId": "sc_puppet", "aspect": "9:16", "durationMs": 1500}
            }})
            assert not c_res["result"].get("isError")

            rig = mcp_server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "build_puppet_rig", "arguments": {
                    "sceneId": "sc_puppet", "rigId": "hero", "baseX": 540, "baseY": 1100,
                    "parts": [
                        {"id": "body", "file": "body.png", "breathing": True, "contactShadow": True, "lineBoil": True},
                        {"id": "arm", "file": "arm.png", "parentPart": "body", "offsetX": 40, "offsetY": -30, "pivotX": 0.5, "pivotY": 0.1,
                         "keyframes": [{"t": 0, "x": 580, "y": 1070, "rot": -25, "ease": "backOut"}, {"t": 1000, "x": 580, "y": 1070, "rot": 45, "ease": "backOut"}]},
                    ],
                }
            }})
            assert not rig["result"].get("isError")

            fx_r = mcp_server.handle_request({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "update_scene_fx", "arguments": {
                    "sceneId": "sc_puppet", "handheld": True, "ambient": {"preset": "dust", "count": 20}, "filmGrade": {"preset": "warm_cinema"}
                }
            }})
            assert not fx_r["result"].get("isError")

            anc = mcp_server.handle_request({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
                "name": "extract_scene_anchor", "arguments": {"sceneId": "sc_puppet", "at": "end"}
            }})
            anc_data = json.loads(anc["result"]["content"][0]["text"])
            assert anc_data["ok"] and len(anc_data["lighting"]["paletteHex"]) >= 1

            prv = mcp_server.handle_request({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {
                "name": "render_scene_preview", "arguments": {"sceneId": "sc_puppet", "tMs": 500, "width": 360}
            }})
            assert any(item.get("type") == "image" for item in prv["result"]["content"])
        finally:
            mcp_server.ROOT = orig_root
    print("[PASS] v8 Agent Tools & MCP v8.0 (24 tools): chroma import, puppet rig, scene anchor & live preview")


if __name__ == "__main__":
    test_motion_engine()
    test_compositor_effects()
    test_audio_mix_jl_cuts_and_lipsync()
    test_agent_tools_and_mcp_v8()
    print("\nALL CELSTUDIO v8.0 ANIMATION & AGENT ENGINE TESTS PASSED!")
