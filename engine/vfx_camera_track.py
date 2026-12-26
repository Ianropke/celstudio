"""CelStudio v11.3 VFX Camera Tracking & Rotation-First Tripod Solver (G3).

Generic, deterministic camera matchmove engine designed for handheld night/low-light reveals
and static low-angle plates:
- Multi-anchor backward/bidirectional sub-pixel Lucas-Kanade optical flow tracking starting from
  the sharp, stable anchor frames (e.g. tail of Segment B) and tracking backwards into motion blur.
- Automatic foreground mask exclusion (BiRefNet alpha) and track re-seeding across pan sweeps.
- Polar-decomposed homography rotation initialization + SciPy sparse Trust-Region Reflective
  bundle adjustment solving per-frame (rx, ry, rz) + shared focal length + k1 radial distortion.
- Explicit Blender 5.3 world-space camera export (Z-up, +Y down-path, ground plane Z=0) for both
  static Segment A and tracked Segment B, plus QA-Gate 1 wireframe-box & ground-grid preview.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix
from scipy.spatial.transform import Rotation, Slerp

from engine.studio_fabric import atomic_write_json

TRACK_SCHEMA_VERSION = "vfx_camera_track/1.1"


# ---------------- Math & Projection Helpers ----------------

def focal_mm_to_px(focal_mm: float, width: int, height: int, sensor_long_mm: float = 36.0) -> float:
    """Convert 35mm-equivalent focal length (mm) to pixel focal length along the sensor's long edge."""
    return float(focal_mm) / float(sensor_long_mm) * float(max(width, height))


def focal_px_to_mm(focal_px: float, width: int, height: int, sensor_long_mm: float = 36.0) -> float:
    """Convert pixel focal length back to 35mm-equivalent focal length (mm)."""
    return float(focal_px) / float(max(width, height)) * float(sensor_long_mm)


def rodrigues_to_mat(rvec: np.ndarray) -> np.ndarray:
    R, _ = cv2.Rodrigues(np.asarray(rvec, dtype=np.float64).reshape(3, 1))
    return R


def mat_to_rodrigues(R: np.ndarray) -> np.ndarray:
    rvec, _ = cv2.Rodrigues(np.asarray(R, dtype=np.float64).reshape(3, 3))
    return rvec.reshape(3)


def polar_so3(M: np.ndarray) -> np.ndarray:
    """Project a 3x3 matrix onto the nearest proper rotation matrix in SO(3)."""
    U, _, Vt = np.linalg.svd(M)
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1.0
        R = U @ Vt
    return R


def project_rays(
    rays_anchor: np.ndarray,
    R_ca: np.ndarray,
    fx: float,
    cx: float,
    cy: float,
    k1: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Project unit rays in anchor camera frame into a target camera via rotation R_ca (anchor -> cam)."""
    p = (R_ca @ rays_anchor.T).T  # (N, 3)
    z = p[:, 2]
    valid = z > 1e-4
    z_safe = np.where(valid, z, 1.0)
    xn = p[:, 0] / z_safe
    yn = p[:, 1] / z_safe
    r2 = xn * xn + yn * yn
    rad = 1.0 + float(k1) * r2
    u = cx + fx * xn * rad
    v = cy + fx * yn * rad
    return np.stack([u, v], axis=1), valid


def unproject_pixels(
    pts_uv: np.ndarray,
    fx: float,
    cx: float,
    cy: float,
    k1: float = 0.0,
) -> np.ndarray:
    """Unproject 2D pixel coordinates to unit 3D bearing rays in OpenCV camera coordinates (+X right, +Y down, +Z fwd)."""
    uv = np.asarray(pts_uv, dtype=np.float64).reshape(-1, 2)
    xd = (uv[:, 0] - cx) / max(1e-6, fx)
    yd = (uv[:, 1] - cy) / max(1e-6, fx)
    xn, yn = xd.copy(), yd.copy()
    if abs(k1) > 1e-8:
        for _ in range(4):
            r2 = xn * xn + yn * yn
            denom = np.maximum(0.25, 1.0 + k1 * r2)
            xn = xd / denom
            yn = yd / denom
    rays = np.stack([xn, yn, np.ones_like(xn)], axis=1)
    norms = np.linalg.norm(rays, axis=1, keepdims=True)
    return rays / np.maximum(1e-9, norms)


def build_world_camera_matrix_cv(
    vp_uv: tuple[float, float],
    width: int,
    height: int,
    fx: float,
    k1: float = 0.0,
    roll_deg: float = 0.0,
) -> np.ndarray:
    """Build world->OpenCV-camera rotation matrix R_cw from vanishing point (down +Y world axis) and camera roll.

    World coordinate system (Blender Z-up):
      +X = right across path
      +Y = forward down path toward vanishing point
      +Z = straight up (ground plane Z = 0)
    OpenCV camera coordinates:
      +X_cv = right, +Y_cv = down, +Z_cv = forward
    """
    cx, cy = width * 0.5, height * 0.5
    # Vanishing point gives the direction of world +Y in OpenCV camera coordinates
    y_world_in_cam = unproject_pixels(np.array([[vp_uv[0], vp_uv[1]]], dtype=np.float64), fx, cx, cy, k1)[0]
    fwd_cam = y_world_in_cam / np.linalg.norm(y_world_in_cam)

    # Approximate camera up (-Y_cv tilted by roll_deg)
    roll = math.radians(float(roll_deg))
    up_cam_hint = np.array([math.sin(roll), -math.cos(roll), 0.0], dtype=np.float64)

    # World +X in cam = cross(world_Y, world_Z) => with up_cam_hint ~ world_Z:
    x_world_in_cam = np.cross(fwd_cam, up_cam_hint)
    if np.linalg.norm(x_world_in_cam) < 1e-6:
        x_world_in_cam = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    x_world_in_cam /= np.linalg.norm(x_world_in_cam)
    z_world_in_cam = np.cross(x_world_in_cam, fwd_cam)
    z_world_in_cam /= np.linalg.norm(z_world_in_cam)

    # Columns of R_cw are the images of world basis vectors (e_x, e_y, e_z) in OpenCV camera frame
    R_cw = np.column_stack([x_world_in_cam, fwd_cam, z_world_in_cam])
    return polar_so3(R_cw)


def cv_pose_to_blender_matrix_world(R_cw: np.ndarray, cam_pos_world: np.ndarray) -> np.ndarray:
    """Convert OpenCV (R_cw, cam_pos_world) to Blender 4x4 camera matrix_world (cam-to-world).

    In Blender, camera local axes are +X right, +Y up, -Z forward, whereas OpenCV is +X right, +Y down, +Z forward.
    Therefore p_cv = diag(1, -1, -1) @ p_bl, so R_wc_bl = R_cw.T @ diag(1, -1, -1).
    """
    flip = np.diag([1.0, -1.0, -1.0])
    R_wc_bl = np.asarray(R_cw, dtype=np.float64).T @ flip
    M = np.eye(4, dtype=np.float64)
    M[:3, :3] = R_wc_bl
    M[:3, 3] = np.asarray(cam_pos_world, dtype=np.float64).reshape(3)
    return M


def project_world_points(
    pts_world: np.ndarray,
    R_cw: np.ndarray,
    cam_pos_world: np.ndarray,
    fx: float,
    cx: float,
    cy: float,
    k1: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Project 3D world points (N, 3) into pixel coordinates (N, 2) using OpenCV camera pose."""
    pts = np.asarray(pts_world, dtype=np.float64).reshape(-1, 3)
    cam_pos = np.asarray(cam_pos_world, dtype=np.float64).reshape(1, 3)
    p_cv = (R_cw @ (pts - cam_pos).T).T
    z = p_cv[:, 2]
    valid = z > 0.05
    z_s = np.where(valid, z, 1.0)
    xn = p_cv[:, 0] / z_s
    yn = p_cv[:, 1] / z_s
    r2 = xn * xn + yn * yn
    rad = 1.0 + float(k1) * r2
    u = cx + fx * xn * rad
    v = cy + fx * yn * rad
    return np.stack([u, v], axis=1), valid


# ---------------- Backward Multi-Feature KLT Tracking ----------------

def _load_gray_and_mask(
    frames_dir: Path,
    idx: int,
    fg_alpha_dir: Path | None = None,
    fg_dilate_px: int = 26,
    sky_cutoff_norm_y: float = 0.20,
    bottom_cutoff_norm_y: float = 0.76,
    border_px: int = 16,
) -> tuple[np.ndarray, np.ndarray]:
    """Load grayscale frame and valid static-feature mask (255 = allowed, 0 = excluded)."""
    fp = frames_dir / f"frame_{idx:04d}.png"
    gray = cv2.imread(str(fp), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise FileNotFoundError(f"Frame mangler: {fp}")
    H, W = gray.shape[:2]
    mask = np.full((H, W), 255, dtype=np.uint8)
    mask[: int(sky_cutoff_norm_y * H), :] = 0
    if 0.0 < bottom_cutoff_norm_y < 1.0:
        mask[int(bottom_cutoff_norm_y * H) :, :] = 0
    mask[:border_px, :] = 0
    mask[-border_px:, :] = 0
    mask[:, :border_px] = 0
    mask[:, -border_px:] = 0

    if fg_alpha_dir is not None:
        ap = fg_alpha_dir / f"alpha_{idx:04d}.png"
        if ap.is_file():
            a = cv2.imread(str(ap), cv2.IMREAD_GRAYSCALE)
            if a is not None:
                if a.shape != (H, W):
                    a = cv2.resize(a, (W, H), interpolation=cv2.INTER_LINEAR)
                fg_bin = (a > 24).astype(np.uint8) * 255
                if fg_dilate_px > 0:
                    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * fg_dilate_px + 1, 2 * fg_dilate_px + 1))
                    fg_bin = cv2.dilate(fg_bin, k)
                mask[fg_bin > 0] = 0
    return gray, mask


