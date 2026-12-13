"""Without demo mode the user's details are asked for and never replaced with test values. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from errand.planner import plan_turn, _seen  # noqa: E402


def llm(values):
    return lambda ctx: {"intent": "errand", "task_type": "quest", "language": ctx["language"], "reply": "",
                        "values": dict(values), "extra_fields": [], "allowed_domains": [], "task_label": ""}


class RealDetails(unittest.TestCase):
    def test_no_test_value_after_two_asks(self):
        have = {"zip": "93630", "city": "Kerman", "address": "1 A St"}
        r = plan_turn(["I need a blood test", "I would rather not say right now", "can you repeat that for me please"], dict(have), "en", llm=llm({}), task_type="quest",
                      asked_counts={"first_name": 2})
        self.assertNotIn("first_name", r["collected"])
        self.assertFalse(r["ready"])

    def test_spoken_date_and_email_are_accepted(self):
        r = plan_turn(["born November 17, 1997"], {}, "en", llm=llm({"dob": "1997-11-17"}), task_type="quest")
        self.assertEqual(r["collected"]["dob"], "11/17/1997")
        self.assertTrue(_seen("ana@gmail.com", "it is ana at gmail dot com"))
        self.assertFalse(_seen("bob@gmail.com", "it is ana at gmail dot com"))


if __name__ == "__main__":
    unittest.main()
