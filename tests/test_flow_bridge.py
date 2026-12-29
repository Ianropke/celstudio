"""Tests for Horizon 2 Item 7: Hybrid Flow-Bro Orkestrator med Sømkalibrering (flow_bridge/1.0)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from engine.flow_bridge import (
    FLOW_BRIDGE_SCHEMA_VERSION,
    calibrate_flow_bridge_clip,
    mcp_flow_bridge,
    prepare_flow_bridge,
    verify_flow_bridge_seam,
)


def _make_color_clip(path: Path, color: str, dur: float = 0.6, fps: int = 25, size: str = "160x120") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    return path


def _make_textured_clip(path: Path, eq_filter: str = "", dur: float = 0.6, fps: int = 25, size: str = "160x120") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    vf = f"format=yuv420p{',' + eq_filter if eq_filter else ''}"
    # Generate a single rich textured PNG (static across frames so seam = 0 px with real FFT texture)
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(7)
    h, w = int(size.split("x")[1]), int(size.split("x")[0])
    arr = rng.integers(50, 205, size=(h, w, 3), dtype=np.uint8)
    png_p = path.with_suffix(".seed.png")
    Image.fromarray(arr).save(png_p)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-loop", "1", "-framerate", str(fps), "-t", str(dur), "-i", str(png_p),
        "-vf", vf,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        str(path),
    ]
    subprocess.run(cmd, check=True, timeout=30)
    png_p.unlink(missing_ok=True)
    return path


def test_flow_bridge_prepare_calibrate_and_verify(tmp_path: Path) -> None:
    inc = _make_textured_clip(tmp_path / "inc.mp4", dur=0.5)
    bridge = _make_textured_clip(tmp_path / "bridge_raw.mp4", eq_filter="eq=brightness=-0.25", dur=0.5)
    out = _make_textured_clip(tmp_path / "out.mp4", dur=0.5)
    work = tmp_path / "work"

    manifest = prepare_flow_bridge(inc, out, work, prompt_hint="Smooth match cut")
    assert manifest["schema_version"] == FLOW_BRIDGE_SCHEMA_VERSION
    assert Path(manifest["exit_anchor_png"]).is_file()
    assert Path(manifest["entry_anchor_png"]).is_file()
    assert Path(manifest["manifest_path"]).is_file()

    cal_mp4 = work / "bridge_cal.mp4"
    cal = calibrate_flow_bridge_clip(
        bridge,
        manifest["exit_anchor_png"],
        manifest["entry_anchor_png"],
        cal_mp4,
        target_fps=25.0,
        match_grain=False,
    )
    assert cal_mp4.is_file()
    assert abs(cal["entry_luma_after"] - manifest["exit_stats"]["luma_mean"]) < abs(cal["entry_luma_before"] - manifest["exit_stats"]["luma_mean"])

    metrics, strip_im = verify_flow_bridge_seam(inc, cal_mp4, out, work, max_jump_px=0.5, max_dluma=5.0)
    assert metrics["entry_jump_px"] is not None and metrics["entry_jump_px"] < 0.5, metrics
    assert metrics["exit_jump_px"] is not None and metrics["exit_jump_px"] < 0.5, metrics
    assert metrics["entry_shift_status"] in ("measured", "identical"), metrics
    assert metrics["passed"] is True, metrics
    assert Path(metrics["seam_metrics_path"]).is_file()
    loaded = json.loads(Path(metrics["seam_metrics_path"]).read_text(encoding="utf-8"))
    assert loaded["passed"] is True
    assert strip_im.size[0] > 0


def test_estimate_subpixel_shift_textured_and_fail_closed(tmp_path: Path) -> None:
    import numpy as np
    from engine.flow_bridge import _probe_video, estimate_subpixel_shift_detail, estimate_subpixel_shift_px

    rng = np.random.default_rng(42)
    tex = rng.integers(30, 225, size=(120, 160, 3), dtype=np.uint8)
    black = np.zeros_like(tex)
    white = np.full_like(tex, 255)

    # Identical textured -> 0.0 px
    assert estimate_subpixel_shift_px(tex, tex.copy()) == 0.0

    # Shifted textured by 2 px -> ~2.0 px
    shifted = np.roll(tex, shift=2, axis=1)
    est = estimate_subpixel_shift_px(tex, shifted)
    assert est is not None and 1.5 <= est <= 2.5, est

    # Black vs textured -> fail-closed None ("insufficient_texture")
    val_bt, st_bt = estimate_subpixel_shift_detail(black, tex)
    assert val_bt is None and st_bt == "insufficient_texture"

    # Black vs white -> fail-closed None ("insufficient_texture")
    val_bw, st_bw = estimate_subpixel_shift_detail(black, white)
    assert val_bw is None and st_bw == "insufficient_texture"

    # FPS resampling 30 -> 24 without target_duration_sec preserves clip duration
    c30 = _make_color_clip(tmp_path / "c30.mp4", "#808080", dur=1.0, fps=30)
    anc = _make_color_clip(tmp_path / "anc.mp4", "#808080", dur=0.4, fps=24)
    man = prepare_flow_bridge(anc, anc, tmp_path / "m")
    cal_out = tmp_path / "cal24.mp4"
    res = calibrate_flow_bridge_clip(c30, man["exit_anchor_png"], man["entry_anchor_png"], cal_out, target_fps=24.0, match_grain=False)
    assert res["streamed"] is True
    assert abs(_probe_video(cal_out)["duration_sec"] - 1.0) < 0.15


def test_mcp_flow_bridge_run_all(tmp_path: Path) -> None:
    inc = _make_color_clip(tmp_path / "inc.mp4", "#888888", dur=0.4)
    bridge = _make_color_clip(tmp_path / "bridge.mp4", "#555555", dur=0.4)
    out = _make_color_clip(tmp_path / "out.mp4", "#888888", dur=0.4)
    env, strip = mcp_flow_bridge(
        {
            "action": "run_all",
            "incomingVideo": str(inc),
            "bridgeMp4": str(bridge),
            "outgoingVideo": str(out),
            "outDir": str(tmp_path / "mcp_work"),
            "matchGrain": False,
        },
        root=tmp_path,
    )
    assert env["ok"] is True
    assert env["data"]["seam_metrics"]["passed"] is True
    assert strip is not None


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        test_flow_bridge_prepare_calibrate_and_verify(p / "t1")
        test_estimate_subpixel_shift_textured_and_fail_closed(p / "t3")
        test_mcp_flow_bridge_run_all(p / "t2")
    print("FLOW_BRIDGE_TESTS_OK")
