#!/usr/bin/env python3
"""Read-only audit listing scenes where top-level fields diverge from takes[activeTake].

Usage:
    python scripts/audit_takes.py [--root /path/to/CelStudio] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.scene_store import TAKE_SYNC_KEYS  # noqa: E402


def audit_takes(root: Path) -> list[dict]:
    scenes_dir = root / "scenes"
    findings: list[dict] = []
    if not scenes_dir.is_dir():
        return findings

    for sc_dir in sorted(scenes_dir.iterdir()):
        sjson = sc_dir / "scene.json"
        if not sc_dir.is_dir() or not sjson.is_file():
            continue
        try:
            sc = json.loads(sjson.read_text(encoding="utf-8"))
        except Exception as exc:
            findings.append({
                "sceneId": sc_dir.name,
                "path": str(sjson),
                "error": f"Failed to parse JSON: {exc}",
            })
            continue

        takes = sc.get("takes")
        if not isinstance(takes, dict) or not takes:
            continue
        ak = sc.get("activeTake") or "A"
        if ak not in takes:
            findings.append({
                "sceneId": sc.get("id", sc_dir.name),
                "activeTake": ak,
                "locked": bool(sc.get("locked", False)),
                "divergentKeys": ["activeTake_missing"],
                "path": str(sjson),
            })
            continue

        active_doc = takes[ak] if isinstance(takes[ak], dict) else {}
        divergent = [
            k for k in TAKE_SYNC_KEYS
            if k in active_doc and sc.get(k) != active_doc.get(k)
        ]
        if divergent:
            findings.append({
                "sceneId": sc.get("id", sc_dir.name),
                "activeTake": ak,
                "locked": bool(sc.get("locked", False)),
                "divergentKeys": divergent,
                "path": str(sjson),
            })
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only audit of scene top-level vs takes[activeTake] drift.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="CelStudio root containing scenes/")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args()

    findings = audit_takes(args.root)
    if args.json:
        print(json.dumps({"root": str(args.root), "count": len(findings), "scenes": findings}, indent=2, ensure_ascii=False))
        return 0

    if not findings:
        print(f"OK: No top-level vs activeTake divergence found in {args.root / 'scenes'}.")
        return 0

    print(f"Found {len(findings)} scene(s) with divergence in {args.root / 'scenes'}:")
    for item in findings:
        if "error" in item:
            print(f"  - {item['sceneId']}: ERROR {item['error']}")
        else:
            lock = " [LOCKED]" if item.get("locked") else ""
            print(f"  - {item['sceneId']}{lock} (activeTake={item['activeTake']}): {', '.join(item['divergentKeys'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
