#!/usr/bin/env python3
"""CelStudio v11.2.0 Acceptance Suite (Milestone 1): render_profile ('proxy' | 'master').

Covers black-box Milestone 1 requirements:
1. direction.validate_direction accepts render_profile ('proxy' | 'master', default 'master',
   rejects invalid values), preserves v1.0/v1.1/v2.0 compatibility, and keeps ALLOWED_FPS=(24, 25, 30).
2. engine/blender_bridge.py (real Blender 5.3) on cel_3d_typography & style_atome_stage (hide_floor):
   proxy uses BLENDER_WORKBENCH, preserves camera/timing/framing & native RGBA transparency,
   produces non-empty visible color (not solid black hull), uses separate cache key from master,
   and leaves 0 lingering blender processes.
3. engine/reel_clips.py + engine/layouts.py + engine/preview.py:
   proxy outputs 540x960 (9:16) and 960x540 (16:9) at 15 fps (ffprobe verified), sets
   proxy_skipped_ml=True, forces render_scale=1, makes 0 ML matting/inpaint calls, and preserves
   authoring scene dimensions and keyframe framing.
"""

from __future__ import annotations

import json
import math
import os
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

import mcp_server  # noqa: E402
from engine.beats import build_beat_map  # noqa: E402
from engine.blender_bridge import render_blender_clip  # noqa: E402
from engine.direction import resolve_shot_plan, validate_direction  # noqa: E402
from engine.hero_transform import validate_transparent_rgba  # noqa: E402
import engine.layouts as layouts_mod  # noqa: E402
from engine.preview import render_film_mp4  # noqa: E402
import engine.reel_clips as reel_clips_mod  # noqa: E402
from engine.studio_fabric import ALLOWED_FPS  # noqa: E402
import engine.subject_planes as subject_planes_mod  # noqa: E402


def _assert_zero_blender_procs() -> None:
    ps = subprocess.run(["ps", "-axo", "comm=,args="], capture_output=True, text=True, check=True).stdout
    ling = [ln for ln in ps.splitlines() if "/Blender " in ln and " -b " in ln]
    assert not ling, f"Lingering headless Blender process(es): {ling}"


def _ffprobe_video_stream(mp4_path: str | Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(mp4_path)],
        text=True,
    )
    data = json.loads(raw)
    vstreams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    assert vstreams, f"No video stream in {mp4_path}"
    return vstreams[0]


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str:
        return 0.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        return float(num) / max(1.0, float(den))
    return float(rate_str)


def _make_portrait(path: Path, bg_rgb: tuple[int, int, int], fg_rgb: tuple[int, int, int]) -> Path:
    im = Image.new("RGB", (540, 960), bg_rgb)
    d = ImageDraw.Draw(im)
    d.ellipse((180, 180, 360, 360), fill=fg_rgb, outline=(25, 25, 28), width=4)
    d.rounded_rectangle((150, 350, 390, 810), radius=40, fill=fg_rgb, outline=(25, 25, 28), width=4)
    im.save(path)
    return path


