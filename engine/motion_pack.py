"""CelStudio MotionPack 2.0 Engine (motion_pack/2.0).

Versioned multi-layer composition engine combining:
- `kinetic_type`: beat/vocal-reactive editorial typography
- `svg_path`: progressive hand-drawn path strokes
- `particles`: deterministic particle bursts tied to snare/high envelopes
- `mask`: animated alpha wipe / radial reveal mask
- `shader_glsl`: GLSL fragment-shader layer (WebGL in Chrome CDP; analytic plasma/glow in software fallback)
- `web_template`: nested overlay_template reference

Every layer can bind deterministically to continuous `audioEnvelopes` (bass/snare/high/vocal)
and `MotionAnchor` pose (`x`, `y`, `scale`, `rotationDeg`).
"""

from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from engine.mcp_envelope import StudioToolError, err_envelope, ok_envelope
from engine.studio_fabric import (
    MOTION_PACK_SCHEMA_VERSION,
    MotionAnchorStore,
    MotionPackStore,
    interpolate_motion_anchor_pose,
    validate_motion_pack,
)
from engine.web_overlay import eval_audio_envelopes, find_chrome_bin, render_web_overlay_sequence

MOTION_PACK_PRESETS: dict[str, dict[str, Any]] = {
    "editorial_kinetic_ribbon": {
        "id": "editorial_kinetic_ribbon",
        "name": "Editorial Kinetic Ribbon",
        "description": "Kinetisk typografi + selvtegnende SVG-ramme + blød mask-reveal.",
        "aspect": "9:16",
        "defaultDurationMs": 2400,
        "layers": [
            {"id": "ribbon_bg", "type": "shader_glsl", "inMs": 0, "props": {"mode": "warm_glow", "colorA": "#E6B84C", "colorB": "#1B2230", "intensity": 0.45}, "bindings": {"energy": "bass"}},
            {"id": "frame_stroke", "type": "svg_path", "inMs": 120, "props": {"color": "#F5EFE2", "strokeWidth": 6, "shape": "rect_bracket"}, "bindings": {"progress": "time"}},
            {"id": "headline", "type": "kinetic_type", "inMs": 200, "props": {"text": "MOMENTS IN MOTION", "color": "#FFFFFF", "fontSize": 56, "fontFamily": "helvetica_bold", "yNorm": 0.48}, "bindings": {"scale": "vocal", "anchor": True}},
        ],
        "tags": ["editorial", "kinetic"],
    },
    "music_shader_pulse": {
        "id": "music_shader_pulse",
        "name": "Music Shader Pulse",
        "description": "WebGL/GLSL lydreaktiv puls + partikel-burst + beat-synkron typografi.",
        "aspect": "9:16",
        "defaultDurationMs": 2400,
        "layers": [
            {"id": "pulse_shader", "type": "shader_glsl", "inMs": 0, "props": {"mode": "neon_rings", "colorA": "#00D4FF", "colorB": "#FF3366", "intensity": 0.85}, "bindings": {"energy": "bass"}},
            {"id": "sparks", "type": "particles", "inMs": 0, "props": {"count": 28, "color": "#FFE066", "seed": 42}, "bindings": {"burst": "snare"}},
            {"id": "drop_title", "type": "kinetic_type", "inMs": 0, "props": {"text": "FEEL THE BEAT", "color": "#FFFFFF", "fontSize": 64, "fontFamily": "futura_bold", "yNorm": 0.50}, "bindings": {"scale": "bass", "anchor": True}},
        ],
        "tags": ["music", "shader"],
    },
    "wedding_handdrawn_frame": {
        "id": "wedding_handdrawn_frame",
        "name": "Wedding Handdrawn Frame",
        "description": "Varm håndtegnet streg + subtil glød + monogram-tekst med radial maske.",
        "aspect": "9:16",
        "defaultDurationMs": 2800,
        "layers": [
            {"id": "soft_aura", "type": "shader_glsl", "inMs": 0, "props": {"mode": "warm_glow", "colorA": "#F2D0A4", "colorB": "#3D2C2E", "intensity": 0.35}, "bindings": {"energy": "vocal"}},
            {"id": "arch_draw", "type": "svg_path", "inMs": 0, "props": {"color": "#FFF6E6", "strokeWidth": 5, "shape": "arch"}, "bindings": {"progress": "time"}},
            {"id": "monogram", "type": "kinetic_type", "inMs": 350, "props": {"text": "FOREVER & ALWAYS", "color": "#FFF6E6", "fontSize": 48, "fontFamily": "baskerville_bold", "yNorm": 0.46}, "bindings": {"scale": "vocal", "anchor": True}},
            {"id": "soft_wipe", "type": "mask", "inMs": 0, "props": {"shape": "radial_open"}, "bindings": {}},
        ],
        "tags": ["wedding", "editorial"],
    },
}


