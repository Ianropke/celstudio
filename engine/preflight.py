"""CelStudio Environment Preflight Check (local-first, zero-cost diagnostics).

Inspects Python runtime, FFmpeg/FFprobe capabilities (VideoToolbox, vidstab,
blackdetect, freezedetect, ebur128), Blender, Chrome/Chromium, compiled Apple
Silicon Swift helpers, local CoreML/Whisper models, optional Python packages,
disk space, and RAM budget (tuned for 8 GB Apple Silicon).
"""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REQUIRED_PACKAGES = ("PIL", "numpy")
OPTIONAL_PACKAGES = ("cv2", "scipy", "onnxruntime", "mlx_whisper", "stable_whisper", "mcp")
SWIFT_BINARIES = ("vision_segment", "depth_anything", "metal_compositor", "image_meta")


def _run_quick(cmd: list[str], timeout: float = 6.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        out = (proc.stdout or proc.stderr or "").strip()
        return proc.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


def _find_blender() -> str | None:
    found = shutil.which("blender")
    if found:
        return found
    mac_path = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    return str(mac_path) if mac_path.is_file() else None


def _find_chrome() -> str | None:
    for cand in (
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ):
        if cand and Path(cand).is_file():
            return cand
    return None


def _detect_ram_gb() -> float | None:
    if platform.system() == "Darwin":
        ok, out = _run_quick(["sysctl", "-n", "hw.memsize"], timeout=2.0)
        if ok and out.isdigit():
            return round(int(out) / (1024**3), 2)
    try:
        if hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names and "SC_PHYS_PAGES" in os.sysconf_names:
            mem_bytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            return round(mem_bytes / (1024**3), 2)
    except Exception:
        pass
    return None


def _check_ffmpeg() -> dict[str, Any]:
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    info: dict[str, Any] = {
        "ok": bool(ffmpeg_bin and ffprobe_bin),
        "ffmpeg": ffmpeg_bin,
        "ffprobe": ffprobe_bin,
        "version": None,
        "videotoolbox": False,
        "filters": {
            "blackdetect": False,
            "freezedetect": False,
            "ebur128": False,
            "vidstabdetect": False,
        },
    }
    if not ffmpeg_bin:
        return info

    ok_v, out_v = _run_quick([ffmpeg_bin, "-version"], timeout=4.0)
    if ok_v and out_v:
        info["version"] = out_v.splitlines()[0]

    ok_e, out_e = _run_quick([ffmpeg_bin, "-hide_banner", "-encoders"], timeout=5.0)
    if ok_e:
        info["videotoolbox"] = "h264_videotoolbox" in out_e

    ok_f, out_f = _run_quick([ffmpeg_bin, "-hide_banner", "-filters"], timeout=5.0)
    if ok_f:
        for flt in list(info["filters"].keys()):
            info["filters"][flt] = flt in out_f

    return info


def _check_blender() -> dict[str, Any]:
    path = _find_blender()
    if not path:
        return {"ok": False, "path": None, "version": None}
    ok, out = _run_quick([path, "--version"], timeout=8.0)
    version = out.splitlines()[0] if (ok and out) else None
    return {"ok": ok, "path": path, "version": version}


def _check_chrome() -> dict[str, Any]:
    path = _find_chrome()
    return {"ok": bool(path), "path": path}


def _check_swift_bins(root: Path) -> dict[str, Any]:
    bins: dict[str, bool] = {}
    for name in SWIFT_BINARIES:
        p = root / "bin" / name
        bins[name] = p.is_file() and os.access(p, os.X_OK)
    return {
        "ok": all(bins.values()),
        "available": bins,
        "missing": [k for k, v in bins.items() if not v],
    }


def _check_models(root: Path) -> dict[str, Any]:
    models_dir = root / "models"
    depth_pkg = models_dir / "DepthAnythingV2SmallF16.mlpackage"
    whisper_bin = models_dir / "ggml-base.bin"
    whisper_cli = shutil.which("whisper-cli")
    return {
        "depth_anything_v2": depth_pkg.exists(),
        "whisper_base_model": whisper_bin.is_file(),
        "whisper_cli": whisper_cli,
    }


def _check_packages() -> dict[str, Any]:
    req = {pkg: importlib.util.find_spec(pkg) is not None for pkg in REQUIRED_PACKAGES}
    opt = {pkg: importlib.util.find_spec(pkg) is not None for pkg in OPTIONAL_PACKAGES}
    return {
        "ok": all(req.values()),
        "required": req,
        "optional": opt,
        "missing_required": [k for k, v in req.items() if not v],
    }


def run_preflight(root: str | Path | None = None, *, min_free_gb: float = 2.0) -> dict[str, Any]:
    """Run non-destructive environment preflight checks for CelStudio."""
    root_p = Path(root).expanduser().resolve() if root else Path(__file__).resolve().parent.parent

    py_ok = sys.version_info >= (3, 12)
    python_check = {
        "ok": py_ok,
        "version": platform.python_version(),
        "executable": sys.executable,
    }

    ffmpeg_check = _check_ffmpeg()
    blender_check = _check_blender()
    chrome_check = _check_chrome()
    swift_check = _check_swift_bins(root_p)
    models_check = _check_models(root_p)
    pkg_check = _check_packages()

    disk_target = root_p if root_p.exists() else Path.home()
    usage = shutil.disk_usage(disk_target)
    free_gb = round(usage.free / (1024**3), 2)
    total_gb = round(usage.total / (1024**3), 2)
    disk_ok = free_gb >= float(min_free_gb)
    disk_check = {
        "ok": disk_ok,
        "path": str(disk_target),
        "free_gb": free_gb,
        "total_gb": total_gb,
        "min_free_gb": float(min_free_gb),
    }

    ram_gb = _detect_ram_gb()
    cpu_count = os.cpu_count() or 2
    if ram_gb is not None and ram_gb <= 10.0:
        rec_workers = 2
    elif ram_gb is not None and ram_gb <= 18.0:
        rec_workers = min(4, max(2, cpu_count // 2))
    else:
        rec_workers = min(4, max(2, cpu_count // 2))

    system_check = {
        "platform": platform.system(),
        "machine": platform.machine(),
        "cpu_count": cpu_count,
        "ram_gb": ram_gb,
        "recommended_workers": rec_workers,
    }

    errors: list[str] = []
    warnings: list[str] = []
    recommendations: list[str] = []

    if not py_ok:
        errors.append(f"Python >= 3.12 kræves (fandt {python_check['version']}).")
    if not ffmpeg_check["ok"]:
        errors.append("FFmpeg/FFprobe mangler i PATH (installer via `brew install ffmpeg`).")
    if not pkg_check["ok"]:
        errors.append(f"Manglende krævede Python-pakker: {', '.join(pkg_check['missing_required'])}.")
    if not disk_ok:
        errors.append(f"For lidt ledig diskplads ({free_gb:.2f} GB < {min_free_gb:.2f} GB).")

    if not blender_check["ok"]:
        warnings.append("Blender blev ikke fundet (3D-titler og v11.3 VFX kræver Blender).")
        recommendations.append("Installér Blender på /Applications/Blender.app for 3D- og VFX-scener.")
    if not chrome_check["ok"]:
        warnings.append("Google Chrome/Chromium blev ikke fundet (web-overlays kræver Chrome).")
    if platform.system() == "Darwin" and not swift_check["ok"]:
        warnings.append(f"Manglende Swift-helpers i bin/: {', '.join(swift_check['missing'])}.")
        recommendations.append("Kompilér Swift-helpers med swiftc (se README.md / CI workflow).")
    if ffmpeg_check["ok"] and platform.system() == "Darwin" and not ffmpeg_check["videotoolbox"]:
        warnings.append("FFmpeg mangler h264_videotoolbox (falder tilbage til langsommere CPU libx264).")
    if not models_check["depth_anything_v2"]:
        recommendations.append("Kør `scripts/install_v9_models.sh` for lokal CoreML Depth Anything V2.")

    checks = {
        "python": python_check,
        "ffmpeg": ffmpeg_check,
        "blender": blender_check,
        "chrome": chrome_check,
        "swift_helpers": swift_check,
        "models": models_check,
        "packages": pkg_check,
        "disk": disk_check,
        "system": system_check,
    }

    return {
        "ok": len(errors) == 0,
        "root": str(root_p),
        "summary": {
            "errors": len(errors),
            "warnings": len(warnings),
        },
        "errors": errors,
        "warnings": warnings,
        "recommendations": recommendations,
        "recommended_workers": rec_workers,
        "checks": checks,
    }
