"""Form formats and corrections. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from errand import engine, normalize  # noqa: E402
from errand.planner import plan_turn  # noqa: E402


def llm(values):
    return lambda ctx: {"intent": "errand", "task_type": "quest", "language": ctx["language"], "reply": "",
                        "values": dict(values), "extra_fields": [], "allowed_domains": [], "task_label": ""}


class Formats(unittest.TestCase):
    def test_dates(self):
        for said in ("1997-11-17", "11/17/1997", "17/11/1997", "17 de noviembre de 1997", "November 17, 1997",
                     "17 ਨਵੰਬਰ 1997", "11/17/97"):
            self.assertEqual(normalize.dob(said), "11/17/1997", said)
        for bad in ("noviembre", "13/45/1997", "2999-01-01", ""):
            self.assertIsNone(normalize.dob(bad), bad)

    def test_sex_and_phone(self):
        for said, want in (("femenino", "female"), ("masculino", "male"), ("female", "female"), ("ਔਰਤ", "female")):
            self.assertEqual(normalize.sex(said), want, said)
        self.assertEqual(normalize.phone("+1 (555) 555-0123"), "5555550123")
        self.assertIsNone(normalize.phone("555 0123"))

    def test_engine_hands_the_form_its_format(self):
        p = engine._patient_from_plan({}, {"collected": {"dob": "1997-11-17", "sex": "femenino"}})
        self.assertEqual((p["dob"], p["sex"]), ("11/17/1997", "female"))


class Planner(unittest.TestCase):
    def test_date_said_in_words_is_kept(self):
        r = plan_turn(["naci el 17 de noviembre de 1997"], {}, "es", llm=llm({"dob": "1997-11-17"}), task_type="quest")
        self.assertEqual(r["collected"]["dob"], "11/17/1997")


if __name__ == "__main__":
    unittest.main()
