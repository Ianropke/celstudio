"""Tests for Horizon 2 Item 8: Kontrolleret Design-Critic & Auto-Fix Loop (design_critic/1.0)."""

from __future__ import annotations

from pathlib import Path

from engine.design_critic import (
    DESIGN_CRITIC_SCHEMA_VERSION,
    MAX_ALLOWED_ITERATIONS,
    mcp_design_critic,
    run_bounded_autofix_loop,
    run_design_critique,
)


def _bad_spec() -> dict:
    return {
        "width": 1080,
        "height": 1920,
        "bg_color": "#FFFFFF",
        "plate_luma": 230.0,
        "face_boxes": [{"box": [0.25, 0.20, 0.75, 0.65], "start_sec": 0.0, "end_sec": 5.0}],
        "overlays": [
            {
                "id": "title_1",
                "text": "HELLO",
                "start_sec": 0.5,
                "end_sec": 3.0,
                "font_size": 20,  # too small at 360px
                "color": "#EEEEEE",  # poor contrast on white
                "box": [0.20, 0.30, 0.80, 0.45],  # collides with face
                "requires_light_match": True,
                "luma_match_target": 10.0,
            }
        ],
        "segments": [{"id": "s1", "duration_sec": 10.0}],  # slow pacing
    }


def test_design_critique_and_autofix_converges(tmp_path: Path) -> None:
    spec = _bad_spec()
    rep = run_design_critique(spec)
    assert rep["schema_version"] == DESIGN_CRITIC_SCHEMA_VERSION
    assert rep["score"] < 70.0
    dims = {i["dimension"] for i in rep["issues"]}
    assert {"legibility_360px", "face_collisions", "pacing", "light_match"} <= dims
    assert len(rep["rfc6902_patches"]) >= 4

    res, diff_im = run_bounded_autofix_loop(spec, max_iterations=99, target_score=90.0, history_dir=tmp_path / "hist")
    assert res["max_iterations"] == MAX_ALLOWED_ITERATIONS
    assert res["rounds_executed"] <= 3
    assert res["final_score"] > res["initial_score"]
    assert res["stop_reason"] == "target_score_reached"
    assert diff_im.size[0] > 0
    assert (tmp_path / "hist" / "round_0.json").is_file()
    assert (tmp_path / "hist" / "before_after_diff.png").is_file()


def test_autofix_rollback_on_regression(tmp_path: Path) -> None:
    spec = {"width": 1080, "bg_color": "#000000", "overlays": [{"id": "o", "font_size": 20, "color": "#FFFFFF", "box": [0.1, 0.8, 0.9, 0.9]}]}

    def _eval(s: dict) -> dict:
        if s["overlays"][0]["font_size"] == 20:
            return {"score": 70.0, "issue_count": 1, "rfc6902_patches": [{"op": "replace", "path": "/overlays/0/font_size", "value": 99}]}
        return {"score": 40.0, "issue_count": 2, "rfc6902_patches": []}

    res, _ = run_bounded_autofix_loop(spec, evaluate_fn=_eval, max_iterations=3, target_score=95.0, history_dir=tmp_path / "rb")
    assert res["stop_reason"] == "rollback_on_regression"
    assert res["final_score"] == 70.0
    assert res["final_spec"]["overlays"][0]["font_size"] == 20
    assert res["rollback_history"][-1]["rolled_back"] is True


def test_mcp_design_critic_roundtrip(tmp_path: Path) -> None:
    env, diff_im = mcp_design_critic({"action": "autofix", "targetSpec": _bad_spec(), "historyDir": str(tmp_path / "mc")}, root=tmp_path)
    assert env["ok"] is True
    assert diff_im is not None
    env_rb, _ = mcp_design_critic({"action": "rollback", "historyDir": str(tmp_path / "mc"), "round": 0}, root=tmp_path)
    assert env_rb["ok"] is True
    assert env_rb["data"]["snapshot"]["round"] == 0


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        test_design_critique_and_autofix_converges(p / "t1")
        test_autofix_rollback_on_regression(p / "t2")
        test_mcp_design_critic_roundtrip(p / "t3")
    print("DESIGN_CRITIC_TESTS_OK")
