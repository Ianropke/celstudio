"""Non-destructive local RIFE 2x / 4x Frame Interpolation Engine with Separate Edge-Bleed RGB + Alpha Pass.

Key guarantees:
1. Edge-Bleed RGB Pass + Separate Alpha Pass eliminates white/grey halos along black/sepia ink
   outlines on BOTH pitch-black (#0C0E14) and warm paper (#F4EFE6) backgrounds.
2. Optional Ink Crispness post-filter keeps interpolated outlines sharp rather than blurry.
3. Content-hash cache invalidation (frames_rife/manifest.json) binds the cache to source file
   mtimes/sizes, per-frame offsetX/offsetY/scale/rotation, durationMs, skipInterpAfter flags,
   factor, model, and inkCrispness — stale frames are purged automatically whenever anything changes.
4. Auto-detects rife-ncnn-vulkan binary and unpacked rife-* model directories (preferring rife-v4.6
   and rife-anime) without hardcoding a single path.
"""

from collections import deque
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from PIL import Image, ImageFilter

from engine.exporter import render_composited_frame
from engine.studio_fabric import heavy_compute_guard

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    np = None
    HAS_NUMPY = False

PREFERRED_MODELS = ("rife-v4.6", "rife-anime", "rife-v4", "rife-v3.1", "rife-v2.3")


def find_rife_installation(root_dir: str) -> dict:
    """Auto-detect rife-ncnn-vulkan binary and all valid unpacked rife-* model directories."""
    candidates = []
    env_bin = os.environ.get("CELSTUDIO_RIFE_BIN")
    if env_bin:
        candidates.append(env_bin)

    tools_rife = os.path.join(root_dir, "tools", "rife")
    if os.path.isdir(tools_rife):
        for r, _dirs, files in os.walk(tools_rife):
            for fn in files:
                if fn in ("rife-ncnn-vulkan", "rife-ncnn-vulkan.exe"):
                    candidates.append(os.path.join(r, fn))

    path_bin = shutil.which("rife-ncnn-vulkan")
    if path_bin:
        candidates.append(path_bin)

    binary = next((c for c in candidates if os.path.isfile(c) and os.access(c, os.X_OK)), None)

    # Scan for unpacked rife-* model folders near tools/rife or beside binary
    search_roots = []
    if os.path.isdir(tools_rife):
        search_roots.append(tools_rife)
    if binary:
        search_roots.append(os.path.dirname(binary))

    found_models: dict[str, str] = {}
    for sroot in search_roots:
        for r, dirs, files in os.walk(sroot):
            has_param = any(f.endswith(".param") for f in files)
            has_bin = any(f.endswith(".bin") for f in files)
            if has_param and has_bin:
                mname = os.path.basename(r)
                if mname not in found_models:
                    found_models[mname] = r

    # Order models by preference (rife-v4.6 / rife-anime first)
    def sort_key(name: str):
        for idx, pref in enumerate(PREFERRED_MODELS):
            if name.lower().startswith(pref):
                return (idx, name.lower())
        return (len(PREFERRED_MODELS), name.lower())

    ordered_names = sorted(found_models.keys(), key=sort_key)
    models_list = [{"name": n, "path": found_models[n]} for n in ordered_names]

    return {
        "available": bool(binary and models_list),
        "binaryPath": binary,
        "models": models_list,
        "defaultModel": ordered_names[0] if ordered_names else None,
    }


def edge_bleed_rgb(rgba: Image.Image, iterations: int = 14) -> Image.Image:
    """Bleed opaque silhouette edge RGB colors outward into transparent pixels.

    This guarantees RIFE never blends white or black background pixels into ink outlines
    when warping RGB across motion vectors.
    """
    rgba = rgba.convert("RGBA")
    w, h = rgba.size

    if HAS_NUMPY:
        arr = np.asarray(rgba, dtype=np.uint8).copy()
        rgb = arr[:, :, :3].astype(np.float32)
        filled = arr[:, :, 3] >= 200

        # Dilate solid opaque colors outward over semi-transparent fringe & transparent background
        for _ in range(iterations):
            if filled.all():
                break
            acc_rgb = np.zeros_like(rgb)
            acc_cnt = np.zeros((h, w), dtype=np.float32)
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                y0_d = max(0, dy)
                y1_d = min(h, h + dy)
                x0_d = max(0, dx)
                x1_d = min(w, w + dx)
                y0_s = max(0, -dy)
                y1_s = min(h, h - dy)
                x0_s = max(0, -dx)
                x1_s = min(w, w - dx)
                src_f = filled[y0_s:y1_s, x0_s:x1_s]
                acc_rgb[y0_d:y1_d, x0_d:x1_d] += rgb[y0_s:y1_s, x0_s:x1_s] * src_f[:, :, None]
                acc_cnt[y0_d:y1_d, x0_d:x1_d] += src_f

            grow = (~filled) & (acc_cnt > 0)
            if not grow.any():
                break
            rgb[grow] = acc_rgb[grow] / acc_cnt[grow, None]
            filled[grow] = True

        # Fill any far-away untouched background with warm neutral ink tone (never pure white)
        if not filled.all():
            rgb[~filled] = np.array([36.0, 28.0, 24.0], dtype=np.float32)
        return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), mode="RGB")

    # Pure-Python multi-source BFS edge bleed fallback
    pix = rgba.load()
    out = Image.new("RGB", (w, h), (36, 28, 24))
    opix = out.load()
    dist = [-1] * (w * h)
    q = deque()
    for y in range(h):
        row = y * w
        for x in range(w):
            r, g, b, a = pix[x, y]
            if a >= 200:
                opix[x, y] = (r, g, b)
                dist[row + x] = 0
                q.append((x, y))
    while q:
        cx, cy = q.popleft()
        d = dist[cy * w + cx]
        if d >= iterations:
            continue
        col = opix[cx, cy]
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if dist[nidx] == -1:
                    dist[nidx] = d + 1
                    opix[nx, ny] = col
                    q.append((nx, ny))
    return out


