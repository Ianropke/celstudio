"""CelStudio v10.0 Agentic Comics Exporters: O(1) Streaming PDF, CBZ, PNG & CutStudio BridgeSpan/1.0."""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from engine.comic_book import (
    DEFAULT_MAX_COMIC_CACHE_MB,
    compose_comic_page,
    draw_panel_lettering,
    load_comic_book,
    render_panel_artwork,
    resolve_page_dimensions,
    resolve_panel_pixel_rects,
)
from engine.comic_qa import validate_comic_book
from engine.spiderverse import PALETTE
from engine.studio_fabric import (
    BridgeSpanStore,
    StudioLibrary,
    sha256_file,
    slugify_id,
    utc_now_iso,
    validate_fps,
)

EXPORT_ASPECT_PRESETS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "4:5": (1080, 1350),
    "1:1": (1080, 1080),
    "16:9": (1280, 720),
}


# ---------- O(1) RAM Streaming Multi-Page PDF Writer (Pure Stdlib + JPEG XObjects) ----------

class StreamingComicPdfWriter:
    """Incremental PDF 1.4 writer holding at most 1 page in memory at any moment."""

    def __init__(self, out_path: str | Path) -> None:
        self.out_path = Path(out_path).resolve()
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self.tmp_path = self.out_path.with_name(f".{self.out_path.name}.{os.getpid()}.pdf.tmp")
        self._fh = open(self.tmp_path, "wb")
        self._fh.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        # Reserve object IDs 1 (/Catalog) and 2 (/Pages); written in finish()
        self._offsets: dict[int, int] = {}
        self._next_obj_id = 3
        self._page_ids: list[int] = []
        self._closed = False

    def _alloc_id(self) -> int:
        oid = self._next_obj_id
        self._next_obj_id += 1
        return oid

    def _write_obj(self, obj_id: int, body: bytes) -> None:
        self._offsets[obj_id] = self._fh.tell()
        self._fh.write(f"{obj_id} 0 obj\n".encode("ascii"))
        self._fh.write(body)
        if not body.endswith(b"\n"):
            self._fh.write(b"\n")
        self._fh.write(b"endobj\n")

    def add_page_image(
        self,
        img: Image.Image,
        *,
        dpi: float = 300.0,
        jpeg_quality: int = 92,
    ) -> dict[str, Any]:
        """Stream a single RGB page image directly to disk and release temporary buffers."""
        if self._closed:
            raise RuntimeError("StreamingComicPdfWriter already finalized.")
        rgb = img if img.mode == "RGB" else img.convert("RGB")
        px_w, px_h = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=int(jpeg_quality), optimize=True)
        if rgb is not img:
            rgb.close()
        jpg_bytes = buf.getvalue()
        buf.close()

        eff_dpi = max(72.0, float(dpi))
        pt_w = round(px_w * 72.0 / eff_dpi, 2)
        pt_h = round(px_h * 72.0 / eff_dpi, 2)

        img_id = self._alloc_id()
        img_header = (
            f"<< /Type /XObject /Subtype /Image /Width {px_w} /Height {px_h} "
            f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
            f"/Length {len(jpg_bytes)} >>\nstream\n"
        ).encode("ascii")
        self._write_obj(img_id, img_header + jpg_bytes + b"\nendstream")
        del jpg_bytes

        stream_cmd = f"q {pt_w:.2f} 0 0 {pt_h:.2f} 0 0 cm /Im0 Do Q\n".encode("ascii")
        content_id = self._alloc_id()
        content_body = (
            f"<< /Length {len(stream_cmd)} >>\nstream\n".encode("ascii")
            + stream_cmd
            + b"endstream"
        )
        self._write_obj(content_id, content_body)

        page_id = self._alloc_id()
        page_body = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pt_w:.2f} {pt_h:.2f}] "
            f"/Resources << /XObject << /Im0 {img_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        self._write_obj(page_id, page_body)
        self._page_ids.append(page_id)

        return {"pageObjId": page_id, "widthPt": pt_w, "heightPt": pt_h, "widthPx": px_w, "heightPx": px_h}

    def finish(self) -> Path:
        if self._closed:
            return self.out_path
        try:
            catalog_body = b"<< /Type /Catalog /Pages 2 0 R >>"
            self._write_obj(1, catalog_body)
            kids = " ".join(f"{pid} 0 R" for pid in self._page_ids)
            pages_body = f"<< /Type /Pages /Kids [{kids}] /Count {len(self._page_ids)} >>".encode("ascii")
            self._write_obj(2, pages_body)

            total_objs = self._next_obj_id
            xref_pos = self._fh.tell()
            self._fh.write(f"xref\n0 {total_objs}\n".encode("ascii"))
            self._fh.write(b"0000000000 65535 f \n")
            for oid in range(1, total_objs):
                off = self._offsets[oid]
                self._fh.write(f"{off:010d} 00000 n \n".encode("ascii"))

            trailer = (
                f"trailer\n<< /Size {total_objs} /Root 1 0 R >>\n"
                f"startxref\n{xref_pos}\n%%EOF\n"
            ).encode("ascii")
            self._fh.write(trailer)
            self._fh.flush()
            self._fh.close()
            self._closed = True
            os.replace(self.tmp_path, self.out_path)
            return self.out_path
        except Exception:
            try:
                self._fh.close()
            except Exception:
                pass
            if self.tmp_path.exists():
                try:
                    self.tmp_path.unlink()
                except OSError:
                    pass
            raise

    def __enter__(self) -> "StreamingComicPdfWriter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None and not self._closed:
            self.finish()
        elif not self._closed:
            try:
                self._fh.close()
            except Exception:
                pass
            if self.tmp_path.exists():
                try:
                    self.tmp_path.unlink()
                except OSError:
                    pass


