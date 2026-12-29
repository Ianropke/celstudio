"""Regression tests for CelStudio PR 6A: strict RFC 6902 design_critic, motion_pack fallbackReason & style_packs fail-closed."""

from __future__ import annotations

import sys
from pathlib import Path

from engine.design_critic import apply_json_patch, run_design_critique
from engine.mcp_envelope import StudioToolError
from engine.motion_pack import MOTION_PACK_PRESETS, render_motion_pack_sequence
from engine.style_packs import mcp_style_pack, render_style_pack_contact_sheet

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_design_critic_strict_rfc6902_and_box_validation() -> None:
    # add with "-" appends to list
    res = apply_json_patch({"items": [1, 2]}, [{"op": "add", "path": "/items/-", "value": 3}])
    assert res["items"] == [1, 2, 3]

    # replace on nonexistent dict key must fail
    try:
        apply_json_patch({"a": 1}, [{"op": "replace", "path": "/missing", "value": 99}])
        raise AssertionError("Expected StudioToolError on replace of missing key")
    except StudioToolError as exc:
        assert exc.code == "INVALID_ARGUMENTS"

    # malformed box must raise StudioToolError, not IndexError
    try:
        run_design_critique({"overlays": [{"id": "o1", "box": [0.1, 0.2]}]})
        raise AssertionError("Expected StudioToolError on short box")
    except StudioToolError as exc:
        assert exc.code == "INVALID_ARGUMENTS"

    # deduplicate conflicting patches on same path in a single round
    crit = run_design_critique({
        "overlays": [{"id": "o1", "box": [0.01, 0.2, 0.5, 0.4], "color": "#FFFFFF", "bg_color": "#000000", "requires_light_match": True}],
        "face_boxes": [{"box": [0.05, 0.2, 0.45, 0.4], "start_sec": 0.0, "end_sec": 5.0}],
        "plate_luma": 20.0,
    })
    box_patches = [p for p in crit["rfc6902_patches"] if p["path"] == "/overlays/0/box"]
    assert len(box_patches) == 1
    assert not any("luma_match_target" in p["path"] for p in crit["rfc6902_patches"])


def test_motion_pack_reports_fallback_reason() -> None:
    res = render_motion_pack_sequence(
        MOTION_PACK_PRESETS["editorial_kinetic_ribbon"],
        width=160,
        height=240,
        fps=12,
        duration_ms=300,
        prefer_chrome=True,
        motion_anchor={"id": "a1", "tracking": {"fps": 12, "points": []}},
    )
    assert res["backend"] == "software_compositor"
    assert res["fallbackReason"] == "anchor_bound_software_mode"


def test_style_packs_fail_closed_and_apply_copy() -> None:
    try:
        render_style_pack_contact_sheet("wedding_editorial", title="Test", plate_image="/nonexistent/plate.png")
        raise AssertionError("Expected StudioToolError for missing platePath")
    except StudioToolError as exc:
        assert exc.code == "TARGET_NOT_FOUND"

    env, _ = mcp_style_pack({"action": "apply", "packId": "wedding_editorial", "targetSpec": {"name": "demo"}})
    assert env["ok"] is True
    assert env["data"]["appliedSpec"]["name"] == "demo"
    assert "look_lut" in env["data"]["appliedSpec"]


if __name__ == "__main__":
    test_design_critic_strict_rfc6902_and_box_validation()
    test_motion_pack_reports_fallback_reason()
    test_style_packs_fail_closed_and_apply_copy()
    print("[PASS] test_pr6a_p2_stabilization")
