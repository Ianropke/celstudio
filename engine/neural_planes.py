"""CelStudio v11 neural subject-plane workers (BiRefNet-V2_lite FP16 matting + LaMa ONNX inpaint).

This module is executed ONLY inside short-lived, isolated sub-processes:

    python -m engine.neural_planes matting --jobs jobs.json --out result.json
    python -m engine.neural_planes inpaint --jobs jobs.json --out result.json

Each phase loads exactly one ONNX model, processes every job, writes results to the
content-addressed disk cache, prints telemetry and exits, so the OS reclaims all memory
before Chrome CDP / Metal / FFmpeg start. The parent never imports onnxruntime.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

BIREFNET_MODEL_NAME = "ZhengPeng7/BiRefNet-V2_lite-DIS5K onnx/model_fp16.onnx"
BIREFNET_FILE = "birefnet_v2_lite_dis5k_fp16.onnx"
BIREFNET_SIZE = 1024
LAMA_MODEL_NAME = "Carve/LaMa-ONNX lama_fp32.onnx (opset 17)"
LAMA_FILE = "lama_fp32.onnx"
LAMA_SIZE = 512

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def models_dir() -> Path:
    env = os.environ.get("CELSTUDIO_MODELS_DIR")
    cands = [Path(env) if env else None, Path(__file__).resolve().parent.parent / "models", Path.home() / "CelStudio" / "models"]
    for c in cands:
        if c is not None and (c / "onnx").is_dir():
            return c / "onnx"
    return (Path(env) if env else Path.home() / "CelStudio" / "models") / "onnx"


def model_path(kind: str) -> Path:
    return models_dir() / (BIREFNET_FILE if kind == "matting" else LAMA_FILE)


def model_fingerprint(kind: str) -> str | None:
    """Short, cheap model identity (name + byte size + head/tail hash) for cache keys."""
    p = model_path(kind)
    if not p.is_file():
        return None
    st = p.stat()
    h = hashlib.sha256()
    with p.open("rb") as f:
        h.update(f.read(1 << 20))
        f.seek(max(0, st.st_size - (1 << 20)))
        h.update(f.read(1 << 20))
    return f"{p.name}:{st.st_size}:{h.hexdigest()[:16]}"


def _peak_rss_mb() -> float:
    # macOS reports ru_maxrss in bytes
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024.0 * 1024.0), 1)


def _make_session(kind: str):
    import onnxruntime as ort

    mp = model_path(kind)
    if not mp.is_file():
        raise FileNotFoundError(f"ONNX model missing: {mp}")
    # Note: ORT 1.32 CoreML EP introduces a spatial shift on BiRefNet-V2 Swin WindowPartition/Roll ops
    # and is ~10x slower (41-95s vs 7.7s on ARM64 NEON CPU). Default matting to CPU EP with explicit log,
    # while keeping CoreML EP (with static input shapes + disk cache) active for LaMa opset 17 inpainting.
    default_ep = "cpu" if kind == "matting" else "coreml"
    want = os.environ.get("CELSTUDIO_ORT_EP", default_ep).strip().lower()
    cache_dir = models_dir() / "coreml_cache" / kind
    cache_dir.mkdir(parents=True, exist_ok=True)
    so = ort.SessionOptions()
    so.log_severity_level = 3
    so.intra_op_num_threads = max(1, min(4, os.cpu_count() or 4))
    requested: list[Any] = []
    if want != "cpu" and "CoreMLExecutionProvider" in ort.get_available_providers():
        requested.append((
            "CoreMLExecutionProvider",
            {
                "ModelFormat": "MLProgram",
                "MLComputeUnits": "ALL",
                # == COREML_FLAG_ONLY_ALLOW_STATIC_INPUT_SHAPES
                "RequireStaticInputShapes": "1",
                "ModelCacheDirectory": str(cache_dir),
            },
        ))
    requested.append("CPUExecutionProvider")
    t0 = time.perf_counter()
    sess = ort.InferenceSession(str(mp), sess_options=so, providers=requested)
    load_s = time.perf_counter() - t0
    active = sess.get_providers()
    ep = "CoreMLExecutionProvider" if active and active[0] == "CoreMLExecutionProvider" else "CPUExecutionProvider"
    info = {
        "model": BIREFNET_MODEL_NAME if kind == "matting" else LAMA_MODEL_NAME,
        "modelFile": mp.name,
        "modelBytes": mp.stat().st_size,
        "requestedEp": "cpu" if want == "cpu" else "coreml",
        "activeProviders": active,
        "activeEp": ep,
        "epNote": "CPUExecutionProvider selected for BiRefNet-V2 (avoids ORT CoreML EP Swin spatial-shift bug; ~10x faster)" if (kind == "matting" and ep == "CPUExecutionProvider") else None,
        "sessionLoadSec": round(load_s, 3),
        "onnxruntime": ort.__version__,
    }
    if want != "cpu" and ep != "CoreMLExecutionProvider":
        info["fallbackReason"] = "CoreML EP unavailable/rejected -> CPUExecutionProvider"
    print(f"[neural_planes] {kind}: EP={ep} providers={active} load={load_s:.2f}s model={mp.name}", file=sys.stderr, flush=True)
    return sess, info


# ---------------- Matting + Color Decontamination ----------------

def _normalized_blur(rgb: np.ndarray, weight: np.ndarray, radius: float) -> tuple[np.ndarray, np.ndarray]:
    """Gaussian normalized convolution: blur(rgb*w)/blur(w) using Pillow L-mode GaussianBlur."""
    h, w = weight.shape
    small = max(1, int(round(radius / 4.0)))
    sw, sh = max(8, w // small), max(8, h // small)
    r_small = max(0.6, radius / small)

    def _blur(ch: np.ndarray) -> np.ndarray:
        u8 = np.clip(ch * 255.0, 0.0, 255.0).astype(np.uint8)
        im = Image.fromarray(u8, mode="L")
        im = im.resize((sw, sh), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=r_small))
        return np.asarray(im.resize((w, h), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0

    wb = _blur(weight)
    out = np.zeros_like(rgb)
    for c in range(3):
        out[:, :, c] = _blur(rgb[:, :, c] * weight)
    return out / np.maximum(wb, 1e-4)[:, :, None], wb


def decontaminate_foreground(rgb_u8: np.ndarray, alpha: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
    """Estimate clean foreground colors F on soft edge pixels from I = aF + (1-a)B.

    B is estimated by multi-scale normalized convolution from confidently-background pixels and
    F_local from confidently-foreground pixels; on 0.05 < a < 0.95 we solve
    F = (I - (1-a)B) / a and stabilise low-alpha pixels towards F_local.
    """
    img = rgb_u8.astype(np.float32) / 255.0
    a = np.clip(alpha.astype(np.float32), 0.0, 1.0)
    edge = (a > 0.05) & (a < 0.95)
    stats = {"edgePixels": int(edge.sum())}
    if not edge.any():
        return rgb_u8.copy(), stats
    h, w = a.shape
    base_r = max(4.0, min(h, w) * 0.012)
    bg_w = (a < 0.05).astype(np.float32)
    fg_w = (a > 0.95).astype(np.float32)
    B = np.zeros_like(img)
    F_loc = np.zeros_like(img)
    bw_acc = np.zeros((h, w), np.float32)
    fw_acc = np.zeros((h, w), np.float32)
    for k in (1.0, 3.0, 9.0):  # coarse levels fill pixels far from known samples
        Bk, bwk = _normalized_blur(img, bg_w, base_r * k)
        Fk, fwk = _normalized_blur(img, fg_w, base_r * k)
        take_b = (bw_acc < 0.02) & (bwk > 0.002)
        take_f = (fw_acc < 0.02) & (fwk > 0.002)
        B[take_b] = Bk[take_b]
        F_loc[take_f] = Fk[take_f]
        bw_acc = np.maximum(bw_acc, np.where(take_b, bwk, 0))
        fw_acc = np.maximum(fw_acc, np.where(take_f, fwk, 0))
    B[bw_acc < 0.002] = img[bw_acc < 0.002]
    F_loc[fw_acc < 0.002] = img[fw_acc < 0.002]
    a3 = a[:, :, None]
    F_solved = (img - (1.0 - a3) * B) / np.maximum(a3, 0.05)
    F_solved = np.clip(F_solved, 0.0, 1.0)
    wgt = np.clip((a - 0.05) / 0.35, 0.0, 1.0)[:, :, None]
    F_est = wgt * F_solved + (1.0 - wgt) * F_loc
    out = np.where(edge[:, :, None], F_est, img)
    # Interior keeps original pixels exactly
    out = np.where((a >= 0.95)[:, :, None], img, out)
    diff = np.abs(out - img)[edge].mean() * 255.0 if edge.any() else 0.0
    stats["meanEdgeColorShift"] = round(float(diff), 2)
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8), stats


def _run_matting(sess, job: dict[str, Any]) -> dict[str, Any]:
    t0 = time.perf_counter()
    plate = Image.open(job["plate"]).convert("RGB")
    w, h = plate.size
    inp = plate.resize((BIREFNET_SIZE, BIREFNET_SIZE), Image.Resampling.BILINEAR)
    x = (np.asarray(inp, dtype=np.float32) / 255.0 - _IMAGENET_MEAN) / _IMAGENET_STD
    x = np.ascontiguousarray(x.transpose(2, 0, 1)[None].astype(np.float32))
    t1 = time.perf_counter()
    in_name = sess.get_inputs()[0].name
    y = sess.run(None, {in_name: x})[0]
    t2 = time.perf_counter()
    logits = np.asarray(y, dtype=np.float32).reshape(BIREFNET_SIZE, BIREFNET_SIZE)
    if float(logits.min()) < -0.01 or float(logits.max()) > 1.01:
        prob = 1.0 / (1.0 + np.exp(-np.clip(logits, -40, 40)))
    else:
        prob = logits
    a_im = Image.fromarray(np.clip(prob * 65535.0, 0, 65535).astype(np.float32), mode="F").resize((w, h), Image.Resampling.BICUBIC)
    alpha = np.clip(np.asarray(a_im, dtype=np.float32) / 65535.0, 0.0, 1.0)
    alpha[alpha < 0.02] = 0.0
    alpha[alpha > 0.985] = 1.0
    rgb = np.asarray(plate, dtype=np.uint8)
    fg_rgb, dstats = decontaminate_foreground(rgb, alpha)
    a_u8 = np.clip(alpha * 255.0 + 0.5, 0, 255).astype(np.uint8)
    Image.fromarray(a_u8, mode="L").save(job["mask_out"], format="PNG")
    fg = np.dstack([np.where((a_u8 > 0)[:, :, None], fg_rgb, 0).astype(np.uint8), a_u8])
    Image.fromarray(fg, mode="RGBA").save(job["fg_out"], format="PNG")
    t3 = time.perf_counter()
    return {
        "id": job["id"],
        "ok": True,
        "preprocessSec": round(t1 - t0, 3),
        "inferenceSec": round(t2 - t1, 3),
        "postprocessSec": round(t3 - t2, 3),
        "fgCoverage": round(float((alpha > 0.35).mean()), 4),
        "decontam": dstats,
    }


# ---------------- LaMa inpaint ----------------

def build_inpaint_hole(mask_u8: np.ndarray, dilate_px: int = 12, shadow_pad_px: int = 0) -> np.ndarray:
    """Binarize + dilate the subject matte (10-14 px) and optionally extend it downward for contact shadows."""
    m = Image.fromarray(np.where(mask_u8 >= 26, 255, 0).astype(np.uint8), mode="L")
    d = int(max(0, dilate_px))
    while d > 0:
        step = min(d, 12)
        m = m.filter(ImageFilter.MaxFilter(size=step * 2 + 1))
        d -= step
    hole = np.asarray(m, dtype=np.uint8) > 127
    pad = int(max(0, shadow_pad_px))
    if pad > 0 and hole.any():
        rows = np.nonzero(hole.any(axis=1))[0]
        top, bot = int(rows.min()), int(rows.max())
        band0 = bot - int(0.18 * (bot - top + 1))
        src = hole.copy()
        src[:band0] = False
        ext = src.copy()
        for k in range(1, pad + 1):
            ext[k:] |= src[:-k]
        # also widen horizontally by pad/3 inside the shadow band
        ext_im = Image.fromarray((ext * 255).astype(np.uint8), mode="L").filter(ImageFilter.MaxFilter(size=max(3, (pad // 3) | 1)))
        hole |= np.asarray(ext_im) > 127
    return hole


def _run_inpaint(sess, job: dict[str, Any]) -> dict[str, Any]:
    t0 = time.perf_counter()
    plate = Image.open(job["plate"]).convert("RGB")
    w, h = plate.size
    mask_u8 = np.asarray(Image.open(job["mask"]).convert("L"), dtype=np.uint8)
    hole = build_inpaint_hole(mask_u8, int(job.get("dilate_px", 12)), int(job.get("shadow_pad_px", 0)))
    rgb = np.asarray(plate, dtype=np.float32)
    if hole.mean() < 0.0005:
        plate.save(job["bg_out"], format="PNG")
        return {"id": job["id"], "ok": True, "skipped": "empty_hole", "preprocessSec": 0.0, "inferenceSec": 0.0, "postprocessSec": 0.0}
    ys, xs = np.nonzero(hole)
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
    side = int(max(y1 - y0, x1 - x0) * 1.35) + 32
    side = max(LAMA_SIZE, min(max(w, h), side))
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    cw, ch = min(side, w), min(side, h)
    cx0 = int(np.clip(cx - cw // 2, 0, w - cw))
    cy0 = int(np.clip(cy - ch // 2, 0, h - ch))
    crop = plate.crop((cx0, cy0, cx0 + cw, cy0 + ch))
    crop_hole = hole[cy0:cy0 + ch, cx0:cx0 + cw]
    img_in = np.asarray(crop.resize((LAMA_SIZE, LAMA_SIZE), Image.Resampling.BICUBIC), dtype=np.float32) / 255.0
    m_small = Image.fromarray((crop_hole * 255).astype(np.uint8), mode="L").resize((LAMA_SIZE, LAMA_SIZE), Image.Resampling.BILINEAR)
    m_in = (np.asarray(m_small, dtype=np.float32) > 20).astype(np.float32)
    img_t = np.ascontiguousarray(img_in.transpose(2, 0, 1)[None])
    msk_t = np.ascontiguousarray(m_in[None, None])
    # Mask out foreground pixels inside the hole before feeding LaMa (prevents subject color bleed-through)
    img_t = np.ascontiguousarray(img_t * (1.0 - msk_t))
    t1 = time.perf_counter()
    names = [i.name for i in sess.get_inputs()]
    out = sess.run(None, {names[0]: img_t, names[1]: msk_t})[0][0]
    t2 = time.perf_counter()
    out = np.asarray(out, dtype=np.float32).transpose(1, 2, 0)
    if float(out.max()) <= 1.5:
        out = out * 255.0
    out_im = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), mode="RGB").resize((cw, ch), Image.Resampling.LANCZOS)
    filled = rgb.copy()
    soft = Image.fromarray((hole * 255).astype(np.uint8), mode="L").filter(ImageFilter.GaussianBlur(radius=2.0))
    a = (np.asarray(soft, dtype=np.float32) / 255.0)
    a = np.maximum(a, hole.astype(np.float32))
    region = filled[cy0:cy0 + ch, cx0:cx0 + cw]
    ar = a[cy0:cy0 + ch, cx0:cx0 + cw, None]
    filled[cy0:cy0 + ch, cx0:cx0 + cw] = region * (1.0 - ar) + np.asarray(out_im, dtype=np.float32) * ar
    Image.fromarray(np.clip(filled, 0, 255).astype(np.uint8), mode="RGB").save(job["bg_out"], format="PNG")
    t3 = time.perf_counter()
    return {
        "id": job["id"],
        "ok": True,
        "preprocessSec": round(t1 - t0, 3),
        "inferenceSec": round(t2 - t1, 3),
        "postprocessSec": round(t3 - t2, 3),
        "holeCoverage": round(float(hole.mean()), 4),
        "cropBox": [cx0, cy0, cx0 + cw, cy0 + ch],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["matting", "inpaint"])
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    jobs = json.loads(Path(args.jobs).read_text(encoding="utf-8"))
    t0 = time.perf_counter()
    sess, info = _make_session(args.phase)
    results = []
    for job in jobs:
        try:
            results.append(_run_matting(sess, job) if args.phase == "matting" else _run_inpaint(sess, job))
        except Exception as exc:  # report per-job failure, parent falls back explicitly
            results.append({"id": job.get("id"), "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    del sess
    payload = {
        "phase": args.phase,
        "session": info,
        "results": results,
        "wallSec": round(time.perf_counter() - t0, 3),
        "peakRssMb": _peak_rss_mb(),
        "pid": os.getpid(),
    }
    Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
