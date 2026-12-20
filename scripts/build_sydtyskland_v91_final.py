#!/usr/bin/env python3
"""Build Southern Germany 2026 Final (Full Reel & Story Trailer) natively in CelStudio.

Includes latest edits:
- Removes floating Eibsee planar-tracked callout (`07_eibsee_pan_vid.mp4`) from both full film and trailer
- Removes `bav91_12_lake_shore_vid` (`12_lake_shore_vid.mp4`, "Sommerro ved søbredden") from Act 2
- Keeps extended speech/thought bubbles ("14°C alpesø!" 3.20s / 2.50s, "Prost i sommersolen!" 3.30s / "Prost!" 2.35s)
- Keeps frame-locked freeze-sketch, CoreML Depth Anything V2 + Metal GPU depthDof, and autoDuck.
"""

import json
import os
import subprocess
import sys
from PIL import Image, ImageDraw, ImageFont

os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")

CELSTUDIO_ROOT = "/Users/ianropke/CelStudio"
GERMANY_PUBLIC = "/Users/ianropke/Downloads/Grainau og München 2026/germany-watercolor-reel/public"
LIB_BAV = os.path.join(CELSTUDIO_ROOT, "library", "bavaria_2026")
SCENES_DIR = os.path.join(CELSTUDIO_ROOT, "scenes")
FILMS_DIR = os.path.join(CELSTUDIO_ROOT, "films")

sys.path.insert(0, CELSTUDIO_ROOT)
from engine.agent_tools import validate_scene_qa
from engine.beats import analyze_music_sections
from engine.depth_matte import slice_photo_depth_layers
from engine.mixed_media import track_video_planar
from engine.neural_depth import estimate_depth_map

HERO_DEPTH_PHOTOS = [
    "04_bavarian_balcony.jpg",
    "06_eibsee_vista.jpg",
    "10_lake_dip_photo.jpg",
    "15_alpine_peaks.jpg",
    "19_alpspix_family_heic.jpg",
    "24_gorge_stream.jpg",
    "31_nora_church_laugh.jpg",
    "41_munich_evening_rathaus.jpg",
]

HERO_SINGLE_DEPTH_ITEMS = [
    ("art/paint_01_opening.jpg", "paint_01_opening_depth.png"),
    ("selected-media/reel/08_eibsee_pines.jpg", "08_eibsee_pines_depth.png"),
    ("selected-media/reel/22_golden_meadow_path.jpg", "22_golden_meadow_path_depth.png"),
    ("selected-media/reel/37_spaghetti_ice.jpg", "37_spaghetti_ice_depth.png"),
    ("art/paint_04_outro.jpg", "paint_04_outro_depth.png"),
]

EXCLUDED_REEL_FILES = {"12_lake_shore_vid.mp4"}


def _ensure_symlinks():
    os.makedirs(LIB_BAV, exist_ok=True)
    for sub in ("art", "selected-media"):
        dst = os.path.join(LIB_BAV, sub)
        src = os.path.join(GERMANY_PUBLIC, sub)
        if os.path.islink(dst):
            if os.readlink(dst) != src:
                os.unlink(dst)
                os.symlink(src, dst)
        elif not os.path.exists(dst):
            os.symlink(src, dst)


def _write_json(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _prepare_audio(full_ms: int, tr_ms: int):
    bgm_src = os.path.join(LIB_BAV, "selected-media", "bgm_4min.mp3")
    tr_out = os.path.join(LIB_BAV, "bgm_trailer_v91.m4a")
    fl_out = os.path.join(LIB_BAV, "bgm_full_v91.m4a")
    tr_sec = tr_ms / 1000.0
    fl_sec = full_ms / 1000.0
    tr_fo_st = max(0.5, tr_sec - 2.2)
    fl_fo_st = max(1.0, fl_sec - 2.8)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", bgm_src, "-t", f"{tr_sec:.3f}",
        "-af", f"afade=t=in:st=0:d=0.6,afade=t=out:st={tr_fo_st:.3f}:d=2.2",
        "-c:a", "aac", "-b:a", "192k", tr_out,
    ], check=True)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", bgm_src, "-t", f"{fl_sec:.3f}",
        "-af", f"afade=t=in:st=0:d=0.8,afade=t=out:st={fl_fo_st:.3f}:d=2.8",
        "-c:a", "aac", "-b:a", "192k", fl_out,
    ], check=True)


