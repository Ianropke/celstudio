"""CelStudio v11.3 Photorealistic Linear Multi-Pass VFX Compositor (G5).

Reads Blender 5.3 32-bit float linear EXR passes directly into NumPy float32 via FFmpeg raw
`gbrapf32le` / `gbrpf32le` pipes (zero 16-bit PNG quantization, preserving unclipped linear HDR
steel highlights > 1.0 for physically plausible streetlamp halation/bloom and zero double tone-mapping).

Compositing stack order (all optical math in linear float32):
  1. Rec.709 background plate (decoded to linear float32 via exact sRGB EOTF)
  2. ground_shadow (Multiply) + ground_reflection (Add/Screen, modulated by wet-surface specular mask
     and grazing-angle attenuation)
  3. 3d_beauty with:
       - Lifted black point matched to darkest background trees/shadows (zero pure #000000)
       - Atmospheric night-mist blending via mist_pass + vertical haze gradient sampled from plate sky
       - Soft optical defocus exclusively in Segment A (foreground focus)
  4. BiRefNet-V2 decontaminated foreground overlay (person in Segment A + shoulder wipe in Segment B)
     with 0.5-1.0 px edge feathering and optional directional motion-blur match
  5. Global optical finish: warm streetlamp halation/bloom on linear highlights > 1.0 + matched
     high-ISO iPhone film grain (deterministic per-frame seed) -> Rec.709 sRGB OETF encode.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np


# ---------------- Linear / sRGB & Direct FFmpeg EXR Float32 Pipe ----------------

def srgb_to_linear(img_srgb: np.ndarray) -> np.ndarray:
    """Exact IEC 61966-2-1 sRGB [0, 1] -> linear float32."""
    x = np.clip(img_srgb.astype(np.float32), 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4)).astype(np.float32)


def linear_to_srgb(img_lin: np.ndarray) -> np.ndarray:
    """Exact IEC 61966-2-1 linear float32 -> sRGB [0, 1] with soft shoulder for HDR highlights."""
    x = np.maximum(img_lin.astype(np.float32), 0.0)
    # Soft highlight roll-off above 0.92 so linear HDR steel glints (>1.0) compress cleanly without harsh clipping
    over = np.maximum(0.0, x - 0.92)
    soft = np.where(x > 0.92, 0.92 + over / (1.0 + over * 1.8), x)
    soft = np.clip(soft, 0.0, 1.0)
    return np.where(soft <= 0.0031308, soft * 12.92, 1.055 * np.power(soft, 1.0 / 2.4) - 0.055).astype(np.float32)


def read_exr_float32_ffmpeg(exr_path: str | Path, *, expect_alpha: bool = True) -> np.ndarray:
    """Read a single-layer 16/32-bit OpenEXR directly into linear float32 NumPy via FFmpeg gbrapf32le/gbrpf32le pipe."""
    p = Path(exr_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"EXR-fil ikke fundet: {p}")

    probe = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,pix_fmt", "-of", "csv=p=0", str(p),
        ],
        text=True,
        timeout=15,
    ).strip()
    parts = [s.strip() for s in probe.split(",")]
    W, H = int(parts[0]), int(parts[1])
    src_pf = parts[2] if len(parts) > 2 else ""

    use_alpha = bool(expect_alpha) and ("a" in src_pf or True)
    pix_fmt = "gbrapf32le" if use_alpha else "gbrpf32le"
    ch = 4 if use_alpha else 3

    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(p), "-f", "rawvideo", "-pix_fmt", pix_fmt, "-"],
        capture_output=True,
        check=True,
        timeout=30,
    )
    arr = np.frombuffer(proc.stdout, dtype="<f4").reshape(ch, H, W).transpose(1, 2, 0)
    # FFmpeg planar GBR(A) -> RGB(A)
    if ch == 4:
        return np.ascontiguousarray(arr[:, :, [2, 0, 1, 3]])
    return np.ascontiguousarray(arr[:, :, [2, 0, 1]])


def sample_plate_optics(plate_rgb_u8: np.ndarray) -> dict[str, Any]:
    """Measure background black-point floor, night-sky mist color, and high-ISO grain sigma from the plate."""
    H, W = plate_rgb_u8.shape[:2]
    lin = srgb_to_linear(plate_rgb_u8.astype(np.float32) / 255.0)

    # Dark tree/shadow black floor: 3rd percentile in mid-band [0.40..0.72] (trees & dark margins)
    mid_band = lin[int(0.40 * H) : int(0.72 * H), :, :]
    black_floor_lin = np.percentile(mid_band.reshape(-1, 3), 3.0, axis=0).astype(np.float32)
    black_floor_lin = np.clip(black_floor_lin, 0.0015, 0.035)

    # Night haze / mist color: median of upper sky band [0.05..0.38]
    sky_band = lin[int(0.05 * H) : int(0.38 * H), :, :]
    mist_color_lin = np.median(sky_band.reshape(-1, 3), axis=0).astype(np.float32)

    # High-ISO noise sigma estimated via MAD of Laplacian on smooth upper sky patch
    sky_srgb = plate_rgb_u8[int(0.06 * H) : int(0.30 * H), int(0.20 * W) : int(0.80 * W), :].astype(np.float32) / 255.0
    luma_sky = 0.2126 * sky_srgb[:, :, 0] + 0.7152 * sky_srgb[:, :, 1] + 0.0722 * sky_srgb[:, :, 2]
    lap = cv2.Laplacian(luma_sky, cv2.CV_32F)
    mad_sigma = float(np.median(np.abs(lap - np.median(lap))) / 0.6745 / math.sqrt(20.0))
    grain_sigma = float(np.clip(mad_sigma * 1.15, 0.008, 0.032))

    return {
        "blackFloorLinear": [round(float(v), 6) for v in black_floor_lin],
        "mistColorLinear": [round(float(v), 6) for v in mist_color_lin],
        "grainSigmaSrgb": round(grain_sigma, 5),
    }


def _apply_halation_bloom(linear_rgb: np.ndarray, threshold: float = 0.85, strength: float = 0.26) -> np.ndarray:
    """Physically inspired warm streetlamp halation/bloom operating on unclipped linear HDR values."""
    if strength <= 1e-4:
        return linear_rgb
    luma = 0.2126 * linear_rgb[:, :, 0] + 0.7152 * linear_rgb[:, :, 1] + 0.0722 * linear_rgb[:, :, 2]
    excess = np.maximum(0.0, luma - float(threshold))[:, :, None]
    bright = linear_rgb * (excess / np.maximum(luma[:, :, None], 1e-4))
    # Dual-scale Gaussian glow (tight core + wide warm atmospheric scatter)
    g1 = cv2.GaussianBlur(bright, (0, 0), sigmaX=9.0)
    g2 = cv2.GaussianBlur(bright, (0, 0), sigmaX=34.0)
    warm_tint = np.array([1.18, 0.92, 0.64], dtype=np.float32)[None, None, :]
    halo = (g1 * 0.62 + g2 * 0.38) * warm_tint
    return linear_rgb + halo * float(strength)


def _apply_high_iso_grain(srgb_img: np.ndarray, sigma: float, frame_idx: int) -> np.ndarray:
    """Deterministic iPhone high-ISO luminance + subtle chroma film grain (shadow-weighted)."""
    if sigma <= 1e-4:
        return srgb_img
    H, W = srgb_img.shape[:2]
    rng = np.random.default_rng(seed=20260000 + int(frame_idx) * 7919)
    # Coarse + fine sensor noise (typical of low-light smartphone denoise/sharpen texture)
    luma_n = rng.normal(0.0, float(sigma), size=(H, W, 1)).astype(np.float32)
    chroma_small = rng.normal(0.0, float(sigma) * 0.42, size=(max(16, H // 2), max(16, W // 2), 3)).astype(np.float32)
    chroma_n = cv2.resize(chroma_small, (W, H), interpolation=cv2.INTER_LINEAR)
    luma = (0.2126 * srgb_img[:, :, 0] + 0.7152 * srgb_img[:, :, 1] + 0.0722 * srgb_img[:, :, 2])[:, :, None]
    # Stronger in dark/midtones, tapers softly in clipped highlights
    weight = np.clip(1.15 - luma * 0.85, 0.25, 1.15)
    return np.clip(srgb_img + (luma_n + chroma_n) * weight, 0.0, 1.0)


def build_plate_equirect_env(plate_rgb_u8: np.ndarray, out_path: str | Path, *, env_w: int = 1024, env_h: int = 512) -> Path:
    """Build a naturalistic 360-degree equirectangular night environment panorama directly from the live plate.

    Ensures brushed/weathered steel reflects the exact sky haze, tree silhouettes, warm streetlamp glow,
    and dark wet road bounce of the real location rather than synthetic studio gradients.
    """
    H, W = plate_rgb_u8.shape[:2]
    # Center-crop vertical 9:16 plate around horizon into a seamless horizontal mirror wrap
    p_lin = srgb_to_linear(plate_rgb_u8.astype(np.float32) / 255.0)
    # Build 360 horizontal strip: [plate | flipped_dark_trees_behind] seamlessly blended
    front = cv2.resize(p_lin, (env_w // 2, env_h), interpolation=cv2.INTER_AREA)
    # Behind camera: slightly darker mirrored street/trees without bright front lamps blowing out reflections
    back = cv2.flip(front, 1) * np.array([0.55, 0.55, 0.58], dtype=np.float32)[None, None, :]
    pano = np.hstack([front, back])
    # Softly blur panorama (simulates misty outdoor bounce + avoids sharp planar reflections on steel)
    pano = cv2.GaussianBlur(pano, (0, 0), sigmaX=11.0, sigmaY=8.0)
    # Gently compress extreme pixel highlights (keep natural dynamic range, no spotlight blasting)
    pano = np.where(pano > 0.65, 0.65 + (pano - 0.65) * 0.45, pano)
    pano_srgb = np.clip(linear_to_srgb(pano) * 255.0 + 0.5, 0, 255).astype(np.uint8)
    out_p = Path(out_path).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_p), cv2.cvtColor(pano_srgb, cv2.COLOR_RGB2BGR))
    return out_p


def _compute_wet_dark_reflection_mask(
    beauty_alpha: np.ndarray,
    *,
    vertical_scale: float = 0.72,
    sigma_x: float = 5.0,
    sigma_y: float = 18.0,
) -> np.ndarray:
    """Compute physically motivated vertically mirrored dark-silhouette reflection beneath a standing 3D object.

    Real dark weathered steel on wet asphalt/puddles blocks the bright hazy sky & streetlight glare
    from reflecting off the road immediately below each digit's base, producing an elongated dark
    reflection that fades smoothly downward with grazing micro-roughness scatter.
    """
    H, W = beauty_alpha.shape[:2]
    ys, xs = np.nonzero(beauty_alpha > 0.18)
    if len(xs) < 16:
        return np.zeros((H, W), dtype=np.float32)

    x_lo, x_hi = int(xs.min()), int(xs.max())
    y_lo, y_hi = int(ys.min()), int(ys.max())
    obj_h = max(8, y_hi - y_lo)
    refl_h = max(12, int(round(obj_h * float(vertical_scale))))

    # Find per-column base y (lowest opaque pixel in each x column), smoothed gently across small gaps
    col_has = (beauty_alpha[y_lo : y_hi + 1, x_lo : x_hi + 1] > 0.18)
    col_any = col_has.any(axis=0)
    if not np.any(col_any):
        return np.zeros((H, W), dtype=np.float32)

    # Bottom-most row index per column relative to full image
    rev_idx = np.argmax(col_has[::-1, :], axis=0)
    base_y_raw = (y_hi - rev_idx).astype(np.float32)
    valid_cols = np.nonzero(col_any)[0]
    # Fit a straight ground-baseline across valid columns so curved digit bottoms ("0", "6") mirror
    # from the true asphalt plane rather than floating upward!
    if len(valid_cols) >= 12:
        # Use 88th percentile baseline per 10-column bin to lock onto true ground contact points
        bins = np.array_split(valid_cols, min(8, max(2, len(valid_cols) // 16)))
        bx, by = [], []
        for b in bins:
            if len(b) > 0:
                bx.append(float(np.median(b)))
                by.append(float(np.percentile(base_y_raw[b], 92)))
        if len(bx) >= 2:
            slope, intercept = np.polyfit(np.array(bx, dtype=np.float32), np.array(by, dtype=np.float32), 1)
            all_c = np.arange(x_hi - x_lo + 1, dtype=np.float32)
            ground_y = slope * all_c + intercept
        else:
            ground_y = np.full(x_hi - x_lo + 1, float(np.percentile(base_y_raw[valid_cols], 92)), dtype=np.float32)
    else:
        ground_y = np.full(x_hi - x_lo + 1, float(y_hi), dtype=np.float32)

    refl = np.zeros((H, W), dtype=np.float32)
    # Mirror each column vertically across its ground_y baseline
    for ci in range(x_hi - x_lo + 1):
        gx = x_lo + ci
        gy = int(round(float(ground_y[ci])))
        if gy >= H - 2:
            continue
        dst_y0 = max(0, gy)
        dst_y1 = min(H, gy + refl_h)
        if dst_y1 <= dst_y0:
            continue
        dys = np.arange(dst_y0, dst_y1, dtype=np.float32) - float(gy)
        src_ys = np.round(float(gy) - dys / max(0.25, float(vertical_scale))).astype(np.int32)
        in_b = (src_ys >= 0) & (src_ys < H)
        if not np.any(in_b):
            continue
        vals = np.zeros_like(dys)
        vals[in_b] = beauty_alpha[src_ys[in_b], gx]
        # Exponential distance decay down the wet road (strong near base, soft diffuse tail)
        decay = np.exp(-dys / max(10.0, refl_h * 0.48))
        refl[dst_y0:dst_y1, gx] = vals * decay

    # Anisotropic wet-asphalt blur (wider vertically along grazing micro-facets)
    if sigma_x > 0.2 or sigma_y > 0.2:
        refl = cv2.GaussianBlur(refl, (0, 0), sigmaX=max(0.5, float(sigma_x)), sigmaY=max(0.5, float(sigma_y)))
    # Zero out above the ground contact line so dark reflection never bleeds upward onto the sky
    refl *= (1.0 - np.clip(beauty_alpha * 1.4, 0.0, 1.0))
    return np.clip(refl, 0.0, 1.0)


def composite_vfx_frame(
    plate_rgb_u8: np.ndarray,
    *,
    frame_idx: int,
    beauty_rgba_lin: np.ndarray | None = None,
    shadow_rgb_lin: np.ndarray | None = None,
    contact_ao_rgba_lin: np.ndarray | None = None,
    reflection_rgba_lin: np.ndarray | None = None,
    mist_lin: np.ndarray | None = None,
    wet_mask_u8: np.ndarray | None = None,
    fg_rgba_u8: np.ndarray | None = None,
    optics: dict[str, Any] | None = None,
    opacity: float = 1.0,
    defocus_sigma_px: float = 0.0,
    lens_softness_px: float = 1.05,
    shadow_strength: float = 0.94,
    contact_ao_strength: float = 0.92,
    reflection_strength: float = 1.15,
    dark_reflection_strength: float = 0.42,
    light_wrap_strength: float = 0.11,
    light_wrap_sigma_px: float = 16.0,
    mist_strength: float = 0.28,
    fg_feather_px: float = 0.75,
    fg_alpha_low_cut: float = 0.02,
    fg_alpha_high_cut: float = 0.78,
    fg_wipe_dilate_px: float = 0.0,
    fg_use_plate_rgb: bool = False,
    halation_strength: float = 0.06,
    grain_scale: float = 1.15,
) -> np.ndarray:
    """Composite all linear EXR VFX passes onto the Rec.709 plate in strict physical order -> RGB uint8."""
    H, W = plate_rgb_u8.shape[:2]
    plate_lin = srgb_to_linear(plate_rgb_u8.astype(np.float32) / 255.0)
    opt = optics or sample_plate_optics(plate_rgb_u8)
    black_floor = np.array(opt["blackFloorLinear"], dtype=np.float32)[None, None, :]
    mist_col = np.array(opt["mistColorLinear"], dtype=np.float32)[None, None, :]
    grain_sigma = float(opt.get("grainSigmaSrgb", 0.014)) * float(grain_scale)

    comp = plate_lin.copy()
    op = max(0.0, min(1.0, float(opacity)))

    if op > 1e-4 and beauty_rgba_lin is not None:
        # 2A. Directional Ground Shadow (Multiply in linear space)
        if shadow_rgb_lin is not None and shadow_strength > 1e-4:
            sh = shadow_rgb_lin[:, :, :3].astype(np.float32)
            if sh.shape[:2] != (H, W):
                sh = cv2.resize(sh, (W, H), interpolation=cv2.INTER_LINEAR)
            sh_clamped = np.clip(sh, 0.0, 1.0)
            sh_eff = 1.0 - (1.0 - sh_clamped) * float(shadow_strength) * op
            comp = np.maximum(comp * sh_eff, black_floor * 0.65)

        # 2A-bis. Tight Physical Ground Contact AO (unpremultiplied + localized strictly around object footprint
        # so the 80x80m AO plane's premultiplied far horizon edge can NEVER draw a 1px dark line!)
        if contact_ao_rgba_lin is not None and contact_ao_strength > 1e-4:
            ao_rgb = np.clip(contact_ao_rgba_lin[:, :, :3].astype(np.float32), 0.0, 1.0)
            ao_a = np.clip(contact_ao_rgba_lin[:, :, 3:4].astype(np.float32), 0.0, 1.0)
            if ao_rgb.shape[:2] != (H, W):
                ao_rgb = cv2.resize(ao_rgb, (W, H), interpolation=cv2.INTER_LINEAR)
                ao_a = cv2.resize(ao_a[:, :, 0], (W, H), interpolation=cv2.INTER_LINEAR)[:, :, None]
            # Unpremultiply AO by plane alpha so semi-transparent AA pixels along the far horizon = 1.0 (zero darkening!)
            ao_unpre = np.where(ao_a > 0.15, np.clip(ao_rgb / np.maximum(ao_a, 0.15), 0.0, 1.0), 1.0)
            b_alpha_for_ao = np.clip(beauty_rgba_lin[:, :, 3].astype(np.float32), 0.0, 1.0)
            if b_alpha_for_ao.shape != (H, W):
                b_alpha_for_ao = cv2.resize(b_alpha_for_ao, (W, H), interpolation=cv2.INTER_LINEAR)
            foot_dil = cv2.dilate((b_alpha_for_ao > 0.05).astype(np.float32), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (141, 141)))
            foot_gate = cv2.GaussianBlur(foot_dil, (0, 0), sigmaX=24.0)[:, :, None]
            ao_dark = np.where((1.0 - ao_unpre) > 0.025, 1.0 - ao_unpre, 0.0)
            ao_val = 1.0 - ao_dark * (ao_a > 0.35).astype(np.float32) * foot_gate * float(contact_ao_strength) * op
            if defocus_sigma_px > 0.3:
                ao_val = cv2.GaussianBlur(ao_val, (0, 0), sigmaX=float(defocus_sigma_px) * 0.65)
            comp = np.maximum(comp * ao_val, black_floor * 0.45)

        # 2B. Wet Ground Reflection:
        #     (i) Dark silhouette occlusion of bright wet sky/puddle glare directly beneath the steel mass
        #    (ii) Cycles bright specular reflection of lit steel bevels/faces (Add/Screen)
        if wet_mask_u8 is not None:
            wm = wet_mask_u8.astype(np.float32) / 255.0
            if wm.shape != (H, W):
                wm = cv2.resize(wm, (W, H), interpolation=cv2.INTER_LINEAR)
        else:
            yy0 = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
            wm = np.clip((yy0 - 0.50) / 0.12, 0.0, 1.0)
        yy = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
        grazing = np.clip(0.45 + 0.55 * np.clip((yy - 0.50) / 0.50, 0.0, 1.0), 0.0, 1.0)

        # Compute foreground reflection ray-path blocker: if a foreground actor stands in front of the
        # 3D object (or their body/shoes hover above a foreground puddle), they physically block the
        # reflected sightline of the 3D object in the wet pavement below them!
        refl_fg_keep = np.ones((H, W), dtype=np.float32)
        if fg_rgba_u8 is not None:
            fg_a_r = fg_rgba_u8[:, :, 3].astype(np.float32) / 255.0
            if fg_a_r.shape != (H, W):
                fg_a_r = cv2.resize(fg_a_r, (W, H), interpolation=cv2.INTER_LINEAR)
            b_a_chk = np.clip(beauty_rgba_lin[:, :, 3].astype(np.float32), 0.0, 1.0)
            if b_a_chk.shape != (H, W):
                b_a_chk = cv2.resize(b_a_chk, (W, H), interpolation=cv2.INTER_LINEAR)
            bys, _ = np.nonzero(b_a_chk > 0.15)
            block_m = np.zeros((H, W), dtype=np.float32)
            if len(bys) > 16:
                by0, by1 = int(bys.min()), int(bys.max())
                # Any column where foreground actor covers the lower/mid height of the 3D object blocks
                # that column's reflection downward onto the foreground wet pavement
                band_lo = max(0, by0 + int(0.20 * (by1 - by0)))
                band_hi = min(H, by1 + 12)
                col_occ = np.max(fg_a_r[band_lo:band_hi, :], axis=0)  # (W,)
                # Broadcast column block strictly below the object's base line
                block_m[max(0, by1 - 24) :, :] = np.maximum(block_m[max(0, by1 - 24) :, :], col_occ[None, :])
            # Also project foreground actor silhouette downward ~180 px below shoes (actor's own puddle reflection & shadow)
            # In cv2.dilate, dst(y) = max_{dy} src(y + dy), so non-zero entries for dy <= 0 (top half) propagate DOWNWARD!
            k_down = np.zeros((361, 1), dtype=np.uint8)
            k_down[:181, 0] = 1
            fg_down = cv2.dilate((fg_a_r > 0.25).astype(np.float32), k_down)
            block_m = np.maximum(block_m, fg_down)
            block_m = cv2.GaussianBlur(block_m, (0, 0), sigmaX=16.0, sigmaY=14.0)
            refl_fg_keep = np.clip(1.0 - block_m * 1.15, 0.0, 1.0)

        if dark_reflection_strength > 1e-4:
            b_a_for_refl = np.clip(beauty_rgba_lin[:, :, 3].astype(np.float32), 0.0, 1.0)
            if b_a_for_refl.shape != (H, W):
                b_a_for_refl = cv2.resize(b_a_for_refl, (W, H), interpolation=cv2.INTER_LINEAR)
            dark_refl = _compute_wet_dark_reflection_mask(
                b_a_for_refl,
                vertical_scale=0.65,
                sigma_x=max(4.5, float(defocus_sigma_px) * 1.8),
                sigma_y=max(16.0, float(defocus_sigma_px) * 4.0),
            )
            # Modulate by wetness (even damp asphalt carries ~0.45 base reflection + stronger in wet puddles)
            wet_occ = np.clip(0.38 + 0.62 * wm, 0.0, 1.0) * grazing * refl_fg_keep
            occ_fac = np.clip(1.0 - dark_refl * wet_occ * float(dark_reflection_strength) * op, 0.25, 1.0)[:, :, None]
            comp = np.maximum(comp * occ_fac, black_floor * 0.55)

        if reflection_rgba_lin is not None and reflection_strength > 1e-4:
            refl = np.maximum(0.0, reflection_rgba_lin[:, :, :3].astype(np.float32))
            if refl.shape[:2] != (H, W):
                refl = cv2.resize(refl, (W, H), interpolation=cv2.INTER_LINEAR)
            refl_w = (np.clip(0.35 + 0.65 * wm, 0.0, 1.0) * grazing * refl_fg_keep)[:, :, None] * float(reflection_strength) * op
            refl_blur = max(float(lens_softness_px) * 1.4, float(defocus_sigma_px) * 0.85)
            if refl_blur > 0.3:
                refl = cv2.GaussianBlur(refl, (0, 0), sigmaX=refl_blur, sigmaY=refl_blur * 2.2)
            comp = comp + refl * refl_w

        # 3. 3D Beauty (linear float32, unclipped highlights preserved!)
        b_rgb = np.maximum(0.0, beauty_rgba_lin[:, :, :3].astype(np.float32))
        b_a = np.clip(beauty_rgba_lin[:, :, 3:4].astype(np.float32), 0.0, 1.0)
        if b_rgb.shape[:2] != (H, W):
            b_rgb = cv2.resize(b_rgb, (W, H), interpolation=cv2.INTER_LINEAR)
            b_a = cv2.resize(b_a[:, :, 0], (W, H), interpolation=cv2.INTER_LINEAR)[:, :, None]

        # Lift dead pure-black steel shadows to match darkest background trees/shadows
        b_rgb = b_rgb + black_floor * (1.0 - np.clip(b_rgb * 3.5, 0.0, 1.0)) * b_a

        # Atmospheric night-mist blending (stronger near top of digits and deeper distance)
        if mist_strength > 1e-4:
            if mist_lin is not None:
                m_ch = mist_lin[:, :, 0] if mist_lin.ndim == 3 else mist_lin
                if m_ch.shape != (H, W):
                    m_ch = cv2.resize(m_ch.astype(np.float32), (W, H), interpolation=cv2.INTER_LINEAR)
                m_fac = np.clip(m_ch, 0.0, 1.0)[:, :, None]
            else:
                m_fac = np.full((H, W, 1), 0.5, dtype=np.float32)
            yy = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None, None]
            top_haze = np.clip((0.68 - yy) / 0.30, 0.0, 1.0)
            haze_w = np.clip((0.45 * m_fac + 0.55 * top_haze) * float(mist_strength), 0.0, 0.72)
            unpre = np.where(b_a > 1e-4, b_rgb / np.maximum(b_a, 1e-4), 0.0)
            unpre_hazed = unpre * (1.0 - haze_w) + mist_col * haze_w
            b_rgb = unpre_hazed * b_a

        # Optical focus/MTF matching: subtle iPhone night-lens softness in Segment B, soft bokeh defocus in Segment A
        eff_blur = max(float(lens_softness_px), float(defocus_sigma_px))
        if eff_blur > 0.25:
            b_rgb = cv2.GaussianBlur(b_rgb, (0, 0), sigmaX=eff_blur)
            b_a = cv2.GaussianBlur(b_a[:, :, 0], (0, 0), sigmaX=eff_blur)[:, :, None]

        # Background streetlamp light-wrap: adjacent bright plate glow (e.g. Lamp #1 beside "2") wraps softly
        # around the outer silhouette of 3D steel so edges integrate organically into night mist/halation.
        if light_wrap_strength > 1e-4:
            plate_bright = np.maximum(0.0, plate_lin - 0.12)
            bg_glow = cv2.GaussianBlur(plate_bright, (0, 0), sigmaX=max(2.0, float(light_wrap_sigma_px)))
            a_blur = cv2.GaussianBlur(b_a[:, :, 0], (0, 0), sigmaX=max(2.0, float(light_wrap_sigma_px) * 0.55))[:, :, None]
            # Edge-weighted wrap mask (strongest on outer 10-16 px rim of the 3D silhouette)
            edge_rim = np.clip(b_a * (1.0 - np.clip(a_blur * 1.15 - 0.15, 0.0, 1.0)), 0.0, 1.0)
            b_rgb = b_rgb + bg_glow * edge_rim * float(light_wrap_strength) * 1.8

        b_a_eff = np.clip(b_a * op, 0.0, 1.0)
        comp = comp * (1.0 - b_a_eff) + b_rgb * op

    # 4. BiRefNet-V2 Foreground Occlusion Layer (person / hand / shoulder wipe)
    if fg_rgba_u8 is not None:
        fg_rgb = fg_rgba_u8[:, :, :3]
        fg_a = fg_rgba_u8[:, :, 3].astype(np.float32) / 255.0
        if fg_rgb.shape[:2] != (H, W):
            fg_rgb = cv2.resize(fg_rgb, (W, H), interpolation=cv2.INTER_LINEAR)
            fg_a = cv2.resize(fg_a, (W, H), interpolation=cv2.INTER_LINEAR)
        # Optional slight dilation for fast motion-blurred garment wipes (seals dark blurred coat rim)
        if fg_wipe_dilate_px > 0.25:
            rad = max(1, int(round(float(fg_wipe_dilate_px))))
            k_dil = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rad + 1, 2 * rad + 1))
            fg_a = cv2.dilate(fg_a, k_dil)
        # Solid-core alpha hardening: prevent close out-of-focus hands/garments (where BiRefNet drops
        # interior opacity to ~0.65-0.92) from letting 3D layers ghost through solid skin/cloth, while
        # cleanly trimming outer fringe halos below `fg_alpha_low_cut`.
        lo_c = max(0.0, min(0.45, float(fg_alpha_low_cut)))
        hi_c = max(lo_c + 0.10, min(1.0, float(fg_alpha_high_cut)))
        fg_a = np.clip((fg_a - lo_c) / (hi_c - lo_c), 0.0, 1.0)
        if fg_feather_px > 0.15:
            fg_a = cv2.GaussianBlur(fg_a, (0, 0), sigmaX=float(fg_feather_px))
        # Using real original plate RGB on foreground occlusion over the same live-action background is an
        # exact identity outside the 3D object and eliminates synthetic BiRefNet decontamination halos!
        if fg_use_plate_rgb:
            fg_lin = plate_lin
        else:
            fg_lin = srgb_to_linear(fg_rgb.astype(np.float32) / 255.0)
        fg_a3 = np.clip(fg_a, 0.0, 1.0)[:, :, None]
        comp = comp * (1.0 - fg_a3) + fg_lin * fg_a3

    # 5. Global Optical Finish: Warm Streetlamp Halation/Bloom on unclipped linear HDR -> sRGB -> High-ISO grain
    comp = _apply_halation_bloom(comp, threshold=0.82, strength=halation_strength)
    srgb = linear_to_srgb(comp)
    # Apply grain subtly (full strength over 3D/reflection areas + gentle global cohesion over entire frame)
    if beauty_rgba_lin is not None and op > 1e-4:
        srgb = _apply_high_iso_grain(srgb, sigma=grain_sigma, frame_idx=frame_idx)

    return np.clip(srgb * 255.0 + 0.5, 0, 255).astype(np.uint8)
