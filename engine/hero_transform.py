"""CelStudio Pluggable Hero Image Transform Pipeline (local-first + Flow/Gemini adapters).

Enables genuine element, prop, lighting, and background transformations on selected
hero images (e.g. Wu-Tang smoke/dojo lighting, Cardi B surreal pop worlds, AI rotoscope)
behind a clean provider interface with SHA-256 disk caching, budget caps, subject
preservation, and transparent local fallback provenance.
"""

from __future__ import annotations

import abc
import base64
import hashlib
import io
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from engine.materials import apply_material_stack, render_graphic_backdrop
from engine.mixed_media import match_layer_lighting
from engine.sketch_fusion import get_watercolor_bleed_noise
from engine.studio_fabric import atomic_write_json, evict_lru_dir_cache
from engine.subject_planes import extract_subject_planes

TRANSFORM_CACHE_VERSION = "hero_transform/1.0"
DEFAULT_TRANSFORM_CACHE_MAX_BYTES = 512 * 1024 * 1024


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class ImageTransformProvider(abc.ABC):
    """Abstract interface for pluggable hero image content/style transformation providers."""

    name: str = "base"

    @abc.abstractmethod
    def is_available(self) -> bool:
        """Return True if this provider is configured and runnable in the current environment."""

    @abc.abstractmethod
    def transform(
        self,
        src_path: Path,
        out_path: Path,
        prompt: str,
        *,
        preserve_subject: bool = True,
        params: dict[str, Any] | None = None,
        root: Path | None = None,
    ) -> dict[str, Any]:
        """Transform `src_path` into `out_path` and return provenance metadata."""


class LocalProceduralProvider(ImageTransformProvider):
    """0-cost offline local provider using Apple Vision subject planes + procedural atmosphere/worlds."""

    name = "local"

    def is_available(self) -> bool:
        return True

    def transform(
        self,
        src_path: Path,
        out_path: Path,
        prompt: str,
        *,
        preserve_subject: bool = True,
        params: dict[str, Any] | None = None,
        root: Path | None = None,
    ) -> dict[str, Any]:
        p_low = str(prompt or "").lower()
        cfg = dict(params or {})
        out_path.parent.mkdir(parents=True, exist_ok=True)

        planes = extract_subject_planes(src_path, root=root, mode="person", enable_depth=False)
        with Image.open(planes["platePath"]) as pim:
            plate = pim.convert("RGBA")
        with Image.open(planes["fgCutoutPath"]) as fim:
            fg = fim.convert("RGBA")
        w, h = plate.size

        mode = str(cfg.get("local_mode") or "").strip().lower()
        if not mode:
            if any(k in p_low for k in ("smoke", "røg", "fog", "dojo", "wu-tang", "noir", "dramatic", "dark")):
                mode = "smoke_lighting"
            elif any(k in p_low for k in ("sketch", "pencil", "rotoscope", "blyant", "skitse")):
                mode = "sketch_hybrid"
            else:
                mode = "cutout_world"

        if mode == "sketch_hybrid":
            bg_out = plate
            fg_out = apply_material_stack(fg, [{"op": "pencil_sketch", "ink_strength": 1.25, "hatch": 0.72}])
            comp = bg_out.copy()
            comp.alpha_composite(fg_out)
        elif mode == "smoke_lighting":
            # Dramatic dark cinema contrast + multi-octave layered smoke haze behind & lightly in front of subject
            bg_dark = ImageEnhance.Brightness(plate.convert("RGB")).enhance(0.62)
            bg_dark = ImageEnhance.Contrast(bg_dark).enhance(1.28).convert("RGBA")
            n1 = get_watercolor_bleed_noise(w, h, seed=int(cfg.get("seed", 93)))
            n2 = get_watercolor_bleed_noise(w, h, seed=int(cfg.get("seed", 93)) + 41)
            yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
            # Smoke rises thicker from bottom half with soft volumetric wisps
            smoke_density = np.clip((n1 * 0.65 + n2 * 0.35 - 0.28) * 1.65 * (0.35 + 0.85 * yy), 0.0, 0.88)
            smoke_col = np.array(cfg.get("smoke_color") or [210, 205, 195], dtype=np.float32)
            bg_smoke_a = np.clip(smoke_density * 215.0, 0, 215).astype(np.uint8)
            bg_smoke = Image.fromarray(
                np.dstack([np.broadcast_to(smoke_col[None, None, :], (h, w, 3)).astype(np.uint8), bg_smoke_a]),
                mode="RGBA",
            )
            comp = bg_dark.copy()
            comp.alpha_composite(bg_smoke)
            fg_lit = match_layer_lighting(fg, comp, (w * 0.5, h * 0.5), {"strength": 0.45, "blackMatch": 0.50})
            comp.alpha_composite(fg_lit)
            # Subtle foreground smoke veil
            fg_smoke_a = np.clip(smoke_density * 72.0, 0, 72).astype(np.uint8)
            fg_smoke = Image.fromarray(
                np.dstack([np.broadcast_to(smoke_col[None, None, :], (h, w, 3)).astype(np.uint8), fg_smoke_a]),
                mode="RGBA",
            )
            comp.alpha_composite(fg_smoke)
        else:
            # "cutout_world": Replace background with surreal graphic/pop studio world behind crisp subject cutout
            colors = cfg.get("colors") or ["#FF2E93", "#FFD84D", "#00E5FF", "#6B2BFF"]
            bg_world = render_graphic_backdrop(
                w, h, mode=str(cfg.get("backdrop_mode", "sunburst")), colors=colors, t_ms=0.0, cycle_on_beat=False
            )
            comp = bg_world.copy()
            if cfg.get("sticker_outline", True):
                fg_styled = apply_material_stack(
                    fg,
                    [{"op": "cutout_sticker", "stroke_px": int(cfg.get("stroke_px", 10)), "stroke_color": cfg.get("stroke_color", "#FFFFFF")}],
                )
            else:
                fg_styled = fg
            comp.alpha_composite(fg_styled)

        comp.convert("RGB").save(out_path, format="PNG")
        return {
            "provider": self.name,
            "localMode": mode,
            "segmentBackend": planes.get("segmentBackend"),
            "preserveSubject": bool(preserve_subject),
        }


