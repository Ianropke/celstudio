#!/usr/bin/env python3
"""CelStudio v11.2.0 Acceptance Suite (Milestone 4): kreativ-indsparker hook, SKILL.md & rules."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ROOT / ".agents"
HOOK_REL = "./skills/kreativ-indsparker/scripts/validate_direction_hook.py"


def _run_hook(payload_text: str, env_override: dict[str, str] | None = None) -> dict[str, Any]:
    env = os.environ.copy()
    if env_override:
        env.update(env_override)
    proc = subprocess.run(
        [sys.executable, HOOK_REL],
        cwd=str(AGENTS_DIR),
        input=payload_text,
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )
    assert proc.returncode == 0, f"Hook must ALWAYS exit 0 (fail-closed), got {proc.returncode}: {proc.stderr}"
    out_line = proc.stdout.strip().splitlines()[-1]
    res = json.loads(out_line)
    assert res.get("decision") in ("allow", "deny"), f"Invalid hook decision JSON: {res}"
    return res


def _write_direction_call(doc: dict[str, Any], path: str = "/tmp/test_direction.json") -> str:
    return json.dumps(
        {
            "toolCall": {
                "name": "write_file",
                "args": {
                    "Path": path,
                    "Content": json.dumps(doc, ensure_ascii=False),
                },
            }
        }
    )


def test_hook_allows_travel_and_hybrid_and_denies_invalid_or_unsafe() -> None:
    # 1) Fail-closed checks: empty input & simulated exception -> exit 0 + deny
    r_empty = _run_hook("")
    assert r_empty["decision"] == "deny"

    r_err = _run_hook(json.dumps({"__simulate_error__": "forced_hook_crash"}))
    assert r_err["decision"] == "deny"

    # 2) Valid travel_film direction.json without beat_map -> allow
    travel_doc = {
        "direction_version": "2.0",
        "film_id": "bavaria_travel",
        "aspect": "9:16",
        "fps": 24,
        "render_profile": "proxy",
        "pacing_mode": "scene_timed",
        "audio_mix": {
            "music_track": {"path": "/tmp/song.m4a", "volume_db": -6.0},
            "voiceover_track": {"path": "/tmp/vo.wav", "volume_db": 0.0, "start_sec": 0.5},
            "keep_clip_ambient": True,
            "ambient_gain_db": -10.0,
            "ducking": {"enabled": True, "threshold_db": -28.0, "reduction_db": -12.0},
        },
        "acts": [{"id": "a1", "segment_range": [0, 2]}],
        "events": {
            "s01": {
                "act_id": "a1",
                "duration_sec": 2.5,
                "source_type": "video",
                "source_video": "/tmp/v1.mp4",
                "trim_start_sec": 0.0,
                "trim_end_sec": 2.5,
                "web_overlays": [
                    {
                        "template": "builtin://location_card",
                        "props": {"location": "Mittenwald", "region": "Bavaria", "x_ratio": 0.12, "y_ratio": 0.22},
                    }
                ],
            },
            "s02": {
                "act_id": "a1",
                "duration_sec": 2.5,
                "source_type": "video",
                "source_video": "/tmp/v2.mp4",
                "web_overlays": [
                    {
                        "template": "builtin://chapter_card",
                        "props": {"chapter_number": "ACT II", "title": "Ridge", "x_ratio": 0.50, "y_ratio": 0.45},
                    }
                ],
            },
        },
        "event_order": ["s01", "s02"],
    }
    r_travel = _run_hook(_write_direction_call(travel_doc, "/tmp/travel_direction.json"))
    assert r_travel["decision"] == "allow", f"Valid travel_film denied: {r_travel}"

    # 3) Valid hybrid direction.json with source_type=video, overlay_layers inside IG 2026 & visual_glue -> allow
    hybrid_doc = {
        "direction_version": "2.0",
        "film_id": "hybrid_ok",
        "aspect": "9:16",
        "fps": 24,
        "visual_glue": {"target_fps": 24, "grain_amount": 0.2, "grade_preset": "film_warm"},
        "acts": [{"id": "a1", "segment_range": [0, 1]}],
        "events": {
            "s01": {
                "act_id": "a1",
                "source_type": "video",
                "source_video": "/tmp/v1.mp4",
                "trim_start_sec": 0.2,
                "trim_end_sec": 1.5,
                "overlay_layers": [
                    {
                        "id": "ov_3d",
                        "source_type": "blender_3d",
                        "blender_3d": {"template": "cel_3d_typography", "params": {"x_ratio": 0.48, "y_ratio": 0.36}},
                        "z_band": "over_subject",
                        "full_canvas": False,
                        "t_start": 0.0,
                        "t_end": 1.0,
                        "transform_start": {"x": 0.48, "y": 0.36, "scale": 0.9, "rotation_deg": -2.0, "opacity": 0.8},
                        "transform_end": {"x": 0.50, "y": 0.34, "scale": 1.0, "rotation_deg": 0.0, "opacity": 1.0},
                        "keyframes": [{"t_sec": 0.5, "x": 0.49, "y": 0.35, "scale": 0.95, "opacity": 0.9}],
                    }
                ],
            }
        },
        "event_order": ["s01"],
    }
    r_hybrid = _run_hook(_write_direction_call(hybrid_doc, "/tmp/hybrid_direction.json"))
    assert r_hybrid["decision"] == "allow", f"Valid hybrid denied: {r_hybrid}"

    # 4) Invalid op "hologram_warp" -> deny
    bad_op = json.loads(json.dumps(hybrid_doc))
    bad_op["events"]["s01"]["global_materials"] = [{"op": "hologram_warp"}]
    r_bad_op = _run_hook(_write_direction_call(bad_op))
    assert r_bad_op["decision"] == "deny", f"Expected deny for hologram_warp: {r_bad_op}"

    # 5) universal_ig_2026 violation on overlay_layers transform_start (x > 0.880 when not full_canvas) -> deny
    bad_ov_x = json.loads(json.dumps(hybrid_doc))
    bad_ov_x["events"]["s01"]["overlay_layers"][0]["transform_start"]["x"] = 0.94
    r_bad_ov_x = _run_hook(_write_direction_call(bad_ov_x))
    assert r_bad_ov_x["decision"] == "deny", f"Expected deny for overlay x=0.94: {r_bad_ov_x}"

    # 6) universal_ig_2026 violation on overlay_layers keyframes (y < 0.148 when not full_canvas) -> deny
    bad_ov_kf = json.loads(json.dumps(hybrid_doc))
    bad_ov_kf["events"]["s01"]["overlay_layers"][0]["keyframes"][0]["y"] = 0.05
    r_bad_ov_kf = _run_hook(_write_direction_call(bad_ov_kf))
    assert r_bad_ov_kf["decision"] == "deny", f"Expected deny for overlay keyframe y=0.05: {r_bad_ov_kf}"

    # full_canvas=True exempts full-frame overlay from margin check -> allow
    full_canvas_ok = json.loads(json.dumps(bad_ov_x))
    full_canvas_ok["events"]["s01"]["overlay_layers"][0]["full_canvas"] = True
    full_canvas_ok["events"]["s01"]["overlay_layers"][0]["transform_start"]["x"] = 0.50
    full_canvas_ok["events"]["s01"]["overlay_layers"][0]["transform_start"]["y"] = 0.90
    r_fc = _run_hook(_write_direction_call(full_canvas_ok))
    assert r_fc["decision"] == "allow", f"Expected allow for full_canvas=True overlay: {r_fc}"

    # 7) Unsafe location_card / chapter_card props outside universal_ig_2026 -> deny
    bad_loc = json.loads(json.dumps(travel_doc))
    bad_loc["events"]["s01"]["web_overlays"][0]["props"]["y_ratio"] = 0.91
    r_bad_loc = _run_hook(_write_direction_call(bad_loc))
    assert r_bad_loc["decision"] == "deny", f"Expected deny for unsafe location_card y_ratio=0.91: {r_bad_loc}"

    bad_chap = json.loads(json.dumps(travel_doc))
    bad_chap["events"]["s02"]["web_overlays"][0]["props"]["x_ratio"] = 0.95
    r_bad_chap = _run_hook(_write_direction_call(bad_chap))
    assert r_bad_chap["decision"] == "deny", f"Expected deny for unsafe chapter_card x_ratio=0.95: {r_bad_chap}"

    print("[PASS] 1. validate_direction_hook.py allow/deny + IG 2026 overlay/travel card checks")


def test_skill_md_4_track_table_and_rules_versions() -> None:
    skill_txt = (AGENTS_DIR / "skills" / "kreativ-indsparker" / "SKILL.md").read_text(encoding="utf-8")
    lines = skill_txt.splitlines()
    assert len(lines) < 150, f"SKILL.md must be < 150 lines, got {len(lines)}"
    for token in ("11.2.0", "2.8.0", "music_video", "travel_film", "animation", "hybrid"):
        assert token in skill_txt, f"SKILL.md missing required token: {token}"

    rule_txt = (AGENTS_DIR / "rules" / "engine-affordances.md").read_text(encoding="utf-8")
    assert "trigger: glob" in rule_txt and "always_on" not in rule_txt
    assert "11.2.0" in rule_txt and "2.8.0" in rule_txt
    for prim in ("render_profile", "pacing_mode", "visual_glue", "audio_mix", "overlay_layers", "location_card", "chapter_card"):
        assert prim in rule_txt, f"engine-affordances.md missing v2.0 primitive: {prim}"

    agent_txt = (AGENTS_DIR / "agents" / "kreativ-indsparker.md").read_text(encoding="utf-8")
    assert "11.2.0" in agent_txt and "2.8.0" in agent_txt

    print(f"[PASS] 2. SKILL.md ({len(lines)} lines < 150, 4-track table), rules (glob) & agent v11.2.0/v2.8.0")


def test_upgraded_agent_architecture_contracts() -> None:
    skill_txt = (AGENTS_DIR / "skills" / "kreativ-indsparker" / "SKILL.md").read_text(encoding="utf-8")
    skill_lines = skill_txt.splitlines()
    assert len(skill_lines) < 150, f"SKILL.md must be < 150 lines, got {len(skill_lines)}"

    # 3-track routing + model routing contract in SKILL.md
    for token in (
        "Rute A",
        "Rute B-Light",
        "Rute B-Full",
        "0 swarm-workers",
        "material_constraints.json",
        "flash",
        "flash_lite",
        "aldrig `inherit`",
        "film-critic",
        "RFC 6902",
        "canary_shot_id",
        "plan_a",
        "plan_b",
        "mode=r&d",
    ):
        assert token in skill_txt, f"SKILL.md missing upgraded contract token: {token}"

    # engine-affordances.md declarative Compositing Z-Order & Visual Glue section
    rule_txt = (AGENTS_DIR / "rules" / "engine-affordances.md").read_text(encoding="utf-8")
    assert "## 2. Compositing Z-Order & Visual Glue" in rule_txt
    for token in (
        "inpainted_bg",
        "BiRefNet-V2",
        "HUD_TYPES",
        "enable_depth",
        "under_subject",
        "grade_preset",
        "none",
        "grain_amount",
        "proxy",
        "target_fps",
        "post_grade_layers",
    ):
        assert token in rule_txt, f"engine-affordances.md missing z-order/visual_glue token: {token}"

    # kreativ-indsparker.md sequential Gate 1.5 + material_constraints.json + canary_shot_id
    agent_txt = (AGENTS_DIR / "agents" / "kreativ-indsparker.md").read_text(encoding="utf-8")
    for token in (
        "Gate 1.5",
        "@materiale",
        "material_constraints.json",
        "RGB/luminans",
        "matting-risiko",
        "0 %` lateral parallax",
        "Blender-egnethed",
        "Duplikat-covers",
        "~/StudioLibrary/fonts/",
        "canary_shot_id",
        "plan_a",
        "plan_b",
        'render_profile="master"',
        "Rute B-Light",
        "Rute B-Full",
        "flash",
    ):
        assert token in agent_txt, f"kreativ-indsparker.md missing contract token: {token}"

    # vildskud-ideator.md hard engine lock + material_constraints.json + no R&D in production
    vild_txt = (AGENTS_DIR / "agents" / "vildskud-ideator.md").read_text(encoding="utf-8")
    for token in (
        "material_constraints.json",
        "engine-affordances.md",
        "blender-53-api.md",
        "max_batch_frames ≤ 60",
        "mode=r&d",
    ):
        assert token in vild_txt, f"vildskud-ideator.md missing contract token: {token}"
    assert "Ingen tidlig motor-censur" not in vild_txt, "vildskud-ideator.md must not retain old uncensored clause"
    assert "Forbud mod R&D-forslag" in vild_txt

    # benspaends-instruktor.md reads material_constraints.json & targets measured constraints
    bens_txt = (AGENTS_DIR / "agents" / "benspaends-instruktor.md").read_text(encoding="utf-8")
    for token in (
        "material_constraints.json",
        "0 %` lateral parallax",
        "matting-risiko",
        "Blender-egnethed",
        "~/StudioLibrary/fonts/",
        "canary_shot_id",
    ):
        assert token in bens_txt, f"benspaends-instruktor.md missing contract token: {token}"

    print("[PASS] 3. Upgraded agent architecture contracts (3-track, model routing, Gate 1.5, canary, z-order, engine lock)")


def test_p0_p1_contracts_and_extended_hook_and_audit_material() -> None:
    import tempfile
    from PIL import Image

    # 1) P0 contract parity checks (no handover contradiction, no fake blend_mode 'add', Cycles VFX exception)
    skill_txt = (AGENTS_DIR / "skills" / "kreativ-indsparker" / "SKILL.md").read_text(encoding="utf-8")
    agent_txt = (AGENTS_DIR / "agents" / "kreativ-indsparker.md").read_text(encoding="utf-8")
    rule_txt = (AGENTS_DIR / "rules" / "engine-affordances.md").read_text(encoding="utf-8")
    blender_txt = (AGENTS_DIR / "rules" / "blender-53-api.md").read_text(encoding="utf-8")
    vild_txt = (AGENTS_DIR / "agents" / "vildskud-ideator.md").read_text(encoding="utf-8")
    bens_txt = (AGENTS_DIR / "agents" / "benspaends-instruktor.md").read_text(encoding="utf-8")
    style_idx = (AGENTS_DIR / "skills" / "kreativ-indsparker" / "references" / "style-index.md").read_text(encoding="utf-8")
    mat_aff = (AGENTS_DIR / "skills" / "kreativ-indsparker" / "references" / "material-affordances.md").read_text(encoding="utf-8")

    assert "returnerer **kun** RFC 6902-patch" not in skill_txt
    assert "returnerer kun RFC 6902-patch" not in agent_txt
    assert "read-only på `direction.json`" in skill_txt
    assert "read-only på `direction.json`" in agent_txt
    assert "normal | screen | add | multiply" not in rule_txt
    assert "normal | screen | multiply | overlay | lighten" in rule_txt
    assert "Cycles exception" in blender_txt
    assert "Cycles kun ved `hybrid` photoreal VFX" in vild_txt
    assert "målte 3D-lyskilder" in skill_txt and "målte 3D-lyskilder" in agent_txt and "målte 3D-lyskilder" in bens_txt
    assert "preflight.py" in skill_txt and "draft_film.py" in skill_txt and "render_qa.py" in skill_txt
    assert "audit_material.py" in skill_txt and "audit_material.py" in agent_txt
    assert "v11.2.0" in style_idx and "v2.8.0" in style_idx
    assert "v11.2.0" in mat_aff and "v2.8.0" in mat_aff and "visual_glue" in mat_aff

    # 2) Extended PreToolUse hook checks: 4:5 safe zone, max_batch_frames <= 60, verified fonts
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        fonts_dir = tmp / "fonts"
        fonts_dir.mkdir()
        (fonts_dir / "Anton-Regular.ttf").write_bytes(b"fake-ttf")

        base_45 = {
            "direction_version": "2.0",
            "film_id": "metro_45",
            "aspect": "4:5",
            "fps": 24,
            "render_profile": "proxy",
            "pacing_mode": "scene_timed",
            "acts": [{"id": "a1"}],
            "events": {
                "s01": {
                    "act_id": "a1",
                    "duration_sec": 2.0,
                    "source_type": "photo",
                    "blender_3d": {
                        "template": "cel_3d_typography",
                        "params": {"max_batch_frames": 60, "font": "Anton-Regular.ttf"},
                    },
                    "web_overlays": [
                        {"template": "builtin://location_card", "props": {"location": "KBH", "x_ratio": 0.50, "y_ratio": 0.50, "font": "Anton-Regular.ttf"}}
                    ],
                }
            },
            "event_order": ["s01"],
        }
        r_ok = _run_hook(_write_direction_call(base_45), env_override={"CELSTUDIO_FONTS_DIR": str(fonts_dir)})
        assert r_ok["decision"] == "allow", f"Valid 4:5 doc denied: {r_ok}"

        # 4:5 safe-zone violation -> deny
        bad_45 = json.loads(json.dumps(base_45))
        bad_45["events"]["s01"]["web_overlays"][0]["props"]["x_ratio"] = 0.99
        r_bad_45 = _run_hook(_write_direction_call(bad_45), env_override={"CELSTUDIO_FONTS_DIR": str(fonts_dir)})
        assert r_bad_45["decision"] == "deny", f"Expected deny for 4:5 x_ratio=0.99: {r_bad_45}"

        # max_batch_frames > 60 -> deny
        bad_batch = json.loads(json.dumps(base_45))
        bad_batch["events"]["s01"]["blender_3d"]["params"]["max_batch_frames"] = 90
        r_bad_batch = _run_hook(_write_direction_call(bad_batch), env_override={"CELSTUDIO_FONTS_DIR": str(fonts_dir)})
        assert r_bad_batch["decision"] == "deny", f"Expected deny for max_batch_frames=90: {r_bad_batch}"

        # Missing font in StudioLibrary/fonts -> deny
        bad_font = json.loads(json.dumps(base_45))
        bad_font["events"]["s01"]["web_overlays"][0]["props"]["font"] = "HallucinatedFont.ttf"
        r_bad_font = _run_hook(_write_direction_call(bad_font), env_override={"CELSTUDIO_FONTS_DIR": str(fonts_dir)})
        assert r_bad_font["decision"] == "deny", f"Expected deny for missing font: {r_bad_font}"

        # 3) Deterministic audit_material.py test on synthetic light-bg + duplicate images
        media_dir = tmp / "media"
        media_dir.mkdir()
        # Two identical light-bg images (white border, dark center) -> triggers light_bg_matting_risk & duplicate pair
        img_light = Image.new("RGB", (200, 200), (245, 245, 245))
        for x in range(60, 140):
            for y in range(60, 140):
                img_light.putpixel((x, y), (30, 40, 50))
        img_light.save(media_dir / "01_cover.png")
        img_light.save(media_dir / "02_cover_dup.png")

        # Distinct dark image
        img_dark = Image.new("RGB", (200, 200), (20, 25, 35))
        img_dark.save(media_dir / "03_night.png")

        out_json = tmp / "material_constraints.json"
        audit_script = AGENTS_DIR / "skills" / "kreativ-indsparker" / "scripts" / "audit_material.py"
        proc = subprocess.run(
            [sys.executable, str(audit_script), str(media_dir), "--out", str(out_json), "--fonts-dir", str(fonts_dir)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert proc.returncode == 0, f"audit_material.py failed: {proc.stderr}"
        mc = json.loads(out_json.read_text(encoding="utf-8"))
        assert mc["schema"] == "material_constraints/1.0"
        assert mc["scanned_counts"]["images"] == 3
        assert "01_cover.png" in mc["light_bg_matting_risk_files"]
        assert "03_night.png" not in mc["light_bg_matting_risk_files"]
        assert len(mc["duplicate_or_near_duplicate_pairs"]) >= 1
        assert mc["duplicate_or_near_duplicate_pairs"][0]["adjacent"] is True
        assert mc["verified_fonts"] == ["Anton-Regular.ttf"]
        assert mc["rgb_luminance_summary"]["luma_mean"] is not None

    print("[PASS] 4. P0/P1 contract parity, extended hook (4:5, max_batch_frames, fonts) & audit_material.py")


def test_generative_alchemy_and_anti_slideshow_contracts() -> None:
    ga_path = AGENTS_DIR / "skills" / "kreativ-indsparker" / "references" / "generative-alchemy.md"
    assert ga_path.is_file(), f"Missing {ga_path}"
    ga_txt = ga_path.read_text(encoding="utf-8")
    for token in ("Nano Banana 3", "Omni 1.2 Flash", "EU/EEA", "first_frame", "Anti-Slideshow"):
        assert token in ga_txt, f"generative-alchemy.md missing token: {token}"

    skill_txt = (AGENTS_DIR / "skills" / "kreativ-indsparker" / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill_txt.splitlines()) < 150, f"SKILL.md must be < 150 lines, got {len(skill_txt.splitlines())}"
    for token in ("generative-alchemy.md", "Anti-Slideshow", "TASTE.md", "3-Pitch Gate"):
        assert token in skill_txt, f"SKILL.md missing generative alchemy token: {token}"

    agent_txt = (AGENTS_DIR / "agents" / "kreativ-indsparker.md").read_text(encoding="utf-8")
    for token in ("generative-alchemy.md", "Anti-Slideshow", "TASTE.md", "3-Pitch Gate"):
        assert token in agent_txt, f"kreativ-indsparker.md missing generative alchemy token: {token}"

    vild_txt = (AGENTS_DIR / "agents" / "vildskud-ideator.md").read_text(encoding="utf-8")
    for token in ("generative-alchemy.md", "TASTE.md"):
        assert token in vild_txt, f"vildskud-ideator.md missing token: {token}"

    bens_txt = (AGENTS_DIR / "agents" / "benspaends-instruktor.md").read_text(encoding="utf-8")
    for token in ("Anti-Slideshow", "generative-alchemy.md"):
        assert token in bens_txt, f"benspaends-instruktor.md missing token: {token}"

    print("[PASS] 5. Generative Alchemy (Nano Banana 3 + Flow), 3-Pitch Gate, TASTE.md & Anti-Slideshow Kill-List")


if __name__ == "__main__":
    test_hook_allows_travel_and_hybrid_and_denies_invalid_or_unsafe()
    test_skill_md_4_track_table_and_rules_versions()
    test_upgraded_agent_architecture_contracts()
    test_p0_p1_contracts_and_extended_hook_and_audit_material()
    test_generative_alchemy_and_anti_slideshow_contracts()
    print("\nALL KREATIV-INDSPARKER HOOK & SKILL v11.2.0 TESTS PASSED!")
