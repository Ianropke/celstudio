"""CelStudio v11 Local Lyric Alignment Engine (stable-ts[mlx] in isolated subprocess + disk cache).

Supports:
  - Forced alignment against supplied lyrics text (`model.align(...)`) for distorted/heavy tracks
    such as Beastie Boys - Sabotage (exact word & line timestamps with zero transcription drift).
  - Auto-transcription fallback (`model.transcribe(...)`) when no lyrics text is provided.
  - Runs inside a short-lived, isolated subprocess (`python -m engine.lyrics ...`) under
    `heavy_compute_guard` so all MLX/Whisper memory is released before Chrome CDP / Metal / FFmpeg.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from engine.studio_fabric import atomic_write_json, evict_lru_dir_cache, heavy_compute_guard

LYRICS_CACHE_VERSION = "lyrics_map/1.0"
DEFAULT_LYRICS_CACHE_MAX_BYTES = 256 * 1024 * 1024


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024.0 * 1024.0), 1)


def _normalize_lines(result_obj: Any, lyrics_text: str | None = None) -> list[dict[str, Any]]:
    """Extract clean, monotonically ordered line + word timestamps from a stable-ts WhisperResult."""
    lines: list[dict[str, Any]] = []
    segs = getattr(result_obj, "segments", None) or []
    all_words: list[dict[str, Any]] = []

    for si, seg in enumerate(segs):
        words_out: list[dict[str, Any]] = []
        raw_words = getattr(seg, "words", None) or []
        for w in raw_words:
            txt = str(getattr(w, "word", "") or "").strip()
            if not txt:
                continue
            ws = round(max(0.0, float(getattr(w, "start", 0.0) or 0.0)), 3)
            we = round(max(ws + 0.02, float(getattr(w, "end", ws + 0.05) or (ws + 0.05))), 3)
            prob = round(float(getattr(w, "probability", 1.0) or 1.0), 3)
            w_item = {"word": txt, "start_sec": ws, "end_sec": we, "prob": prob}
            words_out.append(w_item)
            all_words.append(w_item)
        seg_txt = str(getattr(seg, "text", "") or "").strip()
        if not seg_txt and words_out:
            seg_txt = " ".join(w["word"] for w in words_out)
        if not seg_txt:
            continue
        s0 = round(max(0.0, float(getattr(seg, "start", words_out[0]["start_sec"] if words_out else 0.0) or 0.0)), 3)
        s1 = round(max(s0 + 0.05, float(getattr(seg, "end", words_out[-1]["end_sec"] if words_out else s0 + 0.2) or (s0 + 0.2))), 3)
        lines.append({
            "id": f"l{si + 1:02d}",
            "text": seg_txt,
            "start_sec": s0,
            "end_sec": s1,
            "words": words_out,
        })

    # If user supplied multi-line lyrics_text and stable-ts merged them into one segment, re-split by user lines
    if lyrics_text and len(all_words) >= 2:
        user_lines = [ln.strip() for ln in lyrics_text.splitlines() if ln.strip()]
        if len(user_lines) > 1 and len(lines) != len(user_lines):
            rebuilt: list[dict[str, Any]] = []
            cursor = 0
            for li, uln in enumerate(user_lines):
                n_toks = max(1, len(uln.split()))
                chunk = all_words[cursor : cursor + n_toks]
                if not chunk:
                    break
                cursor += len(chunk)
                rebuilt.append({
                    "id": f"l{li + 1:02d}",
                    "text": uln,
                    "start_sec": chunk[0]["start_sec"],
                    "end_sec": chunk[-1]["end_sec"],
                    "words": chunk,
                })
            if rebuilt:
                return rebuilt

    return lines


def _worker_run(audio_path: str, lyrics_text: str | None, model_name: str, language: str, out_path: str) -> int:
    t0 = time.perf_counter()
    backend = "unknown"
    device = "unknown"
    fallback_reason: str | None = None
    mode = "forced_align" if (lyrics_text and lyrics_text.strip()) else "transcribe"

    import stable_whisper

    model = None
    want = os.environ.get("CELSTUDIO_LYRICS_BACKEND", "mlx").strip().lower()
    if want != "cpu":
        try:
            import mlx.core as mx  # noqa: F401
            device = str(mx.default_device())
            model = stable_whisper.load_mlx_whisper(model_name)
            backend = f"stable_ts_mlx:{device}"
        except Exception as exc:
            fallback_reason = f"mlx unavailable ({type(exc).__name__}: {exc})"

    if model is None:
        try:
            model = stable_whisper.load_faster_whisper(model_name, device="cpu", compute_type="int8")
            backend = "faster_whisper:cpu"
            device = "cpu"
        except Exception as exc_fw:
            model = stable_whisper.load_model(model_name, device="cpu")
            backend = "whisper:cpu"
            device = "cpu"
            fallback_reason = f"{fallback_reason or ''}; faster_whisper={exc_fw}".strip("; ")

    t_load = time.perf_counter() - t0
    print(f"[lyrics] backend={backend} model={model_name} mode={mode} load={t_load:.2f}s", file=sys.stderr, flush=True)

    t1 = time.perf_counter()
    if mode == "forced_align":
        res = model.align(audio_path, lyrics_text.strip(), language=language)
    else:
        res = model.transcribe(audio_path, language=language, word_timestamps=True)
    t_inf = time.perf_counter() - t1
    lines = _normalize_lines(res, lyrics_text=lyrics_text)
    word_count = sum(len(ln.get("words") or []) for ln in lines)

    payload: dict[str, Any] = {
        "ok": True,
        "schemaVersion": LYRICS_CACHE_VERSION,
        "audioPath": str(Path(audio_path).resolve()),
        "model": model_name,
        "language": language,
        "mode": mode,
        "backend": backend,
        "device": device,
        "fallbackReason": fallback_reason,
        "loadSec": round(t_load, 3),
        "inferenceSec": round(t_inf, 3),
        "wallSec": round(time.perf_counter() - t0, 3),
        "peakRssMb": _peak_rss_mb(),
        "pid": os.getpid(),
        "lineCount": len(lines),
        "wordCount": word_count,
        "lines": lines,
    }
    Path(out_path).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


def align_lyrics(
    audio_path: str | Path,
    *,
    lyrics_text: str | None = None,
    lyrics_file: str | Path | None = None,
    model_name: str = "base",
    language: str = "en",
    cache_dir: str | Path | None = None,
    root: str | Path | None = None,
    out_path: str | Path | None = None,
    max_cache_bytes: int = DEFAULT_LYRICS_CACHE_MAX_BYTES,
    timeout_sec: int = 300,
) -> dict[str, Any]:
    """Align (or transcribe) lyrics against an audio file in an isolated subprocess with disk caching."""
    ap = Path(audio_path).expanduser().resolve()
    if not ap.is_file():
        raise FileNotFoundError(f"Audio file not found: {ap}")

    eff_text = lyrics_text
    if eff_text is None and lyrics_file is not None:
        lf = Path(lyrics_file).expanduser().resolve()
        if not lf.is_file():
            raise FileNotFoundError(f"Lyrics file not found: {lf}")
        eff_text = lf.read_text(encoding="utf-8")

    eff_model = str(model_name or "base").strip()
    eff_lang = str(language or "en").strip().lower()
    audio_sha = _sha256_file(ap)
    text_sha = hashlib.sha256((eff_text or "").strip().encode("utf-8")).hexdigest()[:16]
    key_raw = f"{LYRICS_CACHE_VERSION}|{audio_sha}|{text_sha}|{eff_model}|{eff_lang}"
    cache_key = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:24]

    if cache_dir is not None:
        c_root = Path(cache_dir).expanduser().resolve()
    elif root is not None:
        c_root = Path(root).expanduser().resolve() / ".lyrics_cache"
    else:
        c_root = ap.parent / ".lyrics_cache"
    entry_dir = c_root / cache_key
    cached_json = entry_dir / "lyrics_map.json"

    if cached_json.is_file():
        try:
            data = json.loads(cached_json.read_text(encoding="utf-8"))
            if data.get("cacheKey") == cache_key and data.get("ok"):
                os.utime(entry_dir, None)
                data["cacheHit"] = True
                if out_path is not None:
                    atomic_write_json(Path(out_path), data)
                    data["lyricsMapPath"] = str(Path(out_path).resolve())
                return data
        except Exception:
            pass

    entry_dir.mkdir(parents=True, exist_ok=True)
    repo_root = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}:{prev_pp}" if prev_pp else repo_root

    with tempfile.TemporaryDirectory(prefix="cel_lyrics_") as td:
        tmp_out = Path(td) / "lyrics_map.json"
        cmd = [
            sys.executable, "-m", "engine.lyrics",
            "--audio", str(ap),
            "--model", eff_model,
            "--language", eff_lang,
            "--out", str(tmp_out),
        ]
        if eff_text and eff_text.strip():
            txt_p = Path(td) / "lyrics.txt"
            txt_p.write_text(eff_text, encoding="utf-8")
            cmd += ["--lyrics-file", str(txt_p)]

        with heavy_compute_guard("lyrics_align"):
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_sec)
        if proc.returncode != 0 or not tmp_out.is_file():
            err = (proc.stderr or proc.stdout or "")[-600:]
            raise RuntimeError(f"lyrics alignment subprocess failed (rc={proc.returncode}): {err}")
        data = json.loads(tmp_out.read_text(encoding="utf-8"))
        if proc.stderr.strip():
            data["stderrLog"] = proc.stderr.strip()

    data["cacheKey"] = cache_key
    data["cacheHit"] = False
    data["lyricsMapPath"] = str(cached_json)
    atomic_write_json(cached_json, data)
    if out_path is not None:
        op = Path(out_path).expanduser().resolve()
        atomic_write_json(op, data)
        data["lyricsMapPath"] = str(op)
    if max_cache_bytes > 0:
        evict_lru_dir_cache(c_root, max_cache_bytes)
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--lyrics-file", default=None)
    ap.add_argument("--model", default="base")
    ap.add_argument("--language", default="en")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    txt = Path(args.lyrics_file).read_text(encoding="utf-8") if args.lyrics_file else None
    return _worker_run(args.audio, txt, args.model, args.language, args.out)


if __name__ == "__main__":
    sys.exit(main())
