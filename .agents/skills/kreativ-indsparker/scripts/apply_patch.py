#!/usr/bin/env python3
"""Thin CLI wrapper omkring CelStudio direction.py's apply_direction_patch (EASE v2.0 + RFC 6902)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Resolve repo root cleanly from .agents/skills/kreativ-indsparker/scripts/apply_patch.py
REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
for fallback_root in (Path.home() / "CelStudio", Path.home() / "dev" / "celstudio"):
    if fallback_root.is_dir() and str(fallback_root) not in sys.path:
        sys.path.append(str(fallback_root))

from engine.direction import apply_direction_patch  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Påfør RFC 6902 JSON Patch på direction.json (EASE v2.0 eller v1.0) med skema-validering."
    )
    ap.add_argument("direction_json", help="Sti til direction.json")
    ap.add_argument("patch_json", help="Sti til JSON-fil med RFC 6902 ops-liste (eller '-' for stdin)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="Validér uden at skrive til disk (default)")
    mode.add_argument("--apply", action="store_true", help="Skriv patchet og valideret direction.json atomisk")
    ap.add_argument("--no-validate", action="store_true", help="Spring validate_direction over (kun nødsituationer)")
    args = ap.parse_args(argv)

    dir_p = Path(args.direction_json).expanduser().resolve()
    if args.patch_json == "-":
        ops = json.loads(sys.stdin.read())
    else:
        pp = Path(args.patch_json).expanduser().resolve()
        ops = json.loads(pp.read_text(encoding="utf-8"))

    res = apply_direction_patch(
        dir_p,
        ops,
        dry_run=not args.apply,
        validate=not args.no_validate,
    )
    print(json.dumps({
        "ok": res["ok"],
        "dryRun": res["dryRun"],
        "appliedOps": res["appliedOps"],
        "diffSummary": res["diffSummary"],
        "directionVersion": res["direction"]["direction_version"],
        "eventOrder": res["direction"].get("event_order"),
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