def _select_pages(book: dict[str, Any], page_ids: list[str] | None = None) -> list[dict[str, Any]]:
    all_pages = list(book.get("pages") or [])
    if not all_pages:
        raise ValueError(f"Comic book '{book.get('id')}' has 0 pages to export.")
    if not page_ids:
        return all_pages
    wanted = set(page_ids)
    selected = [pg for pg in all_pages if pg.get("id") in wanted]
    if not selected:
        raise KeyError(f"None of requested pageIds {sorted(wanted)} exist in '{book.get('id')}'.")
    return selected


def _assert_qa_before_export(
    root: str | Path,
    book_id: str,
    *,
    enforce_qa: bool,
    library_root: str | Path | None,
) -> dict[str, Any] | None:
    if not enforce_qa:
        return None
    qa = validate_comic_book(root, book_id, library_root=library_root)
    if not qa["ok"]:
        raise ValueError(f"Comic QA failed for '{book_id}': {json.dumps(qa['issues'], ensure_ascii=False)}")
    return qa


def export_comic_pngs(
    root: str | Path,
    book_id: str,
    *,
    out_dir: str | Path | None = None,
    page_ids: list[str] | None = None,
    enforce_qa: bool = True,
    library_root: str | Path | None = None,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
) -> dict[str, Any]:
    """Export one PNG per comic page, composing and releasing each page sequentially."""
    book = load_comic_book(root, book_id)
    qa = _assert_qa_before_export(root, book["id"], enforce_qa=enforce_qa, library_root=library_root)
    pages = _select_pages(book, page_ids)

    dest_dir = (
        Path(out_dir).resolve()
        if out_dir
        else Path(root).resolve() / "exports" / "comics" / book["id"] / "pages"
    )
    dest_dir.mkdir(parents=True, exist_ok=True)

    stats: dict[str, Any] = {"artworkRendered": 0, "artworkCacheHits": 0, "panelHashes": {}}
    exported: list[str] = []
    for idx, pg in enumerate(pages, start=1):
        img, _ = compose_comic_page(
            root, book, pg["id"], library_root=library_root, max_cache_mb=max_cache_mb, stats=stats
        )
        out_p = dest_dir / f"page_{idx:03d}_{slugify_id(pg['id'])}.png"
        tmp_p = out_p.with_name(f".{out_p.name}.{os.getpid()}.tmp")
        img.save(tmp_p, format="PNG", dpi=(book.get("dpi", 150), book.get("dpi", 150)))
        img.close()
        os.replace(tmp_p, out_p)
        exported.append(str(out_p))

    return {
        "ok": True,
        "format": "png",
        "bookId": book["id"],
        "outDir": str(dest_dir),
        "pages": exported,
        "pageCount": len(exported),
        "qa": qa,
        "cacheStats": stats,
    }