class FlowBridgeProvider(ImageTransformProvider):
    """Google Flow / Nano Banana bridge adapter (0 cash via Flow credits).

    Accepts pre-rendered Flow assets (`params.external_output_path`) or emits a structured
    bridge manifest so an orchestrating agent can invoke the `flow` MCP tool and re-run.
    """

    name = "flow"

    def is_available(self) -> bool:
        return True

    def transform(
        self,
        src_path: Path,
        out_path: Path,
        prompt: str,
        *,
        preserve_subject: bool = True,
        params: dict[str, Any] | None = None,
        root: Path | None = None,
    ) -> dict[str, Any]:
        cfg = dict(params or {})
        ext_p = cfg.get("external_output_path")
        if ext_p and Path(str(ext_p)).is_file():
            with Image.open(str(ext_p)) as im:
                gen = ImageOps.exif_transpose(im).convert("RGBA")
            if preserve_subject:
                planes = extract_subject_planes(src_path, root=root, mode="person", enable_depth=False)
                with Image.open(planes["fgCutoutPath"]) as fim:
                    fg = fim.convert("RGBA")
                if gen.size != fg.size:
                    gen = ImageOps.fit(gen, fg.size, method=Image.Resampling.LANCZOS)
                fg_m = match_layer_lighting(fg, gen, (fg.size[0] * 0.5, fg.size[1] * 0.5), {"strength": 0.35})
                gen.alpha_composite(fg_m)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            gen.convert("RGB").save(out_path, format="PNG")
            return {
                "provider": self.name,
                "externalSource": str(Path(str(ext_p)).resolve()),
                "preserveSubject": bool(preserve_subject),
                "isFallback": False,
            }

        # Emit bridge request manifest for orchestrator agent, then transparently fall back locally
        bridge_req = out_path.with_suffix(".flow_request.json")
        atomic_write_json(
            bridge_req,
            {
                "bridge": "google_flow_mcp",
                "tool": "flow_edit",
                "sourceImage": str(src_path.resolve()),
                "prompt": str(prompt),
                "preserveSubject": bool(preserve_subject),
                "targetOutputPath": str(out_path.resolve()),
            },
        )
        local_meta = LocalProceduralProvider().transform(
            src_path, out_path, prompt, preserve_subject=preserve_subject, params=cfg, root=root
        )
        return {
            **local_meta,
            "requestedProvider": self.name,
            "isFallback": True,
            "pendingFlowBridgeSpec": str(bridge_req),
        }


