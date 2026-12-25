#!/usr/bin/env python3
"""CelStudio v11.2.0 Acceptance Suite (Milestone 3): Travel Audio, Scene-Timed Pacing & Travel Overlays.

Covers black-box Milestone 3 requirements:
1. direction.validate_direction & resolve_shot_plan: accepts pacing_mode='scene_timed'
   without beat_map, validates audio_mix (music_track, voiceover_track, keep_clip_ambient,
   ambient_gain_db, ducking), and rejects invalid pacing_mode or malformed audio_mix.
2. Offline builtin://location_card & builtin://chapter_card via render_web_overlay_sequence
   (9:16, render_scale=2 master / 1 proxy, 0 blocked URLs, non-empty alpha, bbox strictly
   inside universal_ig_2026).
3. Real FFmpeg audio_mix (build_direction_audio_mix) + render_film_mp4 dual-export
   (preview_med_lyd.mp4 + instagram_lydloes.mp4) and single export with audio:
   - Single-track fallback (music-only, 0 FFmpeg errors).
   - Music (220 Hz, 4.0s) + shorter voiceover (1760 Hz, 1.4s at start_sec=1.2):
     zero truncation (~4.0s output) and ffmpeg volumedetect proves ~10-12 dB music
     ducking during active voiceover followed by clean recovery.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import engine.audio_mix as audio_mix_mod  # noqa: E402
from engine.direction import resolve_shot_plan, validate_direction  # noqa: E402
from engine.preview import render_film_mp4  # noqa: E402
from engine.reel_clips import build_music_video_clips  # noqa: E402
from engine.web_overlay import render_web_overlay_sequence, run_subtractive_overlay_qa  # noqa: E402


def _make_sine_wav(path: Path, freq_hz: float, dur_sec: float, amp: float = 0.45, sr: int = 44100) -> Path:
    n = int(sr * dur_sec)
    tt = np.arange(n, dtype=np.float32) / float(sr)
    sig = amp * np.sin(2.0 * math.pi * freq_hz * tt)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def _make_moving_mp4(path: Path, w: int = 360, h: int = 640, fps: int = 24, dur_sec: float = 2.0, freq_hz: float = 520.0) -> Path:
    n_frames = max(2, int(round(fps * dur_sec)))
    vid_only = path.with_suffix(".vid.mp4")
    proc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p", str(vid_only),
        ],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    for fi in range(n_frames):
        im = Image.new("RGB", (w, h), (30, 48, 74))
        d = ImageDraw.Draw(im)
        x = int((fi / max(1, n_frames - 1)) * (w - 80))
        d.rectangle((x, 160, x + 80, 480), fill=(215, 165, 80))
        proc.stdin.write(im.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0

    wav_tmp = path.with_suffix(".amb.wav")
    _make_sine_wav(wav_tmp, freq_hz, dur_sec, amp=0.25)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(vid_only), "-i", str(wav_tmp),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", "-shortest", str(path),
        ],
        check=True,
    )
    vid_only.unlink(missing_ok=True)
    wav_tmp.unlink(missing_ok=True)
    return path


def _ffprobe_info(mp4_path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(mp4_path)],
        text=True,
    )
    data = json.loads(raw)
    streams = data.get("streams") or []
    return {
        "video_streams": len([s for s in streams if s.get("codec_type") == "video"]),
        "audio_streams": len([s for s in streams if s.get("codec_type") == "audio"]),
        "duration_sec": float((data.get("format") or {}).get("duration") or 0.0),
    }


def _volumedetect_band_db(media_path: Path, start_sec: float, end_sec: float, center_hz: float = 220.0) -> float:
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-v", "info",
            "-i", str(media_path),
            "-af", f"atrim={start_sec}:{end_sec},asetpts=PTS-STARTPTS,bandpass=f={center_hz}:width_type=h:w=60,volumedetect",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", proc.stderr)
    assert m is not None, f"volumedetect failed to report mean_volume: {proc.stderr}"
    return float(m.group(1))


def test_direction_scene_timed_and_audio_mix_validation() -> None:
    doc = {
        "direction_version": "2.0",
        "film_id": "travel_scene_timed",
        "aspect": "9:16",
        "fps": 24,
        "pacing_mode": "scene_timed",
        "audio_mix": {
            "music_track": {"path": "/tmp/music.wav", "volume_db": -6.0, "fade_in_sec": 0.4, "fade_out_sec": 0.8, "in_sec": 0.0},
            "voiceover_track": {"path": "/tmp/vo.wav", "volume_db": 0.0, "start_sec": 1.0, "fade_in_sec": 0.05, "fade_out_sec": 0.1},
            "keep_clip_ambient": True,
            "ambient_gain_db": -10.0,
            "ducking": {"enabled": True, "threshold_db": -28.0, "reduction_db": -12.0, "attack_ms": 80, "release_ms": 450},
        },
        "acts": [{"id": "a1", "segment_range": [0, 2]}],
        "events": {
            "s01": {"act_id": "a1", "duration_sec": 2.0, "source_type": "photo", "layout": {"type": "full"}},
            "s02": {"act_id": "a1", "duration_sec": 2.0, "source_type": "photo", "layout": {"type": "full"}},
        },
        "event_order": ["s01", "s02"],
    }
    val = validate_direction(doc)
    assert val["pacing_mode"] == "scene_timed"
    assert val["audio_mix"]["keep_clip_ambient"] is True
    assert val["audio_mix"]["ducking"]["reduction_db"] == -12.0

    # resolve_shot_plan without beat_map must succeed in scene_timed mode
    plan = resolve_shot_plan(val, beat_map=None, fallback_images=["/tmp/a.jpg", "/tmp/b.jpg"])
    assert len(plan) == 2
    assert abs(plan[0]["duration_sec"] - 2.0) < 1e-6 and plan[0]["duration_ms"] == 2000
    assert abs(plan[1]["duration_sec"] - 2.0) < 1e-6 and plan[1]["duration_ms"] == 2000

    # beat_synced without beat_map and without explicit duration must fail
    try:
        resolve_shot_plan(
            {
                "direction_version": "2.0",
                "film_id": "needs_bm",
                "aspect": "9:16",
                "fps": 24,
                "pacing_mode": "beat_synced",
                "acts": [{"id": "a1", "segment_range": [0, 1]}],
                "events": {"s01": {"act_id": "a1", "layout": {"type": "full"}}},
                "event_order": ["s01"],
            },
            beat_map=None,
            fallback_images=["/tmp/a.jpg"],
        )
        raise AssertionError("Expected ValueError when beat_synced lacks beat_map and shot durations")
    except ValueError:
        pass

    # Invalid pacing_mode and malformed audio_mix must fail validation
    for bad in (
        {**doc, "pacing_mode": "random_bpm"},
        {**doc, "audio_mix": {"music_track": {"volume_db": -6.0}}},  # missing path
        {**doc, "audio_mix": {"ducking": {"enabled": True, "threshold_db": 5.0}}},  # > 0 dBFS threshold
    ):
        try:
            validate_direction(bad)
            raise AssertionError(f"Expected ValueError for invalid direction: {bad}")
        except ValueError:
            pass

    print("[PASS] 1. direction pacing_mode='scene_timed' (no beat_map) & audio_mix validation")


def test_offline_travel_location_and_chapter_cards() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        loc_props = {"location": "Mittenwald", "region": "Bavaria · Germany", "time_label": "08:40", "staticAtStart": True}
        chap_props = {"chapter_number": "ACT II", "title": "Across the Pass", "subtitle": "Morning mist", "staticAtStart": True}

        for tpl, props, role_lbl in (
            ("builtin://location_card", loc_props, "location_card"),
            ("builtin://chapter_card", chap_props, "chapter_card"),
        ):
            # Master render_scale=2
            res_m = render_web_overlay_sequence(
                tpl, 1080, 1920, 24, 500.0,
                props=props,
                cache_dir=root / f"oc_m_{role_lbl}",
                aspect="9:16",
                frame_indices=[0, 6],
                render_scale=2,
                require_non_empty=True,
            )
            assert res_m["blockedNetworkUrls"] == [], f"Blocked network URLs in {tpl}: {res_m['blockedNetworkUrls']}"
            assert res_m["nonEmptyFrames"] == 2
            im_m = Image.open(res_m["framePaths"][-1]).convert("RGBA")
            qa = run_subtractive_overlay_qa(im_m, role=role_lbl, safe_zone_profile="universal_ig_2026")
            assert qa["ok"] is True, f"{tpl} failed universal_ig_2026 QA: {qa}"
            assert not [i for i in qa["issues"] if i["severity"] in ("warning", "error")], f"Unexpected QA issues: {qa['issues']}"

            # Proxy render_scale=1
            res_p = render_web_overlay_sequence(
                tpl, 540, 960, 15, 500.0,
                props=props,
                cache_dir=root / f"oc_p_{role_lbl}",
                aspect="9:16",
                frame_indices=[0],
                render_scale=1,
                require_non_empty=True,
            )
            assert res_p["blockedNetworkUrls"] == []
            assert res_p["nonEmptyFrames"] == 1

    print("[PASS] 2. Offline builtin://location_card & builtin://chapter_card (render_scale 2/1, 0 blocked URLs, universal_ig_2026)")


def test_audio_mix_ducking_fallback_and_dual_export() -> None:
    assert hasattr(audio_mix_mod, "build_direction_audio_mix"), "build_direction_audio_mix missing in engine.audio_mix"

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        v1 = _make_moving_mp4(root / "clip1.mp4", w=360, h=640, fps=24, dur_sec=2.0, freq_hz=440.0)
        v2 = _make_moving_mp4(root / "clip2.mp4", w=360, h=640, fps=24, dur_sec=2.0, freq_hz=660.0)
        music_wav = _make_sine_wav(root / "music_220.wav", freq_hz=220.0, dur_sec=4.0, amp=0.50)
        vo_wav = _make_sine_wav(root / "vo_1760.wav", freq_hz=1760.0, dur_sec=1.4, amp=0.35)

        base_dir = {
            "direction_version": "2.0",
            "film_id": "travel_ducking_test",
            "aspect": "9:16",
            "fps": 24,
            "pacing_mode": "scene_timed",
            "handle_pre_ms": 0,
            "handle_post_ms": 0,
            "acts": [{"id": "a1", "segment_range": [0, 2]}],
            "events": {
                "s01": {
                    "act_id": "a1",
                    "duration_sec": 2.0,
                    "source_type": "video",
                    "source_video": str(v1),
                    "layout": {"type": "full"},
                    "web_overlays": [{"template": "builtin://location_card", "props": {"location": "Alps", "region": "DE"}}],
                },
                "s02": {
                    "act_id": "a1",
                    "duration_sec": 2.0,
                    "source_type": "video",
                    "source_video": str(v2),
                    "layout": {"type": "full"},
                    "web_overlays": [{"template": "builtin://chapter_card", "props": {"chapter_number": "02", "title": "The Valley"}}],
                },
            },
            "event_order": ["s01", "s02"],
        }

        # 1) Single-track fallback (music only, no voiceover, no ambient) -> single export with audio
        dir_music_only = {
            **base_dir,
            "audio_mix": {
                "music_track": {"path": str(music_wav), "volume_db": -3.0, "fade_in_sec": 0.05, "fade_out_sec": 0.05},
                "keep_clip_ambient": False,
                "ducking": {"enabled": True, "threshold_db": -28.0, "reduction_db": -12.0, "attack_ms": 50, "release_ms": 250},
            },
        }
        res_single_build = build_music_video_clips(str(root / "proj_single"), dir_music_only, beat_map=None, render_clips=False)
        assert res_single_build["ok"] and len(res_single_build["scenes"]) == 2
        single_mp4 = root / "single_with_audio.mp4"
        r_single = render_film_mp4(
            str(root / "proj_single"),
            {
                "id": "travel_single",
                "fps": 24,
                "scenes": res_single_build["scenes"],
                "audio_mix": dir_music_only["audio_mix"],
            },
            str(single_mp4),
            render_profile="proxy",
            dual_export=False,
            workers=1,
        )
        assert r_single["ok"]
        info_single = _ffprobe_info(single_mp4)
        assert info_single["audio_streams"] == 1
        assert abs(info_single["duration_sec"] - 4.0) < 0.25

        # 2) Music + shorter voiceover (1.4s at start_sec=1.2) -> sidechaincompress ducking + dual_export
        dir_duck = {
            **base_dir,
            "audio_mix": {
                "music_track": {"path": str(music_wav), "volume_db": -3.0, "fade_in_sec": 0.05, "fade_out_sec": 0.05},
                "voiceover_track": {"path": str(vo_wav), "volume_db": 0.0, "start_sec": 1.2, "fade_in_sec": 0.02, "fade_out_sec": 0.02},
                "keep_clip_ambient": False,
                "ducking": {"enabled": True, "threshold_db": -28.0, "reduction_db": -12.0, "attack_ms": 40, "release_ms": 220},
            },
        }
        res_duck_build = build_music_video_clips(str(root / "proj_duck"), dir_duck, beat_map=None, render_clips=False)
        assert res_duck_build["ok"] and len(res_duck_build["scenes"]) == 2

        preview_mp4 = root / "preview_med_lyd.mp4"
        silent_mp4 = root / "instagram_lydloes.mp4"
        r_dual = render_film_mp4(
            str(root / "proj_duck"),
            {
                "id": "travel_duck",
                "fps": 24,
                "scenes": res_duck_build["scenes"],
                "audio_mix": dir_duck["audio_mix"],
            },
            str(preview_mp4),
            render_profile="proxy",
            dual_export=True,
            silent_out_mp4=str(silent_mp4),
            workers=1,
        )
        assert r_dual["ok"]
        info_prev = _ffprobe_info(preview_mp4)
        info_sil = _ffprobe_info(silent_mp4)
        assert info_prev["audio_streams"] == 1 and info_prev["video_streams"] == 1
        assert info_sil["audio_streams"] == 0 and info_sil["video_streams"] == 1
        assert abs(info_prev["duration_sec"] - 4.0) < 0.25, f"Short voiceover truncated mix: dur={info_prev['duration_sec']}"

        # Verify ~10-12 dB music ducking during VO (1.5..2.3s) and recovery after (3.1..3.7s)
        db_pre = _volumedetect_band_db(preview_mp4, 0.3, 1.0, center_hz=220.0)
        db_during = _volumedetect_band_db(preview_mp4, 1.5, 2.3, center_hz=220.0)
        db_after = _volumedetect_band_db(preview_mp4, 3.1, 3.7, center_hz=220.0)
        drop_db = db_pre - db_during
        recovery_diff = abs(db_pre - db_after)
        assert 7.5 <= drop_db <= 16.0, f"Expected ~10-12 dB ducking drop, got {drop_db:.2f} dB (pre={db_pre:.2f}, during={db_during:.2f})"
        assert recovery_diff <= 3.0, f"Expected music recovery after VO, pre={db_pre:.2f}, after={db_after:.2f}"

    print(f"[PASS] 3. FFmpeg sidechaincompress ducking (drop={drop_db:.2f} dB, recovery={recovery_diff:.2f} dB), fallback & dual-export")


if __name__ == "__main__":
    test_direction_scene_timed_and_audio_mix_validation()
    test_offline_travel_location_and_chapter_cards()
    test_audio_mix_ducking_fallback_and_dual_export()
    print("\nALL CELSTUDIO v11.2.0 MILESTONE 3 TRAVEL AUDIO & OVERLAYS TESTS PASSED!")
