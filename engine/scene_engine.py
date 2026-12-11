"""CelStudio Multiplane Scene Engine: multi-layer compositor data, Nano Banana 3 scene prompts & standalone web-scene export."""

import base64
import io
import json
import os
from PIL import Image

from engine.exporter import build_sprite_atlas


def _scene_aspect_str(scene: dict) -> str:
    w = int(scene.get("width", 1280) or 1280)
    h = int(scene.get("height", 720) or 720)
    r = w / max(1, h)
    if r < 0.7:
        return "9:16"
    if r < 0.9:
        return "4:5"
    if r < 1.15:
        return "1:1"
    return "16:9"


def build_scene_prompt_pack(scene: dict, character: dict | None, asset_kind: str, direction: str = "") -> dict:
    """Build style-locked Nano Banana 3 prompts for Multiplane scene layers (supports 9:16, 4:5, 1:1, 16:9)."""
    aspect = _scene_aspect_str(scene)
    orient = (
        "9:16 vertical portrait (Instagram Reels)"
        if aspect == "9:16"
        else ("4:5 vertical portrait (Instagram Feed)" if aspect == "4:5" else ("1:1 square" if aspect == "1:1" else "16:9 widescreen"))
    )
    style = (
        character.get("stylePrompt")
        if character and character.get("stylePrompt")
        else "Classic 1990s Disney and top European 2D feature animation style — warm sepia ink outlines with expressive variable lineweight and rich storybook cel-shading"
    )
    extra = direction.strip()

    if asset_kind == "background":
        desc = extra or "atmospheric dusk European harbor with warm amber horizon, calm dark water, and stone/timber pier in the lower foreground"
        prompt = (
            f"Classic 2D feature animation background painting in {orient}. Style: {style}. "
            f"Scene: {desc}. CRITICAL: completely EMPTY scene with NO characters, NO people, and NO moving vehicles/boats "
            f"(so animated characters and moving props can be composited cleanly on separate Multiplane layers). Zero 3D render look."
        )
        return {
            "title": f"Scene-baggrund ({aspect} Multiplane Lag 1)",
            "aspectRatio": aspect,
            "instructionsDa": f"Generér i Nano Banana 3 ({aspect}) — vedhæft gerne dit karakter-modelark for 100 % stilmatch. Træk billedet ind som Billed-lag (uden alpha-fritlægning).",
            "prompt": prompt,
        }

    if asset_kind == "prop":
        desc = extra or "vintage wooden harbor steam-packet ship with glowing cabin portholes and wooden stern railing, facing right in slight 3/4 side view"
        prompt = (
            f"2D traditional hand-drawn animation prop sprite isolated alone in the center on a PURE FLAT SOLID WHITE (#FFFFFF) background ({orient}). "
            f"Style: {style}. Subject: {desc}. STRICT RULES: completely isolated single object on pure #FFFFFF white background, "
            f"NO water, NO sky, NO ground shadows, crisp dark ink silhouette all the way around so CelStudio can extract clean transparent alpha."
        )
        return {
            "title": f"Bevægeligt scene-objekt ({aspect}, CAPS-alpha)",
            "aspectRatio": aspect,
            "instructionsDa": f"Generér i Nano Banana 3 ({aspect}) og træk ind som Billed-lag med 'Fjern hvid baggrund (CAPS-alpha)' slået til!",
            "prompt": prompt,
        }

    if asset_kind == "foreground":
        desc = extra or "weathered dark timber harbor mooring bollard with coiled rope on the far left edge, or red magazine frame border overlay"
        prompt = (
            f"2D traditional hand-drawn animation foreground framing overlay on a PURE FLAT SOLID WHITE (#FFFFFF) background ({orient}). "
            f"Style: {style}. Subject: {desc}. Keep 75%+ of the frame completely empty pure white so the character and mid-ground remain clearly visible behind it. "
            f"Crisp dark sepia ink silhouette, NO background sky or floor shadows."
        )
        return {
            "title": f"Forgrundslag ({aspect} Multiplane dybde)",
            "aspectRatio": aspect,
            "instructionsDa": "Træk ind som øverste lag med høj parallax (fx 1.25×) og CAPS-alpha slået til — så passerer karakteren naturligt bag forgrunden!",
            "prompt": prompt,
        }

    # character_action (run cycle, costume swap, or jump)
    cname = character.get("name", "Character") if character else "Character"
    marks = "; ".join(character.get("signatureMarks", [])) if character else ""
    desc = extra or "energetic 4-frame Disney run cycle across the pier leaning forward with coat and scarf streaming behind, followed by a leaping jump arc aboard a ship"
    prompt = (
        f"2D traditional hand-drawn animation sprite strip of 4 sequential full-body poses arranged evenly in a horizontal row "
        f"on a pure flat solid white (#FFFFFF) background. Style: {style}. CRITICAL CHARACTER LOCK: exact same character ({cname}), {marks}. "
        f"Action: {desc}. All 4 figures exact same camera scale, generously spaced with wide white gaps, NO text, NO borders, NO floor shadows."
    )
    return {
        "title": f"Ny bevægelses-strip til {cname} (Løb / Hop / Kostume)",
        "aspectRatio": "16:9",
        "instructionsDa": "Vedhæft en ankerframe fra karakteren i Nano Banana 3, importér strippen i Karakter-studiet som en ny handling, og læg den derefter ind i din Scene-tidslinje!",
        "prompt": prompt,
    }


