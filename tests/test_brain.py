"""Unit tests for the Offline Directing Brain (zero AI, zero network)."""

import tempfile
import unittest
from pathlib import Path

from film_engine.brain import BRAIN_GENRES, DirectingBrain, generate_brain_series
from film_engine.parser import parse_script_markdown


class TestDirectingBrain(unittest.TestCase):
    def test_all_genres_generate_valid_parseable_scripts(self):
        with tempfile.TemporaryDirectory() as td:
            hist = Path(td) / "history.json"
            brain = DirectingBrain(history_path=hist)
            for idx, genre in enumerate(BRAIN_GENRES):
                res = brain.generate_series(genre=genre, setting="Lagos", parts=1, seed=100 + idx)
                self.assertEqual(res["genre"], genre)
                self.assertEqual(len(res["scripts"]), 1)
                sc = parse_script_markdown(res["scripts"][0])
                self.assertTrue(sc.title)
                self.assertTrue(sc.hook_caption)
                self.assertTrue(sc.look)
                self.assertEqual(len(sc.characters), 5)
                self.assertGreaterEqual(len(sc.places), 4)
                self.assertEqual(len(sc.shots), 10)
                self.assertTrue(sc.shots[0].angles)
                self.assertTrue(sc.shots[0].dialogue)
                self.assertTrue(sc.shots[2].silent_intended)

    def test_multipart_series_keeps_consistent_cast_and_finale_payoff(self):
        with tempfile.TemporaryDirectory() as td:
            res = generate_brain_series(
                genre="hidden_identity", setting="Abuja", parts=3, seed=42,
                history_path=Path(td) / "history.json",
            )
            self.assertEqual(len(res["scripts"]), 3)
            p1 = parse_script_markdown(res["scripts"][0])
            p2 = parse_script_markdown(res["scripts"][1])
            p3 = parse_script_markdown(res["scripts"][2])
            self.assertEqual([c.name for c in p1.characters], [c.name for c in p2.characters])
            self.assertEqual([c.name for c in p1.characters], [c.name for c in p3.characters])
            self.assertIn("Part 2", p1.end_card_text)
            self.assertIn("Part 3", p2.end_card_text)
            self.assertEqual(p3.end_card_text, "The End")

    def test_history_deduplication_and_rating(self):
        with tempfile.TemporaryDirectory() as td:
            hist = Path(td) / "history.json"
            brain = DirectingBrain(history_path=hist)
            r1 = brain.generate_series(genre="revenge", seed=1, project_slug="rev_one")
            r2 = brain.generate_series(genre="revenge", seed=2, project_slug="rev_two")
            r3 = brain.generate_series(genre="revenge", seed=3, project_slug="rev_three")
            self.assertEqual(len({r1["formula_id"], r2["formula_id"], r3["formula_id"]}), 3)

            brain.rate_entry("rev_two", 5)
            loaded = brain.load_history()
            rated = [h for h in loaded if h.get("project_slug") == "rev_two"]
            self.assertEqual(len(rated), 1)
            self.assertEqual(rated[0]["rating"], 5)


if __name__ == "__main__":
    unittest.main()