def _detect_new_features(
    gray: np.ndarray,
    valid_mask: np.ndarray,
    existing_pts: np.ndarray | None,
    *,
    max_total: int = 240,
    min_dist: float = 22.0,
    quality_level: float = 0.008,
) -> np.ndarray:
    """Detect high-contrast corners (lamp posts, building edges, cobbles, tree trunks) away from existing points."""
    H, W = gray.shape[:2]
    mask = valid_mask.copy()
    n_existing = 0
    if existing_pts is not None and len(existing_pts) > 0:
        n_existing = len(existing_pts)
        r = max(8, int(round(min_dist)))
        for x, y in existing_pts:
            cv2.circle(mask, (int(round(x)), int(round(y))), r, 0, -1)

    need = max(0, int(max_total) - n_existing)
    if need <= 0:
        return np.zeros((0, 2), dtype=np.float32)

    # Slight CLAHE boosts low-light building edges & cobble seams without amplifying pure sky noise
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    enh = clahe.apply(gray)
    pts = cv2.goodFeaturesToTrack(
        enh,
        maxCorners=need,
        qualityLevel=float(quality_level),
        minDistance=float(min_dist),
        mask=mask,
        blockSize=7,
    )
    if pts is None or len(pts) == 0:
        return np.zeros((0, 2), dtype=np.float32)

    # Sub-pixel corner refinement
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 25, 0.01)
    pts = cv2.cornerSubPix(enh, pts, (5, 5), (-1, -1), crit)
    return pts.reshape(-1, 2).astype(np.float32)


def _track_step_bidirectional(
    gray_prev: np.ndarray,
    gray_next: np.ndarray,
    pts_prev: np.ndarray,
    mask_next: np.ndarray,
    *,
    win_size: int = 41,
    max_level: int = 5,
    fb_thresh_px: float = 1.4,
    ransac_thresh_px: float = 2.8,
) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """Track points prev -> next with forward-backward LK check + RANSAC homography outlier rejection."""
    if len(pts_prev) == 0:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0,), dtype=bool), None

    lk_params = dict(
        winSize=(win_size, win_size),
        maxLevel=max_level,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 35, 0.01),
    )
    p0 = pts_prev.reshape(-1, 1, 2).astype(np.float32)
    p1, st_fwd, _ = cv2.calcOpticalFlowPyrLK(gray_prev, gray_next, p0, None, **lk_params)
    p0_back, st_bwd, _ = cv2.calcOpticalFlowPyrLK(gray_next, gray_prev, p1, None, **lk_params)

    p1_2 = p1.reshape(-1, 2)
    fb_err = np.linalg.norm(pts_prev - p0_back.reshape(-1, 2), axis=1)
    H_im, W_im = gray_next.shape[:2]

    in_bounds = (
        (p1_2[:, 0] >= 8)
        & (p1_2[:, 0] < W_im - 8)
        & (p1_2[:, 1] >= 8)
        & (p1_2[:, 1] < H_im - 8)
    )
    valid = (st_fwd.reshape(-1) == 1) & (st_bwd.reshape(-1) == 1) & (fb_err <= fb_thresh_px) & in_bounds

    # Reject points landing inside foreground person mask
    for i in np.nonzero(valid)[0]:
        xi, yi = int(round(p1_2[i, 0])), int(round(p1_2[i, 1]))
        if mask_next[yi, xi] == 0:
            valid[i] = False

    H_mat = None
    idx_v = np.nonzero(valid)[0]
    if len(idx_v) >= 8:
        H_mat, inl = cv2.findHomography(pts_prev[idx_v], p1_2[idx_v], cv2.RANSAC, float(ransac_thresh_px))
        if inl is not None and int(inl.sum()) >= 6:
            inl_flat = inl.reshape(-1).astype(bool)
            valid[idx_v[~inl_flat]] = False

    return p1_2, valid, H_mat


def _track_bright_night_beacons(
    fdir: Path,
    f0: int,
    f1: int,
    anchor: int,
    fg_dir: Path | None,
    pair_homographies: dict[tuple[int, int], np.ndarray],
    *,
    sky_cutoff_norm_y: float = 0.28,
    bottom_cutoff_norm_y: float = 0.72,
    luma_thresh: int = 205,
    min_track_len: int = 12,
    start_tid: int = 800000,
    weight_reps: int = 3,
) -> dict[int, dict[int, tuple[float, float]]]:
    """Track blur-invariant bright night point sources (streetlamps, distant windows) across fast whip-pans.

    Symmetric motion blur smears sharp KLT corners away during 20+ px/frame night pans, whereas
    high-luminance point lights preserve their intensity-weighted centroid. Uses pairwise KLT
    homographies (when present) to predict roll+pan motion and bridges up to 2-frame blur dropouts.
    """
    sample = cv2.imread(str(fdir / f"frame_{anchor:04d}.png"), cv2.IMREAD_GRAYSCALE)
    if sample is None:
        return {}
    H_im, W_im = sample.shape[:2]
    y0, y1 = int(sky_cutoff_norm_y * H_im), int(bottom_cutoff_norm_y * H_im)

    blobs_by_f: dict[int, list[tuple[float, float, int]]] = {}
    for f in range(f0, f1 + 1):
        im = cv2.imread(str(fdir / f"frame_{f:04d}.png"), cv2.IMREAD_GRAYSCALE)
        if im is None:
            blobs_by_f[f] = []
            continue
        fg_m = None
        if fg_dir is not None:
            ap = fg_dir / f"alpha_{f:04d}.png"
            if ap.is_file():
                fg_m = cv2.imread(str(ap), cv2.IMREAD_GRAYSCALE)
                if fg_m is not None and fg_m.shape != (H_im, W_im):
                    fg_m = cv2.resize(fg_m, (W_im, H_im), interpolation=cv2.INTER_LINEAR)
        roi = im[y0:y1, :]
        bw = (roi >= int(luma_thresh)).astype(np.uint8)
        nl, lbl, st, _ = cv2.connectedComponentsWithStats(bw)
        blobs: list[tuple[float, float, int]] = []
        for li in range(1, nl):
            area = int(st[li, cv2.CC_STAT_AREA])
            if area < 14 or area > 9000:
                continue
            bx, by, bw_w, bh_h = int(st[li, 0]), int(st[li, 1]), int(st[li, 2]), int(st[li, 3])
            if bx <= 3 or (bx + bw_w) >= W_im - 3:
                continue
            sub_m = (lbl[by : by + bh_h, bx : bx + bw_w] == li)
            weights = np.maximum(1.0, roi[by : by + bh_h, bx : bx + bw_w].astype(np.float64) - (luma_thresh - 10.0)) * sub_m
            yy, xx = np.mgrid[by : by + bh_h, bx : bx + bw_w]
            wsum = float(weights.sum())
            if wsum <= 1e-6:
                continue
            cu = float((xx * weights).sum() / wsum)
            cv_ = float((yy * weights).sum() / wsum) + y0
            if fg_m is not None:
                x0c, x1c = max(0, int(cu) - 16), min(W_im, int(cu) + 17)
                y0c, y1c = max(0, int(cv_) - 16), min(H_im, int(cv_) + 17)
                if int(fg_m[y0c:y1c, x0c:x1c].max()) > 32:
                    continue
            blobs.append((cu, cv_, area))
        blobs_by_f[f] = blobs

    raw_tracks: dict[int, dict[int, tuple[float, float]]] = {}
    next_id = int(start_tid)

    def _link_dir(seq: list[int]):
        nonlocal next_id
        if len(seq) < 2:
            return
        active: list[tuple[int, int, float, float, int]] = []
        for u, v, _ in blobs_by_f.get(seq[0], []):
            tid = next_id
            next_id += 1
            raw_tracks[tid] = {seq[0]: (u, v)}
            active.append((tid, seq[0], u, v, 0))
        prev_shift = (0.0, 0.0)
        for k in range(1, len(seq)):
            fp, fn = seq[k - 1], seq[k]
            b_next = blobs_by_f.get(fn, [])
            fresh = [a for a in active if a[4] == 0]
            votes = []
            for _, _, u0, v0, _ in fresh:
                for u1, v1, _ in b_next:
                    if abs(u1 - u0) < 60 and abs(v1 - v0) < 42:
                        votes.append((u1 - u0, v1 - v0))
            if votes:
                v_arr = np.array(votes, dtype=np.float64)
                best_cnt, best_shift = -1, prev_shift
                for du0, dv0 in votes:
                    inl = np.hypot(v_arr[:, 0] - du0, v_arr[:, 1] - dv0) < 10.0
                    c = int(inl.sum())
                    if c > best_cnt:
                        best_cnt = c
                        best_shift = (float(np.median(v_arr[inl, 0])), float(np.median(v_arr[inl, 1])))
            else:
                best_shift = prev_shift

            used: set[int] = set()
            new_active: list[tuple[int, int, float, float, int]] = []
            for tid, lf, u0, v0, missed in active:
                mult = missed + 1
                pu, pv = u0 + best_shift[0] * mult, v0 + best_shift[1] * mult
                best_j, best_d = -1, 12.0 * mult
                for j, (u1, v1, _) in enumerate(b_next):
                    if j in used:
                        continue
                    d = math.hypot(u1 - pu, v1 - pv)
                    if d < best_d:
                        best_d = d
                        best_j = j
                if best_j >= 0:
                    used.add(best_j)
                    u1, v1, _ = b_next[best_j]
                    raw_tracks[tid][fn] = (u1, v1)
                    new_active.append((tid, fn, u1, v1, 0))
                elif missed < 2:
                    new_active.append((tid, lf, u0, v0, missed + 1))
            for j, (u1, v1, _) in enumerate(b_next):
                if j not in used:
                    tid = next_id
                    next_id += 1
                    raw_tracks[tid] = {fn: (u1, v1)}
                    new_active.append((tid, fn, u1, v1, 0))
            active = new_active
            prev_shift = best_shift

    if anchor > f0:
        _link_dir(list(range(anchor, f0 - 1, -1)))
    if anchor < f1:
        _link_dir(list(range(anchor, f1 + 1)))

    # Return weighted beacon tracks (replicated `weight_reps` times so BA prioritizes blur-invariant lights)
    out_tracks: dict[int, dict[int, tuple[float, float]]] = {}
    out_id = int(start_tid)
    for obs in raw_tracks.values():
        if len(obs) >= int(min_track_len):
            for _ in range(max(1, int(weight_reps))):
                out_tracks[out_id] = dict(obs)
                out_id += 1
    return out_tracks


