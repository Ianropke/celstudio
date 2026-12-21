"""Automatic song lookup, full-track structure scout, and measured BPM for CelStudio (zero guessing)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np

from engine.beats import (
    _atomic_write_json,
    _compute_spectral_onset_and_bands,
    _decode_mono_pcm,
    _detect_musical_anchor,
    _estimate_bpm_and_beats,
    _probe_duration_ms,
    build_beat_map,
    format_sync_tc,
)

_STOPWORDS = {"af", "by", "feat", "ft", "the", "a", "an", "and", "of", "med", "with"}
_AUDIO_EXTS = {".wav", ".m4a", ".mp3", ".flac", ".aac", ".ogg"}
_UNWANTED_MODIFIERS = (
    "live", "cover", "remix", "slowed", "reverb", "karaoke",
    "instrumental", "8d", "concert", "reaction", "tutorial", "guitar lesson",
)
_USER_AGENT = "CelStudio/10.3 (Local Audio Guide Resolver)"


def _slug(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return (s[:72].rstrip("_")) or "track"


def _query_tokens(raw: str) -> list[str]:
    clean = re.sub(r"[^a-zA-Z0-9æøåÆØÅ]+", " ", str(raw or "").lower())
    return [t for t in clean.split() if len(t) >= 2 and t not in _STOPWORDS]


def _clean_search_query(raw: str) -> str:
    tokens = re.sub(r"\s+", " ", str(raw or "").strip()).split()
    out = [t for t in tokens if t.lower() not in ("af", "by")]
    return " ".join(out) or str(raw or "").strip()


def _probe_duration_sec(path: Path) -> float:
    return _probe_duration_ms(str(path)) / 1000.0


def parse_timecode_or_sec(val: str | int | float | None) -> float | None:
    """Parse seconds (90.5) or timecode ('01:30', '03:10.5', '01:02:03.2') into float seconds."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return max(0.0, float(val))
    s = str(val).strip()
    if not s:
        return None
    if ":" not in s:
        return max(0.0, float(s.replace(",", ".")))
    parts = s.split(":")
    if len(parts) == 2:
        mins, secs = float(parts[0]), float(parts[1].replace(",", "."))
        return max(0.0, mins * 60.0 + secs)
    if len(parts) == 3:
        hrs, mins, secs = float(parts[0]), float(parts[1]), float(parts[2].replace(",", "."))
        return max(0.0, hrs * 3600.0 + mins * 60.0 + secs)
    raise ValueError(f"Invalid timecode: '{val}'")


def _http_get_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _score_canonical_item(artist: str, title: str, query_raw: str, q_tokens: list[str]) -> float:
    hay = f"{artist} {title}".lower()
    hay_tokens = set(_query_tokens(hay))
    score = sum(12.0 for t in q_tokens if t in hay_tokens or t in hay)
    ql = query_raw.lower()
    for mod in ("live", "cover", "remix", "karaoke", "tribute", "slowed", "reverb", "instrumental"):
        if mod in hay and mod not in ql:
            score -= 35.0
    if "remaster" in hay or "digital master" in hay:
        score += 4.0
    if re.search(r"\btribute\b|\bmade famous\b", hay):
        score -= 50.0
    return score


