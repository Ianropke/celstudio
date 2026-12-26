#!/usr/bin/env python3
"""Deterministisk Gate 1.5 materiale-audit til Kreativ Indsparker.

Genererer `material_constraints.json` (0 kr., lokal-først) for fotos, videoer og
verificerede skrifttyper i `~/StudioLibrary/fonts/`:
  1. Målt RGB / luminans / kontrast / highlight- & shadow-clipping
  2. Hvid-/lys-baggrund matting-risiko (kant-luminans + lav mætning)
  3. Kantbeskårne ansigter (OpenCV Haar hvis tilgængelig -> 0 % lateral parallax)
  4. Statisk vs. håndholdt video (ffprobe + op til 8 sampled frames via cv2)
  5. Duplikat-covers / nær-identiske nabokort (8x8 perceptual dHash)
  6. Verificerede font-filnavne i `~/StudioLibrary/fonts/`

Fabrikerer aldrig målinger: mangler `cv2` eller `ffprobe`, returneres eksplicit
`null` / `"unavailable"` i stedet for gæt.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
VID_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
FONT_EXTS = {".ttf", ".otf", ".ttc"}


def _dhash64(im) -> int:
    from PIL import Image

    gray = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = list(gray.getdata())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)
    return bits


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _analyze_image(fp: Path, face_cascade: Any | None) -> dict[str, Any]:
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(fp) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")
        orig_w, orig_h = im.size
        small = im.resize((256, 256), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32)

        r_mean, g_mean, b_mean = [round(float(v), 1) for v in arr.mean(axis=(0, 1))]
        luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        luma_mean = round(float(luma.mean()), 1)
        contrast = round(float(luma.std()), 1)
        hi_clip = round(float((luma >= 250.0).mean() * 100.0), 2)
        lo_clip = round(float((luma <= 5.0).mean() * 100.0), 2)

        # Border strip (outer 8% of frame) for white/light background matting-risk
        bw = max(4, int(256 * 0.08))
        border_pixels = np.concatenate(
            [
                arr[:bw, :, :].reshape(-1, 3),
                arr[-bw:, :, :].reshape(-1, 3),
                arr[bw:-bw, :bw, :].reshape(-1, 3),
                arr[bw:-bw, -bw:, :].reshape(-1, 3),
            ],
            axis=0,
        )
        b_luma = 0.299 * border_pixels[:, 0] + 0.587 * border_pixels[:, 1] + 0.114 * border_pixels[:, 2]
        b_max = border_pixels.max(axis=1)
        b_min = border_pixels.min(axis=1)
        b_sat = np.where(b_max > 1.0, (b_max - b_min) / np.maximum(b_max, 1.0), 0.0)
        border_luma_mean = round(float(b_luma.mean()), 1)
        border_light_neutral_pct = round(float(((b_luma >= 215.0) & (b_sat <= 0.18)).mean() * 100.0), 1)
        light_bg_risk = border_light_neutral_pct >= 45.0 or (border_luma_mean >= 210.0 and float(b_sat.mean()) <= 0.18)

        dhash = _dhash64(im)

        edge_cropped_face: bool | None = None
        face_boxes: list[list[float]] = []
        if face_cascade is not None:
            import cv2

            scale = min(1.0, 640.0 / max(orig_w, orig_h))
            det_w = max(64, int(round(orig_w * scale)))
            det_h = max(64, int(round(orig_h * scale)))
            det_im = im.resize((det_w, det_h), Image.Resampling.BILINEAR)
            gray_np = cv2.cvtColor(np.asarray(det_im), cv2.COLOR_RGB2GRAY)
            faces = face_cascade.detectMultiScale(gray_np, scaleFactor=1.1, minNeighbors=4, minSize=(28, 28))
            edge_cropped_face = False
            for fx, fy, fw, fh in faces:
                nx0, ny0 = fx / det_w, fy / det_h
                nx1, ny1 = (fx + fw) / det_w, (fy + fh) / det_h
                face_boxes.append([round(nx0, 3), round(ny0, 3), round(nx1, 3), round(ny1, 3)])
                if nx0 <= 0.04 or nx1 >= 0.96 or ny0 <= 0.03:
                    edge_cropped_face = True

    return {
        "name": fp.name,
        "path": str(fp),
        "size": [orig_w, orig_h],
        "aspect": round(orig_w / max(1.0, orig_h), 3),
        "mean_rgb": [r_mean, g_mean, b_mean],
        "luma_mean": luma_mean,
        "contrast_std": contrast,
        "highlight_clip_pct": hi_clip,
        "shadow_clip_pct": lo_clip,
        "border_luma_mean": border_luma_mean,
        "border_light_neutral_pct": border_light_neutral_pct,
        "light_bg_matting_risk": light_bg_risk,
        "edge_cropped_face": edge_cropped_face,
        "recommended_lateral_parallax_pct": 0 if edge_cropped_face else None,
        "face_boxes_norm": face_boxes,
        "dhash_hex": f"{dhash:016x}",
        "_dhash_int": dhash,
    }


def _analyze_video(fp: Path, ffprobe_bin: str | None, has_cv2: bool) -> dict[str, Any]:
    info: dict[str, Any] = {
        "name": fp.name,
        "path": str(fp),
        "width": None,
        "height": None,
        "fps": None,
        "duration_sec": None,
        "has_audio": None,
        "camera_motion_class": "unavailable",
        "mean_frame_diff": None,
        "blender_tracking_suitability": "unknown",
    }
    if ffprobe_bin:
        proc = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(fp)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            streams = data.get("streams") or []
            v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
            a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
            info["has_audio"] = a_stream is not None
            if v_stream:
                info["width"] = int(v_stream.get("width") or 0) or None
                info["height"] = int(v_stream.get("height") or 0) or None
                r_fps = str(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "")
                if "/" in r_fps:
                    num, den = r_fps.split("/", 1)
                    if float(den) > 0:
                        info["fps"] = round(float(num) / float(den), 2)
                elif r_fps:
                    try:
                        info["fps"] = round(float(r_fps), 2)
                    except ValueError:
                        pass
            dur_raw = (data.get("format") or {}).get("duration") or (v_stream or {}).get("duration")
            if dur_raw is not None:
                try:
                    info["duration_sec"] = round(float(dur_raw), 2)
                except ValueError:
                    pass

    if has_cv2:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(str(fp))
        if cap.isOpened():
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            sample_n = min(8, max(2, total)) if total > 1 else 0
            prev = None
            diffs: list[float] = []
            for idx in range(sample_n):
                frame_idx = int(round(idx * (total - 1) / max(1, sample_n - 1)))
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 90))
                if prev is not None:
                    diffs.append(float(np.abs(small.astype(np.float32) - prev.astype(np.float32)).mean()))
                prev = small
            cap.release()
            if diffs:
                m_diff = round(sum(diffs) / len(diffs), 2)
                info["mean_frame_diff"] = m_diff
                if m_diff < 2.5:
                    info["camera_motion_class"] = "static_or_locked"
                    info["blender_tracking_suitability"] = "high_static_pnp"
                elif m_diff < 12.0:
                    info["camera_motion_class"] = "moderate_motion"
                    info["blender_tracking_suitability"] = "medium_klt_track"
                else:
                    info["camera_motion_class"] = "handheld_or_dynamic"
                    info["blender_tracking_suitability"] = "requires_v11_3_pnp_beacon_track"
    return info


def _load_face_cascade() -> tuple[Any | None, bool]:
    try:
        import cv2  # noqa: F401

        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if cascade_path.is_file():
            clf = cv2.CascadeClassifier(str(cascade_path))
            if not clf.empty():
                return clf, True
        return None, True
    except Exception:
        return None, False


def _scan_fonts(fonts_dir: Path) -> list[str]:
    if not fonts_dir.is_dir():
        return []
    return sorted(p.name for p in fonts_dir.iterdir() if p.is_file() and p.suffix.lower() in FONT_EXTS)


def audit_material(
    media_dir: Path,
    *,
    fonts_dir: Path | None = None,
    duplicate_threshold: int = 4,
) -> dict[str, Any]:
    mdir = media_dir.expanduser().resolve()
    if not mdir.is_dir():
        raise FileNotFoundError(f"Mediemappe ikke fundet: {mdir}")

    fdir = (fonts_dir or (Path.home() / "StudioLibrary" / "fonts")).expanduser().resolve()
    face_cascade, has_cv2 = _load_face_cascade()
    ffprobe_bin = shutil.which("ffprobe")

    image_files = sorted(
        p for p in mdir.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXTS and not p.name.startswith(".")
    )
    video_files = sorted(
        p for p in mdir.iterdir() if p.is_file() and p.suffix.lower() in VID_EXTS and not p.name.startswith(".")
    )

    img_results: list[dict[str, Any]] = []
    img_errors: list[dict[str, str]] = []
    for fp in image_files:
        try:
            img_results.append(_analyze_image(fp, face_cascade))
        except Exception as exc:
            img_errors.append({"name": fp.name, "error": str(exc)})

    vid_results: list[dict[str, Any]] = []
    for fp in video_files:
        vid_results.append(_analyze_video(fp, ffprobe_bin, has_cv2))

    # Duplicate / near-duplicate covers & adjacent cards
    dup_pairs: list[dict[str, Any]] = []
    for i in range(len(img_results)):
        for j in range(i + 1, len(img_results)):
            dist = _hamming(img_results[i]["_dhash_int"], img_results[j]["_dhash_int"])
            if dist <= duplicate_threshold:
                dup_pairs.append(
                    {
                        "a": img_results[i]["name"],
                        "b": img_results[j]["name"],
                        "adjacent": (j == i + 1),
                        "hamming_distance": dist,
                    }
                )

    for it in img_results:
        it.pop("_dhash_int", None)

    light_bg_files = [it["name"] for it in img_results if it["light_bg_matting_risk"]]
    edge_face_files = [it["name"] for it in img_results if it["edge_cropped_face"] is True]
    luma_vals = [it["luma_mean"] for it in img_results]
    contrast_vals = [it["contrast_std"] for it in img_results]
    verified_fonts = _scan_fonts(fdir)

    constraints: list[str] = []
    if light_bg_files:
        constraints.append(
            f"Lys/hvid baggrund matting-risiko på {len(light_bg_files)} foto(s) ({', '.join(light_bg_files[:5])}): "
            "kræver pre-master BiRefNet-V2 cutout_check_sheet eller framed_4x3 fallback."
        )
    if edge_face_files:
        constraints.append(
            f"Kantbeskårne ansigter på {len(edge_face_files)} foto(s) ({', '.join(edge_face_files[:5])}): "
            "lås til 0 % lateral parallax."
        )
    if dup_pairs:
        adj_n = sum(1 for d in dup_pairs if d["adjacent"])
        constraints.append(
            f"{len(dup_pairs)} duplikat-/nær-identiske billedpar ({adj_n} nabokort): adskil eller dedupliker før montage."
        )
    if any(v["camera_motion_class"] == "handheld_or_dynamic" for v in vid_results):
        constraints.append(
            "Håndholdt/dynamisk video fundet: ved 3D-integration kræves v11.3 pinhole-paritet (k1=0) + landmark-PnP."
        )
    if not verified_fonts:
        constraints.append(f"Ingen skrifttyper fundet i {fdir} — verificér font-sti før typografi/lyrics.")

    return {
        "schema": "material_constraints/1.0",
        "media_dir": str(mdir),
        "fonts_dir": str(fdir),
        "detectors": {
            "opencv_face_and_motion": "available" if face_cascade is not None else ("cv2_no_cascade" if has_cv2 else "unavailable"),
            "ffprobe": "available" if ffprobe_bin else "unavailable",
        },
        "scanned_counts": {"images": len(img_results), "image_errors": len(img_errors), "videos": len(vid_results)},
        "rgb_luminance_summary": {
            "luma_mean": round(sum(luma_vals) / len(luma_vals), 1) if luma_vals else None,
            "luma_min": min(luma_vals) if luma_vals else None,
            "luma_max": max(luma_vals) if luma_vals else None,
            "contrast_mean": round(sum(contrast_vals) / len(contrast_vals), 1) if contrast_vals else None,
        },
        "light_bg_matting_risk_files": light_bg_files,
        "edge_cropped_face_files": edge_face_files,
        "duplicate_or_near_duplicate_pairs": dup_pairs,
        "verified_fonts": verified_fonts,
        "summary_constraints": constraints,
        "images": img_results,
        "image_errors": img_errors,
        "videos": vid_results,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Deterministisk Gate 1.5 audit der skriver material_constraints.json for fotos, videoer og fonte."
    )
    ap.add_argument("media_dir", help="Sti til råmateriale-mappe (fotos og/eller videoer)")
    ap.add_argument("--out", default="material_constraints.json", help="Output-sti til JSON (eller '-' for stdout)")
    ap.add_argument("--fonts-dir", default=None, help="Sti til font-mappe (default: ~/StudioLibrary/fonts)")
    ap.add_argument("--dup-threshold", type=int, default=4, help="Maks. dHash Hamming-afstand for duplikater (default: 4)")
    args = ap.parse_args(argv)

    result = audit_material(
        Path(args.media_dir),
        fonts_dir=Path(args.fonts_dir) if args.fonts_dir else None,
        duplicate_threshold=max(0, int(args.dup_threshold)),
    )
    payload = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.out == "-":
        sys.stdout.write(payload)
    else:
        out_p = Path(args.out).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(payload, encoding="utf-8")
        compact = {k: v for k, v in result.items() if k not in ("images", "videos")}
        compact["output_path"] = str(out_p)
        print(json.dumps(compact, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
