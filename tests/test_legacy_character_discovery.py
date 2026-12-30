"""Regression tests for legacy top-level character discovery (e.g. library/arthur/character.json)."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from PIL import Image

from engine.character_engine import mcp_character_studio
from engine.studio_fabric import StudioLibrary


def _seed_legacy_arthur(lib_root: Path) -> tuple[Path, Path]:
    char_dir = lib_root / "arthur"
    action_dir = char_dir / "actions" / "idle_breath"
    action_dir.mkdir(parents=True)
    master_png = char_dir / "master.png"
    action_png = action_dir / "frame_001.png"
    Image.new("RGBA", (64, 64), (200, 146, 88, 255)).save(master_png)
    Image.new("RGBA", (64, 64), (139, 38, 53, 255)).save(action_png)
    doc = {
        "id": "arthur",
        "name": "Arthur (Lanternemand)",
        "description": "Legacy character fixture",
        "palette": {
            "Camel Coat": "#C89258",
            "Burgundy Scarf": "#8B2635",
        },
    }
    (char_dir / "character.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return master_png, action_png


def test_legacy_character_list_and_get() -> None:
    with tempfile.TemporaryDirectory() as td:
        lib_root = Path(td).resolve()
        master_png, action_png = _seed_legacy_arthur(lib_root)
        # Reserved dirs must never be scanned as legacy characters
        reserved = lib_root / "assets"
        reserved.mkdir()
        (reserved / "character.json").write_text(json.dumps({"id": "should_skip"}), encoding="utf-8")

        lib = StudioLibrary(lib_root)
        listed = lib.list_assets("character")
        ids = [item["id"] for item in listed]
        assert "arthur" in ids, f"Expected arthur in {ids}"
        assert "should_skip" not in ids

        resolved = lib.get("character", "arthur", resolve_paths=True)
        assert resolved["id"] == "arthur"
        assert resolved["legacyFormat"] is True
        assert resolved["assetType"] == "character"
        assert resolved["uri"] == "studio://character/arthur"
        assert Path(resolved["poseBank"]["idle"]).resolve() == master_png.resolve()
        assert Path(resolved["poseBank"]["idle_breath"]).resolve() == action_png.resolve()

        # Query filter still works on legacy characters
        assert [x["id"] for x in lib.list_assets("character", query="lanternemand")] == ["arthur"]
        assert lib.list_assets("character", query="nonexistent_zzz") == []


def test_mcp_character_studio_preview_legacy_dict_palette() -> None:
    with tempfile.TemporaryDirectory() as td:
        lib_root = Path(td).resolve()
        _seed_legacy_arthur(lib_root)

        env, sheet = mcp_character_studio({"action": "preview", "characterId": "arthur", "libraryRoot": str(lib_root)})
        assert env["ok"] is True, env
        assert env["data"]["characterId"] == "arthur"
        assert isinstance(sheet, Image.Image)


if __name__ == "__main__":
    test_legacy_character_list_and_get()
    test_mcp_character_studio_preview_legacy_dict_palette()
    print("[PASS] test_legacy_character_discovery.py")
