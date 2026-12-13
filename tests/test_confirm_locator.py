"""Offline: robust Confirm locator. Fake page only, no network."""
import json, os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from errand.quest import confirm_quest, CONFIRM_SELECTORS
from tests.test_confirm_build import REVIEW, FakeSession, page

DONE = page("You're all set!\nYour appointment is confirmed.\nConfirmation number: QX12345")


class Locator(unittest.TestCase):
    def go(self, locate, fail_selectors=()):
        calls = []
        fs = FakeSession([page(REVIEW), DONE], calls)
        fs.locate = locate
        orig = fs.execute
        def execute(type, raise_on_failure=False, **kw):
            if kw.get("selector") in fail_selectors:
                calls.append((type, kw)); return mock.Mock(success=False, message="Action timed out after 15000ms")
            return orig(type, raise_on_failure, **kw)
        fs.execute = execute
        with mock.patch("errand.engine.attach_session", lambda sid: fs):
            return confirm_quest("s", "r", "/tmp/errand_test_runs"), calls

    def test_selectors_do_not_use_the_failing_text_is_syntax(self):
        self.assertFalse(any("text-is" in s for s in CONFIRM_SELECTORS))
        self.assertTrue(CONFIRM_SELECTORS[0].startswith("internal:role=button"))

    def test_first_selector_works(self):
        res, calls = self.go({"found": True, "disabled": False, "covered_by": None})
        self.assertTrue(res["confirmed"])
        self.assertEqual([c[1]["selector"] for c in calls if c[0] == "click"], [CONFIRM_SELECTORS[0]])

    def test_falls_back_to_next_selector(self):
        res, calls = self.go({"found": True, "disabled": False, "covered_by": None}, fail_selectors=(CONFIRM_SELECTORS[0],))
        self.assertTrue(res["confirmed"])
        self.assertEqual([c[1]["selector"] for c in calls if c[0] == "click"], CONFIRM_SELECTORS[:2])

    def test_disabled_button_is_not_clicked(self):
        res, calls = self.go({"found": True, "disabled": True, "covered_by": None})
        self.assertFalse(res["confirmed"]); self.assertIn("disabled", res["error"])
        self.assertFalse([c for c in calls if c[0] == "click"])

    def test_covered_button_is_not_clicked(self):
        res, calls = self.go({"found": True, "disabled": False, "covered_by": "cookie banner"})
        self.assertFalse(res["confirmed"]); self.assertIn("covered", res["error"])
        self.assertFalse([c for c in calls if c[0] == "click"])

    def test_missing_button_is_not_clicked(self):
        res, calls = self.go({"found": False})
        self.assertFalse(res["confirmed"]); self.assertIn("no Confirm button", res["error"])
        self.assertFalse([c for c in calls if c[0] == "click"])
