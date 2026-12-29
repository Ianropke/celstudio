"""Deterministic frame-by-frame HTML/SVG/Canvas Web Overlay Renderer via local Chrome CDP.

Pure Python stdlib + Pillow/NumPy (zero Playwright / Node / external package dependencies).
Mirrored across CelStudio (engine/web_overlay.py) and CutStudio (cutstudio/web_overlay.py).

Guarantees:
- Single warm headless Chrome instance per render job (never cold-starts per frame).
- Protected by Studio Fabric's cross-process `heavy_compute_guard` (8 GB Apple Silicon safe).
- Strictly offline: `Fetch.enable` blocks all `http(s)/ws(s)` requests (`BlockedByClient`).
- Deterministic timing: pauses CSS/Web Animations and installs a deterministic virtual clock
  with queued `requestAnimationFrame` / `setTimeout` flushing before load, waits for
  `document.fonts.ready`, drives `window.__STUDIO_RENDER_FRAME__(ctx)` frame-by-frame, and flushes
  queued animation frames deterministically before capture.
- Clean 8 GB Apple Silicon teardown: Chrome runs in its own process group (`start_new_session=True`),
  and `__exit__` performs `Browser.close` + `os.killpg(SIGTERM/SIGKILL)` so zero child processes linger.
- Color accuracy: `--force-color-profile=srgb` + transparent default background (`rgba(0,0,0,0)`).
- Content-addressed disk caching with LRU eviction via `evict_lru_dir_cache`.
"""

from __future__ import annotations

import base64
import bisect
import hashlib
import io
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from PIL import Image

try:
    from engine.studio_fabric import (
        evict_lru_dir_cache,
        heavy_compute_guard,
        resolve_library_uri,
    )
except ImportError:
    from cutstudio.studio_fabric import (
        evict_lru_dir_cache,
        heavy_compute_guard,
        resolve_library_uri,
    )

RENDERER_VERSION = "cdp_web_overlay/1.1"
_HERE = Path(__file__).resolve().parent
_BUILTIN_DIR = (
    _HERE / "templates" / "overlays"
    if (_HERE / "templates" / "overlays").is_dir()
    else _HERE.parent / "templates" / "overlays"
)
_BLOCKED_SCHEMES = ("http:", "https:", "ws:", "wss:")
_SIBLING_ASSET_EXTS = {".css", ".js", ".mjs", ".svg", ".woff", ".woff2", ".ttf", ".otf", ".png", ".webp", ".jpg", ".jpeg"}


