#!/Users/ianropke/CelStudio/.venv/bin/python
"""Byg et nummereret kontaktark over en fotomappe til makro-farvebue/rytme og fuld-ramme-kandidater."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}


def _load_font(size: int = 16):
    from PIL import ImageFont
    for p in ("/System/Library/Fonts/HelveticaNeue.ttc", "/System/Library/Fonts/Helvetica.ttc"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _photo_metrics(im) -> dict[str, float]:
    from PIL import Image, ImageStat
    small = im.resize((160, 160), Image.Resampling.BILINEAR)
    hsv = small.convert("HSV")
    stat_s = ImageStat.Stat(hsv)
    stat_rgb = ImageStat.Stat(small)
    r, g, b = stat_rgb.mean[:3]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat = float(stat_s.mean[1]) / 255.0
    contrast = float(sum(stat_rgb.stddev[:3]) / 3.0)
    return {"luma": round(lum, 1), "sat": round(sat, 3), "contrast": round(contrast, 1)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Generér et nummereret kontaktark og peg på fuld-ramme-kandidater til VLM-inspektion."
    )
    ap.add_argument("media_dir", help="Sti til fotomappe (read-only)")
    ap.add_argument("--out", default="contact_sheet.png", help="Output-sti til PNG-kontaktark")
    ap.add_argument("--max-items", type=int, default=24, help="Maks. antal fotos i kontaktarket (sampled jævnt)")
    ap.add_argument("--cols", type=int, default=4, help="Antal kolonner i kontaktarket")
    ap.add_argument("--cell-w", type=int, default=270, help="Bredde pr. celle i px")
    ap.add_argument("--cell-h", type=int, default=360, help="Højde pr. celle i px")
    ap.add_argument("--json-out", default=None, help="Valgfri JSON-manifest-sti")
    args = ap.parse_args(argv)
    from PIL import Image, ImageDraw, ImageOps

    mdir = Path(args.media_dir).expanduser().resolve()
    if not mdir.is_dir():
        print(json.dumps({"ok": False, "error": f"Fotomappe ikke fundet: {mdir}"}), file=sys.stderr)
        return 1

    all_files = sorted(
        p for p in mdir.iterdir()
        if p.is_file() and p.suffix.lower() in IMG_EXTS and not p.name.startswith(".")
    )
    if not all_files:
        print(json.dumps({"ok": False, "error": f"Ingen understøttede fotos fundet i {mdir}"}), file=sys.stderr)
        return 1

    limit = max(1, int(args.max_items))
    if len(all_files) > limit:
        step = len(all_files) / float(limit)
        selected = [all_files[min(len(all_files) - 1, int(round(i * step)))] for i in range(limit)]
    else:
        selected = all_files

    cols = max(1, int(args.cols))
    rows = math.ceil(len(selected) / float(cols))
    cw, ch = max(80, int(args.cell_w)), max(80, int(args.cell_h))
    sheet = Image.new("RGB", (cols * cw, rows * ch), (14, 14, 18))
    draw = ImageDraw.Draw(sheet)
    font = _load_font(15)

    items = []
    for idx, fp in enumerate(selected, 1):
        try:
            with Image.open(fp) as raw:
                im = ImageOps.exif_transpose(raw).convert("RGB")
                orig_w, orig_h = im.size
                metrics = _photo_metrics(im)
                thumb = ImageOps.fit(im, (cw, ch), method=Image.Resampling.LANCZOS)
        except Exception as exc:
            items.append({"index": idx, "path": str(fp), "name": fp.name, "error": str(exc)})
            continue
        col, row = (idx - 1) % cols, (idx - 1) // cols
        x, y = col * cw, row * ch
        sheet.paste(thumb, (x, y))
        draw.rectangle([x, y, x + cw, y + 24], fill=(8, 8, 12))
        draw.text((x + 6, y + 4), f"#{idx:02d} {fp.name[:20]}", fill=(255, 240, 120), font=font)
        items.append({
            "index": idx,
            "name": fp.name,
            "path": str(fp),
            "size": [orig_w, orig_h],
            "aspect": round(orig_w / max(1.0, orig_h), 3),
            **metrics,
        })

    out_p = Path(args.out).expanduser().resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_p, format="PNG")

    valid = [it for it in items if "error" not in it]
    # Pick diverse full-frame candidates: highest saturation, highest contrast, darkest/moodiest, brightest
    picks: list[dict] = []
    seen_p: set[str] = set()
    for label, key_fn in [
        ("most_vivid_color", lambda x: -x["sat"]),
        ("highest_contrast", lambda x: -x["contrast"]),
        ("brightest_backlit_candidate", lambda x: -x["luma"]),
        ("darkest_moody_candidate", lambda x: x["luma"]),
    ]:
        for cand in sorted(valid, key=key_fn):
            if cand["path"] not in seen_p:
                seen_p.add(cand["path"])
                picks.append({"role": label, "index": cand["index"], "name": cand["name"], "path": cand["path"]})
                break

    summary = {
        "ok": True,
        "mediaDir": str(mdir),
        "totalPhotosFound": len(all_files),
        "sampledCount": len(valid),
        "contactSheetPath": str(out_p),
        "sheetSize": list(sheet.size),
        "fullFrameCandidates": picks,
        "items": items,
    }
    if args.json_out:
        jp = Path(args.json_out).expanduser().resolve()
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(json.dumps({k: v for k, v in summary.items() if k != "items"}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