def extract_alpha_rgb(rgba: Image.Image) -> Image.Image:
    """Convert RGBA alpha channel into a 3-channel grayscale RGB image for RIFE's Alpha pass."""
    a = rgba.convert("RGBA").getchannel("A")
    return Image.merge("RGB", (a, a, a))


def merge_rgb_and_alpha(
    interp_rgb: Image.Image,
    interp_alpha_rgb: Image.Image,
    ink_crispness: float = 0.35,
) -> Image.Image:
    """Merge interpolated RGB and Alpha passes with optional gentle ink-line & alpha-edge crispness."""
    rgb = interp_rgb.convert("RGB")
    alpha = interp_alpha_rgb.convert("L")
    if rgb.size != alpha.size:
        alpha = alpha.resize(rgb.size, Image.Resampling.BILINEAR)

    crisp = max(0.0, min(1.0, float(ink_crispness)))
    if crisp > 0.01:
        # Subtle unsharp on RGB restores crisp 2px sepia ink lines after optical warping
        rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.1, percent=int(round(45 + 75 * crisp)), threshold=3))
        # Gentle contrast S-curve on Alpha tightens blurry mid-alphas without creating jagged aliasing
        gain = 1.0 + 1.15 * crisp
        if HAS_NUMPY:
            a_f = np.asarray(alpha, dtype=np.float32) / 255.0
            a_c = np.clip((a_f - 0.5) * gain + 0.5, 0.0, 1.0)
            a_c[a_c < 0.04] = 0.0
            alpha = Image.fromarray((a_c * 255.0).round().astype(np.uint8), mode="L")
        else:
            lut = []
            for v in range(256):
                af = v / 255.0
                ac = max(0.0, min(1.0, (af - 0.5) * gain + 0.5))
                lut.append(0 if ac < 0.04 else int(round(ac * 255.0)))
            alpha = alpha.point(lut)

    r, g, b = rgb.split()
    return Image.merge("RGBA", (r, g, b, alpha))


def compute_cache_hash(
    action_dir: str,
    action: dict,
    factor: int,
    model_name: str,
    ink_crispness: float,
) -> str:
    """Deterministic SHA-256 hash of all inputs affecting interpolated frames (Requirement #3)."""
    h = hashlib.sha256()
    header = {
        "v": 1,
        "factor": int(factor),
        "model": str(model_name),
        "inkCrispness": round(float(ink_crispness), 3),
        "canvasW": int(action.get("canvasW", 440)),
        "canvasH": int(action.get("canvasH", 620)),
        "groundY": int(action.get("groundY", 592)),
    }
    h.update(json.dumps(header, sort_keys=True).encode("utf-8"))

    for f in action.get("frames", []):
        if not f.get("enabled", True):
            continue
        fpath = os.path.join(action_dir, "frames", f["file"])
        st = os.stat(fpath) if os.path.exists(fpath) else None
        entry = {
            "id": f["id"],
            "file": f["file"],
            "mtime": st.st_mtime_ns if st else 0,
            "size": st.st_size if st else 0,
            "durationMs": int(f.get("durationMs", 100)),
            "offsetX": float(f.get("offsetX", 0)),
            "offsetY": float(f.get("offsetY", 0)),
            "scale": float(f.get("scale", 1.0)),
            "rotation": float(f.get("rotation", 0.0)),
            "skipInterpAfter": bool(f.get("skipInterpAfter", False)),
        }
        h.update(json.dumps(entry, sort_keys=True).encode("utf-8"))
    return h.hexdigest()[:16]


