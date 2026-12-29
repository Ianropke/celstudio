"""Tests for Phase 1 Item 4: 3 Stilpakker + 3-frame kontaktark + 1-kalds Lookbook A/B (style_pack/1.0)."""

from __future__ import annotations

from pathlib import Path

from engine.studio_fabric import STYLE_PACK_SCHEMA_VERSION, get_style_pack, list_style_packs
from engine.style_packs import mcp_style_pack, render_lookbook_ab, render_style_pack_contact_sheet


def test_style_packs_sheets_and_lookbook(tmp_path: Path) -> None:
    packs = list_style_packs()
    ids = {p["id"] for p in packs}
    assert ids == {"wedding_editorial", "music_kinetic", "youtube_editorial"}
    assert get_style_pack("wedding_editorial")["schemaVersion"] == STYLE_PACK_SCHEMA_VERSION

    meta, sheet = render_style_pack_contact_sheet(
        "wedding_editorial",
        title="Pooja & Ian",
        subtitle="Copenhagen 2026",
        out_png=tmp_path / "sheet.png",
    )
    assert meta["phases"] == ["intro", "hold", "exit"]
    assert sheet.size[0] > 800
    assert (tmp_path / "sheet.png").is_file()

    ab_meta, ab_im = render_lookbook_ab(
        "wedding_editorial",
        "music_kinetic",
        title="Lookbook Test",
        subtitle="Side-by-side",
        out_png=tmp_path / "ab.png",
    )
    assert ab_meta["pack_a"]["id"] == "wedding_editorial"
    assert ab_meta["pack_b"]["id"] == "music_kinetic"
    assert ab_im.size[0] > 600
    assert (tmp_path / "ab.png").is_file()

    env, im = mcp_style_pack({"action": "lookbook_ab", "packA": "youtube_editorial", "packB": "wedding_editorial"}, root=tmp_path)
    assert env["ok"] is True
    assert im is not None


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        test_style_packs_sheets_and_lookbook(Path(td))
    print("STYLE_PACKS_TESTS_OK")
