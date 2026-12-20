#!/usr/bin/env python3
"""Begrænset LRU-oprydning af CelStudio-caches (8 GB-venlig). Rører aldrig exports/, scenes/, films/, models/.

Brug:  python scripts/prune_caches.py [--root ~/CelStudio] [--video-mb 2048] [--audio-mb 512] [--comic-mb 512] [--history-mb 256] [--overlay-mb 512] [--dry-run]
Planlæg fx dagligt med /schedule.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine.studio_fabric import dir_size_bytes, evict_lru_dir_cache  # noqa: E402

MIB = 1024 * 1024


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("CELSTUDIO_ROOT") or str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--video-mb", type=int, default=2048, help="Maks størrelse i MiB (default 2048)")
    ap.add_argument("--audio-mb", type=int, default=512, help="Maks størrelse i MiB (default 512)")
    ap.add_argument("--comic-mb", type=int, default=512, help="Maks størrelse i MiB (default 512)")
    ap.add_argument("--history-mb", type=int, default=256, help="Maks størrelse i MiB (default 256)")
    ap.add_argument("--overlay-mb", type=int, default=512, help="Maks størrelse i MiB (default 512)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    root = Path(a.root).expanduser().resolve()
    targets = {
        ".video_cache": a.video_mb,
        ".audio_cache": a.audio_mb,
        ".comic_cache": a.comic_mb,
        ".scene_history": a.history_mb,
        ".overlay_cache": a.overlay_mb,
    }
    freed_total = 0
    for name, cap_mib in targets.items():
        d = root / name
        before = dir_size_bytes(d)
        limit = cap_mib * MIB
        if a.dry_run or before <= limit:
            tag = " [dry-run ville rydde]" if (a.dry_run and before > limit) else ""
            print(f"{name}: {before / MIB:.1f} MiB (grænse {cap_mib} MiB){tag}")
            continue
        res = evict_lru_dir_cache(d, limit)
        after = res["remainingBytes"]
        freed_total += before - after
        print(f"{name}: {before / MIB:.1f} -> {after / MIB:.1f} MiB (fjernede {res['removed']} poster)")
    print(f"PRUNE_OK frigjort {freed_total / MIB:.1f} MiB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
