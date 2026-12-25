#!/usr/bin/env python3
"""CelStudio v10.0 Agentic Comics Test Suite (Phase 2 DoD Verification)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import mcp_server  # noqa: E402
from engine.comic_book import (  # noqa: E402
    render_panel_artwork,
    resolve_page_dimensions,
    resolve_panel_pixel_rects,
)
from engine.studio_fabric import StudioLibrary, sha256_file  # noqa: E402


def _call_mcp(name: str, arguments: dict) -> dict:
    res = mcp_server.handle_request({
        "jsonrpc": "2.0",
        "id": 99,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert "result" in res, f"Unexpected MCP response: {res}"
    result = res["result"]
    txt = (result.get("content") or [{}])[0].get("text", "")
    if result.get("isError"):
        raise RuntimeError(txt)
    return json.loads(txt)


def _call_mcp_raw(name: str, arguments: dict) -> dict:
    return mcp_server.handle_request({
        "jsonrpc": "2.0",
        "id": 100,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })["result"]


def _make_rich_photo(path: Path, *, seed: int, gps: tuple[float, float] | None = None, blur: bool = False) -> None:
    rng = np.random.default_rng(seed)
    w, h = 640, 480
    sky = (232, 238, 245)
    im = Image.new("RGB", (w, h), sky)
    d = ImageDraw.Draw(im)
    # Place distinct bright vs dark landmarks across different x-bands below y=180
    # so horizontal-gradient dhash separates all 5 scenes (> 15 bits) while keeping y < 0.35 clean for bubbles
    band = seed % 5
    ground_y = 200 + band * 18
    d.rectangle((0, ground_y, w, h), fill=(195, 185, 170))
    if band == 0:
        d.rectangle((90, 185, 250, 440), fill=(35, 65, 130), outline=(20, 20, 24), width=5)
        d.rectangle((260, 250, 410, 440), fill=(235, 195, 60), outline=(20, 20, 24), width=5)
    elif band == 1:
        d.rectangle((380, 185, 550, 440), fill=(210, 55, 65), outline=(20, 20, 24), width=5)
        d.ellipse((150, 240, 320, 410), fill=(40, 145, 175), outline=(20, 20, 24), width=5)
    elif band == 2:
        for xi in range(110, 520, 75):
            d.rectangle((xi, 210, xi + 42, 430), fill=(45, 50, 60), outline=(240, 220, 160), width=4)
    elif band == 3:
        d.polygon([(320, 180), (500, 430), (140, 430)], fill=(180, 75, 115), outline=(20, 20, 24), width=5)
        d.rectangle((280, 300, 360, 430), fill=(245, 225, 120), outline=(20, 20, 24), width=4)
    else:
        d.ellipse((210, 195, 430, 415), fill=(30, 115, 75), outline=(20, 20, 24), width=5)
        d.rectangle((100, 340, 540, 435), fill=(230, 140, 45), outline=(20, 20, 24), width=4)
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(radius=9.0))
    path.parent.mkdir(parents=True, exist_ok=True)
    if gps is not None:
        exif = Image.Exif()
        lat, lon = gps
        lat_ref = "N" if lat >= 0 else "S"
        lon_ref = "E" if lon >= 0 else "W"
        exif[0x9003] = "2026:07:14 14:22:10"
        exif[0x8825] = {
            1: lat_ref,
            2: (Fraction(abs(lat)).limit_denominator(10000), Fraction(0), Fraction(0)),
            3: lon_ref,
            4: (Fraction(abs(lon)).limit_denominator(10000), Fraction(0), Fraction(0)),
        }
        im.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    else:
        im.save(path, format="JPEG", quality=92)


def _make_cutout_png(path: Path, color: tuple[int, int, int, int], size: int = 120) -> None:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((12, 16, size - 12, size - 16), radius=14, fill=color, outline=(20, 20, 24, 255), width=4)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG")


def _seed_studio_library(lib_dir: Path, tmp_assets: Path) -> StudioLibrary:
    lib = StudioLibrary(lib_dir)
    char_img = tmp_assets / "ian_ref.jpg"
    _make_rich_photo(char_img, seed=10)
    mug_png = tmp_assets / "fck_mug.png"
    _make_cutout_png(mug_png, (11, 60, 131, 255))  # FCK Royal Blue
    gag_png = tmp_assets / "coffee_spill.png"
    _make_cutout_png(gag_png, (255, 77, 90, 255))  # Coral Red

    lib.upsert("character", {"id": "ian", "name": "Ian", "identityRefs": [str(char_img)]}, copy_media=True)
    lib.upsert("prop", {"id": "fck_mug", "name": "FCK Mug", "cutoutPath": str(mug_png)}, copy_media=True)
    lib.upsert(
        "location",
        {"id": "copenhagen", "name": "Copenhagen", "gps": {"lat": 55.6761, "lon": 12.5683, "radiusKm": 15.0}},
    )
    lib.upsert(
        "style_preset",
        {
            "id": "atome_warm",
            "name": "Style Atome Warm",
            "filmGrade": "style_atome",
            "palette": {"tint": "#FFD84D", "tintStrength": 0.08},
        },
    )
    lib.upsert(
        "running_gag",
        {
            "id": "coffee_spill",
            "name": "Morning Coffee Spill",
            "propIds": ["fck_mug"],
            "characterIds": ["ian"],
            "motif": "Spilling coffee right before boarding",
            "refImages": [str(gag_png)],
        },
        copy_media=True,
    )
    return lib


def test_end_to_end_casting_cache_overlays_and_exports():
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            ws = tpath / "cel_ws"
            ws.mkdir()
            mcp_server.ROOT = str(ws)

            lib_dir = tpath / "StudioLibrary"
            inbox = tpath / "inbox_readonly"
            seed_dir = tpath / "seed_media"
            lib = _seed_studio_library(lib_dir, seed_dir)

            # Verify StudioLibrary JSON uses strictly library-relative paths
            mug_raw_json = (lib.root / "props" / "fck_mug.json").read_text(encoding="utf-8")
            assert str(tmp) not in mug_raw_json, "StudioLibrary must store relative paths only"

            # Populate inbox: 5 crisp photos + 1 blurry duplicate
            for i in range(5):
                _make_rich_photo(inbox / f"cph_{i+1:02d}.jpg", seed=100 + i, gps=(55.6761, 12.5683), blur=False)
            _make_rich_photo(inbox / "cph_06_blur.jpg", seed=104, gps=(55.6761, 12.5683), blur=True)

            before_inbox = {
                p.name: (p.stat().st_mtime_ns, sha256_file(p))
                for p in sorted(inbox.iterdir())
            }

            c_res = _call_mcp("comic_book", {
                "action": "create",
                "bookId": "cph_chronicles",
                "title": "Copenhagen Chronicles",
                "pagePreset": "web_portrait",
                "layoutTemplate": "style_atome_4",
                "stylePreset": "style_atome",
                "stylePresetRef": "studio://style_preset/atome_warm",
            })
            assert c_res["ok"] and c_res["bookId"] == "cph_chronicles"

            cast_res = _call_mcp("comic_book", {
                "action": "cast_from_inbox",
                "bookId": "cph_chronicles",
                "mediaDir": str(inbox),
                "libraryRoot": str(lib.root),
                "maxPanels": 5,
            })
            assert cast_res["ok"]
            assert cast_res["selectedCount"] == 5, f"Expected blurry photo filtered out, got {cast_res}"
            assert cast_res["pageCount"] == 2  # 4 panels on page 1 + 1 panel on page 2

            # Verify strict read-only guarantee on inbox + portable book.json
            after_inbox = {
                p.name: (p.stat().st_mtime_ns, sha256_file(p))
                for p in sorted(inbox.iterdir())
            }
            assert before_inbox == after_inbox, "Photo inbox was modified during cast_from_inbox!"
            book_json_txt = (ws / "comics" / "cph_chronicles" / "book.json").read_text(encoding="utf-8")
            assert str(inbox) not in book_json_txt, "Absolute inbox path leaked into book.json!"

            # Compare artwork pixels before vs after adding active prop overlay on page_1 / p1_1
            book_before = _call_mcp("comic_book", {"action": "get", "bookId": "cph_chronicles"})["book"]
            pg1 = book_before["pages"][0]
            pw, ph, _ = resolve_page_dimensions(book_before, pg1)
            pnl1, rect1 = resolve_panel_pixel_rects(book_before, pg1, pw, ph)[0]
            panel_w, panel_h = rect1[2] - rect1[0], rect1[3] - rect1[1]
            no_ov_img, no_ov_hash, _ = render_panel_artwork(ws, book_before, pnl1, panel_w, panel_h, library=lib)
            no_ov_arr = np.asarray(no_ov_img).copy()
            no_ov_img.close()

            _call_mcp("comic_book", {
                "action": "upsert_panel",
                "bookId": "cph_chronicles",
                "pageId": "page_1",
                "panelId": "p1_1",
                "artwork": {
                    "overlays": [
                        {"studioRef": "studio://prop/fck_mug", "x": 0.82, "y": 0.78, "scale": 0.28, "opacity": 1.0, "zIndex": 1}
                    ],
                },
            })
            _call_mcp("comic_book", {
                "action": "upsert_panel",
                "bookId": "cph_chronicles",
                "pageId": "page_2",
                "panelId": "p2_1",
                "artwork": {
                    "overlays": [
                        {"studioRef": "studio://running_gag/coffee_spill", "x": 0.80, "y": 0.75, "scale": 0.25, "opacity": 1.0, "zIndex": 1}
                    ],
                },
            })

            book_after = _call_mcp("comic_book", {"action": "get", "bookId": "cph_chronicles"})["book"]
            pnl1_after = book_after["pages"][0]["panels"][0]
            with_ov_img, with_ov_hash, _ = render_panel_artwork(ws, book_after, pnl1_after, panel_w, panel_h, library=lib)
            with_ov_arr = np.asarray(with_ov_img).copy()
            with_ov_img.close()
            assert with_ov_hash != no_ov_hash
            assert float(np.abs(with_ov_arr.astype(np.int16) - no_ov_arr.astype(np.int16)).mean()) > 0.5, (
                "Active prop overlay must visibly change panel artwork pixels!"
            )

            # Add clean separated lettering across pages
            _call_mcp("comic_book", {
                "action": "upsert_lettering",
                "bookId": "cph_chronicles",
                "pageId": "page_1",
                "panelId": "p1_1",
                "bubbles": [
                    {"id": "b1", "order": 1, "style": "caption", "text": "COPENHAGEN · 08:15", "x": 0.24, "y": 0.16, "maxWidth": 0.42, "fontSize": 16},
                    {"id": "b2", "order": 2, "style": "speech", "text": "Same mug, new train!", "speakerRef": "studio://character/ian", "x": 0.68, "y": 0.22, "maxWidth": 0.46, "fontSize": 16, "tailTo": [0.56, 0.44]},
                ],
            })
            _call_mcp("comic_book", {
                "action": "upsert_lettering",
                "bookId": "cph_chronicles",
                "pageId": "page_2",
                "panelId": "p2_1",
                "bubbles": [
                    {"id": "b1", "order": 1, "style": "sfx", "text": "SPLASH!", "x": 0.50, "y": 0.20, "maxWidth": 0.50, "fontSize": 28},
                ],
            })

            qa = _call_mcp("comic_qa", {
                "action": "validate",
                "bookId": "cph_chronicles",
                "libraryRoot": str(lib.root),
                "detectSubjects": False,
            })
            assert qa["ok"] and qa["errorCount"] == 0, f"Expected clean QA, got: {qa}"

            # Export PNG, O(1)-RAM PDF, and CBZ
            png_res = _call_mcp("comic_export", {"action": "png", "bookId": "cph_chronicles", "libraryRoot": str(lib.root)})
            assert png_res["ok"] and png_res["pageCount"] == 2

            pdf_res = _call_mcp("comic_export", {"action": "pdf", "bookId": "cph_chronicles", "libraryRoot": str(lib.root)})
            assert pdf_res["ok"] and pdf_res["pageCount"] == 2 and pdf_res["streamingO1Ram"] is True
            # All 5 panels were already cached from PNG export -> 0 artwork re-renders during PDF export!
            assert pdf_res["cacheStats"]["artworkRendered"] == 0
            assert pdf_res["cacheStats"]["artworkCacheHits"] == 5
            pdf_bytes = Path(pdf_res["pdfPath"]).read_bytes()
            assert pdf_bytes.startswith(b"%PDF-1.4") and b"%%EOF" in pdf_bytes[-32:]
            assert b"/Count 2" in pdf_bytes
            assert pdf_bytes.count(b"/Type /Page ") == 2

            cbz_res = _call_mcp("comic_export", {"action": "cbz", "bookId": "cph_chronicles", "libraryRoot": str(lib.root)})
            assert cbz_res["ok"] and cbz_res["pageCount"] == 2
            with zipfile.ZipFile(cbz_res["cbzPath"], "r") as zf:
                names = set(zf.namelist())
                assert {"ComicInfo.xml", "page_001.png", "page_002.png"} <= names
                cxml = zf.read("ComicInfo.xml").decode("utf-8")
                assert "<PageCount>2</PageCount>" in cxml

            # (a) Editing speech bubble text & position triggers 0 artwork re-renders!
            preview_before = ws / "exports" / "comics" / "cph_chronicles" / "page_1_prev_a.png"
            _call_mcp("comic_book", {
                "action": "upsert_lettering",
                "bookId": "cph_chronicles",
                "pageId": "page_1",
                "panelId": "p1_1",
                "bubbles": [
                    {"id": "b1", "order": 1, "style": "caption", "text": "COPENHAGEN · 08:17", "x": 0.25, "y": 0.16, "maxWidth": 0.42, "fontSize": 16},
                    {"id": "b2", "order": 2, "style": "speech", "text": "Coffee first, script second!", "speakerRef": "studio://character/ian", "x": 0.65, "y": 0.25, "maxWidth": 0.50, "fontSize": 16, "tailTo": [0.55, 0.48]},
                ],
            })
            png_after_bubble = _call_mcp("comic_export", {
                "action": "png", "bookId": "cph_chronicles", "libraryRoot": str(lib.root), "outDir": str(tpath / "out_after_bubble"),
            })
            assert png_after_bubble["cacheStats"]["artworkRendered"] == 0, f"Bubble edit must trigger 0 artwork rerenders: {png_after_bubble['cacheStats']}"
            assert png_after_bubble["cacheStats"]["artworkCacheHits"] == 5
            # Verify visual output actually changed on page 1 due to edited lettering
            p1_a = np.asarray(Image.open(png_res["pages"][0]))
            p1_b = np.asarray(Image.open(png_after_bubble["pages"][0]))
            assert float(np.abs(p1_a.astype(np.int16) - p1_b.astype(np.int16)).mean()) > 0.05

            # (b) Editing 1 panel's crop recomputes ONLY that 1 panel
            _call_mcp("comic_book", {
                "action": "upsert_panel",
                "bookId": "cph_chronicles",
                "pageId": "page_1",
                "panelId": "p1_2",
                "artwork": {"crop": {"x": 0.5, "y": 0.5, "zoom": 1.45}},
            })
            png_after_1panel = _call_mcp("comic_export", {
                "action": "png", "bookId": "cph_chronicles", "libraryRoot": str(lib.root), "outDir": str(tpath / "out_1panel"),
            })
            assert png_after_1panel["cacheStats"]["artworkRendered"] == 1
            assert png_after_1panel["cacheStats"]["artworkCacheHits"] == 4

            # (c) Updating StudioLibrary prop image invalidates ONLY panels using that prop (p1_1 directly, p2_1 via running_gag.propIds)
            new_mug = seed_dir / "fck_mug_v2.png"
            _make_cutout_png(new_mug, (56, 217, 245, 255))
            lib.upsert("prop", {"id": "fck_mug", "name": "FCK Mug V2", "cutoutPath": str(new_mug)}, copy_media=True)
            png_after_prop = _call_mcp("comic_export", {
                "action": "png", "bookId": "cph_chronicles", "libraryRoot": str(lib.root), "outDir": str(tpath / "out_prop"),
            })
            assert png_after_prop["cacheStats"]["artworkRendered"] == 2, f"Expected p1_1 + p2_1 invalidated: {png_after_prop['cacheStats']}"
            assert png_after_prop["cacheStats"]["artworkCacheHits"] == 3

            # (d) Updating StudioLibrary style_preset manifest invalidates all panels bound to it
            lib.upsert(
                "style_preset",
                {"id": "atome_warm", "name": "Style Atome Gold", "filmGrade": "style_atome", "palette": {"tint": "#FF8C24", "tintStrength": 0.22}},
            )
            png_after_style = _call_mcp("comic_export", {
                "action": "png", "bookId": "cph_chronicles", "libraryRoot": str(lib.root), "outDir": str(tpath / "out_style"),
            })
            assert png_after_style["cacheStats"]["artworkRendered"] == 5
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v10.0 E2E inbox casting (read-only/portable), active overlays, 0-rerender bubbles, StudioLibrary invalidation & O(1) PDF/CBZ/PNG")


def test_qa_detection_bounded_autofix_and_423_lock():
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            ws = tpath / "cel_ws"
            ws.mkdir()
            mcp_server.ROOT = str(ws)
            lib = _seed_studio_library(tpath / "StudioLibrary", tpath / "seed_media")

            qa_inbox = tpath / "qa_inbox"
            img_p = qa_inbox / "sample.jpg"
            _make_rich_photo(img_p, seed=202)
            _call_mcp("comic_book", {
                "action": "create", "bookId": "qa_book", "title": "QA Stress Test", "pagePreset": "web_portrait",
            })
            _call_mcp("comic_book", {
                "action": "cast_from_inbox", "bookId": "qa_book", "mediaDir": str(qa_inbox), "libraryRoot": str(lib.root), "maxPanels": 1,
            })

            # Inject deterministic bugs: subject overlap, bubble overlap, reading-order inversion, tiny/clipped text, broken studio:// ref
            _call_mcp("comic_book", {
                "action": "upsert_panel",
                "bookId": "qa_book",
                "pageId": "page_1",
                "panelId": "p1_1",
                "artwork": {"subjectBoxes": [[0.30, 0.35, 0.70, 0.85]]},
                "lettering": {
                    "bubbles": [
                        {
                            "id": "b_bottom_first",
                            "order": 1,
                            "style": "speech",
                            "text": "I sit too low and overlap the face box!",
                            "speakerRef": "studio://character/nonexistent_person",
                            "x": 0.50,
                            "y": 0.66,
                            "maxWidth": 0.55,
                            "fontSize": 18,
                        },
                        {
                            "id": "b_top_second_overlap",
                            "order": 2,
                            "style": "speech",
                            "text": "SUPERLONGUNBREAKABLECOMICTEXTOUTOFBOUNDS",
                            "x": 0.52,
                            "y": 0.54,
                            "maxWidth": 0.32,
                            "fontSize": 5,
                        },
                    ]
                },
            })

            qa_bad = _call_mcp("comic_qa", {
                "action": "validate", "bookId": "qa_book", "libraryRoot": str(lib.root), "detectSubjects": False,
            })
            assert not qa_bad["ok"]
            codes = {it["code"] for it in qa_bad["issues"]}
            assert "BROKEN_STUDIO_REF" in codes
            assert "BUBBLE_COVERS_SUBJECT" in codes
            assert "BUBBLE_OVERLAP" in codes
            assert "READING_ORDER_BUBBLE" in codes
            assert "TEXT_CLIPPED_OR_OVERFLOW" in codes

            # HTTP 423 Lock Protection
            _call_mcp("comic_book", {"action": "set_lock", "bookId": "qa_book", "locked": True})
            for tool_name, call_args in (
                ("comic_book", {"action": "upsert_lettering", "bookId": "qa_book", "pageId": "page_1", "panelId": "p1_1", "bubbles": []}),
                ("comic_book", {"action": "upsert_panel", "bookId": "qa_book", "pageId": "page_1", "panelId": "p1_1", "order": 1}),
                ("comic_book", {"action": "upsert_page", "bookId": "qa_book", "page": {"id": "page_1"}}),
                ("comic_qa", {"action": "auto_fix", "bookId": "qa_book", "libraryRoot": str(lib.root)}),
            ):
                err_res = _call_mcp_raw(tool_name, call_args)
                assert err_res.get("isError") is True
                assert "HTTP 423" in err_res["content"][0]["text"], f"Expected HTTP 423 on locked book for {tool_name}, got: {err_res}"

            # Unlock and test bounded auto_fix escalation (maxRetries capped at 3; stops instead of looping on broken studio:// ref)
            _call_mcp("comic_book", {"action": "set_lock", "bookId": "qa_book", "locked": False})
            fix_res = _call_mcp("comic_qa", {
                "action": "auto_fix", "bookId": "qa_book", "maxRetries": 99, "libraryRoot": str(lib.root), "detectSubjects": False,
            })
            assert fix_res["maxRetries"] == 3, f"Expected hard cap maxRetries=3, got {fix_res['maxRetries']}"
            assert fix_res["attempts"] <= 3
            assert fix_res["artworkRerenders"] == 0
            assert fix_res["needsHumanReview"] is True and fix_res["escalated"] is True
            rem_codes = {it["code"] for it in fix_res["remainingIssues"]}
            assert "BROKEN_STUDIO_REF" in rem_codes
            assert "READING_ORDER_BUBBLE" not in rem_codes

            # Replace broken ref and verify clean lettering-only auto_fix succeeds within cap
            _call_mcp("comic_book", {
                "action": "upsert_lettering",
                "bookId": "qa_book",
                "pageId": "page_1",
                "panelId": "p1_1",
                "bubbles": [
                    {"id": "b1", "order": 1, "style": "speech", "text": "Covering face on purpose!", "speakerRef": "studio://character/ian", "x": 0.50, "y": 0.55, "maxWidth": 0.42, "fontSize": 16},
                    {"id": "b2", "order": 2, "style": "speech", "text": "I should be below b1!", "speakerRef": "studio://character/ian", "x": 0.50, "y": 0.14, "maxWidth": 0.42, "fontSize": 16},
                ],
            })
            clean_fix = _call_mcp("comic_qa", {
                "action": "auto_fix", "bookId": "qa_book", "maxRetries": 2, "libraryRoot": str(lib.root), "detectSubjects": False,
            })
            assert clean_fix["ok"] is True, f"Expected lettering issues auto-fixed: {clean_fix}"
            assert clean_fix["needsHumanReview"] is False and clean_fix["artworkRerenders"] == 0

            # Also verify panel reading order error detection
            _call_mcp("comic_book", {
                "action": "upsert_page",
                "bookId": "qa_book",
                "page": {
                    "id": "page_2",
                    "layoutTemplate": "grid_2x2",
                    "panels": [
                        {"id": "pa", "order": 1, "rect": [0.0, 0.5, 0.5, 1.0], "artwork": {"sourcePath": "assets/sample.jpg"}},
                        {"id": "pb", "order": 2, "rect": [0.0, 0.0, 0.5, 0.5], "artwork": {"sourcePath": "assets/sample.jpg"}},
                    ],
                },
            })
            qa_panel_order = _call_mcp("comic_qa", {"action": "validate", "bookId": "qa_book", "pageId": "page_2", "libraryRoot": str(lib.root), "detectSubjects": False})
            assert any(it["code"] == "READING_ORDER_PANEL" for it in qa_panel_order["issues"])
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v10.0 Deterministic QA (5 error types + panel order), bounded auto_fix escalation & HTTP 423 lock")


def test_bridge_span_export_and_cutstudio_validation():
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            ws = tpath / "cel_ws"
            ws.mkdir()
            mcp_server.ROOT = str(ws)
            lib = _seed_studio_library(tpath / "StudioLibrary", tpath / "seed_media")

            _make_rich_photo(tpath / "inbox" / "shot_01.jpg", seed=301, gps=(55.6761, 12.5683))
            _make_rich_photo(tpath / "inbox" / "shot_02.jpg", seed=302, gps=(55.6761, 12.5683))
            _call_mcp("comic_book", {"action": "create", "bookId": "motion_book", "title": "Motion Comic", "pagePreset": "web_portrait"})
            _call_mcp("comic_book", {"action": "cast_from_inbox", "bookId": "motion_book", "mediaDir": str(tpath / "inbox"), "libraryRoot": str(lib.root)})
            _call_mcp("comic_book", {
                "action": "upsert_lettering",
                "bookId": "motion_book",
                "pageId": "page_1",
                "panelId": "p1_1",
                "bubbles": [{"id": "b1", "order": 1, "style": "caption", "text": "SCENE ONE", "x": 0.30, "y": 0.16, "maxWidth": 0.45, "fontSize": 16}],
            })

            # (a) Brand-new span_id @ 30 fps with silent AAC audio track + silent tail
            b_new = _call_mcp("comic_export", {
                "action": "bridge_span",
                "bookId": "motion_book",
                "spanId": "comic_new_30fps",
                "fps": 30,
                "aspect": "9:16",
                "secPerPanel": 0.8,
                "silentTailMs": 200,
                "stripAudio": False,
                "hwAccel": False,
                "libraryRoot": str(lib.root),
            })
            assert b_new["ok"] and b_new["fps"] == 30 and not b_new["existingSpanUpdated"]
            assert b_new["probed"]["fps"] == 30.0
            assert b_new["probed"]["hasAudioTrack"] is True
            assert b_new["delivery"]["silentAudioTrack"] is True

            # Invalid fps (29.97 / 60) rejected cleanly
            bad_fps = _call_mcp_raw("comic_export", {
                "action": "bridge_span", "bookId": "motion_book", "fps": 60, "libraryRoot": str(lib.root),
            })
            assert bad_fps.get("isError") is True and "24, 25, or 30" in bad_fps["content"][0]["text"]

            # (b) Cross-studio validation with CutStudio (CI-safe skip if sibling repo absent)
            cut_repo = Path("/Users/ianropke/dev/cutstudio")
            cut_py = cut_repo / ".venv" / "bin" / "python"
            if not (cut_repo.is_dir() and cut_py.is_file()):
                print("[SKIP] Sibling CutStudio repo unavailable in CI; skipping live CutStudio import validation")
                return

            cut_ws = tpath / "cut_ws"
            cut_ws.mkdir()
            seed_clip = cut_ws / "raw_src.mp4"
            subprocess.run([
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=#224466:s=1080x1920:r=30:d=2.0",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(seed_clip),
            ], check=True)

            # Step 1 in CutStudio: create 30 fps project + timeline + export BridgeSpan
            cut_export_script = f"""
