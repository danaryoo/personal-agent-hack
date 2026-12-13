"""Values the Quest form would reject are caught in the conversation. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from errand.normalize import latin, phone  # noqa: E402
from errand.planner import plan_turn  # noqa: E402

HAVE = {"zip": "94117", "city": "San Francisco", "address": "1 Test Ave", "first_name": "Ana", "last_name": "Lee",
        "dob": "11/11/1987", "sex": "female", "email": "a@example.com", "phone": "3231234567",
        "date_window": "next week", "time_of_day": "evening", "insurance": "bring card to appointment"}


def llm(ctx):
    return {"intent": "errand", "task_type": "quest", "language": "ko", "reply": "", "values": {}, "extra_fields": [],
            "allowed_domains": [], "task_label": ""}


class FormSafe(unittest.TestCase):
    def test_korean_digit_words(self):
        self.assertEqual(phone("3이 3, 1이 3, 4, 5, 6, 7"), "3231234567")
        self.assertEqual(phone("삼이삼 일이삼 사오육칠 이에요"), "3231234567")
        self.assertIsNone(phone("삼이삼"))

    def test_latin_allows_accents_only(self):
        self.assertTrue(latin("José Peña-O'Brien 3"))
        for other in ("스피치", "ਅਨਾ", "test@테스트.com"):
            self.assertFalse(latin(other), other)

    def test_non_latin_name_is_asked_again(self):
        r = plan_turn(["네"], {**HAVE, "first_name": "스피치"}, "ko", llm=llm, task_type="quest")
        self.assertFalse(r["ready"])
        self.assertEqual(r["next_field"], "first_name")
        self.assertNotIn("first_name", r["collected"])

    def test_other_scripts_are_put_into_english(self):
        said = {**HAVE, "first_name": "스피치", "address": "123 테스트 애비뉴"}
        r = plan_turn(["네"], said, "ko", llm=llm, task_type="quest",
                      english=lambda v: {"first_name": "Speech", "address": "123 Test Avenue"})
        self.assertTrue(r["ready"])
        self.assertEqual((r["collected"]["first_name"], r["collected"]["address"]), ("Speech", "123 Test Avenue"))

    def test_a_translation_that_changes_numbers_is_refused(self):
        r = plan_turn(["네"], {**HAVE, "address": "123 테스트"}, "ko", llm=llm, task_type="quest",
                      english=lambda v: {"address": "12 Test"})
        self.assertFalse(r["ready"])

    def test_latin_values_are_ready(self):
        self.assertTrue(plan_turn(["네"], dict(HAVE), "ko", llm=llm, task_type="quest")["ready"])


if __name__ == "__main__":
    unittest.main()