def _make_doodle_callout(out_path: str, title: str, subtitle: str, arrow_down: bool = True):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    w, h = 420, 175
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f_b = ImageFont.truetype("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 30)
    f_s = ImageFont.truetype("/System/Library/Fonts/Supplemental/Georgia.ttf", 22)

    d.rounded_rectangle((16, 12, w - 16, 108), radius=18, fill=(252, 246, 234, 232), outline=(184, 59, 42, 235), width=4)
    d.rounded_rectangle((22, 18, w - 22, 102), radius=14, outline=(30, 26, 22, 110), width=1)
    d.text((38, 26), title, font=f_b, fill=(30, 26, 22, 250))
    d.text((38, 64), subtitle, font=f_s, fill=(184, 59, 42, 245))
    if arrow_down:
        d.line([(w // 2, 108), (w // 2 - 6, 134), (w // 2 + 4, 158)], fill=(184, 59, 42, 245), width=6)
        d.line([(w // 2 - 14, 142), (w // 2 + 4, 160), (w // 2 + 18, 140)], fill=(184, 59, 42, 245), width=6)
    im.save(out_path, optimize=True)


def _prepare_vision_depth_and_tracking():
    slices = {}
    for fname in HERO_DEPTH_PHOTOS:
        stem = os.path.splitext(fname)[0]
        ip = os.path.join(LIB_BAV, "selected-media", "reel", fname)
        out_dir = os.path.join(LIB_BAV, "depth_slices_v9", stem)
        ink_check = os.path.join(out_dir, "layer_ink.png")
        depth_check = os.path.join(out_dir, "depth_map.png")
        if os.path.exists(ink_check) and os.path.exists(depth_check):
            res = {
                "backend": "cached",
                "depthBackend": "cached",
                "layerBg": os.path.join(out_dir, "layer_bg.png"),
                "layerMid": os.path.join(out_dir, "layer_mid.png"),
                "layerFg": os.path.join(out_dir, "layer_fg.png"),
                "layerInk": ink_check,
                "depthMap": depth_check,
            }
        else:
            res = slice_photo_depth_layers(ip, out_dir, mode="foreground", use_neural_depth=True)
            print(f"[Neural Depth Slice v9] {fname} -> vision={res['backend']}, depth={res.get('depthBackend')} (fgRatio={res.get('fgRatio')})")
            assert res.get("depthBackend") == "coreml_depth_anything_v2", f"Expected CoreML Depth V2 for {fname}, got {res.get('depthBackend')}"
        slices[fname] = res

    single_depths = {}
    depth_maps_dir = os.path.join(LIB_BAV, "depth_maps_v9")
    os.makedirs(depth_maps_dir, exist_ok=True)
    for rel_src, out_name in HERO_SINGLE_DEPTH_ITEMS:
        src_abs = os.path.join(LIB_BAV, rel_src)
        out_abs = os.path.join(depth_maps_dir, out_name)
        if not os.path.exists(out_abs):
            dres = estimate_depth_map(src_abs, out_abs, root=CELSTUDIO_ROOT)
            print(f"[CoreML Depth V2] {rel_src} -> {dres['backend']} (nearRatio={dres['nearRatio']})")
            assert dres["backend"] == "coreml_depth_anything_v2", f"Expected CoreML Depth V2 for {rel_src}, got {dres['backend']}"
        single_depths[rel_src] = f"bavaria_2026/depth_maps_v9/{out_name}"

    doodles_dir = os.path.join(LIB_BAV, "doodles")
    _make_doodle_callout(os.path.join(doodles_dir, "callout_alpspix.png"), "AlpspiX · 2.050 m", "Over skyerne")

    tr_alp = track_video_planar(
        os.path.join(LIB_BAV, "selected-media", "reel", "21_alpspix_cliff_vid.mp4"),
        (0.38, 0.48), (0.64, 0.50), target_w=1080, target_h=1920, fps=15, max_frames=70,
    )
    print(f"[Planar Track] AlpspiX frames={tr_alp['framesTracked']} conf={tr_alp['meanConfidence']}")
    return slices, single_depths, tr_alp["keyframes"]


def _base_scene(sid: str, name: str, dur_ms: int, cam_kfs=None, grade="warm_cinema", particles=None) -> dict:
    fx = {
        "paperTexture": {"file": "bavaria_2026/art/rice_paper.jpg", "strength": 0.16, "mode": "multiply"},
        "dof": {"enabled": True, "focusParallax": 1.0, "strength": 5.5, "maxBlur": 4.0},
        "handheld": {"enabled": True, "ampPx": 3.5, "freqHz": 0.25, "rotDeg": 0.0},
    }
    if grade:
        fx["filmGrade"] = {"preset": grade, "grain": 0.018, "vignette": 0.12}
    if particles:
        fx["ambient"] = particles
    return {
        "id": sid,
        "name": name,
        "width": 1080,
        "height": 1920,
        "aspect": "9:16",
        "fps": 30,
        "durationMs": dur_ms,
        "styleMode": "spiderverse",
        "fx": fx,
        "camera": {
            "focalX": 0.5,
            "focalY": 0.5,
            "keyframes": cam_kfs or [
                {"t": 0, "x": 0, "y": 0, "zoom": 1.02, "ease": "easeInOut"},
                {"t": dur_ms, "x": 0, "y": -14, "zoom": 1.09, "ease": "easeInOut"},
            ],
        },
        "layers": [],
    }


def _save_scene(sc: dict) -> str:
    _write_json(os.path.join(SCENES_DIR, sc["id"], "scene.json"), sc)
    return sc["id"]


def _art_scene(
    sid: str, name: str, dur: int, art_file: str, title: str, subtitle: str, seal: str,
    text_pos: str = "top", cam_kfs=None, depth_map_rel: str | None = None,
) -> str:
    sc = _base_scene(sid, name, dur, cam_kfs=cam_kfs, particles={"preset": "dust", "count": 20, "opacity": 0.42})
    painting_layer = {
        "id": "painting", "name": name, "type": "image", "fit": "cover",
        "file": f"bavaria_2026/{art_file}", "parallax": 1.0, "opacity": 1.0,
        "watercolorMask": {"mode": "torn", "borderInset": 0.025, "edgeSoftness": 0.14, "waterBloom": 0.16, "seed": 21},
        "keyframes": [
            {"t": 0, "x": 540, "y": 960, "scale": 1.08, "ease": "easeOut"},
            {"t": dur, "x": 540, "y": 948, "scale": 1.13, "ease": "easeInOut"},
        ],
    }
    if depth_map_rel:
        painting_layer["depthMap"] = depth_map_rel
        painting_layer["depthParallax"] = {"shiftX": 0.65, "shiftY": 0.20, "focusDepth": 0.56, "maxShiftPx": 18.0}
        sc["fx"]["depthDof"] = {"depthMap": depth_map_rel, "focusDepth": 0.60, "blurRadius": 4.2, "focusBand": 0.22}

    sc["layers"] = [
        {
            "id": "paper_bg", "name": "Rice Paper Base", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.7, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10, "rot": 0}],
        },
        painting_layer,
        {
            "id": "title_card", "name": "Editorial Title", "type": "titleCard",
            "title": title, "subtitle": subtitle, "sealLabel": seal, "textPosition": text_pos,
            "inMs": 0, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.0}],
        },
    ]
    return _save_scene(sc)


def _map_scene(sid: str, dur: int, title: str = "Fra München mod Alperne") -> str:
    sc = _base_scene(sid, "Bayern Akvarelkort", dur, particles={"preset": "dust", "count": 16, "opacity": 0.36})
    sc["layers"] = [
        {
            "id": "map_art", "name": "Bavaria Map Painting", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/paint_02_map.jpg", "parallax": 0.92, "opacity": 1.0,
            "keyframes": [
                {"t": 0, "x": 540, "y": 980, "scale": 1.08, "ease": "easeInOut"},
                {"t": dur, "x": 540, "y": 940, "scale": 1.14, "ease": "easeInOut"},
            ],
        },
        {
            "id": "vermilion_route", "name": "Animated Alpen Route", "type": "inkPath",
            "points": [[0.50, 0.28], [0.47, 0.48], [0.49, 0.68], [0.47, 0.80], [0.30, 0.82]],
            "curved": True, "color": "#B83B2A", "width": 10, "arrowEnd": True,
            "drawStartMs": 180, "drawEndMs": int(dur * 0.82), "lineBoil": True, "halo": True,
            "markers": [
                {"at": 0.0, "label": "München", "offset": [22, -16]},
                {"at": 0.72, "label": "Grainau", "offset": [20, 12]},
                {"at": 1.0, "label": "Eibsee", "offset": [-135, -36]},
            ],
            "fontSize": 32, "parallax": 1.0, "opacity": 1.0,
        },
        {
            "id": "map_title", "name": "Map Header", "type": "titleCard",
            "title": title, "subtitle": "Rejsen mod Syd", "sealLabel": "RUTE", "textPosition": "top",
            "inMs": 0, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        },
    ]
    return _save_scene(sc)


def _vision_morph_scene(
    sid: str, name: str, dur: int, photo_file: str, caption: str | None = None,
    particles=None,
) -> str:
    stem = os.path.splitext(photo_file)[0]
    rel_slice = f"bavaria_2026/depth_slices_v9/{stem}"
    depth_map_rel = f"{rel_slice}/depth_map.png"
    sc = _base_scene(
        sid, name, dur,
        cam_kfs=[
            {"t": 0, "x": -10, "y": 10, "zoom": 1.02, "ease": "easeInOut"},
            {"t": dur, "x": 10, "y": -10, "zoom": 1.10, "ease": "easeInOut"},
        ],
        particles=particles,
    )
    sc["fx"]["depthDof"] = {"depthMap": depth_map_rel, "focusDepth": 0.62, "blurRadius": 3.6, "focusBand": 0.24}

    end_morph = int(dur * 0.68)
    ps_cfg = {"fromStrength": 1.0, "toStrength": 0.0, "startMs": 120, "endMs": end_morph, "inkStrength": 0.80, "warmth": 0.18}
    layers = [
        {
            "id": "paper_base", "name": "Rice Paper", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.6, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10}],
        },
        {
            "id": "depth_bg", "name": "Vision Depth BG", "type": "image", "fit": "cover",
            "file": f"{rel_slice}/layer_bg.png", "parallax": 0.76, "opacity": 1.0,
            "depthMap": depth_map_rel,
            "depthParallax": {"shiftX": 0.50, "shiftY": 0.16, "focusDepth": 0.58, "maxShiftPx": 14.0},
            "photoStyle": ps_cfg,
            "watercolorMask": {"mode": "reveal", "startMs": 0, "endMs": int(dur * 0.36), "edgeSoftness": 0.16, "waterBloom": 0.22, "seed": abs(hash(sid)) % 89},
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.12}],
        },
        {
            "id": "depth_mid", "name": "Vision Depth Mid", "type": "image", "fit": "cover",
            "file": f"{rel_slice}/layer_mid.png", "parallax": 0.96, "opacity": 1.0,
            "photoStyle": ps_cfg,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.12}],
        },
        {
            "id": "depth_fg", "name": "Vision Depth FG", "type": "image", "fit": "cover",
            "file": f"{rel_slice}/layer_fg.png", "parallax": 1.22, "opacity": 1.0,
            "photoStyle": ps_cfg,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.12}],
        },
        {
            "id": "geo_ink", "name": "Geometry-Locked Ink", "type": "image", "fit": "cover",
            "file": f"{rel_slice}/layer_ink.png", "blendMode": "multiply", "parallax": 1.02,
            "keyframes": [
                {"t": 0, "x": 540, "y": 960, "scale": 1.12, "opacity": 0.85, "ease": "easeOut"},
                {"t": end_morph, "x": 540, "y": 960, "scale": 1.12, "opacity": 0.16, "ease": "easeInOut"},
                {"t": dur, "x": 540, "y": 960, "scale": 1.12, "opacity": 0.12},
            ],
        },
    ]
    if caption:
        layers.append({
            "id": "caption_card", "name": "Caption", "type": "titleCard",
            "caption": caption, "textPosition": "bottom",
            "inMs": int(dur * 0.10), "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        })
    sc["layers"] = layers
    return _save_scene(sc)


def _scrapbook_diptych_scene(
    sid: str, name: str, dur: int, file_a: str, file_b: str, caption: str | None = None,
    particles=None,
) -> str:
    sc = _base_scene(sid, name, dur, particles=particles)
    sc["layers"] = [
        {
            "id": "paper_base", "name": "Rice Paper", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.72, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10}],
        },
        {
            "id": "card_a", "name": "Scrapbook Photo A", "type": "image",
            "file": f"bavaria_2026/selected-media/reel/{file_a}", "parallax": 0.95,
            "fit": "cover",
            "scrapbookFrame": {"tape": True, "shadow": True, "seed": (abs(hash(file_a)) % 90) + 10, "borderInset": 0.045, "waterBloom": 0.14},
            "keyframes": [
                {"t": 0, "x": 335, "y": 665, "scale": 0.56, "rot": -3.2, "ease": "backOut"},
                {"t": dur, "x": 345, "y": 652, "scale": 0.58, "rot": -2.2, "ease": "easeInOut"},
            ],
        },
        {
            "id": "card_b", "name": "Scrapbook Photo B", "type": "image",
            "file": f"bavaria_2026/selected-media/reel/{file_b}", "parallax": 1.12,
            "fit": "cover",
            "scrapbookFrame": {"tape": True, "doubleTape": True, "shadow": True, "seed": (abs(hash(file_b)) % 90) + 30, "borderInset": 0.045, "waterBloom": 0.14},
            "keyframes": [
                {"t": 0, "x": 745, "y": 1155, "scale": 0.56, "rot": 3.4, "ease": "backOut"},
                {"t": dur, "x": 735, "y": 1140, "scale": 0.58, "rot": 2.4, "ease": "easeInOut"},
            ],
        },
    ]
    if caption:
        sc["layers"].append({
            "id": "caption_card", "name": "Caption", "type": "titleCard",
            "caption": caption, "textPosition": "bottom",
            "inMs": 120, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        })
    return _save_scene(sc)