def track_segment_backward(
    frames_dir: str | Path,
    frame_start: int,
    frame_end: int,
    *,
    anchor_frame: int | None = None,
    fg_alpha_dir: str | Path | None = None,
    max_features: int = 240,
    min_track_len: int = 6,
    fb_thresh_px: float = 1.1,
    sky_cutoff_norm_y: float = 0.26,
    bottom_cutoff_norm_y: float = 0.74,
    include_bright_beacons: bool = True,
) -> dict[str, Any]:
    """Track 2D feature anchors starting from sharp tail anchor frame and propagating backwards (and forwards if needed).

    Restricts features to mid/far-field static structures (y in [sky_cutoff, bottom_cutoff]) so near-ground
    handheld arm-arc parallax cannot bias a rotation-first tripod camera solve.
    """
    fdir = Path(frames_dir).expanduser().resolve()
    fg_dir = Path(fg_alpha_dir).expanduser().resolve() if fg_alpha_dir else None

    f0, f1 = int(frame_start), int(frame_end)
    if f1 <= f0:
        raise ValueError(f"Ugyldigt frame-spænd: {f0}..{f1}")
    anchor = f1 if anchor_frame is None else max(f0, min(f1, int(anchor_frame)))

    # Cache grayscale & masks lazily per sweep direction to stay RAM-light
    g_anc, m_anc = _load_gray_and_mask(
        fdir, anchor, fg_dir, sky_cutoff_norm_y=sky_cutoff_norm_y, bottom_cutoff_norm_y=bottom_cutoff_norm_y
    )
    H_im, W_im = g_anc.shape[:2]

    next_tid = 0
    tracks: dict[int, dict[int, tuple[float, float]]] = {}
    pair_homographies: dict[tuple[int, int], np.ndarray] = {}

    def _run_direction(frame_seq: list[int], initial_ids: list[int], initial_pts: np.ndarray):
        nonlocal next_tid
        if len(frame_seq) < 2:
            return
        g_prev, _ = _load_gray_and_mask(
            fdir, frame_seq[0], fg_dir, sky_cutoff_norm_y=sky_cutoff_norm_y, bottom_cutoff_norm_y=bottom_cutoff_norm_y
        )
        active_ids = list(initial_ids)
        active_pts = initial_pts.copy()

        for seq_i in range(1, len(frame_seq)):
            f_prev = frame_seq[seq_i - 1]
            f_next = frame_seq[seq_i]
            g_next, m_next = _load_gray_and_mask(
                fdir, f_next, fg_dir, sky_cutoff_norm_y=sky_cutoff_norm_y, bottom_cutoff_norm_y=bottom_cutoff_norm_y
            )
            p_next, valid, H_mat = _track_step_bidirectional(
                g_prev, g_next, active_pts, m_next, fb_thresh_px=fb_thresh_px, ransac_thresh_px=2.2
            )
            if H_mat is not None:
                pair_homographies[(f_prev, f_next)] = H_mat

            kept_ids: list[int] = []
            kept_pts: list[np.ndarray] = []
            for tid, pt, ok in zip(active_ids, p_next, valid):
                if ok:
                    tracks[tid][f_next] = (float(pt[0]), float(pt[1]))
                    kept_ids.append(tid)
                    kept_pts.append(pt)

            active_pts = np.array(kept_pts, dtype=np.float32).reshape(-1, 2) if kept_pts else np.zeros((0, 2), dtype=np.float32)
            active_ids = kept_ids

            # Re-seed fresh anchors when panning reveals new static regions or count drops
            if len(active_ids) < int(max_features * 0.72):
                new_pts = _detect_new_features(g_next, m_next, active_pts, max_total=max_features)
                if len(new_pts) > 0:
                    new_ids = []
                    for pt in new_pts:
                        tid = next_tid
                        next_tid += 1
                        tracks[tid] = {f_next: (float(pt[0]), float(pt[1]))}
                        new_ids.append(tid)
                    active_ids.extend(new_ids)
                    active_pts = np.vstack([active_pts, new_pts]) if len(active_pts) > 0 else new_pts

            g_prev = g_next

    # Seed anchor frame
    seed_pts = _detect_new_features(g_anc, m_anc, None, max_total=max_features)
    seed_ids: list[int] = []
    for pt in seed_pts:
        tid = next_tid
        next_tid += 1
        tracks[tid] = {anchor: (float(pt[0]), float(pt[1]))}
        seed_ids.append(tid)

    # Primary direction: BACKWARDS from anchor -> f0
    if anchor > f0:
        bwd_seq = list(range(anchor, f0 - 1, -1))
        _run_direction(bwd_seq, seed_ids, seed_pts)

    # Secondary direction (if anchor < f1): FORWARDS from anchor -> f1
    if anchor < f1:
        fwd_seq = list(range(anchor, f1 + 1))
        _run_direction(fwd_seq, seed_ids, seed_pts)

    # Prune short tracks that cannot constrain camera rotation reliably
    kept_tracks = {tid: obs for tid, obs in tracks.items() if len(obs) >= int(min_track_len)}

    # Bridge-pair guarantee: ensure EVERY adjacent frame pair (f, f+1) in [f0..f1] has >= 28 shared
    # observations (prevents graph disconnection / step-jumps across fast whip-pan blur frames!).
    for f in range(f0, f1):
        shared = sum(1 for obs in kept_tracks.values() if f in obs and (f + 1) in obs)
        if shared >= 28:
            continue
        g_a, m_a = _load_gray_and_mask(
            fdir, f, fg_dir, sky_cutoff_norm_y=sky_cutoff_norm_y, bottom_cutoff_norm_y=bottom_cutoff_norm_y
        )
        g_b, m_b = _load_gray_and_mask(
            fdir, f + 1, fg_dir, sky_cutoff_norm_y=sky_cutoff_norm_y, bottom_cutoff_norm_y=bottom_cutoff_norm_y
        )
        # Detect fresh corners in frame f and match directly to f+1 with large 45x45 5-level LK window
        bridge_pts = _detect_new_features(g_a, m_a, None, max_total=220, min_dist=18.0, quality_level=0.004)
        p_b, valid_b, H_ab = _track_step_bidirectional(
            g_a, g_b, bridge_pts, m_b, win_size=45, max_level=5, fb_thresh_px=2.0, ransac_thresh_px=2.5
        )
        if H_ab is not None:
            pair_homographies[(f, f + 1)] = H_ab
        for pt_a, pt_b, ok in zip(bridge_pts, p_b, valid_b):
            if ok:
                tid = next_tid
                next_tid += 1
                kept_tracks[tid] = {
                    f: (float(pt_a[0]), float(pt_a[1])),
                    f + 1: (float(pt_b[0]), float(pt_b[1])),
                }

    # Inject blur-invariant bright night-beacon tracks (streetlamps / distant windows) so fast whip-pans
    # retain long-span anchors across frames where fine KLT corner textures smear away.
    beacon_count = 0
    if include_bright_beacons:
        beacon_tracks = _track_bright_night_beacons(
            fdir,
            f0,
            f1,
            anchor,
            fg_dir,
            pair_homographies,
            sky_cutoff_norm_y=max(0.26, sky_cutoff_norm_y),
            bottom_cutoff_norm_y=min(0.72, bottom_cutoff_norm_y),
            start_tid=max(800000, next_tid + 1000),
            weight_reps=3,
        )
        beacon_count = len(beacon_tracks)
        kept_tracks.update(beacon_tracks)

    return {
        "width": W_im,
        "height": H_im,
        "frameStart": f0,
        "frameEnd": f1,
        "anchorFrame": anchor,
        "tracks": kept_tracks,
        "beaconTracksInjected": beacon_count,
        "pairHomographies": pair_homographies,
    }


