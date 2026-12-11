"""Modular exporters for Web (interactive scroll/hover/event HTML+JS), Video (PNG ZIP, ProRes 4444), and Games (Sprite Sheet + JSON)."""

import base64
import csv
import io
import json
import math
import os
import shutil
import subprocess
import tempfile
import zipfile
from PIL import Image


def render_composited_frame(frame_path: str, frame_meta: dict, canvas_w: int, canvas_h: int, ground_y: int) -> Image.Image:
    """Apply non-destructive per-frame user edits (offsetX, offsetY, scale, rotation) onto a clean RGBA cel."""
    im = Image.open(frame_path).convert("RGBA")
    if im.size != (canvas_w, canvas_h):
        base = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        base.alpha_composite(im, ((canvas_w - im.width) // 2, (canvas_h - im.height) // 2))
        im = base

    ox = float(frame_meta.get("offsetX", 0))
    oy = float(frame_meta.get("offsetY", 0))
    sc = float(frame_meta.get("scale", 1.0))
    rot = float(frame_meta.get("rotation", 0.0))

    if abs(ox) < 0.01 and abs(oy) < 0.01 and abs(sc - 1.0) < 0.001 and abs(rot) < 0.01:
        return im

    work = im
    if abs(sc - 1.0) >= 0.001:
        nw = max(1, int(round(canvas_w * sc)))
        nh = max(1, int(round(canvas_h * sc)))
        work = work.resize((nw, nh), Image.Resampling.LANCZOS)
    if abs(rot) >= 0.01:
        work = work.rotate(-rot, resample=Image.Resampling.BICUBIC, expand=True)

    # Anchor around bottom-center (ground_y) so scale/rotation feel grounded on feet
    out = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    px = int(round((canvas_w - work.width) / 2 + ox))
    py = int(round(ground_y - (ground_y * sc) + (canvas_h * sc - work.height) / 2 + oy))
    if abs(rot) < 0.01:
        py = int(round(ground_y - work.height * (ground_y / canvas_h) + oy))
    out.alpha_composite(work, (px, py))
    return out


def resolve_playback_frames(
    action_dir: str,
    action: dict,
    root_dir: str | None = None,
    use_rife: bool = True,
) -> tuple[list[dict], int]:
    """Return the resolved playback/export frame list (originals or hash-validated RIFE 2x/4x).

    Each returned item contains:
      - `absPath`: absolute path to PNG on disk
      - `relUrlSubdir`: 'frames' or 'frames_rife'
      - `filename`: PNG basename
      - `id`, `label`, `note`, `durationMs`, `glowAnchor`, `isHold`, `isInterpolated`
      - `offsetX`, `offsetY`, `scale`, `rotation` (0/1 for pre-baked RIFE frames)
    Also returns `active_factor` (1, 2, or 4).
    """
    enabled = [f for f in action.get("frames", []) if f.get("enabled", True)]
    if not enabled:
        enabled = action.get("frames", [])

    want_factor = int(action.get("rifeExportFactor", 1) or 1)
    if use_rife and want_factor > 1 and len(enabled) >= 2:
        from engine.interpolator import build_interpolated_sequence, compute_cache_hash, find_rife_installation

        cache_dir = os.path.join(action_dir, "frames_rife")
        manifest_path = os.path.join(cache_dir, "manifest.json")
        crisp = float(action.get("rifeInkCrispness", 0.35))
        model_pref = action.get("rifeModel")

        manifest = None
        if os.path.exists(manifest_path):
            try:
                cand = json.load(open(manifest_path, encoding="utf-8"))
                cand_model = cand.get("model") or model_pref or "test-runner"
                expected_hash = compute_cache_hash(action_dir, action, want_factor, cand_model, crisp)
                if cand.get("hash") == expected_hash and cand.get("factor") == want_factor:
                    all_ok = all(
                        os.path.exists(os.path.join(cache_dir, item["rifeFile"]))
                        for item in cand.get("frames", [])
                        if item.get("isInterpolated")
                    )
                    if all_ok:
                        manifest = cand
            except Exception:
                manifest = None

        # Auto-rebuild stale cache if rife-ncnn-vulkan is available locally!
        if manifest is None and root_dir:
            info = find_rife_installation(root_dir)
            if info.get("available"):
                try:
                    manifest = build_interpolated_sequence(
                        root_dir=root_dir,
                        action_dir=action_dir,
                        action=action,
                        factor=want_factor,
                        model_name=model_pref,
                        ink_crispness=crisp,
                    )
                except Exception:
                    manifest = None

        if manifest and manifest.get("frames"):
            resolved = []
            for idx, item in enumerate(manifest["frames"]):
                if item.get("isInterpolated"):
                    fn = item["rifeFile"]
                    abs_p = os.path.join(cache_dir, fn)
                    sub = "frames_rife"
                else:
                    fn = item["file"]
                    abs_p = os.path.join(action_dir, "frames", fn)
                    sub = "frames"
                if not os.path.exists(abs_p):
                    continue
                resolved.append({
                    "id": f"{item.get('sourceId', 'f')}_{idx:03d}" if item.get("isInterpolated") else item.get("sourceId", f"f_{idx}"),
                    "label": item.get("label", f"Frame {idx+1}"),
                    "note": "RIFE mellemframe" if item.get("isInterpolated") else "",
                    "filename": fn,
                    "relUrlSubdir": sub,
                    "absPath": abs_p,
                    "durationMs": int(item.get("durationMs", 42)),
                    "glowAnchor": item.get("glowAnchor"),
                    "isHold": bool(item.get("isHold", False)),
                    "isInterpolated": bool(item.get("isInterpolated", False)),
                    "offsetX": float(item.get("offsetX", 0)),
                    "offsetY": float(item.get("offsetY", 0)),
                    "scale": float(item.get("scale", 1.0)),
                    "rotation": float(item.get("rotation", 0.0)),
                })
            if resolved:
                return resolved, want_factor

    # Default: original enabled hand-drawn frames
    resolved = []
    for i, f in enumerate(enabled):
        abs_p = os.path.join(action_dir, "frames", f["file"])
        if not os.path.exists(abs_p):
            continue
        resolved.append({
            "id": f["id"],
            "label": f.get("label", f"Frame {i+1}"),
            "note": f.get("note", ""),
            "filename": f["file"],
            "relUrlSubdir": "frames",
            "absPath": abs_p,
            "durationMs": int(f.get("durationMs", 100)),
            "glowAnchor": f.get("glowAnchor"),
            "isHold": bool(f.get("isHold", False)),
            "isInterpolated": False,
            "offsetX": float(f.get("offsetX", 0)),
            "offsetY": float(f.get("offsetY", 0)),
            "scale": float(f.get("scale", 1.0)),
            "rotation": float(f.get("rotation", 0.0)),
        })
    return resolved, 1


def build_sprite_atlas(
    action_dir: str,
    action: dict,
    root_dir: str | None = None,
    use_rife: bool = True,
) -> tuple[Image.Image, dict]:
    """Build a crisp RGBA sprite sheet + JSON metadata respecting enabled frames, user tweaks, and active RIFE 2x/4x."""
    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))
    active_frames, active_factor = resolve_playback_frames(action_dir, action, root_dir=root_dir, use_rife=use_rife)

    n = max(1, len(active_frames))
    cols = min(8, max(1, math.ceil(math.sqrt(n * 1.4))))
    rows = math.ceil(n / cols)
    atlas = Image.new("RGBA", (cols * cw, rows * ch), (0, 0, 0, 0))
    frames_meta = []

    for i, f in enumerate(active_frames):
        cel = render_composited_frame(f["absPath"], f, cw, ch, gy)
        c = i % cols
        r = i // cols
        atlas.alpha_composite(cel, (c * cw, r * ch))
        frames_meta.append({
            "id": f["id"],
            "label": f["label"],
            "x": c * cw,
            "y": r * ch,
            "w": cw,
            "h": ch,
            "durationMs": f["durationMs"],
            "glowAnchor": f["glowAnchor"],
            "isHold": f["isHold"],
            "isInterpolated": f["isInterpolated"],
        })

    meta = {
        "name": action.get("name", "animation"),
        "frameW": cw,
        "frameH": ch,
        "groundY": gy,
        "cols": cols,
        "rows": rows,
        "rifeFactor": active_factor,
        "defaultSpeed": float(action.get("defaultSpeed", 1.35)),
        "frames": frames_meta,
    }
    return atlas, meta


