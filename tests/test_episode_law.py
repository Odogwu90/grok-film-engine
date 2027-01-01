"""Untold Lives finishing law: signature music defaults, grade, caption/cover, episode join."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from film_engine.config import ENGINE_ROOT, load_config

MOCK = Path("/workspace/film-engine/projects/gateman_p1_mock")


class TestEpisodeLaw(unittest.TestCase):
    def test_defaults(self):
        cfg = load_config()
        m = cfg["music"]
        self.assertTrue(m["enabled"])
        self.assertEqual(m["default"], "assets/music/untold_lives_theme.mp3")
        self.assertEqual(m["gap_below_speech_db"], 4.0)
        self.assertEqual(m["duck_attack_ms"], 150)
        self.assertEqual(m["duck_release_ms"], 400)
        self.assertTrue((ENGINE_ROOT / m["default"]).exists())
        self.assertTrue(cfg["grade"]["enabled"])

    def test_caption_format(self):
        from film_engine.episode import story_caption
        c = story_caption("The Rich Gateman", "a gateman mocked. #Old", "Episode 1")
        self.assertTrue(c.startswith("A story of\u2026\u2026 a gateman mocked."))
        self.assertEqual(c.count("#TheUntoldLives"), 1)

    @unittest.skipUnless((MOCK / "work" / "part_timeline.json").exists(), "mock project not built")
    def test_join_two_parts(self):
        from film_engine.episode import join_episode
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "ep"
            rep = join_episode([MOCK, MOCK], out, load_config(), title="The Rich Gateman", episode_label="Episode 1")
            final = Path(rep["final_mp4"])
            self.assertTrue(final.exists())
            probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
                                               "-of", "json", str(final)], capture_output=True, text=True).stdout)
            v = [s for s in probe["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual((v["width"], v["height"]), (1080, 1920))
            self.assertEqual(len(rep["joins_at_seconds"]), 1)
            ass = (out / "work" / "subs.ass").read_text(encoding="utf-8")
            self.assertEqual(ass.count(",Hook,"), 0)  # no on-screen hook caption
            self.assertTrue((out / "facebook_caption.txt").read_text(encoding="utf-8").startswith("A story of"))
            self.assertTrue((out / "cover.jpg").exists())
            self.assertLessEqual(rep["finish"]["final_loudness"]["true_peak"], -1.4)


if __name__ == "__main__":
    unittest.main()
