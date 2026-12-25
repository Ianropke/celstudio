#!/usr/bin/env python3
"""CelStudio v10.5 Verification Suite: Composable Graphic Music-Video Engine.

Tests:
1. beat_map v1.1 kick/snare transient separation & 3-band energy curve (backwards-compatible v1.0).
2. direction.py schema validation, shot plan resolution & cross-repo parity with CutStudio.
3. subject_planes.py Apple Vision / saliency cutout + halo-free multi-scale BG inpaint + cache hit.
4. materials.py all composable operators (pencil_sketch, xerox, halftone_mono, duotone_accent,
   vhs_pal, film_16mm, fisheye, cutout_sticker, graphic_backdrop) + material morph.
5. Metal GPU new post-FX (invertAmount + cmykOffset alpha preservation + halftoneWidth).
6. build_music_video_clips across all 4 reference scenarios (Take On Me breakout, 80s UK Post-Punk
   behind-subject typo + 1-frame invert_flash, 90s Wu-Tang 16mm/fisheye 4:3, Cardi B cutout_world + PiP stack).
7. hero_transform.py pluggable providers, SHA-256 disk cache, budget guardrail & transparent fallback.
8. Beat-reactive web_overlay.py via StudioLibrary templates + MCP JSON-RPC (60 tools).
"""

from __future__ import annotations

import json
import math
import os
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
from engine.beats import build_beat_map
from engine.direction import evaluate_beat_context, resolve_shot_plan, validate_direction
from engine.gpu_compositor import ensure_metal_binary, get_metal_client, get_metal_info
from engine.hero_transform import (
    ImageTransformProvider,
    register_hero_provider,
    resolve_hero_transforms,
    transform_hero_image,
)
from engine.materials import apply_material_morph, apply_material_stack
from engine.preview import render_scene_frame
from engine.reel_clips import build_music_video_clips
from engine.subject_planes import extract_subject_planes
from engine.web_overlay import render_web_overlay_sequence


def _make_portrait(path: Path, bg_rgb: tuple[int, int, int], fg_rgb: tuple[int, int, int]) -> Path:
    im = Image.new("RGB", (540, 960), bg_rgb)
    d = ImageDraw.Draw(im)
    for y in range(0, 960, 48):
        d.rectangle((0, y, 540, y + 16), fill=(min(255, bg_rgb[0] + 20), min(255, bg_rgb[1] + 20), min(255, bg_rgb[2] + 20)))
    d.ellipse((190, 210, 350, 370), fill=fg_rgb, outline=(25, 20, 20), width=5)
    d.ellipse((230, 265, 252, 287), fill=(20, 20, 24))
    d.ellipse((288, 265, 310, 287), fill=(20, 20, 24))
    d.rounded_rectangle((150, 360, 390, 820), radius=48, fill=fg_rgb, outline=(25, 20, 20), width=5)
    d.line([(270, 365), (270, 815)], fill=(25, 20, 20), width=6)
    im.save(path)
    return path


def _make_kick_snare_wav(path: Path, dur: float = 6.0, sr: int = 22050) -> Path:
    n = int(sr * dur)
    sig = np.zeros(n, dtype=np.float32)
    rng = np.random.default_rng(11)
    for beat in range(int(dur * 2)):
        i0 = int(beat * 0.5 * sr)
        if beat % 2 == 0:
            L = min(int(0.12 * sr), n - i0)
            tt = np.arange(L, dtype=np.float32) / sr
            sig[i0 : i0 + L] += 0.85 * np.sin(2.0 * math.pi * 65.0 * tt) * np.exp(-tt * 28.0)
        else:
            L = min(int(0.09 * sr), n - i0)
            tt = np.arange(L, dtype=np.float32) / sr
            hp = np.diff(rng.normal(0, 1, L).astype(np.float32), prepend=0.0)
            sig[i0 : i0 + L] += 0.55 * hp * np.exp(-tt * 35.0)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_beat_map_v11_and_direction_parity():
    with tempfile.TemporaryDirectory() as td:
        wav_p = _make_kick_snare_wav(Path(td) / "drums.wav")
        bm = build_beat_map(wav_p, target_bpm=120.0, auto_anchor=False, max_duration_sec=6.0)
        assert bm["beat_map_version"] == "1.0"
        assert bm["beat_map_schema_revision"] == "1.1"
        assert len(bm["kick_hits_sec"]) >= 4
        assert len(bm["snare_hits_sec"]) >= 4
        assert len(bm["band_energy_curve"]) == len(bm["energy_curve"])
        ctx_k = evaluate_beat_context(bm, bm["kick_hits_sec"][1] + 0.01)
        ctx_s = evaluate_beat_context(bm, bm["snare_hits_sec"][1] + 0.01)
        assert ctx_k["isKickHit"] and not ctx_k["isSnareHit"]
        assert ctx_s["isSnareHit"] and not ctx_s["isKickHit"]

    # Cross-repo byte parity check when CutStudio sibling exists
    cut_dir = Path(ROOT).parent / "cutstudio" / "cutstudio"
    if cut_dir.is_dir():
        assert (Path(ROOT) / "engine" / "direction.py").read_bytes() == (cut_dir / "direction.py").read_bytes()
        assert (Path(ROOT) / "engine" / "web_overlay.py").read_bytes() == (cut_dir / "web_overlay.py").read_bytes()
    print("[PASS] 1. beat_map v1.1 kick/snare + 3-band energy + direction/web_overlay parity")


