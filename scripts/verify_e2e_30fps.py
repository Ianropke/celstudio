#!/usr/bin/env python3
"""Real local 30 fps Cross-Studio E2E verification script (isolated temp dirs)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

CEL_DEV = Path(__file__).resolve().parent.parent
CUT_DEV = Path(os.environ.get("CUTSTUDIO_DEV_ROOT") or (CEL_DEV.parent / "cutstudio")).resolve()


def _make_video(dst: Path, w: int = 360, h: int = 640, fps: int = 30, dur: float = 2.0, hz: int = 440) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}:duration={dur:.2f}",
            "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration={dur:.2f}",
            "-c:v", "h264_videotoolbox", "-b:v", "2M", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", "-shortest", str(dst),
        ],
        check=True,
    )


def _save_jpeg_exif(path: Path, im: Image.Image, dt_str: str, lat: float, lon: float) -> None:
    exif = im.getexif()
    exif[36867] = dt_str

    def _dms(val: float):
        a = abs(val)
        d = int(a)
        mf = (a - d) * 60.0
        m = int(mf)
        s = int(round((mf - m) * 60.0 * 100.0))
        return (Fraction(d, 1), Fraction(m, 1), Fraction(s, 100))

    exif[0x8825] = {1: "N" if lat >= 0 else "S", 2: _dms(lat), 3: "E" if lon >= 0 else "W", 4: _dms(lon)}
    im.save(path, format="JPEG", quality=92, exif=exif.tobytes())


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="studio_fabric_e2e_") as tmp:
        tpath = Path(tmp)
        lib_dir = tpath / "StudioLibrary"
        inbox_dir = tpath / "inbox_photos"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        cel_ws = tpath / "cel_ws"
        cut_ws = tpath / "cut_ws"
        cel_ws.mkdir(parents=True, exist_ok=True)
        cut_ws.mkdir(parents=True, exist_ok=True)
        os.environ["STUDIO_LIBRARY_DIR"] = str(lib_dir)

        # 1. Sample photo inbox scouting (JPEG EXIF/GPS + HEIC via macOS sips) + Shared Library registration
        p1 = Image.new("RGB", (480, 640), (25, 65, 130))
        d1 = ImageDraw.Draw(p1)
        for x in range(20, 460, 28):
            d1.rectangle((x, 40, x + 14, 600), fill=(255, 210, 60))
        _save_jpeg_exif(inbox_dir / "parken_01.jpg", p1, "2026:05:10 15:00:00", 55.7026, 12.5721)
        _save_jpeg_exif(inbox_dir / "parken_02_blur.jpg", p1.filter(ImageFilter.GaussianBlur(radius=8)), "2026:05:10 15:00:02", 55.7026, 12.5721)

        if sys.platform == "darwin" and shutil.which("sips"):
            subprocess.run(
                ["sips", "-s", "format", "heic", str(inbox_dir / "parken_01.jpg"), "--out", str(inbox_dir / "parken_03.heic")],
                check=True, capture_output=True,
            )

        sys.path.insert(0, str(CEL_DEV))
        from engine.photo_scout import scout_photo_inbox
        from engine.studio_fabric import StudioLibrary as CelLib
        from engine.bridge import ingest_bridge_span, complete_bridge_span
        from engine.agent_tools import validate_scene_qa

        scout_manifest = scout_photo_inbox(
            inbox_dir,
            out_manifest_path=tpath / "scout_manifest.json",
            library_root=lib_dir,
            blur_threshold=60.0,
            root=str(CEL_DEV),
        )
        assert scout_manifest["ok"] and scout_manifest["summary"]["gpsClusterCount"] == 1

        prop_img = tpath / "fck_mug_src.png"
        Image.new("RGBA", (80, 80), (11, 60, 131, 255)).save(prop_img)
        cel_lib = CelLib(lib_dir)
        cel_lib.upsert("character", {"id": "ian", "name": "Ian", "identityRefs": [str(inbox_dir / "parken_01.jpg")], "palette": ["#0B3C83"]}, copy_media=True)
        prop_doc = cel_lib.upsert("prop", {"id": "fck_mug", "name": "FCK Mug", "cutoutPath": str(prop_img)}, copy_media=True)
        assert not Path(prop_doc["cutoutPath"]).is_absolute()

        # 2. CutStudio 30 fps project + 2 segments (seg_1 speed=0.5, seg_2 speed=1.0) -> initial render -> BridgeSpan export
        sys.path.insert(0, str(CUT_DEV))
        from cutstudio.project_store import ProjectStore
        from cutstudio.ingest import ingest_directory
        from cutstudio.schema import Timeline, VideoSegment
        from cutstudio.renderer import render_timeline
        from cutstudio.cache import SegmentCache, compute_segment_cache_key
        from cutstudio.qa import validate_timeline_qa
        from cutstudio.bridge import export_bridge_span, import_bridge_span

        store = ProjectStore(cut_ws)
        store.create_project("E2E 30fps", project_id="e2e30", default_fps=30.0, default_aspect="9:16")
        proj = store.resolve_project_root("e2e30")
        _make_video(proj / "raw" / "clip1.mp4", w=360, h=640, fps=30, dur=2.2, hz=440)
        _make_video(proj / "raw" / "clip2.mp4", w=360, h=640, fps=30, dur=2.0, hz=660)
        idx = ingest_directory(proj / "raw", proj / "proxies", proj / "index" / "clips_index.json", skip_whisper=True, skip_gemini=True, detect_shots=False)

        seg1 = VideoSegment(id="seg_1", clip_id="clip1", in_sec=0.5, out_sec=1.5, speed=0.5, layout_mode="fill", library_refs=["studio://prop/fck_mug"])
        seg2 = VideoSegment(id="seg_2", clip_id="clip2", in_sec=0.0, out_sec=1.0, speed=1.0, layout_mode="fill")
        tl = Timeline(name="master", version="v01", fps=30.0, aspect_ratio="9:16", v1_segments=[seg1, seg2])
        store.save_timeline("e2e30", "master_v01", tl, snapshot=False)

        r_warm = render_timeline(tl, idx, proj, proj / "exports" / "warm.mp4", use_cache=True, workers=1)
        assert r_warm.cache_hits == 0 and r_warm.cache_misses == 2
        old_k1 = compute_segment_cache_key(seg1, idx.by_id()["clip1"], tl, idx.by_id(), proj, False)
        old_k2 = compute_segment_cache_key(seg2, idx.by_id()["clip2"], tl, idx.by_id(), proj, False)

        exp = export_bridge_span(store, "e2e30", "master_v01", "seg_1", span_id="e2e_span_01", library_root=lib_dir)
        assert exp["fps"] == 30 and abs(exp["durationSec"] - 2.0) < 0.05

        # 3. CelStudio ingest -> lock guard check -> unlock -> add studio:// prop layer -> complete (muted music + 500ms silent tail)
        ing = ingest_bridge_span(str(cel_ws), "e2e_span_01", scene_id="sc_e2e", library_root=lib_dir)
        assert ing["ok"] and ing["fps"] == 30 and ing["durationMs"] == 2000

        sjson = cel_ws / "scenes" / "sc_e2e" / "scene.json"
        sc_doc = json.loads(sjson.read_text(encoding="utf-8"))
        sc_doc["locked"] = True
        sjson.write_text(json.dumps(sc_doc, indent=2), encoding="utf-8")
        try:
            ingest_bridge_span(str(cel_ws), "e2e_span_01", scene_id="sc_e2e", library_root=lib_dir)
            raise AssertionError("Expected HTTP 423 PermissionError on locked scene")
        except PermissionError as exc:
            assert "423" in str(exc)

        sc_doc["locked"] = False
        sc_doc["layers"].append({
            "id": "prop_mug", "name": "FCK Mug", "type": "image",
            "file": "studio://prop/fck_mug", "visible": True, "opacity": 1.0,
            "keyframes": [{"t": 0, "x": 180, "y": 480, "scale": 0.6}],
        })
        sjson.write_text(json.dumps(sc_doc, indent=2), encoding="utf-8")

        qa_cel = validate_scene_qa(str(cel_ws), "sc_e2e", silent_tail_ms=500)
        assert qa_cel["ok"], f"CelStudio QA failed: {qa_cel}"

        comp = complete_bridge_span(
            str(cel_ws), "e2e_span_01", scene_id="sc_e2e",
            mute_music_on_export=True, silent_tail_ms=500, hw_accel=True, gpu_accel=False, workers=1, library_root=lib_dir,
        )
        assert comp["ok"]
        cel_mp4 = comp["delivery"]["renderPath"]
        vd = subprocess.run(["ffmpeg", "-hide_banner", "-i", cel_mp4, "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, check=True)
        m_vol = re.search(r"max_volume:\s*([-\d.]+)\s*dB", vd.stderr)
        assert m_vol and float(m_vol.group(1)) <= -70.0

        # 4. Pull back into CutStudio -> self-contained copy -> selective SHA-256 invalidation -> re-render at 30 fps + QA
        imp = import_bridge_span(store, "e2e30", "e2e_span_01", library_root=lib_dir)
        assert imp["ok"] and imp["videoOverride"].startswith("processed/bridges/")
        assert (proj / imp["videoOverride"]).exists()
        cache = SegmentCache(proj / ".segment_cache")
        assert old_k1 in imp["invalidatedCacheKeys"] and not cache.path_for(old_k1).exists()
        assert cache.path_for(old_k2).exists()

        tl_final = store.load_timeline("e2e30", "master_v01")
        qa_cut = validate_timeline_qa(tl_final, idx, proj, timeline_id="master_v01")
        assert qa_cut.ok and qa_cut.error_count == 0

        final_mp4 = proj / "exports" / "final_30fps.mp4"
        r_final = render_timeline(tl_final, idx, proj, final_mp4, use_cache=True, workers=1, mute_music_on_export=True, silent_tail_ms=500)
        assert r_final.cache_hits == 1 and r_final.cache_misses == 1

        probe = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate,width,height:format=duration", "-of", "json", str(final_mp4)],
            capture_output=True, text=True, check=True,
        ).stdout)
        v_st = probe["streams"][0]
        dur_out = float(probe["format"]["duration"])
        assert v_st["r_frame_rate"] == "30/1", f"Expected 30/1 fps, got {v_st['r_frame_rate']}"
        assert abs(dur_out - 3.0) < 0.15, f"Expected 3.0s total duration, got {dur_out}"

        print(json.dumps({
            "e2e_ok": True,
            "scoutMetaBackend": scout_manifest["metaBackend"],
            "scoutItems": scout_manifest["summary"]["totalItems"],
            "celRenderFps": comp["delivery"]["fps"],
            "celMutedMaxDb": float(m_vol.group(1)),
            "cutOverridePath": imp["videoOverride"],
            "cutCacheHits": r_final.cache_hits,
            "cutCacheMisses": r_final.cache_misses,
            "finalFps": v_st["r_frame_rate"],
            "finalDurationSec": round(dur_out, 3),
            "qaCelOk": qa_cel["ok"],
            "qaCutErrors": qa_cut.error_count,
        }, indent=2))


if __name__ == "__main__":
    main()
