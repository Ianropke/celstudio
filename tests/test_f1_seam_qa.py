"""Fast-tier regression tests for F1 headless seam QA (`audit_film_seams`)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.seam_qa import audit_film_seams  # noqa: E402


def _build_synthetic_mp4(out_mp4: Path, *, fps: int = 24) -> None:
    """Create a 2s (48-frame) MP4 with black run, luma jump, 1-frame bounce, and silent audio."""
    w, h = 160, 90
    raw_mp4 = out_mp4.with_suffix(".raw.mp4")
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(raw_mp4), fourcc, float(fps), (w, h))
    try:
        for i in range(48):
            if i in (10, 11, 12):
                # Black frame run (3 frames)
                val = 0
            elif i < 24:
                # Dark steady segment
                val = 40
            elif i == 30:
                # 1-frame bounce: flash bright white inside mid-grey segment
                val = 250
            else:
                # Bright segment after cut at frame 24 (1.0s): luma jump +140
                val = 180
            frame = np.full((h, w, 3), val, dtype=np.uint8)
            writer.write(frame)
    finally:
        writer.release()

    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(raw_mp4),
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
            "-t", "2.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12",
            "-c:a", "aac", "-shortest",
            str(out_mp4),
        ],
        check=True,
    )
    raw_mp4.unlink(missing_ok=True)


class TestF1SeamQA(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="celstudio_f1_qa_")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_requires_film_id_or_video_path(self):
        res = audit_film_seams(self.root)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "INVALID_ARGUMENTS")

    def test_path_outside_root_rejected(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "evil.mp4"
            outside.write_bytes(b"x")
            res = audit_film_seams(self.root, video_path=str(outside))
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"]["code"], "PATH_OUTSIDE_ROOT")

    def test_detects_black_run_luma_jump_bounce_and_silence(self):
        mp4 = self.root / "synth.mp4"
        _build_synthetic_mp4(mp4, fps=24)

        res = audit_film_seams(
            self.root,
            video_path=str(mp4),
            cut_timestamps_sec=[1.0],
            generate_contact_sheet=True,
        )
        self.assertTrue(res["ok"], res)
        data = res["data"]
        self.assertEqual(data["status"], "fail")
        self.assertEqual(data["summary"]["checked_cuts"], 1)

        codes = {it["code"] for it in data["issues"]}
        self.assertIn("BLACK_FRAME_RUN", codes)
        self.assertIn("LUMA_JUMP", codes)
        self.assertIn("FRAME_BOUNCE", codes)
        self.assertIn("AUDIO_SILENCE", codes)

        cs = data["contact_sheet_path"]
        self.assertIsNotNone(cs)
        self.assertTrue(Path(cs).is_file())
        self.assertIn(str(self.root / ".cache" / "qa"), cs)


if __name__ == "__main__":
    unittest.main()
