"""CelStudio v8 local lip-sync analyzer (Rhubarb if installed, else zero-dep NumPy spectral visemes) & comic mouth renderer."""

import json
import math
import os
import shutil
import subprocess
import numpy as np
from PIL import Image, ImageDraw


VISEMES = ("X", "A", "B", "C", "D", "F")


def analyze_lipsync(audio_path: str, fps: int = 24) -> dict:
    """Analyze speech audio into Preston Blair visemes (X, A, B, C, D, F) at `fps`."""
    if not audio_path or not os.path.exists(audio_path):
        raise FileNotFoundError(f"Audio file not found: {audio_path}")
    fps = max(8, min(60, int(fps)))

    rhubarb = shutil.which("rhubarb")
    if rhubarb:
        try:
            proc = subprocess.run([rhubarb, "-f", "json", audio_path], capture_output=True, text=True, timeout=60)
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                cues = [
                    {"tMs": int(round(float(c["start"]) * 1000.0)), "viseme": str(c.get("value", "X"))[:1]}
                    for c in data.get("mouthCues", [])
                ]
                dur_ms = int(round(float(data.get("metadata", {}).get("duration", 0)) * 1000.0))
                if cues:
                    return {"engine": "rhubarb", "fps": fps, "durationMs": dur_ms, "cues": cues}
        except Exception:
            pass

    sr = 16000
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", audio_path, "-ac", "1", "-ar", str(sr), "-f", "s16le", "pipe:1"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg lip-sync decode failed: {proc.stderr.decode('utf-8', 'ignore')}")

    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if len(samples) == 0:
        return {"engine": "numpy-spectral", "fps": fps, "durationMs": 0, "cues": [{"tMs": 0, "viseme": "X", "rms": 0.0}]}

    hop = max(1, int(round(sr / fps)))
    n_frames = max(1, int(math.ceil(len(samples) / hop)))
    peak = max(1e-4, float(np.percentile(np.abs(samples), 98)))

    cues = []
    for i in range(n_frames):
        chunk = samples[i * hop : (i + 1) * hop]
        if len(chunk) < 16:
            vis, rel = "X", 0.0
        else:
            rms = float(np.sqrt(np.mean(chunk * chunk)))
            rel = min(1.0, rms / max(0.05, peak * 0.65))
            # Zero-crossing rate proxies fricatives/high formants vs deep vowels
            zcr = float(np.mean(chunk[:-1] * chunk[1:] < 0))
            if rel < 0.08:
                vis = "X"
            elif rel < 0.22:
                vis = "A" if zcr < 0.14 else "F"
            elif rel < 0.45:
                vis = "B" if zcr > 0.18 else "C"
            elif rel < 0.72:
                vis = "C"
            else:
                vis = "D"
        cues.append({
            "tMs": int(round((i * 1000.0) / fps)),
            "viseme": vis,
            "rms": round(rel, 3),
        })

    return {
        "engine": "numpy-spectral",
        "fps": fps,
        "durationMs": int(round(len(samples) * 1000.0 / sr)),
        "cues": cues,
    }


def pick_viseme_at(cues: list[dict], t_ms: float) -> str:
    """Find active viseme shape at local time t_ms."""
    if not cues:
        return "X"
    cur = cues[0].get("viseme", "X")
    for c in cues:
        if float(c.get("tMs", 0)) <= t_ms:
            cur = c.get("viseme", "X")
        else:
            break
    return cur


