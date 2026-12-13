"""Offline tests for the confirm build: review parse by label, Confirm gate, confirm turn speech, central ZIP. No network, no Notte."""
import json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from errand.quest import _parse_review, confirm_quest
from errand.verify import verify
from errand.planner import plan_turn
from tests.test_second_drop import llm_quest

# Reconstructed from the failed run's step record (step 34 "read review screen") and the saved screenshot of that page.
REVIEW = "\n".join([
    "Review and confirm", "Cancel", "Confirm",
    "Who\u2019s visiting", "Edit", "Test Patient", "test@example.com",
    "Reason for visiting", "Edit", "All Other Tests",
    "Location, date, and time", "Edit",
    "Quest Diagnostics - Santa Ana Tustin Avenue", "801 N Tustin Ave", "Ste 102", "Santa Ana, CA 92705-3612",
    "December 14, 2026", "9:00 AM",
    "Insurance information", "Edit", "No insurance provided"])
PATIENT = {"first_name": "Test", "last_name": "Patient"}
SLOT = {"date": "2026-12-14", "time": "9:00 AM", "location": "Quest Diagnostics - Santa Ana Tustin Avenue, 801 N Tustin Ave, Ste 102"}


class ReviewParse(unittest.TestCase):
    def test_real_page_with_suite_line(self):
        rd = _parse_review(REVIEW, PATIENT)
        self.assertEqual((rd["date"], rd["time"]), ("December 14, 2026", "9:00 AM"))
        self.assertEqual(rd["location"], "Quest Diagnostics - Santa Ana Tustin Avenue")
        self.assertEqual(rd["address"], "801 N Tustin Ave, Ste 102, Santa Ana, CA 92705-3612")
        self.assertEqual((rd["test"], rd["patient_name"]), ("All Other Tests", "Test Patient"))
        slot = {**SLOT, "location": rd["location"] + ", " + rd["address"]}
        v = verify(REVIEW, slot, rd)
        self.assertTrue(v["verified"], v["mismatches"])

    def test_without_suite_line_still_verifies(self):
        t = REVIEW.replace("Ste 102\n", "")
        rd = _parse_review(t, PATIENT)
        self.assertEqual((rd["date"], rd["time"]), ("December 14, 2026", "9:00 AM"))
        self.assertTrue(verify(t, {**SLOT, "location": rd["location"] + ", " + rd["address"]}, rd)["verified"])

    def test_wrong_time_is_still_caught(self):
        rd = _parse_review(REVIEW, PATIENT)
        v = verify(REVIEW.replace("9:00 AM", "10:30 AM"), {**SLOT, "location": rd["location"] + ", " + rd["address"]}, rd)
        self.assertFalse(v["verified"])


class FakeSession:
    def __init__(self, page, calls):
        self.page, self.calls = page, calls
    locate = {"found": True, "disabled": False, "covered_by": None, "cookie_banner": False}
    def evaluate_js(self, code, raise_on_failure=False):
        if "locate" in code or "elementFromPoint" in code:
            return json.dumps(self.locate)
        return json.dumps(self.page.pop(0) if len(self.page) > 1 else self.page[0])
    def execute(self, type, raise_on_failure=False, **kw):
        self.calls.append((type, kw)); return mock.Mock(success=True, message="")
    def observe(self):
        raise RuntimeError("no screenshot offline")
    def stop(self):
        self.calls.append(("stop", {}))


def page(text, **kw):
    return {"text": text, "pay_fields": [], "prices": [], "pay_text": False, **kw}


class ConfirmStep(unittest.TestCase):
    def run_confirm(self, pages):
        calls = []
        with mock.patch("errand.engine.attach_session", lambda session_id: FakeSession(pages, calls)), \
             mock.patch.dict(os.environ, {"ERRAND_RUNS_DIR": "/tmp/errand_test_runs"}):
            return confirm_quest("sess1", "run1", "/tmp/errand_test_runs"), calls

    def test_clicks_confirm_once_and_reads_confirmation(self):
        done = page("You're all set!\nYour appointment is confirmed.\nConfirmation number: QX12345\nCancel appointment\nReschedule")
        res, calls = self.run_confirm([page(REVIEW), done])
        clicks = [c for c in calls if c[0] == "click"]
        self.assertEqual(len(clicks), 1); self.assertIn("Confirm", clicks[0][1]["selector"])
        self.assertTrue(res["confirmed"]); self.assertEqual(res["confirmation_number"], "QX12345")
        self.assertEqual(sorted(res["links"]), ["cancel", "reschedule"])
        self.assertEqual(calls[-1][0], "stop")        # session is always stopped afterwards

    def test_payment_field_means_no_click(self):
        res, calls = self.run_confirm([page(REVIEW, pay_fields=["card number"])])
        self.assertEqual(res["status"], "stopped_payment"); self.assertFalse(res["confirmed"])
        self.assertFalse([c for c in calls if c[0] == "click"])

    def test_price_on_page_means_no_click(self):
        res, calls = self.run_confirm([page(REVIEW, prices=["$49.00"])])
        self.assertEqual(res["status"], "stopped_payment"); self.assertFalse([c for c in calls if c[0] == "click"])

    def test_payment_step_after_confirm_is_reported_not_filled(self):
        res, calls = self.run_confirm([page(REVIEW), page("Payment\nCard number", pay_fields=["card number"], pay_text=True)])
        self.assertEqual(res["status"], "stopped_payment"); self.assertFalse(res["confirmed"])
        self.assertEqual([c[0] for c in calls if c[0] not in ("stop",)], ["click"])

    def test_review_screen_gone_means_no_click(self):
        res, calls = self.run_confirm([page("Something else entirely")])
        self.assertFalse(res["confirmed"]); self.assertFalse([c for c in calls if c[0] == "click"])


class ConfirmEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.pop("OPENAI_API_KEY", None)
        from fastapi.testclient import TestClient
        from app import server
        cls.server, cls.c = server, TestClient(server.app)

    def put(self, status="review_ready", verified=True):
        self.server.RUNS["r1"] = {"run_id": "r1", "status": status, "task_type": "quest", "verification": {"verified": verified},
                                  "metrics": {"notte_session_id": "s1"}}

    def test_no_yes_is_409(self):
        self.put()
        for body in ({"run_id": "r1"}, {"run_id": "r1", "yes": False}):
            self.assertEqual(self.c.post("/api/confirm", json=body).status_code, 409)

    def test_unverified_review_is_409_even_with_yes(self):
        self.put(verified=False)
        self.assertEqual(self.c.post("/api/confirm", json={"run_id": "r1", "yes": True}).status_code, 409)

    def test_env_unset_stays_disabled(self):
        self.put()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ERRAND_ALLOW_CONFIRM", None)
            j = self.c.post("/api/confirm", json={"run_id": "r1", "yes": True}).json()
        self.assertFalse(j["confirmed"]); self.assertIn("disabled", j["note"])

    def test_env_set_stub_books(self):
        self.put()
        with mock.patch.dict(os.environ, {"ERRAND_ALLOW_CONFIRM": "1", "ERRAND_STUB": "1"}):
            j = self.c.post("/api/confirm", json={"run_id": "r1", "yes": True}).json()
        self.assertTrue(j["confirmed"]); self.assertEqual(self.server.RUNS["r1"]["status"], "confirmed")

    def test_env_set_real_path_calls_confirm_quest_with_session(self):
        self.put()
        with mock.patch.dict(os.environ, {"ERRAND_ALLOW_CONFIRM": "1"}), \
             mock.patch.dict(os.environ, {"ERRAND_STUB": ""}), \
             mock.patch("errand.quest.confirm_quest", return_value={"confirmed": True, "confirmation_number": "Z9"}) as cq:
            j = self.c.post("/api/confirm", json={"run_id": "r1", "yes": True}).json()
        cq.assert_called_once_with("s1", "s1"); self.assertIn("Z9", j["note"])


class PlannerFixes(unittest.TestCase):
    def test_irvine_gets_central_zip_even_if_model_says_92602(self):
        bad = lambda place: {"city": "Irvine", "zip": "92602", "sure": True}
        r = plan_turn(["blood test next week morning in Irvine"], language="en", demo=True, locate=bad,
                      llm=llm_quest({"city": "Irvine", "date_window": "next week", "time_of_day": "morning"}))
        self.assertEqual(r["collected"]["zip"], "92618")

    def test_model_extracted_zip_is_replaced_by_table_zip_but_stated_zip_wins(self):
        r = plan_turn(["blood test next week morning in Irvine"], language="en", demo=True,
                      llm=llm_quest({"city": "Irvine", "zip": "92602", "date_window": "next week", "time_of_day": "morning"}))
        self.assertEqual(r["collected"]["zip"], "92618")
        r = plan_turn(["blood test next week morning in Irvine 92602"], language="en", demo=True,
                      llm=llm_quest({"city": "Irvine", "zip": "92602", "date_window": "next week", "time_of_day": "morning"}))
        self.assertEqual(r["collected"]["zip"], "92602")

    def test_model_zip_used_for_unknown_city(self):
        loc = lambda place: {"city": "Barstow", "zip": "92311", "sure": True}
        r = plan_turn(["blood test next week morning in Barstow"], language="en", demo=True, locate=loc,
                      llm=llm_quest({"city": "Barstow", "date_window": "next week", "time_of_day": "morning"}))
        self.assertEqual(r["collected"]["zip"], "92311")

    def test_yes_turn_has_spoken_line_in_user_language(self):
        r0 = plan_turn(["blood test next week morning in Irvine"], language="es", demo=True,
                       llm=llm_quest({"city": "Irvine", "date_window": "next week", "time_of_day": "morning"}))
        tr = lambda en, lang, sample="", script=None: "[" + lang + "] " + en
        r = plan_turn(["x", "s\u00ed"], r0["collected"], "es", task_type="quest", ready_before=True, demo=True, translate=tr,
                      llm=llm_quest({}))
        self.assertEqual(r["intent"], "confirm"); self.assertTrue(r["say"].startswith("[es] "))
        r2 = plan_turn(["x", "yes"], r0["collected"], "en", task_type="quest", ready_before=True, demo=True, llm=llm_quest({}))
        self.assertTrue(r2["say"].strip())


if __name__ == "__main__":
    unittest.main()
