#!/usr/bin/env python3
"""Resumable per-Act Metal GPU + VideoToolbox renderer and lossless assembly for Sydtyskland 2026 Final."""

import argparse
import concurrent.futures
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time

os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")

CELSTUDIO_ROOT = "/Users/ianropke/CelStudio"
FILM_ID = "sydtyskland_2026_full_v91"
FILM_DIR = os.path.join(CELSTUDIO_ROOT, "films", FILM_ID)
ACTS_CACHE_DIR = os.path.join(FILM_DIR, "acts_cache")
CUTSTUDIO_RAW_DIR = "/Users/ianropke/CutStudio/projects/sydtyskland_2026/raw"
FULL_OUT_MP4 = os.path.join(CELSTUDIO_ROOT, "exports", "sydtyskland_2026_full_v91_final.mp4")
FULL_MUTED_MP4 = os.path.join(CELSTUDIO_ROOT, "exports", "sydtyskland_2026_full_v91_final_muted_ig.mp4")

sys.path.insert(0, CELSTUDIO_ROOT)
from engine.audio_mix import build_film_audio_mix
from engine.preview import (
    SceneRenderer,
    _extract_video_frames,
    _has_videotoolbox,
    _render_film_chunk_worker,
    _resolve_asset_path,
    resolve_scene_take,
)


def _load_film_and_spans():
    film = json.load(open(os.path.join(FILM_DIR, "film.json"), encoding="utf-8"))
    manifest = json.load(open(os.path.join(FILM_DIR, "acts_manifest.json"), encoding="utf-8"))
    W = int(film.get("width") or 1080)
    H = int(film.get("height") or 1920)
    fps = int(film.get("fps") or 30)

    renderers: dict[str, SceneRenderer] = {}
    resolved_clips = []
    for cl in film["clips"]:
        sid = cl["sceneId"]
        sc = json.load(open(os.path.join(CELSTUDIO_ROOT, "scenes", sid, "scene.json"), encoding="utf-8"))
        if sid not in renderers:
            renderers[sid] = SceneRenderer(CELSTUDIO_ROOT, sc)
        dur_ms = int(cl.get("durationMs") or resolve_scene_take(sc).get("durationMs") or 5000)
        resolved_clips.append({**cl, "scene": sc, "durationMs": dur_ms})

    clip_spans = []
    acc = 0
    for idx, cl in enumerate(resolved_clips):
        clip_spans.append((idx, acc, acc + cl["durationMs"], cl))
        acc += cl["durationMs"]

    total_ms = acc
    total_frames = max(1, int(round((total_ms / 1000.0) * fps)))
    return film, manifest, W, H, fps, renderers, resolved_clips, clip_spans, total_ms, total_frames


def _probe_video_valid(path: str, expected_dur: float) -> bool:
    if not os.path.exists(path) or os.path.getsize(path) < 1024:
        return False
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", path],
            capture_output=True, text=True, timeout=10, check=True,
        )
        dur = float(pr.stdout.strip())
        return abs(dur - expected_dur) <= 0.15
    except Exception:
        return False


def _prewarm_caches(renderers, resolved_clips, W: int, H: int, fps: int, target_sids: set[str]):
    bridge_cache: dict[str, list[str]] = {}
    for idx, cl in enumerate(resolved_clips):
        sid = cl["sceneId"]
        if sid not in target_sids:
            continue
        if idx > 0 and cl.get("transition") == "video-bridge" and cl.get("transitionVideo"):
            bpath = _resolve_asset_path(CELSTUDIO_ROOT, sid, cl["transitionVideo"])
            if bpath and bpath not in bridge_cache:
                bridge_cache[bpath] = _extract_video_frames(CELSTUDIO_ROOT, bpath, fps=fps, out_w=W, out_h=H)
        cur_r = renderers[sid]
        for l in cur_r.sc.get("layers") or []:
            if l.get("type") == "video" and l.get("file"):
                fp = _resolve_asset_path(CELSTUDIO_ROOT, sid, l["file"])
                cur_r._video_frames(
                    fp,
                    fps=int(l.get("videoFps") or cur_r.sc.get("fps") or 24),
                    out_w=int(l.get("targetW") or W),
                    out_h=int(l.get("targetH") or H),
                )
    return bridge_cache


