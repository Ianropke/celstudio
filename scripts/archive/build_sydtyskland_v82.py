#!/usr/bin/env python3
"""Build Southern Germany 2026 Story Trailer (~33.0s) & Full Reel (~192.0s) natively in CelStudio v8.2."""

import json
import os
import subprocess
import sys
from PIL import Image, ImageDraw, ImageFont

CELSTUDIO_ROOT = "/Users/ianropke/CelStudio"
GERMANY_PUBLIC = "/Users/ianropke/Downloads/Grainau og München 2026/germany-watercolor-reel/public"
LIB_BAV = os.path.join(CELSTUDIO_ROOT, "library", "bavaria_2026")
SCENES_DIR = os.path.join(CELSTUDIO_ROOT, "scenes")
FILMS_DIR = os.path.join(CELSTUDIO_ROOT, "films")

sys.path.insert(0, CELSTUDIO_ROOT)
from engine.depth_matte import slice_photo_depth_layers
from engine.mixed_media import track_video_planar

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


def _prepare_audio():
    bgm_src = os.path.join(LIB_BAV, "selected-media", "bgm_4min.mp3")
    tr_out = os.path.join(LIB_BAV, "bgm_trailer.m4a")
    fl_out = os.path.join(LIB_BAV, "bgm_full.m4a")
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", bgm_src, "-t", "33.0",
        "-af", "afade=t=in:st=0:d=0.6,afade=t=out:st=30.8:d=2.2",
        "-c:a", "aac", "-b:a", "192k", tr_out,
    ], check=True)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", bgm_src, "-t", "190.8",
        "-af", "afade=t=in:st=0:d=0.8,afade=t=out:st=188.0:d=2.8",
        "-c:a", "aac", "-b:a", "192k", fl_out,
    ], check=True)


