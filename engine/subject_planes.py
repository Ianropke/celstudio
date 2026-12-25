"""CelStudio Subject Plane Extraction v2.0: BiRefNet-V2_lite FP16 + Color Decontamination + LaMa ONNX.

Splits any user photo into reusable, content-addressed disk-cached planes:
  - plate_rgb.png      (EXIF-upright, pre-scaled to <= 2160 px longest side)
  - subject_mask.png   (8-bit L high-precision alpha matte)
  - fg_cutout.png      (RGBA color-decontaminated, halo-free cutout)
  - bg_clean.png       (RGB LaMa-inpainted background with subject + optional shadow pad removed)
  - depth_map.png      (optional CoreML Depth Anything V2 8-bit map)

8 GB Apple Silicon RAM discipline:
  - Matting (BiRefNet-V2_lite FP16) and inpainting (LaMa opset 17) NEVER coexist in memory.
  - Each phase executes inside a short-lived, isolated subprocess (`python -m engine.neural_planes`),
    writes outputs to disk cache, logs active Execution Provider + peak RSS, and exits so the OS
    reclaims 100% of ONNX/CoreML RAM before Chrome CDP / Metal / FFmpeg start.
  - Explicit fallback: `quality="fast"` or missing ONNX models falls back transparently to
    Apple Vision (`apple_vision:*`) + multi-scale pyramid inpaint, always recorded in metadata.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from engine.depth_matte import segment_subject_mask
from engine.neural_depth import estimate_depth_map
from engine.neural_planes import (
    BIREFNET_MODEL_NAME,
    LAMA_MODEL_NAME,
    model_fingerprint,
    model_path,
)
from engine.studio_fabric import atomic_write_json, evict_lru_dir_cache, heavy_compute_guard

PLANE_CACHE_VERSION = "subject_planes/2.0"
DEFAULT_PLANE_CACHE_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_SIDE_PX = 2160
DEFAULT_INPAINT_DILATE_PX = 12


def _sha256_file_bytes(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_prescaled_plate(src: Path, max_side_px: int = DEFAULT_MAX_SIDE_PX) -> tuple[Image.Image, tuple[int, int]]:
    """Load EXIF-upright RGB image and downscale so longest side <= max_side_px (removes 24 MP bottleneck)."""
    with Image.open(src) as im:
        plate = ImageOps.exif_transpose(im).convert("RGB")
    orig_size = plate.size
    w, h = orig_size
    limit = int(max(0, max_side_px))
    if limit > 0 and max(w, h) > limit:
        scale = limit / float(max(w, h))
        nw = max(16, int(round(w * scale)))
        nh = max(16, int(round(h * scale)))
        plate = plate.resize((nw, nh), Image.Resampling.LANCZOS)
    return plate, orig_size


def _inpaint_background_pyramid(
    rgb_im: Image.Image,
    mask_l: Image.Image,
    dilate_px: int = DEFAULT_INPAINT_DILATE_PX,
    shadow_pad_px: int = 0,
) -> Image.Image:
    """Fast local multi-scale normalized push-pull pyramid inpainting (offline/fast fallback)."""
    w, h = rgb_im.size
    m = mask_l.convert("L")
    if m.size != (w, h):
        m = m.resize((w, h), Image.Resampling.BILINEAR)

    raw_arr = np.asarray(m, dtype=np.float32) / 255.0
    bin_u8 = np.where(raw_arr >= 0.32, 255, 0).astype(np.uint8)
    m_bin = Image.fromarray(bin_u8, mode="L")
    k_size = max(3, int(dilate_px) * 2 + 1)
    if k_size % 2 == 0:
        k_size += 1
    m_dil = m_bin.filter(ImageFilter.MaxFilter(size=min(25, k_size)))
    hole_hard = np.asarray(m_dil, dtype=np.float32) / 255.0
    if shadow_pad_px > 0 and (hole_hard > 0.5).any():
        hole_b = hole_hard > 0.5
        rows = np.nonzero(hole_b.any(axis=1))[0]
        top, bot = int(rows.min()), int(rows.max())
        band0 = bot - int(0.18 * (bot - top + 1))
        src_b = hole_b.copy()
        src_b[:band0] = False
        ext = src_b.copy()
        for k in range(1, int(shadow_pad_px) + 1):
            ext[k:] |= src_b[:-k]
        hole_hard = np.where(hole_b | ext, 1.0, 0.0).astype(np.float32)
        m_dil = Image.fromarray((hole_hard * 255).astype(np.uint8), mode="L")

    if float((hole_hard > 0.5).mean()) < 0.002 or float((hole_hard > 0.5).mean()) > 0.96:
        return rgb_im.copy()

    rgb_arr = np.asarray(rgb_im.convert("RGB"), dtype=np.float32)
    valid = np.where(hole_hard > 0.5, 0.0, 1.0).astype(np.float32)
    m_soft = m_dil.filter(ImageFilter.GaussianBlur(radius=max(2.0, float(dilate_px) * 0.45)))
    m_arr = np.asarray(m_soft, dtype=np.float32) / 255.0
    levels_rgb: list[np.ndarray] = [rgb_arr * valid[:, :, None]]
    levels_w: list[np.ndarray] = [valid]

    cur_rgb = levels_rgb[0]
    cur_w = levels_w[0]
    for _ in range(6):
        ch, cw = cur_w.shape
        if min(ch, cw) <= 12:
            break
        nw, nh = max(4, cw // 2), max(4, ch // 2)
        w_im = Image.fromarray(np.clip(cur_w * 255.0, 0, 255).astype(np.uint8), mode="L").resize((nw, nh), Image.Resampling.BILINEAR)
        nxt_w = np.asarray(w_im, dtype=np.float32) / 255.0
        nxt_rgb = np.zeros((nh, nw, 3), dtype=np.float32)
        for c in range(3):
            ch_im = Image.fromarray(np.clip(cur_rgb[:, :, c], 0, 255).astype(np.uint8), mode="L").resize((nw, nh), Image.Resampling.BILINEAR)
            nxt_rgb[:, :, c] = np.asarray(ch_im, dtype=np.float32)
        levels_rgb.append(nxt_rgb)
        levels_w.append(nxt_w)
        cur_rgb, cur_w = nxt_rgb, nxt_w

    coarsest_w = levels_w[-1]
    coarsest_rgb = levels_rgb[-1]
    valid_top = coarsest_w > 0.05
    if np.any(valid_top):
        mean_col = coarsest_rgb[valid_top].sum(axis=0) / np.maximum(1e-4, coarsest_w[valid_top].sum())
    else:
        mean_col = rgb_arr.mean(axis=(0, 1))
    filled = np.where(
        (coarsest_w > 0.05)[:, :, None],
        coarsest_rgb / np.maximum(0.05, coarsest_w)[:, :, None],
        mean_col[None, None, :],
    ).astype(np.float32)

    for lvl in range(len(levels_w) - 2, -1, -1):
        lw = levels_w[lvl]
        lrgb = levels_rgb[lvl]
        th, tw = lw.shape
        up = np.zeros((th, tw, 3), dtype=np.float32)
        for c in range(3):
            c_im = Image.fromarray(np.clip(filled[:, :, c], 0, 255).astype(np.uint8), mode="L").resize((tw, th), Image.Resampling.BILINEAR)
            up[:, :, c] = np.asarray(c_im, dtype=np.float32)
        blend = np.clip(lw / 0.55, 0.0, 1.0)[:, :, None]
        known = lrgb / np.maximum(0.05, lw)[:, :, None]
        filled = np.where(lw[:, :, None] > 0.02, known * blend + up * (1.0 - blend), up)

    filled_im = Image.fromarray(np.clip(filled, 0, 255).astype(np.uint8), mode="RGB").filter(
        ImageFilter.GaussianBlur(radius=2.0)
    )
    filled_arr = np.asarray(filled_im, dtype=np.float32)
    alpha_hole = np.clip(m_arr * 1.15, 0.0, 1.0)[:, :, None]
    out_arr = rgb_arr * (1.0 - alpha_hole) + filled_arr * alpha_hole
    return Image.fromarray(np.clip(out_arr, 0, 255).astype(np.uint8), mode="RGB")


def _run_neural_phase_subprocess(phase: str, jobs: list[dict[str, Any]], timeout_sec: int = 300) -> dict[str, Any]:
    """Execute one isolated ONNX phase (matting OR inpaint) in a short-lived subprocess."""
    repo_root = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}:{prev_pp}" if prev_pp else repo_root
    with tempfile.TemporaryDirectory(prefix=f"cel_neural_{phase}_") as td:
        jobs_p = Path(td) / "jobs.json"
        out_p = Path(td) / "out.json"
        jobs_p.write_text(json.dumps(jobs), encoding="utf-8")
        cmd = [sys.executable, "-m", "engine.neural_planes", phase, "--jobs", str(jobs_p), "--out", str(out_p)]
        with heavy_compute_guard(f"neural_planes:{phase}"):
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_sec)
        if proc.returncode != 0 or not out_p.is_file():
            err = (proc.stderr or proc.stdout or "")[-600:]
            raise RuntimeError(f"neural_planes {phase} subprocess failed (rc={proc.returncode}): {err}")
        payload = json.loads(out_p.read_text(encoding="utf-8"))
        if proc.stderr.strip():
            payload["stderrLog"] = proc.stderr.strip()
        return payload


def _fallback_vision_cutout(plate: Image.Image, plate_path: Path, mask_path: Path, fg_path: Path, eff_mode: str) -> tuple[Image.Image, str]:
    w, h = plate.size
    mask_im, seg_backend = segment_subject_mask(str(plate_path), out_mask_path=str(mask_path), mode=eff_mode)
    if eff_mode == "person":
        cov = float((np.asarray(mask_im) > 96).mean())
        if cov < 0.015:
            fg_m, fg_backend = segment_subject_mask(str(plate_path), out_mask_path=str(mask_path), mode="foreground")
            if float((np.asarray(fg_m) > 96).mean()) > cov:
                mask_im, seg_backend = fg_m, fg_backend
    raw_m = np.asarray(mask_im.convert("L"), dtype=np.float32) / 255.0
    m_crisp = np.clip((raw_m - 0.22) / 0.40, 0.0, 1.0)
    mask_crisp_im = Image.fromarray((m_crisp * 255.0).astype(np.uint8), mode="L")
    feather_r = max(0.8, min(2.0, min(w, h) * 0.0015))
    mask_soft = mask_crisp_im.filter(ImageFilter.GaussianBlur(radius=feather_r))
    m_arr = np.asarray(mask_soft, dtype=np.float32) / 255.0
    rgb_arr = np.asarray(plate, dtype=np.float32)
    fg_rgb = np.where((m_arr > 0.02)[:, :, None], rgb_arr, 0.0)
    fg_alpha = np.clip(m_arr * 255.0, 0.0, 255.0)
    fg_im = Image.fromarray(np.dstack([fg_rgb.astype(np.uint8), fg_alpha.astype(np.uint8)]), mode="RGBA")
    fg_im.save(fg_path, format="PNG")
    return mask_im, seg_backend


def _resolve_cache_root(src: Path, root: str | Path | None, cache_dir: str | Path | None) -> Path:
    if cache_dir is not None:
        return Path(cache_dir).expanduser().resolve()
    if root is not None:
        return Path(root).expanduser().resolve() / ".plane_cache"
    return src.parent / ".plane_cache"


def _compute_cache_key(
    src_sha: str,
    eff_mode: str,
    quality: str,
    enable_depth: bool,
    max_side_px: int,
    inpaint_dilate_px: int,
    inpaint_shadow_pad_px: int,
    mat_fp: str | None,
    inp_fp: str | None,
) -> str:
    key_raw = (
        f"{PLANE_CACHE_VERSION}|{src_sha}|{eff_mode}|{quality}|{int(bool(enable_depth))}|"
        f"{int(max_side_px)}|{int(inpaint_dilate_px)}|{int(inpaint_shadow_pad_px)}|"
        f"{mat_fp or 'vision'}|{inp_fp or 'pyramid'}"
    )
    return hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]


def extract_subject_planes_batch(
    image_paths: list[str | Path],
    *,
    root: str | Path | None = None,
    cache_dir: str | Path | None = None,
    mode: str = "person",
    quality: str = "high",
    enable_depth: bool = False,
    max_side_px: int = DEFAULT_MAX_SIDE_PX,
    inpaint_dilate_px: int = DEFAULT_INPAINT_DILATE_PX,
    inpaint_shadow_pad_px: int = 0,
    max_cache_bytes: int = DEFAULT_PLANE_CACHE_MAX_BYTES,
) -> dict[str, Any]:
    """Extract subject planes for a batch of photos in two isolated neural phases (BiRefNet -> LaMa).

    Returns {"results": {abs_src_path: meta, ...}, "telemetry": {"matting": ..., "inpaint": ...}}.
    """
    eff_mode = str(mode or "person").strip().lower()
    if eff_mode not in ("person", "foreground"):
        eff_mode = "person"
    eff_quality = str(quality or "high").strip().lower()
    if eff_quality not in ("high", "fast"):
        eff_quality = "high"

    use_neural_mat = eff_quality == "high" and model_path("matting").is_file()
    use_neural_inp = eff_quality == "high" and model_path("inpaint").is_file()
    mat_fp = model_fingerprint("matting") if use_neural_mat else None
    inp_fp = model_fingerprint("inpaint") if use_neural_inp else None

    unique_srcs: list[Path] = []
    seen: set[str] = set()
    for p in image_paths:
        sp = Path(p).expanduser().resolve()
        if not sp.is_file():
            raise FileNotFoundError(f"Input image not found: {sp}")
        if str(sp) not in seen:
            seen.add(str(sp))
            unique_srcs.append(sp)

    results: dict[str, dict[str, Any]] = {}
    pending: list[dict[str, Any]] = []
    cache_roots: set[Path] = set()

    for src in unique_srcs:
        c_root = _resolve_cache_root(src, root, cache_dir)
        cache_roots.add(c_root)
        src_sha = _sha256_file_bytes(src)
        cache_key = _compute_cache_key(
            src_sha, eff_mode, eff_quality, enable_depth, max_side_px,
            inpaint_dilate_px, inpaint_shadow_pad_px, mat_fp, inp_fp,
        )
        entry_dir = c_root / cache_key
        meta_path = entry_dir / "meta.json"
        plate_path = entry_dir / "plate_rgb.png"
        mask_path = entry_dir / "subject_mask.png"
        fg_path = entry_dir / "fg_cutout.png"
        bg_path = entry_dir / "bg_clean.png"
        depth_path = entry_dir / "depth_map.png"

        if (
            meta_path.is_file()
            and plate_path.is_file()
            and mask_path.is_file()
            and fg_path.is_file()
            and bg_path.is_file()
            and (not enable_depth or depth_path.is_file())
        ):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if meta.get("cacheKey") == cache_key:
                    os.utime(entry_dir, None)
                    meta["cacheHit"] = True
                    results[str(src)] = meta
                    continue
            except Exception:
                pass

        entry_dir.mkdir(parents=True, exist_ok=True)
        plate, orig_size = _load_prescaled_plate(src, max_side_px=max_side_px)
        plate.save(plate_path, format="PNG")
        pending.append({
            "src": src,
            "src_sha": src_sha,
            "cache_key": cache_key,
            "entry_dir": entry_dir,
            "meta_path": meta_path,
            "plate_path": plate_path,
            "mask_path": mask_path,
            "fg_path": fg_path,
            "bg_path": bg_path,
            "depth_path": depth_path,
            "width": plate.size[0],
            "height": plate.size[1],
            "orig_size": list(orig_size),
        })

    telemetry: dict[str, Any] = {"matting": None, "inpaint": None}
    if not pending:
        return {"results": results, "telemetry": telemetry}

    # --- Phase 1: Neural Matting (BiRefNet-V2_lite FP16 + Color Decontamination) in isolated subprocess ---
    mat_by_id: dict[str, dict[str, Any]] = {}
    mat_session: dict[str, Any] = {}
    if use_neural_mat:
        mat_jobs = [
            {
                "id": item["cache_key"],
                "plate": str(item["plate_path"]),
                "mask_out": str(item["mask_path"]),
                "fg_out": str(item["fg_path"]),
            }
            for item in pending
        ]
        try:
            mpayload = _run_neural_phase_subprocess("matting", mat_jobs)
            telemetry["matting"] = {
                "session": mpayload.get("session"),
                "wallSec": mpayload.get("wallSec"),
                "peakRssMb": mpayload.get("peakRssMb"),
                "pid": mpayload.get("pid"),
            }
            mat_session = mpayload.get("session") or {}
            mat_by_id = {r["id"]: r for r in (mpayload.get("results") or [])}
        except Exception as exc:
            telemetry["matting"] = {"error": str(exc), "fallback": "apple_vision"}

    for item in pending:
        mr = mat_by_id.get(item["cache_key"])
        if mr and mr.get("ok") and item["mask_path"].is_file() and item["fg_path"].is_file():
            cov_b = float(mr.get("fgCoverage") or 0.0)
            if cov_b >= 0.012:
                ep = mat_session.get("activeEp", "unknown")
                item["seg_backend"] = f"birefnet_v2_lite_fp16:{ep}"
                item["mat_timing"] = {
                    "preprocessSec": mr.get("preprocessSec"),
                    "inferenceSec": mr.get("inferenceSec"),
                    "postprocessSec": mr.get("postprocessSec"),
                    "activeEp": ep,
                    "decontam": mr.get("decontam"),
                }
                continue
            # Near-empty neural mask (e.g. flat graphic/synthetic plate) -> fallback to foreground Vision/saliency
            plate = Image.open(item["plate_path"]).convert("RGB")
            _, seg_backend = _fallback_vision_cutout(
                plate, item["plate_path"], item["mask_path"], item["fg_path"], eff_mode
            )
            item["seg_backend"] = seg_backend
            item["mat_timing"] = {"fallbackReason": f"birefnet_empty_mask (cov={cov_b:.4f}) -> {seg_backend}"}
            continue
        plate = Image.open(item["plate_path"]).convert("RGB")
        _, seg_backend = _fallback_vision_cutout(
            plate, item["plate_path"], item["mask_path"], item["fg_path"], eff_mode
        )
        item["seg_backend"] = seg_backend
        item["mat_timing"] = {
            "fallbackReason": (mr or {}).get("error") or (telemetry.get("matting") or {}).get("error") or f"quality={eff_quality}"
        }

    # --- Phase 2: Neural BG-Inpainting (LaMa opset 17) in a fresh isolated subprocess ---
    inp_by_id: dict[str, dict[str, Any]] = {}
    inp_session: dict[str, Any] = {}
    if use_neural_inp:
        inp_jobs = [
            {
                "id": item["cache_key"],
                "plate": str(item["plate_path"]),
                "mask": str(item["mask_path"]),
                "bg_out": str(item["bg_path"]),
                "dilate_px": int(inpaint_dilate_px),
                "shadow_pad_px": int(inpaint_shadow_pad_px),
            }
            for item in pending
        ]
        try:
            ipayload = _run_neural_phase_subprocess("inpaint", inp_jobs)
            telemetry["inpaint"] = {
                "session": ipayload.get("session"),
                "wallSec": ipayload.get("wallSec"),
                "peakRssMb": ipayload.get("peakRssMb"),
                "pid": ipayload.get("pid"),
            }
            inp_session = ipayload.get("session") or {}
            inp_by_id = {r["id"]: r for r in (ipayload.get("results") or [])}
        except Exception as exc:
            telemetry["inpaint"] = {"error": str(exc), "fallback": "pyramid"}

    for item in pending:
        ir = inp_by_id.get(item["cache_key"])
        if ir and ir.get("ok") and item["bg_path"].is_file():
            ep = inp_session.get("activeEp", "unknown")
            item["inpaint_backend"] = f"lama_fp32:{ep}"
            item["inp_timing"] = {
                "preprocessSec": ir.get("preprocessSec"),
                "inferenceSec": ir.get("inferenceSec"),
                "postprocessSec": ir.get("postprocessSec"),
                "activeEp": ep,
                "holeCoverage": ir.get("holeCoverage"),
            }
        else:
            plate = Image.open(item["plate_path"]).convert("RGB")
            mask_im = Image.open(item["mask_path"]).convert("L")
            bg_clean = _inpaint_background_pyramid(
                plate, mask_im, dilate_px=inpaint_dilate_px, shadow_pad_px=inpaint_shadow_pad_px
            )
            bg_clean.save(item["bg_path"], format="PNG")
            item["inpaint_backend"] = "pyramid"
            item["inp_timing"] = {
                "fallbackReason": (ir or {}).get("error") or (telemetry.get("inpaint") or {}).get("error") or f"quality={eff_quality}"
            }

        # Optional neural depth map
        depth_backend: str | None = None
        if enable_depth:
            dres = estimate_depth_map(
                str(item["plate_path"]), str(item["depth_path"]), root=str(root) if root else None
            )
            depth_backend = str(dres.get("backend") or "unknown")

        m_arr = np.asarray(Image.open(item["mask_path"]).convert("L"), dtype=np.float32) / 255.0
        nz = np.nonzero(m_arr > 0.35)
        fg_cov = round(float((m_arr > 0.35).mean()), 4)
        w, h = item["width"], item["height"]
        if len(nz[0]) > 0:
            bbox = [int(nz[1].min()), int(nz[0].min()), int(nz[1].max()) + 1, int(nz[0].max()) + 1]
        else:
            bbox = [0, 0, w, h]

        meta = {
            "ok": True,
            "cacheVersion": PLANE_CACHE_VERSION,
            "cacheKey": item["cache_key"],
            "cacheHit": False,
            "sourcePath": str(item["src"]),
            "sourceSha256": item["src_sha"],
            "origSize": item["orig_size"],
            "width": w,
            "height": h,
            "maxSidePx": int(max_side_px),
            "mode": eff_mode,
            "quality": eff_quality,
            "inpaintDilatePx": int(inpaint_dilate_px),
            "inpaintShadowPadPx": int(inpaint_shadow_pad_px),
            "segmentBackend": item["seg_backend"],
            "inpaintBackend": item["inpaint_backend"],
            "mattingModel": BIREFNET_MODEL_NAME if "birefnet" in item["seg_backend"] else None,
            "inpaintModel": LAMA_MODEL_NAME if "lama" in item["inpaint_backend"] else None,
            "mattingTelemetry": item["mat_timing"],
            "inpaintTelemetry": item["inp_timing"],
            "depthBackend": depth_backend,
            "fgCoverage": fg_cov,
            "subjectBbox": bbox,
            "platePath": str(item["plate_path"]),
            "maskPath": str(item["mask_path"]),
            "fgCutoutPath": str(item["fg_path"]),
            "bgCleanPath": str(item["bg_path"]),
            "depthMapPath": str(item["depth_path"]) if enable_depth and item["depth_path"].is_file() else None,
        }
        atomic_write_json(item["meta_path"], meta)
        results[str(item["src"])] = meta

    if max_cache_bytes > 0:
        for cr in cache_roots:
            evict_lru_dir_cache(cr, max_cache_bytes)

    return {"results": results, "telemetry": telemetry}


def extract_subject_planes(
    image_path: str | Path,
    *,
    root: str | Path | None = None,
    cache_dir: str | Path | None = None,
    mode: str = "person",
    quality: str = "high",
    enable_depth: bool = True,
    max_side_px: int = DEFAULT_MAX_SIDE_PX,
    inpaint_dilate_px: int = DEFAULT_INPAINT_DILATE_PX,
    inpaint_shadow_pad_px: int = 0,
    max_cache_bytes: int = DEFAULT_PLANE_CACHE_MAX_BYTES,
) -> dict[str, Any]:
    """Extract and disk-cache (plate_rgb, subject_mask, fg_cutout, bg_clean, depth_map) for an image."""
    src = Path(image_path).expanduser().resolve()
    batch = extract_subject_planes_batch(
        [src],
        root=root,
        cache_dir=cache_dir,
        mode=mode,
        quality=quality,
        enable_depth=enable_depth,
        max_side_px=max_side_px,
        inpaint_dilate_px=inpaint_dilate_px,
        inpaint_shadow_pad_px=inpaint_shadow_pad_px,
        max_cache_bytes=max_cache_bytes,
    )
    meta = dict(batch["results"][str(src)])
    meta["batchTelemetry"] = batch["telemetry"]
    return meta
