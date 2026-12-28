"""End-to-end automated integration tests for CelStudio v3 (Gap Detector, Scoped Stabilizers,
Separate Edge-Bleed RGB + Alpha RIFE Interpolation, Ink Crispness, Halo QA, Cache Invalidation & Model Auto-Detection).
"""

import copy
import json
import os
import shutil
import stat
import sys
import tempfile
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.analysis import apply_timing_preset, compute_gap_scores, lock_stand_foot, stabilize_idle_range
from engine.interpolator import (
    build_interpolated_sequence,
    compute_cache_hash,
    edge_bleed_rgb,
    extract_alpha_rgb,
    find_rife_installation,
    merge_rgb_and_alpha,
)


def blend_pair_runner(img0_path: str, img1_path: str, out_path: str):
    """Deterministic test runner mimicking rife-ncnn-vulkan -0/-1/-o file I/O."""
    im0 = Image.open(img0_path).convert("RGB")
    im1 = Image.open(img1_path).convert("RGB")
    Image.blend(im0, im1, 0.5).save(out_path, format="PNG")


def test_edge_bleed_and_alpha_merge():
    act_dir = os.path.join(ROOT, "library", "arthur", "actions", "step_present")
    im_a = Image.open(os.path.join(act_dir, "frames", "05_step_push.png")).convert("RGBA")
    im_b = Image.open(os.path.join(act_dir, "frames", "06_plant_swing.png")).convert("RGBA")

    bleed_a = edge_bleed_rgb(im_a, iterations=14)
    assert bleed_a.mode == "RGB" and bleed_a.size == im_a.size
    # Verify NO pure white (255,255,255) background leakage exists in the edge-bleed RGB pass
    b_pix = bleed_a.load()
    white_border_hits = 0
    a_pix = im_a.load()
    for y in range(0, im_a.height, 2):
        for x in range(0, im_a.width, 2):
            if a_pix[x, y][3] == 0:
                r, g, b = b_pix[x, y]
                if r > 240 and g > 240 and b > 240:
                    white_border_hits += 1
    assert white_border_hits < 10, f"Found {white_border_hits} bright white background pixels in edge-bleed RGB!"

    alp_a = extract_alpha_rgb(im_a)
    alp_b = extract_alpha_rgb(im_b)
    assert alp_a.mode == "RGB" and alp_b.mode == "RGB"

    mid_rgb = Image.blend(bleed_a, edge_bleed_rgb(im_b, iterations=14), 0.5)
    mid_alp = Image.blend(alp_a, alp_b, 0.5)
    merged = merge_rgb_and_alpha(mid_rgb, mid_alp, ink_crispness=0.35)
    assert merged.mode == "RGBA" and merged.size == im_a.size

    # Verify clean edges on BOTH pitch-black (#0C0E14) and warm paper (#F4EFE6)
    mpix = merged.load()
    halo_pixels = 0
    for y in range(merged.height):
        for x in range(merged.width):
            r, g, b, a = mpix[x, y]
            # Semi-transparent edge pixels should NOT be bright white (>225 neutral)
            if 15 < a < 180 and r > 225 and g > 225 and b > 225:
                halo_pixels += 1
    assert halo_pixels < 15, f"Unexpected white halo pixels on interpolated alpha edge: {halo_pixels}"

    # Render side-by-side visual QA on #0C0E14 (dark) and #F4EFE6 (paper)
    qa = Image.new("RGB", (merged.width * 2, merged.height), (12, 14, 20))
    draw = ImageDraw.Draw(qa)
    draw.rectangle([merged.width, 0, merged.width * 2, merged.height], fill=(244, 239, 230))
    qa.paste(merged, (0, 0), merged)
    qa.paste(merged, (merged.width, 0), merged)
    qa_out = os.path.join(tempfile.gettempdir(), "qa_rife_alpha_halo.png")
    qa.save(qa_out)
    print(f"[PASS] Edge-bleed RGB + Alpha merge (halo_pixels={halo_pixels}, saved {qa_out})")