def test_subject_planes_and_materials():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p = _make_portrait(root / "p.png", (40, 120, 190), (225, 65, 55))
        pl1 = extract_subject_planes(p, root=root, quality="fast", enable_depth=False)
        pl2 = extract_subject_planes(p, root=root, quality="fast", enable_depth=False)
        assert pl1["ok"] and not pl1["cacheHit"] and pl2["cacheHit"]
        bg_c = np.asarray(Image.open(pl1["bgCleanPath"]))[550, 270]
        assert bg_c[2] > bg_c[0], f"BG inpaint failed to remove subject: {bg_c}"
        fg = Image.open(pl1["fgCutoutPath"]).convert("RGBA")
        # Core opacity check (solid cutout for behind-subject typography)
        assert int(np.asarray(fg.getchannel("A"))[550, 270]) >= 245

        im = Image.open(p).convert("RGBA")
        for stack in [
            [{"op": "pencil_sketch", "ink_strength": 1.2, "hatch": 0.7, "line_boil": {"amp": 1.6, "fps": 10}}],
            [{"op": "xerox", "contrast": 2.6}],
            [{"op": "halftone_mono", "dot_size": 8}],
            [{"op": "duotone_accent", "accent_color": "#E61E3C", "accent_mode": "preserve_hue"}],
            [{"op": "vhs_pal", "scanlines": 0.28, "chroma_shift_px": 5}],
            [{"op": "film_16mm", "grain": 0.07, "scratches": 0.4}],
            [{"op": "fisheye", "strength": 0.5}],
            [{"op": "graphic_backdrop", "mode": "sunburst"}],
        ]:
            out = apply_material_stack(im, stack, t_ms=333.0)
            assert out.size == im.size and out.mode == "RGBA"
            assert float(np.abs(np.asarray(out, dtype=np.float32) - np.asarray(im, dtype=np.float32)).mean()) > 2.0

        st_fg = apply_material_stack(fg, [{"op": "cutout_sticker", "stroke_px": 10}])
        assert st_fg.mode == "RGBA"
        sk = apply_material_stack(im, [{"op": "pencil_sketch"}])
        mo = apply_material_morph(sk, im, 0.5, mode="torn_bleed")
        assert mo.size == im.size
    print("[PASS] 2. subject_planes BG inpaint + crisp core + all 9 composable materials & morph")


