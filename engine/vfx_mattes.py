"""CelStudio v11.3 VFX Occlusion Mattes, Depth Reference & Wet-Surface Specular Masking (G2).

Provides 8 GB M1 RAM-safe, SHA-256 cached foreground matting and surface analysis:
- Frame-range BiRefNet-V2 FP16 matting + foreground color decontamination via isolated
  `python -m engine.neural_planes matting` subprocesses under `heavy_compute_guard`.
- CoreML Depth Anything V2 reference estimation + ground-plane depth slope fit for mist/haze calibration.
- Wet-surface specular mask extraction from damp cobblestone/asphalt highlights to modulate 3D reflections.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

import cv2
import numpy as np
from PIL import Image

from engine.depth_matte import ensure_vision_binary
from engine.neural_depth import estimate_depth_map
from engine.neural_planes import decontaminate_foreground, model_fingerprint
from engine.studio_fabric import atomic_write_json, heavy_compute_guard

MATTES_SCHEMA_VERSION = "vfx_mattes/1.0"
ENGINE_ROOT = Path(__file__).resolve().parent.parent


def _frame_path(frames_dir: Path, idx: int) -> Path:
    return frames_dir / f"frame_{int(idx):04d}.png"


def expand_frame_ranges(ranges: Sequence[tuple[int, int]], max_frame: int) -> list[int]:
    """Expand inclusive (start, end) frame ranges into a sorted deduplicated list of indices."""
    idxs: set[int] = set()
    for a, b in ranges:
        lo = max(0, int(a))
        hi = min(int(max_frame), int(b))
        for f in range(lo, hi + 1):
            idxs.add(f)
    return sorted(idxs)


def generate_birefnet_range_mattes(
    frames_dir: str | Path,
    frame_indices: Sequence[int],
    out_dir: str | Path,
    *,
    batch_size: int = 20,
    python_bin: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run BiRefNet-V2 FP16 + foreground color decontamination strictly on selected frame indices.

    Executes `python -m engine.neural_planes matting` in sequential RAM-isolated subprocess batches
    so Peak RSS stays bounded on 8 GB Apple Silicon machines. Each frame outputs:
      - `alpha/alpha_%04d.png` (8-bit L)
      - `fg/fg_%04d.png` (RGBA with decontaminated foreground RGB)
    """
    fdir = Path(frames_dir).expanduser().resolve()
    odir = Path(out_dir).expanduser().resolve()
    alpha_dir = odir / "alpha"
    fg_dir = odir / "fg"
    alpha_dir.mkdir(parents=True, exist_ok=True)
    fg_dir.mkdir(parents=True, exist_ok=True)

    sorted_idxs = sorted({int(i) for i in frame_indices if _frame_path(fdir, int(i)).is_file()})
    if not sorted_idxs:
        raise ValueError(f"Ingen gyldige frames fundet i {fdir} for frame_indices.")

    mf = model_fingerprint("matting") or "birefnet_missing"
    manifest_p = odir / "birefnet_manifest.json"

    h = hashlib.sha256()
    h.update(MATTES_SCHEMA_VERSION.encode("utf-8"))
    h.update(mf.encode("utf-8"))
    h.update(json.dumps({"framesDir": str(fdir), "indices": sorted_idxs}, sort_keys=True).encode("utf-8"))
    cache_key = h.hexdigest()[:24]

    if not force and manifest_p.is_file():
        try:
            cached = json.loads(manifest_p.read_text(encoding="utf-8"))
            all_ok = all(
                (alpha_dir / f"alpha_{i:04d}.png").is_file() and (fg_dir / f"fg_{i:04d}.png").is_file()
                for i in sorted_idxs
            )
            if cached.get("cacheKey") == cache_key and cached.get("ok") and all_ok:
                cached["cacheHit"] = True
                return cached
        except Exception:
            pass

    py_exe = python_bin or sys.executable
    pending: list[int] = []
    for i in sorted_idxs:
        if force or not ((alpha_dir / f"alpha_{i:04d}.png").is_file() and (fg_dir / f"fg_{i:04d}.png").is_file()):
            pending.append(i)

    batch_lim = max(1, min(40, int(batch_size or 20)))
    batch_stats: list[dict[str, Any]] = []
    frame_results: dict[str, Any] = {}

    if pending:
        env = dict(os.environ)
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{ENGINE_ROOT}:{prev_pp}" if prev_pp else str(ENGINE_ROOT)

        for start in range(0, len(pending), batch_lim):
            chunk = pending[start : start + batch_lim]
            jobs = [
                {
                    "id": f"f{i:04d}",
                    "plate": str(_frame_path(fdir, i)),
                    "mask_out": str(alpha_dir / f"alpha_{i:04d}.png"),
                    "fg_out": str(fg_dir / f"fg_{i:04d}.png"),
                }
                for i in chunk
            ]
            with tempfile.TemporaryDirectory(prefix="cel_vfx_birefnet_") as td:
                jobs_p = Path(td) / "jobs.json"
                res_p = Path(td) / "result.json"
                jobs_p.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
                with heavy_compute_guard(f"vfx_birefnet_batch_{chunk[0]}_{chunk[-1]}", studio="celstudio"):
                    proc = subprocess.run(
                        [py_exe, "-m", "engine.neural_planes", "matting", "--jobs", str(jobs_p), "--out", str(res_p)],
                        capture_output=True,
                        text=True,
                        env=env,
                        timeout=max(180, len(chunk) * 35),
                    )
                if proc.returncode != 0 or not res_p.is_file():
                    raise RuntimeError(
                        f"BiRefNet-V2 batch {chunk[0]}..{chunk[-1]} fejlede (rc={proc.returncode}): {(proc.stderr or proc.stdout)[-800:]}"
                    )
                res_data = json.loads(res_p.read_text(encoding="utf-8"))
                batch_stats.append(
                    {
                        "frameStart": chunk[0],
                        "frameEnd": chunk[-1],
                        "count": len(chunk),
                        "peakRssMb": res_data.get("peakRssMb"),
                        "totalSec": res_data.get("totalSec"),
                        "activeEp": (res_data.get("model") or {}).get("activeEp"),
                    }
                )
                for item in res_data.get("results") or []:
                    frame_results[str(item.get("id"))] = item

    # Compute summary coverage stats across all requested frames
    covs: list[float] = []
    for i in sorted_idxs:
        a = np.asarray(Image.open(alpha_dir / f"alpha_{i:04d}.png").convert("L"), dtype=np.float32) / 255.0
        covs.append(float((a > 0.35).mean()))

    manifest = {
        "ok": True,
        "schemaVersion": MATTES_SCHEMA_VERSION,
        "cacheKey": cache_key,
        "cacheHit": False,
        "modelFingerprint": mf,
        "framesDir": str(fdir),
        "alphaDir": str(alpha_dir),
        "fgDir": str(fg_dir),
        "frameIndices": sorted_idxs,
        "frameCount": len(sorted_idxs),
        "newlyComputed": len(pending),
        "meanFgCoverage": round(float(np.mean(covs)), 4) if covs else 0.0,
        "batches": batch_stats,
        "peakRssMb": max((float(b.get("peakRssMb") or 0.0) for b in batch_stats), default=0.0),
    }
    atomic_write_json(manifest_p, manifest)
    return manifest


