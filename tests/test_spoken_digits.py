"""ZIP codes and phone numbers heard as words. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from errand.normalize import spoken_digits  # noqa: E402
from errand.planner import plan_turn  # noqa: E402


class SpokenDigits(unittest.TestCase):
    def test_runs_become_numbers(self):
        for said in ("nueve cuatro uno uno siete.", "Nueve, cuatro, uno, uno, siete.", "nine four one one seven", "9 4 1 1 7",
                     "ਨੌਂ ਚਾਰ ਇੱਕ ਇੱਕ ਸੱਤ", "구 사 일 일 칠"):
            self.assertIn("94117", spoken_digits(said), said)

    def test_ordinary_sentences_are_left_alone(self):
        for said in ("uno o dos días", "I have one question", "nineteen eighty seven", "이 사람 일정"):
            self.assertEqual(spoken_digits(said), said)

    def test_planner_keeps_the_spoken_zip(self):
        llm = lambda ctx: {"intent": "errand", "task_type": "quest", "language": "es", "reply": "", "values": {"zip": "94117"},
                           "extra_fields": [], "allowed_domains": [], "task_label": ""}
        r = plan_turn(["análisis de sangre", "Nueve, cuatro, uno, uno, siete."], {}, "es", llm=llm, task_type="quest")
        self.assertEqual(r["collected"].get("zip"), "94117")


if __name__ == "__main__":
    unittest.main()
