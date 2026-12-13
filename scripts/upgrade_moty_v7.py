#!/usr/bin/env python3
"""Upgrade Man of the Year 2026 to v7 (CelStudio v8.2 Polish Pass) without touching v6 exports."""

import json
import os
import sys

ROOT = "/Users/ianropke/CelStudio"
SCENES_DIR = os.path.join(ROOT, "scenes")
FILM_JSON = os.path.join(ROOT, "films", "man_of_the_year_2026", "film.json")

sys.path.insert(0, ROOT)
from engine.agent_tools import validate_scene_qa
from engine.depth_matte import slice_photo_depth_layers

MUSICAL_SCENES = [
    "s01_morning_v3",
    "s02_gujarat_v5",
    "s03_dinner_v5",
    "s04_puregym_v5",
    "s04b_bookclub_v5",
    "s05a_tamil_v3",
    "s05b_bavaria_v3",
    "s05c_vicecity_v3",
    "s05d_parken_v5",
    "s06_time_cover",
]


def _load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def upgrade():
    # 1. Apple Vision 2.5D Depth Slicing on s01 Living Room (v3_01_morning_livingroom.jpg)
    lr_img = os.path.join(ROOT, "library", "locations", "v3_01_morning_livingroom.jpg")
    lr_slice_dir = os.path.join(ROOT, "library", "locations", "s01_depth")
    if not os.path.exists(os.path.join(lr_slice_dir, "layer_ink.png")):
        sres = slice_photo_depth_layers(lr_img, lr_slice_dir, mode="foreground")
        print(f"[Vision s01] {sres['backend']} fgRatio={sres.get('fgRatio')}")

    s01_p = os.path.join(SCENES_DIR, "s01_morning_v3", "scene.json")
    s01 = _load(s01_p)
    other_s01 = [l for l in s01["layers"] if l["id"] not in ("lr_real", "s01_bg", "s01_mid", "s01_fg", "s01_ink")]
    ps_s01 = {"fromStrength": 0.0, "toStrength": 0.90, "startMs": 3400, "endMs": 5599, "inkStrength": 0.95, "warmth": 0.14}
    s01_depth_layers = [
        {
            "id": "s01_bg", "name": "Living Room Vision BG", "type": "image",
            "file": "library/locations/s01_depth/layer_bg.png",
            "inMs": 0, "outMs": 5599, "parallax": 0.88, "opacity": 1.0,
            "photoStyle": ps_s01,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 0.71, "ease": "linear"}],
        },
        {
            "id": "s01_mid", "name": "Living Room Vision Mid", "type": "image",
            "file": "library/locations/s01_depth/layer_mid.png",
            "inMs": 0, "outMs": 5599, "parallax": 1.0, "opacity": 1.0,
            "photoStyle": ps_s01,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 0.71, "ease": "linear"}],
        },
        {
            "id": "s01_fg", "name": "Living Room Vision FG", "type": "image",
            "file": "library/locations/s01_depth/layer_fg.png",
            "inMs": 0, "outMs": 5599, "parallax": 1.12, "opacity": 1.0,
            "photoStyle": ps_s01,
            "keyframes": [{"t": 0, "x": 540, "y": 960, "scale": 0.71, "ease": "linear"}],
        },
        {
            "id": "s01_ink", "name": "Living Room Sketch Ink", "type": "image",
            "file": "library/locations/s01_depth/layer_ink.png",
            "blendMode": "multiply", "inMs": 3200, "outMs": 5599, "parallax": 1.02,
            "keyframes": [
                {"t": 3200, "x": 540, "y": 960, "scale": 0.71, "opacity": 0.0, "ease": "easeInOut"},
                {"t": 5550, "x": 540, "y": 960, "scale": 0.71, "opacity": 0.80, "ease": "easeOut"},
            ],
        },
    ]
    s01["layers"] = s01_depth_layers + other_s01
    s01["fx"]["handheld"] = {"enabled": True, "ampPx": 3.0, "freqHz": 0.30, "rotDeg": 0.0}
    s01["fx"]["ambient"] = {"preset": "steam", "count": 14, "opacity": 0.32}
    _save(s01_p, s01)

    # 2. Unify comic visual bind (sunlit_comic grade + light paper tooth + 8fps bubble lineBoil) across s01..s06
    for sid in MUSICAL_SCENES:
        sp = os.path.join(SCENES_DIR, sid, "scene.json")
        sc = _load(sp)
        fx = sc.setdefault("fx", {})
        fx["filmGrade"] = {"preset": "sunlit_comic", "grain": 0.018, "vignette": 0.10}
        fx["paperTexture"] = {"strength": 0.08, "mode": "multiply"}
        for l in sc.get("layers", []):
            if l.get("type") == "bubble":
                l["lineBoil"] = {"amp": 1.4, "fps": 8}

        # 3a. Parken cutout integration (zero stray red lines!)
        if sid == "s05d_parken_v5":
            for l in sc.get("layers", []):
                if l.get("id") == "ian_pk_roar":
                    l["liveActionMatch"] = {"enabled": True, "strength": 0.36, "blackMatch": 0.40}
                    l["motionBlur"] = {"strength": 0.55}
                    l["breathing"] = {"amp": 0.018, "freqHz": 0.55}

        # 3b. TIME cover leap smear, subtle breathing, handheld energy & embers/dust
        if sid == "s06_time_cover":
            fx["ambient"] = {"preset": "dust", "count": 24, "opacity": 0.46}
            fx["handheld"] = {"enabled": True, "ampPx": 2.5, "freqHz": 0.28, "rotDeg": 0.0}
            for l in sc.get("layers", []):
                if l.get("id") == "ian_burst":
                    l["motionBlur"] = {"strength": 0.48}
                    l["breathing"] = {"amp": 0.014, "freqHz": 0.42}

        _save(sp, sc)

    # 3c. s07_sofa_stinger: keep ALL comic FX OFF (realism) + add physical contactShadow under Coco
    s07_p = os.path.join(SCENES_DIR, "s07_sofa_stinger", "scene.json")
    s07 = _load(s07_p)
    s07["styleMode"] = "realism"
    s07.get("fx", {}).pop("filmGrade", None)
    s07.get("fx", {}).pop("paperTexture", None)
    for l in s07.get("layers", []):
        if l.get("id") == "coco_real":
            l["contactShadow"] = {"opacity": 0.36, "blurRadius": 12, "tilt": 0.20}
    _save(s07_p, s07)

    # 4. Beat-synced procedural SFX strictly inside 0..45,000ms (stinger 45.144..48.144s stays 100% silent!)
    film = _load(FILM_JSON)
    film["name"] = "Man of the Year 2026 — v7 Master Cut (CelStudio v8.2)"
    film["sfxTracks"] = [
        {"atMs": 5600, "preset": "slam", "volume": 0.42},
        {"atMs": 7679, "preset": "whoosh", "volume": 0.34},
        {"atMs": 13036, "preset": "whoosh", "volume": 0.32},
        {"atMs": 18393, "preset": "spark", "volume": 0.38},
        {"atMs": 23750, "preset": "pop", "volume": 0.32},
        {"atMs": 28036, "preset": "whoosh", "volume": 0.34},
        {"atMs": 30179, "preset": "whoosh", "volume": 0.34},
        {"atMs": 32321, "preset": "whoosh", "volume": 0.34},
        {"atMs": 34464, "preset": "pop", "volume": 0.38},
        {"atMs": 36264, "preset": "ding", "volume": 0.36},
        {"atMs": 40242, "preset": "slam", "volume": 0.50},
        {"atMs": 40320, "preset": "click", "volume": 0.42},
    ]
    _save(FILM_JSON, film)

    # 5. Scene QA audit
    for sid in ("s01_morning_v3", "s05d_parken_v5", "s06_time_cover", "s07_sofa_stinger"):
        qa = validate_scene_qa(ROOT, sid)
        print(f"[QA] {sid}: errors={qa['errorCount']} warnings={qa['warningCount']}")
        assert qa["errorCount"] == 0, f"QA error in {sid}: {qa}"

    print("[PASS] Man of the Year 2026 upgraded to v7 cleanly!")


if __name__ == "__main__":
    upgrade()