def _make_drum_wav(path: Path, dur: float = 3.0, sr: int = 22050) -> Path:
    n = int(sr * dur)
    sig = np.zeros(n, dtype=np.float32)
    for beat in range(int(dur * 2)):
        i0 = int(beat * 0.5 * sr)
        L = min(int(0.10 * sr), n - i0)
        tt = np.arange(L, dtype=np.float32) / sr
        sig[i0 : i0 + L] += 0.8 * np.sin(2.0 * math.pi * 65.0 * tt) * np.exp(-tt * 28.0)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_direction_render_profile_validation_and_compat() -> None:
    assert ALLOWED_FPS == (24, 25, 30)

    # Default render_profile is "master" across v1.0, v1.1, v2.0
    for ver in ("1.0", "1.1", "2.0"):
        base: dict[str, Any] = {
            "direction_version": ver,
            "film_id": f"compat_{ver.replace('.', '_')}",
            "aspect": "9:16",
            "fps": 30,
            "acts": [{"id": "a1", "segment_range": [0, 1]}],
        }
        if ver == "2.0":
            base["events"] = {"s01": {"act_id": "a1", "layout": {"type": "full"}}}
            base["event_order"] = ["s01"]
        else:
            base["shots"] = [{"segment_index": 0, "act_id": "a1", "layout": {"type": "full"}}]
        v_def = validate_direction(base)
        assert v_def["render_profile"] == "master"

        base_proxy = {**base, "render_profile": "proxy"}
        v_px = validate_direction(base_proxy)
        assert v_px["render_profile"] == "proxy"
        assert v_px["fps"] == 30  # Authoring FPS remains in ALLOWED_FPS

    # Invalid render_profile must be rejected
    for bad_profile in ("ultra", "draft_2", 123):
        try:
            validate_direction(
                {
                    "direction_version": "2.0",
                    "film_id": "bad_prof",
                    "aspect": "9:16",
                    "fps": 24,
                    "render_profile": bad_profile,
                    "acts": [{"id": "a1", "segment_range": [0, 1]}],
                    "events": {"s01": {"act_id": "a1", "layout": {"type": "full"}}},
                    "event_order": ["s01"],
                }
            )
            raise AssertionError(f"Expected ValueError for render_profile={bad_profile!r}")
        except ValueError:
            pass

    # Proxy direction with 15 fps authoring value must still be rejected (ALLOWED_FPS unchanged)
    try:
        validate_direction(
            {
                "direction_version": "2.0",
                "film_id": "bad_fps",
                "aspect": "9:16",
                "fps": 15,
                "render_profile": "proxy",
                "acts": [{"id": "a1", "segment_range": [0, 1]}],
                "events": {"s01": {"act_id": "a1", "layout": {"type": "full"}}},
                "event_order": ["s01"],
            }
        )
        raise AssertionError("Expected ValueError for authoring fps=15")
    except ValueError:
        pass

    print("[PASS] 1. direction render_profile validation, v1.0/v1.1/v2.0 compat & ALLOWED_FPS=(24,25,30)")


def test_blender_bridge_proxy_workbench_rgba_and_cache() -> None:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        bm_path = td_path / "bm.json"
        ly_path = td_path / "ly.json"
        bm_path.write_text(
            json.dumps(
                {
                    "bpm": 120.0,
                    "duration_sec": 1.0,
                    "beats_sec": [0.0, 0.5],
                    "downbeats_sec": [0.0],
                    "kick_hits_sec": [0.0],
                    "snare_hits_sec": [0.5],
                    "energy_curve": [{"t_sec": 0.0, "energy": 0.8}],
                }
            ),
            encoding="utf-8",
        )
        ly_path.write_text(
            json.dumps(
                {
                    "words": [
                        {"word": "HELLO", "start_sec": 0.0, "end_sec": 0.4},
                        {"word": "WORLD", "start_sec": 0.4, "end_sec": 0.9},
                    ]
                }
            ),
            encoding="utf-8",
        )

        common_kwargs = dict(
            params={"font_family": "DIN Condensed Bold", "accent_color": "#FF3B30", "y_ratio": 0.36, "samples": 4},
            width=540,
            height=960,
            fps=15,
            duration_sec=2.0 / 15.0,
            beat_map_path=bm_path,
            lyrics_map_path=ly_path,
            start_sec=0.0,
            cache_dir=td_path / "bcache",
            encode_video=False,
            keep_rgba_frames=True,
        )
        r_proxy = render_blender_clip("cel_3d_typography", render_profile="proxy", **common_kwargs)
        assert r_proxy["ok"] and not r_proxy["cacheHit"]
        assert r_proxy["renderProfile"] == "proxy"
        assert r_proxy["engine"] == "BLENDER_WORKBENCH"
        assert r_proxy["transparentRgba"] is True
        assert r_proxy["rgbaValidation"]["valid"] is True

        im_px = Image.open(r_proxy["firstFramePath"]).convert("RGBA")
        assert im_px.size == (540, 960)
        assert validate_transparent_rgba(im_px)["valid"] is True
        arr = np.asarray(im_px, dtype=np.uint8)
        opaque = arr[arr[:, :, 3] > 200]
        assert len(opaque) > 50, "Expected non-empty opaque pixels in Workbench render"
        # Verify visible non-black color (show_backface_culling + diffuse_color)
        assert float(opaque[:, :3].max()) > 40.0 and float(opaque[:, :3].mean()) > 20.0, (
            f"Workbench render looks like solid black silhouette: mean={opaque[:, :3].mean():.2f}"
        )

        # Master must compute a distinct cache key and use BLENDER_EEVEE
        r_master = render_blender_clip("cel_3d_typography", render_profile="master", **common_kwargs)
        assert r_master["ok"] and not r_master["cacheHit"]
        assert r_master["renderProfile"] == "master"
        assert r_master["engine"] == "BLENDER_EEVEE"
        assert r_master["cacheKey"] != r_proxy["cacheKey"]
        assert validate_transparent_rgba(Image.open(r_master["firstFramePath"]))["valid"] is True

        # style_atome_stage with hide_floor=True in proxy mode -> transparent RGBA + Workbench
        r_stage = render_blender_clip(
            "style_atome_stage",
            params={"hide_floor": True, "samples": 4},
            width=540,
            height=960,
            fps=15,
            duration_sec=2.0 / 15.0,
            cache_dir=td_path / "bcache",
            encode_video=False,
            keep_rgba_frames=True,
            render_profile="proxy",
        )
        assert r_stage["ok"] and r_stage["renderProfile"] == "proxy"
        assert r_stage["engine"] == "BLENDER_WORKBENCH"
        assert validate_transparent_rgba(Image.open(r_stage["firstFramePath"]))["valid"] is True

    _assert_zero_blender_procs()
    print("[PASS] 2. Blender 5.3 proxy (BLENDER_WORKBENCH, RGBA, visible color, hide_floor, isolated cache, 0 procs)")