def run_rife_pair_cli(binary_path: str, model_path: str, img0_path: str, img1_path: str, out_path: str):
    """Invoke rife-ncnn-vulkan for a single midpoint frame (works on every RIFE model)."""
    cmd = [binary_path, "-0", img0_path, "-1", img1_path, "-o", out_path, "-m", model_path]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0 or not os.path.exists(out_path):
        raise RuntimeError(f"rife-ncnn-vulkan fejlede (kode {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")


def _interpolate_pair_rgba(
    rgba_a: Image.Image,
    rgba_b: Image.Image,
    pair_runner,
    ink_crispness: float,
    tmp_dir: str,
    tag: str,
) -> Image.Image:
    """Execute the full Separate Edge-Bleed RGB + Alpha pass for one midpoint pair."""
    rgb_a = edge_bleed_rgb(rgba_a)
    rgb_b = edge_bleed_rgb(rgba_b)
    alp_a = extract_alpha_rgb(rgba_a)
    alp_b = extract_alpha_rgb(rgba_b)

    p_rgb_a = os.path.join(tmp_dir, f"{tag}_rgb_a.png")
    p_rgb_b = os.path.join(tmp_dir, f"{tag}_rgb_b.png")
    p_rgb_o = os.path.join(tmp_dir, f"{tag}_rgb_o.png")
    p_alp_a = os.path.join(tmp_dir, f"{tag}_alp_a.png")
    p_alp_b = os.path.join(tmp_dir, f"{tag}_alp_b.png")
    p_alp_o = os.path.join(tmp_dir, f"{tag}_alp_o.png")

    rgb_a.save(p_rgb_a)
    rgb_b.save(p_rgb_b)
    alp_a.save(p_alp_a)
    alp_b.save(p_alp_b)

    pair_runner(p_rgb_a, p_rgb_b, p_rgb_o)
    pair_runner(p_alp_a, p_alp_b, p_alp_o)

    out_rgb = Image.open(p_rgb_o)
    out_alp = Image.open(p_alp_o)
    return merge_rgb_and_alpha(out_rgb, out_alp, ink_crispness=ink_crispness)