def export_comic_pdf(
    root: str | Path,
    book_id: str,
    *,
    out_path: str | Path | None = None,
    page_ids: list[str] | None = None,
    enforce_qa: bool = True,
    jpeg_quality: int = 92,
    library_root: str | Path | None = None,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
) -> dict[str, Any]:
    """Export multi-page print-ready PDF strictly in O(1 page) RAM via StreamingComicPdfWriter."""
    book = load_comic_book(root, book_id)
    qa = _assert_qa_before_export(root, book["id"], enforce_qa=enforce_qa, library_root=library_root)
    pages = _select_pages(book, page_ids)

    dest = (
        Path(out_path).resolve()
        if out_path
        else Path(root).resolve() / "exports" / "comics" / f"{book['id']}.pdf"
    )
    stats: dict[str, Any] = {"artworkRendered": 0, "artworkCacheHits": 0, "panelHashes": {}}
    page_metas: list[dict[str, Any]] = []

    with StreamingComicPdfWriter(dest) as writer:
        for pg in pages:
            _, _, dpi = resolve_page_dimensions(book, pg)
            img, _ = compose_comic_page(
                root, book, pg["id"], library_root=library_root, max_cache_mb=max_cache_mb, stats=stats
            )
            meta = writer.add_page_image(img, dpi=float(dpi), jpeg_quality=jpeg_quality)
            img.close()
            del img
            page_metas.append({"pageId": pg["id"], **meta})

    return {
        "ok": True,
        "format": "pdf",
        "bookId": book["id"],
        "pdfPath": str(dest),
        "pageCount": len(page_metas),
        "sizeBytes": dest.stat().st_size,
        "streamingO1Ram": True,
        "pages": page_metas,
        "qa": qa,
        "cacheStats": stats,
    }


def _build_comic_info_xml(book: dict[str, Any], page_count: int) -> bytes:
    root_el = ET.Element("ComicInfo")
    ET.SubElement(root_el, "Title").text = str(book.get("title") or book["id"])
    ET.SubElement(root_el, "Series").text = "CelStudio Agentic Comics"
    ET.SubElement(root_el, "Writer").text = "CelStudio v10.0"
    ET.SubElement(root_el, "PageCount").text = str(int(page_count))
    ET.SubElement(root_el, "LanguageISO").text = "en"
    notes = f"bookId={book['id']}; style={book.get('stylePreset', 'style_atome')}"
    ET.SubElement(root_el, "Notes").text = notes
    pages_el = ET.SubElement(root_el, "Pages")
    for idx in range(page_count):
        p_el = ET.SubElement(pages_el, "Page")
        p_el.set("Image", str(idx))
        if idx == 0:
            p_el.set("Type", "FrontCover")
    return ET.tostring(root_el, encoding="utf-8", xml_declaration=True)


