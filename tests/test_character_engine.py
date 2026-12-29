"""Tests for CelStudio Character Engine (character_rig/1.0)."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server
from engine.character_engine import animate_character_clip, create_character_from_photos
from engine.motion_anchor import build_motion_anchor
from engine.studio_fabric import CHARACTER_RIG_SCHEMA_VERSION, StudioLibrary


def _make_person_photo(dst: Path, bg_rgb: tuple[int, int, int] = (232, 236, 242), shirt_rgb: tuple[int, int, int] = (46, 98, 168)) -> Path:
    im = Image.new("RGB", (480, 640), bg_rgb)
    dr = ImageDraw.Draw(im)
    # Head
    dr.ellipse((190, 90, 290, 195), fill=(228, 188, 158), outline=(28, 24, 22), width=4)
    # Neck
    dr.rectangle((222, 188, 258, 220), fill=(224, 182, 152))
    # Torso / suit
    dr.rounded_rectangle((150, 215, 330, 460), radius=30, fill=shirt_rgb, outline=(24, 22, 20), width=4)
    # Legs
    dr.rectangle((175, 455, 228, 600), fill=(36, 40, 48), outline=(18, 18, 20), width=3)
    dr.rectangle((252, 455, 305, 600), fill=(36, 40, 48), outline=(18, 18, 20), width=3)
    im.save(dst)
    return dst


def _make_speech_wav(dst: Path, dur_sec: float = 1.2, sr: int = 16000) -> Path:
    n = int(dur_sec * sr)
    t = np.arange(n, dtype=np.float32) / sr
    env = (np.sin(2.0 * math.pi * 2.5 * t) > 0.0).astype(np.float32)
    sig = 0.45 * env * np.sin(2.0 * math.pi * 210.0 * t)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(dst), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return dst


def _make_bg_video(dst: Path, w: int = 360, h: int = 640, fps: int = 12, frames: int = 14) -> Path:
    with tempfile.TemporaryDirectory(prefix="cel_char_bg_") as td:
        for i in range(frames):
            im = Image.new("RGB", (w, h), (38, 46, 58))
            dr = ImageDraw.Draw(im)
            cx = 90 + i * 10
            dr.rectangle((cx - 26, h // 2 - 40, cx + 26, h // 2 + 40), fill=(210, 165, 92), outline=(18, 18, 20), width=3)
            im.save(Path(td) / f"f_{i:04d}.png")
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(fps), "-i", str(Path(td) / "f_%04d.png"),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p",
                str(dst),
            ],
            check=True,
        )
    return dst


def test_create_animate_and_anchor_character() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        lib_dir = tp / "lib"
        p1 = _make_person_photo(tp / "p1.png")
        p2 = _make_person_photo(tp / "p2.png", shirt_rgb=(168, 56, 78))
        wav = _make_speech_wav(tp / "talk.wav")
        bg_mp4 = _make_bg_video(tp / "bg.mp4")

        data, sheet = create_character_from_photos(
            "Bride Host 01",
            [p1, p2],
            style="editorial_ink",
            name="Brud",
            library_root=lib_dir,
        )
        rig = data["rig"]
        assert rig["schemaVersion"] == CHARACTER_RIG_SCHEMA_VERSION
        assert rig["id"] == "bride_host_01"
        assert {"idle", "talk", "bounce", "point", "celebrate"} <= set(rig["poseBank"].keys())
        assert len(rig["palette"]) >= 1
        assert Path(data["previewSheetPath"]).is_file()
        assert sheet.size[0] >= 900

        # Ensure persisted in StudioLibrary
        lib = StudioLibrary(lib_dir)
        stored = lib.get("character", "bride_host_01", resolve_paths=True)
        assert stored["characterRig"]["schemaVersion"] == CHARACTER_RIG_SCHEMA_VERSION

        # Build MotionAnchor on bg video and composite character onto it
        anc_data, _ = build_motion_anchor(
            bg_mp4,
            "bride_track",
            mode="point",
            x_norm=90 / 360.0,
            y_norm=0.5,
            occlusion_mode="person_matte",
            track_fps=12,
            max_frames=14,
            stride_frames=3,
            library_root=lib_dir,
        )
        out_mp4 = tp / "out.mp4"
        anim_data, anim_sheet = animate_character_clip(
            "bride_host_01",
            duration_sec=1.0,
            fps=12,
            width=360,
            height=640,
            beat_map={"bpm": 120.0, "beats_sec": [0.0, 0.5, 1.0]},
            audio_path=wav,
            background_video=bg_mp4,
            motion_anchor_id=anc_data["anchor"]["id"],
            out_path=out_mp4,
            render_profile="proxy",
            library_root=lib_dir,
        )
        assert out_mp4.is_file() and out_mp4.stat().st_size > 2000
        assert anim_data["visemeCount"] > 0
        assert anim_data["motionAnchorId"] == "bride_track"
        assert anim_sheet.size[0] >= 1000
    print("[PASS] test_create_animate_and_anchor_character")


def test_mcp_character_studio_crud() -> None:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        lib_dir = str(tp / "lib")
        p1 = str(_make_person_photo(tp / "ref.png"))

        old_prof = os.environ.get("STUDIO_MCP_PROFILE")
        old_lib = os.environ.get("STUDIO_LIBRARY_DIR")
        try:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
            os.environ["STUDIO_LIBRARY_DIR"] = lib_dir
            tools = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
            assert "character_studio" in {t["name"] for t in tools}

            def _call(args: dict) -> dict:
                r = mcp_server.handle_request(
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "character_studio", "arguments": args}}
                )
                return r["result"]

            r_create = _call({"action": "create", "characterId": "band_lead", "photoPaths": [p1], "style": "cel_pop", "libraryRoot": lib_dir})
            assert json.loads(r_create["content"][0]["text"])["ok"] is True
            assert len(r_create["content"]) == 2 and r_create["content"][1]["type"] == "image"

            r_list = _call({"action": "list", "libraryRoot": lib_dir})
            assert json.loads(r_list["content"][0]["text"])["data"]["count"] == 1

            r_get = _call({"action": "get", "characterId": "band_lead", "libraryRoot": lib_dir})
            assert json.loads(r_get["content"][0]["text"])["data"]["character"]["id"] == "band_lead"

            r_prev = _call({"action": "preview", "characterId": "band_lead", "libraryRoot": lib_dir})
            assert len(r_prev["content"]) == 2 and r_prev["content"][1]["type"] == "image"

            r_anim = _call({"action": "animate", "characterId": "band_lead", "durationSec": 0.6, "width": 320, "height": 480, "libraryRoot": lib_dir})
            assert json.loads(r_anim["content"][0]["text"])["ok"] is True
            assert len(r_anim["content"]) == 2

            r_del = _call({"action": "delete", "characterId": "band_lead", "libraryRoot": lib_dir})
            assert json.loads(r_del["content"][0]["text"])["data"]["deleted"] is True

            # Bad args -> structured error envelope
            r_err = _call({"action": "create", "characterId": "", "photoPaths": [], "libraryRoot": lib_dir})
            assert json.loads(r_err["content"][0]["text"])["ok"] is False
        finally:
            if old_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = old_prof
            if old_lib is None:
                os.environ.pop("STUDIO_LIBRARY_DIR", None)
            else:
                os.environ["STUDIO_LIBRARY_DIR"] = old_lib
    print("[PASS] test_mcp_character_studio_crud")


if __name__ == "__main__":
    test_create_animate_and_anchor_character()
    test_mcp_character_studio_crud()