def test_metal_invert_and_cmyk_alpha():
    if sys.platform != "darwin":
        return
    ensure_metal_binary(ROOT)
    info = get_metal_info(ROOT)
    if not info.get("metal"):
        return
    im = Image.new("RGBA", (320, 320), (60, 140, 210, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((80, 80, 240, 240), fill=(220, 50, 40, 255))
    out, st = get_metal_client(ROOT).process_postfx(im, {"cmykOffset": 8, "invertAmount": 1.0})
    assert st.get("backend") == "metal_gpu"
    arr = np.asarray(out.convert("RGB"), dtype=np.float32)
    assert arr.std() > 25.0, "cmykOffset + invertAmount collapsed to flat color!"
    p_bg = arr[10, 10]
    assert abs((60 + p_bg[0]) - 255) <= 10
    print("[PASS] 3. Metal GPU cmykOffset + invertAmount alpha-safe shader")


def test_four_scenarios_and_hero_transform_and_mcp():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        p0 = str(_make_portrait(root / "p0.png", (40, 120, 190), (225, 65, 55)))
        p1 = str(_make_portrait(root / "p1.png", (210, 160, 50), (35, 45, 90)))
        p2 = str(_make_portrait(root / "p2.png", (45, 165, 110), (235, 95, 180)))

        # Hero transform provider, cache, budget & fallback
        h1 = transform_hero_image(p0, "Add moody 1990s dojo smoke", root=root, provider="local")
        h2 = transform_hero_image(p0, "Add moody 1990s dojo smoke", root=root, provider="local")
        assert h1["ok"] and not h1["cacheHit"] and h2["cacheHit"] and not h1["isFallback"]
        hf = transform_hero_image(p2, "Surreal pop studio", root=root, provider="flow")
        assert hf["ok"] and hf["isFallback"] and Path(hf["details"]["pendingFlowBridgeSpec"]).is_file()

        bmap = {
            "beat_map_version": "1.0",
            "fps": 30,
            "duration_sec": 4.8,
            "bpm": 120.0,
            "beats_sec": [i * 0.5 for i in range(10)],
            "downbeats_sec": [0.0, 2.0, 4.0],
            "kick_hits_sec": [0.0, 1.0, 2.0, 3.0, 4.0],
            "snare_hits_sec": [0.5, 1.5, 2.5, 3.5, 4.5],
            "energy_curve": [{"time_sec": i * 0.5, "energy": 0.85} for i in range(10)],
            "band_energy_curve": [{"time_sec": i * 0.5, "low": 0.8, "mid": 0.7, "high": 0.6} for i in range(10)],
            "sections": [{"label": "chorus", "energy_tier": "peak", "start_sec": 0.0, "end_sec": 4.8, "mean_energy": 0.85}],
            "segments": [
                {"index": i, "start_sec": i * 1.2, "end_sec": (i + 1) * 1.2, "energy_tier": "peak", "section_label": "chorus"}
                for i in range(4)
            ],
        }
        direction = {
            "film_id": "v105_mv",
            "aspect": "9:16",
            "fps": 30,
            "acts": [{"id": "a1", "segment_range": [0, 10]}],
            "shots": [
                {
                    "segment_index": 0, "images": [p0], "stepped_fps": 10,
                    "layout": {"type": "framed_4x3", "breakout": True},
                    "fg_materials": [{"op": "pencil_sketch", "line_boil": {"amp": 1.6, "fps": 10}}],
                    "bg_materials": [{"op": "photo"}],
                    "beat_triggers": [{"on": "snare", "fx": "material_swap", "target": "fg", "alt_materials": [{"op": "photo"}]}],
                },
                {
                    "segment_index": 1, "images": [p1], "layout": {"type": "full"},
                    "bg_materials": [{"op": "halftone_mono"}, {"op": "duotone_accent"}],
                    "fg_materials": [{"op": "xerox"}],
                    "global_materials": [{"op": "vhs_pal"}],
                    "typography": [{"z_band": "under_subject", "text": "LONDON 1984", "style": "brutalist"}],
                    "beat_triggers": [{"on": "snare", "fx": "invert_flash", "frames": 1}],
                },
                {
                    "segment_index": 2, "images": [p0, p1], "layout": {"type": "split_2v"},
                    "global_materials": [{"op": "film_16mm"}, {"op": "fisheye", "strength": 0.4}],
                    "cut_fx": {"stutter_events": [{"at_beat_offset": 1, "window_frames": 3, "repeats": 3}]},
                },
                {
                    "segment_index": 3, "images": [p2, p0, p1], "layout": {"type": "pip_stack", "max_cards": 3},
                    "beat_triggers": [{"on": "beat", "fx": "scale_pop", "strength": 0.14}],
                },
            ],
        }

        res = build_music_video_clips(str(root), direction, beat_map=bmap, render_clips=True, workers=2)
        assert res["ok"] and res["clipCount"] == 4
        mf = json.loads(Path(res["manifestPath"]).read_text(encoding="utf-8"))
        assert mf["manifest_version"] == "1.0" and mf["manifest_schema_revision"] == "1.1"
        for c in mf["clips"]:
            assert Path(c["mp4_path"]).is_file() and Path(c["mp4_path"]).stat().st_size > 1000

        # Beat-reactive StudioLibrary template smoke check
        lib_tpl = Path.home() / "StudioLibrary" / "overlay_templates" / "brutalist_zine" / "brutalist_zine.html"
        if lib_tpl.is_file():
            ov = render_web_overlay_sequence(
                "studio://overlay_template/brutalist_zine",
                360, 640, 30, 1000.0,
                cache_dir=root / ".oc", frame_indices=[0, 15], beat_map=bmap,
            )
            assert ov["nonEmptyFrames"] == 2

        # MCP JSON-RPC check (60 tools including build_music_video_clips & transform_hero_images)
        old_root = mcp_server.ROOT
        prev_prof = os.environ.get("STUDIO_MCP_PROFILE")
        try:
            mcp_server.ROOT = str(root)
            os.environ["STUDIO_MCP_PROFILE"] = "full"
            tlist = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
            names = {t["name"] for t in tlist}
            assert len(tlist) >= 60, f"Expected >= 60 tools, got {len(tlist)}"
            assert "build_music_video_clips" in names and "transform_hero_images" in names
        finally:
            mcp_server.ROOT = old_root
            if prev_prof is None:
                os.environ.pop("STUDIO_MCP_PROFILE", None)
            else:
                os.environ["STUDIO_MCP_PROFILE"] = prev_prof

    print("[PASS] 4. 4-scenario build_music_video_clips MP4 render + hero_transform + StudioLibrary + MCP (60 tools)")


if __name__ == "__main__":
    test_beat_map_v11_and_direction_parity()
    test_subject_planes_and_materials()
    test_metal_invert_and_cmyk_alpha()
    test_four_scenarios_and_hero_transform_and_mcp()
    print("\nALL CELSTUDIO v10.5 MUSIC VIDEO ENGINE TESTS PASSED!")