import json, shutil
from pathlib import Path
from cutstudio.schema import Timeline, VideoSegment, ClipEntry, ClipsIndex
from cutstudio.project_store import ProjectStore
from cutstudio.bridge import export_bridge_span

ws = Path({repr(str(cut_ws))})
store = ProjectStore(ws)
store.create_project("Reel 30", project_id="reel30", default_fps=30, default_aspect="9:16")
raw_dst = store.resolve_project_root("reel30") / "raw" / "shot.mp4"
raw_dst.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2({repr(str(seed_clip))}, raw_dst)
clip = ClipEntry(
    clip_id="c1", source_path="raw/shot.mp4", duration_sec=2.0,
    width=1080, height=1920, display_width=1080, display_height=1920,
    orientation="vertical", fps=30.0, avg_fps=30.0, has_audio=True,
)
store.save_index("reel30", ClipsIndex(generated_at="2026-12-14T10:00:00Z", clips=[clip]))
tl = Timeline(
    name="Main", fps=30, aspect_ratio="9:16", width=1080, height=1920,
    v1_segments=[VideoSegment(id="seg1", clip_id="c1", in_sec=0.0, out_sec=1.6)]
)
store.save_timeline("reel30", "main", tl, snapshot=False)
res = export_bridge_span(store, "reel30", "main", "seg1", span_id="cut_to_comic_30", library_root={repr(str(lib.root))})
print(json.dumps(res))
"""
            env = {**os.environ, "PYTHONPATH": str(cut_repo)}
            p1 = subprocess.run([str(cut_py), "-c", cut_export_script], env=env, capture_output=True, text=True)
            assert p1.returncode == 0, f"CutStudio export failed: {p1.stderr}\n{p1.stdout}"
            exp_data = json.loads(p1.stdout.strip().splitlines()[-1])
            assert exp_data["ok"] and exp_data["spanId"] == "cut_to_comic_30"

            # Step 2 in CelStudio: deliver motion-comic into that existing CutStudio span_id
            deliv = _call_mcp("comic_export", {
                "action": "bridge_span",
                "bookId": "motion_book",
                "spanId": "cut_to_comic_30",
                "secPerPanel": 0.8,
                "hwAccel": False,
                "libraryRoot": str(lib.root),
            })
            assert deliv["ok"] and deliv["existingSpanUpdated"] is True and deliv["fps"] == 30

            # Step 3 in CutStudio: import BridgeSpan & validate_timeline_qa
            cut_import_script = f"""