def export_scene_web_html(scene_dir: str, scene: dict, library_dir: str) -> bytes:
    """Export a complete, self-contained 16:9 interactive Multiplane Web Scene (.html) with Play/Pause + Scroll scrubbing."""
    assets_map = {}
    char_atlases = {}

    for layer in scene.get("layers", []):
        if layer.get("type") == "image" and layer.get("file"):
            p = os.path.join(scene_dir, "assets", layer["file"])
            if os.path.exists(p):
                im = Image.open(p)
                buf = io.BytesIO()
                if im.mode == "RGBA":
                    im.save(buf, format="WEBP", quality=88, method=6)
                    assets_map[layer["file"]] = "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                else:
                    im.convert("RGB").save(buf, format="WEBP", quality=86, method=6)
                    assets_map[layer["file"]] = "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        elif layer.get("type") == "character" and layer.get("charId"):
            cid = layer["charId"]
            for clip in layer.get("actionClips", []):
                aid = clip.get("actionId")
                key = f"{cid}/{aid}"
                if aid and key not in char_atlases:
                    adir = os.path.join(library_dir, cid, "actions", aid)
                    ajson = os.path.join(adir, "action.json")
                    if os.path.exists(ajson):
                        action = json.load(open(ajson, encoding="utf-8"))
                        atlas, meta = build_sprite_atlas(adir, action, root_dir=os.path.dirname(library_dir), use_rife=True)
                        buf = io.BytesIO()
                        atlas.save(buf, format="WEBP", quality=88, method=6)
                        char_atlases[key] = {
                            "uri": "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
                            "meta": meta,
                        }

    scene_json = json.dumps(scene, ensure_ascii=False)
    assets_json = json.dumps(assets_map)
    atlases_json = json.dumps(char_atlases)
    title = scene.get("name", "CelStudio Multiplane Scene")

    html = f"""<!DOCTYPE html>
<html lang="da">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} — CelStudio Multiplane</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: #12110f; color: #f3eee5; min-height: 220vh; }}
    .bar {{ position: sticky; top: 0; z-index: 10; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 18px; background: rgba(20,19,17,0.92); backdrop-filter: blur(8px); border-bottom: 1px solid #312d27; }}
    button {{ padding: 6px 12px; border-radius: 6px; border: 1px solid #4a4339; background: #26231f; color: #f3eee5; cursor: pointer; font-size: 13px; }}
    button.active {{ background: #e59a38; color: #171410; border-color: #e59a38; font-weight: 650; }}
    .wrap {{ position: sticky; top: 56px; height: calc(100vh - 56px); display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 16px; gap: 10px; }}
    canvas {{ max-width: 100%; max-height: calc(100vh - 125px); aspect-ratio: {scene.get('width', 1280)}/{scene.get('height', 720)}; border-radius: 12px; border: 1px solid #3a352e; box-shadow: 0 24px 60px rgba(0,0,0,0.55); }}
    .scrubber {{ width: 100%; max-width: 720px; accent-color: #e59a38; }}
  </style>
</head>
<body>
  <div class="bar">
    <div><strong>{title}</strong> <span style="color:#ada598;font-size:12px;">(CelStudio Multiplane Scene)</span></div>
    <div style="display:flex;gap:8px;align-items:center;">
      <button id="btnPlay" class="active">Pause</button>
      <button id="btnScroll">Scroll-styret</button>
      <span id="tc" style="font-family:monospace;font-size:12px;color:#ada598;">0.00s</span>
    </div>
  </div>
  <div class="wrap">
    <canvas id="c" width="{scene.get('width', 1280)}" height="{scene.get('height', 720)}"></canvas>
    <input id="scrub" class="scrubber" type="range" min="0" max="{scene.get('durationMs', 7000)}" value="0" />
  </div>
  <script>
    const SCENE = {scene_json};
    const ASSETS_URI = {assets_json};
    const ATLASES = {atlases_json};
    const imgs = {{}}, atlasImgs = {{}};
    Object.entries(ASSETS_URI).forEach(([k, u]) => {{ const im = new Image(); im.src = u; imgs[k] = im; }});
    Object.entries(ATLASES).forEach(([k, v]) => {{ const im = new Image(); im.src = v.uri; atlasImgs[k] = im; }});

    function ease(t, kind) {{
      if (kind === 'easeIn') return t * t;
      if (kind === 'easeOut') return 1 - (1 - t) * (1 - t);
      if (kind === 'easeInOut') return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
      return t;
    }}
    function evalKF(kfs, tMs, defaults) {{
      if (!kfs || !kfs.length) return {{ ...defaults }};
      const sorted = [...kfs].sort((a, b) => a.t - b.t);
      if (tMs <= sorted[0].t) return {{ ...defaults, ...sorted[0] }};
      if (tMs >= sorted[sorted.length - 1].t) return {{ ...defaults, ...sorted[sorted.length - 1] }};
      for (let i = 0; i < sorted.length - 1; i++) {{
        const a = sorted[i], b = sorted[i + 1];
        if (tMs >= a.t && tMs <= b.t) {{
          const raw = (tMs - a.t) / Math.max(1, b.t - a.t);
          const u = ease(raw, b.ease || a.ease || 'easeInOut');
          const out = {{ ...defaults }};
          ['x','y','scale','rot','zoom'].forEach(k => {{
            if (a[k] !== undefined || b[k] !== undefined) {{
              const va = a[k] ?? defaults[k] ?? 0, vb = b[k] ?? defaults[k] ?? 0;
              out[k] = va + (vb - va) * u;
            }}
          }});
          const arc = Number(b.arc || 0);
          if (arc) out.y += 4 * raw * (1 - raw) * arc;
          return out;
        }}
      }}
      return {{ ...defaults }};
    }}

    function evalLayerBase(layer, tMs) {{
      const tr = evalKF(layer.keyframes, tMs, {{ x: W / 2, y: H / 2, scale: 1, rot: 0 }});
      let by = 0, brot = 0;
      if (layer.bob && Number(layer.bob.amp) > 0) {{
        const ph = (tMs / 1000) * (Number(layer.bob.freq) || 1.6);
        by = Math.sin(ph) * Number(layer.bob.amp);
        brot = Math.cos(ph * 0.82) * (Number(layer.bob.rotAmp) || Number(layer.bob.amp) * 0.22);
      }}
      return {{ x: tr.x, y: tr.y + by, scale: tr.scale, rot: (tr.rot || 0) + brot }};
    }}

    function evalLayerWorld(layer, tMs, depth = 0) {{
      const own = evalLayerBase(layer, tMs);
      const par = layer.parent;
      if (!par || !par.layerId || depth > 4 || tMs < (Number(par.startMs) || 0)) return own;
      const pLayer = (SCENE.layers || []).find(l => l.id === par.layerId);
      if (!pLayer || pLayer.id === layer.id) return own;
      const t0 = Number(par.startMs) || 0;
      const p0 = evalLayerWorld(pLayer, t0, depth + 1);
      const pt = evalLayerWorld(pLayer, tMs, depth + 1);
      const dScale = pt.scale / Math.max(0.01, p0.scale);
      const dRotDeg = pt.rot - p0.rot;
      const dRot = dRotDeg * Math.PI / 180;
      const rx = (own.x - p0.x) * dScale;
      const ry = (own.y - p0.y) * dScale;
      const cosR = Math.cos(dRot), sinR = Math.sin(dRot);
      return {{
        x: pt.x + (rx * cosR - ry * sinR),
        y: pt.y + (rx * sinR + ry * cosR),
        scale: own.scale * dScale,
        rot: own.rot + dRotDeg,
      }};
    }}

    function drawBubbleLayer(ctx, layer, tMs) {{
      const text = String(layer.text || 'Hej!');
      const style = layer.bubbleStyle || 'speech';
      const fontSize = Number(layer.fontSize || 34);
      const maxW = Number(layer.maxWidth || 420);
      const padX = Math.round(fontSize * 0.85), padY = Math.round(fontSize * 0.6);
      const bg = layer.bgColor || (style === 'shout' ? '#FDE047' : style === 'banner' ? '#C81E1E' : '#FAF4E6');
      const fg = layer.textColor || (style === 'banner' ? '#FFFFFF' : '#231B15');
      const stroke = layer.strokeColor || '#231B15';

      // Pop-in / Pop-out squash & stretch
      let sX = 1, sY = 1;
      if (layer.popAnim !== false) {{
        const inT = Number(layer.inMs || 0);
        const dtIn = tMs - inT;
        if (dtIn >= 0 && dtIn < 240) {{
          const u = dtIn / 240;
          const over = u < 0.65 ? (u / 0.65) * 1.12 : 1.12 - ((u - 0.65) / 0.35) * 0.12;
          sX = over; sY = over * (u < 0.65 ? 0.94 : 1.0);
        }}
        if (layer.outMs != null) {{
          const dtOut = Number(layer.outMs) - tMs;
          if (dtOut >= 0 && dtOut < 140) {{
            const u = dtOut / 140;
            sX *= u; sY *= u;
          }}
        }}
      }}
      ctx.save();
      ctx.scale(Math.max(0.01, sX), Math.max(0.01, sY));
      ctx.font = (style === 'banner' ? '900 ' : '700 ') + fontSize + 'px ' + (style === 'banner' ? 'Georgia, "Times New Roman", serif' : '"Comic Sans MS", "Chalkboard SE", "Marker Felt", -apple-system, sans-serif');
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';

      const words = text.replace(/\\r/g, '').split('\\n');
      const lines = [];
      for (const para of words) {{
        let cur = '';
        for (const w of para.split(' ')) {{
          const test = cur ? cur + ' ' + w : w;
          if (ctx.measureText(test).width > maxW - padX * 2 && cur) {{ lines.push(cur); cur = w; }}
          else cur = test;
        }}
        lines.push(cur);
      }}
      const lh = fontSize * 1.24;
      const bw = Math.min(maxW, Math.max(120, Math.max(...lines.map(l => ctx.measureText(l).width)) + padX * 2));
      const bh = Math.max(fontSize * 1.9, lines.length * lh + padY * 2);
      const rx = -bw / 2, ry = -bh / 2, r = style === 'banner' ? 6 : Math.min(28, bh * 0.42);

      ctx.shadowColor = 'rgba(0,0,0,0.32)'; ctx.shadowBlur = 14; ctx.shadowOffsetY = 5;
      ctx.fillStyle = bg; ctx.strokeStyle = stroke; ctx.lineWidth = style === 'banner' ? 4 : 4.5; ctx.lineJoin = 'round';

      if (style === 'shout') {{
        const spikes = 16;
        ctx.beginPath();
        for (let i = 0; i < spikes * 2; i++) {{
          const ang = (i / (spikes * 2)) * Math.PI * 2;
          const mult = i % 2 === 0 ? 1.18 : 0.92;
          const px = Math.cos(ang) * (bw * 0.56) * mult;
          const py = Math.sin(ang) * (bh * 0.62) * mult;
          if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
        }}
        ctx.closePath(); ctx.fill(); ctx.shadowColor = 'transparent'; ctx.stroke();
      }} else if (style === 'thought') {{
        ctx.beginPath();
        ctx.roundRect(rx, ry, bw, bh, Math.min(44, bh * 0.48));
        ctx.fill(); ctx.shadowColor = 'transparent'; ctx.stroke();
        const td = layer.tailDir || 'bl';
        if (td !== 'none') {{
          const sx = td.includes('r') ? 1 : -1, sy = td.includes('t') ? -1 : 1;
          [[sx * bw * 0.24, sy * (bh * 0.5 + 14), 11], [sx * bw * 0.34, sy * (bh * 0.5 + 32), 6.5]].forEach(([cx, cy, cr]) => {{
            ctx.beginPath(); ctx.arc(cx, cy, cr, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
          }});
        }}
      }} else {{
        ctx.beginPath();
        ctx.roundRect(rx, ry, bw, bh, r);
        ctx.fill(); ctx.shadowColor = 'transparent'; ctx.stroke();
        const td = layer.tailDir || (style === 'banner' ? 'none' : 'bl');
        if (style === 'speech' && td !== 'none') {{
          const sx = td.includes('r') ? 1 : -1, sy = td.includes('t') ? -1 : 1;
          const bx1 = sx * bw * 0.14, bx2 = sx * bw * 0.30, by = sy * (bh * 0.5 - 2);
          ctx.beginPath(); ctx.moveTo(bx1, by); ctx.lineTo(sx * bw * 0.38, sy * (bh * 0.5 + 30)); ctx.lineTo(bx2, by);
          ctx.closePath(); ctx.fill();
          ctx.beginPath(); ctx.moveTo(bx1, by); ctx.lineTo(sx * bw * 0.38, sy * (bh * 0.5 + 30)); ctx.lineTo(bx2, by); ctx.stroke();
        }}
      }}
      ctx.fillStyle = fg;
      const startY = -((lines.length - 1) * lh) / 2;
      lines.forEach((ln, i) => ctx.fillText(ln, 0, startY + i * lh));
      ctx.restore();
    }}

    function pickActionFrame(meta, localMs, speed, loop) {{
      const frames = meta.frames || [];
      if (!frames.length) return null;
      const total = frames.reduce((s, f) => s + (f.durationMs || 100), 0);
      let ms = Math.max(0, localMs * (speed || 1));
      if (loop && total > 0) ms = ms % total;
      else ms = Math.min(ms, Math.max(0, total - 1));
      let acc = 0;
      for (const f of frames) {{
        acc += (f.durationMs || 100);
        if (ms < acc) return f;
      }}
      return frames[frames.length - 1];
    }}

    const canvas = document.getElementById('c');
    const ctx = canvas.getContext('2d');
    const W = SCENE.width || 1280, H = SCENE.height || 720, DUR = SCENE.durationMs || 7000;
    let tMs = 0, playing = true, scrollMode = false, last = 0;

    function render(now) {{
      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = '#0d1522';
      ctx.fillRect(0, 0, W, H);
      const cam = evalKF(SCENE.camera?.keyframes, tMs, {{ x: 0, y: 0, zoom: 1 }});

      for (const layer of SCENE.layers) {{
        if (layer.visible === false) continue;
        if (layer.inMs != null && tMs < Number(layer.inMs)) continue;
        if (layer.outMs != null && tMs > Number(layer.outMs)) continue;
        const p = Number(layer.parallax ?? 1.0);
        const tr = evalLayerWorld(layer, tMs);

        ctx.save();
        ctx.globalAlpha = layer.opacity ?? 1;
        // Multiplane camera transform scaled by parallax depth!
        const z = 1 + (cam.zoom - 1) * (0.45 + 0.55 * p);
        ctx.translate(W / 2, H / 2);
        ctx.scale(z, z);
        ctx.translate(-W / 2 - cam.x * p, -H / 2 - cam.y * p);

        ctx.translate(tr.x, tr.y);
        ctx.rotate((tr.rot || 0) * Math.PI / 180);
        ctx.scale((layer.flipX ? -1 : 1) * tr.scale, tr.scale);

        if (layer.type === 'bubble') {{
          drawBubbleLayer(ctx, layer, tMs);
        }} else if (layer.type === 'image') {{
          const im = imgs[layer.file];
          if (im && im.complete && im.naturalWidth) {{
            const iw = im.naturalWidth, ih = im.naturalHeight;
            const clipB = Number(layer.clipBottom || 0);
            if (clipB > 0) {{
              const visH = ih * (1 - clipB);
              ctx.drawImage(im, 0, 0, iw, visH, -iw / 2, -ih / 2, iw, visH);
            }} else {{
              ctx.drawImage(im, -iw / 2, -ih / 2, iw, ih);
            }}
          }}
        }} else if (layer.type === 'character') {{
          const clips = layer.actionClips || [];
          const activeClip = clips.find(c => tMs >= c.startMs && tMs <= c.endMs) || clips[clips.length - 1];
          if (activeClip) {{
            const key = layer.charId + '/' + activeClip.actionId;
            const pack = ATLASES[key], aim = atlasImgs[key];
            if (pack && aim && aim.complete) {{
              const f = pickActionFrame(pack.meta, tMs - activeClip.startMs, activeClip.speed, activeClip.loop);
              if (f) {{
                const fw = pack.meta.frameW, fh = pack.meta.frameH, gy = pack.meta.groundY || fh * 0.95;
                if (layer.glow && f.glowAnchor) {{
                  const gx = f.glowAnchor.x - fw / 2, gyOff = f.glowAnchor.y - gy;
                  const rad = 115 + 8 * Math.sin(tMs * 0.012);
                  const g = ctx.createRadialGradient(gx, gyOff, 4, gx, gyOff, rad);
                  g.addColorStop(0, 'rgba(255,224,120,0.48)');
                  g.addColorStop(1, 'rgba(255,160,40,0)');
                  ctx.save(); ctx.globalCompositeOperation = 'screen';
                  ctx.fillStyle = g; ctx.beginPath(); ctx.arc(gx, gyOff, rad, 0, Math.PI * 2); ctx.fill(); ctx.restore();
                }}
                ctx.drawImage(aim, f.x, f.y, f.w, f.h, -fw / 2, -gy, fw, fh);
              }}
            }}
          }}
        }}
        ctx.restore();
      }}
      document.getElementById('tc').textContent = (tMs / 1000).toFixed(2) + 's / ' + (DUR / 1000).toFixed(2) + 's';
      document.getElementById('scrub').value = Math.round(tMs);
    }}

    function tick(ts) {{
      if (!last) last = ts;
      const dt = Math.min(ts - last, 64); last = ts;
      if (playing && !scrollMode) tMs = (tMs + dt) % DUR;
      render(ts);
      requestAnimationFrame(tick);
    }}
    requestAnimationFrame(tick);

    document.getElementById('btnPlay').addEventListener('click', e => {{
      scrollMode = false; document.getElementById('btnScroll').classList.remove('active');
      playing = !playing; e.target.textContent = playing ? 'Pause' : 'Afspil'; e.target.classList.toggle('active', playing);
    }});
    document.getElementById('btnScroll').addEventListener('click', e => {{
      scrollMode = !scrollMode; e.target.classList.toggle('active', scrollMode);
      if (scrollMode) {{ playing = false; document.getElementById('btnPlay').textContent = 'Afspil'; document.getElementById('btnPlay').classList.remove('active'); }}
    }});
    document.getElementById('scrub').addEventListener('input', e => {{
      playing = false; document.getElementById('btnPlay').textContent = 'Afspil';
      tMs = Number(e.target.value);
    }});
    window.addEventListener('scroll', () => {{
      if (!scrollMode) return;
      const max = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
      tMs = (window.scrollY / max) * DUR;
    }}, {{ passive: true }});
  </script>
</body>
</html>
"""
    return html.encode("utf-8")
