#!/usr/bin/env python3
"""Auto-discovering test runner for CelStudio.

Discovers every ``tests/test_*.py`` file, checks declared hardware/tool
requirements (Blender, Chrome, Apple Metal/Swift, local StudioLibrary/Desktop
fixtures, MLX/ONNX models), executes all runnable tests, and prints a clear
PASSED / FAILED / SKIPPED report.

Skipped tests are NEVER counted as passed.

Usage:
  python scripts/run_tests.py          # run full suite supported on this machine (--full)
  python scripts/run_tests.py --fast   # fast headless Python/MCP/CLI tier (<60s target)
  python scripts/run_tests.py --ci     # CI mode: skip only unavailable external deps, report loudly
  python scripts/run_tests.py --list   # list discovered tests and their requirement tags
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"

# Explicit external requirements per test file.
# Unlisted test_*.py files are treated as core (must run everywhere, including CI).
TEST_REQS: dict[str, tuple[str, ...]] = {
    "test_v101_vector_linkedin_4x5.py": ("resvg",),
    "test_v103_history_and_web_overlays.py": ("chrome",),
    "test_v105_music_video_engine.py": ("chrome", "metal"),
    "test_v106_graphic_primitives.py": ("chrome",),
    "test_v110_hotfixes.py": ("chrome", "metal", "studio_lib"),
    "test_v110_lyrics.py": ("chrome", "desktop_fixtures", "studio_lib", "mlx_lyrics"),
    "test_v110_neural_matting_inpaint.py": ("metal", "onnxruntime"),
    "test_v111_blender_bridge.py": ("blender", "desktop_fixtures"),
    "test_v112_hybrid_video_glue.py": ("blender",),
    "test_v112_proxy_and_compact_mcp.py": ("blender",),
    "test_v112_travel_audio_overlays.py": ("chrome",),
    "test_v113_pbr_vfx_pipeline.py": ("blender", "cv2"),
}

# Heavy/long-running or Apple-Silicon-only suites excluded from --fast tier.
HEAVY_TESTS: set[str] = {
    "test_v3_pipeline.py",
    "test_v90_neural_metal_engine.py",
    "test_v100_agentic_comics.py",
    "test_v104_music_reel_pipeline.py",
    "test_v110_hero_rgba.py",
    *TEST_REQS.keys(),
}


def _has_blender() -> bool:
    if shutil.which("blender"):
        return True
    return Path("/Applications/Blender.app/Contents/MacOS/Blender").is_file()


def _has_chrome() -> bool:
    for cand in (
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ):
        if cand and Path(cand).is_file():
            return True
    return False


def _has_metal() -> bool:
    return (
        platform.system() == "Darwin"
        and platform.machine() == "arm64"
        and (ROOT / "bin" / "metal_compositor").is_file()
    )


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def detect_capabilities() -> dict[str, bool]:
    return {
        "blender": _has_blender(),
        "chrome": _has_chrome(),
        "metal": _has_metal(),
        "resvg": shutil.which("resvg") is not None,
        "studio_lib": (Path.home() / "StudioLibrary").is_dir(),
        "desktop_fixtures": (Path.home() / "Desktop" / "v106_felttest" / "_work" / "beat_map.json").is_file(),
        "mlx_lyrics": _has_module("stable_whisper") and _has_module("mlx_whisper"),
        "onnxruntime": _has_module("onnxruntime"),
        "cv2": _has_module("cv2"),
    }


def _has_main_block(path: Path) -> bool:
    text = path.read_text(encoding="utf-8", errors="ignore")
    return "__main__" in text


def _run_test_file(path: Path) -> tuple[bool, float, str]:
    t0 = time.monotonic()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    if _has_main_block(path):
        cmd = [sys.executable, str(path)]
    else:
        # Execute all top-level test_*() functions for script-only files without __main__.
        snippet = (
            f"import importlib.util, sys; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            f"spec = importlib.util.spec_from_file_location('tmod', {str(path)!r}); "
            f"mod = importlib.util.module_from_spec(spec); "
            f"spec.loader.exec_module(mod); "
            f"fns = [(k, v) for k, v in vars(mod).items() if k.startswith('test_') and callable(v)]; "
            f"assert fns, 'No test_* functions found'; "
            f"[fn() for _, fn in fns]; "
            f"print(f'[PASS] Executed {{len(fns)}} test function(s) in {path.name}')"
        )
        cmd = [sys.executable, "-c", snippet]

    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    elapsed = time.monotonic() - t0
    tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return proc.returncode == 0, elapsed, tail


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-discovering CelStudio test runner")
    parser.add_argument("--ci", action="store_true", help="CI mode: report skipped hardware/external tests explicitly")
    parser.add_argument("--list", action="store_true", help="List discovered tests and requirement tags only")
    parser.add_argument("--core-only", action="store_true", help="Run only core tests with no external requirements")
    parser.add_argument("--fast", action="store_true", help="Run fast headless Python/MCP/CLI tier only (target <60s)")
    parser.add_argument("--full", action="store_true", help="Run full suite supported on this machine (default)")
    args = parser.parse_args()

    caps = detect_capabilities()
    test_files = sorted(TESTS_DIR.glob("test_*.py"))
    if not test_files:
        print("ERROR: No tests/test_*.py files found!", file=sys.stderr)
        return 1

    if args.list:
        print(f"Discovered {len(test_files)} test files:")
        for tf in test_files:
            reqs = TEST_REQS.get(tf.name, ())
            tag = ", ".join(reqs) if reqs else "core"
            print(f"  {tf.name:44s} [{tag}]")
        return 0

    print("CelStudio Test Runner")
    print("Capabilities:", ", ".join(f"{k}={'yes' if v else 'NO'}" for k, v in caps.items()))
    print("-" * 72)

    passed: list[tuple[str, float]] = []
    failed: list[tuple[str, float, str]] = []
    skipped: list[tuple[str, str]] = []

    for tf in test_files:
        reqs = TEST_REQS.get(tf.name, ())
        if args.fast and tf.name in HEAVY_TESTS:
            skipped.append((tf.name, "fast tier (heavy/external suite)"))
            print(f"[SKIP] {tf.name} (fast tier)")
            continue
        if args.core_only and reqs:
            skipped.append((tf.name, f"core-only mode (requires: {', '.join(reqs)})"))
            print(f"[SKIP] {tf.name} (core-only; requires: {', '.join(reqs)})")
            continue

        missing = [r for r in reqs if not caps.get(r, False)]
        if missing:
            reason = f"missing: {', '.join(missing)}"
            skipped.append((tf.name, reason))
            print(f"[SKIP] {tf.name} ({reason})")
            continue

        ok, elapsed, output = _run_test_file(tf)
        if ok:
            passed.append((tf.name, elapsed))
            print(f"[PASS] {tf.name} ({elapsed:.1f}s)")
        else:
            failed.append((tf.name, elapsed, output))
            print(f"[FAIL] {tf.name} ({elapsed:.1f}s)")
            # Print compact failure tail for quick debugging
            lines = output.splitlines()
            for ln in lines[-25:]:
                print(f"       {ln}")

    print("-" * 72)
    print(f"SUMMARY: {len(passed)} passed, {len(failed)} failed, {len(skipped)} skipped (total {len(test_files)})")
    if skipped:
        print("SKIPPED (NOT counted as passed):")
        for name, reason in skipped:
            print(f"  - {name}: {reason}")
    if failed:
        print("FAILED:")
        for name, _, _ in failed:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
