"""CelStudio v9.0 Local Subtitles & Voiceover Engine (Whisper.cpp + macOS Say + Safe-Zone Karaoke Rendering)."""

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from engine.studio_fabric import heavy_compute_guard

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_whisper_cli() -> str | None:
    """Locate local whisper-cli binary (Homebrew whisper.cpp)."""
    for cand in (
        shutil.which("whisper-cli"),
        shutil.which("whisper-cpp"),
        "/opt/homebrew/bin/whisper-cli",
        "/usr/local/bin/whisper-cli",
    ):
        if cand and os.path.exists(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def find_whisper_model(root: str | None = None) -> str | None:
    """Locate GGML Whisper model weights in CELSTUDIO_MODELS_DIR or models/."""
    env_dir = os.environ.get("CELSTUDIO_MODELS_DIR")
    if env_dir and os.path.isdir(env_dir):
        for fn in ("ggml-base.bin", "ggml-small.bin", "ggml-tiny.bin", "ggml-base.en.bin", "ggml-tiny.en.bin"):
            cand = os.path.join(env_dir, fn)
            if os.path.exists(cand) and os.path.getsize(cand) > 100_000:
                return cand
    bases = [root, ENGINE_ROOT] if root else [ENGINE_ROOT]
    for b in bases:
        if not b:
            continue
        for fn in ("ggml-base.bin", "ggml-small.bin", "ggml-tiny.bin", "ggml-base.en.bin", "ggml-tiny.en.bin"):
            cand = os.path.join(b, "models", fn)
            if os.path.exists(cand) and os.path.getsize(cand) > 100_000:
                return cand
    return None


def _vad_fallback_subtitles(wav_path: str) -> list[dict]:
    """Deterministic RMS energy segmentation fallback when whisper-cli/model is unavailable."""
    with wave.open(wav_path, "rb") as wf:
        sr = wf.getframerate()
        raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if wf.getnchannels() > 1:
            raw = raw.reshape(-1, wf.getnchannels()).mean(axis=1)
    hop = max(1, int(sr * 0.1))
    cues: list[dict] = []
    in_seg = False
    s_ms = 0
    for i in range(0, len(raw), hop):
        rms = float(np.sqrt(np.mean(raw[i : i + hop] ** 2) + 1e-10))
        t_ms = int(round((i / sr) * 1000.0))
        if rms > 0.03 and not in_seg:
            in_seg = True
            s_ms = t_ms
        elif rms <= 0.02 and in_seg and t_ms - s_ms >= 350:
            cues.append({
                "id": f"sub_{len(cues)}",
                "startMs": s_ms,
                "endMs": t_ms,
                "text": "[Speech segment]",
                "words": [{"word": "[Speech]", "startMs": s_ms, "endMs": t_ms}],
            })
            in_seg = False
    if in_seg:
        end_ms = int(round((len(raw) / sr) * 1000.0))
        cues.append({
            "id": f"sub_{len(cues)}",
            "startMs": s_ms,
            "endMs": end_ms,
            "text": "[Speech segment]",
            "words": [{"word": "[Speech]", "startMs": s_ms, "endMs": end_ms}],
        })
    return cues


def transcribe_audio_whisper(
    audio_path: str,
    language: str = "auto",
    root: str | None = None,
    model_path: str | None = None,
    initial_prompt: str | None = None,
) -> dict:
    """Transcribe speech from any audio/video file using local whisper-cli + word timestamps."""
    if not audio_path or not os.path.exists(audio_path):
        raise FileNotFoundError(f"Audio/video not found: {audio_path}")

    cli = find_whisper_cli()
    model = model_path or find_whisper_model(root)
    with tempfile.TemporaryDirectory(prefix="cel_whisper_") as tmp:
        wav16 = os.path.join(tmp, "speech_16k.wav")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", audio_path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav16],
            check=True,
        )
        if not cli or not model:
            cues = _vad_fallback_subtitles(wav16)
            return {
                "ok": True,
                "backend": "vad_fallback",
                "isFallback": True,
                "language": language,
                "cues": cues,
                "text": " ".join(c["text"] for c in cues),
            }

        out_prefix = os.path.join(tmp, "transcript")
        cmd = [
            cli, "-m", model, "-f", wav16,
            "-l", language or "auto",
            "-ojf", "-of", out_prefix,
            "-ml", "44", "-sow",
        ]
        if initial_prompt and str(initial_prompt).strip():
            cmd += ["--prompt", str(initial_prompt).strip()]
        with heavy_compute_guard("whisper_cli", studio="celstudio"):
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        json_p = f"{out_prefix}.json"
        if proc.returncode != 0 or not os.path.exists(json_p):
            raise RuntimeError(f"whisper-cli failed: {proc.stderr.strip()}")

        raw_doc = json.load(open(json_p, "r", encoding="utf-8"))
        cues: list[dict] = []
        for idx, seg in enumerate(raw_doc.get("transcription") or []):
            off = seg.get("offsets") or {}
            s_ms = int(off.get("from", 0))
            e_ms = int(off.get("to", max(s_ms + 300, s_ms)))
            txt = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
            if not txt:
                continue
            words: list[dict] = []
            cur_word = ""
            w_start: int | None = None
            w_end = s_ms
            for tok in seg.get("tokens") or []:
                t_str = str(tok.get("text") or "")
                if t_str.startswith("[_") and t_str.endswith("]"):
                    continue
                t_off = tok.get("offsets") or {}
                ts0 = int(t_off.get("from", s_ms))
                ts1 = int(t_off.get("to", ts0 + 80))
                if t_str.startswith(" ") and cur_word.strip():
                    words.append({"word": cur_word.strip(), "startMs": w_start if w_start is not None else s_ms, "endMs": max(w_end, (w_start or s_ms) + 40)})
                    cur_word = t_str.lstrip()
                    w_start = ts0
                    w_end = ts1
                else:
                    if w_start is None:
                        w_start = ts0
                    cur_word += t_str
                    w_end = max(w_end, ts1)
            if cur_word.strip():
                words.append({"word": cur_word.strip(), "startMs": w_start if w_start is not None else s_ms, "endMs": max(w_end, (w_start or s_ms) + 40)})

            # Split multi-word tokens cleanly if whisper grouped punctuation with spaces
            if not words:
                split_w = txt.split()
                span = max(120, e_ms - s_ms)
                step = span / max(1, len(split_w))
                words = [
                    {"word": w, "startMs": int(round(s_ms + wi * step)), "endMs": int(round(s_ms + (wi + 1) * step))}
                    for wi, w in enumerate(split_w)
                ]

            cues.append({
                "id": f"sub_{len(cues)}",
                "startMs": s_ms,
                "endMs": max(e_ms, s_ms + 250),
                "text": txt,
                "words": words,
            })

        detected_lang = (raw_doc.get("result") or {}).get("language") or language
        return {
            "ok": True,
            "backend": "whisper_cpp",
            "isFallback": False,
            "model": os.path.basename(model),
            "language": detected_lang,
            "cues": cues,
            "text": " ".join(c["text"] for c in cues),
        }