def render_act(act_nums: list[int]):
    film, manifest, W, H, fps, renderers, resolved_clips, clip_spans, total_ms, total_frames = _load_film_and_spans()
    os.makedirs(ACTS_CACHE_DIR, exist_ok=True)
    use_vt = _has_videotoolbox()

    acts_to_run = [a for a in manifest["acts"] if a["act"] in act_nums]
    if not acts_to_run:
        raise ValueError(f"No matching acts for {act_nums}")

    needed_sids = set()
    for act in acts_to_run:
        for sid in act["scenes"]:
            needed_sids.add(sid)
            for idx, cl in enumerate(resolved_clips):
                if cl["sceneId"] == sid and idx > 0:
                    needed_sids.add(resolved_clips[idx - 1]["sceneId"])
    bridge_cache = _prewarm_caches(renderers, resolved_clips, W, H, fps, needed_sids)

    for act in acts_to_run:
        act_n = int(act["act"])
        clip_id = act["clip_id"]
        f_start = int(round((act["start_ms"] / 1000.0) * fps))
        f_end = total_frames if act_n == 6 else int(round((act["end_ms"] / 1000.0) * fps))
        n_frames = f_end - f_start
        expected_dur = n_frames / float(fps)
        out_mp4 = os.path.join(ACTS_CACHE_DIR, f"{clip_id}_video.mp4")

        if _probe_video_valid(out_mp4, expected_dur):
            print(f"[SKIP] Act {act_n} ({clip_id}) already cached & valid ({expected_dur:.2f}s)", flush=True)
            continue

        tmp_mp4 = os.path.join(ACTS_CACHE_DIR, f".{clip_id}_video.tmp.mp4")
        if os.path.exists(tmp_mp4):
            os.remove(tmp_mp4)

        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "pipe:0",
            "-an",
        ]
        if use_vt:
            cmd += [
                "-c:v", "h264_videotoolbox", "-b:v", "10M", "-maxrate", "16M", "-allow_sw", "1",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp_mp4,
            ]
        else:
            cmd += [
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp_mp4,
            ]

        t0 = time.time()
        print(f"[START] Act {act_n} ({clip_id}): frames {f_start}..{f_end - 1} ({n_frames} frames, {expected_dur:.2f}s, vt={use_vt})", flush=True)
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None

        chunk_size = 15
        chunks = [list(range(i, min(f_end, i + chunk_size))) for i in range(f_start, f_end, chunk_size)]
        tasks = [
            (CELSTUDIO_ROOT, resolved_clips, clip_spans, bridge_cache, ch, W, H, fps, True, True, True)
            for ch in chunks
        ]
        mp_ctx = multiprocessing.get_context("fork")
        done_frames = 0
        with concurrent.futures.ProcessPoolExecutor(max_workers=2, mp_context=mp_ctx) as pool:
            for c_idx, frame_list in enumerate(pool.map(_render_film_chunk_worker, tasks), 1):
                for raw_bytes in frame_list:
                    proc.stdin.write(raw_bytes)
                done_frames += len(frame_list)
                if c_idx % 8 == 0 or c_idx == len(tasks):
                    el = time.time() - t0
                    print(f"  [Act {act_n}] {done_frames}/{n_frames} frames ({el:.1f}s)", flush=True)

        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", "ignore") if proc.stderr else ""
        rc = proc.wait(timeout=180)
        if rc != 0 or not _probe_video_valid(tmp_mp4, expected_dur):
            raise RuntimeError(f"Act {act_n} render failed (rc={rc}): {stderr[-300:]}")
        os.replace(tmp_mp4, out_mp4)
        print(f"[DONE] Act {act_n} ({clip_id}) -> {out_mp4} in {time.time() - t0:.1f}s", flush=True)