def _scrapbook_single_scene(
    sid: str, name: str, dur: int, photo_file: str, caption: str | None = None,
    depth_map_rel: str | None = None,
) -> str:
    sc = _base_scene(sid, name, dur, particles={"preset": "dust", "count": 14, "opacity": 0.35})
    sheet_layer = {
        "id": "sheet_photo", "name": name, "type": "image", "fit": "cover",
        "file": f"bavaria_2026/selected-media/reel/{photo_file}", "parallax": 1.0,
        "scrapbookFrame": {"tape": True, "doubleTape": True, "shadow": True, "seed": (abs(hash(photo_file)) % 80) + 15, "borderInset": 0.042},
        "keyframes": [
            {"t": 0, "x": 540, "y": 930, "scale": 0.84, "rot": -1.2, "ease": "backOut"},
            {"t": dur, "x": 540, "y": 918, "scale": 0.87, "rot": 0.8, "ease": "easeInOut"},
        ],
    }
    if depth_map_rel:
        sheet_layer["depthMap"] = depth_map_rel
        sheet_layer["depthParallax"] = {"shiftX": 0.55, "shiftY": 0.18, "focusDepth": 0.58, "maxShiftPx": 14.0}
    sc["layers"] = [
        {
            "id": "paper_base", "name": "Rice Paper", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.72, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10}],
        },
        sheet_layer,
    ]
    if caption:
        sc["layers"].append({
            "id": "caption_card", "name": "Caption", "type": "titleCard",
            "caption": caption, "textPosition": "bottom",
            "inMs": 100, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        })
    return _save_scene(sc)