import json
from pathlib import Path
from cutstudio.project_store import ProjectStore
from cutstudio.bridge import import_bridge_span
from cutstudio.qa import validate_timeline_qa

ws = Path({repr(str(cut_ws))})
store = ProjectStore(ws)
imp = import_bridge_span(store, "reel30", "cut_to_comic_30", library_root={repr(str(lib.root))})
tl = store.load_timeline("reel30", "main")
idx = store.load_index("reel30")
qa = validate_timeline_qa(tl, idx, store.resolve_project_root("reel30"), timeline_id="main").model_dump()
print(json.dumps({{"import": imp, "qa": qa}}))
"""
            p2 = subprocess.run([str(cut_py), "-c", cut_import_script], env=env, capture_output=True, text=True, check=True)
            imp_out = json.loads(p2.stdout.strip().splitlines()[-1])
            assert imp_out["import"]["ok"] and imp_out["import"]["videoOverride"].startswith("processed/bridges/")
            assert imp_out["qa"]["ok"] is True, f"CutStudio QA failed after comic bridge import: {imp_out['qa']}"
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v10.0 Motion-Comic BridgeSpan/1.0 export (new + existing span, 30 fps + silent AAC) & CutStudio QA round-trip")


def test_native_pdfkit_a4_300dpi_integrity():
    if sys.platform != "darwin" or not shutil.which("swift"):
        print("[SKIP] macOS Swift PDFKit unavailable; skipping native PDFKit verification")
        return
    orig_root = mcp_server.ROOT
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            ws = tpath / "cel_ws"
            ws.mkdir()
            mcp_server.ROOT = str(ws)
            lib = _seed_studio_library(tpath / "StudioLibrary", tpath / "seed_media")

            inbox = tpath / "a4_inbox"
            _make_rich_photo(inbox / "a4_01.jpg", seed=501, gps=(55.6761, 12.5683))
            _make_rich_photo(inbox / "a4_02.jpg", seed=502, gps=(55.6761, 12.5683))

            _call_mcp("comic_book", {
                "action": "create",
                "bookId": "a4_print_book",
                "title": "A4 300DPI Test",
                "pagePreset": "print_a4_300",
                "layoutTemplate": "single_splash",
            })
            cast = _call_mcp("comic_book", {
                "action": "cast_from_inbox",
                "bookId": "a4_print_book",
                "mediaDir": str(inbox),
                "libraryRoot": str(lib.root),
                "panelsPerPage": 1,
            })
            assert cast["pageCount"] == 2

            for pid, pnl_id, line in (
                ("page_1", "p1_1", "PAGE ONE · 300 DPI"),
                ("page_2", "p2_1", "PAGE TWO · A4 STREAM"),
            ):
                _call_mcp("comic_book", {
                    "action": "upsert_lettering",
                    "bookId": "a4_print_book",
                    "pageId": pid,
                    "panelId": pnl_id,
                    "bubbles": [{"id": "b1", "order": 1, "style": "caption", "text": line, "x": 0.30, "y": 0.10, "maxWidth": 0.50, "fontSize": 20}],
                })

            pdf_res = _call_mcp("comic_export", {
                "action": "pdf",
                "bookId": "a4_print_book",
                "libraryRoot": str(lib.root),
            })
            assert pdf_res["ok"] and pdf_res["pageCount"] == 2
            pdf_path = Path(pdf_res["pdfPath"])
            png_out = tpath / "pdfkit_page0.png"

            swift_check = tpath / "check_pdfkit.swift"
            swift_check.write_text(
                """import Foundation