def generate_voiceover_wav(
    text: str,
    out_wav: str,
    voice: str = "Daniel",
    rate_wpm: int = 175,
) -> dict:
    """Synthesize local on-device voiceover WAV via macOS `say` + FFmpeg (0 kr., offline)."""
    txt = str(text or "").strip()
    if not txt:
        raise ValueError("Voiceover text cannot be empty")
    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)

    say_bin = shutil.which("say")
    backend = "macos_say"
    if say_bin:
        with tempfile.TemporaryDirectory(prefix="cel_say_") as tmp:
            aiff_p = os.path.join(tmp, "vo.aiff")
            subprocess.run(
                [say_bin, "-v", voice, "-r", str(max(90, min(320, int(rate_wpm)))), "-o", aiff_p, "--", txt],
                check=True,
            )
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", aiff_p, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", out_wav],
                check=True,
            )
    else:
        backend = "synthetic_fallback"
        sr = 44100
        dur = max(0.8, len(txt.split()) * 0.36)
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False)
        env = np.clip(np.sin(math.pi * t / dur) * 2.0, 0.0, 1.0)
        sig = 0.25 * np.sin(2.0 * math.pi * 165.0 * t) * env
        pcm = np.clip(sig * 32767.0, -32767, 32767).astype("<i2")
        with wave.open(out_wav, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(np.column_stack([pcm, pcm]).tobytes())

    pr = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", out_wav],
        capture_output=True, text=True, check=True,
    )
    dur_ms = int(round(float(json.loads(pr.stdout)["format"]["duration"]) * 1000.0))
    return {
        "ok": True,
        "path": out_wav,
        "durationMs": dur_ms,
        "voice": voice,
        "rateWpm": int(rate_wpm),
        "backend": backend,
    }