def build_interpolated_sequence(
    root_dir: str,
    action_dir: str,
    action: dict,
    factor: int = 2,
    model_name: str | None = None,
    ink_crispness: float = 0.35,
    pair_runner=None,
) -> dict:
    """Build or load content-hashed non-destructive RIFE 2x/4x frame cache in frames_rife/.

    `pair_runner(img0_path, img1_path, out_path)` defaults to the detected rife-ncnn-vulkan
    binary, and can be injected in automated tests to verify the entire pipeline end-to-end.
    """
    factor = 4 if int(factor) >= 4 else 2
    cw = int(action.get("canvasW", 440))
    ch = int(action.get("canvasH", 620))
    gy = int(action.get("groundY", 592))

    if pair_runner is None:
        info = find_rife_installation(root_dir)
        if not info["available"]:
            raise RuntimeError(
                "rife-ncnn-vulkan blev ikke fundet lokalt. Kør install-rife-mac.command i celstudio-mappen på din Mac."
            )
        chosen = next((m for m in info["models"] if m["name"] == model_name), info["models"][0])
        model_name = chosen["name"]
        model_path = chosen["path"]
        binary_path = info["binaryPath"]
        pair_runner = lambda a, b, o: run_rife_pair_cli(binary_path, model_path, a, b, o)
    else:
        model_name = model_name or "test-runner"

    cache_dir = os.path.join(action_dir, "frames_rife")
    os.makedirs(cache_dir, exist_ok=True)
    manifest_path = os.path.join(cache_dir, "manifest.json")

    cache_hash = compute_cache_hash(action_dir, action, factor, model_name, ink_crispness)
    if os.path.exists(manifest_path):
        try:
            existing = json.load(open(manifest_path, encoding="utf-8"))
            if existing.get("hash") == cache_hash:
                # Verify all cached interpolated files exist on disk
                all_present = all(
                    os.path.exists(os.path.join(cache_dir, item["rifeFile"]))
                    for item in existing.get("frames", [])
                    if item.get("isInterpolated")
                )
                if all_present:
                    existing["cacheHit"] = True
                    return existing
        except Exception:
            pass

    # Cache invalidated -> purge stale interpolated files cleanly!
    for fn in os.listdir(cache_dir):
        if fn.endswith(".png"):
            try:
                os.remove(os.path.join(cache_dir, fn))
            except OSError:
                pass

    enabled = [f for f in action.get("frames", []) if f.get("enabled", True)]
    if len(enabled) < 2:
        manifest = {"hash": cache_hash, "factor": factor, "model": model_name, "inkCrispness": ink_crispness, "cacheHit": False, "frames": []}
        json.dump(manifest, open(manifest_path, "w", encoding="utf-8"), indent=2)
        return manifest

    composited = []
    for f in enabled:
        fpath = os.path.join(action_dir, "frames", f["file"])
        composited.append(render_composited_frame(fpath, f, cw, ch, gy))

    seq_entries = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, f in enumerate(enabled):
            dur = int(f.get("durationMs", 100))
            has_next = i < len(enabled) - 1
            skip = bool(f.get("skipInterpAfter", False))

            if not has_next or skip:
                seq_entries.append({
                    "sourceId": f["id"],
                    "sourceIdx": i,
                    "label": f.get("label", ""),
                    "isInterpolated": False,
                    "file": f["file"],
                    "durationMs": dur,
                    "isHold": bool(f.get("isHold", False)),
                    "glowAnchor": f.get("glowAnchor"),
                    "offsetX": f.get("offsetX", 0),
                    "offsetY": f.get("offsetY", 0),
                    "scale": f.get("scale", 1.0),
                    "rotation": f.get("rotation", 0.0),
                })
                continue

            # Split frame duration cleanly across original + generated midpoints
            sub_dur = max(16, int(round(dur / factor)))
            orig_dur = max(16, dur - sub_dur * (factor - 1))
            seq_entries.append({
                "sourceId": f["id"],
                "sourceIdx": i,
                "label": f.get("label", ""),
                "isInterpolated": False,
                "file": f["file"],
                "durationMs": orig_dur,
                "isHold": False,
                "glowAnchor": f.get("glowAnchor"),
                "offsetX": f.get("offsetX", 0),
                "offsetY": f.get("offsetY", 0),
                "scale": f.get("scale", 1.0),
                "rotation": f.get("rotation", 0.0),
            })

            a_im = composited[i]
            b_im = composited[i + 1]
            ga = f.get("glowAnchor")
            gb = enabled[i + 1].get("glowAnchor")

            def lerp_glow(u: float):
                if ga and gb:
                    return {"x": round(ga["x"] + (gb["x"] - ga["x"]) * u, 1), "y": round(ga["y"] + (gb["y"] - ga["y"]) * u, 1)}
                return ga or gb

            m50 = _interpolate_pair_rgba(a_im, b_im, pair_runner, ink_crispness, tmp, f"p{i}_50")
            if factor == 2:
                mids = [(0.50, m50)]
            else:
                m25 = _interpolate_pair_rgba(a_im, m50, pair_runner, ink_crispness, tmp, f"p{i}_25")
                m75 = _interpolate_pair_rgba(m50, b_im, pair_runner, ink_crispness, tmp, f"p{i}_75")
                mids = [(0.25, m25), (0.50, m50), (0.75, m75)]

            for frac, mid_im in mids:
                rname = f"rife_{cache_hash}_{i:03d}_{int(frac*100):02d}.png"
                mid_im.save(os.path.join(cache_dir, rname), format="PNG", optimize=True)
                seq_entries.append({
                    "sourceId": f["id"],
                    "sourceIdx": i,
                    "label": f"{f.get('label', '')} +{int(frac*100)}%",
                    "isInterpolated": True,
                    "rifeFile": rname,
                    "durationMs": sub_dur,
                    "isHold": False,
                    "glowAnchor": lerp_glow(frac),
                    # Transforms were already baked before RIFE pass, so renderer draws at 0/1!
                    "offsetX": 0,
                    "offsetY": 0,
                    "scale": 1.0,
                    "rotation": 0.0,
                })

    manifest = {
        "hash": cache_hash,
        "factor": factor,
        "model": model_name,
        "inkCrispness": round(float(ink_crispness), 3),
        "cacheHit": False,
        "sourceCount": len(enabled),
        "totalCount": len(seq_entries),
        "frames": seq_entries,
    }
    json.dump(manifest, open(manifest_path, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    return manifest


def ensure_action_smooth_rife(
    root_dir: str,
    char_id: str,
    action_id: str,
    factor: int = 4,
    model_name: str = "rife-anime",
    ink_crispness: float = 0.45,
) -> dict:
    """Convenience helper to build/refresh RIFE 2x/4x smooth cache for an action (~14+ fps)."""
    adir = os.path.join(root_dir, "library", char_id, "actions", action_id)
    aj = os.path.join(adir, "action.json")
    if not os.path.exists(aj):
        raise FileNotFoundError(f"Action not found: {aj}")
    action = json.load(open(aj, encoding="utf-8"))
    with heavy_compute_guard("rife_interpolate", studio="celstudio"):
        return build_interpolated_sequence(
            root_dir=root_dir,
            action_dir=adir,
            action=action,
            factor=factor,
            model_name=model_name,
            ink_crispness=ink_crispness,
        )