def assemble_full_and_acts():
    film, manifest, W, H, fps, renderers, resolved_clips, clip_spans, total_ms, total_frames = _load_film_and_spans()
    os.makedirs(os.path.dirname(FULL_OUT_MP4), exist_ok=True)
    os.makedirs(CUTSTUDIO_RAW_DIR, exist_ok=True)

    act_videos = []
    for act in manifest["acts"]:
        act_n = int(act["act"])
        clip_id = act["clip_id"]
        f_start = int(round((act["start_ms"] / 1000.0) * fps))
        f_end = total_frames if act_n == 6 else int(round((act["end_ms"] / 1000.0) * fps))
        expected_dur = (f_end - f_start) / float(fps)
        vp = os.path.join(ACTS_CACHE_DIR, f"{clip_id}_video.mp4")
        if not _probe_video_valid(vp, expected_dur):
            raise RuntimeError(f"Missing or invalid Act {act_n} video checkpoint: {vp}")
        act_videos.append((act, vp))

    with tempfile.TemporaryDirectory(prefix="cel_assemble_") as tmp_dir:
        mix_wav = os.path.join(tmp_dir, "mix.wav")
        print("[AUDIO] Building multi-track film audio mixdown...", flush=True)
        out_wav = build_film_audio_mix(CELSTUDIO_ROOT, film, resolved_clips, total_ms, mix_wav, scene_only=False)
        if not out_wav or not os.path.exists(out_wav):
            raise RuntimeError("Audio mixdown failed to produce mix.wav")

        concat_txt = os.path.join(tmp_dir, "concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as cf:
            for _, vp in act_videos:
                cf.write(f"file '{vp}'\n")

        tmp_full = FULL_OUT_MP4 + ".tmp.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-f", "concat", "-safe", "0", "-i", concat_txt,
            "-i", out_wav,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", "-shortest",
            tmp_full,
        ], check=True)
        os.replace(tmp_full, FULL_OUT_MP4)
        print(f"[ASSEMBLED] Full MP4 -> {FULL_OUT_MP4}", flush=True)

        tmp_muted = FULL_MUTED_MP4 + ".tmp.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error",
            "-i", FULL_OUT_MP4, "-c:v", "copy", "-an", "-movflags", "+faststart", tmp_muted,
        ], check=True)
        os.replace(tmp_muted, FULL_MUTED_MP4)
        print(f"[ASSEMBLED] Muted IG MP4 -> {FULL_MUTED_MP4}", flush=True)

        for act, vp in act_videos:
            clip_id = act["clip_id"]
            st_sec = act["start_ms"] / 1000.0
            dur_sec = (act["end_ms"] - act["start_ms"]) / 1000.0
            dest_act = os.path.join(CUTSTUDIO_RAW_DIR, f"{clip_id}.mp4")
            tmp_act = dest_act + ".tmp.mp4"
            subprocess.run([
                "ffmpeg", "-y", "-v", "error",
                "-i", vp,
                "-ss", f"{st_sec:.3f}", "-t", f"{dur_sec:.3f}", "-i", out_wav,
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", "-shortest",
                tmp_act,
            ], check=True)
            os.replace(tmp_act, dest_act)
            print(f"[CUTSTUDIO RAW] {dest_act} ({dur_sec:.2f}s)", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--acts", type=int, nargs="*", help="Act numbers (1..6) to render")
    parser.add_argument("--assemble", action="store_true", help="Assemble full MP4, muted IG, and CutStudio Act clips")
    args = parser.parse_args()

    if args.acts:
        render_act(args.acts)
    elif not args.assemble:
        render_act([1, 2, 3, 4, 5, 6])

    if args.assemble:
        assemble_full_and_acts()


if __name__ == "__main__":
    main()
