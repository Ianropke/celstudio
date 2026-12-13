"""Server-side forhåndsvisning: renderer scener og film til stillbilleder (Pillow).

Bruges af MCP-serveren og API'et, så en AI (eller du) kan SE resultatet uden browser.
Er en forenklet Python-port af renderSceneObject i static/scene.js:
multiplane-parallax, kamera, keyframes med easing/arc, bob, timed parenting,
lag-synlighed, karakter-actionClips, klippe-bund og taleboble-lag.
Ikke med: vand-refleksion/glow (kosmetik) og RIFE-mellemframes.
"""

import io
import json
import math
import os

from PIL import Image, ImageDraw, ImageFont

_FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Comic Sans MS Bold.ttf",
    "/System/Library/Fonts/Supplemental/Chalkboard.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _font(size):
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, int(size))
            except OSError:
                pass
    try:
        return ImageFont.load_default(size=int(size))
    except TypeError:
        return ImageFont.load_default()


# ---------- Keyframes (spejler scene.js) ----------
def _ease(t, kind):
    if kind == "easeIn":
        return t * t
    if kind == "easeOut":
        return 1 - (1 - t) * (1 - t)
    if kind == "easeInOut":
        return 2 * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 2) / 2
    return t


def eval_keyframes(kfs, t, defaults):
    if not kfs:
        return dict(defaults)
    s = sorted(kfs, key=lambda k: k["t"])
    if t <= s[0]["t"]:
        return {**defaults, **s[0]}
    if t >= s[-1]["t"]:
        return {**defaults, **s[-1]}
    for a, b in zip(s, s[1:]):
        if a["t"] <= t <= b["t"]:
            raw = (t - a["t"]) / max(1, b["t"] - a["t"])
            u = _ease(raw, b.get("ease") or a.get("ease") or "easeInOut")
            out = {**defaults, "ease": b.get("ease", "easeInOut"), "arc": b.get("arc", 0)}
            for k in ("x", "y", "scale", "rot", "zoom"):
                if k in a or k in b:
                    va = a.get(k, defaults.get(k, 0))
                    vb = b.get(k, defaults.get(k, 0))
                    out[k] = va + (vb - va) * u
            arc = float(b.get("arc") or 0)
            if arc:
                out["y"] += 4 * raw * (1 - raw) * arc
            return out
    return dict(defaults)


def _layer_base(layer, t, sc):
    W, H = sc.get("width", 1280), sc.get("height", 720)
    tr = eval_keyframes(layer.get("keyframes"), t, {"x": W / 2, "y": H / 2, "scale": 1, "rot": 0})
    by = brot = 0.0
    bob = layer.get("bob") or {}
    if float(bob.get("amp") or 0) > 0:
        ph = (t / 1000.0) * float(bob.get("freq") or 1.6)
        by = math.sin(ph) * float(bob["amp"])
        brot = math.cos(ph * 0.82) * float(bob.get("rotAmp") or float(bob["amp"]) * 0.22)
    return {"x": tr["x"], "y": tr["y"] + by, "scale": tr["scale"], "rot": (tr.get("rot") or 0) + brot}


def _layer_world(layer, t, sc, depth=0):
    own = _layer_base(layer, t, sc)
    par = layer.get("parent") or {}
    if not par.get("layerId") or depth > 4 or t < float(par.get("startMs") or 0):
        return own
    p = next((l for l in sc.get("layers", []) if l["id"] == par["layerId"]), None)
    if not p or p["id"] == layer["id"]:
        return own
    t0 = float(par.get("startMs") or 0)
    p0 = _layer_world(p, t0, sc, depth + 1)
    pt = _layer_world(p, t, sc, depth + 1)
    d_scale = pt["scale"] / max(0.01, p0["scale"])
    d_rot_deg = pt["rot"] - p0["rot"]
    d_rot = math.radians(d_rot_deg)
    rx = (own["x"] - p0["x"]) * d_scale
    ry = (own["y"] - p0["y"]) * d_scale
    c, s = math.cos(d_rot), math.sin(d_rot)
    return {"x": pt["x"] + rx * c - ry * s, "y": pt["y"] + rx * s + ry * c,
            "scale": own["scale"] * d_scale, "rot": own["rot"] + d_rot_deg}


# ---------- Affine placering ----------
def _mul(a, b):
    # a, b = (m00, m01, tx, m10, m11, ty); resultat = a·b
    return (
        a[0] * b[0] + a[1] * b[3], a[0] * b[1] + a[1] * b[4], a[0] * b[2] + a[1] * b[5] + a[2],
        a[3] * b[0] + a[4] * b[3], a[3] * b[1] + a[4] * b[4], a[3] * b[2] + a[4] * b[5] + a[5],
    )


