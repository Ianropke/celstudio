"""Tests for CelStudio Procedural 3D Hero-Asset Catalog (hero_3d_catalog/1.0)."""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server
from engine.blender_bridge import SUPPORTED_TEMPLATES
from engine.hero_3d_catalog import HERO_3D_CATALOG, HERO_3D_SCHEMA_VERSION, render_hero_3d_asset


def test_catalog_and_blender_scripts_ast() -> None:
    assert len(HERO_3D_CATALOG) == 5
    for tid in HERO_3D_CATALOG:
        assert tid in SUPPORTED_TEMPLATES, f"{tid} missing in SUPPORTED_TEMPLATES"
        script_p = ROOT / "scripts" / "blender_templates" / SUPPORTED_TEMPLATES[tid]
        assert script_p.is_file(), f"Missing script {script_p}"
        ast.parse(script_p.read_text(encoding="utf-8"))
    print("[PASS] test_catalog_and_blender_scripts_ast")


def test_all_five_hero_assets_render_transparent_rgba() -> None:
    bm = {"bpm": 120.0, "beats_sec": [0.0, 0.5, 1.0], "kick_hits_sec": [0.0, 0.5]}
    lighting = {"meanRgb": [230, 195, 150], "keyAzimuthDeg": 40.0}
    with tempfile.TemporaryDirectory() as td:
        for tid in HERO_3D_CATALOG:
            out_d = Path(td) / tid
            data, sheet = render_hero_3d_asset(
                tid,
                width=360,
                height=640,
                fps=12,
                duration_sec=1.0,
                beat_map=bm,
                lighting=lighting,
                render_profile="proxy",
                use_blender=False,
                allow_fallback=True,
                out_dir=out_d,
            )
            assert data["schemaVersion"] == HERO_3D_SCHEMA_VERSION
            assert data["isFallback"] is True
            assert data["backend"] == "software_3d_fallback"
            assert data["maxAlphaCoverage"] > 0.01, f"{tid} produced empty alpha"
            assert data["batches"] == 1
            assert len(data["framePaths"]) == data["frameCount"]
            assert sheet.size[0] >= 1000
    print("[PASS] test_all_five_hero_assets_render_transparent_rgba")


def test_mcp_hero_3d_asset() -> None:
    old_prof = os.environ.get("STUDIO_MCP_PROFILE")
    try:
        os.environ.pop("STUDIO_MCP_PROFILE", None)
        tools = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
        assert "hero_3d_asset" in {t["name"] for t in tools}

        r_cat = mcp_server.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "hero_3d_asset", "arguments": {"action": "catalog"}}}
        )["result"]
        cat_data = json.loads(r_cat["content"][0]["text"])
        assert cat_data["ok"] is True and len(cat_data["data"]["templates"]) == 5

        r_pv = mcp_server.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "hero_3d_asset", "arguments": {"action": "preview", "templateId": "glass_refraction_card", "width": 320, "height": 480}}}
        )["result"]
        assert json.loads(r_pv["content"][0]["text"])["ok"] is True
        assert len(r_pv["content"]) == 2 and r_pv["content"][1]["type"] == "image"
    finally:
        if old_prof is None:
            os.environ.pop("STUDIO_MCP_PROFILE", None)
        else:
            os.environ["STUDIO_MCP_PROFILE"] = old_prof
    print("[PASS] test_mcp_hero_3d_asset")


if __name__ == "__main__":
    test_catalog_and_blender_scripts_ast()
    test_all_five_hero_assets_render_transparent_rgba()
    test_mcp_hero_3d_asset()