def draw_vector_mouth(viseme: str, size: int = 120, ink: str = "#141418") -> Image.Image:
    """Render clean comic vector mouth sprite for a Preston Blair viseme."""
    v = str(viseme or "X").upper()[:1]
    w, h = int(size), int(round(size * 0.75))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = w / 2.0, h / 2.0
    lw = max(3, int(round(size * 0.045)))

    if v in ("X", "A"):
        # Closed subtle smile or pressed lips
        spread = w * (0.30 if v == "X" else 0.26)
        curve = h * (0.06 if v == "X" else 0.02)
        d.line([(cx - spread, cy), (cx, cy + curve), (cx + spread, cy)], fill=ink, width=lw + 1)
    elif v == "F":
        # Top teeth resting on lower lip
        rx, ry = w * 0.28, h * 0.18
        d.rounded_rectangle((cx - rx, cy - ry * 0.6, cx + rx, cy + ry * 0.9), radius=int(ry * 0.5), fill="#FFFFFF", outline=ink, width=lw)
        d.line([(cx - rx * 0.9, cy + ry * 0.25), (cx + rx * 0.9, cy + ry * 0.25)], fill=ink, width=max(2, lw - 1))
    elif v == "B":
        # Wide clenched grin showing teeth
        rx, ry = w * 0.34, h * 0.21
        d.rounded_rectangle((cx - rx, cy - ry, cx + rx, cy + ry), radius=int(ry * 0.65), fill="#FFFFFF", outline=ink, width=lw)
        d.line([(cx - rx, cy), (cx + rx, cy)], fill=ink, width=max(2, lw - 1))
    elif v == "C":
        # Mid-open vowel
        rx, ry = w * 0.30, h * 0.28
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill="#3B0D14", outline=ink, width=lw)
        d.chord((cx - rx * 0.8, cy - ry, cx + rx * 0.8, cy - ry * 0.25), 0, 180, fill="#FFFFFF")
        d.chord((cx - rx * 0.65, cy + ry * 0.15, cx + rx * 0.65, cy + ry * 0.95), 180, 360, fill="#E85A6B")
    else:  # "D" or anything wide open
        rx, ry = w * 0.34, h * 0.38
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill="#2B0910", outline=ink, width=lw)
        d.chord((cx - rx * 0.85, cy - ry, cx + rx * 0.85, cy - ry * 0.3), 0, 180, fill="#FFFFFF")
        d.chord((cx - rx * 0.72, cy + ry * 0.05, cx + rx * 0.72, cy + ry * 0.95), 180, 360, fill="#FF6B7A")

    return img


def is_blinking_at(
    t_ms: float,
    interval_ms: float = 3400.0,
    blink_dur_ms: float = 135.0,
    seed: int = 7,
) -> float:
    """Return smooth closedness in [0.0, 1.0] for an organic jittered eye-blink cycle."""
    t_ms = float(t_ms)
    if t_ms < 180.0:
        return 0.0
    interval_ms = max(900.0, float(interval_ms))
    blink_dur_ms = max(60.0, min(400.0, float(blink_dur_ms)))
    cycle_idx = int(math.floor(t_ms / interval_ms))
    # Deterministic organic jitter per cycle so blinks feel natural rather than metronomic
    jitter = ((math.sin((cycle_idx + 1) * 12.9898 + seed * 78.233) * 0.5 + 0.5) * 0.45 + 0.25) * interval_ms
    blink_start = cycle_idx * interval_ms + jitter
    dt = t_ms - blink_start
    if 0.0 <= dt <= blink_dur_ms:
        return math.sin(math.pi * (dt / blink_dur_ms))
    return 0.0


def draw_vector_blink(
    closed_amt: float,
    width: int = 120,
    skin_color: str = "#E6B998",
    ink: str = "#141418",
) -> Image.Image:
    """Render crisp closed comic eyelids centered at anchor while closed_amt > 0.15."""
    w = max(32, int(width))
    h = max(16, int(round(w * 0.34)))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if closed_amt <= 0.15:
        return img

    d = ImageDraw.Draw(img)
    cy = h * 0.55
    eye_w = w * 0.27
    eye_h = max(3.0, h * 0.30 * closed_amt)
    lw = max(2, int(round(w * 0.032)))
    for cx in (w * 0.27, w * 0.73):
        d.ellipse((cx - eye_w * 0.55, cy - eye_h * 0.8, cx + eye_w * 0.55, cy + eye_h * 0.7), fill=skin_color)
        d.arc((cx - eye_w * 0.52, cy - eye_h * 0.4, cx + eye_w * 0.52, cy + eye_h * 0.8), 10, 170, fill=ink, width=lw)
    return img

