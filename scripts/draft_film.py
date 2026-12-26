#!/usr/bin/env python3
"""CelStudio Draft Pipeline CLI — fra rå medier (+ evt. sang) til proxy-udkast med QA og genoptagelse."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.draft_pipeline import DEFAULT_VARIANTS, run_draft_pipeline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Byg 1–3 genoptagelige proxy-udkast fra en mediemappe.")
    parser.add_argument("draft_id", help="Unikt ID/navn til udkast-kørslen (bruges til genoptagelse).")
    parser.add_argument("--media-dir", required=True, help="Mappe med fotos/videoer (læses read-only).")
    parser.add_argument("--title", default="", help="Filmtitel.")
    parser.add_argument("--audio", default=None, help="Valgfri musikfil (mp3/wav/m4a).")
    parser.add_argument(
        "--variants",
        default=",".join(DEFAULT_VARIANTS),
        help="Kommasepareret liste af blueprints (travel_watercolor,comic_reel,event_trailer).",
    )
    parser.add_argument("--aspect", default="9:16", choices=["9:16", "4:5", "1:1", "16:9"])
    parser.add_argument("--fps", type=int, default=24, choices=[24, 25, 30])
    parser.add_argument("--max-clips", type=int, default=8)
    parser.add_argument("--profile", default="proxy", choices=["proxy", "master"])
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--no-resume", action="store_true", help="Start forfra i stedet for at genoptage.")
    parser.add_argument("--no-qa", action="store_true", help="Spring post-render QA over.")
    parser.add_argument("--root", default=str(ROOT), help="CelStudio rodmappe.")
    parser.add_argument("--json", action="store_true", help="Udskriv maskinlæsbar JSON.")
    args = parser.parse_args()

    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    res = run_draft_pipeline(
        root=args.root,
        draft_id=args.draft_id,
        media_dir=args.media_dir,
        title=args.title or args.draft_id,
        audio_path=args.audio,
        variants=variants,
        aspect=args.aspect,
        fps=args.fps,
        max_clips=args.max_clips,
        render_profile=args.profile,
        workers=args.workers,
        resume=not args.no_resume,
        run_qa=not args.no_qa,
    )

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    print(f"CelStudio Draft Pipeline — {res['draft_id']} ({res['status']})")
    print("=" * 64)
    for v, rec in (res.get("variant_results") or {}).items():
        qa = rec.get("qa") or {}
        qa_str = "SKIPPED" if not qa else ("PASS" if qa.get("passed") else f"ISSUES ({qa.get('summary')})")
        print(f"  - {v}: {rec.get('mp4_path')} | QA: {qa_str}")
    print(f"State gemt i: {res['state_path']}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