# ---------------- Rotation-First Tripod Bundle Adjustment ----------------

def smooth_rotation_outliers_slerp(
    frames: list[int],
    rotations_by_frame: dict[int, np.ndarray],
    per_frame_err: dict[int, float],
    *,
    rms_thresh_px: float = 3.2,
) -> tuple[dict[int, np.ndarray], list[int]]:
    """SLERP-interpolate single-frame rotation spikes whose per-frame RMS exceeds `rms_thresh_px`.

    Prevents isolated motion-blur outliers (e.g. a 1-frame handheld jolt) from injecting erroneous
    angular velocity into Blender Cycles motion blur.
    """
    ordered = sorted(int(f) for f in frames)
    good_frames = [f for f in ordered if float(per_frame_err.get(f, 0.0)) <= float(rms_thresh_px)]
    bad_frames = [f for f in ordered if float(per_frame_err.get(f, 0.0)) > float(rms_thresh_px)]
    if not bad_frames or len(good_frames) < 2:
        return dict(rotations_by_frame), []

    good_rots = Rotation.from_matrix(np.stack([rotations_by_frame[f] for f in good_frames], axis=0))
    slerp = Slerp(np.array(good_frames, dtype=np.float64), good_rots)
    out = dict(rotations_by_frame)
    smoothed: list[int] = []
    g_min, g_max = good_frames[0], good_frames[-1]
    for f in bad_frames:
        if g_min < f < g_max:
            out[f] = polar_so3(slerp(float(f)).as_matrix())
            smoothed.append(f)
    return out, smoothed


