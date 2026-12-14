"""CelStudio Local Still-Photo Scouting Engine (ImageIO EXIF/GPS + NumPy quality/dedup).

Operates strictly read-only on source photo folders at zero API cost. Uses compiled
macOS native `bin/image_meta` (ImageIO) so EXIF timestamps, orientation, and GPS
are extracted directly from JPEG/PNG/WEBP/HEIC/HEIF headers without Spotlight (`mdls`).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import ExifTags, Image, ImageDraw, ImageOps

from engine.studio_fabric import StudioLibrary, atomic_write_json, slugify_id

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".webm"}

LOCATION_BOXES = [
    ("gujarat", 20.0, 24.8, 68.0, 74.5),
    ("tamil_nadu", 8.0, 13.6, 76.2, 80.4),
    ("bavaria_south_germany", 47.2, 49.8, 9.5, 13.9),
    ("copenhagen_frederiksberg", 55.5, 55.9, 12.3, 12.8),
    ("tuscany", 42.4, 44.5, 9.7, 12.4),
]


def ensure_image_meta_binary(root: str | None = None) -> str | None:
    """Return compiled bin/image_meta path on macOS, compiling scripts/image_meta.swift if missing/stale."""
    bases = [root, ENGINE_ROOT] if root else [ENGINE_ROOT]
    for b in bases:
        if not b:
            continue
        bin_p = os.path.join(b, "bin", "image_meta")
        swift_p = os.path.join(b, "scripts", "image_meta.swift")
        if os.path.exists(bin_p) and os.access(bin_p, os.X_OK):
            if not os.path.exists(swift_p) or os.path.getmtime(bin_p) >= os.path.getmtime(swift_p):
                return bin_p
    if sys.platform != "darwin":
        return None
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None
    for b in bases:
        if not b:
            continue
        swift_p = os.path.join(b, "scripts", "image_meta.swift")
        if os.path.exists(swift_p):
            bin_p = os.path.join(b, "bin", "image_meta")
            os.makedirs(os.path.dirname(bin_p), exist_ok=True)
            proc = subprocess.run(
                [swiftc, "-O", swift_p, "-o", bin_p, "-framework", "ImageIO", "-framework", "Foundation"],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode == 0 and os.path.exists(bin_p):
                os.chmod(bin_p, 0o755)
                return bin_p
    return None


def classify_gps(lat: float | None, lon: float | None) -> str:
    if lat is None or lon is None:
        return "unknown"
    for name, lat_min, lat_max, lon_min, lon_max in LOCATION_BOXES:
        if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
            return name
    return "unknown"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * (math.sin(dl / 2.0) ** 2)
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _rational_to_float(val: Any) -> float | None:
    try:
        if hasattr(val, "numerator") and hasattr(val, "denominator"):
            return float(val.numerator) / float(val.denominator or 1)
        if isinstance(val, (tuple, list)) and len(val) == 2:
            return float(val[0]) / float(val[1] or 1)
        return float(val)
    except Exception:
        return None


def _dms_to_deg(dms: Any, ref: str | None) -> float | None:
    if not dms or len(dms) < 3:
        return None
    d = _rational_to_float(dms[0])
    m = _rational_to_float(dms[1])
    s = _rational_to_float(dms[2])
    if d is None or m is None or s is None:
        return None
    deg = d + m / 60.0 + s / 3600.0
    if ref and str(ref).upper() in ("S", "W"):
        deg = -deg
    return round(deg, 6)


def _inspect_image_pillow(path: str) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": path,
        "ok": False,
        "width": None,
        "height": None,
        "orientation": "unknown",
        "captureDate": None,
        "gps": None,
    }
    try:
        with Image.open(path) as im:
            im_t = ImageOps.exif_transpose(im)
            w, h = im_t.size
            info["ok"] = True
            info["width"] = w
            info["height"] = h
            info["orientation"] = "portrait" if h > w else ("square" if h == w else "landscape")
            exif = im.getexif()
            if exif:
                tag_map = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
                dt = tag_map.get("DateTimeOriginal") or tag_map.get("DateTimeDigitized") or tag_map.get("DateTime")
                if dt:
                    info["captureDate"] = str(dt)
                if tag_map.get("Make"):
                    info["cameraMake"] = str(tag_map["Make"]).strip()
                if tag_map.get("Model"):
                    info["cameraModel"] = str(tag_map["Model"]).strip()
                gps_ifd = None
                try:
                    gps_ifd = exif.get_ifd(0x8825)
                except Exception:
                    gps_raw = tag_map.get("GPSInfo")
                    if isinstance(gps_raw, dict):
                        gps_ifd = gps_raw
                if gps_ifd:
                    gps_tags = {ExifTags.GPSTAGS.get(k, k): v for k, v in gps_ifd.items()}
                    lat = _dms_to_deg(gps_tags.get("GPSLatitude"), gps_tags.get("GPSLatitudeRef"))
                    lon = _dms_to_deg(gps_tags.get("GPSLongitude"), gps_tags.get("GPSLongitudeRef"))
                    if lat is not None and lon is not None:
                        info["gps"] = {"lat": lat, "lon": lon}
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _batch_image_meta(paths: list[str], meta_bin: str | None) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    if not paths:
        return results
    if meta_bin:
        try:
            proc = subprocess.run(
                [meta_bin, "--stdin"],
                input="\n".join(paths) + "\n",
                capture_output=True,
                text=True,
                timeout=max(15, min(120, len(paths) // 2 + 10)),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                arr = json.loads(proc.stdout)
                if isinstance(arr, list):
                    for item in arr:
                        if isinstance(item, dict) and item.get("path"):
                            results[item["path"]] = item
        except Exception:
            pass
    for p in paths:
        if p not in results or not results[p].get("ok"):
            fb = _inspect_image_pillow(p)
            if fb.get("ok") or p not in results:
                results[p] = fb
    return results


def _inspect_video(path: str) -> dict[str, Any]:
    info: dict[str, Any] = {
        "width": None,
        "height": None,
        "orientation": "unknown",
        "captureDate": None,
        "durationMs": None,
        "gps": None,
    }
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout)
            for st in data.get("streams", []):
                if st.get("codec_type") == "video":
                    w = int(st.get("width") or 0)
                    h = int(st.get("height") or 0)
                    info["width"] = w
                    info["height"] = h
                    if w and h:
                        info["orientation"] = "portrait" if h > w else ("square" if h == w else "landscape")
                    break
            fmt = data.get("format") or {}
            if fmt.get("duration"):
                info["durationMs"] = int(round(float(fmt["duration"]) * 1000))
            tags = fmt.get("tags") or {}
            if tags.get("creation_time"):
                info["captureDate"] = str(tags["creation_time"])
            loc_str = tags.get("com.apple.quicktime.location.ISO6709") or tags.get("location")
            if loc_str and len(loc_str) >= 10:
                m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", str(loc_str))
                if m:
                    info["gps"] = {"lat": round(float(m.group(1)), 6), "lon": round(float(m.group(2)), 6)}
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _open_small_rgb(
    path: str,
    max_px: int = 320,
    meta_bin: str | None = None,
    tmp_dir: str | None = None,
) -> Image.Image | None:
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".heic", ".heif"):
        try:
            with Image.open(path) as im:
                tr = ImageOps.exif_transpose(im).convert("RGB")
                tr.thumbnail((max_px, max_px), Image.Resampling.BILINEAR)
                return tr
        except Exception:
            pass
    if meta_bin and tmp_dir:
        tag = hashlib.sha1(path.encode("utf-8")).hexdigest()[:12]
        tmp_jpg = os.path.join(tmp_dir, f"thumb_{tag}.jpg")
        try:
            proc = subprocess.run(
                [meta_bin, "--thumb", path, tmp_jpg, str(max_px)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and os.path.exists(tmp_jpg):
                with Image.open(tmp_jpg) as tim:
                    return tim.convert("RGB")
        except Exception:
            return None
    return None


def _compute_image_signals(rgb_small: Image.Image) -> dict[str, Any]:
    gray_im = rgb_small.convert("L")
    gray = np.asarray(gray_im, dtype=np.float32)
    mean_luma = round(float(gray.mean()), 1)
    if mean_luma < 42.0:
        exp_flag = "underexposed"
    elif mean_luma > 225.0:
        exp_flag = "overexposed"
    else:
        exp_flag = "ok"

    if gray.shape[0] >= 3 and gray.shape[1] >= 3:
        c = gray[1:-1, 1:-1]
        lap = -4.0 * c + gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:]
        blur_score = round(float(np.var(lap)), 2)
    else:
        blur_score = 0.0

    dh_im = gray_im.resize((9, 8), Image.Resampling.BILINEAR)
    dh_arr = np.asarray(dh_im, dtype=np.float32)
    bits = (dh_arr[:, 1:] > dh_arr[:, :-1]).flatten()
    val = 0
    for b in bits:
        val = (val << 1) | int(bool(b))
    dhash = f"{val:016x}"

    return {
        "blurScore": blur_score,
        "meanLuma": mean_luma,
        "exposureFlag": exp_flag,
        "dhash": dhash,
    }


def _hamming_hex(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def _assign_duplicate_groups(items: list[dict[str, Any]], dup_hamming_max: int) -> list[dict[str, Any]]:
    groups: list[list[dict[str, Any]]] = []
    for it in items:
        dh = it.get("dhash")
        if not dh:
            it["duplicateGroupId"] = None
            it["isBestInGroup"] = True
            continue
        placed = False
        for grp in groups:
            rep_dh = grp[0]["dhash"]
            if _hamming_hex(dh, rep_dh) <= dup_hamming_max:
                grp.append(it)
                placed = True
                break
        if not placed:
            groups.append([it])

    dup_idx = 0
    summary_groups: list[dict[str, Any]] = []
    for grp in groups:
        if len(grp) == 1:
            grp[0]["duplicateGroupId"] = None
            grp[0]["isBestInGroup"] = True
            continue
        dup_idx += 1
        gid = f"dup_{dup_idx:02d}"
        best = max(grp, key=lambda x: float(x.get("blurScore") or 0.0))
        for member in grp:
            member["duplicateGroupId"] = gid
            member["isBestInGroup"] = (member is best)
        summary_groups.append(
            {
                "groupId": gid,
                "count": len(grp),
                "bestId": best["id"],
                "bestFilename": best["filename"],
                "memberIds": [m["id"] for m in grp],
            }
        )
    return summary_groups


def _cluster_gps_items(
    items: list[dict[str, Any]],
    cluster_radius_km: float,
    library_locations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    for it in items:
        gps = it.get("gps")
        if not gps or gps.get("lat") is None or gps.get("lon") is None:
            it["gpsClusterId"] = None
            bucket = classify_gps(None, None)
            lower_rel = str(it.get("relPath") or "").lower()
            for box_name, *_ in LOCATION_BOXES:
                tok = box_name.split("_")[0]
                if tok in lower_rel or ("germany" in lower_rel and box_name == "bavaria_south_germany"):
                    bucket = box_name
                    break
            it["locationBucket"] = bucket
            continue

        lat, lon = float(gps["lat"]), float(gps["lon"])
        matched_cluster = None
        for cl in clusters:
            if haversine_km(lat, lon, cl["centerLat"], cl["centerLon"]) <= cluster_radius_km:
                matched_cluster = cl
                break
        if matched_cluster is None:
            cid = f"cluster_{len(clusters) + 1:02d}"
            matched_cluster = {
                "clusterId": cid,
                "centerLat": lat,
                "centerLon": lon,
                "count": 0,
                "itemIds": [],
                "label": classify_gps(lat, lon),
            }
            clusters.append(matched_cluster)
        n = matched_cluster["count"]
        matched_cluster["centerLat"] = round((matched_cluster["centerLat"] * n + lat) / (n + 1), 6)
        matched_cluster["centerLon"] = round((matched_cluster["centerLon"] * n + lon) / (n + 1), 6)
        matched_cluster["count"] = n + 1
        matched_cluster["itemIds"].append(it["id"])
        it["gpsClusterId"] = matched_cluster["clusterId"]

    # Resolve friendly labels from StudioLibrary locations first, then LOCATION_BOXES
    for cl in clusters:
        c_lat, c_lon = cl["centerLat"], cl["centerLon"]
        lib_label = None
        best_dist = float("inf")
        for loc in library_locations:
            lgps = loc.get("gps")
            if not isinstance(lgps, dict) or lgps.get("lat") is None or lgps.get("lon") is None:
                continue
            rad = float(lgps.get("radiusKm", 10.0))
            d = haversine_km(c_lat, c_lon, float(lgps["lat"]), float(lgps["lon"]))
            if d <= max(rad, cluster_radius_km) and d < best_dist:
                best_dist = d
                lib_label = loc.get("id") or loc.get("name")
        if lib_label:
            cl["label"] = lib_label
            cl["libraryLocationId"] = lib_label
        else:
            box = classify_gps(c_lat, c_lon)
            cl["label"] = box if box != "unknown" else cl["clusterId"]

    cl_map = {c["clusterId"]: c for c in clusters}
    for it in items:
        cid = it.get("gpsClusterId")
        if cid and cid in cl_map:
            it["locationBucket"] = cl_map[cid]["label"]
    return clusters


def _build_cluster_contact_sheets(
    items: list[dict[str, Any]],
    out_dir: Path,
    meta_bin: str | None,
    tmp_dir: str,
) -> dict[str, str]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        if it.get("kind") != "image":
            continue
        b = str(it.get("locationBucket") or "unknown")
        buckets.setdefault(b, []).append(it)

    out_dir.mkdir(parents=True, exist_ok=True)
    sheets: dict[str, str] = {}
    for bucket, group_items in buckets.items():
        sample = group_items[:16]
        if not sample:
            continue
        cols = min(4, len(sample))
        rows = math.ceil(len(sample) / cols)
        cw, ch = 320, 320
        sheet = Image.new("RGB", (cols * cw, rows * ch), (20, 20, 24))
        draw = ImageDraw.Draw(sheet)
        for i, it in enumerate(sample):
            rgb = _open_small_rgb(it["path"], max_px=360, meta_bin=meta_bin, tmp_dir=tmp_dir)
            if rgb is None:
                continue
            thumb = ImageOps.fit(rgb, (cw, ch), Image.Resampling.LANCZOS)
            x, y = (i % cols) * cw, (i // cols) * ch
            sheet.paste(thumb, (x, y))
            draw.rectangle((x, y, x + cw, y + 26), fill=(20, 20, 24))
            flag = " [BLUR]" if it.get("isBlurry") else ""
            draw.text((x + 8, y + 6), f"{it['filename'][:26]}{flag}", fill=(255, 216, 77))
        out_path = out_dir / f"contact_{slugify_id(bucket)}.png"
        sheet.save(out_path)
        sheets[bucket] = str(out_path)
    return sheets


def scout_photo_inbox(
    media_dir: str | Path,
    *,
    out_manifest_path: str | Path | None = None,
    library_root: str | Path | None = None,
    cluster_radius_km: float = 25.0,
    blur_threshold: float = 45.0,
    dup_hamming_max: int = 6,
    make_contact_sheets: bool = False,
    contact_sheet_dir: str | Path | None = None,
    include_videos: bool = False,
    tagger_hook: Callable[[dict[str, Any], Image.Image | None], dict[str, Any]] | None = None,
    root: str | None = None,
) -> dict[str, Any]:
    """Scan a raw photo folder strictly read-only into a casting-ready JSON manifest."""
    src_dir = Path(media_dir).expanduser().resolve()
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Photo inbox folder not found: {src_dir}")

    meta_bin = ensure_image_meta_binary(root)
    image_paths: list[str] = []
    video_paths: list[str] = []
    for dirpath, _, filenames in os.walk(src_dir):
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            full = os.path.join(dirpath, fn)
            if ext in IMAGE_EXTS:
                image_paths.append(full)
            elif include_videos and ext in VIDEO_EXTS:
                video_paths.append(full)

    meta_map = _batch_image_meta(image_paths, meta_bin)
    items: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="cel_scout_") as tmp_dir:
        for full in image_paths:
            fn = os.path.basename(full)
            rel = os.path.relpath(full, src_dir).replace("\\", "/")
            meta = dict(meta_map.get(full) or {})
            meta.pop("path", None)
            meta.pop("ok", None)

            rgb_small = _open_small_rgb(full, max_px=320, meta_bin=meta_bin, tmp_dir=tmp_dir)
            sig = (
                _compute_image_signals(rgb_small)
                if rgb_small is not None
                else {"blurScore": None, "meanLuma": None, "exposureFlag": "unknown", "dhash": None}
            )
            blur_score = sig["blurScore"]
            is_blurry = bool(blur_score is not None and blur_score < float(blur_threshold))

            item: dict[str, Any] = {
                "id": slugify_id(os.path.splitext(fn)[0]),
                "filename": fn,
                "kind": "image",
                "path": full,
                "relPath": rel,
                "sizeBytes": os.path.getsize(full),
                "width": meta.get("width") or (rgb_small.width if rgb_small else None),
                "height": meta.get("height") or (rgb_small.height if rgb_small else None),
                "orientation": meta.get("orientation", "unknown"),
                "captureDate": meta.get("captureDate"),
                "cameraMake": meta.get("cameraMake"),
                "cameraModel": meta.get("cameraModel"),
                "gps": meta.get("gps"),
                "blurScore": blur_score,
                "isBlurry": is_blurry,
                "meanLuma": sig["meanLuma"],
                "exposureFlag": sig["exposureFlag"],
                "dhash": sig["dhash"],
            }
            if tagger_hook is not None:
                extra_tags = tagger_hook(dict(item), rgb_small)
                if isinstance(extra_tags, dict):
                    item["tags"] = extra_tags
            items.append(item)

        for full in video_paths:
            fn = os.path.basename(full)
            rel = os.path.relpath(full, src_dir).replace("\\", "/")
            vmeta = _inspect_video(full)
            items.append(
                {
                    "id": slugify_id(os.path.splitext(fn)[0]),
                    "filename": fn,
                    "kind": "video",
                    "path": full,
                    "relPath": rel,
                    "sizeBytes": os.path.getsize(full),
                    **vmeta,
                    "blurScore": None,
                    "isBlurry": False,
                    "meanLuma": None,
                    "exposureFlag": "unknown",
                    "dhash": None,
                }
            )

        # Sort chronologically by EXIF captureDate (items without date fall back by filename)
        items.sort(key=lambda x: (str(x.get("captureDate") or "9999"), x["filename"].lower()))

        dup_groups = _assign_duplicate_groups(items, int(dup_hamming_max))
        lib_locs = StudioLibrary(library_root).list_assets("location")
        clusters = _cluster_gps_items(items, float(cluster_radius_km), lib_locs)

        sheets: dict[str, str] = {}
        if make_contact_sheets and items:
            base_root = Path(root or ENGINE_ROOT).resolve()
            c_dir = (
                Path(contact_sheet_dir).expanduser().resolve()
                if contact_sheet_dir
                else (base_root / ".scouting" / f"sheets_{slugify_id(src_dir.name)}")
            )
            if c_dir == src_dir or str(c_dir).startswith(str(src_dir) + os.sep):
                raise ValueError(f"contact_sheet_dir must be outside source inbox folder: {c_dir}")
            sheets = _build_cluster_contact_sheets(items, c_dir, meta_bin, tmp_dir)

    by_bucket: dict[str, int] = {}
    for it in items:
        b = str(it.get("locationBucket") or "unknown")
        by_bucket[b] = by_bucket.get(b, 0) + 1

    base_root = Path(root or ENGINE_ROOT).resolve()
    if out_manifest_path is not None:
        manifest_out = Path(out_manifest_path).expanduser().resolve()
    else:
        manifest_out = base_root / ".scouting" / f"scout_{slugify_id(src_dir.name)}.json"
    if manifest_out == src_dir or str(manifest_out).startswith(str(src_dir) + os.sep):
        raise ValueError(f"out_manifest_path must be outside source inbox folder: {manifest_out}")

    manifest = {
        "ok": True,
        "schemaVersion": "photo_scout/1.0",
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "sourceDir": str(src_dir),
        "manifestPath": str(manifest_out),
        "metaBackend": "apple_imageio" if meta_bin else "pillow_exif",
        "summary": {
            "totalItems": len(items),
            "imageCount": sum(1 for i in items if i["kind"] == "image"),
            "videoCount": sum(1 for i in items if i["kind"] == "video"),
            "blurryCount": sum(1 for i in items if i.get("isBlurry")),
            "duplicateGroupCount": len(dup_groups),
            "gpsClusterCount": len(clusters),
            "byLocationBucket": by_bucket,
        },
        "gpsClusters": clusters,
        "duplicateGroups": dup_groups,
        "contactSheets": sheets,
        "items": items,
    }
    atomic_write_json(manifest_out, manifest)
    return manifest