import PDFKit
import AppKit

let pdfUrl = URL(fileURLWithPath: CommandLine.arguments[1])
let pngOut = URL(fileURLWithPath: CommandLine.arguments[2])

guard let doc = PDFDocument(url: pdfUrl),
      let cgDoc = CGPDFDocument(pdfUrl as CFURL) else {
    fputs("Failed to open PDF with PDFKit/CGPDFDocument\\n", stderr)
    exit(2)
}
guard doc.pageCount == 2, cgDoc.numberOfPages == 2 else {
    fputs("Unexpected pageCount: pdfkit=\\(doc.pageCount) cg=\\(cgDoc.numberOfPages)\\n", stderr)
    exit(3)
}
for i in 0..<2 {
    guard let page = doc.page(at: i) else { exit(4) }
    let b = page.bounds(for: .mediaBox)
    guard b.width >= 594.0 && b.width <= 596.5 && b.height >= 840.5 && b.height <= 843.5 else {
        fputs("Unexpected MediaBox on page \\(i): \\(b)\\n", stderr)
        exit(5)
    }
}
guard let p0 = doc.page(at: 0) else { exit(6) }
let thumb = p0.thumbnail(of: NSSize(width: 595, height: 842), for: .mediaBox)
guard let tiff = thumb.tiffRepresentation,
      let rep = NSBitmapImageRep(data: tiff),
      let pngData = rep.representation(using: .png, properties: [:]) else {
    fputs("Failed to rasterize page 0\\n", stderr)
    exit(7)
}
try pngData.write(to: pngOut)
let b0 = p0.bounds(for: .mediaBox)
print("PDFKIT_OK pages=\\(doc.pageCount) cgPages=\\(cgDoc.numberOfPages) mediaBox=\\(b0.width)x\\(b0.height)")
""",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["swift", str(swift_check), str(pdf_path), str(png_out)],
                capture_output=True, text=True, timeout=60,
            )
            assert proc.returncode == 0, f"PDFKit check failed: {proc.stderr}\n{proc.stdout}"
            assert "PDFKIT_OK pages=2 cgPages=2" in proc.stdout
            assert png_out.exists()
            with Image.open(png_out) as rim:
                rw, rh = rim.size
                rstd = float(np.asarray(rim.convert("RGB")).std())
                assert rw >= 590 and rh >= 840, f"Unexpected rasterized PNG size: {rw}x{rh}"
                assert rstd > 5.0, f"Rasterized PDF page appears uniform/blank (std={rstd})"
    finally:
        mcp_server.ROOT = orig_root
    print("[PASS] v10.0 Apple PDFKit & CGPDFDocument 2-page A4 300DPI integrity & rasterization verified")


def test_auto_subject_mask_and_mcp_stdio_dispatch():
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        ws = tpath / "cel_ws"
        ws.mkdir()
        lib = _seed_studio_library(tpath / "StudioLibrary", tpath / "seed_media")

        # Clean sunlit sky + centered foreground silhouette (no explicit subjectBoxes!)
        inbox = tpath / "subj_inbox"
        inbox.mkdir(parents=True)
        subj_img = Image.new("RGB", (640, 480), (242, 240, 234))
        d = ImageDraw.Draw(subj_img)
        d.rectangle((220, 180, 420, 420), fill=(32, 48, 96), outline=(18, 18, 22), width=6)
        d.ellipse((275, 195, 365, 285), fill=(215, 165, 130), outline=(18, 18, 22), width=4)
        subj_img.save(inbox / "portrait_clean.jpg", format="JPEG", quality=94)

        def _stdio_rpc(requests: list[dict]) -> list[dict]:
            payload = "\n".join(json.dumps(r) for r in requests) + "\n"
            proc = subprocess.run(
                [sys.executable, os.path.join(ROOT, "mcp_server.py")],
                input=payload,
                env={**os.environ, "CELSTUDIO_ROOT": str(ws), "STUDIO_MCP_PROFILE": "full"},
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert proc.returncode == 0, f"mcp_server stdio exited {proc.returncode}: {proc.stderr}"
            lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            return [json.loads(ln) for ln in lines]

        resps = _stdio_rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {"action": "create", "bookId": "stdio_book", "title": "Stdio Comic", "pagePreset": "web_portrait", "layoutTemplate": "single_splash"},
            }},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {"action": "cast_from_inbox", "bookId": "stdio_book", "mediaDir": str(inbox), "libraryRoot": str(lib.root)},
            }},
            # Place bubble right over the detected center subject (NO explicit subjectBoxes!)
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {
                    "action": "upsert_lettering", "bookId": "stdio_book", "pageId": "page_1", "panelId": "p1_1",
                    "bubbles": [{"id": "b_center", "order": 1, "style": "speech", "text": "Right on top of face!", "x": 0.50, "y": 0.56, "maxWidth": 0.52, "fontSize": 18}],
                },
            }},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {
                "name": "comic_qa", "arguments": {"action": "validate", "bookId": "stdio_book", "libraryRoot": str(lib.root), "detectSubjects": True},
            }},
            # Lock book & verify HTTP 423 rejection through real stdio MCP
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {"action": "set_lock", "bookId": "stdio_book", "locked": True},
            }},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {"action": "upsert_lettering", "bookId": "stdio_book", "pageId": "page_1", "panelId": "p1_1", "bubbles": []},
            }},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {"action": "set_lock", "bookId": "stdio_book", "locked": False},
            }},
            # Move bubble to clear top sky strip -> QA passes cleanly
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {
                "name": "comic_book", "arguments": {
                    "action": "upsert_lettering", "bookId": "stdio_book", "pageId": "page_1", "panelId": "p1_1",
                    "bubbles": [{"id": "b_sky", "order": 1, "style": "speech", "text": "Clear top sky!", "x": 0.50, "y": 0.10, "maxWidth": 0.52, "fontSize": 18}],
                },
            }},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {
                "name": "comic_qa", "arguments": {"action": "validate", "bookId": "stdio_book", "libraryRoot": str(lib.root), "detectSubjects": True},
            }},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {
                "name": "comic_export", "arguments": {"action": "png", "bookId": "stdio_book", "libraryRoot": str(lib.root)},
            }},
        ])
        by_id = {r["id"]: r for r in resps}
        assert by_id[1]["result"]["serverInfo"]["version"] == "11.2.0"
        tlist = by_id[2]["result"]["tools"]
        assert len(tlist) >= 60
        assert {"comic_book", "comic_qa", "comic_export", "create_film"} <= {t["name"] for t in tlist}
        assert json.loads(by_id[3]["result"]["content"][0]["text"])["ok"]
        assert json.loads(by_id[4]["result"]["content"][0]["text"])["ok"]

        qa_subj = json.loads(by_id[6]["result"]["content"][0]["text"])
        assert not qa_subj["ok"], f"Expected segment_subject_mask to catch center bubble overlap, got: {qa_subj}"
        assert any(it["code"] == "BUBBLE_COVERS_SUBJECT" for it in qa_subj["issues"]), f"Missing BUBBLE_COVERS_SUBJECT: {qa_subj}"

        locked_res = by_id[8]["result"]
        assert locked_res.get("isError") is True and "HTTP 423" in locked_res["content"][0]["text"]

        qa_ok = json.loads(by_id[11]["result"]["content"][0]["text"])
        assert qa_ok["ok"], f"Expected clear sky bubble to pass detectSubjects=True QA, got: {qa_ok}"
        exp_ok = json.loads(by_id[12]["result"]["content"][0]["text"])
        assert exp_ok["ok"] and exp_ok["pageCount"] == 1
    print("[PASS] v10.0 Auto segment_subject_mask QA (no explicit subjectBoxes) & real MCP stdio dispatch (54 tools + HTTP 423)")


def test_prune_caches_mib_and_safety():
    import time

    script = Path(ROOT, "scripts", "prune_caches.py")
    with tempfile.TemporaryDirectory() as tmp:
        tpath = Path(tmp)
        vc = tpath / ".video_cache"
        exp = tpath / "exports"
        sc = tpath / "scenes"
        vc.mkdir()
        exp.mkdir()
        sc.mkdir()
        # Write 3 files of 1 MiB each with distinct mtimes so LRU drops oldest first
        for idx, name in enumerate(("old.bin", "mid.bin", "new.bin")):
            p = vc / name
            p.write_bytes(b"x" * (1024 * 1024))
            os.utime(p, (time.time() - (300 - idx * 100), time.time() - (300 - idx * 100)))
        keep_exp = exp / "keep.mp4"
        keep_exp.write_bytes(b"keep")
        keep_sc = sc / "keep.json"
        keep_sc.write_text("{}", encoding="utf-8")

        dry = subprocess.run(
            [sys.executable, str(script), "--root", str(tpath), "--video-mb", "2", "--dry-run"],
            capture_output=True, text=True, check=True,
        )
        assert "MiB" in dry.stdout and "[dry-run ville rydde]" in dry.stdout
        assert (vc / "old.bin").exists()

        real = subprocess.run(
            [sys.executable, str(script), "--root", str(tpath), "--video-mb", "2"],
            capture_output=True, text=True, check=True,
        )
        assert "PRUNE_OK" in real.stdout and "MiB" in real.stdout
        assert not (vc / "old.bin").exists(), "Oldest cache item should be evicted"
        assert (vc / "mid.bin").exists() and (vc / "new.bin").exists()
        assert keep_exp.exists() and keep_sc.exists()
    print("[PASS] v10.0 scripts/prune_caches.py MiB units, dry-run & LRU eviction safety")


def test_release_script_and_gitignore_hygiene():
    gi = Path(ROOT, ".gitignore").read_text(encoding="utf-8")
    assert ".comic_cache/" in gi and ".scouting/" in gi
    rel_sh = Path(ROOT, "scripts", "release_mac_app.sh").read_text(encoding="utf-8")
    assert 'APP_BUNDLE="${APP_BUNDLE:-/Applications/CelStudio.app/Contents/Resources/celstudio}"' in rel_sh
    assert "tests/test_v100_agentic_comics.py" in rel_sh
    assert "codesign --force --deep --sign -" in rel_sh
    assert "comics/" not in rel_sh, "release_mac_app.sh must never sync or delete comics/"
    assert Path(ROOT, ".appversion").read_text(encoding="utf-8").strip() == "11.2.0"
    print("[PASS] v11.2 Packaging target (/Applications/CelStudio.app), codesign, .appversion=11.2.0 & .gitignore hygiene")


if __name__ == "__main__":
    test_end_to_end_casting_cache_overlays_and_exports()
    test_qa_detection_bounded_autofix_and_423_lock()
    test_bridge_span_export_and_cutstudio_validation()
    test_native_pdfkit_a4_300dpi_integrity()
    test_auto_subject_mask_and_mcp_stdio_dispatch()
    test_prune_caches_mib_and_safety()
    test_release_script_and_gitignore_hygiene()
    print("\nALL CELSTUDIO v10.0 AGENTIC COMICS TESTS PASSED!")