def solve_tripod_rotation_ba(
    width: int,
    height: int,
    frame_indices: list[int],
    anchor_frame: int,
    tracks: dict[int, dict[int, tuple[float, float]]],
    *,
    init_focal_mm: float = 25.0,
    min_focal_mm: float = 21.0,
    max_focal_mm: float = 30.0,
    refine_focal: bool = True,
    refine_k1: bool = True,
    k1_bound: float = 0.06,
    pair_homographies: dict[tuple[int, int], np.ndarray] | None = None,
    max_tracks_ba: int = 480,
    huber_f_scale: float = 1.0,
    inlier_thresh_px: float = 2.4,
    smoothness_weight: float = 160.0,
) -> dict[str, Any]:
    """Solve Rotation-First / Tripod camera motion via sparse bundle adjustment.

    Optimizes:
      - per-frame Rodrigues rotation r_i (3 params per non-anchor frame, anchor fixed at 0)
      - shared focal length fx and radial distortion k1
      - per-track unit bearing ray parameterized as (tx, ty) = (ray_x/ray_z, ray_y/ray_z) in
        anchor camera frame (or spherical (az, el) so large pan angles > 60 deg never blow up!)
    """
    frames = sorted(int(f) for f in frame_indices)
    if anchor_frame not in frames:
        raise ValueError(f"anchor_frame {anchor_frame} ikke i frame_indices.")
    frame_to_slot = {f: i for i, f in enumerate(frames)}
    anc_slot = frame_to_slot[anchor_frame]
    n_frames = len(frames)

    cx, cy = width * 0.5, height * 0.5
    fx0 = focal_mm_to_px(init_focal_mm, width, height)
    fx_min = focal_mm_to_px(min_focal_mm, width, height)
    fx_max = focal_mm_to_px(max_focal_mm, width, height)
    K0 = np.array([[fx0, 0.0, cx], [0.0, fx0, cy], [0.0, 0.0, 1.0]], dtype=np.float64)
    K0_inv = np.linalg.inv(K0)

    # 1. Initialize per-frame rotations R_ca (anchor -> cam_i) by chaining pairwise homographies
    R_init: dict[int, np.ndarray] = {anchor_frame: np.eye(3, dtype=np.float64)}
    ph = pair_homographies or {}

    def _rel_rot_from_pair(fa: int, fb: int) -> np.ndarray | None:
        if (fa, fb) in ph:
            H = ph[(fa, fb)]
            return polar_so3(K0_inv @ H @ K0)
        if (fb, fa) in ph:
            H = ph[(fb, fa)]
            return polar_so3(K0_inv @ H @ K0).T
        # Fallback: direct homography from shared tracks between fa and fb
        p_a, p_b = [], []
        for obs in tracks.values():
            if fa in obs and fb in obs:
                p_a.append(obs[fa])
                p_b.append(obs[fb])
        if len(p_a) >= 6:
            H, _ = cv2.findHomography(np.array(p_a, dtype=np.float64), np.array(p_b, dtype=np.float64), cv2.RANSAC, 3.0)
            if H is not None:
                return polar_so3(K0_inv @ H @ K0)
        return None

    # Propagate backwards from anchor -> start
    for s in range(anc_slot - 1, -1, -1):
        f_prev = frames[s + 1]
        f_cur = frames[s]
        R_rel = _rel_rot_from_pair(f_prev, f_cur)
        R_init[f_cur] = (R_rel @ R_init[f_prev]) if R_rel is not None else R_init[f_prev].copy()

    # Propagate forwards from anchor -> end
    for s in range(anc_slot + 1, n_frames):
        f_prev = frames[s - 1]
        f_cur = frames[s]
        R_rel = _rel_rot_from_pair(f_prev, f_cur)
        R_init[f_cur] = (R_rel @ R_init[f_prev]) if R_rel is not None else R_init[f_prev].copy()

    # 2. Select highest-value tracks with MANDATORY bridge coverage across every adjacent frame pair (f, f+1)!
    # Without explicit bridge reservation, long tracks from calm tail frames fill `max_tracks_ba` and leave
    # fast-pan frames disconnected (causing 30-50 px step jumps).
    all_tids = sorted(tracks.keys(), key=lambda t: len(tracks[t]), reverse=True)
    selected_set: set[int] = set()
    selected_tids: list[int] = []
    pair_cov: dict[tuple[int, int], int] = {(frames[i], frames[i + 1]): 0 for i in range(n_frames - 1)}

    # Pass A: guarantee >= 28 bridge tracks across every adjacent frame pair
    for i in range(n_frames - 1):
        fa, fb = frames[i], frames[i + 1]
        if pair_cov[(fa, fb)] >= 28:
            continue
        for tid in all_tids:
            if pair_cov[(fa, fb)] >= 28:
                break
            obs = tracks[tid]
            if fa in obs and fb in obs:
                if tid not in selected_set:
                    selected_set.add(tid)
                    selected_tids.append(tid)
                    for j in range(n_frames - 1):
                        if frames[j] in obs and frames[j + 1] in obs:
                            pair_cov[(frames[j], frames[j + 1])] += 1

    # Pass B: fill remaining budget with longest global tracks
    for tid in all_tids:
        if len(selected_tids) >= max_tracks_ba:
            break
        if tid not in selected_set:
            selected_set.add(tid)
            selected_tids.append(tid)

    # 3. Initialize 3D unit bearing rays in anchor frame (spherical: az, el) by averaging unprojected observations
    n_tracks = len(selected_tids)
    if n_tracks < 8:
        raise RuntimeError(f"For få tracks til Tripod BA ({n_tracks} < 8).")

    az_init = np.zeros(n_tracks, dtype=np.float64)
    el_init = np.zeros(n_tracks, dtype=np.float64)
    obs_frame_slots: list[int] = []
    obs_track_slots: list[int] = []
    obs_uv_list: list[tuple[float, float]] = []

    for ti, tid in enumerate(selected_tids):
        rays_acc = np.zeros(3, dtype=np.float64)
        cnt = 0
        for f, uv in tracks[tid].items():
            if f not in frame_to_slot:
                continue
            r_cam = unproject_pixels(np.array([uv], dtype=np.float64), fx0, cx, cy, 0.0)[0]
            r_anc = R_init[f].T @ r_cam
            rays_acc += r_anc
            cnt += 1
            obs_frame_slots.append(frame_to_slot[f])
            obs_track_slots.append(ti)
            obs_uv_list.append(uv)
        r_mean = rays_acc / max(1e-9, np.linalg.norm(rays_acc))
        az_init[ti] = math.atan2(r_mean[0], r_mean[2])
        el_init[ti] = math.asin(max(-0.999, min(0.999, r_mean[1])))

    obs_f = np.array(obs_frame_slots, dtype=np.int32)
    obs_t = np.array(obs_track_slots, dtype=np.int32)
    obs_uv = np.array(obs_uv_list, dtype=np.float64)
    n_obs = len(obs_uv)

    # Map non-anchor frame slots to optimization indices
    non_anc_slots = [s for s in range(n_frames) if s != anc_slot]
    slot_to_opt = {s: idx for idx, s in enumerate(non_anc_slots)}
    n_rot_frames = len(non_anc_slots)

    # Parameter vector layout:
    # [0] = fx (always in vector; tight bounds if refine_focal=False)
    # [1] = k1 (always in vector; tight bounds if refine_k1=False)
    # [2 : 2 + 3*n_rot_frames] = Rodrigues rotation vectors for non-anchor frames
    # [2 + 3*n_rot_frames : ...] = (az, el) pairs for each track
    p_rot_off = 2
    p_trk_off = 2 + 3 * n_rot_frames
    n_params = p_trk_off + 2 * n_tracks

    x0 = np.zeros(n_params, dtype=np.float64)
    lb = np.full(n_params, -np.inf, dtype=np.float64)
    ub = np.full(n_params, np.inf, dtype=np.float64)

    x0[0] = fx0
    lb[0] = fx_min if refine_focal else fx0 - 1e-3
    ub[0] = fx_max if refine_focal else fx0 + 1e-3
    x0[1] = 0.0
    k1_lim = max(1e-5, abs(float(k1_bound)))
    lb[1] = -k1_lim if refine_k1 else -1e-6
    ub[1] = k1_lim if refine_k1 else 1e-6

    for s, oi in slot_to_opt.items():
        rvec = mat_to_rodrigues(R_init[frames[s]])
        x0[p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = rvec
        lb[p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = -math.pi
        ub[p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = math.pi

    for ti in range(n_tracks):
        x0[p_trk_off + 2 * ti] = az_init[ti]
        x0[p_trk_off + 2 * ti + 1] = el_init[ti]
        lb[p_trk_off + 2 * ti] = -math.pi
        ub[p_trk_off + 2 * ti] = math.pi
        lb[p_trk_off + 2 * ti + 1] = -math.pi * 0.49
        ub[p_trk_off + 2 * ti + 1] = math.pi * 0.49

    # Build sparse Jacobian pattern for fast TRF solver (2*n_obs reprojection + 3*(n_frames-2) 2nd-order rotation smoothness)
    n_smooth = max(0, n_frames - 2) if smoothness_weight > 1e-4 else 0
    jac_sp = lil_matrix((2 * n_obs + 3 * n_smooth, n_params), dtype=int)
    for k in range(n_obs):
        r0 = 2 * k
        if refine_focal:
            jac_sp[r0 : r0 + 2, 0] = 1
        if refine_k1:
            jac_sp[r0 : r0 + 2, 1] = 1
        fs = int(obs_f[k])
        if fs in slot_to_opt:
            oi = slot_to_opt[fs]
            jac_sp[r0 : r0 + 2, p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = 1
        ti = int(obs_t[k])
        jac_sp[r0 : r0 + 2, p_trk_off + 2 * ti : p_trk_off + 2 * ti + 2] = 1

    for si in range(n_smooth):
        r0 = 2 * n_obs + 3 * si
        for fs in (si, si + 1, si + 2):
            if fs in slot_to_opt:
                oi = slot_to_opt[fs]
                jac_sp[r0 : r0 + 3, p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = 1

    def _unpack_rvecs(x: np.ndarray) -> np.ndarray:
        rv = np.zeros((n_frames, 3), dtype=np.float64)
        for s, oi in slot_to_opt.items():
            rv[s] = x[p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3]
        return rv

    def _unpack_rotations(x: np.ndarray) -> np.ndarray:
        Rs = np.empty((n_frames, 3, 3), dtype=np.float64)
        Rs[anc_slot] = np.eye(3, dtype=np.float64)
        for s, oi in slot_to_opt.items():
            Rs[s] = rodrigues_to_mat(x[p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3])
        return Rs

    def _residuals(x: np.ndarray) -> np.ndarray:
        fx_v = x[0]
        k1_v = x[1]
        Rs = _unpack_rotations(x)
        az = x[p_trk_off::2]
        el = x[p_trk_off + 1 :: 2]
        cos_el = np.cos(el)
        rays = np.stack([np.sin(az) * cos_el, np.sin(el), np.cos(az) * cos_el], axis=1)

        R_obs = Rs[obs_f]
        ray_obs = rays[obs_t]
        p_cam = np.einsum("nij,nj->ni", R_obs, ray_obs)
        z = np.maximum(0.05, p_cam[:, 2])
        xn = p_cam[:, 0] / z
        yn = p_cam[:, 1] / z
        rad = 1.0 + k1_v * (xn * xn + yn * yn)
        u_pred = cx + fx_v * xn * rad
        v_pred = cy + fx_v * yn * rad
        res = np.empty(2 * n_obs + 3 * n_smooth, dtype=np.float64)
        res[0 : 2 * n_obs : 2] = u_pred - obs_uv[:, 0]
        res[1 : 2 * n_obs : 2] = v_pred - obs_uv[:, 1]
        if n_smooth > 0:
            rv = _unpack_rvecs(x)
            # Mild 2nd-order angular acceleration penalty (rad/frame^2 * weight -> ~px scale)
            acc = (rv[2:] - 2.0 * rv[1:-1] + rv[:-2]) * float(smoothness_weight)
            res[2 * n_obs :] = acc.reshape(-1)
        return res

    # Pass 1: robust Huber optimization
    sol1 = least_squares(
        _residuals,
        x0,
        bounds=(lb, ub),
        jac_sparsity=jac_sp,
        method="trf",
        loss="huber",
        f_scale=float(huber_f_scale),
        max_nfev=80,
        x_scale="jac",
    )

    # Reject outlier observations (> inlier_thresh_px) and polish Pass 2
    r1 = _residuals(sol1.x)[: 2 * n_obs].reshape(-1, 2)
    err1 = np.linalg.norm(r1, axis=1)
    inlier_mask = err1 <= float(inlier_thresh_px)
    # Guarantee every frame retains at least its 8 best observations so no frame becomes unconstrained
    for s in range(n_frames):
        s_idx = np.nonzero(obs_f == s)[0]
        if len(s_idx) > 0 and int(inlier_mask[s_idx].sum()) < min(8, len(s_idx)):
            best_k = s_idx[np.argsort(err1[s_idx])[: min(8, len(s_idx))]]
            inlier_mask[best_k] = True

    if int(inlier_mask.sum()) >= max(20, int(0.45 * n_obs)) and not np.all(inlier_mask):
        obs_f_in = obs_f[inlier_mask]
        obs_t_in = obs_t[inlier_mask]
        obs_uv_in = obs_uv[inlier_mask]
        n_in = len(obs_uv_in)
        jac_sp2 = lil_matrix((2 * n_in + 3 * n_smooth, n_params), dtype=int)
        for k in range(n_in):
            r0 = 2 * k
            if refine_focal:
                jac_sp2[r0 : r0 + 2, 0] = 1
            if refine_k1:
                jac_sp2[r0 : r0 + 2, 1] = 1
            fs = int(obs_f_in[k])
            if fs in slot_to_opt:
                oi = slot_to_opt[fs]
                jac_sp2[r0 : r0 + 2, p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = 1
            ti = int(obs_t_in[k])
            jac_sp2[r0 : r0 + 2, p_trk_off + 2 * ti : p_trk_off + 2 * ti + 2] = 1
        for si in range(n_smooth):
            r0 = 2 * n_in + 3 * si
            for fs in (si, si + 1, si + 2):
                if fs in slot_to_opt:
                    oi = slot_to_opt[fs]
                    jac_sp2[r0 : r0 + 3, p_rot_off + 3 * oi : p_rot_off + 3 * oi + 3] = 1

        def _residuals2(x: np.ndarray) -> np.ndarray:
            fx_v, k1_v = x[0], x[1]
            Rs = _unpack_rotations(x)
            az = x[p_trk_off::2]
            el = x[p_trk_off + 1 :: 2]
            cos_el = np.cos(el)
            rays = np.stack([np.sin(az) * cos_el, np.sin(el), np.cos(az) * cos_el], axis=1)
            p_cam = np.einsum("nij,nj->ni", Rs[obs_f_in], rays[obs_t_in])
            z = np.maximum(0.05, p_cam[:, 2])
            xn, yn = p_cam[:, 0] / z, p_cam[:, 1] / z
            rad = 1.0 + k1_v * (xn * xn + yn * yn)
            res = np.empty(2 * n_in + 3 * n_smooth, dtype=np.float64)
            res[0 : 2 * n_in : 2] = cx + fx_v * xn * rad - obs_uv_in[:, 0]
            res[1 : 2 * n_in : 2] = cy + fx_v * yn * rad - obs_uv_in[:, 1]
            if n_smooth > 0:
                rv = _unpack_rvecs(x)
                acc = (rv[2:] - 2.0 * rv[1:-1] + rv[:-2]) * float(smoothness_weight)
                res[2 * n_in :] = acc.reshape(-1)
            return res

        sol = least_squares(
            _residuals2,
            sol1.x,
            bounds=(lb, ub),
            jac_sparsity=jac_sp2,
            method="trf",
            loss="soft_l1",
            f_scale=1.0,
            max_nfev=80,
            x_scale="jac",
        )
        final_res = _residuals2(sol.x)[: 2 * n_in].reshape(-1, 2)
        final_f = obs_f_in
    else:
        sol = sol1
        final_res = r1
        final_f = obs_f

    fx_opt = float(sol.x[0])
    k1_opt = float(sol.x[1])
    Rs_opt = _unpack_rotations(sol.x)

    errs = np.linalg.norm(final_res, axis=1)
    rms_px = float(np.sqrt(np.mean(errs * errs)))
    mean_px = float(np.mean(errs))
    p95_px = float(np.percentile(errs, 95))

    per_frame_err: dict[int, float] = {}
    for s, f in enumerate(frames):
        m = final_f == s
        per_frame_err[f] = round(float(np.sqrt(np.mean(errs[m] ** 2))), 3) if np.any(m) else 0.0

    rotations_by_frame = {frames[s]: Rs_opt[s] for s in range(n_frames)}
    rotations_by_frame, smoothed_frames = smooth_rotation_outliers_slerp(
        frames, rotations_by_frame, per_frame_err, rms_thresh_px=3.2
    )

    return {
        "ok": True,
        "focalPx": round(fx_opt, 3),
        "focalMmEq": round(focal_px_to_mm(fx_opt, width, height), 3),
        "k1": round(k1_opt, 6),
        "reprojectionRmsPx": round(rms_px, 4),
        "reprojectionMeanPx": round(mean_px, 4),
        "reprojectionP95Px": round(p95_px, 4),
        "numTracksUsed": n_tracks,
        "numInlierObs": int(len(errs)),
        "numTotalObs": int(n_obs),
        "inlierRatio": round(float(len(errs) / max(1, n_obs)), 4),
        "perFrameRmsPx": per_frame_err,
        "slerpSmoothedFrames": smoothed_frames,
        "rotationsAnchorToCam": rotations_by_frame,
    }


# ---------------- Two-Segment Camera Solve & Wireframe QA-Gate 1 ----------------

def refine_midground_anchor_lock(
    frames_dir: Path,
    frames_b: list[int],
    rotations_world: dict[int, np.ndarray],
    cam_pos: np.ndarray,
    *,
    fx: float,
    width: int,
    height: int,
    k1: float = 0.0,
    ref_frame: int,
    ref_uv: tuple[float, float],
    anchor_y_m: float,
    smooth_sigma_frames: float = 2.0,
    border_margin_px: float = 18.0,
) -> tuple[dict[int, np.ndarray], dict[str, Any]]:
    """Lock fast-pan midground depth planes tightly to a real high-contrast scene anchor (e.g. streetlamp).

    Eliminates residual 5-15 px handheld lift/pan drift between midground structures (10-20 m) and
    distant horizon features during motion-blurred whip-pans by applying a smooth, low-frequency
    sub-degree camera orientation correction (Gaussian-smoothed so 2nd-order acceleration stays tiny).
    Border-clipped horizontal centroids (`u < border_margin_px`) interpolate `du` from unclipped
    neighbors while retaining exact vertical `dv` locking.
    """
    cx, cy = width * 0.5, height * 0.5
    if ref_frame not in rotations_world:
        return rotations_world, {"applied": False}

    # Exact 3D world coordinate of anchor on Y = anchor_y_m from reference frame
    R_ref = rotations_world[ref_frame]
    ray_w = R_ref.T @ unproject_pixels(np.array([[ref_uv[0], ref_uv[1]]], dtype=np.float64), fx, cx, cy, k1)[0]
    if abs(ray_w[1]) < 1e-5:
        return rotations_world, {"applied": False}
    P_anc = cam_pos + ((float(anchor_y_m) - cam_pos[1]) / ray_w[1]) * ray_w

    def _find_bright_anchor(img_gray: np.ndarray, pu: float, pv: float, rx: int = 55, ry: int = 65) -> tuple[float, float, bool] | None:
        x0, x1 = max(0, int(pu - rx)), min(width, int(pu + rx))
        y0, y1 = max(0, int(pv - ry)), min(height, int(pv + ry))
        if x1 <= x0 + 4 or y1 <= y0 + 4:
            return None
        roi = img_gray[y0:y1, x0:x1]
        mx = float(roi.max())
        if mx < 195.0:
            return None
        thr = max(210.0, mx - 26.0)
        bw = (roi >= thr).astype(np.uint8)
        nl, lbl, st, _ = cv2.connectedComponentsWithStats(bw)
        best = None
        best_d = 1e9
        for li in range(1, nl):
            area = int(st[li, cv2.CC_STAT_AREA])
            if area < 12:
                continue
            bx, by, bw_w, bh_h = int(st[li, 0]), int(st[li, 1]), int(st[li, 2]), int(st[li, 3])
            sub_m = (lbl[by : by + bh_h, bx : bx + bw_w] == li)
            wts = np.maximum(1.0, roi[by : by + bh_h, bx : bx + bw_w].astype(np.float64) - (thr - 5.0)) * sub_m
            yy, xx = np.mgrid[by : by + bh_h, bx : bx + bw_w]
            ws = float(wts.sum())
            if ws <= 1e-6:
                continue
            cu = x0 + float((xx * wts).sum() / ws)
            cv_ = y0 + float((yy * wts).sum() / ws)
            d = math.hypot(cu - pu, cv_ - pv)
            if d < best_d:
                best_d = d
                clipped_x = (x0 + bx <= 2) or (x0 + bx + bw_w >= width - 2) or (cu < border_margin_px) or (cu > width - border_margin_px)
                best = (cu, cv_, clipped_x)
        return best

    n = len(frames_b)
    du_raw = np.full(n, np.nan, dtype=np.float64)
    dv_raw = np.full(n, np.nan, dtype=np.float64)
    valid_u = np.zeros(n, dtype=bool)
    valid_v = np.zeros(n, dtype=bool)

    for idx, f in enumerate(frames_b):
        im_g = cv2.imread(str(frames_dir / f"frame_{f:04d}.png"), cv2.IMREAD_GRAYSCALE)
        if im_g is None:
            continue
        uv_p, val = project_world_points(P_anc.reshape(1, 3), rotations_world[f], cam_pos, fx, cx, cy, k1)
        if not val[0]:
            continue
        found = _find_bright_anchor(im_g, uv_p[0, 0], uv_p[0, 1])
        if found is None:
            continue
        obs_u, obs_v, clipped_x = found
        # Reject wild jumps (> 38 px) as non-anchor distractors
        if math.hypot(obs_u - uv_p[0, 0], obs_v - uv_p[0, 1]) > 38.0:
            continue
        dv_raw[idx] = obs_v - uv_p[0, 1]
        valid_v[idx] = True
        if not clipped_x:
            du_raw[idx] = obs_u - uv_p[0, 0]
            valid_u[idx] = True

    if int(valid_v.sum()) < 8 or int(valid_u.sum()) < 8:
        return rotations_world, {"applied": False, "reason": "insufficient_anchor_obs"}

    xs = np.arange(n, dtype=np.float64)
    du_interp = np.interp(xs, xs[valid_u], du_raw[valid_u])
    dv_interp = np.interp(xs, xs[valid_v], dv_raw[valid_v])

    # Smooth residual curves so camera motion stays fluid with zero sudden jolts
    if smooth_sigma_frames > 0.2:
        from scipy.ndimage import gaussian_filter1d
        du_sm = gaussian_filter1d(du_interp, sigma=float(smooth_sigma_frames), mode="nearest")
        dv_sm = gaussian_filter1d(dv_interp, sigma=float(smooth_sigma_frames), mode="nearest")
    else:
        du_sm, dv_sm = du_interp, dv_interp

    # Keep exact zero offset at ref_frame so settled hero framing stays pixel-identical
    ref_slot = frames_b.index(ref_frame)
    du_sm = du_sm - du_sm[ref_slot]
    dv_sm = dv_sm - dv_sm[ref_slot]

    # Apply tiny camera-frame rotation delta dR (OpenCV cam coords: +X right, +Y down, +Z fwd):
    # Moving image projection by (+du, +dv) corresponds to rotating camera coords by
    # ry = +atan2(du, fx) around Y_cv (Wait: p_cam_new = R_delta @ p_cam -> x' = x + ry*z -> u' = u + fx*ry)
    # and rx = -atan2(dv, fx) around X_cv (y' = y - rx*z -> v' = v - fx*rx => rx = -dv/fx).
    refined: dict[int, np.ndarray] = {}
    for idx, f in enumerate(frames_b):
        ry = math.atan2(float(du_sm[idx]), fx)
        rx = -math.atan2(float(dv_sm[idx]), fx)
        dR = rodrigues_to_mat(np.array([rx, ry, 0.0], dtype=np.float64))
        refined[f] = polar_so3(dR @ rotations_world[f])

    return refined, {
        "applied": True,
        "anchorWorld3d": [round(float(v), 4) for v in P_anc],
        "obsCountV": int(valid_v.sum()),
        "obsCountU": int(valid_u.sum()),
        "maxCorrDuPx": round(float(np.max(np.abs(du_sm))), 2),
        "maxCorrDvPx": round(float(np.max(np.abs(dv_sm))), 2),
    }


def solve_two_segment_camera(
    frames_dir: str | Path,
    out_dir: str | Path,
    *,
    seg_a_range: tuple[int, int],
    seg_b_range: tuple[int, int],
    seg_b_anchor_frame: int | None = None,
    fg_alpha_dir: str | Path | None = None,
    init_focal_mm: float = 25.0,
    seg_a_vp_norm: tuple[float, float] = (0.145, 0.745),
    seg_a_roll_deg: float = -3.0,
    seg_a_cam_pos: tuple[float, float, float] = (0.20, 0.0, 0.13),
    seg_b_vp_norm: tuple[float, float] = (0.395, 0.545),
    seg_b_roll_deg: float = 0.0,
    seg_b_cam_pos: tuple[float, float, float] = (0.20, 0.0, 1.62),
    refine_focal: bool = True,
    refine_k1: bool = True,
    midground_anchor_lock: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Solve full two-segment VFX camera (Segment A static low-angle + Segment B backward-tracked tripod)."""
    fdir = Path(frames_dir).expanduser().resolve()
    odir = Path(out_dir).expanduser().resolve()
    odir.mkdir(parents=True, exist_ok=True)
    solve_p = odir / "camera_solve.json"

    first_im = cv2.imread(str(fdir / f"frame_{seg_b_range[1]:04d}.png"), cv2.IMREAD_COLOR)
    if first_im is None:
        raise FileNotFoundError(f"Frame {seg_b_range[1]} mangler i {fdir}")
    H, W = first_im.shape[:2]
    anchor_b = int(seg_b_range[1]) if seg_b_anchor_frame is None else int(seg_b_anchor_frame)

    cfg_hash_payload = {
        "schema": TRACK_SCHEMA_VERSION,
        "framesDir": str(fdir),
        "W": W,
        "H": H,
        "segA": list(seg_a_range),
        "segB": list(seg_b_range),
        "anchorB": anchor_b,
        "initFocalMm": init_focal_mm,
        "segAVp": list(seg_a_vp_norm),
        "segARoll": seg_a_roll_deg,
        "segACamPos": list(seg_a_cam_pos),
        "segBVp": list(seg_b_vp_norm),
        "segBRoll": seg_b_roll_deg,
        "segBCamPos": list(seg_b_cam_pos),
        "refineFocal": bool(refine_focal),
        "refineK1": bool(refine_k1),
        "midgroundAnchorLock": midground_anchor_lock,
        "hasFgDir": bool(fg_alpha_dir),
    }
    cache_key = hashlib.sha256(json.dumps(cfg_hash_payload, sort_keys=True).encode("utf-8")).hexdigest()[:24]

    if not force and solve_p.is_file():
        try:
            cached = json.loads(solve_p.read_text(encoding="utf-8"))
            if cached.get("cacheKey") == cache_key and cached.get("ok"):
                cached["cacheHit"] = True
                return cached
        except Exception:
            pass

    # 1. Backward KLT tracking for Segment B (anchor -> seg_b_start)
    trk_b = track_segment_backward(
        fdir,
        seg_b_range[0],
        seg_b_range[1],
        anchor_frame=anchor_b,
        fg_alpha_dir=fg_alpha_dir,
    )

    # 2. Rotation-first Tripod Bundle Adjustment on Segment B
    frames_b = list(range(int(seg_b_range[0]), int(seg_b_range[1]) + 1))
    ba_b = solve_tripod_rotation_ba(
        W,
        H,
        frames_b,
        anchor_b,
        trk_b["tracks"],
        init_focal_mm=init_focal_mm,
        refine_focal=refine_focal,
        refine_k1=refine_k1,
        pair_homographies=trk_b["pairHomographies"],
    )

    fx = float(ba_b["focalPx"])
    k1 = float(ba_b["k1"])

    # 3. Anchor Segment B into Blender World (Z=0 ground plane, +Y toward vanishing point)
    R_cw_b_anchor = build_world_camera_matrix_cv(
        (seg_b_vp_norm[0] * W, seg_b_vp_norm[1] * H),
        W,
        H,
        fx,
        k1=k1,
        roll_deg=seg_b_roll_deg,
    )
    pos_b = np.array(seg_b_cam_pos, dtype=np.float64)

    # 4. Anchor Segment A (static low-angle frog perspective, shared focal length & k1)
    R_cw_a = build_world_camera_matrix_cv(
        (seg_a_vp_norm[0] * W, seg_a_vp_norm[1] * H),
        W,
        H,
        fx,
        k1=k1,
        roll_deg=seg_a_roll_deg,
    )
    pos_a = np.array(seg_a_cam_pos, dtype=np.float64)

    # Assemble per-frame camera poses (active=False during transition)
    poses: dict[str, dict[str, Any]] = {}
    for f in range(int(seg_a_range[0]), int(seg_a_range[1]) + 1):
        M_bl = cv_pose_to_blender_matrix_world(R_cw_a, pos_a)
        poses[str(f)] = {
            "segment": "A",
            "active": True,
            "camPosWorld": [round(float(v), 5) for v in pos_a],
            "R_cw": [[round(float(v), 7) for v in row] for row in R_cw_a],
            "blenderMatrixWorld": [[round(float(v), 7) for v in row] for row in M_bl],
        }

    seg_b_rot_world: dict[int, np.ndarray] = {}
    for f in frames_b:
        R_ca = ba_b["rotationsAnchorToCam"][f]
        seg_b_rot_world[f] = polar_so3(R_ca @ R_cw_b_anchor)

    anchor_lock_meta: dict[str, Any] = {"applied": False}
    if midground_anchor_lock and midground_anchor_lock.get("enabled", True):
        seg_b_rot_world, anchor_lock_meta = refine_midground_anchor_lock(
            fdir,
            frames_b,
            seg_b_rot_world,
            pos_b,
            fx=fx,
            width=W,
            height=H,
            k1=k1,
            ref_frame=int(midground_anchor_lock.get("ref_frame", anchor_b)),
            ref_uv=(float(midground_anchor_lock["ref_uv"][0]), float(midground_anchor_lock["ref_uv"][1])),
            anchor_y_m=float(midground_anchor_lock.get("anchor_y_m", 13.73)),
            smooth_sigma_frames=float(midground_anchor_lock.get("smooth_sigma_frames", 2.0)),
        )

    for f in frames_b:
        R_cw_f = seg_b_rot_world[f]
        M_bl = cv_pose_to_blender_matrix_world(R_cw_f, pos_b)
        poses[str(f)] = {
            "segment": "B",
            "active": True,
            "camPosWorld": [round(float(v), 5) for v in pos_b],
            "R_cw": [[round(float(v), 7) for v in row] for row in R_cw_f],
            "blenderMatrixWorld": [[round(float(v), 7) for v in row] for row in M_bl],
        }

    # Store compact per-frame 2D track visualization coordinates for QA overlay
    tracks_by_frame: dict[str, list[list[float]]] = {}
    for obs in trk_b["tracks"].values():
        for f, (u, v) in obs.items():
            tracks_by_frame.setdefault(str(f), []).append([round(u, 1), round(v, 1)])

    result = {
        "ok": True,
        "schemaVersion": TRACK_SCHEMA_VERSION,
        "cacheKey": cache_key,
        "cacheHit": False,
        "width": W,
        "height": H,
        "sensorLongMm": 36.0,
        "focalPx": ba_b["focalPx"],
        "focalMmEq": ba_b["focalMmEq"],
        "k1": ba_b["k1"],
        "segARange": [int(seg_a_range[0]), int(seg_a_range[1])],
        "segBRange": [int(seg_b_range[0]), int(seg_b_range[1])],
        "segBAnchorFrame": anchor_b,
        "segmentBMetrics": {
            "reprojectionRmsPx": ba_b["reprojectionRmsPx"],
            "reprojectionMeanPx": ba_b["reprojectionMeanPx"],
            "reprojectionP95Px": ba_b["reprojectionP95Px"],
            "numTracksUsed": ba_b["numTracksUsed"],
            "numInlierObs": ba_b["numInlierObs"],
            "numTotalObs": ba_b["numTotalObs"],
            "inlierRatio": ba_b["inlierRatio"],
            "perFrameRmsPx": ba_b["perFrameRmsPx"],
            "slerpSmoothedFrames": ba_b.get("slerpSmoothedFrames", []),
            "midgroundAnchorLock": anchor_lock_meta,
        },
        "poses": poses,
        "tracksOverlay": tracks_by_frame,
    }
    atomic_write_json(solve_p, result)
    return result


def render_wireframe_qa_preview(
    frames_dir: str | Path,
    camera_solve: dict[str, Any],
    out_video_path: str | Path,
    out_sheet_path: str | Path,
    *,
    box_center_x: float = 2.6,
    box_distance_y: float = 16.0,
    box_width: float = 4.6,
    box_depth: float = 0.85,
    box_height: float = 2.9,
    fps: float = 24.0,
    total_frames: int = 197,
    fg_alpha_dir: str | Path | None = None,
    sheet_frames: list[int] | None = None,
) -> dict[str, Any]:
    """Render QA-Gate 1 wireframe-box + ground-grid preview MP4 and contact sheet across Segment A & B."""
    fdir = Path(frames_dir).expanduser().resolve()
    vid_p = Path(out_video_path).expanduser().resolve()
    sheet_p = Path(out_sheet_path).expanduser().resolve()
    vid_p.parent.mkdir(parents=True, exist_ok=True)
    sheet_p.parent.mkdir(parents=True, exist_ok=True)
    fg_dir = Path(fg_alpha_dir).expanduser().resolve() if fg_alpha_dir else None

    W = int(camera_solve["width"])
    H = int(camera_solve["height"])
    cx, cy = W * 0.5, H * 0.5
    fx = float(camera_solve["focalPx"])
    k1 = float(camera_solve["k1"])
    poses = camera_solve["poses"]
    tracks_ov = camera_solve.get("tracksOverlay") or {}
    rms_all = float((camera_solve.get("segmentBMetrics") or {}).get("reprojectionRmsPx", 0.0))

    # 3D wireframe box corners (Z = 0 on ground -> Z = box_height)
    x0, x1 = box_center_x - box_width * 0.5, box_center_x + box_width * 0.5
    y0, y1 = box_distance_y - box_depth * 0.5, box_distance_y + box_depth * 0.5
    z0, z1 = 0.0, box_height
    corners = np.array(
        [
            [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
            [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
        ],
        dtype=np.float64,
    )
    box_edges = [
        (0, 1), (1, 2), (2, 3), (3, 0),
        (4, 5), (5, 6), (6, 7), (7, 4),
        (0, 4), (1, 5), (2, 6), (3, 7),
        (0, 5), (1, 4),  # Front face X cross so text plane is crystal clear
    ]

    # Ground grid around the box & along the cobblestone/asphalt corridor
    grid_lines: list[tuple[np.ndarray, np.ndarray]] = []
    for gx in np.linspace(box_center_x - 3.5, box_center_x + 3.5, 8):
        grid_lines.append((np.array([gx, max(3.0, box_distance_y - 10.0), 0.0]), np.array([gx, box_distance_y + 10.0, 0.0])))
    for gy in np.linspace(max(4.0, box_distance_y - 10.0), box_distance_y + 10.0, 11):
        grid_lines.append((np.array([box_center_x - 3.5, gy, 0.0]), np.array([box_center_x + 3.5, gy, 0.0])))
    # Lamp-post reference line at X=0 (cobblestone centerline)
    pole_line = (np.array([0.0, 4.0, 0.0]), np.array([0.0, 35.0, 0.0]))

    # Stream rendered preview frames directly into FFmpeg (zero disk bloat)
    pw, ph = 540, 960
    ff_cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{pw}x{ph}", "-r", f"{fps:.6g}", "-i", "-",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(vid_p),
    ]
    ff = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)

    sheet_targets = set(sheet_frames or [12, 32, 46, 114, 124, 140, 168, 190])
    sheet_tiles: list[tuple[int, np.ndarray]] = []
    seg_a_vis_stats: list[dict[str, Any]] = []

    try:
        for f in range(total_frames):
            img = cv2.imread(str(fdir / f"frame_{f:04d}.png"), cv2.IMREAD_COLOR)
            if img is None:
                continue
            pinfo = poses.get(str(f))
            ov = img.copy()

            if pinfo and pinfo.get("active"):
                R_cw = np.array(pinfo["R_cw"], dtype=np.float64)
                cam_pos = np.array(pinfo["camPosWorld"], dtype=np.float64)
                seg = pinfo["segment"]

                # Draw ground plane grid (cyan-green)
                for p_a, p_b in grid_lines:
                    uv, val = project_world_points(np.stack([p_a, p_b]), R_cw, cam_pos, fx, cx, cy, k1)
                    if val[0] and val[1]:
                        cv2.line(ov, tuple(np.round(uv[0]).astype(int)), tuple(np.round(uv[1]).astype(int)), (140, 220, 120), 1, cv2.LINE_AA)

                # Draw cobblestone / lamp-post reference line at X=0 (amber dashed)
                uv_p, val_p = project_world_points(np.stack(pole_line), R_cw, cam_pos, fx, cx, cy, k1)
                if val_p[0] and val_p[1]:
                    cv2.line(ov, tuple(np.round(uv_p[0]).astype(int)), tuple(np.round(uv_p[1]).astype(int)), (0, 180, 255), 2, cv2.LINE_AA)

                # Draw 3D wireframe box (bright yellow-cyan, crisp 3px lines)
                c_uv, c_val = project_world_points(corners, R_cw, cam_pos, fx, cx, cy, k1)
                for i0, i1 in box_edges:
                    if c_val[i0] and c_val[i1]:
                        col = (0, 255, 255) if (i0 < 4 and i1 < 4) else (255, 230, 0)
                        thick = 3 if i0 in (0, 1, 4, 5) and i1 in (0, 1, 4, 5) else 2
                        cv2.line(ov, tuple(np.round(c_uv[i0]).astype(int)), tuple(np.round(c_uv[i1]).astype(int)), col, thick, cv2.LINE_AA)

                # Label "2026" bounding box center on front face
                if np.all(c_val[:2]) and np.all(c_val[4:6]):
                    f_ctr = np.mean(c_uv[[0, 1, 4, 5]], axis=0).astype(int)
                    cv2.putText(ov, "2026 BOX", (int(f_ctr[0]) - 60, int(f_ctr[1])), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 255, 255), 2, cv2.LINE_AA)

                # Composite foreground occlusion over wireframe when alpha mask exists (checks Segment A visibility!)
                if fg_dir is not None:
                    ap = fg_dir / f"alpha_{f:04d}.png"
                    if ap.is_file():
                        a = cv2.imread(str(ap), cv2.IMREAD_GRAYSCALE)
                        if a is not None:
                            if a.shape != (H, W):
                                a = cv2.resize(a, (W, H), interpolation=cv2.INTER_LINEAR)
                            af = (a.astype(np.float32) / 255.0)[:, :, None]
                            # Semi-occlude wireframe behind person (keep 15% ghost so user can inspect alignment)
                            ov = np.clip(ov.astype(np.float32) * (1.0 - 0.85 * af) + img.astype(np.float32) * (0.85 * af), 0, 255).astype(np.uint8)

                            # Measure how much of the front-face box is unoccluded in Segment A
                            if seg == "A" and np.all(c_val[[0, 1, 4, 5]]):
                                poly = np.round(c_uv[[0, 1, 5, 4]]).astype(np.int32)
                                box_m = np.zeros((H, W), dtype=np.uint8)
                                cv2.fillConvexPoly(box_m, poly, 255)
                                box_px = int((box_m > 0).sum())
                                if box_px > 0:
                                    vis_px = int(((box_m > 0) & (a < 128)).sum())
                                    seg_a_vis_stats.append({"frame": f, "unoccludedRatio": round(vis_px / box_px, 4)})

                # Draw tracked 2D feature points (small green crosses)
                for u, v in tracks_ov.get(str(f), []):
                    cv2.drawMarker(ov, (int(round(u)), int(round(v))), (60, 255, 90), cv2.MARKER_CROSS, 8, 1)

                hud = f"f{f:03d} ({f/fps:.2f}s) SEG {seg} | f={camera_solve['focalMmEq']:.1f}mm k1={k1:+.4f} | RMS={rms_all:.2f}px"
            else:
                hud = f"f{f:03d} ({f/fps:.2f}s) TRANSITION (3D SUPPRESSED)"

            cv2.rectangle(ov, (0, 0), (W, 56), (0, 0, 0), -1)
            cv2.putText(ov, hud, (18, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.82, (255, 240, 80), 2, cv2.LINE_AA)

            small = cv2.resize(ov, (pw, ph), interpolation=cv2.INTER_AREA)
            assert ff.stdin is not None
            ff.stdin.write(small.tobytes())

            if f in sheet_targets:
                sheet_tiles.append((f, cv2.resize(ov, (270, 480), interpolation=cv2.INTER_AREA)))
    finally:
        if ff.stdin is not None:
            ff.stdin.close()
        rc = ff.wait(timeout=120)
        if rc != 0:
            raise RuntimeError(f"FFmpeg wireframe preview encode fejlede (rc={rc})")

    # Assemble 4x2 contact sheet for visual inspection
    if sheet_tiles:
        cols = min(4, len(sheet_tiles))
        rows = (len(sheet_tiles) + cols - 1) // cols
        th, tw = sheet_tiles[0][1].shape[:2]
        sheet = np.zeros((rows * th, cols * tw, 3), dtype=np.uint8)
        for k, (_, tile) in enumerate(sheet_tiles):
            r, c = divmod(k, cols)
            sheet[r * th : (r + 1) * th, c * tw : (c + 1) * tw] = tile
        cv2.imwrite(str(sheet_p), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])

    return {
        "ok": True,
        "previewVideoPath": str(vid_p),
        "contactSheetPath": str(sheet_p),
        "boxPlacement": {
            "centerX": box_center_x,
            "distanceY": box_distance_y,
            "width": box_width,
            "depth": box_depth,
            "height": box_height,
        },
        "segAVisibilityMean": round(float(np.mean([s["unoccludedRatio"] for s in seg_a_vis_stats])), 4) if seg_a_vis_stats else None,
        "segAVisibilitySamples": seg_a_vis_stats[:12],
    }