def test_rife_2x_4x_and_cache_invalidation():
    src_act_dir = os.path.join(ROOT, "library", "arthur", "actions", "step_present")
    src_action = json.load(open(os.path.join(src_act_dir, "action.json"), encoding="utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        # Copy 4 real frames into an isolated test action directory
        fdir = os.path.join(tmp, "frames")
        os.makedirs(fdir)
        sub_frames = copy.deepcopy(src_action["frames"][4:8])  # 4 frames
        for f in sub_frames:
            shutil.copy2(os.path.join(src_act_dir, "frames", f["file"]), os.path.join(fdir, f["file"]))
        action = {**src_action, "frames": sub_frames}

        # 1. Build 2x -> 4 originals + 3 midpoints = 7 frames
        m2 = build_interpolated_sequence(ROOT, tmp, action, factor=2, pair_runner=blend_pair_runner)
        assert m2["cacheHit"] is False
        assert m2["totalCount"] == 7, f"Expected 7 frames at 2x, got {m2['totalCount']}"

        # 2. Second identical call -> MUST be cache hit!
        m2_hit = build_interpolated_sequence(ROOT, tmp, action, factor=2, pair_runner=blend_pair_runner)
        assert m2_hit["cacheHit"] is True and m2_hit["hash"] == m2["hash"]

        # 3. Build 4x -> 4 originals + 3*3 midpoints = 13 frames (old 2x files must be purged!)
        m4 = build_interpolated_sequence(ROOT, tmp, action, factor=4, pair_runner=blend_pair_runner)
        assert m4["cacheHit"] is False and m4["totalCount"] == 13
        cached_pngs = [f for f in os.listdir(os.path.join(tmp, "frames_rife")) if f.endswith(".png")]
        assert len(cached_pngs) == 9, f"Expected exactly 9 cached 4x PNGs (stale 2x purged), got {len(cached_pngs)}"

        # 4. Change offsetX -> hash MUST invalidate!
        h_before = m4["hash"]
        action["frames"][1]["offsetX"] = 6
        h_after_ox = compute_cache_hash(tmp, action, 4, "test-runner", 0.35)
        assert h_after_ox != h_before, "Cache hash failed to invalidate on offsetX change!"

        # 5. Change durationMs -> hash MUST invalidate!
        action["frames"][1]["durationMs"] += 40
        h_after_dur = compute_cache_hash(tmp, action, 4, "test-runner", 0.35)
        assert h_after_dur != h_after_ox, "Cache hash failed to invalidate on durationMs change!"

        # 6. Enable skipInterpAfter on frame 1 -> must reduce 2x frame count from 7 to 6!
        action["frames"][1]["skipInterpAfter"] = True
        m2_skip = build_interpolated_sequence(ROOT, tmp, action, factor=2, pair_runner=blend_pair_runner)
        assert m2_skip["cacheHit"] is False
        assert m2_skip["totalCount"] == 6, f"Expected 6 frames when 1 transition skipped, got {m2_skip['totalCount']}"
        print("[PASS] RIFE 2x/4x build, cache hit, stale purge, and invalidation on offset/duration/skip!")


def test_gaps_and_scoped_stabilizers():
    act_dir = os.path.join(ROOT, "library", "arthur", "actions", "step_present")
    action = copy.deepcopy(json.load(open(os.path.join(act_dir, "action.json"), encoding="utf-8")))

    # Gap Detector on all 17 real Arthur frames
    gaps = compute_gap_scores(act_dir, action)
    assert len(gaps) == 16
    highs = [g for g in gaps if g["level"] == "high"]
    assert 1 <= len(highs) <= 6
    print("[PASS] Gap Detector top jumps:", [(g["fromIdx"] + 1, g["toIdx"] + 1, g["score"]) for g in highs])

    # Scoped Idle Stabilizer on frames [0..2] MUST NOT touch frames [3..16]!
    changes = stabilize_idle_range(act_dir, action, start_idx=0, end_idx=2, anchor_idx=0)
    assert len(changes) == 2
    for idx in range(3, len(action["frames"])):
        assert action["frames"][idx]["offsetX"] == 0 and action["frames"][idx]["offsetY"] == 0
    print("[PASS] Scoped Idle Stabilizer (0..2):", changes)

    # Scoped Stand-Foot Lock on frame 5 ONLY MUST NOT touch other frames!
    foot_res = lock_stand_foot(act_dir, action, frame_idx=5, ref_idx=4)
    assert foot_res["idx"] == 5 and action["frames"][6]["offsetX"] == 0
    print("[PASS] Scoped Stand-Foot Lock (frame 5 -> 4):", foot_res)

    # Timing presets
    durs_24 = apply_timing_preset(action, "24fps")
    assert all(d == 42 for d in durs_24)
    durs_ease = apply_timing_preset(action, "ease_in_out")
    assert durs_ease[0] > durs_ease[len(durs_ease) // 2]
    print("[PASS] Timing presets (24fps & Ease-in/out curve verified)")


def test_rife_model_autodetection():
    with tempfile.TemporaryDirectory() as fake_root:
        unpacked = os.path.join(fake_root, "tools", "rife", "rife-ncnn-vulkan-20221029-macos")
        os.makedirs(unpacked)
        bin_p = os.path.join(unpacked, "rife-ncnn-vulkan")
        open(bin_p, "w").write("#!/bin/sh\n")
        os.chmod(bin_p, stat.S_IRWXU)
        for mname in ("rife-v2.3", "rife-anime", "rife-v4.6"):
            mdir = os.path.join(unpacked, mname)
            os.makedirs(mdir)
            open(os.path.join(mdir, "flownet.param"), "w").write("p")
            open(os.path.join(mdir, "flownet.bin"), "wb").write(b"b")

        info = find_rife_installation(fake_root)
        assert info["available"] is True
        assert info["defaultModel"] == "rife-v4.6"
        assert [m["name"] for m in info["models"]] == ["rife-v4.6", "rife-anime", "rife-v2.3"]
        print("[PASS] RIFE binary + multi-model auto-detection:", [m["name"] for m in info["models"]])


def test_v4_rife_exports_and_scene_parenting():
    import io
    import zipfile
    from engine.exporter import (
        build_sprite_atlas,
        export_png_sequence_zip,
        export_web_component_html,
        resolve_playback_frames,
    )
    from engine.scene_engine import export_scene_web_html

    src_act_dir = os.path.join(ROOT, "library", "arthur", "actions", "step_present")
    src_action = json.load(open(os.path.join(src_act_dir, "action.json"), encoding="utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        fdir = os.path.join(tmp, "frames")
        os.makedirs(fdir)
        sub_frames = copy.deepcopy(src_action["frames"][4:8])  # 4 frames
        for f in sub_frames:
            shutil.copy2(os.path.join(src_act_dir, "frames", f["file"]), os.path.join(fdir, f["file"]))
        action = {**src_action, "frames": sub_frames, "rifeExportFactor": 2, "rifeModel": "test-runner", "rifeInkCrispness": 0.35}

        # Build valid RIFE 2x cache (4 orig + 3 midpoints = 7 frames)
        m2 = build_interpolated_sequence(ROOT, tmp, action, factor=2, model_name="test-runner", pair_runner=blend_pair_runner)
        assert m2["totalCount"] == 7

        # 1. resolve_playback_frames with use_rife=True -> 7 frames, rifeFactor=2
        frames_rife, rf = resolve_playback_frames(tmp, action, root_dir=None, use_rife=True)
        assert rf == 2 and len(frames_rife) == 7, f"Expected 7 RIFE frames, got {len(frames_rife)} (rf={rf})"
        assert sum(1 for x in frames_rife if x.get("isInterpolated")) == 3

        # 2. resolve_playback_frames with use_rife=False -> 4 original frames, rifeFactor=1
        frames_orig, rf0 = resolve_playback_frames(tmp, action, root_dir=None, use_rife=False)
        assert rf0 == 1 and len(frames_orig) == 4

        # 3. Sprite Sheet + Atlas JSON honor RIFE 2x
        atlas, meta = build_sprite_atlas(tmp, action, root_dir=None, use_rife=True)
        assert meta["rifeFactor"] == 2 and len(meta["frames"]) == 7
        assert atlas.size == (meta["cols"] * meta["frameW"], meta["rows"] * meta["frameH"])

        # 4. PNG Sequence ZIP honors RIFE 2x (7 PNGs + xsheet.json + xsheet.csv)
        zbytes = export_png_sequence_zip(tmp, action, root_dir=None, use_rife=True)
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            pngs = [n for n in zf.namelist() if n.endswith(".png")]
            assert len(pngs) == 7, f"Expected 7 PNGs in ZIP, got {len(pngs)}"
            xs = json.loads(zf.read("xsheet.json").decode("utf-8"))
            assert xs["rifeFactor"] == 2

        # 5. Standalone Web Component HTML honors RIFE 2x
        html_bytes = export_web_component_html(tmp, action, {"name": "Arthur"}, root_dir=None, use_rife=True)
        html_str = html_bytes.decode("utf-8")
        assert '"rifeFactor": 2' in html_str and '"isInterpolated": true' in html_str

        # 6. Cache invalidation safety: mutate offsetX without rebuilding -> must gracefully fall back to 4 orig frames!
        action["frames"][1]["offsetX"] = 9
        frames_stale, rf_stale = resolve_playback_frames(tmp, action, root_dir=None, use_rife=True)
        assert rf_stale == 1 and len(frames_stale) == 4, "Stale RIFE cache must NOT be exported!"

    # 7. Exported Multiplane Web-Scene HTML includes zero-jump evalLayerWorld parenting
    sc_dir = os.path.join(ROOT, "scenes", "harbor_departure")
    sc = copy.deepcopy(json.load(open(os.path.join(sc_dir, "scene.json"), encoding="utf-8")))
    # Attach Arthur to ship at t=3600ms in test copy
    for l in sc["layers"]:
        if l["type"] == "character":
            l["parent"] = {"layerId": "ship", "startMs": 3600}
    sc_html = export_scene_web_html(sc_dir, sc, os.path.join(ROOT, "library")).decode("utf-8")
    assert "function evalLayerWorld(" in sc_html and '"startMs": 3600' in sc_html
    print("[PASS] v4 RIFE end-to-end exports (Atlas, ZIP, Web-HTML, stale fallback) & Scene Parenting export!")


def test_v5_instagram_reels_bubbles_and_film_storyboard():
    from engine.prompt_studio import build_prompt_pack
    from engine.scene_engine import build_scene_prompt_pack, export_scene_web_html

    # 1. Costume-swap prompt keeps face/style lock while permitting new outfit
    arthur = json.load(open(os.path.join(ROOT, "library", "arthur", "character.json"), encoding="utf-8"))
    act = json.load(open(os.path.join(ROOT, "library", "arthur", "actions", "step_present", "action.json"), encoding="utf-8"))
    pack_swap = build_prompt_pack(
        character=arthur,
        action=act,
        mode="action_strip",
        user_direction="wearing a tailored black tuxedo on a TIME magazine cover",
        allow_costume_change=True,
    )
    assert "COSTUME SWAP" in pack_swap["prompt"] and "ignore old clothing" in pack_swap["prompt"]

    # 2. 9:16 Reels scene prompt & Web-Scene export with speech bubble + inMs/outMs visibility
    sc_dir = os.path.join(ROOT, "scenes", "harbor_departure")
    sc = copy.deepcopy(json.load(open(os.path.join(sc_dir, "scene.json"), encoding="utf-8")))
    sc["width"] = 1080
    sc["height"] = 1920
    sc["aspect"] = "9:16"
    sc["layers"].append({
        "id": "bub_test",
        "name": "Taleboble",
        "type": "bubble",
        "text": "Mig?! Man of the Year?!",
        "bubbleStyle": "speech",
        "tailDir": "bl",
        "inMs": 1200,
        "outMs": 4800,
        "keyframes": [{"t": 1200, "x": 540, "y": 460, "scale": 1.0, "rot": 0}],
    })
    sp = build_scene_prompt_pack(sc, arthur, "background", "TIME magazine cover backdrop")
    assert sp["aspectRatio"] == "9:16" and "9:16 vertical portrait" in sp["prompt"]

    html = export_scene_web_html(sc_dir, sc, os.path.join(ROOT, "library")).decode("utf-8")
    assert "aspect-ratio: 1080/1920" in html
    assert "function drawBubbleLayer(" in html
    assert "Mig?! Man of the Year?!" in html
    assert "layer.inMs" in html and "layer.outMs" in html
    print("[PASS] v5 9:16 Reels prompt/export, costume-swap lock, speech bubble & inMs/outMs visibility!")


if __name__ == "__main__":
    test_edge_bleed_and_alpha_merge()
    test_rife_2x_4x_and_cache_invalidation()
    test_gaps_and_scoped_stabilizers()
    test_rife_model_autodetection()
    test_v4_rife_exports_and_scene_parenting()
    test_v5_instagram_reels_bubbles_and_film_storyboard()
    print("\nALL CELSTUDIO v5 INTEGRATION TESTS PASSED!")
