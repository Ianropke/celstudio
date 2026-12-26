#!/usr/bin/env python3
"""Regression tests for Phase 1 safety-net bug fixes.

Covers:
1. engine.audio_mix.sidechain_compress_params type hints resolve (Any imported; safe on Python <= 3.13).
2. server.py routes /api/blueprints/build only in do_POST (not do_GET or do_PUT).
3. scripts.scout_media reuses engine.photo_scout.classify_gps without redefining it.
"""

from __future__ import annotations

import ast
import os
import sys
import typing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_audio_mix_type_hints_resolve() -> None:
    import engine.audio_mix as audio_mix

    hints = typing.get_type_hints(audio_mix.sidechain_compress_params)
    assert "return" in hints
    params = audio_mix.sidechain_compress_params()
    assert {"threshold", "ratio", "attack", "release"}.issubset(params.keys())
    print("[PASS] engine.audio_mix.sidechain_compress_params type hints resolve cleanly")


def test_server_blueprints_build_post_only() -> None:
    source = (ROOT / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(source, filename="server.py")

    methods_with_route: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in ("do_GET", "do_POST", "do_PUT", "do_DELETE"):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and sub.value == "/api/blueprints/build":
                    methods_with_route.append(node.name)
                    break

    assert methods_with_route == ["do_POST"], f"Expected /api/blueprints/build only in do_POST, got {methods_with_route}"
    print("[PASS] server.py exposes /api/blueprints/build exclusively in do_POST")


def test_scout_media_reuses_classify_gps() -> None:
    source = (ROOT / "scripts" / "scout_media.py").read_text(encoding="utf-8")
    tree = ast.parse(source, filename="scripts/scout_media.py")
    defs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    assert "classify_gps" not in defs, "scripts/scout_media.py should reuse classify_gps from engine.photo_scout"

    from engine.photo_scout import classify_gps as engine_classify_gps
    import scripts.scout_media as scout_media

    assert scout_media.classify_gps is engine_classify_gps
    print("[PASS] scripts/scout_media.py reuses engine.photo_scout.classify_gps without redefinition")


if __name__ == "__main__":
    os.chdir(ROOT)
    test_audio_mix_type_hints_resolve()
    test_server_blueprints_build_post_only()
    test_scout_media_reuses_classify_gps()
    print("\nALL SAFETY NET REGRESSION TESTS PASSED!")
