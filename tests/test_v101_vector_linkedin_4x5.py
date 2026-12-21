#!/usr/bin/env python3
"""CelStudio v10.1 Verification Suite: Deterministic Vector/SVG Overlays, LinkedIn 4:5 QA, Post-Grade Accents, BT.709 & create_film."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.agent_tools import validate_scene_qa
from engine.bridge import ingest_bridge_span
from engine.preview import SceneRenderer, render_film_mp4
from engine.studio_fabric import BridgeSpanStore
from engine.vector_graphics import (
    eval_animated_vars,
    find_resvg_bin,
    render_diagram_overlay,
    render_editorial_caption_overlay,
    render_svg_to_rgba,
)


def _find_atom_offsets(mp4_path: Path) -> dict[str, int]:
    data = mp4_path.read_bytes()
    offsets: dict[str, int] = {}
    pos = 0
    while pos + 8 <= len(data):
        size, atype = struct.unpack(">I4s", data[pos : pos + 8])
        name = atype.decode("ascii", errors="ignore")
        if name not in offsets:
            offsets[name] = pos
        if size == 1:
            if pos + 16 > len(data):
                break
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
        elif size == 0:
            break
        pos += size
    return offsets


def _mcp_batch(requests: list[dict]) -> dict[int, dict]:
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, os.path.join(ROOT, "mcp_server.py")],
        input=payload,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    out: dict[int, dict] = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        doc = json.loads(line)
        if "id" in doc:
            out[doc["id"]] = doc
    return out


def test_resvg_svg_animation_and_accents():
    resvg_bin = find_resvg_bin()
    assert resvg_bin, "Expected resvg binary installed locally"

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1350">'
        '<rect x="100" y="500" width="200" height="200" fill="{{c_green}}"/>'
        '<rect x="320" y="500" width="200" height="200" fill="{{c_blue}}"/>'
        '<rect x="540" y="500" width="200" height="200" fill="{{c_orange}}"/>'
        '<rect x="760" y="500" width="200" height="200" fill="{{c_purple}}"/>'
        '<circle cx="{{cx}}" cy="850" r="30" fill="#2EAD6B"/>'
        "</svg>"
    )
    vars_mid = eval_animated_vars({"cx": [{"t": 0, "v": 200}, {"t": 1000, "v": 800, "ease": "linear"}]}, 500, 1000)
    assert abs(vars_mid["cx"] - 500.0) < 0.01
    vars_mid.update({"c_green": "#2EAD6B", "c_blue": "#2F7DE1", "c_orange": "#F28C28", "c_purple": "#7B4FD6"})
    rgba = render_svg_to_rgba(svg, 1080, 1350, variables=vars_mid)
    assert rgba.size == (1080, 1350) and rgba.mode == "RGBA"
    assert rgba.getpixel((200, 600))[:3] == (0x2E, 0xAD, 0x6B)
    assert rgba.getpixel((420, 600))[:3] == (0x2F, 0x7D, 0xE1)
    assert rgba.getpixel((640, 600))[:3] == (0xF2, 0x8C, 0x28)
    assert rgba.getpixel((860, 600))[:3] == (0x7B, 0x4F, 0xD6)
    assert rgba.getpixel((500, 850))[3] > 200
    print("[PASS] v10.1 resvg SVG rasterization & animated {{var}} substitution")


def test_post_grade_preserves_semantic_accents_and_caption_toggle():
    with tempfile.TemporaryDirectory() as tmp:
        sid = "s_test_v101"
        sdir = Path(tmp, "scenes", sid)
        (sdir / "assets").mkdir(parents=True)
        bg = Image.new("RGB", (1080, 1350), (11, 26, 43))
        bg.save(sdir / "assets" / "bg.png")

        sc = {
            "id": sid,
            "aspect": "4:5",
            "width": 1080,
            "height": 1350,
            "fps": 30,
            "durationMs": 2000,
            "styleMode": "classic",
            "fx": {"filmGrade": {"preset": "nordic_noir", "grain": 0.02, "vignette": 0.14}},
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover", "visible": True},
                {
                    "id": "svg_accents",
                    "type": "vectorOverlay",
                    "preset": "svg",
                    "svg": (
                        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1350">'
                        '<rect x="100" y="600" width="160" height="160" fill="#2EAD6B"/>'
                        '<rect x="300" y="600" width="160" height="160" fill="#2F7DE1"/>'
                        '<rect x="500" y="600" width="160" height="160" fill="#F28C28"/>'
                        '<rect x="700" y="600" width="160" height="160" fill="#7B4FD6"/>'
                        "</svg>"
                    ),
                    "visible": True,
                },
                {
                    "id": "diag",
                    "type": "vectorOverlay",
                    "preset": "diagram",
                    "config": {
                        "elements": [
                            {"type": "line", "points": [[180, 900], [540, 860], [900, 900]], "color": "#2EAD6B", "width": 8, "pulse": {"startMs": 0, "endMs": 2000, "color": "#F28C28", "radius": 14}},
                            {"type": "node", "x": 180, "y": 900, "label": "SYS", "color": "#2EAD6B", "alertAtMs": 500, "recoverAtMs": 1500, "alertColor": "#F28C28"},
                            {"type": "light", "x": 540, "y": 980, "radius": 18, "switchAtMs": 800, "onColor": "#2EAD6B", "offColor": "#D94B43"},
                            {"type": "pill", "x": 540, "y": 500, "text": "2027", "bgColor": "#0B1A2B", "borderColor": "#2EAD6B"},
                            {"type": "dayStrip", "x": 540, "y": 1080, "items": ["FRI", "SAT", "SUN", "MON"], "startMs": 0, "endMs": 2000},
                        ]
                    },
                    "visible": True,
                },
                {
                    "id": "cap",
                    "type": "vectorOverlay",
                    "preset": "editorial_caption",
                    "role": "caption",
                    "config": {"text": "2027: Change tracks. Keep running.", "bgColor": "#0B1A2B", "bgOpacity": 0.90},
                    "inMs": 0,
                    "outMs": 2000,
                    "visible": True,
                },
            ],
        }
        r = SceneRenderer(tmp, sc)
        # Check exact semantic accents survive nordic_noir grading (post-grade pass)
        im_on = r.render(1000, out_w=1080, gpu_accel=False, show_subtitles=True)
        for x, expected in (
            (180, (0x2E, 0xAD, 0x6B)),
            (380, (0x2F, 0x7D, 0xE1)),
            (580, (0xF2, 0x8C, 0x28)),
            (780, (0x7B, 0x4F, 0xD6)),
        ):
            got = im_on.getpixel((x, 680))
            assert got == expected, f"Accent shifted at x={x}: expected {expected}, got {got}"

        # Caption-free toggle removes caption layer while keeping diagram & SVG
        im_off = r.render(1000, out_w=1080, gpu_accel=False, show_subtitles=False)
        cap_band_on = im_on.crop((72, 140, 1008, 340)).tobytes()
        cap_band_off = im_off.crop((72, 140, 1008, 340)).tobytes()
        assert cap_band_on != cap_band_off, "show_subtitles=False must hide editorial_caption layer"
        assert im_off.getpixel((180, 680)) == (0x2E, 0xAD, 0x6B), "SVG diagram must remain when captions hidden"

        # 360 px mobile preview check + diagram direct smoke
        im_360 = r.render(1000, out_w=360, gpu_accel=True, show_subtitles=True)
        assert im_360.size == (360, 450)
        diag_ov = render_diagram_overlay(1080, 1350, sc["layers"][2], 900)
        assert diag_ov.getbbox() is not None
        cap_ov = render_editorial_caption_overlay(1080, 1350, sc["layers"][3], 900)
        bbox = cap_ov.getbbox()
        assert bbox is not None and bbox[0] >= 72 and bbox[2] <= 1008 and bbox[1] >= 140 and bbox[3] <= 340, f"Caption bbox outside safe zone: {bbox}"
    print("[PASS] v10.1 Post-grade semantic accent invariance, caption-free toggle & 4:5 Safe Zone rendering")


def test_linkedin_4x5_qa_and_bridge_resolution():
    with tempfile.TemporaryDirectory() as tmp:
        sid = "qa_4x5"
        sdir = Path(tmp, "scenes", sid)
        (sdir / "assets").mkdir(parents=True)
        Image.new("RGB", (1080, 1350), (11, 26, 43)).save(sdir / "assets" / "bg.png")

        bad_sc = {
            "id": sid,
            "aspect": "4:5",
            "width": 1080,
            "height": 1350,
            "fps": 30,
            "durationMs": 3000,
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png"},
                {"id": "miss_svg", "type": "vectorOverlay", "preset": "svg", "file": "nope.svg"},
                {"id": "bad_cap", "type": "vectorOverlay", "preset": "editorial_caption", "config": {"text": "Hi", "y": 500}},
                {"id": "ian_hero", "type": "image", "file": "bg.png", "role": "focal", "keyframes": [{"t": 0, "x": 540, "y": 1300}]},
            ],
        }
        (sdir / "scene.json").write_text(json.dumps(bad_sc), encoding="utf-8")
        rep = validate_scene_qa(tmp, sid)
        codes = {i["code"] for i in rep["issues"]}
        assert not rep["ok"]
        assert {"missing_asset", "linkedin_4x5_safe_zone", "linkedin_4x5_focal_zone"} <= codes, f"Missing QA codes: {rep}"

        good_sc = {
            "id": sid,
            "aspect": "4:5",
            "width": 1080,
            "height": 1350,
            "fps": 30,
            "durationMs": 3000,
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png"},
                {"id": "good_cap", "type": "vectorOverlay", "preset": "editorial_caption", "config": {"text": "Clean.", "y": 240}},
                {"id": "ian_hero", "type": "image", "file": "bg.png", "role": "focal", "keyframes": [{"t": 0, "x": 540, "y": 720}]},
            ],
        }
        (sdir / "scene.json").write_text(json.dumps(good_sc), encoding="utf-8")
        rep_ok = validate_scene_qa(tmp, sid)
        assert rep_ok["ok"] and rep_ok["warningCount"] == 0, f"Unexpected QA issues: {rep_ok}"

        # Verify BridgeSpan 4:5 dimension resolution (no fallback to 1920x1080)
        lib_dir = Path(tmp, "lib")
        store = BridgeSpanStore(lib_dir)
        span = store.create_span(
            source={"studio": "cutstudio", "projectId": "test_proj", "timelineId": "tl_4x5", "segmentId": "seg_1", "inSec": 0.0, "outSec": 2.0, "durationSec": 2.0},
            spec={"fps": 30, "aspectRatio": "4:5"},
            span_id="span_4x5_test",
        )
        ing = ingest_bridge_span(tmp, span["spanId"], scene_id="sc_bridge_4x5", library_root=lib_dir)
        b_sc = json.loads(Path(tmp, "scenes", ing["sceneId"], "scene.json").read_text(encoding="utf-8"))
        assert b_sc["width"] == 1080 and b_sc["height"] == 1350 and b_sc["aspect"] == "4:5", f"Bad bridge 4:5 dims: {b_sc}"
    print("[PASS] v10.1 LinkedIn 4:5 QA rules & BridgeSpan 4:5 (1080x1350) resolution")


def test_bt709_mp4_export_and_mcp_create_film():
    with tempfile.TemporaryDirectory() as tmp:
        sid = "s_bt709"
        sdir = Path(tmp, "scenes", sid)
        (sdir / "assets").mkdir(parents=True)
        Image.new("RGB", (1080, 1350), (11, 26, 43)).save(sdir / "assets" / "bg.png")
        sc = {
            "id": sid,
            "aspect": "4:5",
            "width": 1080,
            "height": 1350,
            "fps": 30,
            "durationMs": 1000,
            "styleMode": "classic",
            "fx": {"filmGrade": {"preset": "nordic_editorial"}},
            "layers": [
                {"id": "bg", "type": "image", "file": "bg.png", "fit": "cover"},
                {"id": "cap", "type": "vectorOverlay", "preset": "editorial_caption", "role": "caption", "config": {"text": "BT.709 test"}},
            ],
        }
        (sdir / "scene.json").write_text(json.dumps(sc), encoding="utf-8")
        film = {"id": "f_bt709", "width": 1080, "height": 1350, "fps": 30, "aspect": "4:5", "clips": [{"id": "c1", "sceneId": sid, "durationMs": 1000, "transition": "cut"}]}
        out_mp4 = Path(tmp, "out_4x5.mp4")
        res = render_film_mp4(tmp, film, str(out_mp4), workers=1, hw_accel=True, gpu_accel=True, fps=30)
        assert res["ok"] and out_mp4.exists()

        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,pix_fmt,r_frame_rate,color_space,color_primaries,color_transfer", "-of", "json", str(out_mp4)],
            capture_output=True, text=True, check=True,
        )
        st = json.loads(pr.stdout)["streams"][0]
        assert st["width"] == 1080 and st["height"] == 1350
        assert st["pix_fmt"] == "yuv420p"
        assert st["r_frame_rate"] == "30/1"
        assert st.get("color_space") == "bt709", f"Unexpected color_space: {st}"
        assert st.get("color_primaries") == "bt709", f"Unexpected color_primaries: {st}"
        assert st.get("color_transfer") == "bt709", f"Unexpected color_transfer: {st}"

        atoms = _find_atom_offsets(out_mp4)
        assert "moov" in atoms and "mdat" in atoms and atoms["moov"] < atoms["mdat"], f"moov not faststart: {atoms}"

    # Verify MCP create_film + version 10.1.0 + render_scene_preview outPath/hideRoles (cleaned up afterwards)
    fid_tmp = "tmp_v101_mcp_test"
    fjson_tmp = Path(ROOT, "films", fid_tmp)
    sid_tmp = "tmp_v101_mcp_scene"
    sdir_tmp = Path(ROOT, "scenes", sid_tmp)
    preview_tmp = Path(ROOT, "exports", "tmp_v101_preview_360.png")
    try:
        resps = _mcp_batch([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "create_scene", "arguments": {"sceneId": sid_tmp, "name": "TMP v101 MCP Scene", "aspect": "4:5", "durationMs": 2000, "fps": 30},
            }},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "add_layer", "arguments": {
                    "sceneId": sid_tmp, "type": "vectorOverlay", "layerId": "cap1", "preset": "editorial_caption", "role": "caption",
                    "config": {"text": "MCP 4:5 test"},
                },
            }},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "create_film", "arguments": {
                    "filmId": fid_tmp, "aspect": "4:5", "fps": 30, "overwrite": True,
                    "clips": [{"sceneId": sid_tmp, "durationMs": 2000}],
                },
            }},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
                "name": "render_scene_preview", "arguments": {
                    "sceneId": sid_tmp, "tMs": 500, "width": 360, "showSubtitles": False, "outPath": str(preview_tmp),
                },
            }},
        ])
        assert resps[1]["result"]["serverInfo"]["version"] == "10.6.0"
        c_film = json.loads(resps[4]["result"]["content"][0]["text"])
        assert c_film["width"] == 1080 and c_film["height"] == 1350 and c_film["fps"] == 30
        assert preview_tmp.exists()
        with Image.open(preview_tmp) as pim:
            assert pim.size == (360, 450)
    finally:
        import shutil
        shutil.rmtree(fjson_tmp, ignore_errors=True)
        shutil.rmtree(sdir_tmp, ignore_errors=True)
        if preview_tmp.exists():
            preview_tmp.unlink()
    print("[PASS] v10.1 BT.709 +faststart 4:5 MP4 export & MCP create_film / 360px outPath preview")


if __name__ == "__main__":
    test_resvg_svg_animation_and_accents()
    test_post_grade_preserves_semantic_accents_and_caption_toggle()
    test_linkedin_4x5_qa_and_bridge_resolution()
    test_bt709_mp4_export_and_mcp_create_film()
    print("\nALL CELSTUDIO v10.1 VECTOR & LINKEDIN 4:5 TESTS PASSED!")
