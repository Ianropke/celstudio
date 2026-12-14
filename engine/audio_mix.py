"""CelStudio v8 multi-track audio engine: procedural SFX, scene/film SFX tracks, J/L-cuts & FFmpeg mixdown."""

import math
import os
import subprocess
import wave
import numpy as np


SFX_PRESETS = ("pop", "whoosh", "thud", "slam", "ding", "spark", "click")


def synth_sfx_wav(preset: str, out_path: str, sample_rate: int = 44100) -> str:
    """Synthesize clean zero-dependency procedural comic SFX WAV file."""
    p = str(preset or "pop").lower()
    rng = np.random.default_rng(1337)

    if p == "whoosh":
        dur = 0.42
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        env = np.sin(math.pi * (t / dur)) ** 1.4
        noise = rng.normal(0.0, 1.0, n)
        # Simple swept lowpass moving average for airy whoosh + subtle pitch swoosh
        k = np.clip((1.0 - np.abs(t / dur - 0.45) * 2.0), 0.1, 1.0)
        swoosh = np.sin(2.0 * math.pi * (140.0 + 480.0 * k) * t) * 0.25
        filt = np.convolve(noise, np.ones(18) / 18.0, mode="same")
        sig = (filt * 0.85 + swoosh) * env * 0.72
    elif p == "thud":
        dur = 0.30
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        freq = 125.0 * np.exp(-t * 9.0) + 42.0
        phase = np.cumsum(2.0 * math.pi * freq / sample_rate)
        env = np.exp(-t * 14.0)
        sig = (np.sin(phase) * 0.85 + rng.normal(0, 0.2, n) * np.exp(-t * 35.0)) * env * 0.85
    elif p == "slam":
        dur = 0.48
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        freq = 160.0 * np.exp(-t * 10.0) + 38.0
        phase = np.cumsum(2.0 * math.pi * freq / sample_rate)
        env = np.exp(-t * 7.5)
        punch = np.tanh(np.sin(phase) * 1.6)
        crunch = rng.normal(0, 0.45, n) * np.exp(-t * 22.0)
        sig = (punch * 0.8 + crunch) * env * 0.85
    elif p == "ding":
        dur = 0.55
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        env = np.exp(-t * 6.5)
        sig = (np.sin(2 * math.pi * 1046.5 * t) * 0.65 + np.sin(2 * math.pi * 1567.98 * t) * 0.30) * env * 0.70
    elif p == "spark":
        dur = 0.32
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        env = np.exp(-t * 11.0)
        crackle = rng.normal(0, 1.0, n)
        crackle[np.abs(crackle) < 1.2] *= 0.2
        zaps = np.sin(2 * math.pi * (880.0 + 1600.0 * np.exp(-t * 12.0)) * t) * 0.35
        sig = np.clip((crackle * 0.5 + zaps) * env, -1.0, 1.0) * 0.75
    elif p == "click":
        dur = 0.09
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        env = np.exp(-t * 65.0)
        sig = (np.sin(2 * math.pi * 1950.0 * t) * 0.5 + rng.normal(0, 0.4, n)) * env * 0.75
    else:  # "pop"
        dur = 0.14
        n = int(sample_rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        freq = 280.0 + 520.0 * (t / dur)
        phase = np.cumsum(2.0 * math.pi * freq / sample_rate)
        env = np.exp(-t * 26.0)
        sig = np.sin(phase) * env * 0.80

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype("<i2")
    stereo = np.column_stack([pcm, pcm]).tobytes()
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(stereo)
    return out_path


def _resolve_audio_ref(root: str, film_id: str, scene_id: str | None, ref: str) -> str | None:
    if not ref:
        return None
    if os.path.isabs(ref) and os.path.exists(ref):
        return ref
    cands = [
        os.path.join(root, ref),
        os.path.join(root, "films", film_id, "audio", os.path.basename(ref)),
        os.path.join(root, "library", "audio", os.path.basename(ref)),
    ]
    if scene_id:
        cands.insert(1, os.path.join(root, "scenes", scene_id, "assets", ref))
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def _clip_timeline_spans(resolved_clips: list[dict]) -> list[tuple[int, dict]]:
    spans = []
    acc = 0
    for cl in resolved_clips:
        spans.append((acc, cl))
        acc += int(cl.get("durationMs") or 0)
    return spans


def build_film_audio_mix(
    root: str,
    film: dict,
    resolved_clips: list[dict],
    total_ms: int,
    out_wav: str,
    scene_only: bool = False,
) -> str | None:
    """Mix music track, film/scene SFX triggers, and J/L-cut scene audio stems into one stereo 44.1kHz WAV.

    Returns `None` when no active audio tracks should be muxed (preserving `-an` muted exports cleanly).
    """
    film_id = film.get("id") or "film"
    aud = film.get("audio") or {}
    stems: list[dict] = []

    silent_tail_ms = max(0.0, float(aud.get("silentTailMs") or film.get("silentTailMs") or 0.0))
    audio_cutoff_ms: float | None = max(0.0, float(total_ms) - silent_tail_ms) if silent_tail_ms > 0.0 else None

    mute_music = aud.get("muteMusicOnExport")
    if mute_music is None:
        mute_music = aud.get("muteOnExport", True)
    music_offset_ms = float(
        aud.get("audioStartOffsetMs") if aud.get("audioStartOffsetMs") is not None else (aud.get("offsetMs") or 0.0)
    )

    # 1. Primary reference music (skipped on single-scene render or muteOnExport / muteMusicOnExport)
    has_music = False
    if (not scene_only) and (not bool(mute_music)) and aud.get("file"):
        mp = _resolve_audio_ref(root, film_id, None, aud["file"])
        if mp:
            explicit_cut = float(aud["audioCutMs"]) if aud.get("audioCutMs") else None
            if audio_cutoff_ms is not None:
                eff_cut = min(explicit_cut, audio_cutoff_ms) if explicit_cut is not None else audio_cutoff_ms
            else:
                eff_cut = explicit_cut
            if eff_cut is None or eff_cut > 20.0:
                has_music = True
                stems.append({
                    "path": mp,
                    "isMusic": True,
                    "atMs": 0,
                    "trimStartMs": music_offset_ms,
                    "cutEndMs": eff_cut,
                    "volume": float(aud.get("volume", 1.0)),
                    "fadeInMs": float(aud.get("fadeInMs") or 0.0),
                    "fadeOutMs": float(aud.get("fadeOutMs") or (120.0 if audio_cutoff_ms is not None else 0.0)),
                })

    duck_windows: list[tuple[float, float, float]] = []
    auto_duck = aud.get("autoDuck", True) is not False
    default_duck_db = float(aud.get("duckDb", -9.0))
    att_s = max(0.02, float(aud.get("duckAttackMs", 220)) / 1000.0)
    rel_s = max(0.02, float(aud.get("duckReleaseMs", 320)) / 1000.0)

    # 2. Film-level SFX / ambient stems
    sfx_cache_dir = os.path.join(root, ".audio_cache")
    if not scene_only:
        for idx, sfx in enumerate(film.get("sfxTracks") or []):
            if sfx.get("enabled", True) is False:
                continue
            sp = _resolve_audio_ref(root, film_id, None, sfx.get("file", ""))
            if not sp and sfx.get("preset"):
                sp = synth_sfx_wav(sfx["preset"], os.path.join(sfx_cache_dir, f"sfx_{sfx['preset']}.wav"))
            if sp:
                at_ms = max(0.0, float(sfx.get("atMs", 0.0)))
                dur_ms = float(sfx["durationMs"]) if sfx.get("durationMs") else None
                stems.append({
                    "path": sp,
                    "atMs": at_ms,
                    "trimStartMs": float(sfx.get("trimStartMs") or 0.0),
                    "cutEndMs": dur_ms,
                    "volume": float(sfx.get("volume", 0.85)),
                    "fadeInMs": float(sfx.get("fadeInMs") or 0.0),
                    "fadeOutMs": float(sfx.get("fadeOutMs") or 0.0),
                })
                if auto_duck and sfx.get("duckMusic"):
                    d_db = float(sfx.get("duckDb", default_duck_db))
                    fl = max(0.05, min(0.95, 10.0 ** (d_db / 20.0)))
                    end_s = (at_ms + (dur_ms or 1200.0)) / 1000.0
                    duck_windows.append((at_ms / 1000.0, end_s, fl))

    # 3. Scene-level SFX + J-cut / L-cut audio tracks
    for clip_start_ms, cl in _clip_timeline_spans(resolved_clips):
        sc = cl.get("scene") or {}
        sid = sc.get("id") or cl.get("sceneId")
        clip_dur = float(cl.get("durationMs") or sc.get("durationMs") or 0)

        for sfx in sc.get("sfx") or []:
            if sfx.get("enabled", True) is False:
                continue
            sp = _resolve_audio_ref(root, film_id, sid, sfx.get("file", ""))
            if not sp and sfx.get("preset"):
                sp = synth_sfx_wav(sfx["preset"], os.path.join(sfx_cache_dir, f"sfx_{sfx['preset']}.wav"))
            if sp:
                stems.append({
                    "path": sp,
                    "atMs": max(0.0, clip_start_ms + float(sfx.get("atMs", 0.0))),
                    "trimStartMs": float(sfx.get("trimStartMs") or 0.0),
                    "cutEndMs": float(sfx["durationMs"]) if sfx.get("durationMs") else None,
                    "volume": float(sfx.get("volume", 0.85)),
                    "fadeInMs": float(sfx.get("fadeInMs") or 0.0),
                    "fadeOutMs": float(sfx.get("fadeOutMs") or 0.0),
                })

        # J/L-cut scene audio track (dialogue / ambient foley overlapping adjacent cuts)
        scene_aud_ref = cl.get("sceneAudioFile") or (sc.get("audio") or {}).get("file")
        if scene_aud_ref and not (scene_only and cl.get("audioMuteInScene")):
            sp = _resolve_audio_ref(root, film_id, sid, scene_aud_ref)
            if sp:
                lead_in = max(0.0, float(cl.get("audioLeadInMs") or 0.0))
                tail = max(0.0, float(cl.get("audioTailMs") or 0.0))
                start_at = max(0.0, clip_start_ms - lead_in)
                dur_stem = clip_dur + (clip_start_ms - start_at) + tail
                stems.append({
                    "path": sp,
                    "atMs": start_at,
                    "trimStartMs": float(cl.get("sceneAudioOffsetMs") or (sc.get("audio") or {}).get("offsetMs") or 0.0),
                    "cutEndMs": dur_stem,
                    "volume": float(cl.get("sceneAudioVolume") or (sc.get("audio") or {}).get("volume") or 0.9),
                    "fadeInMs": float(cl.get("audioFadeInMs") or (80.0 if lead_in > 0 else 0.0)),
                    "fadeOutMs": float(cl.get("audioFadeOutMs") or (120.0 if tail > 0 else 0.0)),
                })
                if auto_duck and cl.get("duckMusic", True) is not False:
                    d_db = float(cl.get("duckDb", default_duck_db))
                    fl = max(0.05, min(0.95, 10.0 ** (d_db / 20.0)))
                    duck_windows.append((start_at / 1000.0, (start_at + dur_stem) / 1000.0, fl))

    if audio_cutoff_ms is not None:
        clamped_stems: list[dict] = []
        for st in stems:
            at_ms = float(st.get("atMs") or 0.0)
            if at_ms >= audio_cutoff_ms - 10.0:
                continue
            rem_ms = audio_cutoff_ms - at_ms
            if st.get("cutEndMs") is not None:
                st["cutEndMs"] = min(float(st["cutEndMs"]), rem_ms)
            else:
                st["cutEndMs"] = rem_ms
            clamped_stems.append(st)
        stems = clamped_stems

    if not stems or film.get("muteAllOnExport"):
        return None

    # Merge overlapping duck windows cleanly
    merged_ducks: list[tuple[float, float, float]] = []
    for ds, de, fl in sorted(duck_windows):
        if de <= ds:
            continue
        if merged_ducks and ds <= merged_ducks[-1][1] + rel_s:
            ps, pe, pfl = merged_ducks[-1]
            merged_ducks[-1] = (ps, max(pe, de), min(pfl, fl))
        else:
            merged_ducks.append((ds, de, fl))

    total_s = max(0.1, float(total_ms) / 1000.0)
    cmd = ["ffmpeg", "-y", "-v", "error"]
    filter_parts = []
    labels = []

    for i, st in enumerate(stems):
        cmd += ["-i", st["path"]]
        chain = [
            f"[{i}:a]aformat=sample_rates=44100:channel_layouts=stereo",
        ]
        t_start = max(0.0, st["trimStartMs"] / 1000.0)
        if st["cutEndMs"] is not None:
            t_end = t_start + max(0.02, st["cutEndMs"] / 1000.0)
            chain.append(f"atrim=start={t_start:.3f}:end={t_end:.3f}")
        elif t_start > 0.0:
            chain.append(f"atrim=start={t_start:.3f}")
        chain.append("asetpts=PTS-STARTPTS")
        chain.append(f"volume={max(0.0, st['volume']):.3f}")

        if st["fadeInMs"] > 5:
            chain.append(f"afade=t=in:st=0:d={st['fadeInMs']/1000.0:.3f}")
        if st["fadeOutMs"] > 5 and st["cutEndMs"] is not None:
            stem_d = max(0.05, st["cutEndMs"] / 1000.0)
            fo_d = min(stem_d * 0.5, st["fadeOutMs"] / 1000.0)
            chain.append(f"afade=t=out:st={max(0.0, stem_d - fo_d):.3f}:d={fo_d:.3f}")

        delay_ms = int(round(max(0.0, st["atMs"])))
        if delay_ms > 0:
            chain.append(f"adelay={delay_ms}|{delay_ms}")

        if st.get("isMusic") and has_music and merged_ducks:
            terms = []
            for ds, de, fl in merged_ducks[:16]:
                ramp_in_s = max(0.0, ds - att_s)
                ramp_out_e = de + rel_s
                terms.append(
                    f"if(between(t,{ramp_in_s:.3f},{ds:.3f}),1-(1-{fl:.3f})*(t-{ramp_in_s:.3f})/{att_s:.3f},"
                    f"if(between(t,{ds:.3f},{de:.3f}),{fl:.3f},"
                    f"if(between(t,{de:.3f},{ramp_out_e:.3f}),{fl:.3f}+(1-{fl:.3f})*(t-{de:.3f})/{rel_s:.3f},1)))"
                )
            duck_expr = "*".join(terms)
            chain.append(f"volume='{duck_expr}':eval=frame")

        lbl = f"[s{i}]"
        filter_parts.append(",".join(chain) + lbl)
        labels.append(lbl)

    mix_expr = (
        f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,"
        f"alimiter=limit=0.95,apad=whole_dur={total_s:.3f},atrim=end={total_s:.3f}[aout]"
    )
    filter_parts.append(mix_expr)

    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)
    cmd += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "[aout]",
        "-ar", "44100",
        "-ac", "2",
        "-c:a", "pcm_s16le",
        out_wav,
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0 or not os.path.exists(out_wav):
        raise RuntimeError(f"Audio mixdown failed: {proc.stderr.strip()}")
    return out_wav


def configure_film_audio_ducking(
    root,
    film_id: str,
    enabled: bool = True,
    duck_db: float = -8.0,
    attack_ms: int = 120,
    release_ms: int = 350,
) -> dict:
    """Update automatic music ducking settings inside films/<film_id>/film.json."""
    import json
    from pathlib import Path

    fjson = Path(root) / "films" / str(film_id) / "film.json"
    if not fjson.exists():
        return {"ok": False, "error": f"Film not found: {film_id}"}
    film = json.loads(fjson.read_text(encoding="utf-8"))
    audio = film.setdefault("audio", {})
    audio["autoDuck"] = bool(enabled)
    audio["duckDb"] = float(max(-30.0, min(0.0, duck_db)))
    audio["duckAttackMs"] = int(max(20, min(1000, attack_ms)))
    audio["duckReleaseMs"] = int(max(40, min(2000, release_ms)))
    fjson.write_text(json.dumps(film, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "filmId": film_id, "audio": audio}
