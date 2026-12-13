"""CelStudio v9.0 Metal / CoreImage GPU Compositor Daemon Client."""

import atexit
import json
import os
import struct
import subprocess
import sys
import threading
import time
import numpy as np
from PIL import Image

ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_METAL_INFO_CACHE: dict | None = None


def ensure_metal_binary(root: str | None = None) -> str | None:
    """Return compiled bin/metal_compositor path, compiling scripts/metal_compositor.swift on macOS if missing/stale."""
    bases = [root, ENGINE_ROOT] if root else [ENGINE_ROOT]
    for b in bases:
        if not b:
            continue
        bin_p = os.path.join(b, "bin", "metal_compositor")
        swift_p = os.path.join(b, "scripts", "metal_compositor.swift")
        if os.path.exists(bin_p) and os.access(bin_p, os.X_OK):
            if not os.path.exists(swift_p) or os.path.getmtime(bin_p) >= os.path.getmtime(swift_p):
                return bin_p
    if sys.platform != "darwin":
        return None
    for b in bases:
        if not b:
            continue
        swift_p = os.path.join(b, "scripts", "metal_compositor.swift")
        if os.path.exists(swift_p):
            bin_p = os.path.join(b, "bin", "metal_compositor")
            os.makedirs(os.path.dirname(bin_p), exist_ok=True)
            proc = subprocess.run(
                [
                    "swiftc", "-O", swift_p, "-o", bin_p,
                    "-framework", "Metal", "-framework", "CoreImage", "-framework", "AppKit",
                ],
                capture_output=True, text=True, timeout=120,
            )
            if proc.returncode == 0 and os.path.exists(bin_p):
                os.chmod(bin_p, 0o755)
                return bin_p
    return None


def get_metal_info(root: str | None = None) -> dict:
    """Query Apple Metal GPU support via bin/metal_compositor --info (cached)."""
    global _METAL_INFO_CACHE
    if _METAL_INFO_CACHE is not None:
        return _METAL_INFO_CACHE
    bin_p = ensure_metal_binary(root)
    if not bin_p:
        _METAL_INFO_CACHE = {"ok": False, "metal": False, "device": "CPU_ONLY", "hasUnifiedMemory": False}
        return _METAL_INFO_CACHE
    try:
        proc = subprocess.run([bin_p, "--info"], capture_output=True, text=True, timeout=8)
        if proc.returncode == 0 and proc.stdout.strip():
            _METAL_INFO_CACHE = json.loads(proc.stdout.strip())
            return _METAL_INFO_CACHE
    except Exception:
        pass
    _METAL_INFO_CACHE = {"ok": False, "metal": False, "device": "ERROR", "hasUnifiedMemory": False}
    return _METAL_INFO_CACHE


def _read_exact(stream, n: int) -> bytes:
    chunks = []
    rem = n
    while rem > 0:
        b = stream.read(rem)
        if not b:
            raise EOFError(f"Expected {n} bytes from metal_compositor, EOF with {rem} left")
        chunks.append(b)
        rem -= len(b)
    return b"".join(chunks)