def test_proxy_pipeline_skips_ml_and_outputs_540x960_15fps() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        img1 = _make_portrait(root / "p1.png", (30, 50, 90), (220, 120, 60))
        img2 = _make_portrait(root / "p2.png", (50, 30, 70), (230, 210, 80))
        wav = _make_drum_wav(root / "beat.wav", dur=2.5)
        bmap = build_beat_map(wav, target_bpm=120.0, auto_anchor=False, max_duration_sec=2.5)
        bmap["segments"] = [
            {"start_sec": 0.0, "end_sec": 1.0, "energy_tier": "peak", "section_label": "chorus"},
            {"start_sec": 1.0, "end_sec": 2.0, "energy_tier": "rising", "section_label": "verse"},
        ]

        direction_9x16 = {
            "direction_version": "2.0",
            "film_id": "proxy_mv_9x16",
            "aspect": "9:16",
            "fps": 30,
            "render_profile": "proxy",
            "handle_pre_ms": 0,
            "handle_post_ms": 0,
            "acts": [{"id": "a1", "segment_range": [0, 2]}],
            "events": {
                "s01": {
                    "act_id": "a1",
                    "layout": {"type": "cutout_world"},
                    "images": [str(img1)],
                    "web_overlays": [
                        {
                            "template": "builtin://editorial_callout",
                            "props": {"kicker": "PROXY", "title": "Fast 15fps", "staticAtStart": True},
                        }
                    ],
                },
                "s02": {
                    "act_id": "a1",
                    "layout": {"type": "full"},
                    "images": [str(img2)],
                },
            },
            "event_order": ["s01", "s02"],
        }

        ml_calls: list[str] = []
        orig_batch = reel_clips_mod.extract_subject_planes_batch
        orig_layouts_planes = layouts_mod.extract_subject_planes
        orig_sp_planes = subject_planes_mod.extract_subject_planes

        def _fail_batch(*args: Any, **kwargs: Any) -> Any:
            ml_calls.append("extract_subject_planes_batch")
            raise AssertionError("extract_subject_planes_batch must NOT be called in proxy mode")

        def _fail_single(*args: Any, **kwargs: Any) -> Any:
            ml_calls.append("extract_subject_planes")
            raise AssertionError("extract_subject_planes must NOT be called in proxy mode")

        try:
            reel_clips_mod.extract_subject_planes_batch = _fail_batch  # type: ignore[assignment]
            layouts_mod.extract_subject_planes = _fail_single  # type: ignore[assignment]
            subject_planes_mod.extract_subject_planes = _fail_single  # type: ignore[assignment]

            # 1) Direct compile_shot_layers check: renderScale=1 in proxy vs 2 in master
            plan = resolve_shot_plan(validate_direction(direction_9x16), bmap, fallback_images=[str(img1), str(img2)])
            layers_px, fx_px = layouts_mod.compile_shot_layers(
                plan[0], 1080, 1920, 1000, assets_dir=root / "assets_px", root=root, beat_map=bmap, fps=30, render_profile="proxy"
            )
            ov_layers_px = [ly for ly in layers_px if ly.get("type") == "webOverlay"]
            assert ov_layers_px and all(int(ly.get("renderScale", 0)) == 1 for ly in ov_layers_px)
            assert fx_px.get("proxySkippedMl") is True

            # 2) Full build_music_video_clips in proxy mode
            res = reel_clips_mod.build_music_video_clips(
                str(root),
                direction_9x16,
                beat_map=bmap,
                render_clips=True,
                workers=1,
            )
            assert ml_calls == [], f"ML runner called unexpectedly in proxy mode: {ml_calls}"
            assert res["ok"] and res["clipCount"] == 2
            assert res.get("renderProfile") == "proxy" or res.get("render_profile") == "proxy"
            assert res.get("proxy_skipped_ml") is True

            mf = json.loads(Path(res["manifestPath"]).read_text(encoding="utf-8"))
            assert mf.get("render_profile") == "proxy"
            assert mf.get("proxy_skipped_ml") is True

            for clip in mf["clips"]:
                vs = _ffprobe_video_stream(clip["mp4_path"])
                assert int(vs["width"]) == 540 and int(vs["height"]) == 960, f"Expected 540x960, got {vs['width']}x{vs['height']}"
                assert abs(_parse_fps(vs.get("avg_frame_rate")) - 15.0) < 0.25, f"Expected 15 fps, got {vs.get('avg_frame_rate')}"

            # Authoring scene dimensions & keyframe positions remain in 1080x1920 authoring coords
            scene_json = json.loads((root / "scenes" / mf["clips"][0]["scene_id"] / "scene.json").read_text(encoding="utf-8"))
            assert int(scene_json["width"]) == 1080 and int(scene_json["height"]) == 1920
            assert scene_json.get("meta", {}).get("proxy_skipped_ml") is True
            assert scene_json.get("fx", {}).get("proxySkippedMl") is True

            # 3) 16:9 render_film_mp4 proxy check -> 960x540 @ 15 fps + preserved authoring keyframes
            scene_16x9 = {
                "id": "sc_16x9_px",
                "width": 1920,
                "height": 1080,
                "fps": 24,
                "durationMs": 600,
                "layers": [
                    {
                        "id": "bg",
                        "type": "image",
                        "file": str(img1),
                        "visible": True,
                        "keyframes": [
                            {"tMs": 0, "x": 960, "y": 540, "scale": 1.0, "rot": 0.0, "opacity": 1.0},
                            {"tMs": 600, "x": 960, "y": 540, "scale": 1.05, "rot": 0.0, "opacity": 1.0},
                        ],
                    }
                ],
                "fx": {},
            }
            out_16x9 = root / "out_16x9_proxy.mp4"
            r_16x9 = render_film_mp4(
                str(root),
                {"id": "f16x9", "fps": 24, "scenes": [scene_16x9]},
                str(out_16x9),
                render_profile="proxy",
                strip_audio=True,
                workers=1,
            )
            assert r_16x9["ok"] and r_16x9.get("renderProfile") == "proxy"
            vs_16x9 = _ffprobe_video_stream(out_16x9)
            assert int(vs_16x9["width"]) == 960 and int(vs_16x9["height"]) == 540
            assert abs(_parse_fps(vs_16x9.get("avg_frame_rate")) - 15.0) < 0.25
            # Original authoring keyframes untouched
            assert scene_16x9["layers"][0]["keyframes"][0]["x"] == 960
        finally:
            reel_clips_mod.extract_subject_planes_batch = orig_batch  # type: ignore[assignment]
            layouts_mod.extract_subject_planes = orig_layouts_planes  # type: ignore[assignment]
            subject_planes_mod.extract_subject_planes = orig_sp_planes  # type: ignore[assignment]

        # 4) Verify compile_shot_layers in master mode defaults webOverlay renderScale to 2
        plan_m = resolve_shot_plan(
            validate_direction(
                {
                    "direction_version": "2.0",
                    "film_id": "master_ov_scale",
                    "aspect": "9:16",
                    "fps": 30,
                    "acts": [{"id": "a1", "segment_range": [0, 1]}],
                    "events": {
                        "s01": {
                            "act_id": "a1",
                            "layout": {"type": "full"},
                            "images": [str(img2)],
                            "web_overlays": [
                                {"template": "builtin://editorial_callout", "props": {"kicker": "M", "title": "Master", "staticAtStart": True}}
                            ],
                        }
                    },
                    "event_order": ["s01"],
                }
            ),
            {"bpm": 120.0, "segments": [{"start_sec": 0.0, "end_sec": 1.0, "energy_tier": "rising", "section_label": "v"}]},
            fallback_images=[str(img2)],
        )
        layers_m, fx_m = layouts_mod.compile_shot_layers(
            plan_m[0], 1080, 1920, 1000, assets_dir=root / "assets_m", root=root, beat_map=bmap, fps=30, render_profile="master"
        )
        ov_layers_m = [ly for ly in layers_m if ly.get("type") == "webOverlay"]
        assert ov_layers_m and all(int(ly.get("renderScale", 0)) == 2 for ly in ov_layers_m)
        assert not fx_m.get("proxySkippedMl")

    print("[PASS] 3. Proxy pipeline (540x960 & 960x540 @ 15fps, proxy_skipped_ml=True, renderScale=1, 0 ML calls)")