def find_chrome_bin() -> str | None:
    """Locate a local Chromium/Chrome executable via env vars, PATH, or standard macOS app paths."""
    candidates = [
        os.environ.get("STUDIO_CHROME_BIN"),
        os.environ.get("CHROME_BIN"),
        os.environ.get("CELSTUDIO_CHROME_BIN"),
        os.environ.get("CUTSTUDIO_CHROME_BIN"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def resolve_overlay_template(
    template_ref: str,
    base_dirs: list[Path] | None = None,
    library_root: str | Path | None = None,
) -> Path:
    """Resolve `builtin://`, `studio://overlay_template/<id>`, absolute, or relative HTML template ref."""
    raw = str(template_ref or "").strip()
    if not raw:
        raise ValueError("Empty overlay template reference.")

    if raw.startswith("builtin://"):
        name = raw[len("builtin://") :].strip().strip("/")
        if not name.endswith(".html"):
            name += ".html"
        cand = (_BUILTIN_DIR / name).resolve()
        if str(cand).startswith(str(_BUILTIN_DIR.resolve()) + os.sep) and cand.is_file():
            return cand
        raise FileNotFoundError(f"Built-in overlay template not found: {raw} ({cand})")

    if raw.startswith("studio://"):
        resolved = resolve_library_uri(raw, library_root=library_root)
        if resolved and resolved.is_file():
            return resolved.resolve()
        raise FileNotFoundError(f"Studio Library overlay template not found: {raw}")

    p = Path(raw).expanduser()
    if p.is_absolute():
        if p.is_file():
            return p.resolve()
        raise FileNotFoundError(f"Overlay template not found: {p}")

    search_roots = list(base_dirs or []) + [_BUILTIN_DIR]
    for root in search_roots:
        if not root:
            continue
        cand = (Path(root) / p).resolve()
        if cand.is_file():
            return cand
        if not p.suffix:
            cand_html = (Path(root) / f"{raw}.html").resolve()
            if cand_html.is_file():
                return cand_html
    raise FileNotFoundError(f"Overlay template not found: {raw}")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj if obj is not None else {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _eval_overlay_beat_context(beat_map: dict[str, Any], t_sec: float, hit_window_ms: float = 65.0) -> dict[str, Any]:
    """Self-contained deterministic beat/kick/snare/band-energy evaluator for web overlay frames."""
    t = max(0.0, float(t_sec))
    bpm = float(beat_map.get("bpm") or 120.0)
    beat_period = 60.0 / max(30.0, bpm)
    beats = [float(x) for x in (beat_map.get("beats_sec") or [])]
    kicks = [float(x) for x in (beat_map.get("kick_hits_sec") or [])]
    snares = [float(x) for x in (beat_map.get("snare_hits_sec") or [])]

    def _since(evs: list[float]) -> float | None:
        if not evs:
            return None
        p = bisect.bisect_right(evs, t + 1e-6) - 1
        return round(max(0.0, (t - evs[p]) * 1000.0), 2) if p >= 0 else None

    b_idx = bisect.bisect_right(beats, t + 1e-6) - 1 if beats else -1
    if b_idx >= 0 and beats:
        b0 = beats[b_idx]
        b1 = beats[b_idx + 1] if b_idx + 1 < len(beats) else (b0 + beat_period)
        phase = max(0.0, min(1.0, (t - b0) / max(0.05, b1 - b0)))
        since_b: float | None = round(max(0.0, (t - b0) * 1000.0), 2)
    else:
        phase = (t % beat_period) / beat_period
        since_b = None

    since_k = _since(kicks)
    since_s = _since(snares)

    energy = 0.5
    ec = beat_map.get("energy_curve") or []
    if ec:
        ec_t = [float(c.get("time_sec", 0.0)) for c in ec]
        ep = max(0, bisect.bisect_right(ec_t, t + 1e-6) - 1)
        energy = float(ec[ep].get("energy", 0.5))

    bands = {"low": round(energy, 3), "mid": round(energy, 3), "high": round(energy, 3)}
    bc = beat_map.get("band_energy_curve") or []
    if bc:
        bc_t = [float(c.get("time_sec", 0.0)) for c in bc]
        bp = max(0, bisect.bisect_right(bc_t, t + 1e-6) - 1)
        bands = {
            "low": round(float(bc[bp].get("low", energy)), 3),
            "mid": round(float(bc[bp].get("mid", energy)), 3),
            "high": round(float(bc[bp].get("high", energy)), 3),
        }

    return {
        "bpm": round(bpm, 2),
        "beatIndex": int(b_idx),
        "beatPhase": round(float(phase), 4),
        "sinceLastBeatMs": since_b,
        "sinceLastKickMs": since_k,
        "sinceLastSnareMs": since_s,
        "isBeatHit": (since_b is not None and since_b <= hit_window_ms),
        "isKickHit": (since_k is not None and since_k <= hit_window_ms),
        "isSnareHit": (since_s is not None and since_s <= hit_window_ms),
        "energy": round(float(energy), 3),
        "bands": bands,
    }


def eval_audio_envelopes(
    beat_map: dict[str, Any] | None,
    t_sec: float,
    *,
    envelopes: dict[str, Any] | None = None,
    attack_ms: float = 35.0,
    release_ms: float = 180.0,
) -> dict[str, float]:
    """Evaluate continuous [0, 1] audio envelopes (bass, snare, high, vocal) at `t_sec`."""
    t = max(0.0, float(t_sec))
    out: dict[str, float] = {"bass": 0.0, "snare": 0.0, "high": 0.0, "vocal": 0.0}

    # Explicit curve dict takes priority.
    # Supports BOTH:
    # - list-of-dicts: {"bass": [{"t": 0.0, "v": 0.5}, ...], ...}
    # - flat arrays from extract_audio_envelopes(): {"fps": 25.0, "times_sec": [...], "bass": [0.9, ...], ...}
    if isinstance(envelopes, dict):
        saw_explicit_channel = False
        times_arr = envelopes.get("times_sec")
        env_fps = float(envelopes.get("fps") or 0.0)
        for ch in ("bass", "snare", "high", "vocal"):
            curve = envelopes.get(ch)
            if not isinstance(curve, list) or not curve:
                continue
            pts: list[tuple[float, float]] = []
            if isinstance(curve[0], dict):
                pts = sorted(
                    (float(p.get("t", p.get("time_sec", 0.0))), float(p.get("v", p.get("value", 0.0))))
                    for p in curve
                    if isinstance(p, dict)
                )
            elif isinstance(curve[0], (int, float)):
                if isinstance(times_arr, list) and len(times_arr) == len(curve):
                    pts = sorted((float(ts), float(val)) for ts, val in zip(times_arr, curve))
                elif env_fps > 0.0:
                    pts = [(i / env_fps, float(val)) for i, val in enumerate(curve)]
            if pts:
                saw_explicit_channel = True
                if t <= pts[0][0]:
                    out[ch] = max(0.0, min(1.0, pts[0][1]))
                elif t >= pts[-1][0]:
                    out[ch] = max(0.0, min(1.0, pts[-1][1]))
                else:
                    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
                        if t0 <= t <= t1:
                            u = (t - t0) / max(1e-5, t1 - t0)
                            out[ch] = max(0.0, min(1.0, v0 + (v1 - v0) * u))
                            break
        if saw_explicit_channel:
            return {k: round(v, 4) for k, v in out.items()}

    if not beat_map:
        return out

    atk = max(0.005, float(attack_ms) / 1000.0)
    rel = max(0.02, float(release_ms) / 1000.0)

    def _hit_env(events: list[Any]) -> float:
        best = 0.0
        for ev in events or []:
            dt = t - float(ev)
            if -atk <= dt <= rel * 4.0:
                val = (1.0 + dt / atk) if dt < 0.0 else pow(2.718281828, -dt / rel)
                if val > best:
                    best = val
        return max(0.0, min(1.0, best))

    b_ctx = _eval_overlay_beat_context(beat_map, t)
    bands = b_ctx.get("bands") or {}
    kick_env = _hit_env(beat_map.get("kick_hits_sec") or beat_map.get("beats_sec") or [])
    snare_env = _hit_env(beat_map.get("snare_hits_sec") or [])
    bass = max(float(bands.get("low", 0.0)), kick_env * 0.95)
    snare = max(float(bands.get("mid", 0.0)) * 0.65, snare_env)
    high = max(float(bands.get("high", 0.0)), b_ctx.get("energy", 0.0) * 0.5)
    vocal = max(float(bands.get("mid", 0.0)) * 0.9, float(b_ctx.get("energy", 0.0)) * 0.6)
    return {
        "bass": round(max(0.0, min(1.0, bass)), 4),
        "snare": round(max(0.0, min(1.0, snare)), 4),
        "high": round(max(0.0, min(1.0, high)), 4),
        "vocal": round(max(0.0, min(1.0, vocal)), 4),
    }


def discover_offline_fonts(library_root: str | Path | None = None) -> list[dict[str, str]]:
    """Discover local .ttf/.otf/.woff2 fonts in ~/StudioLibrary/fonts/ for offline @font-face injection."""
    roots: list[Path] = []
    if library_root is not None:
        roots.append(Path(library_root).expanduser().resolve() / "fonts")
    roots.append(Path.home() / "StudioLibrary" / "fonts")
    seen: set[str] = set()
    fonts: list[dict[str, str]] = []
    for fdir in roots:
        if not fdir.is_dir():
            continue
        for fp in sorted(fdir.iterdir()):
            if not fp.is_file() or fp.suffix.lower() not in (".ttf", ".otf", ".woff2"):
                continue
            key = str(fp.resolve())
            if key in seen:
                continue
            seen.add(key)
            ext = fp.suffix.lower()
            fmt = "woff2" if ext == ".woff2" else ("opentype" if ext == ".otf" else "truetype")
            fonts.append({
                "family": fp.stem,
                "path": key,
                "uri": fp.resolve().as_uri(),
                "format": fmt,
            })
    return fonts


def run_subtractive_overlay_qa(
    im_rgba: Image.Image,
    *,
    role: str = "lyrics",
    safe_zone_profile: str = "universal_ig_2026",
) -> dict[str, Any]:
    """Lightweight subtractive PNG QA check: non-empty alpha, universal_ig_2026 clipping & contrast/scrim."""
    im = im_rgba.convert("RGBA")
    W, H = im.size
    arr = np.asarray(im, dtype=np.uint8)
    alpha = arr[:, :, 3]
    st = analyze_rgba_image(im)
    issues: list[dict[str, Any]] = []

    if not st["nonEmpty"]:
        issues.append({"severity": "error", "code": "empty_overlay_alpha", "message": "Overlay PNG har 0 synlige pixels (tom alpha)."})
        return {"ok": False, "stats": st, "issues": issues}

    bb = st["alphaBbox"]
    x0, y0, x1, y1 = bb[0] / float(W), bb[1] / float(H), bb[2] / float(W), bb[3] / float(H)
    if safe_zone_profile == "universal_ig_2026" and H > W:
        if x0 < 0.052 or x1 > 0.884:
            issues.append({
                "severity": "warning",
                "code": "universal_ig_2026_x_clip",
                "message": f"Overlay ({role}) bbox x=[{x0:.3f}, {x1:.3f}] ligger uden for universal_ig_2026 [0.056, 0.880].",
            })
        if y0 < 0.144 or y1 > 0.785:
            issues.append({
                "severity": "warning",
                "code": "universal_ig_2026_y_clip",
                "message": f"Overlay ({role}) bbox y=[{y0:.3f}, {y1:.3f}] ligger uden for universal_ig_2026 [0.148, 0.781].",
            })

    vis = arr[alpha > 32]
    luma = 0.299 * vis[:, 0].astype(np.float32) + 0.587 * vis[:, 1].astype(np.float32) + 0.114 * vis[:, 2].astype(np.float32)
    p10, p90 = float(np.percentile(luma, 10)), float(np.percentile(luma, 90))
    contrast_span = round(p90 - p10, 1)
    has_dark_scrim = bool((luma < 55.0).mean() >= 0.15)
    if contrast_span < 40.0 and not has_dark_scrim:
        issues.append({
            "severity": "warning",
            "code": "low_overlay_contrast",
            "message": f"Overlay ({role}) har lav intern kontrast ({contrast_span:.1f}) og ingen mørk scrim-baggrund.",
        })

    return {
        "ok": not any(i["severity"] == "error" for i in issues),
        "stats": {**st, "bboxNorm": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)], "contrastSpan": contrast_span, "hasDarkScrim": has_dark_scrim},
        "issues": issues,
    }


def compute_overlay_cache_key(
    html_path: Path,
    props: dict[str, Any] | None,
    width: int,
    height: int,
    fps: int,
    duration_ms: float,
    aspect: str = "",
    beat_map: dict[str, Any] | None = None,
    timeline_offset_ms: float = 0.0,
    render_scale: int = 1,
    audio_envelopes: dict[str, Any] | None = None,
    motion_anchor: dict[str, Any] | None = None,
) -> str:
    """Compute SHA-256 content-addressed cache key for a deterministic web overlay render."""
    h = hashlib.sha256()
    h.update(RENDERER_VERSION.encode("utf-8"))
    h.update(b"\x00")
    hp = Path(html_path).resolve()
    h.update(hp.read_bytes())
    # Hash sibling assets when stored inside an isolated template directory (`overlay_templates/<id>/`).
    if hp.parent.parent.name == "overlay_templates" and hp.parent.is_dir():
        for sib in sorted(hp.parent.rglob("*")):
            if sib.is_file() and sib.resolve() != hp and sib.suffix.lower() in _SIBLING_ASSET_EXTS:
                h.update(b"\x00")
                h.update(sib.relative_to(hp.parent).as_posix().encode("utf-8"))
                h.update(b"\x00")
                h.update(sib.read_bytes())
    meta: dict[str, Any] = {
        "props": props or {},
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "durationMs": round(float(duration_ms), 2),
        "aspect": str(aspect or ""),
    }
    if beat_map is not None:
        meta["beatOffsetMs"] = round(float(timeline_offset_ms), 2)
        meta["beatSig"] = {
            "bpm": beat_map.get("bpm"),
            "beats": beat_map.get("beats_sec"),
            "kicks": beat_map.get("kick_hits_sec"),
            "snares": beat_map.get("snare_hits_sec"),
            "bands": beat_map.get("band_energy_curve"),
        }
    if audio_envelopes is not None:
        meta["audioEnvelopes"] = audio_envelopes
    if motion_anchor is not None:
        meta["motionAnchor"] = motion_anchor
    if int(render_scale or 1) != 1:
        meta["renderScale"] = int(render_scale)
    h.update(b"\x00")
    h.update(_canonical_json(meta).encode("utf-8"))
    return h.hexdigest()


def analyze_rgba_image(im: Image.Image) -> dict[str, Any]:
    """Inspect RGBA image transparency, bounding box, and non-empty coverage."""
    rgba = im.convert("RGBA")
    alpha = np.asarray(rgba.getchannel("A"), dtype=np.uint8)
    total = int(alpha.size)
    if total == 0:
        return {"nonEmpty": False, "alphaCoverage": 0.0, "alphaBbox": None}
    mask = alpha > 4
    nz = int(np.count_nonzero(mask))
    if nz == 0:
        return {"nonEmpty": False, "alphaCoverage": 0.0, "alphaBbox": None}
    ys, xs = np.nonzero(mask)
    bbox = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
    return {
        "nonEmpty": True,
        "alphaCoverage": round(nz / float(total), 5),
        "alphaBbox": bbox,
    }


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _atomic_write_json(path: Path, obj: dict[str, Any]) -> None:
    _atomic_write_bytes(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


# ---------- Minimal RFC 6455 Loopback WebSocket Client ----------

class _MinimalWebSocket:
    """Minimal RFC 6455 client for local Chrome DevTools Protocol (127.0.0.1 only)."""

    def __init__(self, ws_url: str, timeout: float = 30.0):
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise ValueError(f"Unsupported CDP WebSocket scheme: {parsed.scheme}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()
        self._closed = False

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        header_end = -1
        while header_end == -1:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake closed unexpectedly.")
            self._buf.extend(chunk)
            header_end = self._buf.find(b"\r\n\r\n")
            if len(self._buf) > 65536 and header_end == -1:
                raise ConnectionError("CDP WebSocket handshake header too large.")

        header_bytes = bytes(self._buf[:header_end])
        del self._buf[: header_end + 4]
        status_line = header_bytes.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        if "101" not in status_line:
            raise ConnectionError(f"CDP WebSocket upgrade failed: {status_line}")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("CDP WebSocket connection closed.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytearray(payload)
        for i in range(length):
            masked[i] ^= mask[i & 3]
        self._sock.sendall(header + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        fragments: list[bytes] = []
        while True:
            b0, b1 = self._recv_exact(2)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length) if length else b""
            if mask is not None and payload:
                arr = bytearray(payload)
                for i in range(len(arr)):
                    arr[i] ^= mask[i & 3]
                payload = bytes(arr)

            if opcode == 0x8:  # close
                self._closed = True
                raise ConnectionError("CDP WebSocket closed by Chrome.")
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


# ---------- Single-Tab Warm Headless Chrome CDP Session ----------

_VIRTUAL_CLOCK_JS = r"""
(() => {
  const BASE_EPOCH_MS = 1700000000000;
  window.__STUDIO_VIRTUAL_TIME_MS__ = 0;
  let nextId = 1;
  const rafQueue = new Map();
  const timeoutQueue = new Map();

  const getVirtualNow = () => Number(window.__STUDIO_VIRTUAL_TIME_MS__ || 0);
  if (typeof performance !== "undefined") {
    try {
      Object.defineProperty(performance, "now", {
        configurable: true,
        value: getVirtualNow,
      });
    } catch (_e) {
      performance.now = getVirtualNow;
    }
  }
  Date.now = () => Math.round(BASE_EPOCH_MS + getVirtualNow());

  window.requestAnimationFrame = (cb) => {
    if (typeof cb !== "function") return 0;
    const id = nextId++;
    rafQueue.set(id, cb);
    return id;
  };
  window.cancelAnimationFrame = (id) => {
    rafQueue.delete(id);
  };
  window.setTimeout = (cb, delay, ...args) => {
    if (typeof cb !== "function") return 0;
    const id = nextId++;
    const dueAt = getVirtualNow() + Math.max(0, Number(delay || 0));
    timeoutQueue.set(id, { cb, dueAt, args });
    return id;
  };
  window.clearTimeout = (id) => {
    timeoutQueue.delete(id);
  };
  // Keep repeating wall-clock intervals inert for deterministic frame stepping.
  window.setInterval = () => 0;
  window.clearInterval = () => 0;

  window.__STUDIO_SET_VIRTUAL_TIME__ = (tMs, flushTicks = 2) => {
    const now = Math.max(0, Number(tMs || 0));
    window.__STUDIO_VIRTUAL_TIME_MS__ = now;

    // Fire due virtual timeouts (bounded at 64 callbacks to avoid runaway loops).
    let fired = 0;
    while (fired < 64) {
      let nextKey = null;
      let nextItem = null;
      for (const [k, item] of timeoutQueue.entries()) {
        if (item.dueAt <= now && (nextItem === null || item.dueAt < nextItem.dueAt)) {
          nextKey = k;
          nextItem = item;
        }
      }
      if (nextKey === null) break;
      timeoutQueue.delete(nextKey);
      nextItem.cb(...nextItem.args);
      fired++;
    }

    // Flush queued requestAnimationFrame callbacks deterministically for GSAP/Lottie/WebGL.
    const ticks = Math.max(0, Math.min(8, Number(flushTicks || 0)));
    for (let i = 0; i < ticks; i++) {
      if (rafQueue.size === 0) break;
      const batch = Array.from(rafQueue.entries());
      rafQueue.clear();
      for (const [_id, cb] of batch) {
        cb(now);
      }
    }
    return { tMs: now, timersFired: fired, pendingRaf: rafQueue.size };
  };
})();
"""


class _CDPSession:
    """Manages one warm headless Chrome process and single tab for frame-accurate RGBA capture."""

    def __init__(self, width: int, height: int, timeout: float = 30.0, render_scale: int = 1):
        self.width = int(width)
        self.height = int(height)
        self.timeout = float(timeout)
        self.render_scale = max(1, min(2, int(render_scale or 1)))
        self._tmp_dir: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._pgid: int | None = None
        self._ws: _MinimalWebSocket | None = None
        self._next_id = 1
        self.blocked_urls: list[str] = []
        self.js_exceptions: list[str] = []
        self.loaded_fonts: list[str] = []
        self._loaded = False

    def __enter__(self) -> "_CDPSession":
        chrome_bin = find_chrome_bin()
        if not chrome_bin:
            raise RuntimeError(
                "No local Chrome/Chromium executable found. Set STUDIO_CHROME_BIN or install Google Chrome."
            )
        self._tmp_dir = tempfile.mkdtemp(prefix="studio_cdp_")
        cmd = [
            chrome_bin,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={self._tmp_dir}",
            "--force-color-profile=srgb",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            *(["--no-sandbox"] if sys.platform.startswith("linux") else []),
            "--disable-gpu-sandbox",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--disable-sync",
            "--hide-scrollbars",
            "--mute-audio",
            f"--window-size={self.width},{self.height}",
            "about:blank",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        try:
            self._pgid = os.getpgid(self._proc.pid)
        except Exception:
            self._pgid = self._proc.pid
        try:
            port_file = Path(self._tmp_dir) / "DevToolsActivePort"
            deadline = time.monotonic() + min(15.0, self.timeout)
            port: int | None = None
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    raise RuntimeError(f"Headless Chrome exited prematurely (code {self._proc.returncode}).")
                if port_file.exists():
                    lines = port_file.read_text(encoding="utf-8", errors="replace").strip().splitlines()
                    if lines and lines[0].isdigit():
                        port = int(lines[0])
                        break
                time.sleep(0.05)
            if port is None:
                raise TimeoutError("Timed out waiting for headless Chrome DevToolsActivePort.")

            ws_url: str | None = None
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2.0) as resp:
                        targets = json.loads(resp.read().decode("utf-8"))
                    page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                    if page:
                        ws_url = str(page["webSocketDebuggerUrl"])
                        break
                except Exception:
                    time.sleep(0.05)
            if not ws_url:
                raise TimeoutError("Timed out discovering headless Chrome page target.")

            self._ws = _MinimalWebSocket(ws_url, timeout=self.timeout)
            self.call("Page.enable")
            self.call("Runtime.enable")
            try:
                self.call("Animation.enable")
                self.call("Animation.setPlaybackRate", {"playbackRate": 0})
            except Exception:
                pass
            self.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
            self.call(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": self.width,
                    "height": self.height,
                    "deviceScaleFactor": self.render_scale,
                    "mobile": False,
                },
            )
            self.call(
                "Emulation.setDefaultBackgroundColorOverride",
                {"color": {"r": 0, "g": 0, "b": 0, "a": 0}},
            )
            self.call("Page.addScriptToEvaluateOnNewDocument", {"source": _VIRTUAL_CLOCK_JS})
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._ws is not None:
            try:
                old_to = self.timeout
                self.timeout = 1.5
                self._ws._sock.settimeout(1.5)
                self.call("Browser.close")
            except Exception:
                pass
            finally:
                try:
                    self.timeout = old_to
                except Exception:
                    pass
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._proc is not None:
            pgid = self._pgid
            try:
                if self._proc.poll() is None:
                    if pgid is not None:
                        os.killpg(pgid, signal.SIGTERM)
                    else:
                        self._proc.terminate()
                self._proc.wait(timeout=3.0)
            except Exception:
                try:
                    if pgid is not None:
                        os.killpg(pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except Exception:
                    pass
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
                except Exception:
                    pass
            # Ensure no stray Renderer/GPU child remains in the Chrome process group.
            if pgid is not None:
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    try:
                        os.killpg(pgid, 0)
                    except ProcessLookupError:
                        break
                    except Exception:
                        break
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        break
                    except Exception:
                        break
                    time.sleep(0.05)
            self._proc = None
            self._pgid = None
        if self._tmp_dir:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None

    def _send_noreply(self, method: str, params: dict[str, Any] | None = None) -> int:
        assert self._ws is not None
        mid = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self._ws.send_text(json.dumps(msg))
        return mid

    def _handle_event(self, msg: dict[str, Any]) -> None:
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "Fetch.requestPaused":
            req_id = params.get("requestId")
            url = str((params.get("request") or {}).get("url") or "")
            if req_id:
                allowed, reason = _handle_fetch_request_paused(url, getattr(self, "_allowed_file_dirs", []))
                if not allowed:
                    self.blocked_urls.append(url)
                    self._send_noreply("Fetch.failRequest", {"requestId": req_id, "errorReason": reason})
                else:
                    self._send_noreply("Fetch.continueRequest", {"requestId": req_id})
        elif method == "Runtime.exceptionThrown":
            det = params.get("exceptionDetails") or {}
            exc = det.get("exception") or {}
            text = str(exc.get("description") or det.get("text") or "Uncaught JS exception")
            self.js_exceptions.append(text)
        elif method == "Page.loadEventFired":
            self._loaded = True

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._ws is not None
        mid = self._send_noreply(method, params)
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            raw = self._ws.recv_text()
            msg = json.loads(raw)
            if msg.get("id") == mid:
                if "error" in msg:
                    err = msg["error"]
                    raise RuntimeError(f"CDP error in {method}: {err.get('message', err)}")
                return msg.get("result") or {}
            if "method" in msg:
                self._handle_event(msg)
        raise TimeoutError(f"CDP timeout waiting for {method}.")

    def load_template(self, html_path: Path, library_root: str | Path | None = None) -> None:
        self._loaded = False
        self.js_exceptions.clear()
        tpl_resolved = Path(html_path).resolve()
        self._allowed_file_dirs = [tpl_resolved.parent, *_font_dirs_for_library(library_root)]
        self.call("Page.navigate", {"url": tpl_resolved.as_uri()})
        deadline = time.monotonic() + self.timeout
        while not self._loaded and time.monotonic() < deadline:
            assert self._ws is not None
            raw = self._ws.recv_text()
            msg = json.loads(raw)
            if "method" in msg:
                self._handle_event(msg)
        if not self._loaded:
            raise TimeoutError(f"Timed out loading overlay template: {html_path}")

        # Inject offline @font-face declarations for ~/StudioLibrary/fonts/ (zero external HTTP calls)
        local_fonts = discover_offline_fonts(library_root=library_root)
        font_css = "\n".join(
            f"@font-face {{ font-family: {json.dumps(f['family'])}; src: url({json.dumps(f['uri'])}) format({json.dumps(f['format'])}); font-display: block; }}"
            for f in local_fonts
        )
        self.loaded_fonts = [f["family"] for f in local_fonts]

        # Await local font readiness and validate frame hook existence.
        chk = self.call(
            "Runtime.evaluate",
            {
                "expression": (
                    "(async () => {"
                    f"  const css = {json.dumps(font_css)};"
                    "  if (css) { const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st); }"
                    "  if (document.fonts && document.fonts.ready) { await document.fonts.ready; }"
                    "  const fn = window.__STUDIO_RENDER_FRAME__ || window.__CEL_RENDER_FRAME__;"
                    "  return typeof fn === 'function';"
                    "})()"
                ),
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
        if chk.get("exceptionDetails"):
            det = chk["exceptionDetails"]
            raise RuntimeError(f"Overlay init JS error: {det.get('text', det)}")
        if not (chk.get("result") or {}).get("value"):
            raise RuntimeError(
                f"Overlay template '{html_path.name}' does not define window.__STUDIO_RENDER_FRAME__(ctx)."
            )
        if self.js_exceptions:
            raise RuntimeError(f"Overlay init exception(s): {'; '.join(self.js_exceptions[:3])}")

    def render_frame_png(self, ctx: dict[str, Any]) -> bytes:
        ctx_json = json.dumps(ctx, ensure_ascii=False)
        t_ms = float(ctx.get("tMs") or 0.0)
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": (
                    "(async () => {"
                    f"  if (typeof window.__STUDIO_SET_VIRTUAL_TIME__ === 'function') {{ window.__STUDIO_SET_VIRTUAL_TIME__({t_ms!r}, 0); }}"
                    "  const fn = window.__STUDIO_RENDER_FRAME__ || window.__CEL_RENDER_FRAME__;"
                    f"  const out = await Promise.resolve(fn({ctx_json}));"
                    f"  if (typeof window.__STUDIO_SET_VIRTUAL_TIME__ === 'function') {{ window.__STUDIO_SET_VIRTUAL_TIME__({t_ms!r}, 2); }}"
                    "  return out;"
                    "})()"
                ),
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
        if res.get("exceptionDetails"):
            det = res["exceptionDetails"]
            exc = det.get("exception") or {}
            raise RuntimeError(f"Overlay JS render error: {exc.get('description') or det.get('text') or det}")
        if self.js_exceptions:
            raise RuntimeError(f"Overlay JS exception: {'; '.join(self.js_exceptions[:3])}")
        shot = self.call("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        data_b64 = shot.get("data")
        if not data_b64:
            raise RuntimeError("CDP Page.captureScreenshot returned empty image data.")
        return base64.b64decode(data_b64)


# ---------- Public Deterministic Overlay API ----------

def _is_allowed_file_url(url: str, allowed_dirs: list[Path]) -> bool:
    """Return True only when a `file://` URL resolves inside one of `allowed_dirs`."""
    parsed = urllib.parse.urlparse(str(url or ""))
    if parsed.scheme.lower() != "file":
        return False
    raw_path = urllib.parse.unquote(parsed.path or "")
    if not raw_path:
        return False
    try:
        resolved = Path(raw_path).resolve()
    except OSError:
        return False
    for ad in allowed_dirs:
        try:
            if resolved.is_relative_to(Path(ad).resolve()):
                return True
        except (OSError, ValueError):
            continue
    return False


def _handle_fetch_request_paused(
    url: str,
    allowed_file_dirs: list[Path],
) -> tuple[bool, str]:
    """Decide whether CDP Fetch.requestPaused allows `url`. Returns (allow, reason)."""
    low = str(url or "").lower()
    if low.startswith(_BLOCKED_SCHEMES):
        return False, "BlockedByClient"
    if low.startswith("file:"):
        if not allowed_file_dirs or not _is_allowed_file_url(url, allowed_file_dirs):
            return False, "AccessDenied"
    return True, ""


def _font_dirs_for_library(library_root: str | Path | None = None) -> list[Path]:
    dirs: list[Path] = []
    if library_root is not None:
        d = Path(library_root).expanduser().resolve() / "fonts"
        if d.is_dir():
            dirs.append(d)
    default_d = Path.home() / "StudioLibrary" / "fonts"
    if default_d.is_dir():
        dirs.append(default_d.resolve())
    return dirs


def _infer_aspect(width: int, height: int, aspect: str = "") -> str:
    if aspect:
        return str(aspect)
    if height > width and abs(width / max(1, height) - 0.8) < 0.05:
        return "4:5"
    if height > width:
        return "9:16"
    if width == height:
        return "1:1"
    return "16:9"


def render_web_overlay_sequence(
    template_ref: str,
    width: int,
    height: int,
    fps: int,
    duration_ms: float,
    props: dict[str, Any] | None = None,
    cache_dir: str | Path | None = None,
    base_dirs: list[Path] | None = None,
    library_root: str | Path | None = None,
    frame_indices: Iterable[int] | None = None,
    aspect: str = "",
    require_non_empty: bool = True,
    max_cache_bytes: int = 512 * 1024 * 1024,
    beat_map: dict[str, Any] | None = None,
    timeline_offset_ms: float = 0.0,
    render_scale: int = 2,
    audio_envelopes: dict[str, Any] | None = None,
    motion_anchor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render deterministic RGBA PNG frames for a web overlay with content-addressed caching."""
    html_path = resolve_overlay_template(template_ref, base_dirs=base_dirs, library_root=library_root)
    W, H = max(2, int(width)), max(2, int(height))
    r_scale = max(1, min(2, int(render_scale or 2)))
    fps_i = max(1, int(round(float(fps or 30))))
    dur_ms = max(1.0, float(duration_ms or 1000.0))
    eff_aspect = _infer_aspect(W, H, aspect)
    total_frames = max(1, int(round((dur_ms / 1000.0) * fps_i)))

    if frame_indices is None:
        wanted = list(range(total_frames))
    else:
        wanted = sorted({max(0, min(total_frames - 1, int(i))) for i in frame_indices})
    if not wanted:
        wanted = [0]

    cache_key = compute_overlay_cache_key(
        html_path,
        props,
        W,
        H,
        fps_i,
        dur_ms,
        aspect=eff_aspect,
        beat_map=beat_map,
        timeline_offset_ms=timeline_offset_ms,
        render_scale=r_scale,
        audio_envelopes=audio_envelopes,
        motion_anchor=motion_anchor,
    )
    root_cache = Path(cache_dir).expanduser().resolve() if cache_dir else Path(tempfile.gettempdir()) / "studio_overlay_cache"
    entry_dir = root_cache / cache_key[:24]
    manifest_path = entry_dir / "manifest.json"

    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if loaded.get("cacheKey") == cache_key:
                manifest = loaded
        except Exception:
            manifest = {}

    frame_stats: dict[str, dict[str, Any]] = dict(manifest.get("frameStats") or {})
    missing = [i for i in wanted if not (entry_dir / f"frame_{i:06d}.png").is_file()]
    cache_hit = len(missing) == 0

    blocked_urls: list[str] = list(manifest.get("blockedNetworkUrls") or [])
    loaded_fonts: list[str] = list(manifest.get("loadedFonts") or [])
    if not cache_hit:
        entry_dir.mkdir(parents=True, exist_ok=True)
        with heavy_compute_guard(operation="web_overlay_render", library_root=library_root):
            with _CDPSession(W, H, render_scale=r_scale) as sess:
                sess.load_template(html_path, library_root=library_root)
                loaded_fonts = list(sess.loaded_fonts)
                for idx in missing:
                    t_ms = (idx / float(fps_i)) * 1000.0
                    progress = (idx / float(total_frames - 1)) if total_frames > 1 else 1.0
                    ctx: dict[str, Any] = {
                        "frame": idx,
                        "totalFrames": total_frames,
                        "fps": fps_i,
                        "tMs": round(t_ms, 3),
                        "durationMs": round(dur_ms, 3),
                        "progress": round(progress, 6),
                        "width": W,
                        "height": H,
                        "aspect": eff_aspect,
                        "props": dict(props or {}),
                    }
                    if beat_map is not None:
                        ctx["beat"] = _eval_overlay_beat_context(beat_map, (float(timeline_offset_ms) + t_ms) / 1000.0)
                    if beat_map is not None or audio_envelopes is not None:
                        ctx["audioEnvelopes"] = eval_audio_envelopes(
                            beat_map,
                            (float(timeline_offset_ms) + t_ms) / 1000.0,
                            envelopes=audio_envelopes,
                        )
                    if motion_anchor is not None:
                        ctx["motionAnchor"] = dict(motion_anchor)
                    png_bytes = sess.render_frame_png(ctx)
                    with Image.open(io.BytesIO(png_bytes)) as raw_im:
                        im = raw_im.convert("RGBA")
                        if im.size != (W, H):
                            im = im.resize((W, H), Image.Resampling.LANCZOS)
                            buf = io.BytesIO()
                            im.save(buf, format="PNG")
                            png_bytes = buf.getvalue()
                        st = analyze_rgba_image(im)
                    _atomic_write_bytes(entry_dir / f"frame_{idx:06d}.png", png_bytes)
                    frame_stats[str(idx)] = st
                blocked_urls = sorted(set(blocked_urls + sess.blocked_urls))

        manifest = {
            "rendererVersion": RENDERER_VERSION,
            "cacheKey": cache_key,
            "templateRef": str(template_ref),
            "templatePath": str(html_path),
            "width": W,
            "height": H,
            "fps": fps_i,
            "durationMs": round(dur_ms, 2),
            "aspect": eff_aspect,
            "totalFrames": total_frames,
            "blockedNetworkUrls": blocked_urls,
            "loadedFonts": loaded_fonts,
            "renderScale": r_scale,
            "frameStats": frame_stats,
        }
        _atomic_write_json(manifest_path, manifest)
        if max_cache_bytes > 0:
            evict_lru_dir_cache(root_cache, max_cache_bytes)
    else:
        try:
            os.utime(manifest_path, None)
            os.utime(entry_dir, None)
        except Exception:
            pass

    frame_paths = [str(entry_dir / f"frame_{i:06d}.png") for i in wanted]
    non_empty_count = 0
    union_bbox: list[int] | None = None
    max_cov = 0.0
    for i in wanted:
        st = frame_stats.get(str(i))
        if st is None:
            with Image.open(entry_dir / f"frame_{i:06d}.png") as im:
                st = analyze_rgba_image(im)
                frame_stats[str(i)] = st
        if st.get("nonEmpty"):
            non_empty_count += 1
            cov = float(st.get("alphaCoverage") or 0.0)
            if cov > max_cov:
                max_cov = cov
            bb = st.get("alphaBbox")
            if bb and len(bb) == 4:
                if union_bbox is None:
                    union_bbox = [int(v) for v in bb]
                else:
                    union_bbox = [
                        min(union_bbox[0], int(bb[0])),
                        min(union_bbox[1], int(bb[1])),
                        max(union_bbox[2], int(bb[2])),
                        max(union_bbox[3], int(bb[3])),
                    ]

    if require_non_empty and non_empty_count == 0:
        raise RuntimeError(
            f"Web overlay '{template_ref}' rendered empty transparent frame(s) ({len(wanted)} checked)."
        )

    return {
        "cacheKey": cache_key,
        "cacheDir": str(entry_dir),
        "cacheHit": cache_hit,
        "framePaths": frame_paths,
        "frameCount": len(frame_paths),
        "totalFrames": total_frames,
        "width": W,
        "height": H,
        "fps": fps_i,
        "durationMs": round(dur_ms, 2),
        "aspect": eff_aspect,
        "nonEmptyFrames": non_empty_count,
        "alphaBbox": union_bbox,
        "alphaCoverage": round(max_cov, 5),
        "blockedNetworkUrls": blocked_urls,
        "loadedFonts": loaded_fonts,
        "renderScale": r_scale,
    }


def render_web_overlay_frame(
    template_ref: str,
    width: int,
    height: int,
    fps: int,
    t_ms: float,
    duration_ms: float,
    props: dict[str, Any] | None = None,
    cache_dir: str | Path | None = None,
    base_dirs: list[Path] | None = None,
    library_root: str | Path | None = None,
    aspect: str = "",
    require_non_empty: bool = False,
    beat_map: dict[str, Any] | None = None,
    timeline_offset_ms: float = 0.0,
    render_scale: int = 2,
) -> tuple[Image.Image, dict[str, Any]]:
    """Render (or fetch from cache) a single deterministic RGBA frame for time `t_ms`."""
    fps_i = max(1, int(round(float(fps or 30))))
    dur_ms = max(1.0, float(duration_ms or 1000.0))
    total_frames = max(1, int(round((dur_ms / 1000.0) * fps_i)))
    idx = max(0, min(total_frames - 1, int(round(max(0.0, float(t_ms)) / 1000.0 * fps_i))))
    res = render_web_overlay_sequence(
        template_ref=template_ref,
        width=width,
        height=height,
        fps=fps_i,
        duration_ms=dur_ms,
        props=props,
        cache_dir=cache_dir,
        base_dirs=base_dirs,
        library_root=library_root,
        frame_indices=[idx],
        aspect=aspect,
        require_non_empty=require_non_empty,
        beat_map=beat_map,
        timeline_offset_ms=timeline_offset_ms,
        render_scale=render_scale,
    )
    with Image.open(res["framePaths"][0]) as im:
        return im.convert("RGBA").copy(), res


def probe_web_overlay_qa(
    template_ref: str,
    width: int,
    height: int,
    fps: int,
    duration_ms: float,
    props: dict[str, Any] | None = None,
    cache_dir: str | Path | None = None,
    aspect: str = "",
    role: str = "overlay",
    safe_box: list[int] | tuple[int, ...] | None = None,
    require_non_empty: bool = True,
    base_dirs: list[Path] | None = None,
    library_root: str | Path | None = None,
    layer_id: str | None = None,
) -> list[dict[str, Any]]:
    """Probe midpoint frame of a web overlay for missing template, JS failure, empty alpha, and Safe Zones."""
    issues: list[dict[str, Any]] = []
    W, H = max(2, int(width)), max(2, int(height))
    eff_aspect = _infer_aspect(W, H, aspect)
    fps_i = max(1, int(round(float(fps or 30))))
    dur_ms = max(1.0, float(duration_ms or 1000.0))
    total_frames = max(1, int(round((dur_ms / 1000.0) * fps_i)))
    mid_idx = total_frames // 2

    try:
        resolve_overlay_template(template_ref, base_dirs=base_dirs, library_root=library_root)
    except Exception as exc:
        return [{
            "severity": "error",
            "layerId": layer_id,
            "code": "missing_overlay_template",
            "message": f"Web overlay template not found: {template_ref} ({exc})",
        }]

    try:
        res = render_web_overlay_sequence(
            template_ref=template_ref,
            width=W,
            height=H,
            fps=fps_i,
            duration_ms=dur_ms,
            props=props,
            cache_dir=cache_dir,
            base_dirs=base_dirs,
            library_root=library_root,
            frame_indices=[mid_idx],
            aspect=eff_aspect,
            require_non_empty=False,
            render_scale=1,
        )
    except Exception as exc:
        return [{
            "severity": "error",
            "layerId": layer_id,
            "code": "web_overlay_render_failed",
            "message": f"Web overlay '{template_ref}' failed to render: {exc}",
        }]

    if res.get("blockedNetworkUrls"):
        issues.append({
            "severity": "warning",
            "layerId": layer_id,
            "code": "web_overlay_blocked_network",
            "message": f"Web overlay '{template_ref}' attempted {len(res['blockedNetworkUrls'])} external request(s) blocked offline.",
        })

    bbox = res.get("alphaBbox")
    if not res.get("nonEmptyFrames") or not bbox:
        if require_non_empty:
            issues.append({
                "severity": "error",
                "layerId": layer_id,
                "code": "web_overlay_empty_frame",
                "message": f"Web overlay '{template_ref}' rendered an empty transparent frame at midpoint (frame {mid_idx}).",
            })
        return issues

    bx0, by0, bx1, by1 = (int(v) for v in bbox)
    if safe_box and len(safe_box) == 4:
        sx0, sy0, sx1, sy1 = (int(v) for v in safe_box)
        if bx0 < sx0 or bx1 > sx1 or by0 < sy0 or by1 > sy1:
            issues.append({
                "severity": "warning",
                "layerId": layer_id,
                "code": "web_overlay_safe_zone",
                "message": f"Web overlay bbox ({bx0},{by0},{bx1},{by1}) exceeds safeBox ({sx0},{sy0},{sx1},{sy1}).",
            })
    elif eff_aspect == "4:5":
        sx0 = int(round(W * 72 / 1080))
        sx1 = int(round(W * 1008 / 1080))
        if str(role or "overlay").lower() == "caption":
            sy0 = int(round(H * 140 / 1350))
            sy1 = int(round(H * 340 / 1350))
        else:
            sy0 = int(round(H * 135 / 1350))
            sy1 = int(round(H * 1215 / 1350))
        if bx0 < sx0 or bx1 > sx1 or by0 < sy0 or by1 > sy1:
            issues.append({
                "severity": "warning",
                "layerId": layer_id,
                "code": "linkedin_4x5_safe_zone",
                "message": f"Web overlay bbox ({bx0},{by0},{bx1},{by1}) exceeds LinkedIn 4:5 safe zone ({sx0}..{sx1}, {sy0}..{sy1}).",
            })
    elif eff_aspect == "9:16":
        sy0 = int(round(H * 150 / 1920))
        sy1 = int(round(H * (1920 - 320) / 1920))
        if by0 < sy0 or by1 > sy1:
            issues.append({
                "severity": "warning",
                "layerId": layer_id,
                "code": "safe_zone_9x16",
                "message": f"Web overlay vertical bbox ({by0}..{by1}) sits outside 9:16 safe zone ({sy0}..{sy1}).",
            })

    return issues
