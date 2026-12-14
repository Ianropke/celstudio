"""CelStudio v10.0 Agentic Comics Engine: Book Schema, Portable Casting, Separated Artwork/Lettering & Incremental Cache."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from engine.depth_matte import extract_ink_contours
from engine.photo_scout import scout_photo_inbox
from engine.sketch_fusion import apply_paper_texture_overlay, stylize_photo_watercolor
from engine.spiderverse import PALETTE, apply_spiderverse_grade, get_font
from engine.studio_fabric import (
    ASSET_DIRS,
    StudioLibrary,
    atomic_write_json,
    evict_lru_dir_cache,
    from_library_relative_path,
    normalize_asset_type,
    resolve_library_uri,
    sha256_file,
    slugify_id,
    utc_now_iso,
)

COMIC_SCHEMA_VERSION = "comic_book/1.0"
COMIC_ARTWORK_RENDERER_VERSION = "comic_artwork/10.0.0"
DEFAULT_MAX_COMIC_CACHE_MB = 512

PAGE_PRESETS: dict[str, tuple[int, int, int]] = {
    "print_a4_300": (2480, 3508, 300),
    "print_a4_150": (1240, 1754, 150),
    "web_portrait": (1080, 1528, 150),
    "social_4x5": (1080, 1350, 150),
    "square_1x1": (1080, 1080, 150),
}

LAYOUT_TEMPLATES: dict[str, list[list[float]]] = {
    "style_atome_4": [
        [0.0, 0.0, 1.0, 0.31],
        [0.0, 0.31, 0.48, 0.68],
        [0.48, 0.31, 1.0, 0.68],
        [0.0, 0.68, 1.0, 1.0],
    ],
    "euro_grid_6": [
        [0.0, 0.0, 0.5, 0.3333],
        [0.5, 0.0, 1.0, 0.3333],
        [0.0, 0.3333, 0.5, 0.6667],
        [0.5, 0.3333, 1.0, 0.6667],
        [0.0, 0.6667, 0.5, 1.0],
        [0.5, 0.6667, 1.0, 1.0],
    ],
    "splash_hero_3": [
        [0.0, 0.0, 1.0, 0.58],
        [0.0, 0.58, 0.5, 1.0],
        [0.5, 0.58, 1.0, 1.0],
    ],
    "widescreen_3": [
        [0.0, 0.0, 1.0, 0.3333],
        [0.0, 0.3333, 1.0, 0.6667],
        [0.0, 0.6667, 1.0, 1.0],
    ],
    "grid_2x2": [
        [0.0, 0.0, 0.5, 0.5],
        [0.5, 0.0, 1.0, 0.5],
        [0.0, 0.5, 0.5, 1.0],
        [0.5, 0.5, 1.0, 1.0],
    ],
    "single_splash": [
        [0.0, 0.0, 1.0, 1.0],
    ],
}

BUBBLE_STYLES: tuple[str, ...] = ("speech", "thought", "shout", "caption", "sfx")


def _hex_rgb(val: Any, default: tuple[int, int, int] = (251, 248, 241)) -> tuple[int, int, int]:
    if isinstance(val, (tuple, list)) and len(val) >= 3:
        return (int(val[0]), int(val[1]), int(val[2]))
    s = str(val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def comics_root(root: str | Path) -> Path:
    return (Path(root).resolve() / "comics").resolve()


def book_dir(root: str | Path, book_id: str) -> Path:
    return (comics_root(root) / slugify_id(book_id)).resolve()


def book_path(root: str | Path, book_id: str) -> Path:
    return book_dir(root, book_id) / "book.json"


def comic_cache_root(root: str | Path) -> Path:
    return (Path(root).resolve() / ".comic_cache").resolve()


def book_cache_dir(root: str | Path, book_id: str) -> Path:
    return comic_cache_root(root) / slugify_id(book_id)


def safe_book_subpath(bdir: Path, rel_path: str) -> Path:
    raw = str(rel_path or "").strip()
    if not raw:
        raise ValueError("Empty book-relative path.")
    p = Path(raw)
    if p.is_absolute():
        raise ValueError(f"Absolute path not permitted inside portable book.json: {raw}")
    cand = (bdir / p).resolve()
    bdir_abs = bdir.resolve()
    if cand != bdir_abs and not str(cand).startswith(str(bdir_abs) + os.sep):
        raise ValueError(f"Path traversal outside comic book directory: {raw}")
    return cand


def _resolve_page_preset(preset_name: str | None) -> tuple[str, int, int, int]:
    key = str(preset_name or "web_portrait").strip()
    if key in PAGE_PRESETS:
        w, h, dpi = PAGE_PRESETS[key]
        return key, w, h, dpi
    return "web_portrait", *PAGE_PRESETS["web_portrait"]


def resolve_page_dimensions(book: dict[str, Any], page: dict[str, Any] | None = None) -> tuple[int, int, int]:
    preset = (page or {}).get("pagePreset") or book.get("pagePreset") or "web_portrait"
    _, pw, ph, dpi = _resolve_page_preset(preset)
    w = int((page or {}).get("width") or book.get("width") or pw)
    h = int((page or {}).get("height") or book.get("height") or ph)
    d = int((page or {}).get("dpi") or book.get("dpi") or dpi)
    return max(200, w), max(200, h), max(72, d)


def load_comic_book(root: str | Path, book_id: str) -> dict[str, Any]:
    bp = book_path(root, book_id)
    if not bp.exists():
        raise FileNotFoundError(f"Comic book '{book_id}' not found at {bp}")
    return json.loads(bp.read_text(encoding="utf-8"))


def save_comic_book(root: str | Path, book: dict[str, Any]) -> Path:
    bid = slugify_id(book["id"])
    book["id"] = bid
    book["schemaVersion"] = COMIC_SCHEMA_VERSION
    book["updatedAt"] = utc_now_iso()
    bp = book_path(root, bid)
    bp.parent.mkdir(parents=True, exist_ok=True)
    (bp.parent / "assets").mkdir(parents=True, exist_ok=True)
    atomic_write_json(bp, book)
    return bp


def list_comic_books(root: str | Path) -> list[dict[str, Any]]:
    croot = comics_root(root)
    if not croot.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for sub in sorted(croot.iterdir()):
        if not sub.is_dir():
            continue
        bp = sub / "book.json"
        if not bp.exists():
            continue
        try:
            doc = json.loads(bp.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append(
            {
                "id": doc.get("id", sub.name),
                "title": doc.get("title", sub.name),
                "pagePreset": doc.get("pagePreset", "web_portrait"),
                "locked": bool(doc.get("locked", False)),
                "pageCount": len(doc.get("pages") or []),
                "panelCount": sum(len(p.get("panels") or []) for p in (doc.get("pages") or [])),
                "updatedAt": doc.get("updatedAt"),
            }
        )
    return out


def load_comic_book_for_edit(
    root: str | Path,
    book_id: str,
    *,
    page_id: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Centralized HTTP 423 lock guard for all mutating comic book & QA auto-fix calls."""
    book = load_comic_book(root, book_id)
    if book.get("locked") is True and not force:
        raise PermissionError(
            f"HTTP 423: Comic book '{book.get('id', book_id)}' is locked. Unlock it before editing (or pass force=True)."
        )
    if page_id:
        for pg in book.get("pages") or []:
            if pg.get("id") == page_id and pg.get("locked") is True and not force:
                raise PermissionError(
                    f"HTTP 423: Comic page '{page_id}' in '{book.get('id', book_id)}' is locked (or pass force=True)."
                )
    return book


