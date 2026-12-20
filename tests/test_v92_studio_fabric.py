"""CelStudio v9.2 Shared Studio Fabric tests (Capabilities 1-5 & CI-safe parity)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import mcp_server
from engine.agent_tools import validate_scene_qa
from engine.blueprints import build_film_from_blueprint
from engine.bridge import complete_bridge_span, ingest_bridge_span
from engine.photo_scout import scout_photo_inbox
from engine.preview import _extract_video_frames, _resolve_asset_path, render_film_mp4
from engine.studio_fabric import (
    ALLOWED_FPS,
    ASSET_TYPES,
    BRIDGE_SCHEMA_VERSION,
    FABRIC_SCHEMA_VERSION,
    BridgeSpanStore,
    StudioLibrary,
    heavy_compute_guard,
    validate_fps,
)


def _make_tone_wav(path: str, dur_sec: float = 2.0, freq: float = 440.0, lead_silence_sec: float = 0.0) -> str:
    sr = 44100
    n_sil = int(sr * max(0.0, lead_silence_sec))
    n_tone = int(sr * dur_sec)
    t = np.linspace(0, dur_sec, n_tone, endpoint=False)
    tone = (np.sin(2.0 * np.pi * freq * t) * 0.45 * 32767.0).astype("<i2")
    sig = np.concatenate([np.zeros(n_sil, dtype="<i2"), tone]) if n_sil > 0 else tone
    stereo = np.column_stack([sig, sig]).tobytes()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo)
    return path


def _save_jpeg_with_exif(
    path: Path,
    im: Image.Image,
    dt_str: str,
    lat: float | None = None,
    lon: float | None = None,
) -> None:
    exif = im.getexif()
    exif[36867] = dt_str
    if lat is not None and lon is not None:
        def _to_dms(val: float):
            aval = abs(val)
            d = int(aval)
            m_f = (aval - d) * 60.0
            m = int(m_f)
            s = int(round((m_f - m) * 60.0 * 100.0))
            return (Fraction(d, 1), Fraction(m, 1), Fraction(s, 100))

        exif[0x8825] = {
            1: "N" if lat >= 0 else "S",
            2: _to_dms(lat),
            3: "E" if lon >= 0 else "W",
            4: _to_dms(lon),
        }
    im.save(path, format="JPEG", quality=92, exif=exif.tobytes())


def _measure_max_volume_db(mp4_path: str, start_sec: float = 0.0, dur_sec: float | None = None) -> float:
    cmd = ["ffmpeg", "-hide_banner"]
    if start_sec > 0:
        cmd += ["-ss", f"{start_sec:.3f}"]
    if dur_sec is not None:
        cmd += ["-t", f"{dur_sec:.3f}"]
    cmd += ["-i", mp4_path, "-af", "volumedetect", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    m = re.search(r"max_volume:\s*([-\d.]+)\s*dB", proc.stderr)
    assert m, f"volumedetect missing max_volume in stderr:\n{proc.stderr}"
    return float(m.group(1))


def test_cap1_unified_fps_contract():
    for fps in ALLOWED_FPS:
        assert validate_fps(fps) == fps
        assert validate_fps(float(fps)) == fps
    for bad in (15, 23.976, 29.97, 60, 0, -25, "invalid"):
        try:
            validate_fps(bad)
            raise AssertionError(f"Expected ValueError for bad fps={bad}")
        except ValueError:
            pass

    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            mcp_server.ROOT = tmp
            res = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "create_scene", "arguments": {"name": "FPS30 Scene", "aspect": "9:16", "fps": 30}},
            })
            payload = json.loads(res["result"]["content"][0]["text"])
            assert payload["fps"] == 30

            bad_res = mcp_server.handle_request({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "create_scene", "arguments": {"name": "BadFPS", "aspect": "9:16", "fps": 60}},
            })
            assert bad_res["result"]["isError"] is True

            # Blueprint FPS propagation
            mdir = Path(tmp) / "bp_media"
            mdir.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (360, 640), (90, 120, 160)).save(mdir / "a.jpg")
            bp = build_film_from_blueprint(
                tmp, film_id="bp25", title="BP25", blueprint="comic_reel",
                media_dir=str(mdir), enable_neural_depth=False, fps=25,
            )
            assert bp["fps"] == 25
            sc = json.loads((Path(tmp) / "scenes" / "bp25_s01" / "scene.json").read_text())
            assert sc["fps"] == 25
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] Cap 1: Unified 24/25/30 FPS contract & blueprint propagation")


def test_cap2_shared_studio_library_and_relative_paths():
    orig_env = os.environ.get("STUDIO_LIBRARY_DIR")
    with tempfile.TemporaryDirectory() as tmp:
        lib_dir = Path(tmp) / "lib_a"
        ext_media = Path(tmp) / "external_media"
        ext_media.mkdir(parents=True, exist_ok=True)
        mug_png = ext_media / "fck_mug.png"
        Image.new("RGBA", (64, 64), (11, 60, 131, 255)).save(mug_png)
        ref_jpg = ext_media / "ian_ref.jpg"
        Image.new("RGB", (64, 64), (220, 180, 150)).save(ref_jpg)

        os.environ["STUDIO_LIBRARY_DIR"] = str(lib_dir)
        lib = StudioLibrary()
        char_doc = lib.upsert("character", {
            "id": "ian",
            "name": "Ian",
            "identityRefs": [str(ref_jpg)],
            "wardrobeRefs": [str(ref_jpg)],
            "poseBank": {"idle": str(mug_png)},
            "palette": ["#FFD84D", "#0B3C83"],
            "signatureMarks": ["FCK scarf"],
        }, copy_media=True)
        prop_doc = lib.upsert("prop", {"id": "fck_mug", "name": "FCK Mug", "cutoutPath": str(mug_png)}, copy_media=True)
        lib.upsert("location", {"id": "tuscany", "name": "Tenuta Sant'Ilario", "gps": {"lat": 43.7696, "lon": 11.2558, "radiusKm": 15}})
        lib.upsert("style_preset", {"id": "sunlit_comic", "name": "Sunlit Comic", "steppedFps": 12, "cameraFps": 30})
        lib.upsert("running_gag", {"id": "mug_gag", "name": "FCK Mug Everywhere", "propIds": ["fck_mug"], "characterIds": ["ian"]})

        # Stored JSON must contain relative paths (never absolute lib_dir prefixes)
        raw_prop_txt = (lib_dir / "props" / "fck_mug.json").read_text(encoding="utf-8")
        assert str(lib_dir) not in raw_prop_txt, f"Absolute library path leaked into JSON: {raw_prop_txt}"
        assert not Path(prop_doc["cutoutPath"]).is_absolute()
        assert not Path(char_doc["identityRefs"][0]).is_absolute()

        # Moving library directory must preserve all studio:// resolutions cleanly
        moved_dir = Path(tmp) / "lib_moved"
        shutil.move(str(lib_dir), str(moved_dir))
        os.environ["STUDIO_LIBRARY_DIR"] = str(moved_dir)
        resolved_prop = _resolve_asset_path(tmp, "any_scene", "studio://prop/fck_mug")
        assert os.path.exists(resolved_prop) and str(moved_dir) in resolved_prop
        assert len(StudioLibrary().list_assets()) == 5
        assert set(ASSET_TYPES) == {a["assetType"] for a in StudioLibrary().list_assets()}
    if orig_env is None:
        os.environ.pop("STUDIO_LIBRARY_DIR", None)
    else:
        os.environ["STUDIO_LIBRARY_DIR"] = orig_env
    print("[PASS] Cap 2: Shared Studio Library (5 types, relative paths, relocation-safe studio://)")


def test_cap3_bridge_span_and_centralized_423_lock():
    orig_root = mcp_server.ROOT
    orig_env = os.environ.get("STUDIO_LIBRARY_DIR")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            cel_root = tpath / "cel"
            lib_dir = tpath / "studio_lib"
            os.environ["STUDIO_LIBRARY_DIR"] = str(lib_dir)
            mcp_server.ROOT = str(cel_root)

            anchor_png = tpath / "anchor.png"
            im = Image.new("RGB", (360, 640), (45, 95, 165))
            ImageDraw.Draw(im).rectangle((60, 140, 300, 480), fill=(245, 200, 60))
            im.save(anchor_png)

            bstore = BridgeSpanStore(lib_dir)
            span = bstore.create_span(
                source={
                    "studio": "cutstudio", "projectId": "reel_demo", "timelineId": "tl_30",
                    "segmentId": "seg_01", "clipId": "c1", "inSec": 0.5, "outSec": 1.5,
                    "durationSec": 1.0, "speed": 1.0,
                },
                spec={
                    "fps": 30, "width": 360, "height": 640, "aspectRatio": "9:16",
                    "anchorImagePath": str(anchor_png),
                    "lighting": {"meanRgb": [120, 130, 140], "brightness": 0.5, "warmth": -0.05, "paletteHex": ["#2D5FA5"]},
                },
                span_id="span_lock_test",
            )

            ing = ingest_bridge_span(str(cel_root), span["spanId"], scene_id="sc_bridge", library_root=lib_dir)
            assert ing["ok"] and ing["fps"] == 30 and ing["durationMs"] == 1000

            # Lock scene and test centralized HTTP 423 guard across multiple mutating MCP tools
            sjson = cel_root / "scenes" / "sc_bridge" / "scene.json"
            sc = json.loads(sjson.read_text(encoding="utf-8"))
            sc["locked"] = True
            sjson.write_text(json.dumps(sc, indent=2), encoding="utf-8")

            for tool_name, args in (
                ("set_camera_keyframe", {"sceneId": "sc_bridge", "tMs": 100, "zoom": 1.2}),
                ("add_layer", {"sceneId": "sc_bridge", "type": "bubble", "text": "Hi"}),
                ("update_scene_fx", {"sceneId": "sc_bridge", "speedLines": 0.4}),
                ("build_puppet_rig", {"sceneId": "sc_bridge", "rigId": "r1", "parts": []}),
                ("bridge_span", {"action": "ingest", "spanId": "span_lock_test", "sceneId": "sc_bridge", "libraryRoot": str(lib_dir)}),
            ):
                resp = mcp_server.handle_request({
                    "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                })
                assert resp["result"].get("isError") is True, f"{tool_name} bypassed Scene Lock!"
                assert "423" in resp["result"]["content"][0]["text"]

            # Unlock and complete BridgeSpan render at 30 fps
            sc["locked"] = False
            sjson.write_text(json.dumps(sc, indent=2), encoding="utf-8")
            comp = complete_bridge_span(
                str(cel_root), span["spanId"], scene_id="sc_bridge",
                mute_music_on_export=True, hw_accel=True, gpu_accel=False, workers=1, library_root=lib_dir,
            )
            assert comp["ok"] and os.path.exists(comp["delivery"]["renderPath"])
            assert abs(float(comp["delivery"]["fps"]) - 30.0) < 0.1
            loaded = bstore.load_span(span["spanId"])
            assert loaded["status"] == "rendered" and loaded["delivery"]["renderSha256"]
    finally:
        mcp_server.ROOT = orig_root
        if orig_env is None:
            os.environ.pop("STUDIO_LIBRARY_DIR", None)
        else:
            os.environ["STUDIO_LIBRARY_DIR"] = orig_env
    print("[PASS] Cap 3: BridgeSpan ingest/complete + centralized HTTP 423 lock guard")


def test_cap4_scout_photo_inbox_with_imageio_and_heic():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        inbox = tpath / "2026-inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        lib_dir = tpath / "lib"

        # High-detail sharp photo (Copenhagen cluster)
        sharp = Image.new("RGB", (480, 640), (30, 50, 80))
        dr = ImageDraw.Draw(sharp)
        for x in range(20, 460, 24):
            dr.rectangle((x, 40, x + 12, 600), fill=(245, 200, 60))
        _save_jpeg_with_exif(inbox / "cph_01.jpg", sharp, "2026:07:10 14:00:00", 55.6761, 12.5683)

        # Near-duplicate but blurry version (Copenhagen cluster)
        blurry_dup = sharp.filter(ImageFilter.GaussianBlur(radius=9.0))
        _save_jpeg_with_exif(inbox / "cph_02_blur.jpg", blurry_dup, "2026:07:10 14:00:02", 55.6762, 12.5684)

        # Distinct photo in Tuscany cluster
        tusc = Image.new("RGB", (640, 480), (190, 120, 60))
        td = ImageDraw.Draw(tusc)
        td.polygon([(40, 440), (320, 60), (600, 440)], fill=(60, 110, 45))
        for y in range(60, 420, 20):
            td.line((60, y, 580, y), fill=(245, 230, 190), width=3)
        _save_jpeg_with_exif(inbox / "tuscany_01.jpg", tusc, "2026:08:15 18:30:00", 43.7696, 11.2558)

        # Real HEIC test on macOS via sips (never leaves temp files inside inbox)
        expected_count = 3
        if sys.platform == "darwin" and shutil.which("sips"):
            heic_out = inbox / "cph_03.heic"
            proc = subprocess.run(
                ["sips", "-s", "format", "heic", str(inbox / "cph_01.jpg"), "--out", str(heic_out)],
                capture_output=True, text=True,
            )
            if proc.returncode == 0 and heic_out.exists():
                expected_count = 4

        before_state = {p.name: p.stat().st_mtime_ns for p in inbox.iterdir()}
        manifest_out = tpath / "out" / "manifest.json"
        sheets_dir = tpath / "out" / "sheets"
        res = scout_photo_inbox(
            inbox,
            out_manifest_path=manifest_out,
            library_root=lib_dir,
            blur_threshold=60.0,
            dup_hamming_max=10,
            make_contact_sheets=True,
            contact_sheet_dir=sheets_dir,
            root=ROOT,
        )
        after_state = {p.name: p.stat().st_mtime_ns for p in inbox.iterdir()}
        assert before_state == after_state, "Inbox folder was modified during scouting!"

        if sys.platform == "darwin":
            assert res["metaBackend"] == "apple_imageio"
        assert res["summary"]["totalItems"] == expected_count
        assert res["summary"]["gpsClusterCount"] == 2
        assert res["summary"]["blurryCount"] >= 1
        assert res["summary"]["duplicateGroupCount"] >= 1
        by_fn = {it["filename"]: it for it in res["items"]}
        assert by_fn["cph_01.jpg"]["locationBucket"] == "copenhagen_frederiksberg"
        assert by_fn["tuscany_01.jpg"]["locationBucket"] == "tuscany"
        assert by_fn["cph_02_blur.jpg"]["isBlurry"] is True
        assert by_fn["cph_01.jpg"]["blurScore"] > by_fn["cph_02_blur.jpg"]["blurScore"]
        if "cph_03.heic" in by_fn:
            assert by_fn["cph_03.heic"]["width"] == 480 and by_fn["cph_03.heic"]["height"] == 640
            assert by_fn["cph_03.heic"]["gps"] is not None
            assert by_fn["cph_03.heic"]["blurScore"] is not None
        assert len(res["contactSheets"]) >= 2
    print("[PASS] Cap 4: scout_photo_inbox (ImageIO + HEIC, GPS clusters, blur, dhash dedup, read-only)")


def test_cap5_audio_silent_tail_and_resource_hygiene():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        sdir = tpath / "scenes" / "s_tail"
        (sdir / "assets").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (270, 480), (40, 80, 120)).save(sdir / "assets" / "bg.png")
        sjson = sdir / "scene.json"
        sjson.write_text(json.dumps({
            "id": "s_tail", "name": "Tail Scene", "width": 270, "height": 480,
            "durationMs": 2000, "fps": 25,
            "layers": [{"id": "bg", "type": "image", "file": "bg.png", "keyframes": [{"t": 0, "x": 135, "y": 240, "scale": 1}]}],
            "sfx": [{"id": "pop_ok", "preset": "pop", "atMs": 200}],
        }), encoding="utf-8")

        qa = validate_scene_qa(tmp, "s_tail", silent_tail_ms=1000)
        assert qa["ok"] and any(i["code"] == "planned_silent_tail" for i in qa["issues"])

        music_wav = _make_tone_wav(str(tpath / "films" / "f_tail" / "audio" / "music.wav"), dur_sec=3.0, lead_silence_sec=1.2)
        film = {
            "id": "f_tail", "width": 270, "height": 480, "fps": 25,
            "audio": {"file": music_wav, "muteOnExport": False, "audioStartOffsetMs": 1300, "silentTailMs": 1000},
            "clips": [{"id": "c1", "sceneId": "s_tail", "durationMs": 2000, "transition": "cut"}],
        }
        out_with_tail = str(tpath / "out_tail.mp4")
        render_film_mp4(tmp, film, out_with_tail, gpu_accel=False, workers=1)
        # 0.0..0.35s has foreground pop SFX + offset music; 0.55..0.90s proves audioStartOffsetMs skipped 1.2s silence; 1.15..1.95s is silent tail
        fg_db = _measure_max_volume_db(out_with_tail, start_sec=0.0, dur_sec=0.35)
        music_only_db = _measure_max_volume_db(out_with_tail, start_sec=0.55, dur_sec=0.35)
        tail_db = _measure_max_volume_db(out_with_tail, start_sec=1.15, dur_sec=0.8)
        assert fg_db > -25.0, f"Expected audible foreground SFX+music, got {fg_db} dB"
        assert music_only_db > -25.0, f"Expected audioStartOffsetMs=1300 to skip 1.2s silence, got {music_only_db} dB"
        assert tail_db <= -70.0, f"Expected silent tail <= -70 dB, got {tail_db} dB"

        # Muted music export preserves SFX while muting music, and writes clean silent AAC when no SFX/VO exist
        out_muted = str(tpath / "out_muted.mp4")
        render_film_mp4(tmp, film, out_muted, gpu_accel=False, workers=1, mute_music_on_export=True, silent_tail_ms=0)
        assert _measure_max_volume_db(out_muted, start_sec=0.0, dur_sec=0.45) > -25.0, "SFX should stay audible when muting music only"
        assert _measure_max_volume_db(out_muted, start_sec=0.65, dur_sec=1.2) <= -70.0, "Music leaked despite mute_music_on_export=True"

        sjson.write_text(json.dumps({
            "id": "s_nosfx", "name": "No SFX", "width": 270, "height": 480, "durationMs": 1000, "fps": 25,
            "layers": [{"id": "bg", "type": "image", "file": str(sdir / "assets" / "bg.png"), "keyframes": [{"t": 0, "x": 135, "y": 240, "scale": 1}]}],
        }), encoding="utf-8")
        # Quick scene-only muted render writes valid silent AAC stream
        out_silent_aac = str(tpath / "out_silent_aac.mp4")
        film_nosfx = {"id": "f_nosfx", "width": 270, "height": 480, "fps": 25, "audio": {"file": music_wav}, "clips": [{"id": "c1", "sceneId": "s_tail", "durationMs": 1000}]}
        render_film_mp4(tmp, film_nosfx, out_silent_aac, gpu_accel=False, workers=1, mute_music_on_export=True, silent_tail_ms=0)
        assert _measure_max_volume_db(out_silent_aac) <= -70.0

        # .video_cache LRU eviction test
        vid = str(tpath / "v_src.mp4")
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=160x160:r=25:d=0.4",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", vid,
        ], check=True)
        old_cache = tpath / ".video_cache" / "old_entry_160x160_25"
        old_cache.mkdir(parents=True, exist_ok=True)
        (old_cache / "frame_00001.jpg").write_bytes(b"x" * (65 * 1024 * 1024))
        (old_cache / ".done").write_text("ok")
        os.utime(old_cache / ".done", (1000, 1000))
        os.environ["CELSTUDIO_VIDEO_CACHE_MAX_MB"] = "64"
        try:
            _extract_video_frames(tmp, vid, fps=25, out_w=160, out_h=160)
            assert not old_cache.exists(), "Oldest .video_cache entry was not evicted by LRU cap!"
        finally:
            os.environ.pop("CELSTUDIO_VIDEO_CACHE_MAX_MB", None)

        # Cross-process heavy_compute_guard flock contention check
        lib_rt = tpath / "lock_lib"
        ready_flag = tpath / "child_acquired.flag"
        lock_script = (
            "import pathlib, sys, time\n"
            f"sys.path.insert(0, {ROOT!r})\n"
            "from engine.studio_fabric import heavy_compute_guard\n"
            f"with heavy_compute_guard('child', studio='cutstudio', library_root={str(lib_rt)!r}):\n"
            f"    pathlib.Path({str(ready_flag)!r}).write_text('1')\n"
            "    time.sleep(0.35)\n"
        )
        child = subprocess.Popen([sys.executable, "-c", lock_script])
        deadline = time.monotonic() + 5.0
        while not ready_flag.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready_flag.exists(), "Child failed to acquire lock"
        with heavy_compute_guard("parent", studio="celstudio", library_root=lib_rt, timeout_sec=5.0) as lease:
            assert lease["waitedSec"] >= 0.15 and lease["reentrant"] is False
            # Nested same-thread re-entrancy must succeed without deadlocking
            with heavy_compute_guard("nested", studio="celstudio", library_root=lib_rt, timeout_sec=0.5) as inner:
                assert inner["reentrant"] is True and inner["depth"] == 2
        child.wait(timeout=5)
        assert child.returncode == 0

        # TimeoutError guard when child holds lock past timeout_sec
        ready2 = tpath / "child_timeout.flag"
        lock_script2 = (
            "import pathlib, sys, time\n"
            f"sys.path.insert(0, {ROOT!r})\n"
            "from engine.studio_fabric import heavy_compute_guard\n"
            f"with heavy_compute_guard('holder', studio='cutstudio', library_root={str(lib_rt)!r}):\n"
            f"    pathlib.Path({str(ready2)!r}).write_text('1')\n"
            "    time.sleep(0.6)\n"
        )
        child2 = subprocess.Popen([sys.executable, "-c", lock_script2])
        deadline2 = time.monotonic() + 5.0
        while not ready2.exists() and time.monotonic() < deadline2:
            time.sleep(0.02)
        assert ready2.exists()
        try:
            with heavy_compute_guard("waiter", studio="celstudio", library_root=lib_rt, timeout_sec=0.22):
                raise AssertionError("Expected TimeoutError while child held heavy_compute.lock")
        except TimeoutError:
            pass
        child2.wait(timeout=5)
        assert child2.returncode == 0
    print("[PASS] Cap 5: Silent tail (-70dB verified), clean silent AAC, .video_cache LRU & cross-process lock")


def test_ci_safe_cross_repo_fabric_parity():
    sibling_root = Path(ROOT).parent / "cutstudio"
    pairs = [
        ("studio_fabric.py", Path(ROOT) / "engine" / "studio_fabric.py", sibling_root / "cutstudio" / "studio_fabric.py"),
        ("web_overlay.py", Path(ROOT) / "engine" / "web_overlay.py", sibling_root / "cutstudio" / "web_overlay.py"),
        ("editorial_callout.html", Path(ROOT) / "templates" / "overlays" / "editorial_callout.html", sibling_root / "cutstudio" / "templates" / "overlays" / "editorial_callout.html"),
    ]
    assert FABRIC_SCHEMA_VERSION == "studio_fabric/1.0"
    assert BRIDGE_SCHEMA_VERSION == "bridge_span/1.0"
    if not sibling_root.exists():
        print("[SKIP] Sibling cutstudio repo not present in CI; local schema contract verified")
        return
    for label, own, sibling in pairs:
        assert own.exists(), f"Missing {own}"
        assert sibling.exists(), f"Missing {sibling}"
        assert own.read_text(encoding="utf-8") == sibling.read_text(encoding="utf-8"), (
            f"{label} drifted between celstudio and cutstudio!"
        )
    print("[PASS] Cross-repo parity verified (studio_fabric.py, web_overlay.py, editorial_callout.html)")


if __name__ == "__main__":
    test_cap1_unified_fps_contract()
    test_cap2_shared_studio_library_and_relative_paths()
    test_cap3_bridge_span_and_centralized_423_lock()
    test_cap4_scout_photo_inbox_with_imageio_and_heic()
    test_cap5_audio_silent_tail_and_resource_hygiene()
    test_ci_safe_cross_repo_fabric_parity()
    print("ALL_V92_STUDIO_FABRIC_TESTS_PASSED")