def _translate(x, y):
    return (1, 0, x, 0, 1, y)


def _scale(sx, sy):
    return (sx, 0, 0, 0, sy, 0)


def _rotate(deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return (c, -s, 0, s, c, 0)


def _invert(m):
    det = m[0] * m[4] - m[1] * m[3]
    if abs(det) < 1e-9:
        return None
    a, b, tx, c, d, ty = m
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, -(ia * tx + ib * ty), ic, id_, -(ic * tx + id_ * ty))


def _paste(canvas, sprite, m, alpha=1.0):
    """Tegn sprite (centreret om (0,0) i lokale koordinater via m) på canvas."""
    iw, ih = sprite.size
    full = _mul(m, _translate(-iw / 2, -ih / 2))   # sprite-pixel -> canvas
    inv = _invert(full)
    if inv is None:
        return
    warped = sprite.transform(canvas.size, Image.AFFINE, inv, resample=Image.BILINEAR)
    if alpha < 1.0:
        a = warped.getchannel("A").point(lambda v: int(v * alpha))
        warped.putalpha(a)
    canvas.alpha_composite(warped)


# ---------- Taleboble ----------
def _bubble_sprite(layer, t):
    text = str(layer.get("text") or "Hej!")
    style = layer.get("bubbleStyle") or "speech"
    fs = int(layer.get("fontSize") or 34)
    max_w = int(layer.get("maxWidth") or 420)
    padx, pady = round(fs * 0.85), round(fs * 0.6)
    bg = layer.get("bgColor") or {"shout": "#FDE047", "banner": "#C81E1E"}.get(style, "#FAF4E6")
    fg = layer.get("textColor") or ("#FFFFFF" if style == "banner" else "#231B15")
    stroke = layer.get("strokeColor") or "#231B15"
    font = _font(fs)
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    lines = []
    for para in text.replace("\r", "").split("\n"):
        cur = ""
        for w in para.split(" "):
            test = (cur + " " + w) if cur else w
            if probe.textlength(test, font=font) > max_w - padx * 2 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = test
        lines.append(cur)
    lh = fs * 1.24
    mlw = max([probe.textlength(l, font=font) for l in lines] + [40])
    bw = min(max_w, max(120, mlw + padx * 2))
    bh = max(fs * 1.9, len(lines) * lh + pady * 2)
    pad = 60
    img = Image.new("RGBA", (int(bw + pad * 2), int(bh + pad * 2)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = img.size[0] / 2, img.size[1] / 2
    box = (cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2)
    td = layer.get("tailDir") or ("none" if style == "banner" else "bl")
    if style == "shout":
        pts = []
        for i in range(32):
            ang = i / 32 * math.pi * 2
            mult = 1.18 if i % 2 == 0 else 0.92
            pts.append((cx + math.cos(ang) * bw * 0.56 * mult, cy + math.sin(ang) * bh * 0.62 * mult))
        d.polygon(pts, fill=bg, outline=stroke, width=4)
    else:
        rad = 6 if style == "banner" else int(min(44 if style == "thought" else 28, bh * 0.45))
        d.rounded_rectangle(box, radius=rad, fill=bg, outline=stroke, width=4)
        sx = 1 if "r" in td else -1
        sy = -1 if "t" in td else 1
        if style == "speech" and td != "none":
            tri = [(cx + sx * bw * 0.14, cy + sy * (bh * 0.5 - 2)), (cx + sx * bw * 0.38, cy + sy * (bh * 0.5 + 30)),
                   (cx + sx * bw * 0.30, cy + sy * (bh * 0.5 - 2))]
            d.polygon(tri, fill=bg)
            d.line([tri[0], tri[1], tri[2]], fill=stroke, width=4)
        if style == "thought" and td != "none":
            for (ox, oy, r) in ((0.24, 14, 11), (0.34, 32, 6.5)):
                px, py = cx + sx * bw * ox, cy + sy * (bh * 0.5 + oy)
                d.ellipse((px - r, py - r, px + r, py + r), fill=bg, outline=stroke, width=3)
    y0 = cy - (len(lines) - 1) * lh / 2
    for i, ln in enumerate(lines):
        d.text((cx, y0 + i * lh), ln, font=font, fill=fg, anchor="mm")
    # pop-in
    if layer.get("popAnim") is not False:
        dt = t - float(layer.get("inMs") or 0)
        if 0 <= dt < 240:
            u = dt / 240
            k = (u / 0.65) * 1.12 if u < 0.65 else 1.12 - ((u - 0.65) / 0.35) * 0.12
            img = img.resize((max(1, int(img.size[0] * k)), max(1, int(img.size[1] * k))), Image.BILINEAR)
    return img


# ---------- Scene-renderer ----------
class SceneRenderer:
    def __init__(self, root, scene):
        self.root = root
        self.sc = scene
        self._img_cache = {}
        self._act_cache = {}

    def _img(self, path):
        if path not in self._img_cache:
            self._img_cache[path] = Image.open(path).convert("RGBA") if os.path.exists(path) else None
        return self._img_cache[path]

    def _action(self, char_id, action_id):
        key = (char_id, action_id)
        if key not in self._act_cache:
            p = os.path.join(self.root, "library", char_id, "actions", action_id, "action.json")
            self._act_cache[key] = json.load(open(p)) if os.path.exists(p) else None
        return self._act_cache[key]

    @staticmethod
    def _pick_frame(adata, local_ms, speed, loop):
        frames = [f for f in adata.get("frames", []) if f.get("enabled", True) is not False]
        if not frames:
            return None
        total = sum(float(f.get("durationMs") or 100) for f in frames)
        ms = max(0.0, local_ms * float(speed or 1))
        ms = ms % total if loop and total > 0 else min(ms, max(0, total - 1))
        acc = 0.0
        for f in frames:
            acc += float(f.get("durationMs") or 100)
            if ms < acc:
                return f
        return frames[-1]

    def render(self, t, out_w=None, use_camera=True):
        sc = self.sc
        W, H = int(sc.get("width", 1280)), int(sc.get("height", 720))
        out_w = out_w or W
        k = out_w / W
        canvas = Image.new("RGBA", (int(W * k), int(H * k)), (13, 21, 34, 255))
        cam = eval_keyframes((sc.get("camera") or {}).get("keyframes"), t, {"x": 0, "y": 0, "zoom": 1.0}) \
            if use_camera else {"x": 0, "y": 0, "zoom": 1.0}
        for layer in sc.get("layers", []):
            if layer.get("visible") is False:
                continue
            if layer.get("inMs") is not None and t < float(layer["inMs"]):
                continue
            if layer.get("outMs") is not None and t > float(layer["outMs"]):
                continue
            p = float(layer.get("parallax", 1.0))
            tr = _layer_world(layer, t, sc)
            z = 1 + (cam["zoom"] - 1) * (0.45 + 0.55 * p)
            m = _scale(k, k)
            m = _mul(m, _translate(W / 2, H / 2))
            m = _mul(m, _scale(z, z))
            m = _mul(m, _translate(-W / 2 - cam["x"] * p, -H / 2 - cam["y"] * p))
            m = _mul(m, _translate(tr["x"], tr["y"]))
            m = _mul(m, _rotate(tr.get("rot") or 0))
            m = _mul(m, _scale((-1 if layer.get("flipX") else 1) * tr["scale"], tr["scale"]))
            opacity = float(layer.get("opacity", 1.0))
            typ = layer.get("type")
            if typ == "bubble":
                _paste(canvas, _bubble_sprite(layer, t), m, opacity)
            elif typ == "image":
                im = self._img(os.path.join(self.root, "scenes", sc["id"], "assets", layer.get("file", "")))
                if im is not None:
                    cb = float(layer.get("clipBottom") or 0)
                    if cb > 0:
                        # PIL transform er centreret; behold centrering ved at beskære og flytte op
                        vis_h = int(im.size[1] * (1 - cb))
                        crop = im.crop((0, 0, im.size[0], vis_h))
                        shift = _translate(0, -(im.size[1] - vis_h) / 2)
                        _paste(canvas, crop, _mul(m, shift), opacity)
                    else:
                        _paste(canvas, im, m, opacity)
            elif typ == "character":
                clips = layer.get("actionClips") or []
                active = next((c for c in clips if c["startMs"] <= t <= c["endMs"]), clips[-1] if clips else None)
                if not active:
                    continue
                adata = self._action(layer.get("charId"), active["actionId"])
                if not adata:
                    continue
                f = self._pick_frame(adata, t - active["startMs"], active.get("speed"), active.get("loop"))
                if not f:
                    continue
                fp = os.path.join(self.root, "library", layer["charId"], "actions", active["actionId"], "frames", f["file"])
                im = self._img(fp)
                if im is None:
                    continue
                fw, fh = adata.get("canvasW", 440), adata.get("canvasH", 620)
                gy = adata.get("groundY", 592)
                fm = _translate(float(f.get("offsetX") or 0), float(f.get("offsetY") or 0))
                fm = _mul(fm, _rotate(float(f.get("rotation") or 0)))
                fm = _mul(fm, _scale(float(f.get("scale") or 1), float(f.get("scale") or 1)))
                # frame-canvas: (0,0)=top-left; ankerpunkt = (fw/2, gy)
                fm = _mul(fm, _translate(0, fh / 2 - gy))
                if im.size != (fw, fh):
                    im = im.resize((fw, fh), Image.LANCZOS)
                _paste(canvas, im, _mul(m, fm), opacity)
        return canvas.convert("RGB")


def render_scene_frame(root, scene, t_ms, width=640):
    return SceneRenderer(root, scene).render(float(t_ms), out_w=int(width))


def _label(img, text):
    d = ImageDraw.Draw(img)
    f = _font(max(12, img.size[0] // 22))
    w = d.textlength(text, font=f)
    d.rectangle((0, 0, w + 12, f.size + 8), fill=(0, 0, 0))
    d.text((6, 3), text, font=f, fill=(255, 220, 140))


def scene_contact_sheet(root, scene, n=8, width=1600, cols=4):
    """n jævnt fordelte billeder over scenens varighed, i et gitter med tidsstempel."""
    dur = float(scene.get("durationMs") or 5000)
    n = max(1, min(int(n), 24))
    cols = max(1, min(cols, n))
    rows = math.ceil(n / cols)
    cell_w = width // cols
    r = SceneRenderer(root, scene)
    frames = []
    for i in range(n):
        t = dur * i / max(1, n - 1)
        im = r.render(t, out_w=cell_w)
        _label(im, f"{t/1000:.2f}s")
        frames.append(im)
    cw, ch = frames[0].size
    sheet = Image.new("RGB", (cw * cols, ch * rows), (20, 18, 15))
    for i, im in enumerate(frames):
        sheet.paste(im, ((i % cols) * cw, (i // cols) * ch))
    return sheet


def film_contact_sheet(root, film, per_clip=3, width=1600, cols=6):
    """Storyboard: per_clip billeder pr. klip (start/midt/slut) med klip-nummer og overgang."""
    cells = []
    for ci, clip in enumerate(film.get("clips", []), 1):
        sp = os.path.join(root, "scenes", clip.get("sceneId", ""), "scene.json")
        if not os.path.exists(sp):
            continue
        sc = json.load(open(sp))
        r = SceneRenderer(root, sc)
        dur = float(clip.get("durationMs") or sc.get("durationMs") or 3000)
        for j in range(per_clip):
            t = dur * j / max(1, per_clip - 1)
            cells.append((r, t, f"Klip {ci} · {t/1000:.1f}s" + (f" → {clip.get('transition')}" if j == per_clip - 1 else "")))
    if not cells:
        return Image.new("RGB", (400, 100), (20, 18, 15))
    cols = max(1, min(cols, len(cells)))
    cell_w = width // cols
    imgs = []
    for r, t, lab in cells:
        im = r.render(t, out_w=cell_w)
        _label(im, lab)
        imgs.append(im)
    cw, ch = imgs[0].size
    rows = math.ceil(len(imgs) / cols)
    sheet = Image.new("RGB", (cw * cols, ch * rows), (20, 18, 15))
    for i, im in enumerate(imgs):
        sheet.paste(im, ((i % cols) * cw, (i // cols) * ch))
    return sheet


def action_contact_sheet(root, char_id, action_id, width=1600, cols=6):
    """Kontaktark over alle frames i en karakterhandling med frame-nr., label og ms."""
    adir = os.path.join(root, "library", char_id, "actions", action_id)
    ajson = os.path.join(adir, "action.json")
    if not os.path.exists(ajson):
        return Image.new("RGB", (400, 100), (20, 18, 15))
    action = json.load(open(ajson))
    frames = [f for f in action.get("frames", []) if f.get("enabled", True) is not False]
    if not frames:
        return Image.new("RGB", (400, 100), (20, 18, 15))
    fw, fh = int(action.get("canvasW", 440)), int(action.get("canvasH", 620))
    cols = max(1, min(int(cols), len(frames)))
    rows = math.ceil(len(frames) / cols)
    cell_w = max(80, int(width) // cols)
    cell_h = max(80, round(cell_w * fh / max(1, fw)))
    sheet = Image.new("RGB", (cell_w * cols, cell_h * rows), (244, 239, 230))
    for i, f in enumerate(frames):
        fp = os.path.join(adir, "frames", f["file"])
        cell = Image.new("RGBA", (cell_w, cell_h), (244, 239, 230, 255))
        if os.path.exists(fp):
            im = Image.open(fp).convert("RGBA").resize((cell_w, cell_h), Image.LANCZOS)
            cell.alpha_composite(im)
        rgb = cell.convert("RGB")
        _label(rgb, f"#{i+1} {f.get('durationMs', 100)}ms")
        sheet.paste(rgb, ((i % cols) * cell_w, (i // cols) * cell_h))
    return sheet


def to_png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