def set_comic_lock(
    root: str | Path,
    book_id: str,
    locked: bool,
    *,
    page_id: str | None = None,
) -> dict[str, Any]:
    book = load_comic_book(root, book_id)
    if page_id:
        found = False
        for pg in book.get("pages") or []:
            if pg.get("id") == page_id:
                pg["locked"] = bool(locked)
                found = True
                break
        if not found:
            raise KeyError(f"Page '{page_id}' not found in comic book '{book_id}'.")
    else:
        book["locked"] = bool(locked)
    save_comic_book(root, book)
    return {
        "ok": True,
        "bookId": book["id"],
        "pageId": page_id,
        "locked": bool(locked),
    }


def _default_artwork(partial: dict[str, Any] | None = None) -> dict[str, Any]:
    art = dict(partial or {})
    crop = dict(art.get("crop") or {})
    return {
        "sourcePath": art.get("sourcePath"),
        "sourceRef": art.get("sourceRef"),
        "crop": {
            "x": float(crop.get("x", 0.5)),
            "y": float(crop.get("y", 0.5)),
            "zoom": max(0.5, float(crop.get("zoom", 1.0))),
        },
        "stylePreset": str(art.get("stylePreset") or "style_atome"),
        "stylePresetRef": art.get("stylePresetRef"),
        "styleParams": dict(art.get("styleParams") or {}),
        "bgColor": str(art.get("bgColor") or "#FFF6E5"),
        "castRefs": list(art.get("castRefs") or []),
        "overlays": [dict(o) for o in (art.get("overlays") or [])],
        "subjectBoxes": [list(b) for b in (art.get("subjectBoxes") or [])],
    }


def _normalize_bubble(raw: dict[str, Any], default_order: int = 1) -> dict[str, Any]:
    b = dict(raw)
    style = str(b.get("style") or "speech").strip().lower()
    if style not in BUBBLE_STYLES:
        style = "speech"
    tail_to = b.get("tailTo")
    if isinstance(tail_to, (list, tuple)) and len(tail_to) >= 2:
        tail_val = [round(float(tail_to[0]), 4), round(float(tail_to[1]), 4)]
    else:
        tail_val = None
    return {
        "id": str(b.get("id") or f"b{default_order}"),
        "order": int(b.get("order") or default_order),
        "style": style,
        "text": str(b.get("text") or ""),
        "speakerRef": b.get("speakerRef"),
        "x": round(float(b.get("x", 0.5)), 4),
        "y": round(float(b.get("y", 0.18)), 4),
        "maxWidth": round(float(b.get("maxWidth", 0.56)), 4),
        "fontSize": int(b.get("fontSize") or (28 if style == "sfx" else 18)),
        "tailTo": tail_val,
        "bgColor": b.get("bgColor"),
        "textColor": b.get("textColor"),
        "strokeColor": b.get("strokeColor"),
    }


def _default_lettering(partial: dict[str, Any] | None = None) -> dict[str, Any]:
    let = dict(partial or {})
    raw_bubbles = list(let.get("bubbles") or [])
    bubbles = [_normalize_bubble(b, idx + 1) for idx, b in enumerate(raw_bubbles)]
    return {"bubbles": bubbles}


def _normalize_panel(raw: dict[str, Any], fallback_rect: list[float], default_order: int) -> dict[str, Any]:
    rect = raw.get("rect") or fallback_rect
    r = [round(float(rect[0]), 5), round(float(rect[1]), 5), round(float(rect[2]), 5), round(float(rect[3]), 5)]
    return {
        "id": str(raw.get("id") or f"p{default_order}"),
        "order": int(raw.get("order") or default_order),
        "rect": r,
        "borderPx": int(raw.get("borderPx") if raw.get("borderPx") is not None else 4),
        "artwork": _default_artwork(raw.get("artwork")),
        "lettering": _default_lettering(raw.get("lettering")),
    }