def _make_doodle_callout(out_path: str, title: str, subtitle: str, arrow_down: bool = True):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    w, h = 420, 175
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f_b = ImageFont.truetype("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 30)
    f_s = ImageFont.truetype("/System/Library/Fonts/Supplemental/Georgia.ttf", 22)

    # Hand-inked paper note card + directional arrow
    d.rounded_rectangle((16, 12, w - 16, 108), radius=18, fill=(252, 246, 234, 232), outline=(184, 59, 42, 235), width=4)
    d.rounded_rectangle((22, 18, w - 22, 102), radius=14, outline=(30, 26, 22, 110), width=1)
    d.text((38, 26), title, font=f_b, fill=(30, 26, 22, 250))
    d.text((38, 64), subtitle, font=f_s, fill=(184, 59, 42, 245))
    if arrow_down:
        d.line([(w // 2, 108), (w // 2 - 6, 134), (w // 2 + 4, 158)], fill=(184, 59, 42, 245), width=6)
        d.line([(w // 2 - 14, 142), (w // 2 + 4, 160), (w // 2 + 18, 140)], fill=(184, 59, 42, 245), width=6)
    im.save(out_path, optimize=True)


def _prepare_vision_and_tracking():
    slices = {}
    for fname in HERO_DEPTH_PHOTOS:
        stem = os.path.splitext(fname)[0]
        ip = os.path.join(LIB_BAV, "selected-media", "reel", fname)
        out_dir = os.path.join(LIB_BAV, "depth_slices", stem)
        ink_check = os.path.join(out_dir, "layer_ink.png")
        if os.path.exists(ink_check):
            res = {
                "backend": "cached",
                "layerBg": os.path.join(out_dir, "layer_bg.png"),
                "layerMid": os.path.join(out_dir, "layer_mid.png"),
                "layerFg": os.path.join(out_dir, "layer_fg.png"),
                "layerInk": ink_check,
            }
        else:
            res = slice_photo_depth_layers(ip, out_dir, mode="foreground")
            print(f"[Vision Slice] {fname} -> {res['backend']} (fgRatio={res.get('fgRatio')})")
        slices[fname] = res

    # Planar 2-point tracking on 2 signature panning live clips
    doodles_dir = os.path.join(LIB_BAV, "doodles")
    _make_doodle_callout(os.path.join(doodles_dir, "callout_eibsee.png"), "Eibsee · 973 m", "Krystalklart smeltevand")
    _make_doodle_callout(os.path.join(doodles_dir, "callout_alpspix.png"), "AlpspiX · 2.050 m", "Over skyerne")

    tr_eib = track_video_planar(
        os.path.join(LIB_BAV, "selected-media", "reel", "07_eibsee_pan_vid.mp4"),
        (0.36, 0.56), (0.62, 0.58), target_w=1080, target_h=1920, fps=15, max_frames=70,
    )
    tr_alp = track_video_planar(
        os.path.join(LIB_BAV, "selected-media", "reel", "21_alpspix_cliff_vid.mp4"),
        (0.38, 0.48), (0.64, 0.50), target_w=1080, target_h=1920, fps=15, max_frames=70,
    )
    print(f"[Planar Track] Eibsee frames={tr_eib['framesTracked']} conf={tr_eib['meanConfidence']}")
    print(f"[Planar Track] AlpspiX frames={tr_alp['framesTracked']} conf={tr_alp['meanConfidence']}")
    return slices, tr_eib["keyframes"], tr_alp["keyframes"]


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


def _art_scene(sid: str, name: str, dur: int, art_file: str, title: str, subtitle: str, seal: str, text_pos: str = "top", cam_kfs=None) -> str:
    sc = _base_scene(sid, name, dur, cam_kfs=cam_kfs, particles={"preset": "dust", "count": 20, "opacity": 0.42})
    sc["layers"] = [
        {
            "id": "paper_bg", "name": "Rice Paper Base", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.7, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10, "rot": 0}],
        },
        {
            "id": "painting", "name": name, "type": "image", "fit": "cover",
            "file": f"bavaria_2026/{art_file}", "parallax": 1.0, "opacity": 1.0,
            "watercolorMask": {"mode": "torn", "borderInset": 0.025, "edgeSoftness": 0.14, "waterBloom": 0.16, "seed": 21},
            "keyframes": [
                {"t": 0, "x": 540, "y": 960, "scale": 1.08, "ease": "easeOut"},
                {"t": dur, "x": 540, "y": 948, "scale": 1.13, "ease": "easeInOut"},
            ],
        },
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
    doodle_pts=None, doodle_label: str | None = None, particles=None,
) -> str:
    stem = os.path.splitext(photo_file)[0]
    rel_slice = f"bavaria_2026/depth_slices/{stem}"
    sc = _base_scene(
        sid, name, dur,
        cam_kfs=[
            {"t": 0, "x": -10, "y": 10, "zoom": 1.02, "ease": "easeInOut"},
            {"t": dur, "x": 10, "y": -10, "zoom": 1.10, "ease": "easeInOut"},
        ],
        particles=particles,
    )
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
            "photoStyle": ps_cfg,
            "watercolorMask": {"mode": "reveal", "startMs": 0, "endMs": int(dur * 0.36), "edgeSoftness": 0.16, "waterBloom": 0.22, "seed": hash(sid) % 89},
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.12}],
        },
        {
            "id": "depth_mid", "name": "Vision Depth Mid", "type": "image", "fit": "cover",
            "file": f"{rel_slice}/layer_mid.png", "parallax": 0.96, "opacity": 1.0,
            "photoStyle": ps_cfg,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.12}],
        },
    ]
    if doodle_pts:
        layers.append({
            "id": "mid_doodle", "name": "Midground Ink Doodle", "type": "inkPath",
            "points": doodle_pts, "curved": True, "color": "#B83B2A", "width": 8,
            "arrowEnd": True, "drawStartMs": int(dur * 0.18), "drawEndMs": int(dur * 0.72),
            "label": doodle_label, "labelAt": 0.55, "lineBoil": True, "parallax": 1.05, "opacity": 0.95,
        })
    layers += [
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
    doodle_pts=None, particles=None,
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
            "scrapbookFrame": {"tape": True, "shadow": True, "seed": (hash(file_a) % 90) + 10, "borderInset": 0.045, "waterBloom": 0.14},
            "keyframes": [
                {"t": 0, "x": 335, "y": 665, "scale": 0.56, "rot": -3.2, "ease": "backOut"},
                {"t": dur, "x": 345, "y": 652, "scale": 0.58, "rot": -2.2, "ease": "easeInOut"},
            ],
        },
        {
            "id": "card_b", "name": "Scrapbook Photo B", "type": "image",
            "file": f"bavaria_2026/selected-media/reel/{file_b}", "parallax": 1.12,
            "fit": "cover",
            "scrapbookFrame": {"tape": True, "doubleTape": True, "shadow": True, "seed": (hash(file_b) % 90) + 30, "borderInset": 0.045, "waterBloom": 0.14},
            "keyframes": [
                {"t": 0, "x": 745, "y": 1155, "scale": 0.56, "rot": 3.4, "ease": "backOut"},
                {"t": dur, "x": 735, "y": 1140, "scale": 0.58, "rot": 2.4, "ease": "easeInOut"},
            ],
        },
    ]
    if doodle_pts:
        sc["layers"].append({
            "id": "margin_doodle", "name": "Scrapbook Ink Accent", "type": "inkPath",
            "points": doodle_pts, "curved": True, "color": "#B83B2A", "width": 7,
            "arrowEnd": True, "drawStartMs": 220, "drawEndMs": int(dur * 0.65), "lineBoil": True,
            "parallax": 1.15, "opacity": 0.95,
        })
    if caption:
        sc["layers"].append({
            "id": "caption_card", "name": "Caption", "type": "titleCard",
            "caption": caption, "textPosition": "bottom",
            "inMs": 120, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        })
    return _save_scene(sc)


