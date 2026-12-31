"""End-to-end mock pipeline test using The Gateman Part 1 script and existing sample clips."""

import json
import shutil
import unittest
from pathlib import Path

from film_engine.config import load_config
from film_engine.pipeline import FilmProject
from film_engine.qc import ffprobe_clip

GATEMAN_MD = Path("/workspace/films/The_Gateman_Part1.md")
SAMPLE_CLIPS = Path("/workspace/films/gateman_p1/clips")
SAMPLE_REFS = Path("/workspace/films/gateman_p1/refs")
OUT_DIR = Path("/workspace/film-engine/projects/gateman_p1_mock")


class TestMockPipeline(unittest.TestCase):
    def test_full_gateman_mock_run(self):
        self.assertTrue(GATEMAN_MD.exists())
        self.assertTrue(SAMPLE_CLIPS.exists())

        if OUT_DIR.exists():
            shutil.rmtree(OUT_DIR)

        cfg = load_config()
        proj = FilmProject(OUT_DIR, cfg=cfg)
        client = proj.make_client(
            mock=True,
            mock_clips_dir=SAMPLE_CLIPS,
            mock_refs_dir=SAMPLE_REFS,
        )

        # 1. Parse script
        script = proj.ingest_script_file(GATEMAN_MD)
        self.assertEqual(len(script.shots), 10)
        self.assertEqual(len(proj.state["voice_map"]), 5)

        # 2. Generate cast & places -> must stop for approval
        proj.step_cast(client)
        self.assertEqual(proj.state["stage"], "cast_pending_approval")
        self.assertFalse(proj.state["cast_approved"])
        self.assertTrue((OUT_DIR / "refs" / "cast_sheet.jpg").exists())
        self.assertTrue((OUT_DIR / "refs" / "places_sheet.jpg").exists())

        # Shooting before approval must fail
        with self.assertRaises(RuntimeError):
            proj.step_shoot(client)

        # 3. Approve cast -> shoot -> QC (no retakes in mock) -> tight cut
        proj.step_approve_cast()
        proj.step_shoot(client)
        qc_summary = proj.step_qc(client=client, allow_retakes=False)
        self.assertEqual(qc_summary["total_shots"], 10)
        self.assertTrue((OUT_DIR / "qc" / "qc_report.json").exists())

        report = proj.step_cut(qc_summary=qc_summary)
        final_mp4 = Path(report["final_mp4"])
        self.assertTrue(final_mp4.exists())
        self.assertTrue((OUT_DIR / "contact_sheet.jpg").exists())
        self.assertTrue((OUT_DIR / "report.json").exists())

        probe = ffprobe_clip(final_mp4)
        self.assertTrue(probe["has_video"])
        self.assertTrue(probe["has_audio"])
        self.assertEqual(probe["width"], 1080)
        self.assertEqual(probe["height"], 1920)
        self.assertAlmostEqual(probe["fps"], 30.0, delta=0.5)
        self.assertTrue(report.get("outro_used"), "Expected default Untold Lives outro to be appended")
        self.assertGreater(probe["duration"], 69.0)
        self.assertLess(probe["duration"], 86.0)
        self.assertGreater(report["subtitle_cues_count"], 10)
        self.assertEqual(report["cost"]["spent_usd"], 0.0)
        self.assertGreater(report["cost"]["estimated_live_total_usd"], 10.0)


if __name__ == "__main__":
    unittest.main()