def estimate_reference_depths(
    frames_dir: str | Path,
    frame_indices: Sequence[int],
    out_dir: str | Path,
    *,
    root: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run CoreML Depth Anything V2 on reference frames and fit ground-plane depth falloff profile."""
    fdir = Path(frames_dir).expanduser().resolve()
    odir = Path(out_dir).expanduser().resolve()
    odir.mkdir(parents=True, exist_ok=True)
    manifest_p = odir / "depth_reference.json"

    sorted_idxs = sorted({int(i) for i in frame_indices if _frame_path(fdir, int(i)).is_file()})
    if not sorted_idxs:
        raise ValueError("Ingen gyldige referenceframes til dybdeestimering.")

    h = hashlib.sha256()
    h.update(MATTES_SCHEMA_VERSION.encode("utf-8"))
    h.update(json.dumps({"framesDir": str(fdir), "indices": sorted_idxs}, sort_keys=True).encode("utf-8"))
    cache_key = h.hexdigest()[:24]

    if not force and manifest_p.is_file():
        try:
            cached = json.loads(manifest_p.read_text(encoding="utf-8"))
            all_ok = all((odir / f"depth_{i:04d}.png").is_file() for i in sorted_idxs)
            if cached.get("cacheKey") == cache_key and cached.get("ok") and all_ok:
                cached["cacheHit"] = True
                return cached
        except Exception:
            pass

    entries: list[dict[str, Any]] = []
    # Prefer live ~/CelStudio models if dev repo does not contain models/
    eff_root = str(root) if root else (
        str(Path.home() / "CelStudio") if (Path.home() / "CelStudio" / "models").is_dir() else str(ENGINE_ROOT)
    )

    for idx in sorted_idxs:
        in_p = _frame_path(fdir, idx)
        out_p = odir / f"depth_{idx:04d}.png"
        dinfo = estimate_depth_map(str(in_p), str(out_p), root=eff_root)

        # Fit vertical ground-plane inverse-depth slope across lower central strip (y in [0.58..0.95], x in [0.25..0.75])
        d_arr = np.asarray(Image.open(out_p).convert("L"), dtype=np.float32) / 255.0
        H, W = d_arr.shape
        y0, y1 = int(0.58 * H), int(0.95 * H)
        x0, x1 = int(0.25 * W), int(0.75 * W)
        row_med = np.median(d_arr[y0:y1, x0:x1], axis=1)
        ys = np.linspace(0.58, 0.95, len(row_med), dtype=np.float32)
        slope, intercept = np.polyfit(ys, row_med, 1)
        # Estimate horizon y where depth extrapolates to sky/far percentile (5th percentile of upper half)
        sky_depth = float(np.percentile(d_arr[: int(0.45 * H), :], 10))
        est_horizon_y = float(np.clip((sky_depth - intercept) / slope, 0.25, 0.70)) if abs(slope) > 0.05 else 0.55

        entries.append(
            {
                "frame": idx,
                "depthPath": str(out_p),
                "backend": dinfo["backend"],
                "minDepth": dinfo["minDepth"],
                "maxDepth": dinfo["maxDepth"],
                "groundSlopePerNormY": round(float(slope), 4),
                "groundIntercept": round(float(intercept), 4),
                "estimatedHorizonNormY": round(est_horizon_y, 4),
                "skyDepthFloor": round(sky_depth, 4),
            }
        )

    manifest = {
        "ok": True,
        "schemaVersion": MATTES_SCHEMA_VERSION,
        "cacheKey": cache_key,
        "cacheHit": False,
        "frames": entries,
    }
    atomic_write_json(manifest_p, manifest)
    return manifest


def generate_wet_specular_mask(
    frames_dir: str | Path,
    frame_indices: Sequence[int],
    out_dir: str | Path,
    *,
    ground_y_start: float = 0.50,
    horizon_fade_band: float = 0.08,
    blur_px: float = 2.5,
    fg_alpha_dir: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Generate per-frame wet-surface specular reflectance masks from road luminance & puddle contrast.

    Combines:
      1. Warm specular glints on wet asphalt/cobblestones (bright local highlights on the lower road plane).
      2. Mirror-dark standing puddles surrounded by damp texture (local dark pockets below road median
         that strongly reflect vertical objects at grazing angles).
      3. Smooth vertical horizon gate so sky/trees above `ground_y_start` are zeroed out.
      4. Optional exclusion of foreground subject matte (`fg_alpha_dir`) so shoes/coat never act as road.
    """
    fdir = Path(frames_dir).expanduser().resolve()
    odir = Path(out_dir).expanduser().resolve()
    odir.mkdir(parents=True, exist_ok=True)
    manifest_p = odir / "wet_mask_manifest.json"
    fg_dir = Path(fg_alpha_dir).expanduser().resolve() if fg_alpha_dir else None

    sorted_idxs = sorted({int(i) for i in frame_indices if _frame_path(fdir, int(i)).is_file()})
    if not sorted_idxs:
        raise ValueError("Ingen gyldige frames til wet-surface specular mask.")

    h = hashlib.sha256()
    h.update(MATTES_SCHEMA_VERSION.encode("utf-8"))
    h.update(
        json.dumps(
            {
                "framesDir": str(fdir),
                "indices": sorted_idxs,
                "groundY": round(float(ground_y_start), 4),
                "fadeBand": round(float(horizon_fade_band), 4),
                "blurPx": round(float(blur_px), 3),
                "hasFg": bool(fg_dir),
            },
            sort_keys=True,
        ).encode("utf-8")
    )
    cache_key = h.hexdigest()[:24]

    if not force and manifest_p.is_file():
        try:
            cached = json.loads(manifest_p.read_text(encoding="utf-8"))
            all_ok = all((odir / f"wet_{i:04d}.png").is_file() for i in sorted_idxs)
            if cached.get("cacheKey") == cache_key and cached.get("ok") and all_ok:
                cached["cacheHit"] = True
                return cached
        except Exception:
            pass

    mean_wet_vals: list[float] = []
    for idx in sorted_idxs:
        bgr = cv2.imread(str(_frame_path(fdir, idx)), cv2.IMREAD_COLOR)
        if bgr is None:
            continue
        H, W = bgr.shape[:2]
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        luma = 0.2126 * rgb[:, :, 0] + 0.7152 * rgb[:, :, 1] + 0.0722 * rgb[:, :, 2]

        # Vertical ground-plane gate (0 above horizon, smooth ramp to 1 on path)
        yy = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
        y_gate = np.clip((yy - float(ground_y_start)) / max(0.01, float(horizon_fade_band)), 0.0, 1.0)

        # Grazing-angle Fresnel boost + road-region statistics
        road_region = luma[int(ground_y_start * H) :, :]
        p20 = float(np.percentile(road_region, 20))
        p65 = float(np.percentile(road_region, 65))
        p97 = max(p65 + 0.05, float(np.percentile(road_region, 97)))

        # Component 1: wet specular sheen & bright puddle reflections (normalized road luma)
        sheen = np.clip((luma - p20) / max(0.05, p97 - p20), 0.0, 1.0)

        # Component 2: high-frequency wet cobblestone sparkle / micro-specular contrast
        local_mean = cv2.GaussianBlur(luma, (0, 0), sigmaX=11.0)
        sparkle = np.clip((luma - local_mean) * 4.5, 0.0, 1.0)

        # Component 3: dark standing water puddles (locally darker than surrounding wet stones, yet smooth)
        lap_var = cv2.GaussianBlur(np.abs(luma - cv2.GaussianBlur(luma, (0, 0), 2.0)), (0, 0), 5.0)
        dark_smooth = np.clip((local_mean - luma) * 3.5, 0.0, 1.0) * np.clip(1.0 - lap_var * 12.0, 0.0, 1.0)

        # Base damp asphalt reflectance floor (0.22) + specular sheen + sparkle + puddle boost
        wet = (0.22 + 0.58 * sheen + 0.30 * sparkle + 0.35 * dark_smooth) * y_gate
        wet = np.clip(wet, 0.0, 1.0)

        # Exclude foreground person if alpha mask exists for this frame
        if fg_dir is not None:
            ap = fg_dir / f"alpha_{idx:04d}.png"
            if ap.is_file():
                a_im = cv2.imread(str(ap), cv2.IMREAD_GRAYSCALE)
                if a_im is not None:
                    if a_im.shape != (H, W):
                        a_im = cv2.resize(a_im, (W, H), interpolation=cv2.INTER_LINEAR)
                    wet *= (1.0 - a_im.astype(np.float32) / 255.0)

        if blur_px > 0.2:
            wet = cv2.GaussianBlur(wet, (0, 0), sigmaX=float(blur_px))

        u8 = np.clip(wet * 255.0 + 0.5, 0, 255).astype(np.uint8)
        cv2.imwrite(str(odir / f"wet_{idx:04d}.png"), u8)
        mean_wet_vals.append(float(wet[int(ground_y_start * H) :, :].mean()))

    manifest = {
        "ok": True,
        "schemaVersion": MATTES_SCHEMA_VERSION,
        "cacheKey": cache_key,
        "cacheHit": False,
        "wetMaskDir": str(odir),
        "frameCount": len(sorted_idxs),
        "groundYStart": float(ground_y_start),
        "meanRoadWetness": round(float(np.mean(mean_wet_vals)), 4) if mean_wet_vals else 0.0,
    }
    atomic_write_json(manifest_p, manifest)
    return manifest


def refine_edge_wipe_mattes(
    frames_dir: str | Path,
    birefnet_dir: str | Path,
    frame_indices: Sequence[int],
    *,
    anchor_fg_frame: int | None = None,
    corner_roi_norm: tuple[float, float, float, float] = (0.0, 0.56, 0.48, 1.0),
    feather_px: float = 3.0,
    min_birefnet_cov: float = 0.03,
) -> dict[str, Any]:
    """Patch motion-blurred corner/shoulder wipe frames where single-frame BiRefNet drops out.

    Operates strictly in-place on the targeted `frame_indices` without invalidating cached BiRefNet
    frames outside the range. Combines:
      1. Apple Vision `person` segmentation (when available) inside the wipe region.
      2. Warm garment color-distribution likelihood calibrated from the last confident BiRefNet
         foreground frame (`anchor_fg_frame`), restricted to the lower-left exit corner ROI and
         enforcing left-border connectivity so background road/trees are never picked up.
    """
    fdir = Path(frames_dir).expanduser().resolve()
    bdir = Path(birefnet_dir).expanduser().resolve()
    alpha_dir = bdir / "alpha"
    fg_dir = bdir / "fg"

    sorted_idxs = sorted({int(i) for i in frame_indices if _frame_path(fdir, int(i)).is_file()})
    if not sorted_idxs:
        return {"ok": True, "refinedFrames": []}

    # Calibrate warm garment LAB color model from last strong BiRefNet foreground frame before the drop
    ref_f = anchor_fg_frame if anchor_fg_frame is not None else max(0, sorted_idxs[0] - 2)
    ref_bgr = cv2.imread(str(_frame_path(fdir, ref_f)), cv2.IMREAD_COLOR)
    ref_a = cv2.imread(str(alpha_dir / f"alpha_{ref_f:04d}.png"), cv2.IMREAD_GRAYSCALE)
    garment_lab_mean = None
    garment_lab_std = None
    if ref_bgr is not None and ref_a is not None:
        H0, W0 = ref_bgr.shape[:2]
        # Sample lower-half of the confident foreground garment (coat/shoulder, avoiding face/glasses)
        sub_mask = (ref_a > 200)
        sub_mask[: int(0.55 * H0), :] = False
        if int(sub_mask.sum()) > 200:
            ref_lab = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
            pts_lab = ref_lab[sub_mask]
            garment_lab_mean = np.median(pts_lab, axis=0)
            garment_lab_std = np.maximum(np.array([14.0, 4.5, 6.0], dtype=np.float32), np.std(pts_lab, axis=0) * 1.25)

    # Track monotonic left-exit x-envelope starting from the first frame's clean BiRefNet mask
    prev_max_x_norm: float | None = None
    first_a_p = alpha_dir / f"alpha_{sorted_idxs[0]:04d}.png"
    if first_a_p.is_file():
        fa = cv2.imread(str(first_a_p), cv2.IMREAD_GRAYSCALE)
        if fa is not None and (fa > 128).any():
            xs = np.nonzero((fa > 128).any(axis=0))[0]
            prev_max_x_norm = float(xs.max()) / float(fa.shape[1])

    # Optionally run Apple Vision person segmentation on just these targeted frames
    vision_bin = ensure_vision_binary()
    vision_masks: dict[int, np.ndarray] = {}
    if vision_bin:
        with tempfile.TemporaryDirectory(prefix="cel_vfx_wipe_vis_") as td:
            in_d = Path(td) / "in"
            out_d = Path(td) / "out"
            in_d.mkdir()
            out_d.mkdir()
            for idx in sorted_idxs:
                bgr = cv2.imread(str(_frame_path(fdir, idx)), cv2.IMREAD_COLOR)
                if bgr is not None:
                    cv2.imwrite(str(in_d / f"f_{idx:04d}.jpg"), bgr, [cv2.IMWRITE_JPEG_QUALITY, 92])
            with heavy_compute_guard("vfx_vision_wipe_refine", studio="celstudio"):
                proc = subprocess.run(
                    [vision_bin, "--batch", str(in_d), str(out_d), "person"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            if proc.returncode == 0:
                for idx in sorted_idxs:
                    mp = out_d / f"f_{idx:04d}.png"
                    if mp.is_file():
                        vm = cv2.imread(str(mp), cv2.IMREAD_GRAYSCALE)
                        if vm is not None:
                            vision_masks[idx] = vm

    rx0, ry0, rx1, ry1 = corner_roi_norm
    refined_info: list[dict[str, Any]] = []
    n_wipe = max(1, len(sorted_idxs))

    for step_k, idx in enumerate(sorted_idxs):
        bgr = cv2.imread(str(_frame_path(fdir, idx)), cv2.IMREAD_COLOR)
        ap = alpha_dir / f"alpha_{idx:04d}.png"
        if bgr is None or not ap.is_file():
            continue
        H, W = bgr.shape[:2]
        cur_a = cv2.imread(str(ap), cv2.IMREAD_GRAYSCALE).astype(np.float32) / 255.0
        cur_cov = float((cur_a > 0.35).mean())

        # Monotonic left-exit x cap: a shoulder exiting left shrinks linearly from initial width -> ~0.07
        base_x1 = min(rx1, prev_max_x_norm + 0.02) if prev_max_x_norm is not None else rx1
        step_x1 = max(0.08, base_x1 * (1.0 - 0.80 * (step_k / float(n_wipe))))
        x0, x1 = int(rx0 * W), int(step_x1 * W)
        y0, y1 = int(ry0 * H), int(ry1 * H)

        cand = np.zeros((H, W), dtype=np.float32)
        if idx in vision_masks:
            vm = vision_masks[idx]
            if vm.shape != (H, W):
                vm = cv2.resize(vm, (W, H), interpolation=cv2.INTER_LINEAR)
            cand = np.maximum(cand, vm.astype(np.float32) / 255.0)

        if garment_lab_mean is not None and garment_lab_std is not None and x1 > x0 + 8:
            lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
            roi_lab = lab[y0:y1, x0:x1]
            # Strict warm-coat vs cool-dark-asphalt gate (coat has higher L and warmer +a/+b chroma than wet tarmac)
            d_l = np.abs(roi_lab[:, :, 0] - garment_lab_mean[0]) / (garment_lab_std[0] * 1.25)
            d_a = np.abs(roi_lab[:, :, 1] - garment_lab_mean[1]) / garment_lab_std[1]
            d_b = np.abs(roi_lab[:, :, 2] - garment_lab_mean[2]) / garment_lab_std[2]
            dist = np.sqrt(0.45 * d_l * d_l + 1.25 * d_a * d_a + 1.25 * d_b * d_b)
            # Adaptive luma/chroma floor calibrated strictly above dark asphalt shadow
            l_floor = max(48.0, float(garment_lab_mean[0]) - 22.0)
            a_floor = max(130.5, float(garment_lab_mean[1]) - 4.0)
            b_floor = max(136.0, float(garment_lab_mean[2]) - 6.0)
            warm_gate = (roi_lab[:, :, 0] > l_floor) & (roi_lab[:, :, 1] > a_floor) & (roi_lab[:, :, 2] > b_floor)
            bin_roi = ((dist < 1.25) & warm_gate).astype(np.uint8)
            k_cl = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
            bin_roi = cv2.morphologyEx(bin_roi, cv2.MORPH_CLOSE, k_cl)
            k_op = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
            bin_roi = cv2.morphologyEx(bin_roi, cv2.MORPH_OPEN, k_op)
            num_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(bin_roi, connectivity=8)
            keep_roi = np.zeros_like(bin_roi, dtype=np.float32)
            for li in range(1, num_lbl):
                lx, ly, lw, lh, area = stats[li]
                if lx <= 12 and area >= 600:
                    keep_roi[lbls == li] = 1.0
            if feather_px > 0.2 and keep_roi.max() > 0:
                keep_roi = cv2.GaussianBlur(keep_roi, (0, 0), sigmaX=float(feather_px))
            cand[y0:y1, x0:x1] = np.maximum(cand[y0:y1, x0:x1], keep_roi)

        # Replace previous fallback cleanly on frames that originally had weak BiRefNet coverage,
        # using a soft 28px feathered horizontal ROI ramp so zero vertical clip seam ever appears!
        roi_gate = np.zeros((H, W), dtype=np.float32)
        roi_gate[y0:y1, x0:x1] = 1.0
        # Soft fade over the rightmost 32 px of the ROI box
        fade_w = min(32, max(4, (x1 - x0) // 4))
        if x1 > x0 + fade_w:
            ramp = np.linspace(1.0, 0.0, fade_w, dtype=np.float32)[None, :]
            roi_gate[y0:y1, x1 - fade_w : x1] = ramp
        roi_gate = cv2.GaussianBlur(roi_gate, (0, 0), sigmaX=8.0)
        merged = np.clip(cand * roi_gate if cur_cov < min_birefnet_cov else np.maximum(cur_a * roi_gate, cand * roi_gate), 0.0, 1.0)
        if cur_cov >= min_birefnet_cov and step_k == 0:
            # Preserve full clean BiRefNet on anchor frame f120
            merged = np.clip(np.maximum(cur_a, cand * roi_gate), 0.0, 1.0)
        new_cov = float((merged > 0.35).mean())

        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        fg_rgb, _ = decontaminate_foreground(rgb, merged)
        a_u8 = np.clip(merged * 255.0 + 0.5, 0, 255).astype(np.uint8)
        Image.fromarray(a_u8, mode="L").save(ap, format="PNG")
        fg_rgba = np.dstack([np.where((a_u8 > 0)[:, :, None], fg_rgb, 0).astype(np.uint8), a_u8])
        Image.fromarray(fg_rgba, mode="RGBA").save(fg_dir / f"fg_{idx:04d}.png", format="PNG")
        refined_info.append({"frame": idx, "oldCov": round(cur_cov, 4), "newCov": round(new_cov, 4), "maxXNorm": round(step_x1, 3)})

    return {"ok": True, "refinedFrames": refined_info}