def _scrapbook_single_scene(sid: str, name: str, dur: int, photo_file: str, caption: str | None = None, doodle_pts=None) -> str:
    sc = _base_scene(sid, name, dur, particles={"preset": "dust", "count": 14, "opacity": 0.35})
    sc["layers"] = [
        {
            "id": "paper_base", "name": "Rice Paper", "type": "image", "fit": "cover",
            "file": "bavaria_2026/art/rice_paper.jpg", "parallax": 0.72, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.10}],
        },
        {
            "id": "sheet_photo", "name": name, "type": "image", "fit": "cover",
            "file": f"bavaria_2026/selected-media/reel/{photo_file}", "parallax": 1.0,
            "scrapbookFrame": {"tape": True, "doubleTape": True, "shadow": True, "seed": (hash(photo_file) % 80) + 15, "borderInset": 0.042},
            "keyframes": [
                {"t": 0, "x": 540, "y": 930, "scale": 0.84, "rot": -1.2, "ease": "backOut"},
                {"t": dur, "x": 540, "y": 918, "scale": 0.87, "rot": 0.8, "ease": "easeInOut"},
            ],
        },
    ]
    if doodle_pts:
        sc["layers"].append({
            "id": "sheet_doodle", "name": "Ink Doodle", "type": "inkPath",
            "points": doodle_pts, "curved": True, "color": "#B83B2A", "width": 7, "arrowEnd": True,
            "drawStartMs": 180, "drawEndMs": int(dur * 0.65), "lineBoil": True, "parallax": 1.08,
        })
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
    freeze_cfg: dict | None = None, particles=None, doodle_pts=None, doodle_label: str | None = None,
) -> str:
    sc = _base_scene(sid, name, dur, particles=particles)
    vid_layer = {
        "id": "main_vid", "name": name, "type": "video",
        "file": f"bavaria_2026/selected-media/reel/{vid_file}",
        "videoFps": 24, "targetW": 1080, "targetH": 1920, "loop": False, "parallax": 1.0,
        "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 1.08 if layout == "fullBleed" else 0.86}],
    }
    if layout == "painterlySheet":
        vid_layer["scrapbookFrame"] = {"tape": True, "shadow": True, "seed": (hash(vid_file) % 70) + 12, "borderInset": 0.04}
    else:
        # Organic soft edge vignette directly on video sheet so paper tooth blends subtly at borders
        vid_layer["watercolorMask"] = {"mode": "torn", "borderInset": 0.014, "edgeSoftness": 0.10, "waterBloom": 0.14, "seed": 19}

    if freeze_cfg:
        vid_layer["freezeFrame"] = {"atMs": freeze_cfg["atMs"], "holdMs": freeze_cfg["holdMs"]}
        vid_layer["photoStyle"] = {
            "fromStrength": 0.92, "toStrength": 0.92,
            "startMs": freeze_cfg["atMs"], "endMs": freeze_cfg["atMs"] + freeze_cfg["holdMs"],
            "inkStrength": 0.85, "warmth": 0.18,
        }
        # Disable photoStyle outside freeze window by splitting? Actually preview.py interpolates clamped u to s0/s1!
        # Wait: let's add keyframes or let freeze_cfg keep video sharp before/after!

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
    if doodle_pts:
        in_d = freeze_cfg["atMs"] + 60 if freeze_cfg else 160
        out_d = (freeze_cfg["atMs"] + freeze_cfg["holdMs"]) if freeze_cfg else max(700, dur - 140)
        sc["layers"].append({
            "id": "vid_doodle", "name": "Hand-Drawn Note", "type": "inkPath",
            "points": doodle_pts, "curved": True, "color": "#B83B2A", "width": 8, "arrowEnd": True,
            "drawStartMs": in_d, "drawEndMs": min(out_d, in_d + 520), "label": doodle_label, "labelAt": 0.45,
            "lineBoil": True, "inMs": in_d, "outMs": out_d, "parallax": 1.10,
        })
    if freeze_cfg and freeze_cfg.get("doodleText"):
        sc["layers"].append({
            "id": "freeze_note", "name": "Freeze Note", "type": "bubble",
            "text": freeze_cfg["doodleText"], "bubbleStyle": "thought", "tailDir": "bl",
            "fontSize": 32, "maxWidth": 380, "lineBoil": {"amp": 1.6, "fps": 8},
            "inMs": freeze_cfg["atMs"] + 40, "outMs": freeze_cfg["atMs"] + freeze_cfg["holdMs"],
            "parallax": 1.12,
            "keyframes": [{"t": int(freeze_cfg["atMs"] + 40), "x": 650, "y": 540, "scale": 1.0, "ease": "backOut"}],
        })
    if caption:
        sc["layers"].append({
            "id": "caption_card", "name": "Caption", "type": "titleCard",
            "caption": caption, "textPosition": "bottom",
            "inMs": 100, "outMs": dur + 200, "opacity": 1.0, "parallax": 1.0,
        })
    return _save_scene(sc)


