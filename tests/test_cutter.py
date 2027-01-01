"""Unit tests for cut timing, ASS subtitles, voices, prompt builder, and budget cap."""

import tempfile
import unittest
from pathlib import Path

from film_engine.config import BudgetExceededError, CostTracker, load_config
from film_engine.cutter import build_subtitle_events, compute_trim_window, generate_ass_file
from film_engine.models import Angle, Character, DialogueLine, Place, Script, Shot
from film_engine.shooter import build_shot_request
from film_engine.voices import assign_voices


class TestCutterAndCore(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_trim_window_hook_preserves_start(self):
        shot = Shot(index=1, id="shot01", title="Hook", scene_title="Gate", tags=["HOOK"],
                    dialogue=[DialogueLine("Bayo", "", "Open it!")])
        tr = [{"start": 3.4, "end": 5.9, "text": "Open it!", "words": [
            {"word": "Open", "start": 3.4, "end": 4.0},
            {"word": "it!", "start": 4.1, "end": 5.9},
        ]}]
        in_t, out_t = compute_trim_window(shot, 8.0, tr, self.cfg)
        self.assertEqual(in_t, 0.0)
        self.assertAlmostEqual(out_t, 6.5, places=2)

    def test_trim_window_trims_dead_head_on_non_hook(self):
        shot = Shot(index=4, id="shot04", title="Lobby", scene_title="Lobby",
                    dialogue=[DialogueLine("Nkechi", "", "Why do you take this?")])
        tr = [{"start": 2.3, "end": 7.0, "text": "Why do you take this?", "words": [
            {"word": "Why", "start": 2.3, "end": 2.6},
            {"word": "this?", "start": 6.6, "end": 7.0},
        ]}]
        in_t, out_t = compute_trim_window(shot, 8.0, tr, self.cfg)
        self.assertGreaterEqual(out_t - in_t, 6.49)
        self.assertLessEqual(in_t, 1.9)

    def test_trim_window_silent_shot(self):
        shot = Shot(index=3, id="shot03", title="Silence", scene_title="Gate", silent_intended=True)
        in_t, out_t = compute_trim_window(shot, 8.0, [], self.cfg)
        self.assertEqual(in_t, 0.0)
        self.assertGreaterEqual(out_t, 5.0)
        self.assertLessEqual(out_t, 7.5)

    def test_subtitle_events_and_ass_generation(self):
        shot = Shot(index=1, id="shot01", title="Hook", scene_title="Gate",
                    dialogue=[DialogueLine("Bayo", "", "Are you deaf? Open it fast!")])
        tr = [{"start": 1.0, "end": 3.5, "text": "Are you deaf? Open it fast!", "words": [
            {"word": "Are", "start": 1.0, "end": 1.2},
            {"word": "you", "start": 1.2, "end": 1.4},
            {"word": "deaf?", "start": 1.4, "end": 1.8},
            {"word": "Open", "start": 2.4, "end": 2.7},
            {"word": "it", "start": 2.7, "end": 2.9},
            {"word": "fast!", "start": 2.9, "end": 3.5},
        ]}]
        cues = build_subtitle_events(shot, seg_timeline_start=5.0, trim_in=0.5, trim_out=4.0, transcript_segs=tr)
        self.assertEqual(len(cues), 2)
        self.assertAlmostEqual(cues[0][0], 5.5, places=2)
        self.assertEqual(cues[0][2], "Are you deaf?")

        with tempfile.TemporaryDirectory() as td:
            ass_p = generate_ass_file(Path(td) / "subs.ass", "Hook line here.", 3.0, cues, "DejaVu Sans")
            txt = ass_p.read_text(encoding="utf-8")
            self.assertNotIn(",Hook,", txt)  # no on-screen hook caption by default (1 Jan 2027)
            self.assertIn("Style: Sub", txt)
            self.assertNotIn("Hook line here.", txt)
            on = generate_ass_file(Path(td) / "subs_on.ass", "Hook line here.", 3.0, cues, "DejaVu Sans", show_hook=True)
            self.assertIn("Hook line here.", on.read_text(encoding="utf-8"))
            self.assertIn("Are you deaf?", txt)

    def test_budget_cap_blocks_overspend(self):
        tracker = CostTracker(max_usd=2.0)
        tracker.record(1.12, "video", "shot01", mock=False)
        with self.assertRaises(BudgetExceededError):
            tracker.check_can_spend(1.12, "shot02")

    def test_voice_assignment_and_prompt_tags(self):
        with tempfile.TemporaryDirectory() as td:
            ref_a = Path(td) / "a.png"
            ref_b = Path(td) / "b.png"
            ref_p = Path(td) / "p.png"
            for p in (ref_a, ref_b, ref_p):
                p.write_bytes(b"png")
            sc = Script(
                title="Test",
                look="Cinematic 35mm.",
                characters=[
                    Character("Chidi", "chidi", "man", gender="male", ref_image=str(ref_a)),
                    Character("Tolu", "tolu", "woman", gender="female", ref_image=str(ref_b)),
                ],
                places=[Place("Lobby", "lobby", "marble lobby", ref_image=str(ref_p))],
                shots=[Shot(
                    index=1, id="shot01", title="Meet", scene_title="Lobby",
                    angles=[Angle(0, 2, "wide"), Angle(2, 4, "close-up")],
                    dialogue=[DialogueLine("Tolu", "laughing", "Pick it."), DialogueLine("Chidi", "calmly", "Yes.")],
                    characters=["Chidi", "Tolu"], place="Lobby",
                )],
            )
            vmap = assign_voices(sc)
            self.assertIn(vmap["Chidi"], ("leo", "rex", "sal"))
            self.assertIn(vmap["Tolu"], ("eve", "ara", "una"))
            prompt, refs, vids, _ = build_shot_request(sc.shots[0], sc)
            self.assertEqual(len(refs), 3)
            self.assertEqual(len(vids), 2)
            self.assertIn("<IMAGE_0>", prompt)
            self.assertIn("<IMAGE_2>", prompt)
            self.assertIn("<AUDIO_0>", prompt)
            self.assertIn("<AUDIO_1>", prompt)


if __name__ == "__main__":
    unittest.main()
