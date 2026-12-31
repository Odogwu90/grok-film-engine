"""Unit tests for Markdown script parser."""

import unittest
from pathlib import Path

from film_engine.parser import parse_script_file, parse_script_markdown

GATEMAN_MD = Path(__file__).resolve().parent.parent / "examples" / "The_Gateman_Part1.md"


class TestScriptParser(unittest.TestCase):
    def test_parse_gateman_script(self):
        self.assertTrue(GATEMAN_MD.exists(), f"Missing reference script: {GATEMAN_MD}")
        sc = parse_script_file(GATEMAN_MD)
        self.assertIn("The Gateman Owns the Company", sc.title)
        self.assertEqual(sc.part_number, 1)
        self.assertEqual(sc.hook_caption, "They insulted the gateman. He owns the building.")
        self.assertIn("Part 2", sc.end_card_text)
        self.assertIn("ARRI Alexa", sc.look)

        self.assertEqual(len(sc.characters), 5)
        genders = {c.name: c.gender for c in sc.characters}
        self.assertEqual(genders["Chidi"], "male")
        self.assertEqual(genders["Mr. Bayo"], "male")
        self.assertEqual(genders["Tolu"], "female")
        self.assertEqual(genders["Mama Nkechi"], "female")
        self.assertEqual(genders["Chief Emeka"], "male")

        self.assertEqual(len(sc.places), 4)
        self.assertEqual(len(sc.shots), 10)

        # Shot 1: HOOK, 4 angles, Mr. Bayo dialogue
        s1 = sc.shots[0]
        self.assertEqual(s1.id, "shot01")
        self.assertEqual(s1.duration, 8)
        self.assertIn("HOOK", s1.tags)
        self.assertEqual(len(s1.angles), 4)
        self.assertEqual(s1.angles[0].start, 0.0)
        self.assertEqual(s1.angles[0].end, 2.0)
        self.assertEqual(len(s1.dialogue), 1)
        self.assertEqual(s1.dialogue[0].speaker, "Mr. Bayo")
        self.assertIn("useless gateman", s1.dialogue[0].text)
        self.assertEqual(s1.place, "Company gate")

        # Shot 3: silent intended
        s3 = sc.shots[2]
        self.assertTrue(s3.silent_intended)
        self.assertEqual(len(s3.dialogue), 0)

        # Shot 5: multiple quoted fragments on one line
        s5 = sc.shots[4]
        self.assertIn("Pick it.", s5.dialogue[0].text)
        self.assertIn("Good boy.", s5.dialogue[0].text)

        # Shot 10: CLIFFHANGER, 2 speakers
        s10 = sc.shots[9]
        self.assertIn("CLIFFHANGER", s10.tags)
        self.assertEqual(len(s10.dialogue), 2)
        self.assertEqual(s10.dialogue[0].speaker, "Mr. Bayo")
        self.assertEqual(s10.dialogue[1].speaker, "Mama Nkechi")

        # Continuity checklist attached to shot 1 (coffee stain in shots 1-5)
        self.assertTrue(any("coffee stain" in n.lower() for n in s1.continuity_notes))


if __name__ == "__main__":
    unittest.main()
