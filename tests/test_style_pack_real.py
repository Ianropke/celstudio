"""Red-green tests for Point 1: style_pack unified motion_pack renderer, real fonts, distinct layout & motion."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.style_packs import render_style_pack_contact_sheet


def _split_3_cells(sheet_img) -> list[np.ndarray]:
    arr = np.asarray(sheet_img.convert("RGB"), dtype=np.float32)
    header_h, pad, cell_w, cell_h = 44, 12, 300, 533
    y0, y1 = header_h + pad + 4, header_h + pad + cell_h - 4
    return [arr[y0:y1, pad + i * (cell_w + pad) + 4 : pad + i * (cell_w + pad) + cell_w - 4] for i in range(3)]


def _luma_centroid_y(cell: np.ndarray, bg: np.ndarray) -> float:
    diff = np.linalg.norm(cell - bg[None, None, :], axis=2)
    mask = diff > 25.0
    if not np.any(mask):
        return 0.5
    ys, _ = np.where(mask)
    return float(np.mean(ys) / max(1, cell.shape[0]))


def test_style_packs_use_shared_motion_pack_renderer_and_differ_in_layout_and_motion() -> None:
    meta_w, sheet_w = render_style_pack_contact_sheet("wedding_editorial", title="IAN & POOJA", subtitle="2026")
    meta_m, sheet_m = render_style_pack_contact_sheet("music_kinetic", title="IAN & POOJA", subtitle="2026")
    assert meta_w.get("renderer") == "motion_pack/2.0"
    assert meta_m.get("renderer") == "motion_pack/2.0"
    assert meta_w["pack"]["typography"]["fontFamily"] == "baskerville_bold"
    assert meta_m["pack"]["typography"]["fontFamily"] == "futura_bold"
    assert meta_w["pack"].get("layout") != meta_m["pack"].get("layout")
    assert meta_w["pack"].get("motionStyle") != meta_m["pack"].get("motionStyle")

    cw = _split_3_cells(sheet_w)
    cm = _split_3_cells(sheet_m)
    assert float(np.mean(np.abs(cw[1] - cm[1]))) > 20.0
    bg_w, bg_m = cw[0][4, 4], cm[0][4, 4]
    dw_intro = float(np.mean(np.abs(cw[1] - cw[0])))
    dm_intro = float(np.mean(np.abs(cm[1] - cm[0])))
    assert dw_intro > 1.0 and dm_intro > 1.0
    assert abs(dw_intro - dm_intro) > 1.0 or abs(_luma_centroid_y(cw[1], bg_w) - _luma_centroid_y(cm[1], bg_m)) > 0.04

    _, sheet_y = render_style_pack_contact_sheet("youtube_editorial", title="CHAPTER ONE", subtitle="Intro")
    cy = _split_3_cells(sheet_y)
    bg_y = cy[0][4, 4]
    assert _luma_centroid_y(cy[1], bg_y) > _luma_centroid_y(cw[1], bg_w) + 0.08
    print("[PASS] test_style_packs_use_shared_motion_pack_renderer_and_differ_in_layout_and_motion")


if __name__ == "__main__":
    test_style_packs_use_shared_motion_pack_renderer_and_differ_in_layout_and_motion()
    print("ALL STYLE_PACK REAL TESTS PASSED")