def create_comic_book(
    root: str | Path,
    book_id: str | None = None,
    *,
    title: str = "Untitled Comic",
    page_preset: str = "web_portrait",
    layout_template: str = "style_atome_4",
    style_preset: str = "style_atome",
    style_preset_ref: str | None = None,
    cast: dict[str, list[str]] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    bid = slugify_id(book_id or title or "comic_book")
    bp = book_path(root, bid)
    if bp.exists() and not overwrite:
        raise FileExistsError(f"Comic book '{bid}' already exists (pass overwrite=True to replace).")
    preset_key, pw, ph, dpi = _resolve_page_preset(page_preset)
    tmpl = layout_template if layout_template in LAYOUT_TEMPLATES else "style_atome_4"
    scale_ref = round(pw / 1080.0, 4)
    book: dict[str, Any] = {
        "schemaVersion": COMIC_SCHEMA_VERSION,
        "id": bid,
        "title": str(title or bid),
        "pagePreset": preset_key,
        "width": pw,
        "height": ph,
        "dpi": dpi,
        "paperColor": "#FBF8F1",
        "marginPx": max(18, int(round(32 * scale_ref))),
        "gutterPx": max(10, int(round(18 * scale_ref))),
        "borderPx": max(2, int(round(4 * scale_ref))),
        "layoutTemplate": tmpl,
        "stylePreset": str(style_preset or "style_atome"),
        "stylePresetRef": style_preset_ref,
        "locked": False,
        "cast": dict(cast or {}),
        "pages": [],
        "createdAt": utc_now_iso(),
        "updatedAt": utc_now_iso(),
    }
    save_comic_book(root, book)
    return {"ok": True, "bookId": bid, "bookPath": str(bp), "book": book}


def _copy_asset_into_book(src_path: Path, assets_dir: Path) -> str:
    assets_dir.mkdir(parents=True, exist_ok=True)
    src_abs = src_path.resolve()
    dst = assets_dir / src_abs.name
    if dst.exists():
        if sha256_file(dst) == sha256_file(src_abs):
            return f"assets/{dst.name}"
        short = sha256_file(src_abs)[:8]
        dst = assets_dir / f"{src_abs.stem}_{short}{src_abs.suffix}"
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    shutil.copy2(src_abs, tmp)
    os.replace(tmp, dst)
    return f"assets/{dst.name}"


def _auto_collect_library_cast(
    library: StudioLibrary,
    requested_cast: dict[str, Any] | None = None,
) -> dict[str, list[str]]:
    cast: dict[str, list[str]] = {
        "character": [],
        "prop": [],
        "location": [],
        "style_preset": [],
        "running_gag": [],
    }
    if requested_cast:
        for k, vals in requested_cast.items():
            try:
                norm_t = normalize_asset_type(k)
            except ValueError:
                continue
            for v in vals or []:
                uri = str(v) if str(v).startswith("studio://") else f"studio://{norm_t}/{slugify_id(str(v))}"
                if uri not in cast[norm_t]:
                    cast[norm_t].append(uri)
        return cast

    for t in cast:
        for doc in library.list_assets(t):
            uri = f"studio://{t}/{doc['id']}"
            cast[t].append(uri)
    return cast


def cast_from_inbox(
    root: str | Path,
    book_id: str,
    media_dir: str | Path,
    *,
    library_root: str | Path | None = None,
    layout_template: str | None = None,
    panels_per_page: int | None = None,
    max_panels: int | None = None,
    style_preset: str | None = None,
    style_preset_ref: str | None = None,
    cast: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Read-only scout a photo inbox, copy selected photos into comic assets/, bind StudioLibrary & build pages."""
    book = load_comic_book_for_edit(root, book_id, force=force)
    bdir = book_dir(root, book["id"])
    assets_dir = bdir / "assets"
    lib = StudioLibrary(library_root)

    # Strict read-only scouting (no contact sheets written anywhere near media_dir)
    manifest = scout_photo_inbox(
        str(media_dir),
        library_root=lib.root,
        make_contact_sheets=False,
        include_videos=False,
        root=str(root),
    )
    all_photos = [
        item for item in (manifest.get("items") or []) if item.get("kind") == "image"
    ]
    if not all_photos:
        raise ValueError(f"No still images found in inbox '{media_dir}'.")

    # Prefer sharp, non-duplicate representatives; fallback cleanly if every frame is blurry
    best_group = [it for it in all_photos if it.get("isBestInGroup", True)] or all_photos
    sharp_picks = [it for it in best_group if not it.get("isBlurry", False)]
    selected = sharp_picks if sharp_picks else sorted(
        best_group, key=lambda it: float(it.get("sharpnessScore") or 0.0), reverse=True
    )
    if max_panels is not None and int(max_panels) > 0:
        selected = selected[: int(max_panels)]

    tmpl_name = layout_template or book.get("layoutTemplate") or "style_atome_4"
    if tmpl_name not in LAYOUT_TEMPLATES:
        tmpl_name = "style_atome_4"
    tmpl_rects = LAYOUT_TEMPLATES[tmpl_name]
    per_page = int(panels_per_page or len(tmpl_rects))
    per_page = max(1, min(len(tmpl_rects), per_page))

    cast_map = _auto_collect_library_cast(lib, cast)
    # Also retain any matched location URIs returned by photo_scout
    for it in selected:
        loc_uri = it.get("matchedLocationUri")
        if loc_uri and loc_uri not in cast_map["location"]:
            cast_map["location"].append(loc_uri)

    eff_style_preset = str(style_preset or book.get("stylePreset") or "style_atome")
    eff_style_ref = style_preset_ref or book.get("stylePresetRef")
    if not eff_style_ref and cast_map.get("style_preset"):
        eff_style_ref = cast_map["style_preset"][0]

    copied_rel_paths: list[str] = []
    for item in selected:
        src_p = Path(item["path"])
        rel = _copy_asset_into_book(src_p, assets_dir)
        copied_rel_paths.append(rel)

    book["layoutTemplate"] = tmpl_name
    book["stylePreset"] = eff_style_preset
    book["stylePresetRef"] = eff_style_ref
    book["cast"] = cast_map

    pages: list[dict[str, Any]] = []
    page_idx = 0
    for start in range(0, len(selected), per_page):
        page_idx += 1
        chunk_items = selected[start : start + per_page]
        chunk_rels = copied_rel_paths[start : start + per_page]
        panels: list[dict[str, Any]] = []
        for idx, (item, rel_path) in enumerate(zip(chunk_items, chunk_rels)):
            rect = tmpl_rects[idx % len(tmpl_rects)]
            panel_cast_refs: list[str] = []
            if cast_map.get("character"):
                panel_cast_refs.append(cast_map["character"][0])
            if item.get("matchedLocationUri"):
                panel_cast_refs.append(item["matchedLocationUri"])
            elif cast_map.get("location"):
                panel_cast_refs.append(cast_map["location"][0])
            panel = _normalize_panel(
                {
                    "id": f"p{page_idx}_{idx + 1}",
                    "order": idx + 1,
                    "rect": rect,
                    "borderPx": book.get("borderPx", 4),
                    "artwork": {
                        "sourcePath": rel_path,
                        "stylePreset": eff_style_preset,
                        "stylePresetRef": eff_style_ref,
                        "castRefs": panel_cast_refs,
                        "overlays": [],
                        "crop": {"x": 0.5, "y": 0.5, "zoom": 1.0},
                    },
                    "lettering": {"bubbles": []},
                },
                rect,
                idx + 1,
            )
            panels.append(panel)
        pages.append(
            {
                "id": f"page_{page_idx}",
                "title": f"Page {page_idx}",
                "layoutTemplate": tmpl_name,
                "locked": False,
                "panels": panels,
            }
        )

    book["pages"] = pages
    save_comic_book(root, book)
    return {
        "ok": True,
        "bookId": book["id"],
        "selectedCount": len(selected),
        "totalInboxImages": len(all_photos),
        "pageCount": len(pages),
        "copiedAssets": copied_rel_paths,
        "cast": cast_map,
        "stylePresetRef": eff_style_ref,
    }


def upsert_comic_page(
    root: str | Path,
    book_id: str,
    page_data: dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any]:
    pid = str(page_data.get("id") or "").strip() or None
    book = load_comic_book_for_edit(root, book_id, page_id=pid, force=force)
    pages = list(book.get("pages") or [])
    if not pid:
        pid = f"page_{len(pages) + 1}"
    tmpl = str(page_data.get("layoutTemplate") or book.get("layoutTemplate") or "style_atome_4")
    if tmpl not in LAYOUT_TEMPLATES:
        tmpl = "style_atome_4"
    tmpl_rects = LAYOUT_TEMPLATES[tmpl]

    existing_idx = next((i for i, pg in enumerate(pages) if pg.get("id") == pid), None)
    raw_panels = page_data.get("panels")
    if raw_panels is None and existing_idx is not None:
        panels = pages[existing_idx].get("panels") or []
    else:
        raw_list = list(raw_panels or [])
        panels = [
            _normalize_panel(rp, tmpl_rects[i % len(tmpl_rects)], i + 1)
            for i, rp in enumerate(raw_list)
        ]

    page_doc = {
        "id": pid,
        "title": str(page_data.get("title") or f"Page {len(pages) + 1}"),
        "layoutTemplate": tmpl,
        "pagePreset": page_data.get("pagePreset"),
        "marginPx": page_data.get("marginPx"),
        "gutterPx": page_data.get("gutterPx"),
        "locked": bool(page_data.get("locked", False)),
        "panels": panels,
    }
    if existing_idx is not None:
        pages[existing_idx] = page_doc
    else:
        pages.append(page_doc)
    book["pages"] = pages
    save_comic_book(root, book)
    return {"ok": True, "bookId": book["id"], "pageId": pid, "panelCount": len(panels)}


def _find_panel(book: dict[str, Any], page_id: str, panel_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    for pg in book.get("pages") or []:
        if pg.get("id") == page_id:
            for pnl in pg.get("panels") or []:
                if pnl.get("id") == panel_id:
                    return pg, pnl
            raise KeyError(f"Panel '{panel_id}' not found on page '{page_id}'.")
    raise KeyError(f"Page '{page_id}' not found in comic book '{book.get('id')}'.")


def upsert_comic_panel(
    root: str | Path,
    book_id: str,
    page_id: str,
    panel_id: str,
    *,
    artwork: dict[str, Any] | None = None,
    lettering: dict[str, Any] | None = None,
    rect: list[float] | None = None,
    order: int | None = None,
    border_px: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    book = load_comic_book_for_edit(root, book_id, page_id=page_id, force=force)
    _, pnl = _find_panel(book, page_id, panel_id)
    if rect is not None and len(rect) == 4:
        pnl["rect"] = [round(float(x), 5) for x in rect]
    if order is not None:
        pnl["order"] = int(order)
    if border_px is not None:
        pnl["borderPx"] = int(border_px)
    if artwork is not None:
        merged_art = dict(pnl.get("artwork") or {})
        merged_art.update(artwork)
        if "crop" in artwork and isinstance(artwork["crop"], dict):
            c = dict(pnl.get("artwork", {}).get("crop") or {})
            c.update(artwork["crop"])
            merged_art["crop"] = c
        pnl["artwork"] = _default_artwork(merged_art)
    if lettering is not None:
        pnl["lettering"] = _default_lettering(lettering)
    save_comic_book(root, book)
    return {"ok": True, "bookId": book["id"], "pageId": page_id, "panelId": panel_id, "panel": pnl}


def upsert_comic_lettering(
    root: str | Path,
    book_id: str,
    page_id: str,
    panel_id: str,
    bubbles: list[dict[str, Any]],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Update ONLY a panel's separated lettering layer without touching panel artwork."""
    book = load_comic_book_for_edit(root, book_id, page_id=page_id, force=force)
    _, pnl = _find_panel(book, page_id, panel_id)
    pnl["lettering"] = _default_lettering({"bubbles": bubbles})
    save_comic_book(root, book)
    return {
        "ok": True,
        "bookId": book["id"],
        "pageId": page_id,
        "panelId": panel_id,
        "bubbleCount": len(pnl["lettering"]["bubbles"]),
    }


def resolve_panel_pixel_rects(
    book: dict[str, Any],
    page: dict[str, Any],
    page_w: int,
    page_h: int,
) -> list[tuple[dict[str, Any], tuple[int, int, int, int]]]:
    margin = int(page.get("marginPx") if page.get("marginPx") is not None else book.get("marginPx", 32))
    gutter = int(page.get("gutterPx") if page.get("gutterPx") is not None else book.get("gutterPx", 18))
    inner_w = max(100, page_w - 2 * margin)
    inner_h = max(100, page_h - 2 * margin)
    half_g = gutter / 2.0

    tmpl = LAYOUT_TEMPLATES.get(page.get("layoutTemplate") or book.get("layoutTemplate") or "style_atome_4") or LAYOUT_TEMPLATES["style_atome_4"]
    panels = sorted(list(page.get("panels") or []), key=lambda p: (int(p.get("order") or 0), str(p.get("id") or "")))
    out: list[tuple[dict[str, Any], tuple[int, int, int, int]]] = []
    for idx, pnl in enumerate(panels):
        rn = pnl.get("rect") or tmpl[idx % len(tmpl)]
        nx0, ny0, nx1, ny1 = [max(0.0, min(1.0, float(v))) for v in rn]
        x0 = margin + nx0 * inner_w + (half_g if nx0 > 0.001 else 0.0)
        y0 = margin + ny0 * inner_h + (half_g if ny0 > 0.001 else 0.0)
        x1 = margin + nx1 * inner_w - (half_g if nx1 < 0.999 else 0.0)
        y1 = margin + ny1 * inner_h - (half_g if ny1 < 0.999 else 0.0)
        ix0, iy0 = int(round(x0)), int(round(y0))
        ix1, iy1 = max(ix0 + 32, int(round(x1))), max(iy0 + 32, int(round(y1)))
        out.append((pnl, (ix0, iy0, ix1, iy1)))
    return out


# ---------- Complete Artwork Cache Keying & Panel Rendering ----------

def _parse_studio_uri_type_id(uri: str) -> tuple[str, str] | None:
    if not uri or not str(uri).startswith("studio://"):
        return None
    parts = [p for p in str(uri)[len("studio://") :].strip("/").split("/") if p]
    if len(parts) < 2 or parts[0] == "media":
        return None
    try:
        return normalize_asset_type(parts[0]), slugify_id(parts[1])
    except ValueError:
        return None


def _hash_studio_uris_recursive(uris: list[str], lib: StudioLibrary) -> dict[str, Any]:
    """Produce deterministic fingerprints of all StudioLibrary manifests + referenced media files."""
    visited_assets: set[tuple[str, str]] = set()
    queue: list[str] = [str(u) for u in uris if u and str(u).startswith("studio://")]
    asset_hashes: dict[str, Any] = {}
    media_hashes: dict[str, str] = {}

    while queue:
        uri = queue.pop(0)
        parsed = _parse_studio_uri_type_id(uri)
        if parsed is not None:
            atype, aid = parsed
            if (atype, aid) in visited_assets:
                continue
            visited_assets.add((atype, aid))
            apath = lib.root / ASSET_DIRS[atype] / f"{aid}.json"
            if apath.exists():
                asset_hashes[f"studio://{atype}/{aid}"] = sha256_file(apath)
                try:
                    doc = json.loads(apath.read_text(encoding="utf-8"))
                except Exception:
                    doc = {}
                # Collect linked asset IDs (e.g. running_gag -> propIds, characterIds)
                for pid in doc.get("propIds") or []:
                    queue.append(f"studio://prop/{slugify_id(str(pid))}")
                for cid in doc.get("characterIds") or []:
                    queue.append(f"studio://character/{slugify_id(str(cid))}")
                # Hash all media file paths declared inside this manifest
                media_vals: list[str] = []
                for fld in ("cutoutPath", "paperTexture", "lutPath"):
                    if doc.get(fld):
                        media_vals.append(str(doc[fld]))
                for fld in ("refImages", "identityRefs", "wardrobeRefs"):
                    for x in doc.get(fld) or []:
                        media_vals.append(str(x))
                pose = doc.get("poseBank")
                if isinstance(pose, list):
                    media_vals.extend(str(x) for x in pose)
                elif isinstance(pose, dict):
                    media_vals.extend(str(v) for v in pose.values())
                for mv in media_vals:
                    if not mv:
                        continue
                    resolved = Path(from_library_relative_path(mv, lib.root))
                    if resolved.exists() and resolved.is_file():
                        media_hashes[f"{atype}/{aid}:{mv}"] = sha256_file(resolved)
            else:
                asset_hashes[f"studio://{atype}/{aid}"] = "MISSING"
        else:
            r = resolve_library_uri(uri, library_root=lib.root)
            media_hashes[uri] = sha256_file(r) if (r and r.exists() and r.is_file()) else "MISSING"

    return {"assets": asset_hashes, "media": media_hashes}


def _resolve_studio_asset_doc(uri: str | None, lib: StudioLibrary) -> dict[str, Any] | None:
    parsed = _parse_studio_uri_type_id(str(uri or ""))
    if not parsed:
        return None
    atype, aid = parsed
    try:
        return lib.get(atype, aid, resolve_paths=True)
    except FileNotFoundError:
        return None


def _resolve_overlay_image_path(
    ov: dict[str, Any],
    bdir: Path,
    lib: StudioLibrary,
) -> Path | None:
    sref = ov.get("studioRef")
    if sref and str(sref).startswith("studio://"):
        parsed = _parse_studio_uri_type_id(str(sref))
        if parsed:
            atype, aid = parsed
            try:
                doc = lib.get(atype, aid, resolve_paths=True)
            except FileNotFoundError:
                doc = None
            if doc:
                if atype == "prop":
                    for cand in [doc.get("cutoutPath"), *(doc.get("refImages") or [])]:
                        if cand and os.path.exists(str(cand)):
                            return Path(str(cand))
                elif atype == "running_gag":
                    for cand in (doc.get("refImages") or []):
                        if cand and os.path.exists(str(cand)):
                            return Path(str(cand))
                    for pid in doc.get("propIds") or []:
                        pdoc = _resolve_studio_asset_doc(f"studio://prop/{pid}", lib)
                        if pdoc:
                            for cand in [pdoc.get("cutoutPath"), *(pdoc.get("refImages") or [])]:
                                if cand and os.path.exists(str(cand)):
                                    return Path(str(cand))
        resolved = resolve_library_uri(str(sref), library_root=lib.root)
        if resolved and resolved.exists() and resolved.is_file() and resolved.suffix.lower() != ".json":
            return resolved
    spath = ov.get("sourcePath")
    if spath:
        cand_p = safe_book_subpath(bdir, str(spath))
        if cand_p.exists() and cand_p.is_file():
            return cand_p
    return None


def compute_panel_artwork_hash(
    panel: dict[str, Any],
    book: dict[str, Any],
    root: str | Path,
    library: StudioLibrary,
    pw: int,
    ph: int,
) -> str:
    """Deterministic SHA-256 over panel artwork ONLY (never includes lettering/lock/title)."""
    art = _default_artwork(panel.get("artwork"))
    bdir = book_dir(root, book["id"])

    # Primary artwork file hash
    src_hash = "NONE"
    if art.get("sourcePath"):
        sp = safe_book_subpath(bdir, str(art["sourcePath"]))
        src_hash = sha256_file(sp) if (sp.exists() and sp.is_file()) else f"MISSING:{art['sourcePath']}"
    elif art.get("sourceRef"):
        rp = resolve_library_uri(str(art["sourceRef"]), library_root=library.root)
        src_hash = sha256_file(rp) if (rp and rp.exists() and rp.is_file()) else f"MISSING:{art['sourceRef']}"

    # Collect every StudioLibrary URI affecting artwork visuals
    uris: list[str] = []
    eff_style_ref = art.get("stylePresetRef") or book.get("stylePresetRef")
    if eff_style_ref:
        uris.append(str(eff_style_ref))
    if art.get("sourceRef"):
        uris.append(str(art["sourceRef"]))
    for cr in art.get("castRefs") or []:
        uris.append(str(cr))

    overlay_specs: list[dict[str, Any]] = []
    for ov in art.get("overlays") or []:
        o_copy = dict(ov)
        if o_copy.get("studioRef"):
            uris.append(str(o_copy["studioRef"]))
        if o_copy.get("sourcePath"):
            op = safe_book_subpath(bdir, str(o_copy["sourcePath"]))
            o_copy["_fileSha256"] = sha256_file(op) if op.exists() else "MISSING"
        overlay_specs.append(o_copy)

    studio_fps = _hash_studio_uris_recursive(uris, library)

    payload = {
        "rendererVersion": COMIC_ARTWORK_RENDERER_VERSION,
        "pw": int(pw),
        "ph": int(ph),
        "sourceHash": src_hash,
        "crop": art["crop"],
        "stylePreset": art["stylePreset"],
        "stylePresetRef": eff_style_ref,
        "styleParams": art["styleParams"],
        "bgColor": art["bgColor"],
        "castRefs": art["castRefs"],
        "overlays": overlay_specs,
        "studioFingerprints": studio_fps,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _apply_comic_style(
    rgb_im: Image.Image,
    style_name: str,
    style_doc: dict[str, Any] | None,
    style_params: dict[str, Any],
) -> Image.Image:
    base_rgba = rgb_im.convert("RGBA")
    palette = dict((style_doc or {}).get("palette") or {})
    film_grade = str((style_doc or {}).get("filmGrade") or "").lower()
    paper_tex = (style_doc or {}).get("paperTexture")

    # Optional tint shift encoded in StudioLibrary style_preset palette
    tint_hex = palette.get("tint") or palette.get("accent") or style_params.get("tint")
    tint_strength = float(style_params.get("tintStrength", palette.get("tintStrength", 0.0)))

    mode = (style_name or "style_atome").strip().lower()
    if mode == "raw" and not film_grade:
        styled = base_rgba
    elif mode == "sunlit_comic" or "spider" in film_grade or "sunlit" in film_grade:
        warm = float(style_params.get("warmBoost", palette.get("warmBoost", 1.10)))
        halftone = float(style_params.get("halftone", 0.18))
        styled = apply_spiderverse_grade(base_rgba, halftone=halftone, grain=0.04, warm_boost=warm).convert("RGBA")
    elif mode == "watercolor_ink" or "watercolor" in film_grade:
        ink_str = float(style_params.get("inkStrength", 0.65))
        warmth = float(style_params.get("warmth", 0.16))
        styled = stylize_photo_watercolor(base_rgba, ink_strength=ink_str, warmth=warmth).convert("RGBA")
    else:
        # Classic Style Atome / Franco-Belgian clean line + flat warm cel shading
        w, h = base_rgba.size
        smooth = base_rgba.convert("RGB").filter(ImageFilter.MedianFilter(size=3))
        smooth = ImageEnhance.Contrast(smooth).enhance(1.12)
        smooth = ImageEnhance.Color(smooth).enhance(1.15)
        quant = smooth.quantize(colors=28, method=Image.Quantize.MEDIANCUT).convert("RGB")
        flat_rgb = Image.blend(smooth, quant, 0.45)
        ink_str = float(style_params.get("inkStrength", 0.85))
        ink = extract_ink_contours(smooth, strength=ink_str, ink_color=(20, 20, 24), transparent_bg=True)
        styled = flat_rgb.convert("RGBA")
        styled.alpha_composite(ink)

    if tint_hex and tint_strength > 0.005:
        tr, tg, tb = _hex_rgb(tint_hex, (255, 220, 140))
        arr = np.asarray(styled, dtype=np.float32)
        amt = max(0.0, min(0.6, tint_strength))
        arr[:, :, 0] = arr[:, :, 0] * (1.0 - amt) + tr * amt
        arr[:, :, 1] = arr[:, :, 1] * (1.0 - amt) + tg * amt
        arr[:, :, 2] = arr[:, :, 2] * (1.0 - amt) + tb * amt
        styled = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")

    paper_str = float(style_params.get("paperStrength", 0.14 if paper_tex else 0.08))
    if paper_tex and os.path.exists(str(paper_tex)):
        styled = apply_paper_texture_overlay(styled, paper_path=str(paper_tex), strength=paper_str)
    elif mode in ("style_atome", "watercolor_ink"):
        styled = apply_paper_texture_overlay(styled, paper_path=None, strength=paper_str)

    return styled


def _fit_crop_image(src_img: Image.Image, pw: int, ph: int, crop: dict[str, Any]) -> Image.Image:
    im = ImageOps.exif_transpose(src_img).convert("RGB")
    sw, sh = im.size
    zoom = max(1.0, float(crop.get("zoom", 1.0)))
    cx = max(0.0, min(1.0, float(crop.get("x", 0.5))))
    cy = max(0.0, min(1.0, float(crop.get("y", 0.5))))

    target_ar = pw / max(1, ph)
    src_ar = sw / max(1, sh)
    if src_ar > target_ar:
        base_h = float(sh)
        base_w = base_h * target_ar
    else:
        base_w = float(sw)
        base_h = base_w / target_ar

    crop_w = max(8.0, base_w / zoom)
    crop_h = max(8.0, base_h / zoom)
    left = max(0.0, min(sw - crop_w, cx * sw - crop_w / 2.0))
    top = max(0.0, min(sh - crop_h, cy * sh - crop_h / 2.0))
    cropped = im.crop((int(round(left)), int(round(top)), int(round(left + crop_w)), int(round(top + crop_h))))
    return cropped.resize((pw, ph), Image.Resampling.LANCZOS)


def render_panel_artwork(
    root: str | Path,
    book: dict[str, Any],
    panel: dict[str, Any],
    pw: int,
    ph: int,
    *,
    library: StudioLibrary | None = None,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
    stats: dict[str, Any] | None = None,
) -> tuple[Image.Image, str, Path]:
    """Return panel artwork PIL RGB image from content-addressed disk cache or render cleanly."""
    lib = library or StudioLibrary()
    art_hash = compute_panel_artwork_hash(panel, book, root, lib, pw, ph)
    cdir = book_cache_dir(root, book["id"])
    cache_file = cdir / f"{art_hash}.png"

    if cache_file.exists():
        try:
            os.utime(cache_file, None)
        except OSError:
            pass
        with Image.open(cache_file) as cim:
            out = cim.convert("RGB")
        if stats is not None:
            stats["artworkCacheHits"] = int(stats.get("artworkCacheHits", 0)) + 1
            stats.setdefault("panelHashes", {})[panel.get("id", "?")] = art_hash
        return out, art_hash, cache_file

    bdir = book_dir(root, book["id"])
    art = _default_artwork(panel.get("artwork"))
    bg_rgb = _hex_rgb(art.get("bgColor"), (255, 246, 229))

    src_file: Path | None = None
    if art.get("sourcePath"):
        cand = safe_book_subpath(bdir, str(art["sourcePath"]))
        if cand.exists() and cand.is_file():
            src_file = cand
    elif art.get("sourceRef"):
        cand = resolve_library_uri(str(art["sourceRef"]), library_root=lib.root)
        if cand and cand.exists() and cand.is_file():
            src_file = cand

    if src_file is not None:
        with Image.open(src_file) as sim:
            fitted = _fit_crop_image(sim, pw, ph, art["crop"])
    else:
        fitted = Image.new("RGB", (pw, ph), bg_rgb)

    eff_style_ref = art.get("stylePresetRef") or book.get("stylePresetRef")
    style_doc = _resolve_studio_asset_doc(eff_style_ref, lib)
    styled = _apply_comic_style(fitted, art.get("stylePreset", "style_atome"), style_doc, art.get("styleParams") or {})

    # Active prop & running_gag overlays composited directly into panel artwork
    overlays = sorted(art.get("overlays") or [], key=lambda o: int(o.get("zIndex", 0)))
    for ov in overlays:
        ov_path = _resolve_overlay_image_path(ov, bdir, lib)
        if not ov_path:
            continue
        with Image.open(ov_path) as oim:
            ov_rgba = ImageOps.exif_transpose(oim).convert("RGBA")
        scale = max(0.04, min(2.0, float(ov.get("scale", 0.25))))
        target_side = max(16, int(round(min(pw, ph) * scale)))
        ow, oh = ov_rgba.size
        if ow >= oh:
            nw = target_side
            nh = max(8, int(round(target_side * oh / max(1, ow))))
        else:
            nh = target_side
            nw = max(8, int(round(target_side * ow / max(1, oh))))
        ov_rgba = ov_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
        rot = float(ov.get("rotation", 0.0))
        if abs(rot) > 0.1:
            ov_rgba = ov_rgba.rotate(rot, resample=Image.Resampling.BICUBIC, expand=True)
        opac = max(0.0, min(1.0, float(ov.get("opacity", 1.0))))
        if opac < 0.999:
            alpha = ov_rgba.getchannel("A").point(lambda a: int(round(a * opac)))
            ov_rgba.putalpha(alpha)
        cx = int(round(float(ov.get("x", 0.5)) * pw))
        cy = int(round(float(ov.get("y", 0.5)) * ph))
        px = cx - ov_rgba.size[0] // 2
        py = cy - ov_rgba.size[1] // 2
        layer = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        layer.paste(ov_rgba, (px, py))
        styled = Image.alpha_composite(styled, layer)
        ov_rgba.close()
        layer.close()

    out_rgb = styled.convert("RGB")
    cdir.mkdir(parents=True, exist_ok=True)
    tmp_cache = cdir / f".{art_hash}.{os.getpid()}.png.tmp"
    out_rgb.save(tmp_cache, format="PNG")
    os.replace(tmp_cache, cache_file)
    evict_lru_dir_cache(comic_cache_root(root), max(32, int(max_cache_mb)) * 1024 * 1024)

    if stats is not None:
        stats["artworkRendered"] = int(stats.get("artworkRendered", 0)) + 1
        stats.setdefault("panelHashes", {})[panel.get("id", "?")] = art_hash
    return out_rgb, art_hash, cache_file


# ---------- Deterministic Shared Bubble Geometry & Separated Lettering ----------

def _wrap_bubble_lines(probe: ImageDraw.ImageDraw, text: str, font, inner_max_w: float) -> tuple[list[str], bool]:
    lines: list[str] = []
    word_overflow = False
    for para in (text or "").replace("\r", "").split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            wlen = probe.textlength(w, font=font)
            if wlen > inner_max_w:
                word_overflow = True
            cand = f"{cur} {w}" if cur else w
            if cur and probe.textlength(cand, font=font) > inner_max_w:
                lines.append(cur)
                cur = w
            else:
                cur = cand
        lines.append(cur)
    return (lines or [""]), word_overflow


def measure_bubble_geometry(
    bubble: dict[str, Any],
    panel_w: int,
    panel_h: int,
) -> dict[str, Any]:
    """Compute exact pixel geometry of a speech/caption/SFX bubble, shared between renderer and QA."""
    b = _normalize_bubble(bubble)
    style = b["style"]
    scale = max(0.35, panel_w / 520.0)
    raw_fs = max(4, int(b["fontSize"]))
    font_px = max(6, int(round(raw_fs * scale)))
    font_kind = "sfx" if style == "sfx" else ("sans" if style == "caption" else "comic")
    font = get_font(font_kind, font_px)

    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    max_w_px = max(48.0, float(b["maxWidth"]) * panel_w)
    pad_x = max(8.0, font_px * (0.45 if style == "caption" else 0.72))
    pad_y = max(6.0, font_px * (0.38 if style == "caption" else 0.52))
    inner_limit = max(20.0, max_w_px - 2.0 * pad_x)

    lines, single_word_overflow = _wrap_bubble_lines(probe, b["text"], font, inner_limit)
    lh = font_px * 1.24
    line_widths = [float(probe.textlength(ln, font=font)) for ln in lines]
    max_line_w = max(line_widths) if line_widths else 0.0

    bw = min(max_w_px, max(44.0, max_line_w + 2.0 * pad_x))
    if single_word_overflow:
        bw = max(bw, max_line_w + 2.0 * pad_x)
    bh = max(font_px * 1.8, len(lines) * lh + 2.0 * pad_y)
    if style == "shout":
        bw *= 1.14
        bh *= 1.18

    cx = float(b["x"]) * panel_w
    cy = float(b["y"]) * panel_h
    x0 = cx - bw / 2.0
    y0 = cy - bh / 2.0
    x1 = cx + bw / 2.0
    y1 = cy + bh / 2.0

    margin_guard = 2.0
    out_of_bounds = (
        x0 < margin_guard
        or y0 < margin_guard
        or x1 > (panel_w - margin_guard)
        or y1 > (panel_h - margin_guard)
    )
    text_overflow = bool(single_word_overflow or (max_line_w > inner_limit + 1.5) or (bh > panel_h * 0.94))

    tail_px = None
    if b.get("tailTo"):
        tx = float(b["tailTo"][0]) * panel_w
        ty = float(b["tailTo"][1]) * panel_h
        tail_px = (tx, ty)
        if tx < 0 or ty < 0 or tx > panel_w or ty > panel_h:
            out_of_bounds = True

    words = [w for w in re.split(r"\s+", b["text"].strip()) if w]
    return {
        "id": b["id"],
        "order": b["order"],
        "style": style,
        "text": b["text"],
        "lines": lines,
        "fontKind": font_kind,
        "fontPx": font_px,
        "rawFontSize": raw_fs,
        "lineHeightPx": lh,
        "centerPx": (cx, cy),
        "boxPx": (x0, y0, x1, y1),
        "normBox": (
            x0 / max(1, panel_w),
            y0 / max(1, panel_h),
            x1 / max(1, panel_w),
            y1 / max(1, panel_h),
        ),
        "tailPx": tail_px,
        "wordCount": len(words),
        "textOverflow": text_overflow,
        "outOfBounds": out_of_bounds,
    }


def draw_panel_lettering(
    panel_rgb: Image.Image,
    lettering: dict[str, Any],
) -> Image.Image:
    """Draw separated speech bubbles, captions, and SFX on a fresh copy of panel artwork."""
    bubbles = list((lettering or {}).get("bubbles") or [])
    if not bubbles:
        return panel_rgb
    pw, ph = panel_rgb.size
    canvas = panel_rgb.convert("RGBA")
    overlay = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    stroke_w = max(2, int(round(min(pw, ph) * 0.0055)))

    for raw_b in sorted(bubbles, key=lambda b: int(b.get("order") or 0)):
        g = measure_bubble_geometry(raw_b, pw, ph)
        style = g["style"]
        x0, y0, x1, y1 = g["boxPx"]
        cx, cy = g["centerPx"]
        bw, bh = x1 - x0, y1 - y0
        font = get_font(g["fontKind"], g["fontPx"])
        ink = str(raw_b.get("strokeColor") or PALETTE["ink"])

        if style == "sfx":
            fg = str(raw_b.get("bgColor") or PALETTE["yellow"])
            accent = PALETTE["coral"]
            lh = g["lineHeightPx"]
            ty0 = cy - (len(g["lines"]) - 1) * lh / 2.0
            for i, ln in enumerate(g["lines"]):
                yy = ty0 + i * lh
                d.text((cx + stroke_w * 1.4, yy + stroke_w * 1.4), ln.upper(), font=font, fill=ink, anchor="mm")
                d.text((cx - stroke_w * 0.7, yy - stroke_w * 0.6), ln.upper(), font=font, fill=accent, anchor="mm")
                d.text((cx, yy), ln.upper(), font=font, fill=fg, stroke_width=max(2, stroke_w), stroke_fill=ink, anchor="mm")
            continue

        bg = str(
            raw_b.get("bgColor")
            or ("#FFF3C4" if style == "caption" else (PALETTE["yellow"] if style == "shout" else "#FFFDF7"))
        )
        fg = str(raw_b.get("textColor") or ink)

        if style == "caption":
            d.rectangle((x0 + stroke_w, y0 + stroke_w, x1 + stroke_w, y1 + stroke_w), fill=ink)
            d.rectangle((x0, y0, x1, y1), fill=bg, outline=ink, width=stroke_w)
        elif style == "shout":
            pts: list[tuple[float, float]] = []
            pts_sh: list[tuple[float, float]] = []
            for i in range(28):
                ang = i / 28.0 * math.pi * 2.0
                mult = 1.06 if i % 2 == 0 else 0.84
                px = cx + math.cos(ang) * (bw * 0.5) * mult
                py = cy + math.sin(ang) * (bh * 0.5) * mult
                pts.append((px, py))
                pts_sh.append((px + stroke_w, py + stroke_w))
            d.polygon(pts_sh, fill=ink)
            d.polygon(pts, fill=bg, outline=ink, width=stroke_w)
        else:
            rad = int(min(max(8, bh * (0.44 if style == "thought" else 0.32)), 48))
            d.rounded_rectangle((x0 + stroke_w, y0 + stroke_w, x1 + stroke_w, y1 + stroke_w), radius=rad, fill=ink)
            d.rounded_rectangle((x0, y0, x1, y1), radius=rad, fill=bg, outline=ink, width=stroke_w)
            tail = g.get("tailPx")
            if tail:
                tx, ty = tail
                base_y = y1 - stroke_w * 0.6 if ty >= cy else y0 + stroke_w * 0.6
                if style == "thought":
                    for frac, rr in ((0.35, max(4, stroke_w * 1.8)), (0.68, max(3, stroke_w * 1.15))):
                        px = cx + (tx - cx) * frac
                        py = base_y + (ty - base_y) * frac
                        d.ellipse((px - rr, py - rr, px + rr, py + rr), fill=bg, outline=ink, width=max(1, stroke_w - 1))
                else:
                    dx_off = max(8.0, min(bw * 0.16, 20.0))
                    anchor_x = max(x0 + dx_off + 6.0, min(x1 - dx_off - 6.0, cx + (tx - cx) * 0.25))
                    tri = [
                        (anchor_x - dx_off * 0.6, base_y),
                        (tx, ty),
                        (anchor_x + dx_off * 0.6, base_y),
                    ]
                    d.polygon(tri, fill=bg)
                    d.line([tri[0], tri[1], tri[2]], fill=ink, width=stroke_w)

        lh = g["lineHeightPx"]
        ty0 = cy - (len(g["lines"]) - 1) * lh / 2.0
        for i, ln in enumerate(g["lines"]):
            d.text((cx, ty0 + i * lh), ln, font=font, fill=fg, anchor="mm")

    canvas.alpha_composite(overlay)
    return canvas.convert("RGB")


def compose_comic_page(
    root: str | Path,
    book: dict[str, Any],
    page_id: str,
    *,
    library_root: str | Path | None = None,
    include_lettering: bool = True,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
    stats: dict[str, Any] | None = None,
) -> tuple[Image.Image, dict[str, Any]]:
    """Compose a single comic page cleanly in memory (releases individual panel buffers as each pastes)."""
    page = next((pg for pg in (book.get("pages") or []) if pg.get("id") == page_id), None)
    if page is None:
        raise KeyError(f"Page '{page_id}' not found in comic book '{book.get('id')}'.")

    lib = StudioLibrary(library_root)
    page_w, page_h, dpi = resolve_page_dimensions(book, page)
    paper_rgb = _hex_rgb(book.get("paperColor"), (251, 248, 241))
    page_img = Image.new("RGB", (page_w, page_h), paper_rgb)
    draw = ImageDraw.Draw(page_img)

    run_stats: dict[str, Any] = stats if stats is not None else {
        "artworkRendered": 0,
        "artworkCacheHits": 0,
        "panelHashes": {},
    }
    run_stats["pageWidth"] = page_w
    run_stats["pageHeight"] = page_h
    run_stats["dpi"] = dpi

    rects = resolve_panel_pixel_rects(book, page, page_w, page_h)
    for pnl, (x0, y0, x1, y1) in rects:
        pw, ph = x1 - x0, y1 - y0
        art_img, _, _ = render_panel_artwork(
            root, book, pnl, pw, ph, library=lib, max_cache_mb=max_cache_mb, stats=run_stats
        )
        if include_lettering:
            final_panel = draw_panel_lettering(art_img, pnl.get("lettering") or {})
            if final_panel is not art_img:
                art_img.close()
        else:
            final_panel = art_img
        page_img.paste(final_panel, (x0, y0))
        final_panel.close()

        bw = int(pnl.get("borderPx") if pnl.get("borderPx") is not None else book.get("borderPx", 4))
        if bw > 0:
            draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=PALETTE["ink"], width=bw)

    return page_img, run_stats


def render_comic_preview(
    root: str | Path,
    book_id: str,
    *,
    page_id: str | None = None,
    out_path: str | Path | None = None,
    library_root: str | Path | None = None,
    include_lettering: bool = True,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
) -> dict[str, Any]:
    book = load_comic_book(root, book_id)
    pages = book.get("pages") or []
    if not pages:
        raise ValueError(f"Comic book '{book_id}' has no pages to preview.")
    target_pid = page_id or pages[0]["id"]
    img, stats = compose_comic_page(
        root,
        book,
        target_pid,
        library_root=library_root,
        include_lettering=include_lettering,
        max_cache_mb=max_cache_mb,
    )
    if out_path is None:
        out_p = Path(root).resolve() / "exports" / "comics" / book["id"] / f"{target_pid}_preview.png"
    else:
        out_p = Path(out_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_p.with_name(f".{out_p.name}.{os.getpid()}.png.tmp")
    img.save(tmp, format="PNG")
    img.close()
    os.replace(tmp, out_p)
    return {
        "ok": True,
        "bookId": book["id"],
        "pageId": target_pid,
        "previewPath": str(out_p),
        "stats": stats,
    }
