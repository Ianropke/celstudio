#!/usr/bin/env python3
"""Local EXIF/GPS & video scouting helper for CelStudio raw-media inbox.

Scans raw-media/identity-refs/ and raw-media/2026-inbox/ without any cloud
auth or external network calls, classifies locations via GPS bounding boxes,
and writes raw-media/media_index.json (plus optional contact sheets).
"""

import argparse
import json
import math
import os
import subprocess
from datetime import datetime
from pathlib import Path
import sys
from PIL import Image, ImageDraw, ImageOps, ExifTags

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine.photo_scout import LOCATION_BOXES, classify_gps, scout_photo_inbox

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v", ".webm"}


def _rational_to_float(val) -> float | None:
    try:
        if hasattr(val, "numerator") and hasattr(val, "denominator"):
            return float(val.numerator) / float(val.denominator or 1)
        if isinstance(val, (tuple, list)) and len(val) == 2:
            return float(val[0]) / float(val[1] or 1)
        return float(val)
    except Exception:
        return None


def _dms_to_deg(dms, ref: str | None) -> float | None:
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


def classify_gps(lat: float | None, lon: float | None) -> str:
    if lat is None or lon is None:
        return "unknown"
    for name, lat_min, lat_max, lon_min, lon_max in LOCATION_BOXES:
        if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
            return name
    return "unknown"


def _inspect_image(path: str) -> dict:
    info = {
        "width": None,
        "height": None,
        "orientation": "unknown",
        "captureDate": None,
        "gps": None,
        "locationBucket": "unknown",
    }
    try:
        with Image.open(path) as im:
            im_t = ImageOps.exif_transpose(im)
            w, h = im_t.size
            info["width"] = w
            info["height"] = h
            info["orientation"] = "portrait" if h > w else ("square" if h == w else "landscape")
            exif = im.getexif()
            if exif:
                tag_map = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
                dt = tag_map.get("DateTimeOriginal") or tag_map.get("DateTimeDigitized") or tag_map.get("DateTime")
                if dt:
                    info["captureDate"] = str(dt)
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
                        info["locationBucket"] = classify_gps(lat, lon)
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _inspect_video(path: str) -> dict:
    info = {
        "width": None,
        "height": None,
        "orientation": "unknown",
        "captureDate": None,
        "durationMs": None,
        "gps": None,
        "locationBucket": "unknown",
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
                # Format like +22.3072+073.1812+035.00/
                import re
                m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", str(loc_str))
                if m:
                    lat, lon = round(float(m.group(1)), 6), round(float(m.group(2)), 6)
                    info["gps"] = {"lat": lat, "lon": lon}
                    info["locationBucket"] = classify_gps(lat, lon)
    except Exception as exc:
        info["error"] = str(exc)
    return info


def _scan_dir(base_dir: str, root_dir: str, group: str) -> list[dict]:
    items = []
    if not os.path.isdir(base_dir):
        return items
    for dirpath, _, filenames in os.walk(base_dir):
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root_dir).replace("\\", "/")
            kind = "video" if ext in VIDEO_EXTS else "image"
            meta = _inspect_video(full) if kind == "video" else _inspect_image(full)
            if meta.get("locationBucket") == "unknown":
                lower_rel = rel.lower()
                for box_name, *_ in LOCATION_BOXES:
                    token = box_name.split("_")[0]
                    if token in lower_rel or ("germany" in lower_rel and box_name == "bavaria_south_germany"):
                        meta["locationBucket"] = box_name
                        break
            items.append({
                "id": os.path.splitext(fn)[0],
                "filename": fn,
                "group": group,
                "kind": kind,
                "path": full,
                "relPath": rel,
                "sizeBytes": os.path.getsize(full),
                **meta,
            })
    return items


def _build_contact_sheets(items: list[dict], out_dir: str) -> dict[str, str]:
    buckets: dict[str, list[dict]] = {}
    for it in items:
        if it.get("kind") != "image":
            continue
        b = it.get("locationBucket") or "unknown"
        buckets.setdefault(b, []).append(it)

    sheets: dict[str, str] = {}
    os.makedirs(out_dir, exist_ok=True)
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
            try:
                with Image.open(it["path"]) as im:
                    im_t = ImageOps.exif_transpose(im).convert("RGB")
                    thumb = ImageOps.fit(im_t, (cw, ch), Image.Resampling.LANCZOS)
                    x, y = (i % cols) * cw, (i // cols) * ch
                    sheet.paste(thumb, (x, y))
                    draw.rectangle((x, y, x + cw, y + 26), fill=(20, 20, 24))
                    draw.text((x + 8, y + 6), it["filename"][:32], fill=(255, 216, 77))
            except Exception:
                pass
        out_path = os.path.join(out_dir, f"contact_{bucket}.png")
        sheet.save(out_path)
        sheets[bucket] = out_path
    return sheets


def scout_media(root_dir: str, make_contact_sheets: bool = False) -> dict:
    raw_dir = os.path.join(root_dir, "raw-media")
    id_dir = os.path.join(raw_dir, "identity-refs")
    inbox_dir = os.path.join(raw_dir, "2026-inbox")
    os.makedirs(id_dir, exist_ok=True)
    os.makedirs(inbox_dir, exist_ok=True)

    id_items = _scan_dir(id_dir, root_dir, "identity-refs")
    inbox_items = _scan_dir(inbox_dir, root_dir, "2026-inbox")
    all_items = id_items + inbox_items

    by_bucket: dict[str, int] = {}
    for it in inbox_items:
        b = it.get("locationBucket", "unknown")
        by_bucket[b] = by_bucket.get(b, 0) + 1

    sheets = {}
    if make_contact_sheets and inbox_items:
        sheets = _build_contact_sheets(inbox_items, os.path.join(raw_dir, "contact-sheets"))

    index = {
        "status": "ok",
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "identityRefs": id_items,
        "inbox": inbox_items,
        "summary": {
            "identityCount": len(id_items),
            "inboxCount": len(inbox_items),
            "byLocationBucket": by_bucket,
        },
        "contactSheets": sheets,
    }
    out_json = os.path.join(raw_dir, "media_index.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2, ensure_ascii=False)
    return index


def main():
    parser = argparse.ArgumentParser(description="CelStudio local EXIF/GPS media scouting helper")
    parser.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), help="CelStudio root path")
    parser.add_argument("--inbox", default=None, help="Optional folder to scout read-only via scout_photo_inbox")
    parser.add_argument("--out", default=None, help="Optional output manifest JSON path for --inbox")
    parser.add_argument("--contact-sheets", action="store_true", help="Generate location contact sheets")
    args = parser.parse_args()
    if args.inbox:
        res = scout_photo_inbox(
            args.inbox,
            out_manifest_path=args.out,
            make_contact_sheets=args.contact_sheets,
            root=os.path.abspath(args.root),
        )
    else:
        res = scout_media(os.path.abspath(args.root), make_contact_sheets=args.contact_sheets)
    print(json.dumps(res["summary"], indent=2))


if __name__ == "__main__":
    main()