_FONT_FAMILY_MAP: dict[str, dict[str, Any]] = {
    "baskerville_bold": {
        "css": "'Baskerville', Georgia, 'DejaVu Serif', serif",
        "weight": "700",
        "files": [
            ("/System/Library/Fonts/Supplemental/Baskerville.ttc", 1),
            ("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf", 0),
        ],
    },
    "baskerville": {
        "css": "'Baskerville', Georgia, 'DejaVu Serif', serif",
        "weight": "400",
        "files": [
            ("/System/Library/Fonts/Supplemental/Baskerville.ttc", 0),
            ("/System/Library/Fonts/Supplemental/Georgia.ttf", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", 0),
        ],
    },
    "georgia_bold": {
        "css": "Georgia, 'Baskerville', 'DejaVu Serif', serif",
        "weight": "700",
        "files": [
            ("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 0),
            ("/System/Library/Fonts/Supplemental/Baskerville.ttc", 1),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf", 0),
        ],
    },
    "didot": {
        "css": "'Didot', 'Baskerville', Georgia, serif",
        "weight": "700",
        "files": [
            ("/System/Library/Fonts/Supplemental/Didot.ttc", 2),
            ("/System/Library/Fonts/Supplemental/Didot.ttc", 0),
            ("/System/Library/Fonts/Supplemental/Baskerville.ttc", 1),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf", 0),
        ],
    },
    "futura_bold": {
        "css": "'Futura', 'Avenir Next', 'Helvetica Neue', Arial, sans-serif",
        "weight": "700",
        "files": [
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 2),
            ("/System/Library/Fonts/Avenir Next.ttc", 0),
            ("/System/Library/Fonts/Supplemental/Arial Black.ttf", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
        ],
    },
    "futura": {
        "css": "'Futura', 'Avenir Next', 'Helvetica Neue', Arial, sans-serif",
        "weight": "500",
        "files": [
            ("/System/Library/Fonts/Supplemental/Futura.ttc", 0),
            ("/System/Library/Fonts/Avenir Next.ttc", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
        ],
    },
    "helvetica_bold": {
        "css": "'Helvetica Neue', Helvetica, Arial, 'DejaVu Sans', sans-serif",
        "weight": "700",
        "files": [
            ("/System/Library/Fonts/Helvetica.ttc", 1),
            ("/System/Library/Fonts/HelveticaNeue.ttc", 1),
            ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
        ],
    },
    "menlo": {
        "css": "Menlo, 'DejaVu Sans Mono', monospace",
        "weight": "400",
        "files": [
            ("/System/Library/Fonts/Menlo.ttc", 0),
            ("/System/Library/Fonts/Supplemental/Courier New Bold.ttf", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0),
        ],
    },
}


def resolve_font_css(font_family: str | None) -> tuple[str, str]:
    """Return (css_font_family, css_font_weight) for a logical font key or custom family name."""
    raw = str(font_family or "").strip()
    key = raw.lower()
    if key in _FONT_FAMILY_MAP:
        entry = _FONT_FAMILY_MAP[key]
        return str(entry["css"]), str(entry["weight"])
    if raw:
        clean = raw.replace("'", "").replace('"', "").replace(";", "")
        return f"'{clean}', 'Helvetica Neue', Arial, sans-serif", "700"
    entry = _FONT_FAMILY_MAP["helvetica_bold"]
    return str(entry["css"]), str(entry["weight"])


def _load_font(size: int = 24, font_family: str | None = None) -> ImageFont.ImageFont:
    key = str(font_family or "").strip().lower()
    candidates: list[tuple[str, int]] = []
    if key in _FONT_FAMILY_MAP:
        candidates.extend(_FONT_FAMILY_MAP[key]["files"])
    elif key:
        if any(tok in key for tok in ("serif", "baskerville", "georgia", "didot", "times", "palatino")):
            candidates.extend(_FONT_FAMILY_MAP["baskerville_bold"]["files"])
        elif any(tok in key for tok in ("futura", "avenir", "condensed", "display")):
            candidates.extend(_FONT_FAMILY_MAP["futura_bold"]["files"])
        elif any(tok in key for tok in ("mono", "menlo", "courier")):
            candidates.extend(_FONT_FAMILY_MAP["menlo"]["files"])
    candidates.extend([
        ("/System/Library/Fonts/Helvetica.ttc", 1),
        ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 0),
        ("/System/Library/Fonts/Menlo.ttc", 0),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", 0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
    ])
    px = max(10, int(size))
    for path, face_idx in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=px, index=face_idx)
            except Exception:
                try:
                    return ImageFont.truetype(path, size=px)
                except Exception:
                    pass
    return ImageFont.load_default()


def _svg_path_points(shape: str, w: int, h: int) -> list[tuple[float, float]]:
    """Canonical normalized geometry shared 1:1 between Chrome HTML and software compositor."""
    s = str(shape or "rect_bracket").strip().lower()
    if s == "arch":
        pts: list[tuple[float, float]] = [(w * 0.18, h * 0.82), (w * 0.18, h * 0.42)]
        steps = 32
        for i in range(1, steps + 1):
            ang = math.pi + (math.pi * i / float(steps))
            pts.append((w * (0.50 + 0.32 * math.cos(ang)), h * (0.42 + 0.22 * math.sin(ang))))
        pts.append((w * 0.82, h * 0.82))
        return pts
    if s == "diagonal_slash":
        return [(w * 0.10, h * 0.80), (w * 0.90, h * 0.20)]
    if s == "chapter_bar":
        return [(w * 0.08, h * 0.72), (w * 0.92, h * 0.72)]
    if s == "underline":
        return [(w * 0.18, h * 0.60), (w * 0.82, h * 0.60)]
    return [
        (w * 0.12, h * 0.18),
        (w * 0.88, h * 0.18),
        (w * 0.88, h * 0.82),
        (w * 0.12, h * 0.82),
        (w * 0.12, h * 0.18),
    ]


def _progressive_points(pts: list[tuple[float, float]], prog: float) -> list[tuple[float, float]]:
    if len(pts) < 2:
        return pts
    total_segs = len(pts) - 1
    f_pos = max(0.05, min(1.0, prog)) * total_segs
    out = [pts[0]]
    for si in range(total_segs):
        if f_pos >= si + 1:
            out.append(pts[si + 1])
        elif f_pos > si:
            frac = f_pos - si
            a, b = pts[si], pts[si + 1]
            out.append((a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac))
            break
    return out


def _motion_transform(motion_style: str, u: float) -> tuple[float, float, float]:
    """Return (alpha_mul, dy_norm, scale_mul) shared between Chrome and software."""
    ms = str(motion_style or "default").strip().lower()
    if ms == "slow_fade_rise":
        ease = 1.0 - (1.0 - u) ** 2
        if u < 0.35:
            a = u / 0.35
        elif u > 0.75:
            a = max(0.15, (1.0 - u) / 0.25)
        else:
            a = 1.0
        dy = (1.0 - ease) * 0.06 - (max(0.0, u - 0.75) * 0.12)
        return max(0.05, min(1.0, a)), dy, 1.0
    if ms == "punch_scale_snap":
        if u < 0.25:
            p = u / 0.25
            sc = 1.38 - 0.38 * p
            a = 0.45 + 0.55 * p
        elif u > 0.80:
            p = (u - 0.80) / 0.20
            sc = 1.0 - 0.12 * p
            a = max(0.25, 1.0 - 0.75 * p)
        else:
            sc = 1.0 + 0.04 * math.sin(u * math.pi * 4.0)
            a = 1.0
        return max(0.05, min(1.0, a)), 0.0, sc
    if ms == "slide_bar_reveal":
        if u < 0.30:
            p = u / 0.30
            a = 0.3 + 0.7 * p
            dy = (1.0 - p) * -0.04
        elif u > 0.80:
            p = (u - 0.80) / 0.20
            a = max(0.25, 1.0 - 0.75 * p)
            dy = p * 0.03
        else:
            a = 1.0
            dy = 0.0
        return max(0.05, min(1.0, a)), dy, 1.0
    return max(0.0, min(1.0, u * 4.0)), 0.0, 1.0


def _hex_rgb(val: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    s = str(val or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def _safe_json_for_script(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def compile_motion_pack_html(pack_doc: dict[str, Any]) -> str:
    """Compile a motion_pack/2.0 document into a strictly offline HTML/SVG/Canvas2D template matching software geometry."""
    norm = validate_motion_pack(pack_doc)
    pack_json = _safe_json_for_script(norm)
    font_map_json = _safe_json_for_script({k: {"css": v["css"], "weight": v["weight"]} for k, v in _FONT_FAMILY_MAP.items()})
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  html, body {{ margin: 0; padding: 0; overflow: hidden; background: transparent; width: 100%; height: 100%; }}
  canvas, svg {{ position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }}
  #root {{ position: relative; width: 100%; height: 100%; }}
</style>
</head>
<body>
<div id="root">
  <canvas id="gl-canvas"></canvas>
  <svg id="vec-layer"></svg>
  <canvas id="fx-canvas"></canvas>
</div>
<script>
const PACK = {pack_json};
const FONT_MAP = {font_map_json};
const glCanvas = document.getElementById('gl-canvas');
const fxCanvas = document.getElementById('fx-canvas');
const svgLayer = document.getElementById('vec-layer');

function parseHexRgb(val) {{
  let s = String(val || '').trim().replace(/^#/, '');
  if (s.length === 3) s = s.split('').map(c => c + c).join('');
  if (s.length === 6) {{
    const r = parseInt(s.slice(0, 2), 16);
    const g = parseInt(s.slice(2, 4), 16);
    const b = parseInt(s.slice(4, 6), 16);
    if (!Number.isNaN(r) && !Number.isNaN(g) && !Number.isNaN(b)) return [r, g, b];
  }}
  return [255, 255, 255];
}}

function resolveFont(ff) {{
  const raw = String(ff || '').trim();
  const key = raw.toLowerCase();
  if (FONT_MAP[key]) return FONT_MAP[key];
  if (raw) {{
    const clean = raw.replace(/['";]/g, '');
    return {{ css: "'" + clean + "', 'Helvetica Neue', Arial, sans-serif", weight: '700' }};
  }}
  return FONT_MAP.helvetica_bold;
}}

function svgPathPoints(shape, w, h) {{
  const s = String(shape || 'rect_bracket').trim().toLowerCase();
  if (s === 'arch') {{
    const pts = [[w * 0.18, h * 0.82], [w * 0.18, h * 0.42]];
    const steps = 32;
    for (let i = 1; i <= steps; i++) {{
      const ang = Math.PI + (Math.PI * i / steps);
      pts.push([w * (0.50 + 0.32 * Math.cos(ang)), h * (0.42 + 0.22 * Math.sin(ang))]);
    }}
    pts.push([w * 0.82, h * 0.82]);
    return pts;
  }}
  if (s === 'diagonal_slash') return [[w * 0.10, h * 0.80], [w * 0.90, h * 0.20]];
  if (s === 'chapter_bar') return [[w * 0.08, h * 0.72], [w * 0.92, h * 0.72]];
  if (s === 'underline') return [[w * 0.18, h * 0.60], [w * 0.82, h * 0.60]];
  return [[w * 0.12, h * 0.18], [w * 0.88, h * 0.18], [w * 0.88, h * 0.82], [w * 0.12, h * 0.82], [w * 0.12, h * 0.18]];
}}

function progressivePoints(pts, prog) {{
  if (pts.length < 2) return pts;
  const totalSegs = pts.length - 1;
  const fPos = Math.max(0.05, Math.min(1.0, prog)) * totalSegs;
  const out = [pts[0]];
  for (let si = 0; si < totalSegs; si++) {{
    if (fPos >= si + 1) {{
      out.push(pts[si + 1]);
    }} else if (fPos > si) {{
      const frac = fPos - si;
      const a = pts[si], b = pts[si + 1];
      out.push([a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac]);
      break;
    }}
  }}
  return out;
}}

function motionTransform(ms, u) {{
  const m = String(ms || 'default').trim().toLowerCase();
  if (m === 'slow_fade_rise') {{
    const ease = 1 - Math.pow(1 - u, 2);
    const a = u < 0.35 ? u / 0.35 : (u > 0.75 ? Math.max(0.15, (1 - u) / 0.25) : 1.0);
    const dy = (1 - ease) * 0.06 - (Math.max(0, u - 0.75) * 0.12);
    return [Math.max(0.05, Math.min(1.0, a)), dy, 1.0];
  }}
  if (m === 'punch_scale_snap') {{
    let sc = 1.0, a = 1.0;
    if (u < 0.25) {{ const p = u / 0.25; sc = 1.38 - 0.38 * p; a = 0.45 + 0.55 * p; }}
    else if (u > 0.80) {{ const p = (u - 0.80) / 0.20; sc = 1.0 - 0.12 * p; a = Math.max(0.25, 1.0 - 0.75 * p); }}
    else {{ sc = 1.0 + 0.04 * Math.sin(u * Math.PI * 4.0); }}
    return [Math.max(0.05, Math.min(1.0, a)), 0.0, sc];
  }}
  if (m === 'slide_bar_reveal') {{
    if (u < 0.30) {{ const p = u / 0.30; return [Math.max(0.05, 0.3 + 0.7 * p), (1 - p) * -0.04, 1.0]; }}
    if (u > 0.80) {{ const p = (u - 0.80) / 0.20; return [Math.max(0.25, 1.0 - 0.75 * p), p * 0.03, 1.0]; }}
    return [1.0, 0.0, 1.0];
  }}
  return [Math.max(0, Math.min(1, u * 4.0)), 0.0, 1.0];
}}

function renderShader(ctx2d, w, h, layer, env, tSec) {{
  const p = layer.props || {{}};
  const energyKey = (layer.bindings && layer.bindings.energy) || 'bass';
  const e = Number((env && env[energyKey]) || 0.35);
  const inten = Math.max(0, Math.min(1, Number(p.intensity || 0.5) * (0.45 + e * 0.85) * layer.opacity));
  const c1 = parseHexRgb(p.colorA || '#FFD166');
  const c2 = parseHexRgb(p.colorB || '#1B2230');
  const mode = String(p.mode || 'warm_glow');
  const sw = Math.min(w, 180);
  const sh = Math.max(1, Math.round(sw * (h / Math.max(1, w))));
  const off = document.createElement('canvas');
  off.width = sw; off.height = sh;
  const octx = off.getContext('2d');
  const img = octx.createImageData(sw, sh);
  const d = img.data;
  const denom = Math.max(0.03, 0.14 + 0.12 * e);
  for (let y = 0; y < sh; y++) {{
    const ny = (y / Math.max(1, sh - 1)) - 0.5;
    for (let x = 0; x < sw; x++) {{
      const nx = (x / Math.max(1, sw - 1)) - 0.5;
      const dist = Math.hypot(nx, ny);
      let k = 0, a = 0;
      if (mode === 'neon_rings') {{
        k = 0.5 + 0.5 * Math.sin(dist * 18.0 - tSec * 4.5);
        a = Math.max(0, Math.min(1, (1.0 - dist * 1.9) * k * inten));
      }} else {{
        k = Math.exp(-(dist * dist) / denom);
        a = Math.max(0, Math.min(1, k * inten));
      }}
      const idx = (y * sw + x) * 4;
      d[idx] = Math.round(c1[0] * k + c2[0] * (1 - k));
      d[idx + 1] = Math.round(c1[1] * k + c2[1] * (1 - k));
      d[idx + 2] = Math.round(c1[2] * k + c2[2] * (1 - k));
      d[idx + 3] = Math.round(a * 255);
    }}
  }}
  octx.putImageData(img, 0, 0);
  ctx2d.save();
  ctx2d.imageSmoothingEnabled = true;
  ctx2d.drawImage(off, 0, 0, w, h);
  ctx2d.restore();
}}

function applyRadialMask(ctx2d, w, h, radNorm) {{
  const off = document.createElement('canvas');
  off.width = w; off.height = h;
  const octx = off.getContext('2d');
  const img = octx.createImageData(w, h);
  const d = img.data;
  for (let y = 0; y < h; y++) {{
    const dy = (y / Math.max(1, h)) - 0.5;
    for (let x = 0; x < w; x++) {{
      const dx = (x / Math.max(1, w)) - 0.5;
      const dist = Math.hypot(dx, dy);
      const m = Math.max(0, Math.min(1, (radNorm - dist) / 0.18));
      const idx = (y * w + x) * 4;
      d[idx] = 255; d[idx + 1] = 255; d[idx + 2] = 255; d[idx + 3] = Math.round(m * 255);
    }}
  }}
  octx.putImageData(img, 0, 0);
  ctx2d.save();
  ctx2d.globalCompositeOperation = 'destination-in';
  ctx2d.drawImage(off, 0, 0);
  ctx2d.restore();
}}

window.__STUDIO_RENDER_FRAME__ = function(ctx) {{
  const w = ctx.width || 1080, h = ctx.height || 1920;
  if (glCanvas.width !== w || glCanvas.height !== h) {{
    glCanvas.width = w; glCanvas.height = h;
    fxCanvas.width = w; fxCanvas.height = h;
  }}
  svgLayer.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
  const gl2d = glCanvas.getContext('2d');
  const fx = fxCanvas.getContext('2d');
  gl2d.clearRect(0, 0, w, h);
  fx.clearRect(0, 0, w, h);
  svgLayer.innerHTML = '';

  const tMs = Number(ctx.tMs || 0);
  const tSec = tMs / 1000.0;
  const durMs = Math.max(100, Number(ctx.durationMs || PACK.defaultDurationMs));
  const env = ctx.audioEnvelopes || {{ bass: 0.2, snare: 0.1, high: 0.1, vocal: 0.2 }};
  const anc = ctx.motionAnchor || null;

  for (const lay of PACK.layers) {{
    const t0 = Number(lay.inMs || 0);
    const t1 = lay.outMs == null ? durMs : Number(lay.outMs);
    if (tMs < t0 - 0.001 || tMs > t1 + 0.001) continue;
    const u = Math.max(0, Math.min(1, (tMs - t0) / Math.max(1, t1 - t0)));
    const p = lay.props || {{}};

    if (lay.type === 'shader_glsl') {{
      renderShader(fx, w, h, lay, env, tSec);
    }} else if (lay.type === 'svg_path') {{
      const sw = Math.max(2, Math.round(Number(p.strokeWidth || 6) * (w / 1080.0)));
      const prog = Math.max(0.05, Math.min(1.0, u * 1.35));
      const pts = progressivePoints(svgPathPoints(p.shape || 'rect_bracket', w, h), prog);
      if (pts.length >= 2) {{
        fx.save();
        fx.strokeStyle = p.color || '#FFFFFF';
        fx.globalAlpha = lay.opacity;
        fx.lineWidth = sw;
        fx.lineCap = 'round';
        fx.lineJoin = 'round';
        fx.beginPath();
        fx.moveTo(pts[0][0], pts[0][1]);
        for (let i = 1; i < pts.length; i++) fx.lineTo(pts[i][0], pts[i][1]);
        fx.stroke();
        fx.restore();
        const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path.setAttribute('d', 'M ' + pts.map(pt => pt[0].toFixed(1) + ' ' + pt[1].toFixed(1)).join(' L '));
        path.setAttribute('fill', 'none');
        path.setAttribute('stroke', 'transparent');
        path.setAttribute('stroke-width', String(sw));
        svgLayer.appendChild(path);
      }}
    }} else if (lay.type === 'particles') {{
      const cnt = Math.max(4, Math.min(80, Number(p.count || 24)));
      const burst = Number(env[(lay.bindings && lay.bindings.burst) || 'snare'] || 0.25);
      const rr = Math.max(2.0, (3.0 + burst * 6.0) * (w / 720.0));
      fx.save();
      fx.fillStyle = p.color || '#FFE066';
      fx.globalAlpha = Math.max(0, (1 - u * 0.55) * lay.opacity);
      for (let i = 0; i < cnt; i++) {{
        const ang = (i / cnt) * Math.PI * 2 + tSec * 0.9;
        const rad = (0.08 + u * 0.34 + burst * 0.12) * Math.min(w, h);
        const px = w * 0.5 + Math.cos(ang) * rad;
        const py = h * 0.5 + Math.sin(ang) * rad;
        fx.beginPath();
        fx.arc(px, py, rr, 0, Math.PI * 2);
        fx.fill();
      }}
      fx.restore();
    }} else if (lay.type === 'kinetic_type') {{
      const txt = String(p.text || '').trim();
      if (!txt) continue;
      const sKey = (lay.bindings && lay.bindings.scale) || 'vocal';
      const sEnv = Number(env[sKey] || 0);
      const useAnc = Boolean(anc && lay.bindings && lay.bindings.anchor);
      const [ma, dyNorm, msc] = motionTransform(p.motionStyle, u);
      const px = useAnc ? Number(anc.x) * w : w * Number(p.xNorm == null ? 0.5 : p.xNorm);
      const py = (useAnc ? Number(anc.y) * h : h * Number(p.yNorm == null ? 0.5 : p.yNorm)) + dyNorm * h;
      const sc = (useAnc ? Number(anc.scale || 1) : 1) * (1 + sEnv * 0.16) * msc;
      const fsize = Math.max(14, Math.round(Number(p.fontSize || 54) * (w / 1080.0) * sc));
      const fspec = resolveFont(p.fontFamily);
      const align = String(p.align || 'center');
      fx.save();
      fx.translate(px, py);
      if (useAnc && anc.rotationDeg) fx.rotate(Number(anc.rotationDeg) * Math.PI / 180);
      fx.font = fspec.weight + ' ' + fsize + 'px ' + fspec.css;
      fx.textAlign = align;
      fx.textBaseline = 'middle';
      if (p.bgColor) {{
        const met = fx.measureText(txt);
        const padX = Math.max(10, Math.round(fsize * 0.45));
        const padY = Math.max(6, Math.round(fsize * 0.28));
        const bx = align === 'left' ? -padX : (align === 'right' ? -met.width - padX : -met.width * 0.5 - padX);
        const rgbBg = parseHexRgb(p.bgColor);
        const bgA = Number(p.bgAlpha == null ? 0.72 : p.bgAlpha) * ma * lay.opacity;
        fx.fillStyle = 'rgba(' + rgbBg[0] + ',' + rgbBg[1] + ',' + rgbBg[2] + ',' + bgA.toFixed(3) + ')';
        fx.fillRect(bx, -fsize * 0.5 - padY, met.width + padX * 2, fsize + padY * 2);
      }}
      fx.fillStyle = p.color || '#FFFFFF';
      fx.globalAlpha = ma * lay.opacity;
      fx.fillText(txt, 0, 0);
      fx.restore();
    }} else if (lay.type === 'mask') {{
      if (String(p.shape || 'radial_open') === 'radial_open') {{
        const radNorm = Math.max(0.15, Math.min(1.25, 0.2 + u * 1.1));
        applyRadialMask(fx, w, h, radNorm);
      }}
    }}
  }}
}};
</script>
</body>
</html>
"""


def _render_software_frame(
    pack_doc: dict[str, Any],
    w: int,
    h: int,
    t_ms: float,
    dur_ms: float,
    env: dict[str, float],
    anchor_pose: dict[str, Any] | None,
) -> Image.Image:
    """Deterministic multi-layer RGBA compositor (fallback when Chrome CDP is skipped/unavailable)."""
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    t_sec = t_ms / 1000.0

    for lay in pack_doc["layers"]:
        t0 = float(lay.get("inMs", 0.0))
        t1 = float(lay["outMs"]) if lay.get("outMs") is not None else dur_ms
        if t_ms < t0 - 1e-3 or t_ms > t1 + 1e-3:
            continue
        u = max(0.0, min(1.0, (t_ms - t0) / max(1.0, t1 - t0)))
        op = float(lay.get("opacity", 1.0))
        p = lay.get("props") or {}
        bindings = lay.get("bindings") or {}
        ltype = lay["type"]

        if ltype == "shader_glsl":
            e = float(env.get(str(bindings.get("energy") or "bass"), 0.35))
            inten = max(0.0, min(1.0, float(p.get("intensity", 0.5)) * (0.45 + e * 0.85) * op))
            c1 = np.array(_hex_rgb(p.get("colorA", "#FFD166")), dtype=np.float32)
            c2 = np.array(_hex_rgb(p.get("colorB", "#1B2230")), dtype=np.float32)
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            nx = (xx / max(1.0, w - 1)) - 0.5
            ny = (yy / max(1.0, h - 1)) - 0.5
            dist = np.hypot(nx, ny)
            mode = str(p.get("mode") or "warm_glow")
            if mode == "neon_rings":
                ring = 0.5 + 0.5 * np.sin((dist * 18.0 - t_sec * 4.5))
                alpha_f = np.clip((1.0 - dist * 1.9) * ring * inten, 0.0, 1.0)
                col = c1[None, None, :] * ring[:, :, None] + c2[None, None, :] * (1.0 - ring[:, :, None])
            else:
                glow = np.exp(-(dist ** 2) / max(0.03, 0.14 + 0.12 * e))
                alpha_f = np.clip(glow * inten, 0.0, 1.0)
                col = c1[None, None, :] * glow[:, :, None] + c2[None, None, :] * (1.0 - glow[:, :, None])
            rgba = np.dstack([np.clip(col, 0, 255).astype(np.uint8), np.clip(alpha_f * 255.0, 0, 255).astype(np.uint8)])
            canvas.alpha_composite(Image.fromarray(rgba, mode="RGBA"))

        elif ltype == "svg_path":
            layer_im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            dr = ImageDraw.Draw(layer_im)
            col = (*_hex_rgb(p.get("color", "#FFFFFF")), int(round(255 * op)))
            sw = max(2, int(round(float(p.get("strokeWidth", 6)) * (w / 1080.0))))
            prog = max(0.05, min(1.0, u * 1.35))
            draw_pts = _progressive_points(_svg_path_points(str(p.get("shape") or "rect_bracket"), w, h), prog)
            if len(draw_pts) >= 2:
                dr.line(draw_pts, fill=col, width=sw, joint="curve")
            canvas.alpha_composite(layer_im)

        elif ltype == "particles":
            layer_im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            dr = ImageDraw.Draw(layer_im)
            cnt = max(4, min(80, int(p.get("count", 24))))
            burst = float(env.get(str(bindings.get("burst") or "snare"), 0.25))
            rgb = _hex_rgb(p.get("color", "#FFE066"))
            pa = int(round(255 * max(0.0, (1.0 - u * 0.55) * op)))
            for i in range(cnt):
                ang = (i / float(cnt)) * math.tau + t_sec * 0.9
                rad = (0.08 + u * 0.34 + burst * 0.12) * min(w, h)
                px = w * 0.5 + math.cos(ang) * rad
                py = h * 0.5 + math.sin(ang) * rad
                rr = max(2.0, (3.0 + burst * 6.0) * (w / 720.0))
                dr.ellipse((px - rr, py - rr, px + rr, py + rr), fill=(*rgb, pa))
            canvas.alpha_composite(layer_im)

        elif ltype == "kinetic_type":
            txt = str(p.get("text") or "").strip()
            if not txt:
                continue
            s_env = float(env.get(str(bindings.get("scale") or "vocal"), 0.0))
            use_anc = bool(anchor_pose and bindings.get("anchor"))
            ma, dy_norm, msc = _motion_transform(str(p.get("motionStyle") or "default"), u)
            px = float(anchor_pose["x"]) * w if use_anc else w * float(p.get("xNorm", 0.5))
            py = (float(anchor_pose["y"]) * h if use_anc else h * float(p.get("yNorm", 0.5))) + dy_norm * h
            sc = (float(anchor_pose.get("scale", 1.0)) if use_anc else 1.0) * (1.0 + s_env * 0.16) * msc
            fsize = max(14, int(round(float(p.get("fontSize", 54)) * (w / 1080.0) * sc)))
            font = _load_font(fsize, font_family=p.get("fontFamily"))
            rgb = _hex_rgb(p.get("color", "#FFFFFF"))
            alpha_i = int(round(255 * ma * op))
            layer_im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            dr = ImageDraw.Draw(layer_im)
            bb = dr.textbbox((0, 0), txt, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            align = str(p.get("align") or "center").strip().lower()
            tx = px if align == "left" else (px - tw if align == "right" else px - tw * 0.5)
            ty = py - th * 0.5
            if p.get("bgColor"):
                bg_rgb = _hex_rgb(str(p["bgColor"]))
                bg_a = int(round(255 * float(p.get("bgAlpha", 0.72)) * ma * op))
                pad_x = max(10, int(round(fsize * 0.45)))
                pad_y = max(6, int(round(fsize * 0.28)))
                dr.rectangle([tx - pad_x, ty - pad_y, tx + tw + pad_x, ty + th + pad_y], fill=(*bg_rgb, bg_a))
            dr.text((tx, ty), txt, fill=(*rgb, alpha_i), font=font)
            if use_anc and abs(float(anchor_pose.get("rotationDeg", 0.0))) > 0.2:
                layer_im = layer_im.rotate(-float(anchor_pose["rotationDeg"]), resample=Image.Resampling.BILINEAR)
            canvas.alpha_composite(layer_im)

        elif ltype == "mask":
            if str(p.get("shape") or "radial_open") == "radial_open":
                rad_norm = max(0.15, min(1.25, 0.2 + u * 1.1))
                yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
                dist = np.hypot((xx / max(1.0, w)) - 0.5, (yy / max(1.0, h)) - 0.5)
                m = np.clip((rad_norm - dist) / 0.18, 0.0, 1.0)
                arr = np.asarray(canvas, dtype=np.float32).copy()
                arr[:, :, 3] *= m
                canvas = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")

    return canvas


def _resolve_pack_doc(pack_or_id: dict[str, Any] | str, library_root: str | Path | None = None) -> dict[str, Any]:
    if isinstance(pack_or_id, dict):
        return validate_motion_pack(pack_or_id)
    key = str(pack_or_id or "").strip()
    if key in MOTION_PACK_PRESETS:
        return validate_motion_pack(MOTION_PACK_PRESETS[key])
    store = MotionPackStore(library_root)
    return store.load(key)


def _draw_checkerboard(wh: tuple[int, int], cell: int = 16) -> Image.Image:
    w, h = wh
    yy, xx = np.mgrid[0:h, 0:w]
    pat = (((xx // cell) + (yy // cell)) % 2).astype(np.uint8)
    arr = np.where(pat[:, :, None] == 0, np.array([34, 38, 46], dtype=np.uint8), np.array([24, 27, 34], dtype=np.uint8))
    return Image.fromarray(arr, mode="RGB")


def render_motion_pack_sequence(
    pack_or_id: dict[str, Any] | str,
    *,
    width: int = 1080,
    height: int = 1920,
    fps: int = 24,
    duration_ms: float = 2000.0,
    beat_map: dict[str, Any] | None = None,
    audio_envelopes: dict[str, Any] | None = None,
    motion_anchor: dict[str, Any] | str | None = None,
    frame_indices: list[int] | None = None,
    prefer_chrome: bool = True,
    out_dir: str | Path | None = None,
    library_root: str | Path | None = None,
) -> dict[str, Any]:
    """Render deterministic RGBA frames for a MotionPack 2.0 composition."""
    pack_doc = _resolve_pack_doc(pack_or_id, library_root=library_root)
    w, h = max(32, int(width)), max(32, int(height))
    fps_i = max(1, int(fps))
    dur_ms = max(100.0, float(duration_ms or pack_doc["defaultDurationMs"]))
    total_frames = max(1, int(round((dur_ms / 1000.0) * fps_i)))
    wanted = sorted({max(0, min(total_frames - 1, int(i))) for i in (frame_indices or list(range(total_frames)))})

    anchor_doc: dict[str, Any] | None = None
    if isinstance(motion_anchor, dict):
        anchor_doc = motion_anchor
    elif isinstance(motion_anchor, str) and motion_anchor.strip():
        astore = MotionAnchorStore(library_root)
        anchor_doc = astore.load(motion_anchor, resolve_paths=False)

    backend = "software_compositor"
    fallback_reason: str | None = None
    frames_out: dict[int, Image.Image] = {}
    out_paths: list[str] = []

    if prefer_chrome and find_chrome_bin() and anchor_doc is None:
        try:
            with tempfile.TemporaryDirectory(prefix="cel_mp2_") as td:
                html_p = Path(td) / "pack.html"
                html_p.write_text(compile_motion_pack_html(pack_doc), encoding="utf-8")
                res = render_web_overlay_sequence(
                    template_ref=str(html_p),
                    width=w,
                    height=h,
                    fps=fps_i,
                    duration_ms=dur_ms,
                    props={"packId": pack_doc["id"]},
                    cache_dir=Path(td) / "cache",
                    frame_indices=wanted,
                    require_non_empty=False,
                    beat_map=beat_map,
                    audio_envelopes=audio_envelopes,
                    render_scale=1,
                )
                for idx, fp in zip(wanted, res["framePaths"]):
                    with Image.open(fp) as im:
                        frames_out[idx] = im.convert("RGBA").copy()
                if res.get("nonEmptyFrames", 0) > 0:
                    backend = "chrome_cdp"
                else:
                    fallback_reason = "chrome_returned_empty_frames"
        except Exception as exc:
            frames_out.clear()
            fallback_reason = f"chrome_error: {type(exc).__name__}: {exc}"
    elif prefer_chrome:
        fallback_reason = "anchor_bound_software_mode" if anchor_doc is not None else "chrome_not_available"

    if backend != "chrome_cdp":
        for idx in wanted:
            t_ms = (idx / float(fps_i)) * 1000.0
            env = eval_audio_envelopes(beat_map, t_ms / 1000.0, envelopes=audio_envelopes)
            pose = interpolate_motion_anchor_pose(anchor_doc, t_ms / 1000.0) if anchor_doc else None
            frames_out[idx] = _render_software_frame(pack_doc, w, h, t_ms, dur_ms, env, pose)

    if out_dir is not None:
        od = Path(out_dir).expanduser().resolve()
        od.mkdir(parents=True, exist_ok=True)
        for idx in wanted:
            fp = od / f"frame_{idx:06d}.png"
            frames_out[idx].save(fp, optimize=True)
            out_paths.append(str(fp))

    return {
        "schemaVersion": MOTION_PACK_SCHEMA_VERSION,
        "packId": pack_doc["id"],
        "backend": backend,
        "fallbackReason": fallback_reason,
        "width": w,
        "height": h,
        "fps": fps_i,
        "durationMs": dur_ms,
        "frameIndices": wanted,
        "frameCount": len(wanted),
        "frames": frames_out,
        "framePaths": out_paths,
        "layerCount": len(pack_doc["layers"]),
        "anchorBound": anchor_doc is not None,
    }


def render_motion_pack_preview_sheet(
    pack_or_id: dict[str, Any] | str,
    *,
    width: int = 540,
    height: int = 960,
    fps: int = 24,
    duration_ms: float = 2000.0,
    beat_map: dict[str, Any] | None = None,
    audio_envelopes: dict[str, Any] | None = None,
    motion_anchor: dict[str, Any] | str | None = None,
    prefer_chrome: bool = True,
    library_root: str | Path | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    total = max(3, int(round((duration_ms / 1000.0) * fps)))
    sample_idx = [0, total // 2, total - 1]
    res = render_motion_pack_sequence(
        pack_or_id,
        width=width,
        height=height,
        fps=fps,
        duration_ms=duration_ms,
        beat_map=beat_map,
        audio_envelopes=audio_envelopes,
        motion_anchor=motion_anchor,
        frame_indices=sample_idx,
        prefer_chrome=prefer_chrome,
        library_root=library_root,
    )
    cell_w = 340
    cell_h = max(180, int(round(cell_w * (height / max(1.0, float(width))))))
    sheet = Image.new("RGB", (cell_w * 3, cell_h + 46), (18, 20, 26))
    dr = ImageDraw.Draw(sheet)
    font = _load_font(14)
    for col, idx in enumerate(sample_idx):
        bg = _draw_checkerboard((cell_w - 8, cell_h - 8)).convert("RGBA")
        fr = res["frames"][idx].resize((cell_w - 8, cell_h - 8), Image.Resampling.BILINEAR)
        bg.alpha_composite(fr)
        sheet.paste(bg.convert("RGB"), (col * cell_w + 4, 40))
        dr.text((col * cell_w + 10, 12), f"{res['packId']} · f={idx} ({res['backend']})", fill=(238, 240, 246), font=font)
    meta = {k: v for k, v in res.items() if k != "frames"}
    return meta, sheet


def mcp_motion_pack(args: dict[str, Any], root: str | Path | None = None) -> tuple[dict[str, Any], Image.Image | None]:
    action = str(args.get("action") or "presets").strip().lower()
    lib_root = args.get("libraryRoot")
    try:
        store = MotionPackStore(lib_root)
        if action == "presets":
            return ok_envelope({"schemaVersion": MOTION_PACK_SCHEMA_VERSION, "presets": list(MOTION_PACK_PRESETS.values())}), None
        if action == "list":
            items = store.list_packs(query=args.get("query"))
            return ok_envelope({"count": len(items), "packs": items}), None
        if action == "get":
            pid = str(args.get("packId") or "").strip()
            if not pid:
                raise StudioToolError("INVALID_ARGUMENTS", "packId er påkrævet.")
            return ok_envelope({"pack": _resolve_pack_doc(pid, library_root=lib_root)}), None
        if action == "delete":
            pid = str(args.get("packId") or "").strip()
            if not pid:
                raise StudioToolError("INVALID_ARGUMENTS", "packId er påkrævet.")
            return ok_envelope({"deleted": store.delete(pid), "packId": pid}), None
        if action == "create":
            doc = args.get("pack")
            if not isinstance(doc, dict):
                raise StudioToolError("INVALID_ARGUMENTS", "pack object er påkrævet for action='create'.")
            saved = store.save(doc)
            meta, sheet = render_motion_pack_preview_sheet(
                saved,
                width=int(args.get("width", 540)),
                height=int(args.get("height", 960)),
                prefer_chrome=bool(args.get("preferChrome", True)),
                library_root=lib_root,
            )
            return ok_envelope({"pack": saved, "preview": meta}), sheet
        if action in ("preview", "render"):
            target = args.get("pack") or args.get("packId")
            if not target:
                raise StudioToolError("INVALID_ARGUMENTS", "pack eller packId er påkrævet.")
            if action == "preview":
                meta, sheet = render_motion_pack_preview_sheet(
                    target,
                    width=int(args.get("width", 540)),
                    height=int(args.get("height", 960)),
                    fps=int(args.get("fps", 24)),
                    duration_ms=float(args.get("durationMs", 2000)),
                    beat_map=args.get("beatMap"),
                    audio_envelopes=args.get("audioEnvelopes"),
                    motion_anchor=args.get("motionAnchor"),
                    prefer_chrome=bool(args.get("preferChrome", True)),
                    library_root=lib_root,
                )
                return ok_envelope(meta), sheet
            eff_chrome = bool(args.get("preferChrome", True))
            res = render_motion_pack_sequence(
                target,
                width=int(args.get("width", 1080)),
                height=int(args.get("height", 1920)),
                fps=int(args.get("fps", 24)),
                duration_ms=float(args.get("durationMs", 2000)),
                beat_map=args.get("beatMap"),
                audio_envelopes=args.get("audioEnvelopes"),
                motion_anchor=args.get("motionAnchor"),
                prefer_chrome=eff_chrome,
                out_dir=args.get("outDir"),
                library_root=lib_root,
            )
            meta, sheet = render_motion_pack_preview_sheet(
                target,
                width=int(args.get("width", 540)),
                height=int(args.get("height", 960)),
                beat_map=args.get("beatMap"),
                audio_envelopes=args.get("audioEnvelopes"),
                motion_anchor=args.get("motionAnchor"),
                prefer_chrome=eff_chrome,
                library_root=lib_root,
            )
            return ok_envelope({k: v for k, v in res.items() if k != "frames"}), sheet
        raise StudioToolError("INVALID_ARGUMENTS", f"Ukendt action '{action}'.")
    except StudioToolError as exc:
        return exc.to_envelope(), None
    except FileNotFoundError as exc:
        return err_envelope("TARGET_NOT_FOUND", str(exc)), None
    except Exception as exc:
        return err_envelope("INVALID_ARGUMENTS", str(exc)), None