def lookup_canonical_track(query: str, timeout: float = 10.0) -> dict[str, Any] | None:
    """Lookup official studio metadata & duration via Deezer (fallback: iTunes Search API)."""
    cleaned = _clean_search_query(query)
    q_tokens = _query_tokens(cleaned)
    enc = urllib.parse.quote(cleaned)

    try:
        dz = _http_get_json(f"https://api.deezer.com/search?q={enc}&limit=5", timeout=timeout)
        best: dict[str, Any] | None = None
        best_sc = -1e9
        for r in dz.get("data") or []:
            artist = str((r.get("artist") or {}).get("name") or "")
            title = str(r.get("title") or "")
            dur = float(r.get("duration") or 0.0)
            if dur <= 10.0:
                continue
            sc = _score_canonical_item(artist, title, query, q_tokens)
            if sc > best_sc:
                best_sc = sc
                best = {
                    "provider": "deezer",
                    "artist": artist,
                    "title": title,
                    "duration_sec": round(dur, 2),
                    "preview_url": r.get("preview") or None,
                    "track_id": str(r.get("id") or ""),
                    "match_query": f"{artist} {title}".strip(),
                }
        if best is not None:
            return best
    except Exception:
        pass

    try:
        it = _http_get_json(
            f"https://itunes.apple.com/search?term={enc}&media=music&entity=song&limit=5",
            timeout=timeout,
        )
        best = None
        best_sc = -1e9
        for r in it.get("results") or []:
            artist = str(r.get("artistName") or "")
            title = str(r.get("trackName") or "")
            dur = float(r.get("trackTimeMillis") or 0.0) / 1000.0
            if dur <= 10.0:
                continue
            sc = _score_canonical_item(artist, title, query, q_tokens)
            if sc > best_sc:
                best_sc = sc
                best = {
                    "provider": "itunes",
                    "artist": artist,
                    "title": title,
                    "duration_sec": round(dur, 2),
                    "preview_url": r.get("previewUrl") or None,
                    "track_id": str(r.get("trackId") or ""),
                    "match_query": f"{artist} {title}".strip(),
                }
        if best is not None:
            return best
    except Exception:
        pass
    return None


def _score_ytdlp_candidate(
    entry: dict[str, Any],
    query: str,
    canonical_dur: float | None,
) -> tuple[float, list[str]]:
    """Score a yt-dlp JSON candidate against official Topic source, canonical duration, and unwanted versions."""
    reasons: list[str] = []
    score = 0.0
    title = str(entry.get("title") or "")
    uploader = str(entry.get("uploader") or entry.get("channel") or "")
    desc = str(entry.get("description") or "")
    dur = entry.get("duration")
    ql = query.lower()
    hay_low = f"{title} {uploader}".lower()

    if uploader.endswith(" - Topic") or "provided to youtube" in desc.lower():
        score += 50.0
        reasons.append("official_topic_master")

    if canonical_dur is not None and dur is not None:
        diff = abs(float(dur) - float(canonical_dur))
        if diff <= 4.0:
            score += 40.0
            reasons.append(f"duration_match_4s(diff={diff:.1f}s)")
        elif diff <= 12.0:
            score += 20.0
            reasons.append(f"duration_match_12s(diff={diff:.1f}s)")
        elif diff > 25.0:
            score -= 60.0
            reasons.append(f"duration_mismatch(diff={diff:.1f}s)")
    elif dur is None:
        score -= 10.0

    for mod in _UNWANTED_MODIFIERS:
        if mod in hay_low and mod not in ql:
            score -= 45.0
            reasons.append(f"penalty_{mod.replace(' ', '_')}")

    q_tokens = _query_tokens(query)
    if q_tokens:
        hits = sum(1 for t in q_tokens if t in hay_low)
        score += hits * 10.0
        if hits == len(q_tokens):
            reasons.append("full_token_match")
    return round(score, 2), reasons


def _search_local_audio(query: str, search_dirs: list[Path] | None) -> Path | None:
    """Tier 1: Exact file path or read-only scan across local audio folders (max depth 2)."""
    cand_p = Path(query).expanduser()
    if cand_p.is_file() and cand_p.suffix.lower() in _AUDIO_EXTS:
        return cand_p.resolve()
    if not search_dirs:
        return None
    tokens = _query_tokens(query)
    if not tokens:
        return None

    def _scan_dir(d: Path, depth: int) -> Path | None:
        if depth > 2 or not d.is_dir():
            return None
        try:
            items = sorted(d.iterdir())
        except OSError:
            return None
        for item in items:
            if item.name.startswith("."):
                continue
            if item.is_file() and item.suffix.lower() in _AUDIO_EXTS:
                name_low = item.stem.lower()
                if all(t in name_low for t in tokens):
                    return item.resolve()
        for item in items:
            if item.name.startswith("."):
                continue
            if item.is_dir():
                found = _scan_dir(item, depth + 1)
                if found is not None:
                    return found
        return None

    for root in search_dirs:
        hit = _scan_dir(Path(root), 0)
        if hit is not None:
            return hit
    return None