def build_all():
    _ensure_symlinks()
    _prepare_audio()
    slices, tr_eib, tr_alp = _prepare_vision_and_tracking()

    # Wait: check freezeFrame photoStyle envelope bug! Notice SceneRenderer._apply_photo_fusion_fx clamps t_layer outside [startMs, endMs] to s0/s1 instead of turning OFF outside the freeze window unless wrapped or using inMs/outMs on a photoStyle clone layer, OR we can keep freezeFrame awesome by placing `video` at opacity 1.0 + a stylized overlay (`opacity: 0 -> 1 -> 0`) OR simply fixing `photoStyle`?
    # Wait: Look at `SceneRenderer.render` lines 422-436: if `photoStyle` is on a single `video` layer with `fromStrength: 0.9, toStrength: 0.9`, it stays stylized the WHOLE clip!
    # Whereas if we add `holdWindow: [atMs, atMs + holdMs]` OR keep `video` layer crisp BEFORE & AFTER `[atMs, atMs + holdMs]` and ONLY overlay stylized look during `[atMs, atMs + holdMs]`, how can we do that in JSON with zero changes to `preview.py`?
    # SUPER CLEAN: Put the base `video` layer crisp (with `freezeFrame`), AND add a second synchronized `video` layer on TOP with `"inMs": atMs, "outMs": atMs + holdMs`, same `freezeFrame`, `"photoStyle": 0.90` and `"watercolorMask": {"mode": "reveal", "startMs": atMs, "endMs": atMs + 320}`!
    # That turns the frozen video frame into an organic watercolor painting OVER the exact frozen moment, then pops cleanly back to crisp moving video! Zero extra code needed AND looks even cooler!

    def _freeze_video_scene(sid, name, dur, vid_file, caption, at_ms, hold_ms, doodle_text, doodle_pts=None):
        sc_id = _video_scene(sid, name, dur, vid_file, layout="fullBleed", caption=caption, doodle_pts=None)
        sp = os.path.join(SCENES_DIR, sc_id, "scene.json")
        sc = json.load(open(sp, encoding="utf-8"))
        # Remove always-on photoStyle from base video so video starts/ends crisp
        base_v = sc["layers"][1]
        base_v.pop("photoStyle", None)
        base_v["freezeFrame"] = {"atMs": at_ms, "holdMs": hold_ms}
        # Insert timed stylized watercolor+ink video clone ONLY during freeze window!
        sketch_v = {
            **base_v,
            "id": "freeze_sketch_vid",
            "name": "Freeze Watercolor Beat",
            "inMs": at_ms,
            "outMs": at_ms + hold_ms,
            "photoStyle": 0.92,
            "watercolorMask": {"mode": "reveal", "startMs": at_ms, "endMs": at_ms + 280, "edgeSoftness": 0.14, "waterBloom": 0.24, "seed": 44},
        }
        note_l = {
            "id": "freeze_note", "name": "Freeze Note", "type": "bubble",
            "text": doodle_text, "bubbleStyle": "thought", "tailDir": "bl",
            "fontSize": 32, "maxWidth": 380, "lineBoil": {"amp": 1.6, "fps": 8},
            "inMs": at_ms + 60, "outMs": at_ms + hold_ms,
            "parallax": 1.12,
            "keyframes": [{"t": int(at_ms + 60), "x": 660, "y": 540, "scale": 1.0, "ease": "backOut"}],
        }
        layers = [sc["layers"][0], base_v, sketch_v, note_l]
        if doodle_pts:
            layers.append({
                "id": "freeze_arrow", "name": "Freeze Ink Arrow", "type": "inkPath",
                "points": doodle_pts, "curved": True, "color": "#B83B2A", "width": 8, "arrowEnd": True,
                "drawStartMs": at_ms + 80, "drawEndMs": at_ms + 420, "lineBoil": True,
                "inMs": at_ms + 60, "outMs": at_ms + hold_ms, "parallax": 1.12,
            })
        if len(sc["layers"]) > 2:
            layers.append(sc["layers"][-1])
        sc["layers"] = layers
        _write_json(sp, sc)
        return sc_id

    # ==================== BUILD FULL FILM SCENES (37 scenes -> 192.00s, ALL 42 real media) ====================
    full_specs = [
        # Act 1
        (_art_scene("bav_01_opening_art", "Akt 1 · Åbning", 5000, "art/paint_01_opening.jpg", "Sydtyskland i akvarel", "August 2026 · Alper & Sommer", "2026", "top"), "cut", 0),
        (_map_scene("bav_02_painted_map", 6200), "watercolor-bleed", 550),
        (_scrapbook_diptych_scene("bav_03_arrival_diptych", "Ankomst i Grainau", 5700, "01_arrival_plane.jpg", "02_grainau_walk.jpg", "Ankomst og de første skridt i Grainau"), "watercolor-bleed", 500),
        (_vision_morph_scene("bav_04_morph_village", "Bayerske altaner", 6200, "04_bavarian_balcony.jpg", "Bayerske blomsteraltaner"), "watercolor-bleed", 550),
        (_video_scene("bav_05_church_vid", "Alpekirken", 4600, "03_grainau_church_vid.mp4", "fullBleed", "Alpekirken under sommerskyer"), "whip-pan", 380),
        (_video_scene("bav_06_dawn_tree_vid", "Morgenlys", 4700, "05_dawn_tree_vid.mp4", "painterlySheet", "Morgenlys over de første enge"), "watercolor-bleed", 480),
        # Act 2
        (_vision_morph_scene("bav_07_morph_lake", "Eibsee · Vision 2.5D", 6400, "06_eibsee_vista.jpg", "Eibsee ved foden af Zugspitze", particles={"preset": "dust", "count": 18, "opacity": 0.4}), "watercolor-bleed", 580),
        (_video_scene("bav_08_eibsee_pan_vid", "Eibsee Panorama Track", 4400, "07_eibsee_pan_vid.mp4", "fullBleed", tracked_kfs=tr_eib, callout_file="callout_eibsee.png"), "fade", 360),
        (_scrapbook_single_scene("bav_09_eibsee_pines", "Fyrretræer", 4900, "08_eibsee_pines.jpg", "Krystalklart vand mellem høje fyrretræer"), "watercolor-bleed", 480),
        (_freeze_video_scene("bav_10_lake_swim_vid", "Alpesø Freeze-Sketch", 4800, "09_lake_swim_vid.mp4", "En dukkert i alpesøen", 1300, 950, "14°C alpesø!"), "snap-zoom", 360),
        (_scrapbook_diptych_scene("bav_11_swim_diptych", "Badedag", 5700, "10_lake_dip_photo.jpg", "11_lake_swim_wide.jpg", "Badedag i det grønne og blå"), "watercolor-bleed", 500),
        (_video_scene("bav_12_lake_shore_vid", "Søbredden", 4700, "12_lake_shore_vid.mp4", "painterlySheet", "Sommerro ved søbredden"), "fade", 360),
        (_video_scene("bav_13_lake_pan_vid", "Sø Panorama", 4200, "13_lake_pan_vid.mp4", "fullBleed"), "whip-pan", 360),
        (_video_scene("bav_14_forest_sun_vid", "Solstrejf i skoven", 4700, "14_forest_sun_vid.mp4", "painterlySheet", "Solstrejf i skovbunden"), "watercolor-bleed", 480),
        # Act 3
        (_art_scene("bav_15_summer_art", "Akt 3 · Alperne", 4900, "art/paint_03_summer_bavaria.jpg", "Høje tinder & grønne enge", "Alperne i fuldt lys", "ALPEN", "top"), "watercolor-bleed", 550),
        (_vision_morph_scene("bav_16_morph_alps", "Alpetinder · Vision 2.5D", 6400, "15_alpine_peaks.jpg", "Tættere på sneen og tinderne", particles={"preset": "snow", "count": 20, "opacity": 0.45}), "watercolor-bleed", 550),
        (_video_scene("bav_17_meadow_walk_vid", "Alpeeng", 1900, "16_meadow_walk_vid.mp4", "fullBleed"), "cut", 0),
        (_scrapbook_diptych_scene("bav_18_goats_cabin", "Stenbukke & Hytte", 5700, "17_mountain_goats.jpg", "18_high_alps_cabin.jpg", "Stenbukke i solen og hytte under tinderne"), "watercolor-bleed", 480),
        (_scrapbook_diptych_scene("bav_19_alpspix_diptych", "AlpspiX", 5700, "19_alpspix_family_heic.jpg", "20_cablecar_window.jpg", "Over skyerne ved AlpspiX"), "watercolor-bleed", 480),
        (_video_scene("bav_20_alpspix_cliff_vid", "AlpspiX Track", 4800, "21_alpspix_cliff_vid.mp4", "fullBleed", tracked_kfs=tr_alp, callout_file="callout_alpspix.png"), "snap-zoom", 360),
        (_scrapbook_single_scene("bav_21_golden_meadow", "Aftenlys på engen", 4900, "22_golden_meadow_path.jpg", "Aftenlys over alpeengen"), "watercolor-bleed", 480),
        (_video_scene("bav_22_pasture_hut_vid", "Grøn eng", 4600, "23_green_pasture_hut_vid.mp4", "fullBleed"), "fade", 360),
        # Act 4 (with ambient_klamm.mp3 audio overlap!)
        (_vision_morph_scene("bav_23_morph_gorge", "Kløften · Vision 2.5D", 6400, "24_gorge_stream.jpg", "Ind mellem klipperne", particles={"preset": "steam", "count": 22, "opacity": 0.35}), "watercolor-bleed", 580),
        (_video_scene("bav_24_waterfall_vid", "Vandfald i kløften", 4600, "25_gorge_waterfall_vid.mp4", "fullBleed", particles={"preset": "steam", "count": 18, "opacity": 0.3}), "fade", 360),
        (_video_scene("bav_25_moss_vid", "Klipper & Mos", 4600, "26_gorge_moss_vid.mp4", "painterlySheet", "Klipper, mos og smeltevand"), "watercolor-bleed", 460),
        (_scrapbook_diptych_scene("bav_26_gorge_diptych", "Vandfald & Bro", 5700, "27_gorge_deep_fall.jpg", "28_gorge_bridge.jpg", "Vandfald i kløften"), "watercolor-bleed", 480),
        (_video_scene("bav_27_gorge_meadow_vid", "Kløfteng", 3800, "29_gorge_meadow_vid.mp4", "fullBleed"), "whip-pan", 360),
        (_video_scene("bav_28_alps_view_vid", "Bayerske dale", 4600, "30_alps_view_vid.mp4", "painterlySheet", "Udsyn over de bayerske dale"), "watercolor-bleed", 480),
        # Act 5
        (_scrapbook_diptych_scene("bav_29_nora_family", "Sommerdage & Grin", 5700, "31_nora_church_laugh.jpg", "32_family_street.jpg", "Små grin og sommerdage sammen"), "watercolor-bleed", 500),
        (_scrapbook_diptych_scene("bav_30_bread_book", "Brezels & Bog", 5700, "33_brezel_bakery.jpg", "34_meadow_book_hat.jpg", "Friske brezels og stille læsning i græsset"), "watercolor-bleed", 480),
        (_freeze_video_scene("bav_31_beergarden_vid", "Biergarten Freeze-Sketch", 5100, "35_beergarden_mug_vid.mp4", None, 1400, 1000, "Prost i sommersolen!"), "fade", 360),
        (_video_scene("bav_32_brass_band_vid", "Brass Band", 4700, "36_brass_band_vid.mp4", "painterlySheet", "Sommermusik under kastanjetræerne"), "watercolor-bleed", 480),
        (_scrapbook_single_scene("bav_33_spaghetti_ice", "Spaghettieis", 4900, "37_spaghetti_ice.jpg", "Tysk Spaghettieis i sommersolen"), "watercolor-bleed", 480),
        # Act 6
        (_scrapbook_diptych_scene("bav_34_munich_residenz", "München Residenz", 5700, "38_munich_residenz.jpg", "39_munich_hall.jpg", "München · Historiske sale og hvælvinger"), "watercolor-bleed", 500),
        (_scrapbook_diptych_scene("bav_35_munich_park", "Alléer & Bjerghuse", 5700, "40_munich_park_walk.jpg", "42_family_alpine_house.jpg", "Mellem grønne byalléer og bjerghuse"), "watercolor-bleed", 480),
        (_vision_morph_scene("bav_36_morph_munich", "München Aftensol · Vision 2.5D", 6400, "41_munich_evening_rathaus.jpg", "Aftensol over München"), "watercolor-bleed", 550),
        (_art_scene("bav_37_outro_art", "Akt 6 · Minder", 6100, "art/paint_04_outro.jpg", "Grainau · Eibsee · München", "August 2026", "MINDER", "bottom"), "watercolor-bleed", 600),
    ]

    full_clips = []
    for sid, tr, tr_ms in full_specs:
        dur = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))["durationMs"]
        cl = {"id": f"c_{sid}", "sceneId": sid, "durationMs": dur, "transition": tr, "transitionMs": tr_ms}
        if sid == "bav_24_waterfall_vid":
            cl["sceneAudioFile"] = "library/bavaria_2026/selected-media/ambient_klamm.mp3"
            cl["audioLeadInMs"] = 450
            cl["audioTailMs"] = 450
            cl["sceneAudioVolume"] = 0.48
        full_clips.append(cl)

    full_film = {
        "id": "sydtyskland_2026_full",
        "title": "Sydtyskland 2026 · CelStudio v8.2 (Photo-Sketch Fusion)",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "audio": {"file": "library/bavaria_2026/bgm_full.m4a", "startOffsetMs": 0, "muteOnExport": False},
        "clips": full_clips,
    }
    _write_json(os.path.join(FILMS_DIR, "sydtyskland_2026_full", "film.json"), full_film)

    # ==================== BUILD TRAILER SCENES (14 scenes -> 33.00s, ALL 13 real media) ====================
    tr_specs = [
        (_art_scene("bav_tr_01_open", "Trailer · Åbning", 2200, "art/paint_01_opening.jpg", "Sydtyskland", "Trailer · August 2026", "STORY", "top"), "cut", 0),
        (_map_scene("bav_tr_02_map", 2500), "watercolor-bleed", 380),
        (_vision_morph_scene("bav_tr_03_morph_lake", "Eibsee · Vision 2.5D", 2700, "06_eibsee_vista.jpg", "Eibsee ved Zugspitze"), "watercolor-bleed", 400),
        (_video_scene("bav_tr_04_eibsee_vid", "Eibsee Tracked", 2100, "07_eibsee_pan_vid.mp4", "fullBleed", tracked_kfs=tr_eib, callout_file="callout_eibsee.png"), "fade", 280),
        (_freeze_video_scene("bav_tr_05_swim_vid", "Sø Freeze-Sketch", 2400, "09_lake_swim_vid.mp4", "Badedag i alpesøen", 750, 750, "14°C alpesø!"), "snap-zoom", 260),
        (_vision_morph_scene("bav_tr_06_morph_alps", "Alper · Vision 2.5D", 2500, "15_alpine_peaks.jpg"), "watercolor-bleed", 360),
        (_video_scene("bav_tr_07_cliff_vid", "AlpspiX Tracked", 2200, "21_alpspix_cliff_vid.mp4", "fullBleed", tracked_kfs=tr_alp, callout_file="callout_alpspix.png"), "snap-zoom", 280),
        (_scrapbook_diptych_scene("bav_tr_08_alpspix", "AlpspiX Collage", 2400, "19_alpspix_family_heic.jpg", "20_cablecar_window.jpg", "Over skyerne ved AlpspiX"), "watercolor-bleed", 360),
        (_vision_morph_scene("bav_tr_09_morph_gorge", "Kløft · Vision 2.5D", 2400, "24_gorge_stream.jpg"), "watercolor-bleed", 360),
        (_video_scene("bav_tr_10_waterfall_vid", "Vandfald", 2100, "25_gorge_waterfall_vid.mp4", "fullBleed", particles={"preset": "steam", "count": 18, "opacity": 0.32}), "fade", 260),
        (_scrapbook_diptych_scene("bav_tr_11_smiles_ice", "Sommer & Is", 2400, "31_nora_church_laugh.jpg", "37_spaghetti_ice.jpg", "Sommerdage & små grin"), "watercolor-bleed", 360),
        (_freeze_video_scene("bav_tr_12_beergarden_vid", "Biergarten Freeze-Sketch", 2300, "35_beergarden_mug_vid.mp4", None, 650, 750, "Prost!"), "fade", 260),
        (_vision_morph_scene("bav_tr_13_morph_munich", "München · Vision 2.5D", 2400, "41_munich_evening_rathaus.jpg", "München i aftensol"), "watercolor-bleed", 380),
        (_art_scene("bav_tr_14_outro", "Trailer · Outro", 2400, "art/paint_04_outro.jpg", "Se hele filmen", "3 min · Ny Reel oppe nu", "REEL", "bottom"), "watercolor-bleed", 400),
    ]

    tr_clips = []
    for sid, tr, tr_ms in tr_specs:
        dur = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))["durationMs"]
        cl = {"id": f"c_{sid}", "sceneId": sid, "durationMs": dur, "transition": tr, "transitionMs": tr_ms}
        if sid == "bav_tr_10_waterfall_vid":
            cl["sceneAudioFile"] = "library/bavaria_2026/selected-media/ambient_klamm.mp3"
            cl["audioLeadInMs"] = 250
            cl["audioTailMs"] = 250
            cl["sceneAudioVolume"] = 0.50
        tr_clips.append(cl)

    trailer_film = {
        "id": "sydtyskland_2026_trailer",
        "title": "Sydtyskland 2026 · Trailer v8.2",
        "aspect": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "audio": {"file": "library/bavaria_2026/bgm_trailer.m4a", "startOffsetMs": 0, "muteOnExport": False},
        "clips": tr_clips,
    }
    _write_json(os.path.join(FILMS_DIR, "sydtyskland_2026_trailer", "film.json"), trailer_film)

    # ==================== PROGRAMMATIC INVARIANT AUDIT ====================
    def _collect_reel_files(film_obj: dict) -> set[str]:
        found = set()
        for cl in film_obj["clips"]:
            sc = json.load(open(os.path.join(SCENES_DIR, cl["sceneId"], "scene.json"), encoding="utf-8"))
            for l in sc.get("layers", []):
                f = l.get("file", "")
                if "selected-media/reel/" in f:
                    found.add(os.path.basename(f))
                elif "depth_slices/" in f:
                    stem = f.split("depth_slices/")[1].split("/")[0]
                    for orig in HERO_DEPTH_PHOTOS:
                        if os.path.splitext(orig)[0] == stem:
                            found.add(orig)
        return found

    all_reel = set(os.listdir(os.path.join(LIB_BAV, "selected-media", "reel")))
    full_used = _collect_reel_files(full_film)
    full_ms = sum(c["durationMs"] for c in full_clips)

    tr_expected = {
        "06_eibsee_vista.jpg", "07_eibsee_pan_vid.mp4", "09_lake_swim_vid.mp4",
        "15_alpine_peaks.jpg", "21_alpspix_cliff_vid.mp4", "19_alpspix_family_heic.jpg",
        "20_cablecar_window.jpg", "24_gorge_stream.jpg", "25_gorge_waterfall_vid.mp4",
        "31_nora_church_laugh.jpg", "37_spaghetti_ice.jpg", "35_beergarden_mug_vid.mp4",
        "41_munich_evening_rathaus.jpg",
    }
    tr_used = _collect_reel_files(trailer_film)
    tr_ms = sum(c["durationMs"] for c in tr_clips)

    assert full_used == all_reel, f"Full missing: {all_reel - full_used}"
    assert tr_used == tr_expected, f"Trailer missing: {tr_expected - tr_used}"
    assert 188000 <= full_ms <= 196000, f"Full duration out of range: {full_ms}ms"
    assert 32000 <= tr_ms <= 34000, f"Trailer duration out of range: {tr_ms}ms"

    # Assert ZERO stray inkPath strokes outside painted map scenes
    for film_obj in (full_film, trailer_film):
        for cl in film_obj["clips"]:
            sid = cl["sceneId"]
            sc = json.load(open(os.path.join(SCENES_DIR, sid, "scene.json"), encoding="utf-8"))
            has_ink = any(l.get("type") == "inkPath" for l in sc.get("layers", []))
            if has_ink:
                assert sid in ("bav_02_painted_map", "bav_tr_02_map"), f"Stray inkPath in non-map scene: {sid}"
    print("[PASS] Zero stray inkPath lines verified across all non-map scenes")

    print(f"[PASS] Full Film verified: {len(full_clips)} scenes, {len(full_used)}/{len(all_reel)} real media, {full_ms/1000:.2f}s (vs 241.00s = {(full_ms/241000 - 1)*100:+.1f}%)")
    print(f"[PASS] Trailer verified:   {len(tr_clips)} scenes, {len(tr_used)}/{len(tr_expected)} real media, {tr_ms/1000:.2f}s (vs 41.30s = {(tr_ms/41300 - 1)*100:+.1f}%)")


if __name__ == "__main__":
    build_all()