def export_png_sequence_zip(action_dir: str, action: dict, root_dir: str | None = None, use_rife: bool = True) -> bytes:
    """Create a lossless RGBA PNG sequence ZIP + X-sheet JSON & CSV (honoring active RIFE 2x/4x)."""
    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))
    active_frames, active_factor = resolve_playback_frames(action_dir, action, root_dir=root_dir, use_rife=use_rife)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        writer.writerow(["index", "filename", "label", "duration_ms", "interpolated", "notes"])
        xsheet = []
        for i, f in enumerate(active_frames, 1):
            cel = render_composited_frame(f["absPath"], f, cw, ch, gy)
            img_bytes = io.BytesIO()
            cel.save(img_bytes, format="PNG", optimize=True)
            out_name = f"frame_{i:03d}_{f['id']}.png"
            zf.writestr(f"frames/{out_name}", img_bytes.getvalue())
            writer.writerow([i, out_name, f["label"], f["durationMs"], f["isInterpolated"], f["note"]])
            xsheet.append({
                "index": i, "file": out_name, "label": f["label"],
                "durationMs": f["durationMs"], "isInterpolated": f["isInterpolated"],
            })
        zf.writestr("xsheet.csv", csv_buf.getvalue())
        zf.writestr("xsheet.json", json.dumps({
            "action": action.get("name"), "rifeFactor": active_factor, "frames": xsheet
        }, indent=2, ensure_ascii=False))
    return buf.getvalue()