def _video_scene(
    sid: str, name: str, dur: int, vid_file: str, layout: str = "fullBleed",
    caption: str | None = None, tracked_kfs=None, callout_file: str | None = None,
    particles=None,
) -> str:
    sc = _base_scene(sid, name, dur, particles=particles)
    vid_layer = {
        "id": "main_vid", "name": name, "type": "video",
        "file": f"bavaria_2026/selected-media/reel/{vid_file}",
        "videoFps": 24, "targetW": 1080, "targetH": 1920, "loop": False, "parallax": 1.0,
        "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.08 if layout == "fullBleed" else 0.86}],
    }
    if layout == "painterlySheet":
        vid_layer["scrapbookFrame"] = {"tape": True, "shadow": True, "seed": (abs(hash(vid_file)) % 70) + 12, "borderInset": 0.04}
    else:
        vid_layer["watercolorMask"] = {"mode": "torn", "borderInset": 0.014, "edgeSoftness": 0.10, "waterBloom": 0.14, "seed": 19}

    sc["layers"] = [
        {
            "id": "paper_base", "name": "Rice Paper", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.72, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10}],
        },
        vid_layer,
    ]
    if tracked_kfs and callout_file:
        sc["layers"].append({
            "id": "tracked_callout", "name": "Tracked Doodle Callout", "type": "image",
            "file": f"bavaria_2026/doodles/{callout_file}",
            "parallax": 1.04, "lineBoil": {"amp": 1.1, "fps": 8},
            "inMs": 120, "outMs": max(700, dur - 120),
            "keyframes": [
                {**kf, "x": min(860.0, max(220.0, kf["x"] - 10)), "y": min(1420.0, max(240.0, kf["y"] - 210)), "scale": kf["scale"] * 0.92}
                for kf in tracked_kfs
            ],
        })
    if caption:
        sc["layers"].append({
            "id": "caption_card", "name": "Caption", "type": "titleCard",
            "caption": caption, "textPosition": "bottom",
            "inMs": 100, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        })
    return _save_scene(sc)


def _freeze_video_scene(
    sid: str, name: str, dur: int, vid_file: str, caption: str | None,
    at_ms: int, hold_ms: int, doodle_text: str, bubble_dur_ms: int,
) -> str:
    """Freeze-Sketch beat with exact frame-lock on sketch_v, extended bubble timing & pop SFX."""
    sc_id = _video_scene(sid, name, dur, vid_file, layout="fullBleed", caption=caption)
    sp = os.path.join(SCENES_DIR, sc_id, "scene.json")
    sc = json.load(open(sp, encoding="utf-8"))

    base_v = sc["layers"][1]
    base_v.pop("photoStyle", None)
    base_v["inMs"] = 0
    base_v["freezeFrame"] = {"atMs": at_ms, "holdMs": hold_ms}

    sketch_v = {
        **base_v,
        "id": "freeze_sketch_vid",
        "name": "Freeze Watercolor Beat",
        "inMs": at_ms,
        "outMs": at_ms + hold_ms,
        "trimStartMs": at_ms,
        "freezeFrame": {"atMs": 0, "holdMs": hold_ms + 200},
        "photoStyle": 0.92,
        "watercolorMask": {"mode": "reveal", "startMs": at_ms, "endMs": at_ms + 300, "edgeSoftness": 0.14, "waterBloom": 0.24, "seed": 44},
    }

    b_in = at_ms + 40
    b_out = min(dur - 220, b_in + bubble_dur_ms)
    note_l = {
        "id": "freeze_note",
        "name": "Freeze Note",
        "type": "bubble",
        "text": doodle_text,
        "bubbleStyle": "thought",
        "tailDir": "bl",
        "fontSize": 34,
        "maxWidth": 420,
        "lineBoil": {"amp": 1.4, "fps": 8},
        "inMs": b_in,
        "outMs": b_out,
        "parallax": 1.06,
        "keyframes": [
            {"t": b_in, "x": 640, "y": 555, "scale": 0.82, "opacity": 0.0, "ease": "backOut"},
            {"t": b_in + 200, "x": 640, "y": 540, "scale": 1.0, "opacity": 1.0, "ease": "easeOut"},
            {"t": b_out - 280, "x": 640, "y": 536, "scale": 1.0, "opacity": 1.0, "ease": "easeInOut"},
            {"t": b_out, "x": 640, "y": 528, "scale": 0.96, "opacity": 0.0, "ease": "easeIn"},
        ],
    }

    layers = [sc["layers"][0], base_v, sketch_v, note_l]
    if len(sc["layers"]) > 2:
        layers.append(sc["layers"][-1])
    sc["layers"] = layers
    sc["sfx"] = [{"preset": "pop", "atMs": b_in + 20, "volume": 0.30}]
    _write_json(sp, sc)
    return sc_id


