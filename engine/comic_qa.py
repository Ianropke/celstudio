"""CelStudio v10.0 Deterministic Comic QA & Bounded Auto-Fix Escalation Engine."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from engine.comic_book import (
    DEFAULT_MAX_COMIC_CACHE_MB,
    _default_artwork,
    _normalize_bubble,
    book_dir,
    load_comic_book,
    load_comic_book_for_edit,
    measure_bubble_geometry,
    render_panel_artwork,
    resolve_page_dimensions,
    resolve_panel_pixel_rects,
    safe_book_subpath,
    save_comic_book,
)
from engine.depth_matte import segment_subject_mask
from engine.studio_fabric import StudioLibrary, resolve_library_uri

MAX_AUTO_FIX_RETRIES = 3


def _box_area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, float(box[2]) - float(box[0])) * max(0.0, float(box[3]) - float(box[1]))


def _intersection_area(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix0 = max(float(a[0]), float(b[0]))
    iy0 = max(float(a[1]), float(b[1]))
    ix1 = min(float(a[2]), float(b[2]))
    iy1 = min(float(a[3]), float(b[3]))
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _norm_box_from_list(raw: list[float] | tuple[float, ...]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in raw[:4]]
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def detect_panel_subject_boxes(
    panel: dict[str, Any],
    book: dict[str, Any],
    root: str | Path,
    pw: int,
    ph: int,
    *,
    library: StudioLibrary,
    detect_subjects: bool = True,
) -> list[tuple[float, float, float, float]]:
    """Return normalized [x0, y0, x1, y1] subject/face safe boxes for overlap QA."""
    art = _default_artwork(panel.get("artwork"))
    explicit = [_norm_box_from_list(b) for b in (art.get("subjectBoxes") or []) if len(b) >= 4]
    if explicit:
        return explicit
    if not detect_subjects:
        return []
    if not art.get("sourcePath") and not art.get("sourceRef"):
        return []

    art_img, _, _ = render_panel_artwork(
        root, book, panel, min(360, pw), max(48, int(round(ph * min(360, pw) / max(1, pw)))),
        library=library, max_cache_mb=DEFAULT_MAX_COMIC_CACHE_MB,
    )
    tmp_fd, tmp_png = tempfile.mkstemp(suffix=".png", prefix="cel_cqa_")
    os.close(tmp_fd)
    try:
        art_img.save(tmp_png, format="PNG")
        art_img.close()
        mask, _ = segment_subject_mask(tmp_png, mode="foreground")
        arr = np.asarray(mask)
        fg = arr > 110
        ratio = float(fg.mean())
        if ratio < 0.02 or ratio > 0.72:
            return []
        ys, xs = np.where(fg)
        mh, mw = arr.shape
        x0 = float(xs.min()) / max(1, mw)
        x1 = float(xs.max() + 1) / max(1, mw)
        y0 = float(ys.min()) / max(1, mh)
        y1 = float(ys.max() + 1) / max(1, mh)
        if (x1 - x0) * (y1 - y0) > 0.75:
            return []
        boxes = [(round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4))]
        head_y1 = round(y0 + (y1 - y0) * 0.38, 4)
        if head_y1 > y0 + 0.05:
            boxes.append((round(x0, 4), round(y0, 4), round(x1, 4), head_y1))
        return boxes
    except Exception:
        return []
    finally:
        try:
            art_img.close()
        except Exception:
            pass
        if os.path.exists(tmp_png):
            try:
                os.remove(tmp_png)
            except OSError:
                pass


def _collect_studio_uris_for_validation(
    book: dict[str, Any],
    pages: list[dict[str, Any]],
) -> list[tuple[str | None, str | None, str | None, str]]:
    refs: list[tuple[str | None, str | None, str | None, str]] = []
    if book.get("stylePresetRef"):
        refs.append((None, None, None, str(book["stylePresetRef"])))
    for group_vals in (book.get("cast") or {}).values():
        for u in group_vals or []:
            if str(u).startswith("studio://"):
                refs.append((None, None, None, str(u)))
    for pg in pages:
        pid = pg.get("id")
        for pnl in pg.get("panels") or []:
            pnl_id = pnl.get("id")
            art = pnl.get("artwork") or {}
            for fld in ("sourceRef", "stylePresetRef"):
                if art.get(fld):
                    refs.append((pid, pnl_id, None, str(art[fld])))
            for cr in art.get("castRefs") or []:
                if str(cr).startswith("studio://"):
                    refs.append((pid, pnl_id, None, str(cr)))
            for ov in art.get("overlays") or []:
                if ov.get("studioRef"):
                    refs.append((pid, pnl_id, None, str(ov["studioRef"])))
            for b in (pnl.get("lettering") or {}).get("bubbles") or []:
                if b.get("speakerRef"):
                    refs.append((pid, pnl_id, b.get("id"), str(b["speakerRef"])))
    return refs


def validate_comic_book(
    root: str | Path,
    book_id: str,
    *,
    page_id: str | None = None,
    library_root: str | Path | None = None,
    detect_subjects: bool = True,
    min_font_px: int = 10,
    max_words_per_bubble: int = 32,
    subject_overlap_threshold: float = 0.15,
) -> dict[str, Any]:
    """Deterministically validate a comic book for readability, overlaps, reading order, and ref integrity."""
    book = load_comic_book(root, book_id)
    bdir = book_dir(root, book["id"])
    lib = StudioLibrary(library_root)

    all_pages = list(book.get("pages") or [])
    if page_id:
        pages = [pg for pg in all_pages if pg.get("id") == page_id]
        if not pages:
            raise KeyError(f"Page '{page_id}' not found in comic book '{book_id}'.")
    else:
        pages = all_pages

    issues: list[dict[str, Any]] = []

    def add_issue(
        code: str,
        severity: str,
        message: str,
        *,
        pg_id: str | None = None,
        pnl_id: str | None = None,
        bub_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        issues.append(
            {
                "code": code,
                "severity": severity,
                "pageId": pg_id,
                "panelId": pnl_id,
                "bubbleId": bub_id,
                "message": message,
                "details": details or {},
            }
        )

    if not pages:
        add_issue("NO_PAGES", "error", f"Comic book '{book['id']}' contains 0 pages.")

    # 1. StudioLibrary reference integrity
    checked_uris: set[tuple[str | None, str | None, str | None, str]] = set()
    for pg_id, pnl_id, bub_id, uri in _collect_studio_uris_for_validation(book, pages):
        key = (pg_id, pnl_id, bub_id, uri)
        if key in checked_uris:
            continue
        checked_uris.add(key)
        res = lib.resolve_ref(uri)
        if not res.get("exists"):
            add_issue(
                "BROKEN_STUDIO_REF",
                "error",
                f"Broken StudioLibrary reference: {uri}",
                pg_id=pg_id,
                pnl_id=pnl_id,
                bub_id=bub_id,
                details={"uri": uri, "libraryRoot": str(lib.root)},
            )

    page_summaries: list[dict[str, Any]] = []
    for pg in pages:
        pg_id = pg.get("id")
        page_w, page_h, _ = resolve_page_dimensions(book, pg)
        rects = resolve_panel_pixel_rects(book, pg, page_w, page_h)

        # 2. Panel reading order validation (top->bottom, left->right)
        seen_panel_orders: set[int] = set()
        panel_centers: list[tuple[str, int, float, float]] = []
        for pnl, (x0, y0, x1, y1) in rects:
            p_order = int(pnl.get("order") or 0)
            p_id = pnl.get("id")
            if p_order <= 0 or p_order in seen_panel_orders:
                add_issue(
                    "READING_ORDER_PANEL",
                    "error",
                    f"Duplicate or invalid panel order {p_order} on page '{pg_id}'.",
                    pg_id=pg_id,
                    pnl_id=p_id,
                    details={"order": p_order},
                )
            seen_panel_orders.add(p_order)
            cx = ((x0 + x1) / 2.0) / page_w
            cy = ((y0 + y1) / 2.0) / page_h
            panel_centers.append((str(p_id), p_order, cx, cy))

        for idx in range(len(panel_centers) - 1):
            pid_a, ord_a, ax, ay = panel_centers[idx]
            pid_b, ord_b, bx, by = panel_centers[idx + 1]
            if by < ay - 0.08:
                add_issue(
                    "READING_ORDER_PANEL",
                    "error",
                    f"Panel '{pid_b}' (order {ord_b}) sits above earlier panel '{pid_a}' (order {ord_a}).",
                    pg_id=pg_id,
                    pnl_id=pid_b,
                    details={"prevPanel": pid_a, "prevOrder": ord_a, "nextPanel": pid_b, "nextOrder": ord_b},
                )
            elif abs(by - ay) <= 0.08 and bx < ax - 0.05:
                add_issue(
                    "READING_ORDER_PANEL",
                    "error",
                    f"Panel '{pid_b}' (order {ord_b}) sits left of earlier same-row panel '{pid_a}' (order {ord_a}).",
                    pg_id=pg_id,
                    pnl_id=pid_b,
                    details={"prevPanel": pid_a, "prevOrder": ord_a, "nextPanel": pid_b, "nextOrder": ord_b},
                )

        # 3. Per-panel artwork source, lettering, overlap & reading-order validation
        for pnl, (x0, y0, x1, y1) in rects:
            pnl_id = pnl.get("id")
            pw, ph = x1 - x0, y1 - y0
            art = _default_artwork(pnl.get("artwork"))

            if art.get("sourcePath"):
                try:
                    sp = safe_book_subpath(bdir, str(art["sourcePath"]))
                    if not sp.exists():
                        add_issue(
                            "MISSING_SOURCE_FILE",
                            "error",
                            f"Missing panel artwork file: {art['sourcePath']}",
                            pg_id=pg_id,
                            pnl_id=pnl_id,
                            details={"sourcePath": art["sourcePath"]},
                        )
                except ValueError as exc:
                    add_issue(
                        "MISSING_SOURCE_FILE",
                        "error",
                        str(exc),
                        pg_id=pg_id,
                        pnl_id=pnl_id,
                        details={"sourcePath": art["sourcePath"]},
                    )
            elif not art.get("sourceRef") and not art.get("overlays"):
                add_issue(
                    "EMPTY_PANEL",
                    "warning",
                    f"Panel '{pnl_id}' has no artwork image or overlay.",
                    pg_id=pg_id,
                    pnl_id=pnl_id,
                )

            for ov in art.get("overlays") or []:
                if ov.get("sourcePath"):
                    try:
                        op = safe_book_subpath(bdir, str(ov["sourcePath"]))
                        if not op.exists():
                            add_issue(
                                "MISSING_SOURCE_FILE",
                                "error",
                                f"Missing overlay file: {ov['sourcePath']}",
                                pg_id=pg_id,
                                pnl_id=pnl_id,
                                details={"overlaySourcePath": ov["sourcePath"]},
                            )
                    except ValueError as exc:
                        add_issue("MISSING_SOURCE_FILE", "error", str(exc), pg_id=pg_id, pnl_id=pnl_id)

            bubbles = list((pnl.get("lettering") or {}).get("bubbles") or [])
            if not bubbles:
                continue

            subj_boxes = detect_panel_subject_boxes(
                pnl, book, root, pw, ph, library=lib, detect_subjects=detect_subjects
            )
            min_font_scaled = max(8.0, float(min_font_px) * (pw / 520.0))

            geoms: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for raw_b in sorted(bubbles, key=lambda b: (int(b.get("order") or 0), str(b.get("id") or ""))):
                nb = _normalize_bubble(raw_b)
                g = measure_bubble_geometry(nb, pw, ph)
                geoms.append((nb, g))

                if g["outOfBounds"] or g["textOverflow"] or g["fontPx"] < min_font_scaled:
                    add_issue(
                        "TEXT_CLIPPED_OR_OVERFLOW",
                        "error",
                        f"Bubble '{nb['id']}' overflows panel bounds, clips text, or font is too small ({g['fontPx']}px < {min_font_scaled:.1f}px).",
                        pg_id=pg_id,
                        pnl_id=pnl_id,
                        bub_id=nb["id"],
                        details={
                            "outOfBounds": g["outOfBounds"],
                            "textOverflow": g["textOverflow"],
                            "fontPx": g["fontPx"],
                            "minFontPx": round(min_font_scaled, 2),
                            "normBox": [round(v, 4) for v in g["normBox"]],
                        },
                    )
                if g["wordCount"] > max_words_per_bubble:
                    add_issue(
                        "TEXT_TOO_DENSE",
                        "warning",
                        f"Bubble '{nb['id']}' has {g['wordCount']} words (recommended <= {max_words_per_bubble}).",
                        pg_id=pg_id,
                        pnl_id=pnl_id,
                        bub_id=nb["id"],
                        details={"wordCount": g["wordCount"]},
                    )

                if nb["style"] != "sfx" and subj_boxes:
                    nbox = g["normBox"]
                    b_area = max(1e-6, _box_area(nbox))
                    for sbox in subj_boxes:
                        s_area = max(1e-6, _box_area(sbox))
                        inter = _intersection_area(nbox, sbox)
                        if inter > 0.0 and (
                            (inter / s_area) >= subject_overlap_threshold or (inter / b_area) >= 0.35
                        ):
                            add_issue(
                                "BUBBLE_COVERS_SUBJECT",
                                "error",
                                f"Bubble '{nb['id']}' obscures main subject/face area ({round(100 * inter / s_area, 1)}% of subject box).",
                                pg_id=pg_id,
                                pnl_id=pnl_id,
                                bub_id=nb["id"],
                                details={
                                    "bubbleBox": [round(v, 4) for v in nbox],
                                    "subjectBox": [round(v, 4) for v in sbox],
                                    "subjectOverlapRatio": round(inter / s_area, 4),
                                    "bubbleOverlapRatio": round(inter / b_area, 4),
                                },
                            )
                            break

            # Bubble vs bubble overlap & reading order within panel
            seen_orders: set[int] = set()
            for i, (nb_a, g_a) in enumerate(geoms):
                if nb_a["order"] in seen_orders:
                    add_issue(
                        "READING_ORDER_BUBBLE",
                        "error",
                        f"Duplicate bubble reading order {nb_a['order']} in panel '{pnl_id}'.",
                        pg_id=pg_id,
                        pnl_id=pnl_id,
                        bub_id=nb_a["id"],
                    )
                seen_orders.add(nb_a["order"])

                for nb_b, g_b in geoms[i + 1 :]:
                    inter = _intersection_area(g_a["normBox"], g_b["normBox"])
                    min_a = max(1e-6, min(_box_area(g_a["normBox"]), _box_area(g_b["normBox"])))
                    if inter / min_a > 0.02:
                        add_issue(
                            "BUBBLE_OVERLAP",
                            "error",
                            f"Bubbles '{nb_a['id']}' and '{nb_b['id']}' overlap ({round(100 * inter / min_a, 1)}%).",
                            pg_id=pg_id,
                            pnl_id=pnl_id,
                            bub_id=nb_b["id"],
                            details={"otherBubbleId": nb_a["id"], "overlapRatio": round(inter / min_a, 4)},
                        )

            for i in range(len(geoms) - 1):
                nb_a, _ = geoms[i]
                nb_b, _ = geoms[i + 1]
                if nb_b["y"] < nb_a["y"] - 0.06:
                    add_issue(
                        "READING_ORDER_BUBBLE",
                        "error",
                        f"Bubble '{nb_b['id']}' (order {nb_b['order']}) sits higher than earlier bubble '{nb_a['id']}' (order {nb_a['order']}).",
                        pg_id=pg_id,
                        pnl_id=pnl_id,
                        bub_id=nb_b["id"],
                        details={"prevBubble": nb_a["id"], "prevY": nb_a["y"], "nextY": nb_b["y"]},
                    )
                elif abs(nb_b["y"] - nb_a["y"]) <= 0.06 and nb_b["x"] < nb_a["x"] - 0.06:
                    add_issue(
                        "READING_ORDER_BUBBLE",
                        "error",
                        f"Bubble '{nb_b['id']}' (order {nb_b['order']}) sits left of same-row bubble '{nb_a['id']}' (order {nb_a['order']}).",
                        pg_id=pg_id,
                        pnl_id=pnl_id,
                        bub_id=nb_b["id"],
                        details={"prevBubble": nb_a["id"], "prevX": nb_a["x"], "nextX": nb_b["x"]},
                    )

        page_summaries.append({"pageId": pg_id, "panelCount": len(rects)})

    errors = [it for it in issues if it["severity"] == "error"]
    warnings = [it for it in issues if it["severity"] == "warning"]
    return {
        "ok": len(errors) == 0,
        "bookId": book["id"],
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "issues": issues,
        "pages": page_summaries,
    }


def _candidate_anchor_slots() -> list[tuple[float, float]]:
    slots: list[tuple[float, float]] = []
    for y in (0.13, 0.22, 0.34, 0.50, 0.68, 0.84):
        for x in (0.24, 0.50, 0.76, 0.35, 0.65):
            slots.append((x, y))
    return slots


def auto_fix_comic_book(
    root: str | Path,
    book_id: str,
    *,
    page_id: str | None = None,
    max_retries: int = 2,
    library_root: str | Path | None = None,
    detect_subjects: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Bounded deterministic lettering repair loop (<= 3 retries, 0 artwork rerenders, HTTP 423 safe)."""
    book = load_comic_book_for_edit(root, book_id, page_id=page_id, force=force)
    cap = max(1, min(MAX_AUTO_FIX_RETRIES, int(max_retries)))
    lib = StudioLibrary(library_root)

    attempts = 0
    actions_log: list[str] = []
    report = validate_comic_book(
        root, book["id"], page_id=page_id, library_root=lib.root, detect_subjects=detect_subjects
    )

    while not report["ok"] and attempts < cap:
        attempts += 1
        mutated = False
        book = load_comic_book_for_edit(root, book_id, page_id=page_id, force=force)
        pages = [pg for pg in (book.get("pages") or []) if (not page_id or pg.get("id") == page_id)]

        for pg in pages:
            page_w, page_h, _ = resolve_page_dimensions(book, pg)
            rects = resolve_panel_pixel_rects(book, pg, page_w, page_h)
            for pnl, (x0, y0, x1, y1) in rects:
                pw, ph = x1 - x0, y1 - y0
                bubbles = list((pnl.get("lettering") or {}).get("bubbles") or [])
                if not bubbles:
                    continue
                subj_boxes = detect_panel_subject_boxes(
                    pnl, book, root, pw, ph, library=lib, detect_subjects=detect_subjects
                )

                # Pass 1: Normalize overflowing text & clamp anchors cleanly inside panel
                for b in bubbles:
                    g = measure_bubble_geometry(b, pw, ph)
                    if g["textOverflow"]:
                        new_mw = min(0.84, max(float(b.get("maxWidth", 0.56)), 0.72))
                        new_fs = max(11, int(round(int(b.get("fontSize", 18)) * 0.85)))
                        if new_mw != b.get("maxWidth") or new_fs != b.get("fontSize"):
                            b["maxWidth"] = round(new_mw, 4)
                            b["fontSize"] = new_fs
                            mutated = True
                            actions_log.append(f"fit_text:{pg['id']}/{pnl['id']}/{b['id']}")
                        g = measure_bubble_geometry(b, pw, ph)
                    half_w = (g["normBox"][2] - g["normBox"][0]) / 2.0 + 0.03
                    half_h = (g["normBox"][3] - g["normBox"][1]) / 2.0 + 0.03
                    clamped_x = round(max(half_w, min(1.0 - half_w, float(b.get("x", 0.5)))), 4)
                    clamped_y = round(max(half_h, min(1.0 - half_h, float(b.get("y", 0.18)))), 4)
                    if clamped_x != b.get("x") or clamped_y != b.get("y"):
                        b["x"] = clamped_x
                        b["y"] = clamped_y
                        mutated = True
                        actions_log.append(f"clamp_bounds:{pg['id']}/{pnl['id']}/{b['id']}")
                    if isinstance(b.get("tailTo"), list) and len(b["tailTo"]) >= 2:
                        tx = round(max(0.02, min(0.98, float(b["tailTo"][0]))), 4)
                        ty = round(max(0.02, min(0.98, float(b["tailTo"][1]))), 4)
                        if [tx, ty] != b["tailTo"]:
                            b["tailTo"] = [tx, ty]
                            mutated = True

                # Pass 2: Reposition bubbles overlapping subjectBoxes or other bubbles
                placed_boxes: list[tuple[float, float, float, float]] = []
                for idx, b in enumerate(sorted(bubbles, key=lambda item: int(item.get("order") or 0))):
                    g = measure_bubble_geometry(b, pw, ph)
                    nbox = g["normBox"]

                    def _penalty(cand_box: tuple[float, float, float, float]) -> float:
                        pen = 0.0
                        if cand_box[0] < 0.01 or cand_box[1] < 0.01 or cand_box[2] > 0.99 or cand_box[3] > 0.99:
                            pen += 50.0
                        for pb in placed_boxes:
                            pen += 20.0 * _intersection_area(cand_box, pb) / max(1e-6, _box_area(cand_box))
                        if b.get("style") != "sfx":
                            for sb in subj_boxes:
                                pen += 15.0 * _intersection_area(cand_box, sb) / max(1e-6, _box_area(sb))
                        return pen

                    cur_pen = _penalty(nbox)
                    if cur_pen > 0.05:
                        best_xy = (b["x"], b["y"])
                        best_pen = cur_pen
                        for cx_s, cy_s in _candidate_anchor_slots():
                            trial = dict(b)
                            trial["x"] = cx_s
                            trial["y"] = cy_s
                            tg = measure_bubble_geometry(trial, pw, ph)
                            p_val = _penalty(tg["normBox"]) + 0.01 * (abs(cx_s - b["x"]) + abs(cy_s - b["y"]))
                            if p_val < best_pen - 1e-4:
                                best_pen = p_val
                                best_xy = (cx_s, cy_s)
                        if best_xy != (b["x"], b["y"]):
                            b["x"], b["y"] = round(best_xy[0], 4), round(best_xy[1], 4)
                            g = measure_bubble_geometry(b, pw, ph)
                            nbox = g["normBox"]
                            mutated = True
                            actions_log.append(f"reposition:{pg['id']}/{pnl['id']}/{b['id']}")
                    placed_boxes.append(nbox)

                # Pass 3: Reconcile visual reading order top-to-bottom, left-to-right
                visual_sorted = sorted(
                    bubbles,
                    key=lambda item: (round(float(item.get("y", 0.0)) / 0.12), float(item.get("x", 0.0)), str(item.get("id", ""))),
                )
                for new_ord, b in enumerate(visual_sorted, start=1):
                    if int(b.get("order") or 0) != new_ord:
                        b["order"] = new_ord
                        mutated = True
                        actions_log.append(f"reorder:{pg['id']}/{pnl['id']}/{b['id']}->{new_ord}")
                pnl["lettering"]["bubbles"] = visual_sorted

        if mutated:
            save_comic_book(root, book)

        report = validate_comic_book(
            root, book["id"], page_id=page_id, library_root=lib.root, detect_subjects=detect_subjects
        )
        if not mutated:
            break

    escalated = not report["ok"]
    return {
        "ok": report["ok"],
        "bookId": book["id"],
        "attempts": attempts,
        "maxRetries": cap,
        "artworkRerenders": 0,
        "actionsTaken": actions_log,
        "needsHumanReview": escalated,
        "escalated": escalated,
        "remainingIssues": [it for it in report["issues"] if it["severity"] == "error"],
        "qaReport": report,
    }