def export_comic_cbz(
    root: str | Path,
    book_id: str,
    *,
    out_path: str | Path | None = None,
    page_ids: list[str] | None = None,
    enforce_qa: bool = True,
    library_root: str | Path | None = None,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
) -> dict[str, Any]:
    """Export standard CBZ comic archive with ComicInfo.xml and sequential page PNGs (1 page in RAM at a time)."""
    book = load_comic_book(root, book_id)
    qa = _assert_qa_before_export(root, book["id"], enforce_qa=enforce_qa, library_root=library_root)
    pages = _select_pages(book, page_ids)

    dest = (
        Path(out_path).resolve()
        if out_path
        else Path(root).resolve() / "exports" / "comics" / f"{book['id']}.cbz"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_cbz = dest.with_name(f".{dest.name}.{os.getpid()}.cbz.tmp")

    stats: dict[str, Any] = {"artworkRendered": 0, "artworkCacheHits": 0, "panelHashes": {}}
    entries: list[str] = []
    with zipfile.ZipFile(tmp_cbz, mode="w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("ComicInfo.xml", _build_comic_info_xml(book, len(pages)))
        for idx, pg in enumerate(pages, start=1):
            img, _ = compose_comic_page(
                root, book, pg["id"], library_root=library_root, max_cache_mb=max_cache_mb, stats=stats
            )
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            img.close()
            del img
            arcname = f"page_{idx:03d}.png"
            zf.writestr(arcname, buf.getvalue())
            buf.close()
            entries.append(arcname)

    os.replace(tmp_cbz, dest)
    return {
        "ok": True,
        "format": "cbz",
        "bookId": book["id"],
        "cbzPath": str(dest),
        "pageCount": len(entries),
        "entries": ["ComicInfo.xml", *entries],
        "sizeBytes": dest.stat().st_size,
        "qa": qa,
        "cacheStats": stats,
    }


# ---------- Motion-Comic BridgeSpan/1.0 Export ----------

def _has_videotoolbox() -> bool:
    try:
        proc = subprocess.run(["ffmpeg", "-encoders"], capture_output=True, text=True, timeout=5)
        return "h264_videotoolbox" in proc.stdout
    except Exception:
        return False


def _probe_mp4_full(mp4_path: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate:format=duration",
            "-of", "json", mp4_path,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    vstream = next((s for s in streams if s.get("codec_type") == "video"), {})
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    r_rate = vstream.get("r_frame_rate") or vstream.get("avg_frame_rate") or "30/1"
    if "/" in str(r_rate):
        num, den = str(r_rate).split("/", 1)
        fps_val = float(num) / max(1.0, float(den))
    else:
        fps_val = float(r_rate)
    return {
        "width": int(vstream.get("width") or 0),
        "height": int(vstream.get("height") or 0),
        "fps": round(fps_val, 3),
        "durationMs": int(round(float(fmt.get("duration") or 0.0) * 1000)),
        "hasAudioTrack": astream is not None,
        "audioCodec": (astream or {}).get("codec_name"),
    }


def _render_motion_panel_stage(
    art_rgb: Image.Image,
    lettering: dict[str, Any],
    stage_w: int,
    stage_h: int,
    zoom_factor: float,
    paper_color: tuple[int, int, int],
) -> bytes:
    """Render 1 motion-comic frame cleanly with Ken Burns artwork zoom and separated lettering."""
    pad = max(14, int(round(min(stage_w, stage_h) * 0.03)))
    max_w = max(64, stage_w - 2 * pad)
    max_h = max(64, stage_h - 2 * pad)

    aw, ah = art_rgb.size
    fit_scale = min(max_w / max(1, aw), max_h / max(1, ah))
    fw = max(64, int(round(aw * fit_scale)))
    fh = max(64, int(round(ah * fit_scale)))

    # Apply Ken Burns zoom strictly to artwork inside panel viewport before drawing lettering
    if abs(zoom_factor - 1.0) > 1e-3:
        # Crop centered inside original artwork resolution for crisp edges
        cw = max(16, int(round(aw / zoom_factor)))
        ch = max(16, int(round(ah / zoom_factor)))
        cx0 = max(0, (aw - cw) // 2)
        cy0 = max(0, (ah - ch) // 2)
        zoomed_art = art_rgb.crop((cx0, cy0, cx0 + cw, cy0 + ch)).resize((fw, fh), Image.Resampling.BILINEAR)
    else:
        zoomed_art = art_rgb.resize((fw, fh), Image.Resampling.BILINEAR)

    panel_frame = draw_panel_lettering(zoomed_art, lettering)
    if panel_frame is not zoomed_art:
        zoomed_art.close()

    stage = Image.new("RGB", (stage_w, stage_h), paper_color)
    px = (stage_w - fw) // 2
    py = (stage_h - fh) // 2
    stage.paste(panel_frame, (px, py))
    panel_frame.close()
    d = ImageDraw.Draw(stage)
    d.rectangle((px, py, px + fw - 1, py + fh - 1), outline=PALETTE["ink"], width=max(2, int(round(min(stage_w, stage_h) * 0.005))))
    raw = stage.tobytes()
    stage.close()
    return raw


def export_comic_bridge_span(
    root: str | Path,
    book_id: str,
    *,
    span_id: str | None = None,
    page_ids: list[str] | None = None,
    panel_ids: list[str] | None = None,
    fps: int | None = None,
    aspect: str | None = None,
    sec_per_panel: float = 2.0,
    take: str = "A",
    enforce_qa: bool = True,
    strip_audio: bool = False,
    audio_start_offset_ms: int = 0,
    silent_tail_ms: int = 0,
    hw_accel: bool = True,
    library_root: str | Path | None = None,
    max_cache_mb: int = DEFAULT_MAX_COMIC_CACHE_MB,
    allow_fps_override: bool = False,
) -> dict[str, Any]:
    """Export comic panels as a motion-comic MP4 + bridge_span/1.0 manifest (new or existing span_id)."""
    book = load_comic_book(root, book_id)
    qa = _assert_qa_before_export(root, book["id"], enforce_qa=enforce_qa, library_root=library_root)
    pages = _select_pages(book, page_ids)

    bstore = BridgeSpanStore(library_root)
    lib = bstore.library
    existing_manifest: dict[str, Any] | None = None
    if span_id and bstore.span_path(span_id).exists():
        existing_manifest = bstore.load_span(span_id)

    if existing_manifest is not None:
        spec = existing_manifest.get("spec") or {}
        spec_fps = validate_fps(spec.get("fps"), default=30)
        if fps is not None:
            req_fps = validate_fps(fps)
            if req_fps != spec_fps and not allow_fps_override:
                raise ValueError(
                    f"FPS mismatch against existing BridgeSpan '{span_id}': requested {req_fps} fps, span expects {spec_fps} fps."
                )
            eff_fps = req_fps
        else:
            eff_fps = spec_fps
        eff_aspect = str(aspect or spec.get("aspectRatio") or "9:16")
        default_w, default_h = EXPORT_ASPECT_PRESETS.get(eff_aspect, (1080, 1920))
        out_w = int(spec.get("width") or default_w)
        out_h = int(spec.get("height") or default_h)
    else:
        eff_fps = validate_fps(fps, default=30)
        eff_aspect = str(aspect or "9:16")
        if eff_aspect not in EXPORT_ASPECT_PRESETS:
            eff_aspect = "9:16"
        out_w, out_h = EXPORT_ASPECT_PRESETS[eff_aspect]

    # Collect target panels sequentially
    wanted_panels = set(panel_ids) if panel_ids else None
    selected_panels: list[tuple[dict[str, Any], dict[str, Any], int, int]] = []
    for pg in pages:
        page_w, page_h, _ = resolve_page_dimensions(book, pg)
        for pnl, (x0, y0, x1, y1) in resolve_panel_pixel_rects(book, pg, page_w, page_h):
            if wanted_panels and pnl.get("id") not in wanted_panels:
                continue
            selected_panels.append((pg, pnl, x1 - x0, y1 - y0))

    if not selected_panels:
        raise ValueError(f"No panels matched selection in comic book '{book['id']}'.")

    per_panel_s = max(0.4, float(sec_per_panel))
    tail_s = max(0.0, float(silent_tail_ms) / 1000.0)
    frames_per_panel = max(2, int(round(per_panel_s * eff_fps)))
    tail_frames = int(round(tail_s * eff_fps))
    total_video_frames = frames_per_panel * len(selected_panels) + tail_frames
    total_sec = total_video_frames / float(eff_fps)

    target_sid = slugify_id(span_id or f"comic_{book['id']}_{int(time.time())}")
    take_tag = str(take or "A").strip()[:8] or "A"
    bridges_dir = Path(root).resolve() / "exports" / "bridges"
    bridges_dir.mkdir(parents=True, exist_ok=True)
    ver_num = 1
    while (bridges_dir / f"{target_sid}_take_{take_tag}_v{ver_num}.mp4").exists():
        ver_num += 1
    out_mp4 = bridges_dir / f"{target_sid}_take_{take_tag}_v{ver_num}.mp4"
    tmp_mp4 = out_mp4.with_name(f".{out_mp4.name}.{os.getpid()}.tmp.mp4")

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{out_w}x{out_h}", "-r", str(eff_fps), "-i", "pipe:0",
    ]
    silent_audio_track = not bool(strip_audio)
    if strip_audio:
        cmd += ["-an"]
    else:
        cmd += [
            "-f", "lavfi", "-t", f"{total_sec:.3f}", "-i", "anullsrc=r=44100:cl=stereo",
            "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest",
        ]

    use_vt = bool(hw_accel and _has_videotoolbox())
    if use_vt:
        cmd += [
            "-c:v", "h264_videotoolbox", "-b:v", "8M", "-maxrate", "14M", "-allow_sw", "1",
            "-pix_fmt", "yuv420p", "-r", str(eff_fps), "-movflags", "+faststart", str(tmp_mp4),
        ]
    else:
        cmd += [
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(eff_fps), "-movflags", "+faststart", str(tmp_mp4),
        ]

    cache_stats: dict[str, Any] = {"artworkRendered": 0, "artworkCacheHits": 0, "panelHashes": {}}
    paper_rgb = (251, 248, 241)

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        last_frame_bytes: bytes | None = None
        for _, pnl, pw, ph in selected_panels:
            art_img, _, _ = render_panel_artwork(
                root, book, pnl, pw, ph, library=lib, max_cache_mb=max_cache_mb, stats=cache_stats
            )
            lettering = pnl.get("lettering") or {}
            try:
                for fi in range(frames_per_panel):
                    u = fi / max(1, frames_per_panel - 1)
                    ease = 0.5 - 0.5 * math.cos(math.pi * u)
                    zoom = 1.0 + 0.045 * ease
                    frame_bytes = _render_motion_panel_stage(
                        art_img, lettering, out_w, out_h, zoom, paper_rgb
                    )
                    proc.stdin.write(frame_bytes)
                    last_frame_bytes = frame_bytes
            finally:
                art_img.close()

        if tail_frames > 0 and last_frame_bytes is not None:
            for _ in range(tail_frames):
                proc.stdin.write(last_frame_bytes)

        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", "ignore") if proc.stderr else ""
        rc = proc.wait(timeout=180)
        if rc != 0 or not tmp_mp4.exists():
            raise RuntimeError(f"ffmpeg motion-comic export failed (exit {rc}): {stderr[-300:]}")
        os.replace(tmp_mp4, out_mp4)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        raise

    probed = _probe_mp4_full(str(out_mp4))
    render_sha = sha256_file(out_mp4)
    delivery = {
        "renderPath": str(out_mp4),
        "renderSha256": render_sha,
        "take": take_tag,
        "version": ver_num,
        "fps": probed.get("fps") or eff_fps,
        "width": probed.get("width") or out_w,
        "height": probed.get("height") or out_h,
        "durationMs": probed.get("durationMs") or int(round(total_sec * 1000)),
        "panelCount": len(selected_panels),
        "hasAudioTrack": bool(probed.get("hasAudioTrack")),
        "silentAudioTrack": silent_audio_track,
        "audioStartOffsetMs": int(audio_start_offset_ms or 0),
        "silentTailMs": int(silent_tail_ms or 0),
        "qaPassed": bool(qa["ok"]) if qa else True,
        "completedAt": utc_now_iso(),
    }

    if existing_manifest is not None:
        manifest = existing_manifest
        manifest.setdefault("target", {}).update(
            {
                "studio": "celstudio",
                "mode": "comic_book",
                "bookId": book["id"],
                "activeTake": take_tag,
            }
        )
    else:
        manifest = bstore.create_span(
            source={
                "studio": "celstudio",
                "mode": "comic_book",
                "bookId": book["id"],
                "pageIds": [p["id"] for p in pages],
                "panelIds": [pnl["id"] for _, pnl, _, _ in selected_panels],
            },
            spec={
                "fps": eff_fps,
                "width": out_w,
                "height": out_h,
                "aspectRatio": eff_aspect,
            },
            span_id=target_sid,
            target={
                "studio": "celstudio",
                "mode": "comic_book",
                "bookId": book["id"],
                "activeTake": take_tag,
            },
        )

    manifest["delivery"] = delivery
    manifest["status"] = "rendered"
    bstore.append_history(
        manifest,
        "rendered",
        {
            "studio": "celstudio",
            "mode": "comic_book",
            "bookId": book["id"],
            "take": take_tag,
            "version": ver_num,
            "fps": eff_fps,
            "renderPath": str(out_mp4),
            "renderSha256": render_sha,
        },
    )
    manifest_path = bstore.save_span(manifest)

    return {
        "ok": True,
        "format": "bridge_span",
        "bookId": book["id"],
        "spanId": manifest["spanId"],
        "existingSpanUpdated": existing_manifest is not None,
        "manifestPath": str(manifest_path),
        "renderPath": str(out_mp4),
        "renderSha256": render_sha,
        "fps": eff_fps,
        "probed": probed,
        "delivery": delivery,
        "encoder": "h264_videotoolbox" if use_vt else "libx264",
        "qa": qa,
        "cacheStats": cache_stats,
    }