def build_all():
    _ensure_symlinks()
    slices, single_depths, tr_alp = _prepare_vision_depth_and_tracking()

    bgm_src = os.path.join(LIB_BAV, "selected-media", "bgm_4min.mp3")
    music_info = analyze_music_sections(bgm_src, target_bpm=114.0)
    bpm = float(music_info.get("bpm") or 114.24)
    print(f"[Music Analysis] bgm_4min.mp3 -> bpm={bpm}, bars={len(music_info.get('bars') or [])}")

    # ==================== BUILD FULL FILM SCENES (36 scenes -> 188.10s, 41/42 real media) ====================
    full_specs = [
        # Act 1 (6 scenes)
        (1, _art_scene("bav91_01_opening_art", "Akt 1 · Åbning", 5000, "art/paint_01_opening.jpg", "Sydtyskland i akvarel", "August 2026 · Alper & Sommer", "2026", "top", depth_map_rel=single_depths["art/paint_01_opening.jpg"]), "cut", 0),
        (1, _map_scene("bav91_02_painted_map", 6200), "watercolor-bleed", 550),
        (1, _scrapbook_diptych_scene("bav91_03_arrival_diptych", "Ankomst i Grainau", 5700, "01_arrival_plane.jpg", "02_grainau_walk.jpg", "Ankomst og de første skridt i Grainau"), "watercolor-bleed", 500),
        (1, _vision_morph_scene("bav91_04_morph_village", "Bayerske altaner", 6200, "04_bavarian_balcony.jpg", "Bayerske blomsteraltaner"), "watercolor-bleed", 550),
        (1, _video_scene("bav91_05_church_vid", "Alpekirken", 4600, "03_grainau_church_vid.mp4", "fullBleed", "Alpekirken under sommerskyer"), "whip-pan", 380),
        (1, _video_scene("bav91_06_dawn_tree_vid", "Morgenlys", 4700, "05_dawn_tree_vid.mp4", "painterlySheet", "Morgenlys over de første enge"), "watercolor-bleed", 480),
        # Act 2 (7 scenes -> 36.10s; removed bav91_12_lake_shore_vid & Eibsee floating callout)
        (2, _vision_morph_scene("bav91_07_morph_lake", "Eibsee · Neural Depth V2", 6400, "06_eibsee_vista.jpg", "Eibsee ved foden af Zugspitze", particles={"preset": "dust", "count": 18, "opacity": 0.4}), "watercolor-bleed", 580),
        (2, _video_scene("bav91_08_eibsee_pan_vid", "Eibsee Panorama", 4400, "07_eibsee_pan_vid.mp4", "fullBleed"), "fade", 360),
        (2, _scrapbook_single_scene("bav91_09_eibsee_pines", "Fyrretræer", 4900, "08_eibsee_pines.jpg", "Krystalklart vand mellem høje fyrretræer", depth_map_rel=single_depths["selected-media/reel/08_eibsee_pines.jpg"]), "watercolor-bleed", 480),
        (2, _freeze_video_scene("bav91_10_lake_swim_vid", "Alpesø Freeze-Sketch", 5800, "09_lake_swim_vid.mp4", "En dukkert i alpesøen", 1100, 1900, "14°C alpesø!", 3200), "snap-zoom", 360),
        (2, _scrapbook_diptych_scene("bav91_11_swim_diptych", "Badedag", 5700, "10_lake_dip_photo.jpg", "11_lake_swim_wide.jpg", "Badedag i det grønne og blå"), "watercolor-bleed", 500),
        (2, _video_scene("bav91_13_lake_pan_vid", "Sø Panorama", 4200, "13_lake_pan_vid.mp4", "fullBleed"), "whip-pan", 360),
        (2, _video_scene("bav91_14_forest_sun_vid", "Solstrejf i skoven", 4700, "14_forest_sun_vid.mp4", "painterlySheet", "Solstrejf i skovbunden"), "watercolor-bleed", 480),
        # Act 3 (8 scenes)
        (3, _art_scene("bav91_15_summer_art", "Akt 3 · Alperne", 4900, "art/paint_03_summer_bavaria.jpg", "Høje tinder & grønne enge", "Alperne i fuldt lys", "ALPEN", "top"), "watercolor-bleed", 550),
        (3, _vision_morph_scene("bav91_16_morph_alps", "Alpetinder · Neural Depth V2", 6400, "15_alpine_peaks.jpg", "Tættere på sneen og tinderne", particles={"preset": "snow", "count": 20, "opacity": 0.45}), "watercolor-bleed", 550),
        (3, _video_scene("bav91_17_meadow_walk_vid", "Alpeeng", 1900, "16_meadow_walk_vid.mp4", "fullBleed"), "cut", 0),
        (3, _scrapbook_diptych_scene("bav91_18_goats_cabin", "Stenbukke & Hytte", 5700, "17_mountain_goats.jpg", "18_high_alps_cabin.jpg", "Stenbukke i solen og hytte under tinderne"), "watercolor-bleed", 480),
        (3, _scrapbook_diptych_scene("bav91_19_alpspix_diptych", "AlpspiX", 5700, "19_alpspix_family_heic.jpg", "20_cablecar_window.jpg", "Over skyerne ved AlpspiX"), "watercolor-bleed", 480),
        (3, _video_scene("bav91_20_alpspix_cliff_vid", "AlpspiX Track", 4800, "21_alpspix_cliff_vid.mp4", "fullBleed", tracked_kfs=tr_alp, callout_file="callout_alpspix.png"), "snap-zoom", 360),
        (3, _scrapbook_single_scene("bav91_21_golden_meadow", "Aftenlys på engen", 4900, "22_golden_meadow_path.jpg", "Aftenlys over alpeengen", depth_map_rel=single_depths["selected-media/reel/22_golden_meadow_path.jpg"]), "watercolor-bleed", 480),
        (3, _video_scene("bav91_22_pasture_hut_vid", "Grøn eng", 4600, "23_green_pasture_hut_vid.mp4", "fullBleed"), "fade", 360),
        # Act 4 (6 scenes, ambient_klamm.mp3 audio overlap + autoDuck)
        (4, _vision_morph_scene("bav91_23_morph_gorge", "Kløften · Neural Depth V2", 6400, "24_gorge_stream.jpg", "Ind mellem klipperne", particles={"preset": "steam", "count": 22, "opacity": 0.35}), "watercolor-bleed", 580),
        (4, _video_scene("bav91_24_waterfall_vid", "Vandfald i kløften", 4600, "25_gorge_waterfall_vid.mp4", "fullBleed", particles={"preset": "steam", "count": 18, "opacity": 0.3}), "fade", 360),
        (4, _video_scene("bav91_25_moss_vid", "Klipper & Mos", 4600, "26_gorge_moss_vid.mp4", "painterlySheet", "Klipper, mos og smeltevand"), "watercolor-bleed", 460),
        (4, _scrapbook_diptych_scene("bav91_26_gorge_diptych", "Vandfald & Bro", 5700, "27_gorge_deep_fall.jpg", "28_gorge_bridge.jpg", "Vandfald i kløften"), "watercolor-bleed", 480),
        (4, _video_scene("bav91_27_gorge_meadow_vid", "Kløfteng", 3800, "29_gorge_meadow_vid.mp4", "fullBleed"), "whip-pan", 360),
        (4, _video_scene("bav91_28_alps_view_vid", "Bayerske dale", 4600, "30_alps_view_vid.mp4", "painterlySheet", "Udsyn over de bayerske dale"), "watercolor-bleed", 480),
        # Act 5 (5 scenes)
        (5, _scrapbook_diptych_scene("bav91_29_nora_family", "Sommerdage & Grin", 5700, "31_nora_church_laugh.jpg", "32_family_street.jpg", "Små grin og sommerdage sammen"), "watercolor-bleed", 500),
        (5, _scrapbook_diptych_scene("bav91_30_bread_book", "Brezels & Bog", 5700, "33_brezel_bakery.jpg", "34_meadow_book_hat.jpg", "Friske brezels og stille læsning i græsset"), "watercolor-bleed", 480),
        (5, _freeze_video_scene("bav91_31_beergarden_vid", "Biergarten Freeze-Sketch", 6100, "35_beergarden_mug_vid.mp4", None, 1200, 1900, "Prost i sommersolen!", 3300), "fade", 360),
        (5, _video_scene("bav91_32_brass_band_vid", "Brass Band", 4700, "36_brass_band_vid.mp4", "painterlySheet", "Sommermusik under kastanjetræerne"), "watercolor-bleed", 480),
        (5, _scrapbook_single_scene("bav91_33_spaghetti_ice", "Spaghettieis", 4900, "37_spaghetti_ice.jpg", "Tysk Spaghettieis i sommersolen", depth_map_rel=single_depths["selected-media/reel/37_spaghetti_ice.jpg"]), "watercolor-bleed", 480),
        # Act 6 (4 scenes)
        (6, _scrapbook_diptych_scene("bav91_34_munich_residenz", "München Residenz", 5700, "38_munich_residenz.jpg", "39_munich_hall.jpg", "München · Historiske sale og hvælvinger"), "watercolor-bleed", 500),
        (6, _scrapbook_diptych_scene("bav91_35_munich_park", "Alléer & Bjerghuse", 5700, "40_munich_park_walk.jpg", "42_family_alpine_house.jpg", "Mellem grønne byalléer og bjerghuse"), "watercolor-bleed", 480),
        (6, _vision_morph_scene("bav91_36_morph_munich", "München Aftensol · Neural Depth V2", 6400, "41_munich_evening_rathaus.jpg", "Aftensol over München"), "watercolor-bleed", 550),
        (6, _art_scene("bav91_37_outro_art", "Akt 6 · Minder", 6100, "art/paint_04_outro.jpg", "Grainau · Eibsee · München", "August 2026", "MINDER", "bottom", depth_map_rel=single_depths["art/paint_04_outro.jpg"]), "watercolor-bleed", 600),
    ]

    full_clips = []
    act_spans = {}
    act_titles = {
        1: ("act01_arrival_map", "Akt 1 · Ankomst & Kort over Bayern"),
        2: ("act02_eibsee_swim", "Akt 2 · Eibsee & Dukkkert i Alpesøen"),
        3: ("act03_alps_alpspix", "Akt 3 · Høje Alper & AlpspiX"),
        4: ("act04_partnachklamm", "Akt 4 · Kløften & Vandfald"),
        5: ("act05_family_biergarten", "Akt 5 · Sommerdage, Biergarten & Is"),
        6: ("act06_munich_outro", "Akt 6 · München & Minder"),
    }
    acc_ms = 0
    bubble_timeline_spots = []
    for act_num, sid, tr, tr_ms in full_specs:
        sc = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))
        dur = sc["durationMs"]
        cl = {"id": f"c_{sid}", "sceneId": sid, "durationMs": dur, "transition": tr, "transitionMs": tr_ms}
        if sid == "bav91_24_waterfall_vid":
            cl["sceneAudioFile"] = "library/bavaria_2026/selected-media/ambient_klamm.mp3"
            cl["audioLeadInMs"] = 450
            cl["audioTailMs"] = 450
            cl["sceneAudioVolume"] = 0.52
            cl["duckMusic"] = True
        full_clips.append(cl)
        if act_num not in act_spans:
            act_spans[act_num] = {
                "act": act_num,
                "clip_id": act_titles[act_num][0],
                "label": act_titles[act_num][1],
                "start_ms": acc_ms,
                "end_ms": acc_ms + dur,
                "scenes": [],
            }
        act_spans[act_num]["end_ms"] = acc_ms + dur
        act_spans[act_num]["scenes"].append(sid)

        for l in sc.get("layers", []):
            if l.get("type") == "bubble":
                b_in = int(l["inMs"])
                b_out = int(l["outMs"])
                assert (b_out - b_in) >= 3000, f"Full bubble too short in {sid}: {b_out - b_in}ms"
                bubble_timeline_spots.append({
                    "sceneId": sid,
                    "act": act_num,
                    "clip_id": act_titles[act_num][0],
                    "text": l.get("text"),
                    "scene_in_ms": b_in,
                    "scene_out_ms": b_out,
                    "duration_ms": b_out - b_in,
                    "timeline_start_sec": round((acc_ms + b_in) / 1000.0, 3),
                    "timeline_mid_sec": round((acc_ms + (b_in + b_out) / 2.0) / 1000.0, 3),
                    "act_local_mid_sec": round(((acc_ms - act_spans[act_num]["start_ms"]) + (b_in + b_out) / 2.0) / 1000.0, 3),
                })
        acc_ms += dur

    full_ms = acc_ms

    # ==================== BUILD TRAILER SCENES (14 scenes -> 36.00s, ALL 13 real media, NO Eibsee callout) ====================
    tr_specs = [
        (_art_scene("bav91_tr_01_open", "Trailer · Åbning", 2200, "art/paint_01_opening.jpg", "Sydtyskland", "Trailer · August 2026", "STORY", "top", depth_map_rel=single_depths["art/paint_01_opening.jpg"]), "cut", 0),
        (_map_scene("bav91_tr_02_map", 2500), "watercolor-bleed", 380),
        (_vision_morph_scene("bav91_tr_03_morph_lake", "Eibsee · Neural Depth V2", 2700, "06_eibsee_vista.jpg", "Eibsee ved Zugspitze"), "watercolor-bleed", 400),
        (_video_scene("bav91_tr_04_eibsee_vid", "Eibsee Panorama", 2600, "07_eibsee_pan_vid.mp4", "fullBleed"), "fade", 280),
        (_freeze_video_scene("bav91_tr_05_swim_vid", "Sø Freeze-Sketch", 3500, "09_lake_swim_vid.mp4", "Badedag i alpesøen", 650, 1450, "14°C alpesø!", 2500), "snap-zoom", 260),
        (_vision_morph_scene("bav91_tr_06_morph_alps", "Alper · Neural Depth V2", 2500, "15_alpine_peaks.jpg"), "watercolor-bleed", 360),
        (_video_scene("bav91_tr_07_cliff_vid", "AlpspiX Tracked", 2600, "21_alpspix_cliff_vid.mp4", "fullBleed", tracked_kfs=tr_alp, callout_file="callout_alpspix.png"), "snap-zoom", 280),
        (_scrapbook_diptych_scene("bav91_tr_08_alpspix", "AlpspiX Collage", 2400, "19_alpspix_family_heic.jpg", "20_cablecar_window.jpg", "Over skyerne ved AlpspiX"), "watercolor-bleed", 360),
        (_vision_morph_scene("bav91_tr_09_morph_gorge", "Kløft · Neural Depth V2", 2400, "24_gorge_stream.jpg"), "watercolor-bleed", 360),
        (_video_scene("bav91_tr_10_waterfall_vid", "Vandfald", 2100, "25_gorge_waterfall_vid.mp4", "fullBleed", particles={"preset": "steam", "count": 18, "opacity": 0.32}), "fade", 260),
        (_scrapbook_diptych_scene("bav91_tr_11_smiles_ice", "Sommer & Is", 2400, "31_nora_church_laugh.jpg", "37_spaghetti_ice.jpg", "Sommerdage & små grin"), "watercolor-bleed", 360),
        (_freeze_video_scene("bav91_tr_12_beergarden_vid", "Biergarten Freeze-Sketch", 3300, "35_beergarden_mug_vid.mp4", None, 600, 1400, "Prost!", 2350), "fade", 260),
        (_vision_morph_scene("bav91_tr_13_morph_munich", "München · Neural Depth V2", 2400, "41_munich_evening_rathaus.jpg", "München i aftensol"), "watercolor-bleed", 380),
        (_art_scene("bav91_tr_14_outro", "Trailer · Outro", 2400, "art/paint_04_outro.jpg", "Se hele filmen", "3 min · Final Edition", "FINAL", "bottom", depth_map_rel=single_depths["art/paint_04_outro.jpg"]), "watercolor-bleed", 400),
    ]

    tr_clips = []
    tr_acc_ms = 0
    for sid, tr, tr_ms in tr_specs:
        sc = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))
        dur = sc["durationMs"]
        cl = {"id": f"c_{sid}", "sceneId": sid, "durationMs": dur, "transition": tr, "transitionMs": tr_ms}
        if sid == "bav91_tr_10_waterfall_vid":
            cl["sceneAudioFile"] = "library/bavaria_2026/selected-media/ambient_klamm.mp3"
            cl["audioLeadInMs"] = 250
            cl["audioTailMs"] = 250
            cl["sceneAudioVolume"] = 0.52
            cl["duckMusic"] = True
        for l in sc.get("layers", []):
            if l.get("type") == "bubble":
                b_in = int(l["inMs"])
                b_out = int(l["outMs"])
                assert (b_out - b_in) >= 2300, f"Trailer bubble too short in {sid}: {b_out - b_in}ms"
        tr_clips.append(cl)
        tr_acc_ms += dur

    tr_ms = tr_acc_ms
    _prepare_audio(full_ms, tr_ms)

    full_film = {
        "id": "sydtyskland_2026_full_v91",
        "title": "Sydtyskland 2026 · Final (CelStudio + CutStudio)",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "bpm": bpm,
        "audio": {
            "file": "library/bavaria_2026/bgm_full_v91.m4a",
            "startOffsetMs": 0,
            "muteOnExport": False,
            "volume": 0.92,
            "autoDuck": True,
            "duckDb": -7.5,
            "duckAttackMs": 140,
            "duckReleaseMs": 360,
        },
        "clips": full_clips,
    }
    _write_json(os.path.join(FILMS_DIR, "sydtyskland_2026_full_v91", "film.json"), full_film)

    trailer_film = {
        "id": "sydtyskland_2026_trailer_v91",
        "title": "Sydtyskland 2026 · Trailer Final",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "bpm": bpm,
        "audio": {
            "file": "library/bavaria_2026/bgm_trailer_v91.m4a",
            "startOffsetMs": 0,
            "muteOnExport": False,
            "volume": 0.92,
            "autoDuck": True,
            "duckDb": -7.5,
            "duckAttackMs": 140,
            "duckReleaseMs": 360,
        },
        "clips": tr_clips,
    }
    _write_json(os.path.join(FILMS_DIR, "sydtyskland_2026_trailer_v91", "film.json"), trailer_film)

    acts_manifest = {
        "filmId": "sydtyskland_2026_full_v91",
        "fps": 30,
        "totalDurationMs": full_ms,
        "totalDurationSec": round(full_ms / 1000.0, 3),
        "trailerDurationMs": tr_ms,
        "trailerDurationSec": round(tr_ms / 1000.0, 3),
        "acts": [
            {
                **v,
                "start_sec": round(v["start_ms"] / 1000.0, 3),
                "end_sec": round(v["end_ms"] / 1000.0, 3),
                "duration_sec": round((v["end_ms"] - v["start_ms"]) / 1000.0, 3),
            }
            for k, v in sorted(act_spans.items())
        ],
        "bubbles": bubble_timeline_spots,
    }
    _write_json(os.path.join(FILMS_DIR, "sydtyskland_2026_full_v91", "acts_manifest.json"), acts_manifest)

    # ==================== PROGRAMMATIC INVARIANT & QA AUDIT ====================
    def _collect_reel_files(film_obj: dict) -> set[str]:
        found = set()
        for cl in film_obj["clips"]:
            sc = json.load(open(os.path.join(SCENES_DIR, cl["sceneId"], "scene.json"), encoding="utf-8"))
            for l in sc.get("layers", []):
                f = l.get("file", "")
                if "selected-media/reel/" in f:
                    found.add(os.path.basename(f))
                elif "depth_slices_v9/" in f:
                    stem = f.split("depth_slices_v9/")[1].split("/")[0]
                    for orig in HERO_DEPTH_PHOTOS:
                        if os.path.splitext(orig)[0] == stem:
                            found.add(orig)
        return found

    all_reel = set(os.listdir(os.path.join(LIB_BAV, "selected-media", "reel")))
    full_used = _collect_reel_files(full_film)

    tr_expected = {
        "06_eibsee_vista.jpg", "07_eibsee_pan_vid.mp4", "09_lake_swim_vid.mp4",
        "15_alpine_peaks.jpg", "21_alpspix_cliff_vid.mp4", "19_alpspix_family_heic.jpg",
        "20_cablecar_window.jpg", "24_gorge_stream.jpg", "25_gorge_waterfall_vid.mp4",
        "31_nora_church_laugh.jpg", "37_spaghetti_ice.jpg", "35_beergarden_mug_vid.mp4",
        "41_munich_evening_rathaus.jpg",
    }
    tr_used = _collect_reel_files(trailer_film)

    assert full_used == (all_reel - EXCLUDED_REEL_FILES), f"Full mismatch: expected {all_reel - EXCLUDED_REEL_FILES}, got diff {(all_reel - EXCLUDED_REEL_FILES) ^ full_used}"
    assert tr_used == tr_expected, f"Trailer missing: {tr_expected - tr_used}"
    assert full_ms == 188100, f"Unexpected full duration: {full_ms}ms"
    assert tr_ms == 36000, f"Unexpected trailer duration: {tr_ms}ms"
    assert acts_manifest["acts"][1]["duration_sec"] == 36.1, f"Unexpected Act 2 dur: {acts_manifest['acts'][1]}"

    # Assert Eibsee callout is gone in both full film and trailer
    for sid in ("bav91_08_eibsee_pan_vid", "bav91_tr_04_eibsee_vid"):
        sc = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))
        assert not any(l.get("id") == "tracked_callout" for l in sc.get("layers", [])), f"Eibsee callout still present in {sid}"

    qa_total_warnings = 0
    for film_obj in (full_film, trailer_film):
        for cl in film_obj["clips"]:
            sid = cl["sceneId"]
            sc = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))
            has_ink = any(l.get("type") == "inkPath" for l in sc.get("layers", []))
            if has_ink:
                assert sid in ("bav91_02_painted_map", "bav91_tr_02_map"), f"Stray inkPath in non-map scene: {sid}"
            qa = validate_scene_qa(CELSTUDIO_ROOT, sid)
            assert int(qa.get("errorCount") or 0) == 0, f"QA errors in {sid}: {qa}"
            qa_total_warnings += int(qa.get("warningCount") or 0)

    print(f"[PASS] Zero stray inkPath lines & validate_scene_qa 0 errors across all {len(full_clips) + len(tr_clips)} scenes (warnings={qa_total_warnings})")
    print(f"[PASS] Full Film verified: {len(full_clips)} scenes, {len(full_used)}/{len(all_reel)} real media (excluded {sorted(EXCLUDED_REEL_FILES)}), {full_ms/1000:.2f}s")
    print(f"[PASS] Trailer verified:   {len(tr_clips)} scenes, {len(tr_used)}/{len(tr_expected)} real media, {tr_ms/1000:.2f}s")
    for b in bubble_timeline_spots:
        print(f"  [Bubble] {b['sceneId']}: \"{b['text']}\" -> {b['duration_ms']}ms (scene {b['scene_in_ms']}..{b['scene_out_ms']}ms, timeline {b['timeline_start_sec']:.2f}s)")


if __name__ == "__main__":
    build_all()