def export_web_component_html(action_dir: str, action: dict, character: dict, root_dir: str | None = None, use_rife: bool = True) -> bytes:
    """Export a zero-dependency, drop-in interactive HTML/JS web sprite with Scroll, Hover, Click & Event API (honoring active RIFE 2x/4x)."""
    atlas, meta = build_sprite_atlas(action_dir, action, root_dir=root_dir, use_rife=use_rife)
    webp_buf = io.BytesIO()
    atlas.save(webp_buf, format="WEBP", quality=92, method=6)
    data_uri = "data:image/webp;base64," + base64.b64encode(webp_buf.getvalue()).decode("ascii")
    meta_json = json.dumps(meta, ensure_ascii=False)
    char_name = character.get("name", "Karakter")
    act_name = action.get("name", "Handling")

    html = f"""<!DOCTYPE html>
<html lang="da">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{char_name} — {act_name} (CelStudio Web-komponent)</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #141311;
      color: #f3efe8;
      min-height: 220vh;
    }}
    .bar {{
      position: sticky; top: 0; z-index: 10;
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
      padding: 12px 20px; background: rgba(20,19,17,0.92); backdrop-filter: blur(8px);
      border-bottom: 1px solid #2e2b26;
    }}
    .modes {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    button {{
      padding: 7px 13px; border-radius: 7px; border: 1px solid #3a3630;
      background: #211f1b; color: #f3efe8; cursor: pointer; font-size: 13px;
    }}
    button.active {{ background: #e59a38; color: #161411; border-color: #e59a38; font-weight: 600; }}
    .stage-wrap {{
      position: sticky; top: 68px;
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      height: calc(100vh - 68px); padding: 24px;
    }}
    canvas {{ max-height: 76vh; width: auto; height: auto; cursor: pointer; }}
    .hint {{ margin-top: 12px; color: #a79f93; font-size: 13px; }}
  </style>
</head>
<body>
  <div class="bar">
    <div><strong>{char_name}</strong> · {act_name} <span style="color:#a79f93;font-size:12px;">(Fritlagt transparent Web-komponent)</span></div>
    <div class="modes">
      <button data-mode="loop" class="active">Auto-Loop</button>
      <button data-mode="hover">Afspil ved Hover</button>
      <button data-mode="click">Trigger ved Klik</button>
      <button data-mode="scroll">Styret af Scroll</button>
    </div>
  </div>
  <div class="stage-wrap">
    <canvas id="cel-sprite" width="{meta['frameW']}" height="{meta['frameH']}"></canvas>
    <div id="hint" class="hint">Skift styring ovenfor — nul baggrundskasse, kan lægges på enhver side.</div>
  </div>
  <script>
    // Genanvendelig CelSprite runtime — kan kopieres ind på enhver hjemmeside
    const CEL_ATLAS_URI = "{data_uri}";
    const CEL_META = {meta_json};

    class CelSprite {{
      constructor(canvas, meta, uri) {{
        this.canvas = canvas;
        this.ctx = canvas.getContext('2d');
        this.meta = meta;
        this.img = new Image();
        this.ready = false;
        this.mode = 'loop';
        this.playing = true;
        this.speed = meta.defaultSpeed || 1.35;
        this.frameIdx = 0;
        this.elapsed = 0;
        this.time = 0;
        this.lastTs = 0;
        this.img.onload = () => {{ this.ready = true; this.render(); }};
        this.img.src = uri;
        this._bindEvents();
        requestAnimationFrame(ts => this._tick(ts));
      }}
      setMode(mode) {{
        this.mode = mode;
        this.elapsed = 0;
        if (mode === 'loop') {{ this.playing = true; }}
        else if (mode === 'hover') {{ this.playing = false; this.frameIdx = 0; }}
        else if (mode === 'click') {{ this.playing = false; this.frameIdx = 0; }}
        else if (mode === 'scroll') {{ this.playing = false; this._syncScroll(); }}
        this.render();
      }}
      playOnce() {{ this.frameIdx = 0; this.elapsed = 0; this.playing = true; }}
      seek(progress01) {{
        const p = Math.max(0, Math.min(0.9999, progress01));
        this.frameIdx = Math.floor(p * this.meta.frames.length);
        this.render();
      }}
      _syncScroll() {{
        const maxScroll = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
        this.seek(window.scrollY / maxScroll);
      }}
      _bindEvents() {{
        this.canvas.addEventListener('mouseenter', () => {{ if (this.mode === 'hover') this.playing = true; }});
        this.canvas.addEventListener('mouseleave', () => {{ if (this.mode === 'hover') {{ this.playing = false; this.frameIdx = 0; this.render(); }} }});
        this.canvas.addEventListener('click', () => {{ if (this.mode === 'click') this.playOnce(); }});
        window.addEventListener('scroll', () => {{ if (this.mode === 'scroll') this._syncScroll(); }}, {{ passive: true }});
      }}
      render() {{
        if (!this.ready) return;
        const f = this.meta.frames[this.frameIdx];
        const W = this.meta.frameW, H = this.meta.frameH;
        this.ctx.clearRect(0, 0, W, H);
        if (f.glowAnchor) {{
          const r = 96 + 8 * Math.sin(this.time * 0.01);
          const g = this.ctx.createRadialGradient(f.glowAnchor.x, f.glowAnchor.y, 4, f.glowAnchor.x, f.glowAnchor.y, r);
          g.addColorStop(0, 'rgba(255,224,120,0.34)');
          g.addColorStop(1, 'rgba(255,160,40,0)');
          this.ctx.fillStyle = g;
          this.ctx.beginPath();
          this.ctx.arc(f.glowAnchor.x, f.glowAnchor.y, r, 0, Math.PI * 2);
          this.ctx.fill();
        }}
        this.ctx.drawImage(this.img, f.x, f.y, f.w, f.h, 0, 0, W, H);
      }}
      _tick(ts) {{
        if (!this.lastTs) this.lastTs = ts;
        const dt = Math.min(ts - this.lastTs, 64);
        this.lastTs = ts;
        this.time += dt;
        if (this.ready && this.playing) {{
          this.elapsed += dt * this.speed;
          const dur = this.meta.frames[this.frameIdx].durationMs;
          if (this.elapsed >= dur) {{
            this.elapsed -= dur;
            if (this.frameIdx + 1 >= this.meta.frames.length) {{
              if (this.mode === 'click') {{ this.playing = false; this.frameIdx = this.meta.frames.length - 1; }}
              else this.frameIdx = 0;
            }} else this.frameIdx++;
          }}
        }}
        this.render();
        requestAnimationFrame(t => this._tick(t));
      }}
    }}

    window.celSprite = new CelSprite(document.getElementById('cel-sprite'), CEL_META, CEL_ATLAS_URI);
    const hints = {{
      loop: 'Kører sømløst i loop — klar til hero-sektioner og interaktive apps.',
      hover: 'Før musen hen over figuren for at starte handlingen!',
      click: 'Klik på figuren for at udløse hele sekvensen én gang.',
      scroll: 'Scroll ned ad siden — figuren animerer synkront med din scroll-position!'
    }};
    document.querySelectorAll('.modes button').forEach(btn => {{
      btn.addEventListener('click', () => {{
        document.querySelectorAll('.modes button').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        window.celSprite.setMode(btn.dataset.mode);
        document.getElementById('hint').textContent = hints[btn.dataset.mode];
      }});
    }});
  </script>
</body>
</html>
"""
    return html.encode("utf-8")


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def export_prores4444_mov(action_dir: str, action: dict, root_dir: str | None = None, use_rife: bool = True) -> bytes:
    """Render an Apple ProRes 4444 (.mov) with 16-bit alpha channel using local ffmpeg (honoring active RIFE 2x/4x)."""
    if not has_ffmpeg():
        raise RuntimeError("ffmpeg er ikke installeret (installer gratis på Mac med: brew install ffmpeg)")

    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))
    speed = float(action.get("defaultSpeed", 1.35))
    active_frames, _ = resolve_playback_frames(action_dir, action, root_dir=root_dir, use_rife=use_rife)

    with tempfile.TemporaryDirectory() as tmp:
        # Render at 24 fps using X-sheet durations
        fps = 24
        out_idx = 1
        for f in active_frames:
            cel = render_composited_frame(f["absPath"], f, cw, ch, gy)
            # Upscale 2x crisp for HD/video timeline
            hd = cel.resize((cw * 2, ch * 2), Image.Resampling.LANCZOS)
            dur_s = (float(f.get("durationMs", 100)) / 1000.0) / max(0.2, speed)
            repeats = max(1, int(round(dur_s * fps)))
            for _ in range(repeats):
                hd.save(os.path.join(tmp, f"f_{out_idx:05d}.png"))
                out_idx += 1

        mov_path = os.path.join(tmp, "out.mov")
        cmd = [
            "ffmpeg", "-y", "-framerate", str(fps),
            "-i", os.path.join(tmp, "f_%05d.png"),
            "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
            mov_path,
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return open(mov_path, "rb").read()
