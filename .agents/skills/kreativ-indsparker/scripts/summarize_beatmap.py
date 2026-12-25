#!/usr/bin/env python3
"""Opsummér beat_map.json v1.1 (BPM, dobbelt/halvt tempo, kick/snare-tæthed, energikurve, pauser) og valgfri lyrics_map.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _summarize_beatmap(bmap: dict) -> dict:
    dur = max(0.01, float(bmap.get("duration_sec") or 0.01))
    bpm = float(bmap.get("bpm") or 0.0)
    beats = list(bmap.get("beats_sec") or [])
    downbeats = list(bmap.get("downbeats_sec") or [])
    kicks = list(bmap.get("kick_hits_sec") or [])
    snares = list(bmap.get("snare_hits_sec") or [])
    accents = list(bmap.get("accents_sec") or [])
    energy_curve = list(bmap.get("energy_curve") or [])
    sections = list(bmap.get("sections") or [])
    segs = list(bmap.get("segments") or [])

    # Energy summary & breakdowns/pauses
    e_vals = [float(c.get("energy", 0.0)) for c in energy_curve if isinstance(c, dict)]
    e_min = round(min(e_vals), 3) if e_vals else None
    e_max = round(max(e_vals), 3) if e_vals else None
    e_mean = round(sum(e_vals) / len(e_vals), 3) if e_vals else None

    low_spans = []
    cur_start = None
    cur_end = None
    for c in energy_curve:
        if not isinstance(c, dict):
            continue
        t = float(c.get("time_sec", 0.0))
        e = float(c.get("energy", 0.0))
        if e <= 0.42:
            if cur_start is None:
                cur_start = t
            cur_end = t
        else:
            if cur_start is not None and cur_end is not None and (cur_end - cur_start) >= 0.45:
                low_spans.append({"start_sec": round(cur_start, 2), "end_sec": round(cur_end, 2)})
            cur_start = None
            cur_end = None
    if cur_start is not None and cur_end is not None and (cur_end - cur_start) >= 0.45:
        low_spans.append({"start_sec": round(cur_start, 2), "end_sec": round(cur_end, 2)})

    seg_durs = [round(float(s.get("end_sec", 0.0)) - float(s.get("start_sec", 0.0)), 2) for s in segs]
    return {
        "schemaVersion": bmap.get("beat_map_version", "1.1"),
        "durationSec": round(dur, 2),
        "bpm": round(bpm, 2),
        "halfTempoBpm": round(bpm * 0.5, 2),
        "doubleTempoBpm": round(bpm * 2.0, 2),
        "beatsCount": len(beats),
        "downbeatsCount": len(downbeats),
        "segmentsCount": len(segs),
        "segmentDurRangeSec": [min(seg_durs), max(seg_durs)] if seg_durs else [],
        "kickHitsCount": len(kicks),
        "snareHitsCount": len(snares),
        "accentsCount": len(accents),
        "kicksPerSec": round(len(kicks) / dur, 2),
        "snaresPerSec": round(len(snares) / dur, 2),
        "energy": {"min": e_min, "mean": e_mean, "max": e_max},
        "breakdownsOrPausesSec": low_spans,
        "sections": [
            {
                "label": s.get("label"),
                "energy_tier": s.get("energy_tier"),
                "start_sec": s.get("start_sec"),
                "end_sec": s.get("end_sec"),
            }
            for s in sections
        ],
    }


def _summarize_lyrics(lmap: dict) -> dict:
    lines = list(lmap.get("lines") or [])
    return {
        "schemaVersion": lmap.get("schemaVersion", "lyrics_map/1.0"),
        "backend": lmap.get("backend"),
        "mode": lmap.get("mode"),
        "lineCount": len(lines),
        "wordCount": sum(len(ln.get("words") or []) for ln in lines),
        "lines": [
            {
                "id": ln.get("id"),
                "start_sec": ln.get("start_sec"),
                "end_sec": ln.get("end_sec"),
                "text": ln.get("text"),
                "wordCount": len(ln.get("words") or []),
            }
            for ln in lines
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Opsummér beat_map.json v1.1 (BPM, dobbelt/halvt tempo, kick/snare-tæthed, pauser) og valgfri lyrics_map.json."
    )
    ap.add_argument("beat_map", help="Sti til beat_map.json")
    ap.add_argument("--lyrics-map", default=None, help="Valgfri sti til lyrics_map.json")
    ap.add_argument("--format", choices=["json", "markdown"], default="markdown", help="Outputformat (default: markdown)")
    args = ap.parse_args(argv)

    bp = Path(args.beat_map).expanduser().resolve()
    if not bp.is_file():
        print(f"Fejl: beat_map ikke fundet: {bp}", file=sys.stderr)
        return 1
    bsum = _summarize_beatmap(json.loads(bp.read_text(encoding="utf-8")))
    lsum = None
    if args.lyrics_map:
        lp = Path(args.lyrics_map).expanduser().resolve()
        if not lp.is_file():
            print(f"Fejl: lyrics_map ikke fundet: {lp}", file=sys.stderr)
            return 1
        lsum = _summarize_lyrics(json.loads(lp.read_text(encoding="utf-8")))

    if args.format == "json":
        out = {"beatMap": bsum}
        if lsum is not None:
            out["lyricsMap"] = lsum
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    print(f"### Beat-Map Briefing ({bp.name})")
    print(f"- **Varighed:** {bsum['durationSec']} s · **Segmenter:** {bsum['segmentsCount']} (range {bsum['segmentDurRangeSec']} s)")
    print(f"- **Tempo:** {bsum['bpm']} BPM (halvt: {bsum['halfTempoBpm']} · dobbelt: {bsum['doubleTempoBpm']})")
    print(f"- **Rytmetæthed:** {bsum['kickHitsCount']} kicks ({bsum['kicksPerSec']}/s) · {bsum['snareHitsCount']} snares ({bsum['snaresPerSec']}/s) · {bsum['accentsCount']} accents")
    print(f"- **Energi:** min={bsum['energy']['min']} · gns={bsum['energy']['mean']} · max={bsum['energy']['max']}")
    if bsum["breakdownsOrPausesSec"]:
        spans = ", ".join(f"{s['start_sec']}–{s['end_sec']}s" for s in bsum["breakdownsOrPausesSec"])
        print(f"- **Breakdowns / lav-energi-lommer:** {spans}")
    else:
        print("- **Breakdowns / lav-energi-lommer:** ingen længere pauser under 0.42 energi")
    if lsum is not None:
        print(f"\n### Lyrics-Map ({lsum['backend']} · {lsum['mode']} · {lsum['wordCount']} ord)")
        for ln in lsum["lines"]:
            print(f"- `{ln['start_sec']:>5.2f}–{ln['end_sec']:>5.2f}s` **{ln['id']}**: {ln['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