def _find_ytdlp_bin(override: str | None = None) -> str | None:
    if override and os.path.exists(override):
        return override
    found = shutil.which("yt-dlp")
    if found:
        return found
    for fb in ("/opt/homebrew/bin/yt-dlp", "/usr/local/bin/yt-dlp"):
        if os.path.exists(fb) and os.access(fb, os.X_OK):
            return fb
    return None


def _is_access_block_error(stderr: str) -> bool:
    s = (stderr or "").lower()
    return any(k in s for k in ("sign in to confirm", "bot", "captcha", "http error 403", "403 forbidden", "age-restricted"))


def _fetch_full_track_via_ytdlp(
    query: str,
    canonical: dict[str, Any] | None,
    out_dir: Path,
    *,
    yt_dlp_bin: str | None = None,
) -> tuple[Path | None, dict[str, Any]]:
    """Tier 2: Download full studio guide track via yt-dlp (no cookies, no bypass)."""
    ytdlp = _find_ytdlp_bin(yt_dlp_bin)
    if not ytdlp:
        return None, {"attempted": False, "error": "yt-dlp not installed"}

    search_q = (canonical.get("match_query") if canonical else None) or _clean_search_query(query)
    canonical_dur = float(canonical["duration_sec"]) if (canonical and canonical.get("duration_sec")) else None
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _slug(search_q)
    errors: list[str] = []

    search_specs = [
        ("ytdlp_youtube", f"ytsearch5:{search_q} official audio", 25.0),
        ("ytdlp_soundcloud", f"scsearch5:{search_q}", 12.0),
    ]

    for tier_name, spec, max_dur_diff in search_specs:
        try:
            pr = subprocess.run(
                [ytdlp, "--dump-single-json", "--skip-download", "--no-playlist", "--no-warnings", spec],
                capture_output=True, text=True, timeout=45,
            )
        except Exception as exc:
            errors.append(f"{tier_name}: {exc}")
            continue

        if pr.returncode != 0 or not pr.stdout.strip():
            err_tail = (pr.stderr or "").strip()[-240:]
            errors.append(f"{tier_name}: {err_tail or f'exit {pr.returncode}'}")
            continue

        try:
            payload = json.loads(pr.stdout)
            entries = [e for e in (payload.get("entries") or []) if isinstance(e, dict) and e.get("webpage_url")]
        except Exception as exc:
            errors.append(f"{tier_name}: invalid JSON ({exc})")
            continue

        scored: list[tuple[float, list[str], dict[str, Any]]] = []
        for e in entries:
            sc, reasons = _score_ytdlp_candidate(e, search_q, canonical_dur)
            dur = e.get("duration")
            if tier_name == "ytdlp_soundcloud" and canonical_dur is not None and dur is not None:
                if abs(float(dur) - canonical_dur) > max_dur_diff:
                    continue
            scored.append((sc, reasons, e))
        scored.sort(key=lambda x: x[0], reverse=True)

        if not scored or scored[0][0] < 0.0:
            errors.append(f"{tier_name}: no duration-matched studio candidate (best={scored[0][0] if scored else 'none'})")
            continue

        best_score, best_reasons, best = scored[0]
        target_url = str(best["webpage_url"])
        out_tmpl = str(out_dir / f"{slug}.%(ext)s")
        expected_m4a = out_dir / f"{slug}.m4a"
        try:
            dl = subprocess.run(
                [
                    ytdlp, "-f", "bestaudio/best", "-x", "--audio-format", "m4a",
                    "--no-playlist", "--no-warnings", "-o", out_tmpl, target_url,
                ],
                capture_output=True, text=True, timeout=90,
            )
        except Exception as exc:
            errors.append(f"{tier_name} download: {exc}")
            continue

        if dl.returncode != 0 or not expected_m4a.exists():
            err_tail = (dl.stderr or "").strip()[-240:]
            if _is_access_block_error(err_tail):
                errors.append(f"{tier_name} blocked by access/bot check: {err_tail}")
            else:
                errors.append(f"{tier_name} download failed: {err_tail or f'exit {dl.returncode}'}")
            continue

        probed_dur = _probe_duration_sec(expected_m4a)
        dur_delta = round(abs(probed_dur - canonical_dur), 2) if (canonical_dur and probed_dur > 0) else None
        sync_warning = (
            f"Varighed afviger {dur_delta:.1f}s fra officiel udgivelse ({canonical_dur:.1f}s) – kontrollér sync."
            if (dur_delta is not None and dur_delta > 5.0)
            else None
        )
        return expected_m4a.resolve(), {
            "source_tier": tier_name,
            "coverage": "full_track",
            "supports_arbitrary_section_seek": True,
            "resolved_title": best.get("title"),
            "uploader": best.get("uploader") or best.get("channel"),
            "source_url": target_url,
            "duration_sec": round(probed_dur, 3),
            "canonical_duration_sec": canonical_dur,
            "duration_delta_sec": dur_delta,
            "sync_warning": sync_warning,
            "match_score": best_score,
            "match_reasons": best_reasons,
            "errors_before_success": errors,
        }

    return None, {"attempted": True, "errors": errors}