def test_compact_mcp_profile_and_dispatch() -> None:
    expected_compact = {
        "analyze_audio_and_lyrics",
        "build_contact_sheet",
        "validate_or_patch_direction",
        "render_blender_clip",
        "motion_anchor",
        "character_studio",
        "photo_montage",
        "motion_pack",
        "hero_3d_asset",
        "flow_bridge",
        "design_critic",
        "style_pack",
        "render_cel_project",
    }
    assert (Path(ROOT) / ".appversion").read_text(encoding="utf-8").strip() == "11.2.0"

    old_prof = os.environ.get("STUDIO_MCP_PROFILE")
    old_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mcp_server.ROOT = str(root)

            # 1) Unset STUDIO_MCP_PROFILE -> defaults to production (13 tools, within 12-16)
            os.environ.pop("STUDIO_MCP_PROFILE", None)
            init_c = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert init_c["result"]["serverInfo"]["version"] == "11.2.0"

            tools_compact = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]
            compact_names = {t["name"] for t in tools_compact}
            assert compact_names == expected_compact, f"Unexpected production tools: {sorted(compact_names)}"
            assert len(tools_compact) == 14
            assert 12 <= len(tools_compact) <= 16

            # Explicit compact profile also works
            os.environ["STUDIO_MCP_PROFILE"] = "compact"
            tools_exp_compact = mcp_server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})["result"]["tools"]
            assert {t["name"] for t in tools_exp_compact} == expected_compact

            # Unrecognized profile also falls back safely to production
            os.environ["STUDIO_MCP_PROFILE"] = "invalid_profile"
            tools_fallback = mcp_server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})["result"]["tools"]
            assert {t["name"] for t in tools_fallback} == expected_compact

            # 2) Full profile -> >= 62 tools including legacy tools
            os.environ["STUDIO_MCP_PROFILE"] = "full"
            tools_full = mcp_server.handle_request({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})["result"]["tools"]
            full_names = {t["name"] for t in tools_full}
            assert len(tools_full) >= 62, f"Expected >= 62 full tools, got {len(tools_full)}"
            assert {"create_scene", "build_music_video_clips", "render_film_mp4", "render_blender_clip"} <= full_names

            # Schema size & token comparison
            compact_bytes = len(json.dumps(tools_compact, ensure_ascii=False).encode("utf-8"))
            full_bytes = len(json.dumps(tools_full, ensure_ascii=False).encode("utf-8"))
            assert compact_bytes < full_bytes * 0.35, f"Compact schema not compact enough: {compact_bytes} vs {full_bytes}"
            print(
                f"[INFO] CelStudio MCP schema: compact={len(tools_compact)} tools ({compact_bytes} bytes, ~{compact_bytes // 4} tok) "
                f"vs full={len(tools_full)} tools ({full_bytes} bytes, ~{full_bytes // 4} tok)"
            )

            # 3) Functional tools/call smoke tests while STUDIO_MCP_PROFILE is unset (compact mode)
            os.environ.pop("STUDIO_MCP_PROFILE", None)

            def _call(name: str, arguments: dict[str, Any], rid: int) -> dict[str, Any]:
                resp = mcp_server.handle_request(
                    {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                )
                assert "error" not in resp, f"MCP error on {name}: {resp}"
                txt = resp["result"]["content"][0]["text"]
                return json.loads(txt)

            # 3a) validate_or_patch_direction (validate + dry-run RFC 6902 patch)
            v2_dir = {
                "direction_version": "2.0",
                "film_id": "mcp_compact_test",
                "aspect": "9:16",
                "fps": 24,
                "pacing_mode": "scene_timed",
                "acts": [{"id": "a1", "segment_range": [0, 1]}],
                "events": {"s01": {"act_id": "a1", "duration_sec": 2.0, "layout": {"type": "full"}}},
                "event_order": ["s01"],
            }
            r_val = _call("validate_or_patch_direction", {"action": "validate", "direction": v2_dir}, 10)
            assert r_val.get("ok") is True
            r_pat = _call(
                "validate_or_patch_direction",
                {
                    "action": "patch",
                    "direction": v2_dir,
                    "patch": [{"op": "replace", "path": "/events/s01/duration_sec", "value": 2.5}],
                    "dryRun": True,
                },
                11,
            )
            assert r_pat.get("ok") is True
            patched_doc = r_pat.get("direction") or r_pat.get("patchedDirection") or {}
            assert abs(patched_doc["events"]["s01"]["duration_sec"] - 2.5) < 1e-6

            # 3b) analyze_audio_and_lyrics
            wav = _make_drum_wav(root / "mcp_beat.wav", dur=2.0)
            r_aud = _call("analyze_audio_and_lyrics", {"audioPath": str(wav), "targetBpm": 120.0, "autoAnchor": False}, 12)
            assert r_aud.get("ok") is True or "bpm" in r_aud or "beatMap" in r_aud

            # 3c) build_contact_sheet
            mdir = root / "photos"
            mdir.mkdir(parents=True, exist_ok=True)
            _make_portrait(mdir / "a.png", (30, 40, 80), (220, 130, 70))
            _make_portrait(mdir / "b.png", (40, 70, 50), (210, 200, 90))
            r_cs = _call("build_contact_sheet", {"mediaDir": str(mdir)}, 13)
            assert r_cs.get("ok") is True

            # 3d) Legacy tool dispatch still works in compact mode
            r_leg = _call("list_project", {}, 14)
            assert isinstance(r_leg, dict) and r_leg.get("ok") is True
    finally:
        mcp_server.ROOT = old_root
        if old_prof is None:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
        else:
            os.environ["STUDIO_MCP_PROFILE"] = old_prof

    print("[PASS] 4. Production/compact MCP profile (13 curated tools vs >=62 full, v11.2.0, tools/call & legacy dispatch)")


if __name__ == "__main__":
    test_direction_render_profile_validation_and_compat()
    test_blender_bridge_proxy_workbench_rgba_and_cache()
    test_proxy_pipeline_skips_ml_and_outputs_540x960_15fps()
    test_compact_mcp_profile_and_dispatch()
    print("\nALL CELSTUDIO v11.2.0 PROXY & COMPACT MCP TESTS PASSED!")