class GeminiImageProvider(ImageTransformProvider):
    """Opt-in Gemini REST image-editing adapter (reads GEMINI_API_KEY from environment only)."""

    name = "gemini"

    def is_available(self) -> bool:
        return bool(os.environ.get("GEMINI_API_KEY", "").strip())

    def transform(
        self,
        src_path: Path,
        out_path: Path,
        prompt: str,
        *,
        preserve_subject: bool = True,
        params: dict[str, Any] | None = None,
        root: Path | None = None,
    ) -> dict[str, Any]:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY er ikke sat i miljøet.")
        cfg = dict(params or {})
        model = str(cfg.get("model") or "gemini-2.0-flash-exp-image-generation")
        img_bytes = src_path.read_bytes()
        b64_img = base64.b64encode(img_bytes).decode("ascii")
        mime = "image/png" if src_path.suffix.lower() == ".png" else "image/jpeg"

        body = {
            "contents": [
                {
                    "parts": [
                        {"text": str(prompt)},
                        {"inlineData": {"mimeType": mime, "data": b64_img}},
                    ]
                }
            ],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout_sec", 45.0))) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        gen_bytes: bytes | None = None
        for cand in data.get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    gen_bytes = base64.b64decode(inline["data"])
                    break
            if gen_bytes:
                break
        if not gen_bytes:
            raise RuntimeError("Gemini API returnerede ingen billeddata.")

        with Image.open(io.BytesIO(gen_bytes)) as gim:
            gen = gim.convert("RGBA")
        if preserve_subject:
            planes = extract_subject_planes(src_path, root=root, mode="person", enable_depth=False)
            with Image.open(planes["fgCutoutPath"]) as fim:
                fg = fim.convert("RGBA")
            if gen.size != fg.size:
                gen = ImageOps.fit(gen, fg.size, method=Image.Resampling.LANCZOS)
            fg_m = match_layer_lighting(fg, gen, (fg.size[0] * 0.5, fg.size[1] * 0.5), {"strength": 0.35})
            gen.alpha_composite(fg_m)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        gen.convert("RGB").save(out_path, format="PNG")
        return {
            "provider": self.name,
            "model": model,
            "preserveSubject": bool(preserve_subject),
            "isFallback": False,
        }


_PROVIDER_REGISTRY: dict[str, ImageTransformProvider] = {
    "local": LocalProceduralProvider(),
    "flow": FlowBridgeProvider(),
    "gemini": GeminiImageProvider(),
}


def register_hero_provider(name: str, provider: ImageTransformProvider) -> None:
    """Register a custom pluggable ImageTransformProvider at runtime."""
    _PROVIDER_REGISTRY[str(name).strip().lower()] = provider


def get_hero_provider(name: str) -> ImageTransformProvider:
    key = str(name or "auto").strip().lower()
    if key == "auto":
        # Prefer Flow bridge (0 cash) when external output is provided, else local offline fallback
        return _PROVIDER_REGISTRY["flow"]
    if key in _PROVIDER_REGISTRY:
        return _PROVIDER_REGISTRY[key]
    return _PROVIDER_REGISTRY["local"]


def transform_hero_image(
    source_image: str | Path,
    prompt: str,
    *,
    root: str | Path | None = None,
    cache_dir: str | Path | None = None,
    provider: str = "auto",
    preserve_subject: bool = True,
    params: dict[str, Any] | None = None,
    allow_fallback: bool = True,
    max_cache_bytes: int = DEFAULT_TRANSFORM_CACHE_MAX_BYTES,
) -> dict[str, Any]:
    """Transform a single hero image with SHA-256 content-addressed caching and transparent fallback."""
    src = Path(source_image).expanduser()
    if not src.is_absolute() and root is not None:
        src = Path(root) / src
    src = src.resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Hero source image not found: {src}")

    prov_name = str(provider or "auto").strip().lower()
    cfg = dict(params or {})
    src_sha = _sha256_file(src)
    ext_sig = ""
    if cfg.get("external_output_path") and Path(str(cfg["external_output_path"])).is_file():
        ext_sig = _sha256_file(Path(str(cfg["external_output_path"])))

    key_payload = json.dumps(
        {
            "v": TRANSFORM_CACHE_VERSION,
            "src_sha": src_sha,
            "ext_sha": ext_sig,
            "prompt": str(prompt or ""),
            "provider": prov_name,
            "preserve_subject": bool(preserve_subject),
            "params": cfg,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    cache_key = hashlib.sha256(key_payload).hexdigest()[:24]

    if cache_dir is not None:
        c_root = Path(cache_dir).expanduser().resolve()
    elif root is not None:
        c_root = Path(root).expanduser().resolve() / ".transform_cache"
    else:
        c_root = src.parent / ".transform_cache"

    entry_dir = c_root / cache_key
    out_png = entry_dir / "hero_transformed.png"
    meta_json = entry_dir / "meta.json"

    if out_png.is_file() and meta_json.is_file():
        try:
            cached_meta = json.loads(meta_json.read_text(encoding="utf-8"))
            if cached_meta.get("cacheKey") == cache_key:
                os.utime(entry_dir, None)
                cached_meta["cacheHit"] = True
                return cached_meta
        except Exception:
            pass

    entry_dir.mkdir(parents=True, exist_ok=True)
    prov = get_hero_provider(prov_name)
    is_fallback = False
    error_note: str | None = None

    if prov.name == "flow" and prov_name == "auto" and not cfg.get("external_output_path"):
        # Auto mode with no pre-supplied Flow image: emit flow bridge spec + run local fallback
        prov_meta = prov.transform(src, out_png, prompt, preserve_subject=preserve_subject, params=cfg, root=Path(root) if root else None)
        is_fallback = bool(prov_meta.get("isFallback", False))
    elif prov.is_available():
        try:
            prov_meta = prov.transform(src, out_png, prompt, preserve_subject=preserve_subject, params=cfg, root=Path(root) if root else None)
            is_fallback = bool(prov_meta.get("isFallback", False))
        except Exception as exc:
            if not allow_fallback or prov.name == "local":
                raise
            error_note = str(exc)
            prov_meta = _PROVIDER_REGISTRY["local"].transform(
                src, out_png, prompt, preserve_subject=preserve_subject, params=cfg, root=Path(root) if root else None
            )
            is_fallback = True
    else:
        if not allow_fallback:
            raise RuntimeError(f"Hero provider '{prov_name}' er ikke tilgængelig og fallback er slået fra.")
        error_note = f"Provider '{prov_name}' unavailable"
        prov_meta = _PROVIDER_REGISTRY["local"].transform(
            src, out_png, prompt, preserve_subject=preserve_subject, params=cfg, root=Path(root) if root else None
        )
        is_fallback = True

    meta = {
        "ok": True,
        "cacheKey": cache_key,
        "cacheHit": False,
        "sourcePath": str(src),
        "sourceSha256": src_sha,
        "outputPath": str(out_png),
        "prompt": str(prompt or ""),
        "requestedProvider": prov_name,
        "actualProvider": str(prov_meta.get("provider", prov.name)),
        "isFallback": is_fallback,
        "fallbackReason": error_note,
        "details": prov_meta,
    }
    atomic_write_json(meta_json, meta)
    if max_cache_bytes > 0:
        evict_lru_dir_cache(c_root, max_cache_bytes)
    return meta


def resolve_hero_transforms(
    specs: list[dict[str, Any]],
    *,
    root: str | Path | None = None,
    cache_dir: str | Path | None = None,
    max_transforms: int = 6,
) -> dict[str, Any]:
    """Resolve a bounded list of hero_transform specs from direction.json with budget enforcement."""
    if len(specs) > int(max_transforms):
        raise ValueError(
            f"Antal hero_transforms ({len(specs)}) overstiger tilladt budget ({max_transforms})."
        )
    results: list[dict[str, Any]] = []
    for i, sp in enumerate(specs):
        hid = str(sp.get("id") or f"hero_{i + 1:02d}")
        res = transform_hero_image(
            sp["source_image"],
            str(sp.get("prompt") or ""),
            root=root,
            cache_dir=cache_dir,
            provider=str(sp.get("provider") or "auto"),
            preserve_subject=bool(sp.get("preserve_subject", True)),
            params=sp.get("params") if isinstance(sp.get("params"), dict) else None,
            allow_fallback=str(sp.get("fallback") or "local").lower() != "none",
        )
        res["id"] = hid
        results.append(res)
    return {"ok": True, "count": len(results), "results": results}