def _download_official_preview(canonical: dict[str, Any] | None, out_dir: Path) -> tuple[Path | None, dict[str, Any]]:
    """Tier 3: Official 30s preview from Deezer/iTunes (transparent 30s coverage cap)."""
    if not canonical or not canonical.get("preview_url"):
        return None, {"error": "No official 30s preview URL available"}
    url = str(canonical["preview_url"])
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = ".m4a" if ".m4a" in url.lower() else ".mp3"
    slug = _slug(canonical.get("match_query") or canonical.get("title") or "preview")
    dst = out_dir / f"{slug}_preview30s{ext}"
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        dst.write_bytes(resp.read())
    dur = _probe_duration_sec(dst)
    return dst.resolve(), {
        "source_tier": f"{canonical.get('provider', 'official')}_preview_30s",
        "coverage": "preview_30s_only",
        "supports_arbitrary_section_seek": False,
        "resolved_title": f"{canonical.get('artist', '')} - {canonical.get('title', '')}".strip(" -"),
        "source_url": url,
        "duration_sec": round(dur, 3),
        "canonical_duration_sec": canonical.get("duration_sec"),
    }


def scout_full_song_structure(audio_path: Path | str, *, target_bpm: float | None = None) -> dict[str, Any]:
    """Analyze the entire audio waveform in pure NumPy: measured BPM, tempo stability, sections & Reel windows."""
    ap = Path(audio_path)
    if not ap.exists():
        raise FileNotFoundError(f"Audio file not found: {ap}")

    sr = 22050
    hop = 256
    n_fft = 1024
    samples = _decode_mono_pcm(ap, sr=sr, max_duration_sec=900.0)
    total_dur = round(samples.size / float(sr), 3) if samples.size else _probe_duration_sec(ap)
    analyzed_ms = int(round(total_dur * 1000.0))

    spec = _compute_spectral_onset_and_bands(samples, sr=sr, n_fft=n_fft, hop=hop)
    anchor_sec = _detect_musical_anchor(samples, spec["onset_env"], spec["rms"], sr, hop, max_scan_sec=min(15.0, total_dur * 0.25))
    beat_info = _estimate_bpm_and_beats(
        spec["onset_env"], spec["low_env"], spec["frame_ms"], analyzed_ms,
        target_bpm=target_bpm, low_flux=spec["low_flux"],
    )
    global_bpm = float(beat_info["bpm"])

    sub_bpms: list[float] = []
    if total_dur >= 60.0 and spec["onset_env"].size >= 200:
        n_f = spec["onset_env"].size
        mid_f = n_f // 2
        for a, b in ((0, mid_f), (mid_f, n_f)):
            sub_ms = int(round((b - a) * spec["frame_ms"]))
            sub_res = _estimate_bpm_and_beats(
                spec["onset_env"][a:b], spec["low_env"][a:b], spec["frame_ms"], sub_ms,
                target_bpm=None, low_flux=spec["low_flux"][a:b],
            )
            sub_bpms.append(float(sub_res["bpm"]))
        spread = round(max(sub_bpms) - min(sub_bpms), 2) if len(sub_bpms) >= 2 else 0.0
    else:
        spread = 0.0

    rms = spec["rms"]
    onset_env = spec["onset_env"]
    frame_sec = spec["frame_ms"] / 1000.0
    block_sec = 4.0 if total_dur >= 60.0 else 2.0
    blocks: list[dict[str, Any]] = []
    raw_e: list[float] = []
    t_cur = 0.0
    while t_cur < total_dur - 0.5:
        t_end = min(total_dur, t_cur + block_sec)
        i0 = int(np.clip(round(t_cur / frame_sec), 0, max(0, rms.size - 1)))
        i1 = int(np.clip(round(t_end / frame_sec), i0 + 1, rms.size))
        r_v = float(np.sqrt(np.mean(rms[i0:i1] ** 2) + 1e-12))
        f_v = float(np.mean(onset_env[i0:i1]))
        raw_e.append(r_v)
        blocks.append({"start_sec": t_cur, "end_sec": t_end, "rms": r_v, "flux": f_v})
        t_cur = t_end

    p95_rms = max(1e-6, float(np.percentile(raw_e, 95)) if raw_e else 1.0)
    p95_flux = max(1e-6, float(np.percentile([b["flux"] for b in blocks], 95)) if blocks else 1.0)
    for b in blocks:
        b["energy"] = round(min(1.0, 0.70 * min(1.0, b["rms"] / p95_rms) + 0.30 * min(1.0, b["flux"] / p95_flux)), 3)

    all_e = [b["energy"] for b in blocks] or [0.5]
    p33, p67 = float(np.percentile(all_e, 33)), float(np.percentile(all_e, 67))
    flat = (float(np.percentile(all_e, 95)) - float(np.percentile(all_e, 10))) < 0.16

    sections: list[dict[str, Any]] = []
    prev_tier = "low"
    prev_e = 0.0
    for idx, b in enumerate(blocks):
        e = b["energy"]
        if flat:
            tier = "peak" if e >= 0.76 else "rising"
        elif e >= max(0.66, p67):
            tier = "peak"
        elif e <= min(0.45, p33):
            tier = "low"
        else:
            tier = "rising"

        is_drop = tier == "peak" and idx > 0 and (e - prev_e >= 0.16 or prev_tier != "peak")
        if idx == 0 and tier != "peak":
            label = "intro"
        elif idx == len(blocks) - 1 and e < prev_e - 0.08:
            label = "outro"
        elif is_drop:
            label = "drop"
        elif tier == "peak":
            label = "chorus"
        else:
            label = "buildup"

        if sections and sections[-1]["energy_tier"] == tier and not is_drop and label != "outro":
            sec = sections[-1]
            sec["end_sec"] = round(b["end_sec"], 3)
            sec["end_tc"] = format_sync_tc(sec["end_sec"])
            sec["duration_sec"] = round(sec["end_sec"] - sec["start_sec"], 3)
            sec["_vals"].append(e)
            sec["mean_energy"] = round(float(np.mean(sec["_vals"])), 3)
            sec["peak_energy"] = round(max(sec["peak_energy"], e), 3)
        else:
            sections.append({
                "label": label,
                "energy_tier": tier,
                "start_sec": round(b["start_sec"], 3),
                "end_sec": round(b["end_sec"], 3),
                "start_tc": format_sync_tc(b["start_sec"]),
                "end_tc": format_sync_tc(b["end_sec"]),
                "duration_sec": round(b["end_sec"] - b["start_sec"], 3),
                "mean_energy": e,
                "peak_energy": e,
                "_vals": [e],
            })
        prev_tier = tier
        prev_e = e

    for s in sections:
        s.pop("_vals", None)

    win_len = min(28.0, total_dur)
    beats_sec: list[float] = beat_info["beats_sec"]

    def _snap_start(t: float) -> float:
        t = max(0.0, min(max(0.0, total_dur - 12.0), t))
        if not beats_sec:
            return round(t, 3)
        near = min(beats_sec, key=lambda b: abs(b - t))
        return round(near if abs(near - t) <= 1.2 else t, 3)

    rec_windows: list[dict[str, Any]] = []
    w1_s = _snap_start(anchor_sec)
    w1_e = round(min(total_dur, w1_s + win_len), 3)
    rec_windows.append({
        "window_id": "window_1",
        "title_da": "Intro til første groove",
        "start_sec": w1_s,
        "end_sec": w1_e,
        "start_tc": format_sync_tc(w1_s),
        "end_tc": format_sync_tc(w1_e),
        "duration_sec": round(w1_e - w1_s, 3),
        "energy_profile": "opbygning",
        "reason_da": "Starter ved første tydelige musikalske anker og bygger roligt op.",
    })

    if total_dur >= 45.0 and blocks:
        jump_idx = max(
            range(1, len(blocks)),
            key=lambda i: (blocks[i]["energy"] - blocks[i - 1]["energy"]) * 0.65 + blocks[i]["energy"] * 0.35,
        )
        w2_raw = max(0.0, blocks[jump_idx]["start_sec"] - 4.0)
        w2_s = _snap_start(w2_raw)
        if abs(w2_s - w1_s) < 18.0:
            peak_idx = max(range(len(blocks)), key=lambda i: blocks[i]["energy"])
            w2_s = _snap_start(max(0.0, blocks[peak_idx]["start_sec"] - 4.0))
        if abs(w2_s - w1_s) >= 12.0:
            w2_e = round(min(total_dur, w2_s + win_len), 3)
            rec_windows.append({
                "window_id": "window_2",
                "title_da": "Største energiløft / drop",
                "start_sec": w2_s,
                "end_sec": w2_e,
                "start_tc": format_sync_tc(w2_s),
                "end_tc": format_sync_tc(w2_e),
                "duration_sec": round(w2_e - w2_s, 3),
                "energy_profile": "peak",
                "reason_da": "Leder 4s op til målt energitop/drop for maksimal Reel-impact.",
            })

    if total_dur >= 75.0 and blocks:
        late_blocks = [i for i, b in enumerate(blocks) if b["start_sec"] >= total_dur * 0.55 and b["end_sec"] <= total_dur - 4.0]
        if late_blocks:
            l_idx = max(late_blocks, key=lambda i: blocks[i]["energy"])
            w3_s = _snap_start(max(0.0, blocks[l_idx]["start_sec"] - 6.0))
            if all(abs(w3_s - w["start_sec"]) >= 25.0 for w in rec_windows):
                w3_e = round(min(total_dur, w3_s + win_len), 3)
                rec_windows.append({
                    "window_id": "window_3",
                    "title_da": "Sent klimaks / afslutning",
                    "start_sec": w3_s,
                    "end_sec": w3_e,
                    "start_tc": format_sync_tc(w3_s),
                    "end_tc": format_sync_tc(w3_e),
                    "duration_sec": round(w3_e - w3_s, 3),
                    "energy_profile": "klimaks",
                    "reason_da": "Høj energi i anden halvdel af nummeret.",
                })

    return {
        "audio_path": str(ap.resolve()),
        "duration_sec": round(total_dur, 3),
        "duration_tc": format_sync_tc(total_dur),
        "bpm": round(global_bpm, 2),
        "bpm_source": "measured_waveform",
        "sub_window_bpms": [round(x, 2) for x in sub_bpms],
        "tempo_stability_bpm_spread": spread,
        "tempo_consistent": bool(spread <= 4.0),
        "first_anchor_sec": round(anchor_sec, 3),
        "beats_count": len(beats_sec),
        "sections": sections,
        "recommended_windows": rec_windows,
    }


