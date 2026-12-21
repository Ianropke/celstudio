"""CelStudio Subject Plane Extraction: Apple Vision cutout + local multi-scale BG inpaint + Depth V2 cache.

Splits any user photo into reusable, disk-cached planes:
  - plate_rgb.png      (EXIF-upright source)
  - subject_mask.png   (8-bit L foreground/person matte)
  - fg_cutout.png      (RGBA cleanly feathered, halo-free cutout)
  - bg_clean.png       (RGB locally inpainted background with subject removed)
  - depth_map.png      (optional CoreML Depth Anything V2 8-bit map)
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from engine.depth_matte import segment_subject_mask
from engine.neural_depth import estimate_depth_map
from engine.studio_fabric import atomic_write_json, evict_lru_dir_cache

PLANE_CACHE_VERSION = "subject_planes/1.0"
DEFAULT_PLANE_CACHE_MAX_BYTES = 512 * 1024 * 1024


def _sha256_file_bytes(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _inpaint_background_pyramid(
    rgb_im: Image.Image,
    mask_l: Image.Image,
    dilate_px: int = 8,
) -> Image.Image:
    """Fast local multi-scale normalized push-pull pyramid inpainting (pure NumPy + Pillow).

    Removes the foreground silhouette cleanly from the background plate so parallax,
    scale-pops, and material morphs never show double-edge ghosting behind cutouts.
    """
    w, h = rgb_im.size
    m = mask_l.convert("L")
    if m.size != (w, h):
        m = m.resize((w, h), Image.Resampling.BILINEAR)

    # Binarize subject mask first so zero subject RGB ever leaks into the push-pull hole pyramid
    raw_arr = np.asarray(m, dtype=np.float32) / 255.0
    bin_u8 = np.where(raw_arr >= 0.32, 255, 0).astype(np.uint8)
    m_bin = Image.fromarray(bin_u8, mode="L")
    k_size = max(3, int(dilate_px) * 2 + 1)
    if k_size % 2 == 0:
        k_size += 1
    m_dil = m_bin.filter(ImageFilter.MaxFilter(size=min(25, k_size)))
    hole_hard = np.asarray(m_dil, dtype=np.float32) / 255.0
    if float((hole_hard > 0.5).mean()) < 0.002 or float((hole_hard > 0.5).mean()) > 0.96:
        return rgb_im.copy()

    rgb_arr = np.asarray(rgb_im.convert("RGB"), dtype=np.float32)
    # Strictly 0.0 inside dilated hole, 1.0 outside => zero foreground bleed
    valid = np.where(hole_hard > 0.5, 0.0, 1.0).astype(np.float32)
    m_soft = m_dil.filter(ImageFilter.GaussianBlur(radius=max(2.0, float(dilate_px) * 0.45)))
    m_arr = np.asarray(m_soft, dtype=np.float32) / 255.0
    # Build 6-level Gaussian push pyramid of (weighted_rgb, weight)
    levels_rgb: list[np.ndarray] = [rgb_arr * valid[:, :, None]]
    levels_w: list[np.ndarray] = [valid]

    cur_rgb = levels_rgb[0]
    cur_w = levels_w[0]
    for _ in range(6):
        ch, cw = cur_w.shape
        if min(ch, cw) <= 12:
            break
        nw, nh = max(4, cw // 2), max(4, ch // 2)
        # Downsample each channel via Pillow BILINEAR for smooth anti-aliased averaging
        w_im = Image.fromarray(np.clip(cur_w * 255.0, 0, 255).astype(np.uint8), mode="L").resize((nw, nh), Image.Resampling.BILINEAR)
        nxt_w = np.asarray(w_im, dtype=np.float32) / 255.0
        nxt_rgb = np.zeros((nh, nw, 3), dtype=np.float32)
        for c in range(3):
            ch_im = Image.fromarray(np.clip(cur_rgb[:, :, c], 0, 255).astype(np.uint8), mode="L").resize((nw, nh), Image.Resampling.BILINEAR)
            nxt_rgb[:, :, c] = np.asarray(ch_im, dtype=np.float32)
        levels_rgb.append(nxt_rgb)
        levels_w.append(nxt_w)
        cur_rgb, cur_w = nxt_rgb, nxt_w

    # Base fill at coarsest level
    coarsest_w = levels_w[-1]
    coarsest_rgb = levels_rgb[-1]
    valid_top = coarsest_w > 0.05
    if np.any(valid_top):
        mean_col = (coarsest_rgb[valid_top].sum(axis=0) / np.maximum(1e-4, coarsest_w[valid_top].sum()))
    else:
        mean_col = rgb_arr.mean(axis=(0, 1))
    filled = np.where(
        (coarsest_w > 0.05)[:, :, None],
        coarsest_rgb / np.maximum(0.05, coarsest_w)[:, :, None],
        mean_col[None, None, :],
    ).astype(np.float32)

    # Pull pyramid back up to full resolution
    for lvl in range(len(levels_w) - 2, -1, -1):
        lw = levels_w[lvl]
        lrgb = levels_rgb[lvl]
        th, tw = lw.shape
        up = np.zeros((th, tw, 3), dtype=np.float32)
        for c in range(3):
            c_im = Image.fromarray(np.clip(filled[:, :, c], 0, 255).astype(np.uint8), mode="L").resize((tw, th), Image.Resampling.BILINEAR)
            up[:, :, c] = np.asarray(c_im, dtype=np.float32)
        # Normalize known pixels and blend smoothly with upsampled fill
        blend = np.clip(lw / 0.55, 0.0, 1.0)[:, :, None]
        known = lrgb / np.maximum(0.05, lw)[:, :, None]
        filled = np.where(lw[:, :, None] > 0.02, known * blend + up * (1.0 - blend), up)

    # Slight smooth inside the filled hole + crisp stitch outside
    filled_im = Image.fromarray(np.clip(filled, 0, 255).astype(np.uint8), mode="RGB").filter(
        ImageFilter.GaussianBlur(radius=2.0)
    )
    filled_arr = np.asarray(filled_im, dtype=np.float32)
    alpha_hole = np.clip(m_arr * 1.15, 0.0, 1.0)[:, :, None]
    out_arr = rgb_arr * (1.0 - alpha_hole) + filled_arr * alpha_hole
    return Image.fromarray(np.clip(out_arr, 0, 255).astype(np.uint8), mode="RGB")


def extract_subject_planes(
    image_path: str | Path,
    *,
    root: str | Path | None = None,
    cache_dir: str | Path | None = None,
    mode: str = "person",
    enable_depth: bool = True,
    inpaint_dilate_px: int = 8,
    max_cache_bytes: int = DEFAULT_PLANE_CACHE_MAX_BYTES,
) -> dict[str, Any]:
    """Extract and disk-cache (plate_rgb, subject_mask, fg_cutout, bg_clean, depth_map) for an image."""
    src = Path(image_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Input image not found: {src}")

    eff_mode = str(mode or "person").strip().lower()
    if eff_mode not in ("person", "foreground"):
        eff_mode = "person"

    src_sha = _sha256_file_bytes(src)
    key_raw = f"{PLANE_CACHE_VERSION}|{src_sha}|{eff_mode}|{int(bool(enable_depth))}|{int(inpaint_dilate_px)}"
    cache_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]

    if cache_dir is not None:
        c_root = Path(cache_dir).expanduser().resolve()
    elif root is not None:
        c_root = Path(root).expanduser().resolve() / ".plane_cache"
    else:
        c_root = src.parent / ".plane_cache"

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
                return meta
        except Exception:
            pass

    entry_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        plate = ImageOps.exif_transpose(im).convert("RGB")
    w, h = plate.size
    plate.save(plate_path, format="PNG")

    # 1. Subject mask via Apple Vision (with deterministic fallback)
    mask_im, seg_backend = segment_subject_mask(str(plate_path), out_mask_path=str(mask_path), mode=eff_mode)
    if eff_mode == "person":
        # If person mask is near-empty on a non-person photo, retry general foreground instance mask
        cov = float((np.asarray(mask_im) > 96).mean())
        if cov < 0.015:
            fg_m, fg_backend = segment_subject_mask(str(plate_path), out_mask_path=str(mask_path), mode="foreground")
            if float((np.asarray(fg_m) > 96).mean()) > cov:
                mask_im, seg_backend = fg_m, fg_backend

    # Contrast-stretch soft saliency/vision masks so subject interior is 100% solid (zero bleed-through
    # for behind-subject typography or breakout) while keeping a clean anti-aliased edge.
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

    # 2. Clean locally inpainted background
    bg_clean = _inpaint_background_pyramid(plate, mask_im, dilate_px=inpaint_dilate_px)
    bg_clean.save(bg_path, format="PNG")

    # 3. Optional neural depth map
    depth_backend: str | None = None
    if enable_depth:
        dres = estimate_depth_map(str(plate_path), str(depth_path), root=str(root) if root else None)
        depth_backend = str(dres.get("backend") or "unknown")

    # Compute subject bounding box & coverage
    nz = np.nonzero(m_arr > 0.35)
    fg_cov = round(float((m_arr > 0.35).mean()), 4)
    if len(nz[0]) > 0:
        bbox = [int(nz[1].min()), int(nz[0].min()), int(nz[1].max()) + 1, int(nz[0].max()) + 1]
    else:
        bbox = [0, 0, w, h]

    meta = {
        "ok": True,
        "cacheKey": cache_key,
        "cacheHit": False,
        "sourcePath": str(src),
        "sourceSha256": src_sha,
        "width": w,
        "height": h,
        "mode": eff_mode,
        "segmentBackend": seg_backend,
        "depthBackend": depth_backend,
        "fgCoverage": fg_cov,
        "subjectBbox": bbox,
        "platePath": str(plate_path),
        "maskPath": str(mask_path),
        "fgCutoutPath": str(fg_path),
        "bgCleanPath": str(bg_path),
        "depthMapPath": str(depth_path) if enable_depth and depth_path.is_file() else None,
    }
    atomic_write_json(meta_path, meta)
    if max_cache_bytes > 0:
        evict_lru_dir_cache(c_root, max_cache_bytes)
    return meta