def _load_subtitle_font(px: int, bold: bool = True, sans_editorial: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if sans_editorial:
        from engine.vector_graphics import load_editorial_sans_font
        return load_editorial_sans_font(px, bold=bold)
    cands = (
        [
            "/System/Library/Fonts/Supplemental/Impact.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Georgia.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    )
    for fp in cands:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=max(16, int(px)))
            except Exception:
                pass
    return ImageFont.load_default()


def draw_subtitle_overlay(W: int, H: int, layer: dict, t_ms: float) -> Image.Image:
    """Render Safe-Zone-compliant live subtitles (karaoke / kinetic / comic / editorial) onto transparent RGBA."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cues = layer.get("cues") or []
    active = None
    for c in cues:
        s0 = float(c.get("startMs", 0))
        s1 = float(c.get("endMs", s0 + 800))
        if s0 <= t_ms <= s1:
            active = c
            break
    if not active:
        return ov

    style = str(layer.get("style") or "karaoke").lower()
    is_nordic = style == "nordic_editorial"
    is_4x5 = H > W and abs((W / max(1.0, float(H))) - 0.8) < 0.05
    font_size = int(layer.get("fontSize") or max(28, round(W * (0.050 if is_nordic else 0.048))))
    font = _load_subtitle_font(font_size, bold=(style != "editorial"), sans_editorial=is_nordic)
    is_tall = H > W
    safe_margin_x = int(round(W * 72 / 1080)) if is_4x5 else max(84 if is_tall else 64, int(W * 0.08))
    max_line_w = W - safe_margin_x * 2
    if is_nordic and is_4x5:
        default_y = int(round(H * 240 / 1350))
        y_center = int(layer.get("y") or default_y)
        y_center = max(int(round(H * 140 / 1350)), min(int(round(H * 340 / 1350)), y_center))
    else:
        default_y = int(H * (0.75 if is_tall else 0.84))
        y_center = int(layer.get("y") or default_y)
        if is_tall:
            y_center = max(int(H * 0.12), min(int(H - 350), y_center))

    words = active.get("words") or [
        {"word": w, "startMs": active["startMs"], "endMs": active["endMs"]}
        for w in str(active.get("text") or "").split()
    ]
    if not words:
        return ov

    # Chunk long cue into up to 4 words at a time around current word for crisp mobile legibility
    max_chunk = int(layer.get("maxWordsPerLine") or 4)
    active_wi = 0
    for wi, wd in enumerate(words):
        if float(wd.get("startMs", 0)) <= t_ms:
            active_wi = wi
    chunk_idx = active_wi // max(1, max_chunk)
    vis_words = words[chunk_idx * max_chunk : (chunk_idx + 1) * max_chunk]

    draw = ImageDraw.Draw(ov)
    space_w = draw.textbbox((0, 0), " ", font=font)[2]
    word_boxes = []
    total_w = 0
    max_h = 0
    for wd in vis_words:
        txt = str(wd.get("word") or "")
        bb = draw.textbbox((0, 0), txt, font=font)
        ww, wh = bb[2] - bb[0], bb[3] - bb[1]
        word_boxes.append((wd, txt, ww, wh))
        total_w += ww + space_w
        max_h = max(max_h, wh)
    total_w = max(1, total_w - space_w)
    if total_w > max_line_w:
        scale_down = max_line_w / total_w
        font = _load_subtitle_font(max(18, int(font_size * scale_down)), bold=(style != "editorial"), sans_editorial=is_nordic)
        word_boxes = []
        total_w = 0
        max_h = 0
        space_w = draw.textbbox((0, 0), " ", font=font)[2]
        for wd in vis_words:
            txt = str(wd.get("word") or "")
            bb = draw.textbbox((0, 0), txt, font=font)
            ww, wh = bb[2] - bb[0], bb[3] - bb[1]
            word_boxes.append((wd, txt, ww, wh))
            total_w += ww + space_w
            max_h = max(max_h, wh)
        total_w = max(1, total_w - space_w)

    start_x = (W - total_w) // 2
    text_y = y_center - max_h // 2
    pad_x, pad_y = 22, 14

    if style in ("karaoke", "comic"):
        bg_col = (20, 20, 24, 215) if style == "karaoke" else (255, 246, 229, 240)
        border_col = (255, 216, 77, 255) if style == "karaoke" else (20, 20, 24, 255)
        draw.rounded_rectangle(
            (start_x - pad_x, text_y - pad_y, start_x + total_w + pad_x, text_y + max_h + pad_y + 6),
            radius=16, fill=bg_col, outline=border_col, width=3,
        )
    elif style == "editorial":
        draw.rounded_rectangle(
            (start_x - pad_x, text_y - pad_y, start_x + total_w + pad_x, text_y + max_h + pad_y + 6),
            radius=12, fill=(247, 240, 226, 232), outline=(140, 62, 42, 230), width=2,
        )
    elif style == "nordic_editorial":
        draw.rounded_rectangle(
            (start_x - pad_x, text_y - pad_y, start_x + total_w + pad_x, text_y + max_h + pad_y + 6),
            radius=14, fill=(11, 26, 43, 205),
        )

    cx = start_x
    for wd, txt, ww, wh in word_boxes:
        ws = float(wd.get("startMs", 0))
        we = float(wd.get("endMs", ws + 200))
        is_now = (ws <= t_ms <= we) or (style == "kinetic" and ws <= t_ms)
        if style == "karaoke":
            if is_now:
                draw.rounded_rectangle((cx - 7, text_y - 5, cx + ww + 7, text_y + max_h + 7), radius=9, fill=(255, 216, 77, 255))
                fill_c, stroke_c, sw = (20, 20, 24, 255), (255, 216, 77, 255), 0
            else:
                fill_c, stroke_c, sw = (255, 248, 235, 255), (20, 20, 24, 255), 3
        elif style == "comic":
            fill_c = (255, 77, 90, 255) if is_now else (20, 20, 24, 255)
            stroke_c, sw = (255, 246, 229, 255), 1
        elif style == "editorial":
            fill_c = (155, 42, 28, 255) if is_now else (28, 26, 24, 255)
            stroke_c, sw = (247, 240, 226, 255), 0
        elif style == "nordic_editorial":
            fill_c = (244, 247, 250, 255)
            stroke_c, sw = (11, 26, 43, 255), 0
        else:  # kinetic
            fill_c = (255, 216, 77, 255) if is_now else (255, 255, 255, 245)
            stroke_c, sw = (20, 20, 24, 255), 4
        draw.text((cx, text_y), txt, font=font, fill=fill_c, stroke_width=sw, stroke_fill=stroke_c)
        cx += ww + space_w
    return ov