def resolve_section_window(
    scout: dict[str, Any],
    section_hint: str | None = None,
    start_sec: float | str | None = None,
    end_sec: float | str | None = None,
    max_duration_sec: float = 30.0,
) -> tuple[float, float]:
    """Map requested timecode range or section hint to (start_sec, end_sec) <= max_duration_sec."""
    total_dur = float(scout.get("duration_sec") or 30.0)
    max_d = max(0.5, float(max_duration_sec))

    s_val = parse_timecode_or_sec(start_sec)
    e_val = parse_timecode_or_sec(end_sec)
    if s_val is not None:
        s_clamped = min(max(0.0, s_val), max(0.0, total_dur - 0.5))
        e_clamped = min(total_dur, e_val) if e_val is not None else min(total_dur, s_clamped + max_d)
        if e_clamped - s_clamped > max_d:
            e_clamped = s_clamped + max_d
        if e_clamped <= s_clamped:
            e_clamped = min(total_dur, s_clamped + min(max_d, 10.0))
        return round(s_clamped, 3), round(e_clamped, 3)

    if section_hint:
        hint = str(section_hint).strip().lower()
        if "-" in hint:
            parts = hint.split("-", 1)
            try:
                ps = parse_timecode_or_sec(parts[0])
                pe = parse_timecode_or_sec(parts[1])
                if ps is not None and pe is not None and pe > ps:
                    return round(ps, 3), round(min(total_dur, ps + max_d, pe), 3)
            except ValueError:
                pass
        for w in scout.get("recommended_windows") or []:
            if hint in (w.get("window_id", "").lower(), w.get("title_da", "").lower(), w.get("energy_profile", "").lower()):
                return round(float(w["start_sec"]), 3), round(min(total_dur, float(w["start_sec"]) + max_d, float(w["end_sec"])), 3)
        matching = [s for s in (scout.get("sections") or []) if hint in s.get("label", "").lower() or hint in s.get("energy_tier", "").lower()]
        if matching:
            target = max(matching, key=lambda x: x.get("peak_energy", 0.0))
            ws = max(0.0, float(target["start_sec"]))
            return round(ws, 3), round(min(total_dur, ws + max_d), 3)

    rec = scout.get("recommended_windows") or []
    if rec:
        w0 = rec[0]
        return round(float(w0["start_sec"]), 3), round(min(total_dur, float(w0["start_sec"]) + max_d, float(w0["end_sec"])), 3)
    return 0.0, round(min(total_dur, max_d), 3)


