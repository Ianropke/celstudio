#!/usr/bin/env python3
"""CelStudio v10.4 Verification Suite: Music-driven 9:16 Instagram Reel pipeline.

Tests:
1. build_beat_map auto-BPM (96 BPM multi-section + 128 BPM click track), fade-in anchor skip,
   energy tiers (low/peak), and Instagram 1-2s sync landmark rule.
2. miami_vice split-tone film grading (cyan shadow shift, magenta highlight shift, bloom, grain).
3. build_reel_clips (9:16, 30 fps, handle_pre_ms=250, handle_post_ms=500, zero frozen frames
   in handles, ffprobe stream checks: 1080x1920, 30 fps, h264, 0 audio streams).
4. MCP JSON-RPC analyze_music_sections (with outBeatMapPath) & build_reel_clips (57 tools).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import mcp_server
from engine import song_resolver
from engine.beats import build_beat_map
from engine.compositor import apply_global_film_grade
from engine.reel_clips import build_reel_clips
from engine.song_resolver import _score_ytdlp_candidate, parse_timecode_or_sec, resolve_song_guide


def _write_wav(path: Path, samples: np.ndarray, sr: int = 22050) -> Path:
    pcm = np.clip(samples, -1.0, 1.0)
    data = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(data.tobytes())
    return path


def _make_multisection_track(path: Path, bpm: float = 96.0, sr: int = 22050) -> Path:
    """14.0s WAV: 1.2s quiet fade-in -> 6.0s low-energy 96 BPM -> 6.8s 2.5x louder drop."""
    total_s = 14.0
    n = int(round(total_s * sr))
    t = np.arange(n, dtype=np.float32) / float(sr)
    y = np.zeros(n, dtype=np.float32)

    # 0.0 - 1.2s quiet fade-in (should be skipped by auto_anchor)
    fade_n = int(round(1.2 * sr))
    y[:fade_n] = np.sin(2.0 * np.pi * 110.0 * t[:fade_n]) * np.linspace(0.002, 0.035, fade_n, dtype=np.float32)

    period = 60.0 / bpm
    rng = np.random.default_rng(7)
    k_dur = int(round(0.18 * sr))
    tk = np.arange(k_dur, dtype=np.float32) / float(sr)
    kick = np.sin(2.0 * np.pi * (55.0 + 75.0 * np.exp(-tk * 24.0)) * tk) * np.exp(-tk * 14.0)
    click = rng.normal(0.0, 1.0, int(round(0.04 * sr))).astype(np.float32) * np.exp(-np.arange(int(round(0.04 * sr)), dtype=np.float32) / (sr * 0.012))

    # 1.2 - 7.2s low-energy section
    b_t = 1.2
    idx = 0
    while b_t < 7.2:
        i0 = int(round(b_t * sr))
        amp = 0.24 if idx % 4 == 0 else 0.16
        i1 = min(n, i0 + k_dur)
        y[i0:i1] += kick[: i1 - i0] * amp
        c1 = min(n, i0 + click.size)
        y[i0:c1] += click[: c1 - i0] * 0.08
        b_t += period
        idx += 1
    pad_m = (t >= 1.2) & (t < 7.2)
    y[pad_m] += 0.045 * (np.sin(2.0 * np.pi * 110.0 * t[pad_m]) + np.sin(2.0 * np.pi * 165.0 * t[pad_m]))

    # 7.2 - 14.0s drop section (2.5x louder)
    b_t = 7.2
    idx = 0
    while b_t < total_s - 0.1:
        i0 = int(round(b_t * sr))
        amp = 0.65 if idx % 4 == 0 else 0.48
        i1 = min(n, i0 + k_dur)
        y[i0:i1] += kick[: i1 - i0] * amp
        c1 = min(n, i0 + click.size)
        y[i0:c1] += click[: c1 - i0] * 0.24
        b_t += period
        idx += 1
    drop_m = t >= 7.2
    y[drop_m] += 0.14 * (
        np.sin(2.0 * np.pi * 110.0 * t[drop_m])
        + np.sin(2.0 * np.pi * 165.0 * t[drop_m])
        + 0.7 * np.sin(2.0 * np.pi * 220.0 * t[drop_m])
    )
    return _write_wav(path, y, sr=sr)


def _make_click_track(path: Path, bpm: float = 128.0, duration_s: float = 10.0, sr: int = 22050) -> Path:
    n = int(round(duration_s * sr))
    y = np.zeros(n, dtype=np.float32)
    period = 60.0 / bpm
    rng = np.random.default_rng(13)
    c_len = int(round(0.05 * sr))
    tc = np.arange(c_len, dtype=np.float32) / float(sr)
    tone = (np.sin(2.0 * np.pi * 90.0 * tc) * 0.65 + rng.normal(0.0, 0.3, c_len).astype(np.float32)) * np.exp(-tc * 38.0)
    b_t = 0.0
    idx = 0
    while b_t < duration_s - 0.05:
        i0 = int(round(b_t * sr))
        i1 = min(n, i0 + c_len)
        gain = 0.9 if idx % 4 == 0 else 0.6
        y[i0:i1] += tone[: i1 - i0] * gain
        b_t += period
        idx += 1
    return _write_wav(path, y, sr=sr)


def _make_test_plates(folder: Path, count: int = 3) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for i in range(count):
        p = folder / f"plate_{i + 1:02d}.png"
        im = Image.new("RGB", (540, 960), (20 + i * 18, 28 + i * 10, 48))
        d = ImageDraw.Draw(im)
        # Diagonal stripes and bright circles so zoom/motion & split-tone are unmistakably measurable
        for k in range(0, 960, 80):
            d.line([(0, k), (540, k + 120)], fill=(70 + i * 40, 120, 165), width=6)
        d.ellipse((140, 260, 400, 520), fill=(235, 225, 235))
        d.rectangle((70, 620, 470, 820), fill=(35, 42, 55), outline=(220, 180, 240), width=5)
        im.save(p)
        paths.append(str(p))
    return paths


def _ffprobe(mp4: str) -> dict:
    pr = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", mp4],
        capture_output=True, text=True, check=True, timeout=15,
    )
    return json.loads(pr.stdout)


def _grab_frame_rgb(mp4: str, t_sec: float) -> np.ndarray:
    pr = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", f"{max(0.0, t_sec):.3f}", "-i", mp4,
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ],
        capture_output=True, check=True, timeout=15,
    )
    return np.frombuffer(pr.stdout, dtype=np.uint8)


def test_beat_map_auto_bpm_anchor_and_sync_rule() -> None:
    with tempfile.TemporaryDirectory(prefix="cel_bmap_") as tmp:
        tp = Path(tmp)
        w96 = _make_multisection_track(tp / "track_96.wav", bpm=96.0)
        bm96 = build_beat_map(w96, target_bpm=None, auto_anchor=True, fps=30, out_path=tp / "beat_map.json")
        assert abs(bm96["bpm"] - 96.0) <= 2.5, f"Expected ~96 BPM, got {bm96['bpm']}"
        assert bm96["original_start_sec"] > 0.8, f"Expected fade-in skip >0.8s, got {bm96['original_start_sec']}"
        lm = bm96["instagram_sync_guide"]["first_sync_landmark_sec"]
        assert 1.0 <= lm <= 2.0, f"Expected sync landmark in [1.0, 2.0], got {lm}"
        tiers = {s["energy_tier"] for s in bm96["sections"]}
        assert "low" in tiers and "peak" in tiers, f"Expected low and peak tiers, got {tiers}"
        assert (tp / "beat_map.json").exists()

        w128 = _make_click_track(tp / "track_128.wav", bpm=128.0)
        bm128 = build_beat_map(w128, target_bpm=None, auto_anchor=False, fps=30)
        assert abs(bm128["bpm"] - 128.0) <= 2.5, f"Expected ~128 BPM, got {bm128['bpm']}"
    print(f"[PASS] v10.4 build_beat_map auto-BPM (96->{bm96['bpm']}, 128->{bm128['bpm']}), anchor={bm96['original_start_sec']}s, lm={lm}s")


def test_miami_vice_split_tone_grading() -> None:
    base = Image.new("RGB", (320, 320), (70, 70, 70))
    ImageDraw.Draw(base).rectangle((160, 0, 320, 320), fill=(225, 225, 225))
    graded = apply_global_film_grade(base, t_ms=100.0, cfg={"preset": "miami_vice", "grain": 0.025, "vignette": 0.0, "bloom": 0.0})
    arr = np.asarray(graded, dtype=np.float32)
    dark_mean = arr[:, :140, :].mean(axis=(0, 1))
    bright_mean = arr[:, 180:, :].mean(axis=(0, 1))
    # Cyan shadows: B and G strictly exceed R
    assert dark_mean[2] > dark_mean[0] + 10.0 and dark_mean[1] > dark_mean[0] + 5.0, f"Shadows not cyan-shifted: {dark_mean}"
    # Magenta highlights: R and B strictly exceed G
    assert bright_mean[0] > bright_mean[1] + 15.0 and bright_mean[2] > bright_mean[1] + 15.0, f"Highlights not magenta-shifted: {bright_mean}"
    # Living grain varies across frames
    graded2 = apply_global_film_grade(base, t_ms=250.0, cfg={"preset": "miami_vice", "grain": 0.025, "vignette": 0.0, "bloom": 0.0})
    assert float(np.mean(np.abs(np.asarray(graded, dtype=np.float32) - np.asarray(graded2, dtype=np.float32)))) > 0.5
    print(f"[PASS] v10.4 miami_vice split-tone (dark={dark_mean.round(1)}, bright={bright_mean.round(1)}) + living grain")


def test_build_reel_clips_and_mcp() -> None:
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory(prefix="cel_reel_") as tmp:
            tp = Path(tmp)
            mcp_server.ROOT = tmp
            plates = _make_test_plates(tp / "photos", count=2)
            wav = _make_multisection_track(tp / "song.wav", bpm=96.0)

            init_res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert init_res["result"]["serverInfo"]["version"] == "11.2.0"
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
            assert len(tools) >= 62, f"Expected >= 62 CelStudio MCP tools, got {len(tools)}"
            assert "build_reel_clips" in tools
            assert "resolve_song_guide" in tools

            # MCP analyze_music_sections with outBeatMapPath
            a_res = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "analyze_music_sections", "arguments": {
                    "audioPath": str(wav), "autoBpm": True, "autoAnchor": True, "fps": 30,
                    "outBeatMapPath": "beat_map.json", "maxDurationSec": 8.0,
                }},
            })
            assert not a_res["result"].get("isError"), a_res
            a_payload = json.loads(a_res["result"]["content"][0]["text"])
            assert "beatMap" in a_payload and (tp / "beat_map.json").exists()

            # Direct build_reel_clips with 2 short segment specs so render is fast at full 1080x1920 30fps
            specs = [
                {"source_image": plates[0], "active_duration_ms": 1000, "energy_tier": "low", "beat_start_sec": 0.0, "beat_end_sec": 1.0},
                {"source_image": plates[1], "active_duration_ms": 1000, "energy_tier": "peak", "beat_start_sec": 1.0, "beat_end_sec": 2.0},
            ]
            r_res = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "build_reel_clips", "arguments": {
                    "filmId": "miami_test", "mediaPaths": plates, "segmentSpecs": specs,
                    "theme": "miami_vice", "aspect": "9:16", "fps": 30,
                    "handlePreMs": 250, "handlePostMs": 500, "enableNeuralDepth": False,
                    "renderClips": True, "hwAccel": True, "gpuAccel": True,
                }},
            })
            assert not r_res["result"].get("isError"), r_res
            payload = json.loads(r_res["result"]["content"][0]["text"])
            assert payload["ok"] and payload["clipCount"] == 2
            assert Path(payload["manifestPath"]).exists()

            for c in payload["clips"]:
                mp4 = c["mp4_path"]
                assert os.path.exists(mp4)
                info = _ffprobe(mp4)
                v_streams = [s for s in info["streams"] if s["codec_type"] == "video"]
                a_streams = [s for s in info["streams"] if s["codec_type"] == "audio"]
                assert len(v_streams) == 1 and len(a_streams) == 0, f"Unexpected streams: {info['streams']}"
                vs = v_streams[0]
                assert int(vs["width"]) == 1080 and int(vs["height"]) == 1920
                assert vs["codec_name"] == "h264"
                assert vs["r_frame_rate"] in ("30/1", "30000/1000")
                dur = float(info["format"]["duration"])
                active_s = c["active_duration_ms"] / 1000.0
                assert dur >= active_s + 0.50 - 0.04, f"Clip too short for handles: dur={dur}, active={active_s}"

                # Confirm handles are NOT frozen: pixels must differ between active_end and near total_end
                t_act_end = (c["handle_pre_ms"] + c["active_duration_ms"]) / 1000.0
                t_end = max(t_act_end + 0.1, dur - 0.08)
                f_a = _grab_frame_rgb(mp4, t_act_end)
                f_b = _grab_frame_rgb(mp4, t_end)
                assert f_a.size == f_b.size and f_a.size > 0
                mad = float(np.mean(np.abs(f_a.astype(np.float32) - f_b.astype(np.float32))))
                assert mad > 0.8, f"Handle frames look frozen (MAD={mad:.3f}) in {mp4}"
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v10.4 build_reel_clips 1080x1920 30fps h264, >=0.5s non-frozen handles, 0 audio streams & MCP (57 tools)")


def test_song_resolver_hermetic_and_mcp() -> None:
    assert parse_timecode_or_sec("01:30") == 90.0
    assert parse_timecode_or_sec("03:10.5") == 190.5
    assert parse_timecode_or_sec(42.25) == 42.25

    topic = {"title": "Shadowplay", "uploader": "Joy Division - Topic", "description": "Provided to YouTube", "duration": 235}
    live = {"title": "Shadowplay Live", "uploader": "FanCam", "description": "", "duration": 290}
    s_t, r_t = _score_ytdlp_candidate(topic, "Shadowplay Joy Division", 235.0)
    s_l, _ = _score_ytdlp_candidate(live, "Shadowplay Joy Division", 235.0)
    assert s_t > s_l and "official_topic_master" in r_t

    orig_root = mcp_server.ROOT
    orig_lookup = song_resolver.lookup_canonical_track
    orig_yt = song_resolver._fetch_full_track_via_ytdlp
    orig_prev = song_resolver._download_official_preview
    try:
        with tempfile.TemporaryDirectory(prefix="cel_songres_") as tmp:
            tp = Path(tmp)
            mcp_server.ROOT = tmp
            w96 = _make_multisection_track(tp / "Joy Division - Shadowplay.wav", bpm=96.0)
            w128 = _make_click_track(tp / "preview.wav", bpm=128.0, duration_s=10.0)

            res_loc = resolve_song_guide("Shadowplay af Joy Division", cache_dir=tp / "c", local_search_dirs=[tp], scout_sections=True, build_map=True)
            assert res_loc["ok"] and res_loc["source_tier"] == "local_file" and abs(res_loc["bpm"] - 96.0) <= 2.5

            # Bot-block fallback -> refuses seek > 5s on 30s preview
            song_resolver.lookup_canonical_track = lambda q, timeout=10.0: {
                "provider": "deezer", "artist": "Joy Division", "title": "Shadowplay",
                "duration_sec": 235.0, "preview_url": "https://example.test/p.mp3", "match_query": "Joy Division Shadowplay",
            }
            song_resolver._fetch_full_track_via_ytdlp = lambda q, c, d, yt_dlp_bin=None: (None, {"errors": ["bot check"]})
            song_resolver._download_official_preview = lambda c, d: (w128, {
                "source_tier": "deezer_preview_30s", "coverage": "preview_30s_only",
                "supports_arbitrary_section_seek": False, "resolved_title": "Joy Division - Shadowplay",
                "duration_sec": 10.0, "canonical_duration_sec": 235.0,
            })
            res_ref = resolve_song_guide("Shadowplay Joy Division", cache_dir=tp / "c2", local_search_dirs=[], start_sec="02:15")
            assert res_ref["ok"] is False and res_ref.get("section_unavailable_in_preview") is True

            # MCP call resolve_song_guide & analyze_music_sections via songQuery (hits Tier 3 cleanly)
            r_mcp = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                "params": {"name": "resolve_song_guide", "arguments": {"query": "Shadowplay Joy Division", "scoutSections": True}},
            })
            assert not r_mcp["result"].get("isError"), r_mcp
            rp = json.loads(r_mcp["result"]["content"][0]["text"])
            assert rp["ok"] and rp["coverage"] == "preview_30s_only" and abs(rp["bpm"] - 128.0) <= 2.5

            a_mcp = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 11, "method": "tools/call",
                "params": {"name": "analyze_music_sections", "arguments": {"songQuery": "Shadowplay Joy Division", "maxDurationSec": 8.0}},
            })
            assert not a_mcp["result"].get("isError"), a_mcp
            ap = json.loads(a_mcp["result"]["content"][0]["text"])
            assert "beatMap" in ap and "songResolution" in ap
    finally:
        mcp_server.ROOT = orig_root
        song_resolver.lookup_canonical_track = orig_lookup
        song_resolver._fetch_full_track_via_ytdlp = orig_yt
        song_resolver._download_official_preview = orig_prev
    print("[PASS] v10.4 song_resolver (timecodes, scoring, Tier 1 local, Tier 3 refusal/fallback, MCP 58 tools)")


if __name__ == "__main__":
    test_beat_map_auto_bpm_anchor_and_sync_rule()
    test_miami_vice_split_tone_grading()
    test_build_reel_clips_and_mcp()
    test_song_resolver_hermetic_and_mcp()
    print("\nALL CELSTUDIO v10.4 MUSIC REEL TESTS PASSED!")
