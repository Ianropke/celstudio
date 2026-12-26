#!/usr/bin/env python3
"""CelStudio Preflight CLI — tjek Python, FFmpeg, Blender, Chrome, Swift-helpers og diskplads."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.preflight import run_preflight  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Kør CelStudio preflight-tjek af lokalt miljø.")
    parser.add_argument("--root", default=str(ROOT), help="Sti til CelStudio-roden.")
    parser.add_argument("--min-free-gb", type=float, default=2.0, help="Minimum ledig diskplads i GB.")
    parser.add_argument("--json", action="store_true", help="Udskriv maskinlæsbar JSON.")
    args = parser.parse_args()

    res = run_preflight(root=args.root, min_free_gb=args.min_free_gb)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    c = res["checks"]
    print("CelStudio Preflight")
    print("=" * 60)
    print(f"Python:        {c['python']['version']} ({'OK' if c['python']['ok'] else 'FEJL'})")
    print(f"FFmpeg:        {'OK' if c['ffmpeg']['ok'] else 'MANGLER'} (VideoToolbox={c['ffmpeg']['videotoolbox']})")
    print(f"Blender:       {c['blender']['version'] or 'MANGLER'}")
    print(f"Chrome:        {'OK' if c['chrome']['ok'] else 'MANGLER'}")
    print(f"Swift helpers: {'OK' if c['swift_helpers']['ok'] else 'MANGLER: ' + ', '.join(c['swift_helpers']['missing'])}")
    print(f"Diskplads:     {c['disk']['free_gb']:.2f} GB ledig / {c['disk']['total_gb']:.2f} GB total")
    print(f"RAM / Workers: {c['system']['ram_gb']} GB -> anbefalet workers={res['recommended_workers']}")
    if res["errors"]:
        print("\nFEJL:")
        for err in res["errors"]:
            print(f"  - {err}")
    if res["warnings"]:
        print("\nADVARSLER:")
        for w in res["warnings"]:
            print(f"  - {w}")
    if res["recommendations"]:
        print("\nANBEFALINGER:")
        for r in res["recommendations"]:
            print(f"  - {r}")
    print("\nSTATUS:", "KLAR" if res["ok"] else "IKKE KLAR")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