def resolve_song_guide(
    query: str,
    *,
    cache_dir: Path | str,
    local_search_dirs: list[Path] | None = None,
    scout_sections: bool = True,
    prefer_full_track: bool = True,
    section_hint: str | None = None,
    start_sec: float | str | None = None,
    end_sec: float | str | None = None,
    max_duration_sec: float = 30.0,
    pacing: str = "auto",
    min_peak_clip_sec: float | None = None,
    build_map: bool = False,
    out_beat_map_path: Path | str | None = None,
    fps: int = 30,
    yt_dlp_bin: str | None = None,
) -> dict[str, Any]:
    """Resolve song name to local guide audio (Tier 1 local -> Tier 2 yt-dlp full track -> Tier 3 30s preview)."""
    if not str(query or "").strip():
        raise ValueError("Empty song query.")
    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    req_start = parse_timecode_or_sec(start_sec)
    req_end = parse_timecode_or_sec(end_sec)

    local_hit = _search_local_audio(query, local_search_dirs)
    resolved_path: Path | None = None
    meta: dict[str, Any] = {}
    canonical: dict[str, Any] | None = None
    fallback_errors: list[str] = []

    if local_hit is not None:
        resolved_path = local_hit
        dur = _probe_duration_sec(local_hit)
        meta = {
            "source_tier": "local_file",
            "coverage": "full_track",
            "supports_arbitrary_section_seek": True,
            "resolved_title": local_hit.stem,
            "duration_sec": round(dur, 3),
            "canonical_duration_sec": None,
        }
    else:
        canonical = lookup_canonical_track(query)
        search_key = (canonical.get("match_query") if canonical else None) or _clean_search_query(query)
        slug = _slug(search_key)
        cached_m4a = cdir / f"{slug}.m4a"
        cached_meta = cdir / f"{slug}.meta.json"

        if prefer_full_track and cached_m4a.exists() and cached_meta.exists():
            try:
                old_meta = json.loads(cached_meta.read_text(encoding="utf-8"))
                if old_meta.get("coverage") == "full_track":
                    resolved_path = cached_m4a.resolve()
                    meta = {**old_meta, "cache_hit": True}
            except Exception:
                pass

        if resolved_path is None and prefer_full_track:
            p2, m2 = _fetch_full_track_via_ytdlp(query, canonical, cdir, yt_dlp_bin=yt_dlp_bin)
            if p2 is not None:
                resolved_path = p2
                meta = m2
                _atomic_write_json(cached_meta, meta)
            else:
                fallback_errors.extend(m2.get("errors") or ([m2["error"]] if m2.get("error") else []))

        if resolved_path is None:
            p3, m3 = _download_official_preview(canonical, cdir)
            if p3 is not None:
                resolved_path = p3
                meta = {**m3, "tier2_errors": fallback_errors}
            else:
                return {
                    "ok": False,
                    "query": query,
                    "canonical": canonical,
                    "error": "Could not resolve song locally, via yt-dlp, or via official preview.",
                    "tier2_errors": fallback_errors,
                    "tier3_error": m3.get("error"),
                }

    if meta.get("coverage") == "preview_30s_only" and req_start is not None and req_start > 5.0:
        return {
            "ok": False,
            "query": query,
            "audio_path": str(resolved_path),
            "canonical": canonical,
            "section_unavailable_in_preview": True,
            **meta,
            "error": (
                f"Kun 30s officiel preview er tilgængelig for '{meta.get('resolved_title')}'. "
                f"Det ønskede starttidspunkt {format_sync_tc(req_start)} ligger uden for previewet. "
                "Upload en lokal lydfil eller vælg et andet fuldt spor."
            ),
        }

    result: dict[str, Any] = {
        "ok": True,
        "query": query,
        "audio_path": str(resolved_path),
        "canonical": canonical,
        **meta,
    }

    structure: dict[str, Any] | None = None
    if scout_sections or build_map or out_beat_map_path is not None:
        structure = scout_full_song_structure(resolved_path)
        result["bpm"] = structure["bpm"]
        result["bpm_source"] = structure["bpm_source"]
        if scout_sections:
            result["structure"] = structure

    if build_map or out_beat_map_path is not None:
        assert structure is not None
        win_s, win_e = resolve_section_window(
            structure,
            section_hint=section_hint,
            start_sec=req_start,
            end_sec=req_end,
            max_duration_sec=max_duration_sec,
        )
        bmap = build_beat_map(
            resolved_path,
            start_sec=win_s,
            end_sec=win_e,
            max_duration_sec=max_duration_sec,
            target_bpm=None,
            auto_anchor=(req_start is None),
            fps=fps,
            pacing=pacing,
            min_peak_clip_sec=min_peak_clip_sec,
            out_path=out_beat_map_path,
        )
        result["selected_window"] = {"start_sec": win_s, "end_sec": win_e, "start_tc": format_sync_tc(win_s), "end_tc": format_sync_tc(win_e)}
        result["beat_map"] = bmap
        result["bpm"] = bmap["bpm"]
        result["bpm_source"] = "measured_waveform"

    return result