class MetalCompositorClient:
    """Thread-safe persistent Metal daemon client (reuses one CIContext across frames)."""

    def __init__(self, root: str | None = None):
        self.root = root
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        atexit.register(self.close)

    def _reset_if_forked(self) -> None:
        cur_pid = os.getpid()
        if cur_pid != self._pid:
            # Never touch or close parent's inherited pipe/subprocess after fork()
            self._proc = None
            self._pid = cur_pid
            self._lock = threading.Lock()

    def _ensure_proc(self) -> subprocess.Popen | None:
        self._reset_if_forked()
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        bin_p = ensure_metal_binary(self.root)
        if not bin_p:
            return None
        self._proc = subprocess.Popen(
            [bin_p, "--server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        return self._proc

    def process_postfx(
        self,
        rgba_im: Image.Image,
        params: dict,
        depth_im: Image.Image | None = None,
        paper_im: Image.Image | None = None,
    ) -> tuple[Image.Image, dict]:
        """Run batched post-FX on Metal GPU. Falls back cleanly on non-macOS or error."""
        src = rgba_im.convert("RGBA")
        w, h = src.size
        has_depth = depth_im is not None
        has_paper = paper_im is not None

        self._reset_if_forked()
        with self._lock:
            proc = self._ensure_proc()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return rgba_im, {"ok": False, "backend": "cpu_fallback"}
            try:
                hdr = json.dumps({
                    "op": "postfx",
                    "w": w,
                    "h": h,
                    "hasDepth": has_depth,
                    "hasPaper": has_paper,
                    "params": params or {},
                }).encode("utf-8")
                payload = bytearray()
                payload += struct.pack("<I", len(hdr))
                payload += hdr
                payload += src.tobytes()
                if has_depth:
                    dl = depth_im.convert("L")
                    if dl.size != (w, h):
                        dl = dl.resize((w, h), Image.Resampling.BILINEAR)
                    payload += dl.tobytes()
                if has_paper:
                    prgb = paper_im.convert("RGB")
                    if prgb.size != (w, h):
                        prgb = prgb.resize((w, h), Image.Resampling.BILINEAR)
                    payload += prgb.tobytes()

                proc.stdin.write(payload)
                proc.stdin.flush()

                slen = struct.unpack("<I", _read_exact(proc.stdout, 4))[0]
                status = json.loads(_read_exact(proc.stdout, slen).decode("utf-8"))
                out_bytes = _read_exact(proc.stdout, w * h * 4)
                out_im = Image.frombytes("RGBA", (w, h), out_bytes)
                return out_im, {**status, "backend": "metal_gpu"}
            except Exception as exc:
                self.close()
                return rgba_im, {"ok": False, "backend": "cpu_fallback", "error": str(exc)}

    def close(self) -> None:
        if os.getpid() != getattr(self, "_pid", os.getpid()):
            self._proc = None
            return
        if self._proc is not None:
            try:
                if self._proc.stdin and not self._proc.stdin.closed:
                    hdr = b'{"op":"quit"}'
                    self._proc.stdin.write(struct.pack("<I", len(hdr)) + hdr)
                    self._proc.stdin.flush()
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


_CLIENT_LOCAL = threading.local()


def get_metal_client(root: str | None = None) -> MetalCompositorClient:
    cli = getattr(_CLIENT_LOCAL, "client", None)
    cur_pid = os.getpid()
    if cli is None or cli.root != root or getattr(cli, "_pid", None) != cur_pid:
        cli = MetalCompositorClient(root=root)
        _CLIENT_LOCAL.client = cli
    return cli


def benchmark_metal_vs_cpu(root: str | None = None, width: int = 1080, height: int = 1920, frames: int = 8) -> dict:
    """Measure identical multi-FX (depthDof + paperTexture + cmykSplit + filmGrade) on Metal GPU vs CPU."""
    from engine.compositor import apply_global_film_grade
    from engine.neural_depth import apply_depth_aware_bokeh
    from engine.sketch_fusion import apply_paper_texture_overlay
    from engine.spiderverse import apply_cmyk_split

    rng = np.random.default_rng(42)
    arr = rng.integers(30, 230, size=(height, width, 4), dtype=np.uint8)
    arr[:, :, 3] = 255
    base_rgba = Image.fromarray(arr, mode="RGBA")
    depth_im = Image.fromarray(np.linspace(0, 255, height, dtype=np.uint8)[:, None].repeat(width, axis=1), mode="L")
    paper_im = Image.fromarray(rng.integers(210, 252, size=(height, width, 3), dtype=np.uint8), mode="RGB")

    # CPU timing
    t_cpu0 = time.perf_counter()
    for i in range(frames):
        im = apply_depth_aware_bokeh(base_rgba, depth_im, focus_depth=0.65, blur_radius=7.0)
        im = apply_paper_texture_overlay(im, strength=0.22, mode="multiply")
        im = apply_cmyk_split(im, offset_px=4)
        _ = apply_global_film_grade(im.convert("RGB"), float(i * 33), {"warmth": 0.14, "contrast": 1.08, "saturation": 1.12, "vignette": 0.18})
    cpu_ms = ((time.perf_counter() - t_cpu0) * 1000.0) / max(1, frames)

    # Metal GPU timing (warm up 1 frame so shader cache is excluded from per-frame average)
    client = get_metal_client(root)
    params = {
        "dofRadius": 7.0,
        "focusDepth": 0.65,
        "focusBand": 0.16,
        "paperStrength": 0.22,
        "paperMode": "multiply",
        "cmykOffset": 4,
        "warmth": 0.14,
        "contrast": 1.08,
        "saturation": 1.12,
        "vignette": 0.18,
    }
    _, warm_st = client.process_postfx(base_rgba, params, depth_im=depth_im, paper_im=paper_im)
    t_gpu0 = time.perf_counter()
    gpu_used = False
    for _ in range(frames):
        _, st = client.process_postfx(base_rgba, params, depth_im=depth_im, paper_im=paper_im)
        gpu_used = (st.get("backend") == "metal_gpu")
    gpu_ms = ((time.perf_counter() - t_gpu0) * 1000.0) / max(1, frames)

    return {
        "ok": True,
        "info": get_metal_info(root),
        "gpuActive": gpu_used and (warm_st.get("backend") == "metal_gpu"),
        "width": width,
        "height": height,
        "frames": frames,
        "cpuMsPerFrame": round(cpu_ms, 2),
        "metalMsPerFrame": round(gpu_ms, 2),
        "speedupRatio": round(cpu_ms / max(0.1, gpu_ms), 2),
    }
