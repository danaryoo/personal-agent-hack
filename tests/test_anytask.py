"""Stub tests for the any-task planner, routing and allowlist. No network, no Notte, no OpenAI.
Run: python -m unittest discover -s tests -v
"""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["PLAN_STUB"] = "1"
os.environ.pop("ERRAND_ALLOW_CONFIRM", None)

from errand.planner import plan_turn, detect_language, SCHEMAS
from errand import engine
from errand.generic import verify_review, verify_answer

BOOK_WORDS = ("Quest", "Kerman", "93630", "blood")


class BlankSlate(unittest.TestCase):
    def test_hello_i_need_does_not_plan_quest(self):
        for u in ["hello, I need", "I need", "hi", "hola, necesito", "ਸਤ ਸ੍ਰੀ ਅਕਾਲ", "mainu chahida"]:
            r = plan_turn([u])
            self.assertIsNone(r["task_type"], u)
            self.assertFalse(r["ready"], u)
            self.assertIn(r["intent"], ("need_task", "smalltalk"), u)
            self.assertTrue(r["say"])
            for w in BOOK_WORDS:
                self.assertNotIn(w.lower(), r["say"].lower(), u)

    def test_no_default_patient_location(self):
        self.assertNotIn("city", engine.FAKE_PATIENT)
        self.assertNotIn("zip", engine.FAKE_PATIENT)
        from errand.quest import DEFAULT_PLAYBOOK
        self.assertEqual(DEFAULT_PLAYBOOK["location_contains"], "")

    def test_quest_without_location_fails_honestly(self):
        r = engine.run_errand("blood test", {}, "en", stub=True)
        self.assertEqual(r["status"], "failed")
        self.assertIn("no default location", r["error"])


class MixedPunjabi(unittest.TestCase):
    CASES = [
        ("mainu next week blood test karwana hai morning vich", "quest", {"date_window": "next week", "time_of_day": "morning"}),
        ("\u0a2e\u0a48\u0a28\u0a42\u0a70 DMV appointment chahida, license renew karna", "dmv", {"service": "driver license renewal"}),
        ("mera passport renew karna hai, agle hafte", "passport", {"date_window": "next week"}),
        ("mainu dukaan da time dasso, Target kado band hundi", "store_hours", {}),
    ]

    def test_detects_punjabi_task_and_invents_nothing(self):
        for u, tt, expect in self.CASES:
            r = plan_turn([u])
            self.assertEqual(r["language"], "pa", u)
            self.assertEqual(r["task_type"], tt, u)
            self.assertEqual(r["collected"], expect, u)           # nothing beyond what was said
            self.assertFalse(r["ready"], u)
            self.assertTrue(r["next_question"])
            self.assertRegex(r["next_question"], "[\u0a00-\u0a7f]")  # asked in Gurmukhi

    def test_language_detection(self):
        self.assertEqual(detect_language("Necesito una cita para el pasaporte"), "es")
        self.assertEqual(detect_language("I need a DMV appointment"), "en")
        self.assertEqual(detect_language("\u0a2e\u0a48\u0a28\u0a42\u0a70 \u0a2e\u0a26\u0a26 \u0a1a\u0a3e\u0a39\u0a40\u0a26\u0a40"), "pa")


def fake_llm(task_type, values):
    return lambda ctx: {"intent": "errand", "task_type": task_type, "language": ctx["language"], "reply": "",
                        "values": dict(values), "extra_fields": [], "allowed_domains": [], "task_label": ""}


class SlotFilling(unittest.TestCase):
    def test_quest_asks_one_field_at_a_time_in_schema_order(self):
        said = {"zip": "93721", "city": "Fresno", "address": "1 Test Ave", "first_name": "Test", "last_name": "Person",
                "dob": "02/03/1991", "sex": "female", "phone": "5555550188", "email": "t@example.com",
                "date_window": "next week", "time_of_day": "afternoon", "insurance": "bring card to appointment"}
        utter, asked = ["I need a blood test"], []
        r = plan_turn(utter, {}, "en", llm=fake_llm("quest", {}), task_type="quest")
        for f in SCHEMAS["quest"]:
            asked.append(r["next_field"])
            self.assertEqual(r["next_field"], f)
            utter.append(said[f])
            r = plan_turn(utter, r["collected"], "en", llm=fake_llm("quest", {f: said[f]}), task_type="quest")
        self.assertEqual(asked, SCHEMAS["quest"])
        self.assertTrue(r["ready"])
        self.assertIn("questdiagnostics.com", r["summary"])
        self.assertEqual(r["fields"] if "fields" in r else None, None)

    def test_rejects_values_not_spoken(self):
        r = plan_turn(["blood test please"], None, "en", llm=fake_llm("quest", {"phone": "5551234567", "zip": "93630"}))
        self.assertNotIn("phone", r["collected"]); self.assertNotIn("zip", r["collected"])
        self.assertIn("phone", r.get("rejected_values", []))

    def test_yes_after_summary_is_confirm(self):
        r = plan_turn(["track usps 9400100000000000000000", "yes"], {"carrier": "usps", "tracking_number": "9400100000000000000000"},
                      "en", task_type="package_tracking", ready_before=True)
        self.assertEqual(r["intent"], "confirm"); self.assertTrue(r["ready"])

    def test_unsafe_and_smalltalk(self):
        r = plan_turn(["my card number is 4111 1111 1111 1111, pay for it"])
        self.assertEqual(r["intent"], "unsafe"); self.assertFalse(r["ready"])
        r = plan_turn(["hello"])
        self.assertIsNone(r["task_type"])

    def test_info_task_ready_without_personal_data(self):
        r = plan_turn(["track my usps package 9400100000000000000000"])
        self.assertTrue(r["ready"]); self.assertEqual(r["allowed_domains"], ["usps.com"])
        self.assertTrue(r["start_url"].startswith("https://tools.usps.com/"))




class ShortAnswers(unittest.TestCase):
    def test_bare_answer_fills_asked_field_even_if_llm_returns_nothing(self):
        nothing = fake_llm("quest", {})
        coll = {"zip": "92618"}
        r = plan_turn(["I need a blood test", "92618", "Irvine"], coll, "en", llm=nothing, task_type="quest")
        self.assertEqual(r["collected"].get("city"), "Irvine"); self.assertEqual(r["next_field"], "address")
        r = plan_turn(["x", "y", "Test"], {"zip": "92618", "city": "Irvine", "address": "1 Test St"}, "en", llm=nothing, task_type="quest")
        self.assertEqual(r["collected"].get("first_name"), "Test"); self.assertEqual(r["next_field"], "last_name")

    def test_det_answer_never_invents(self):
        from errand.planner import det_answer
        self.assertIsNone(det_answer("phone", "my number is private"))
        self.assertIsNone(det_answer("dob", "I was born long ago"))
        self.assertEqual(det_answer("phone", "555 555 0123"), "5555550123")
        self.assertEqual(det_answer("insurance", "no tengo seguro"), "no insurance")



class PaymentRefusal(unittest.TestCase):
    CASES = {
        "en": ["I need to send my rent payment on rentcafe", "pay my electric bill", "Can you transfer money to my brother",
               "send money with Venmo", "use Zelle to pay my landlord", "I want to buy tickets online"],
        "es": ["Necesito pagar la renta", "quiero pagar mi factura de luz", "Necesito enviar dinero a mi familia"],
        "pa": ["\u0a2e\u0a48\u0a28\u0a42\u0a70 \u0a15\u0a3f\u0a30\u0a3e\u0a07\u0a06 \u0a2d\u0a30\u0a28\u0a3e \u0a39\u0a48",
               "\u0a2e\u0a48\u0a28\u0a42\u0a70 \u0a2c\u0a3f\u0a71\u0a32 \u0a26\u0a3e \u0a2d\u0a41\u0a17\u0a24\u0a3e\u0a28 \u0a15\u0a30\u0a28\u0a3e \u0a39\u0a48",
               "\u0a2a\u0a48\u0a38\u0a47 \u0a2d\u0a47\u0a1c\u0a23\u0a47 \u0a28\u0a47",
               "mainu rent bharna hai rentcafe te", "mainu bill pay karna hai", "mera kiraya dena hai", "mainu paise bhejne ne Zelle naal"],
    }

    def test_refused_up_front_in_every_language(self):
        for lang, utts in self.CASES.items():
            for u in utts:
                r = plan_turn([u])
                self.assertEqual(r["intent"], "unsafe", u)
                self.assertIsNone(r["task_type"], u); self.assertFalse(r["ready"], u); self.assertEqual(r["allowed_domains"], [], u)
                self.assertEqual(r["language"], lang, u)
                self.assertRegex(r["say"].lower(), r"can't pay|no puedo pagar|\u0a28\u0a39\u0a40\u0a02 \u0a2d\u0a30 \u0a38\u0a15\u0a26\u0a3e", u)

    def test_refusal_even_if_the_model_would_have_planned_it(self):
        llm = fake_llm("generic", {})
        r = plan_turn(["I need to send my rent payment on rentcafe"], None, "en", llm=lambda c: {"intent": "errand", "task_type": "generic",
                      "language": "en", "reply": "", "values": {}, "extra_fields": [], "allowed_domains": ["rentcafe.com"], "task_label": "rent"})
        self.assertEqual(r["intent"], "unsafe"); self.assertFalse(r["ready"])

    def test_normal_requests_not_refused(self):
        for u in ["I need a blood test", "mainu next week blood test karwana hai morning vich", "Necesito una cita para el pasaporte",
                  "Track my USPS package 9400100000000000000000", "I need a DMV appointment to renew my driver license"]:
            self.assertNotEqual(plan_turn([u])["intent"], "unsafe", u)

    def test_api_refuses(self):
        from fastapi.testclient import TestClient
        from app.server import app
        j = TestClient(app).post("/api/plan", json={"transcript": "I need to send my rent payment on rentcafe"}).json()
        self.assertEqual(j["intent"], "unsafe"); self.assertFalse(j["fields"]["allowed"]); self.assertIsNone(j["fields"]["task_type"])


class PolicyVetting(unittest.TestCase):
    def test_plan_domains_go_through_policy_vetting(self):
        pol, d = engine._plan_policy("generic", {"allowed_domains": ["rentcafe.com", "co.uk", "paypal.com", "com"]}, "v1")
        self.assertEqual(pol.domains, ["rentcafe.com"])
        pol, d = engine._plan_policy("generic", {"allowed_domains": ["paypal.com", "github.io"]}, "v2")
        self.assertEqual(pol.domains, []); self.assertEqual(d["policy_decision"], "blocked")
        pol, d = engine._plan_policy("store_hours", {"allowed_domains": ["www.target.com"]}, "v3")
        self.assertEqual(pol.domains, ["target.com"]); self.assertEqual(d["policy_decision"], "allowed")


class RoutingAndAllowlist(unittest.TestCase):
    def test_quest_routes_scripted_with_plan_location(self):
        plan = {"task_type": "quest", "collected": {"zip": "93721", "city": "Fresno", "address": "1 Test Ave",
                                                    "first_name": "Test", "last_name": "Person"}}
        r = engine.run_errand("lab test", {}, "en", preferences={"plan": plan}, stub=True)
        self.assertEqual(r["flow"], "scripted"); self.assertEqual(r["status"], "review_ready")
        self.assertIn("Fresno", r["review_details"]["location"]); self.assertNotIn("Kerman", str(r))

    def test_dmv_routes_generic(self):
        r = engine.run_errand("x", {}, "en", plan={"task_type": "dmv", "collected": {"service": "renewal"}}, stub=True)
        self.assertEqual(r["flow"], "generic"); self.assertEqual(r["policy"]["limits"]["domains"], ["dmv.ca.gov"])

    def test_info_routes_and_answers_without_confirm(self):
        plan = {"task_type": "store_hours", "collected": {"place": "Target Irvine"}, "allowed_domains": ["target.com"],
                "start_url": "https://www.target.com/"}
        r = engine.run_errand("hours", {}, "en", plan=plan, stub=True)
        self.assertEqual(r["status"], "answered"); self.assertEqual(r["policy"]["limits"]["domains"], ["target.com"])

    def test_plan_allowlist_enforced_in_code(self):
        pol, d = engine._plan_policy("store_hours", {"allowed_domains": ["target.com"]}, "t1")
        self.assertEqual(d["policy_decision"], "allowed")
        self.assertEqual(pol.check("goto", "x", url="https://www.target.com/store")["policy_decision"], "allowed")
        self.assertEqual(pol.check("goto", "x", url="https://evil.example.com/")["policy_decision"], "blocked")
        self.assertEqual(pol.check("click", "Pay $5 now")["policy_decision"], "blocked")
        pol, d = engine._plan_policy("generic", {"allowed_domains": ["paypal.com"]}, "t2")
        self.assertEqual(d["policy_decision"], "blocked")
        pol, d = engine._plan_policy("quest", {"allowed_domains": ["evil.example.com"]}, "t3")
        self.assertEqual(pol.domains, ["questdiagnostics.com"])
        pol, d = engine._plan_policy("unknown", None, "t4")
        self.assertEqual(d["policy_decision"], "blocked")


class Evidence(unittest.TestCase):
    def test_review_ready_needs_evidence(self):
        coll = {"first_name": "Test", "zip": "93721", "service": "renewal"}
        bad = {"url": "https://www.dmv.ca.gov/x", "title": "Select office", "text": "Choose an office", "buttons": ["Next"]}
        self.assertFalse(verify_review(bad, ["dmv.ca.gov"], coll, None)["verified"])
        good = {"url": "https://www.dmv.ca.gov/x", "title": "Review", "text": "Review your appointment: Test, 93721",
                "buttons": ["Confirm appointment"]}
        self.assertTrue(verify_review(good, ["dmv.ca.gov"], coll, None)["verified"])
        off = dict(good, url="https://evil.example.com/")
        self.assertFalse(verify_review(off, ["dmv.ca.gov"], coll, None)["verified"])

    def test_answer_needs_page_support(self):
        self.assertTrue(verify_answer("Open 8 am to 10 pm", "Store hours: 8 am - 10 pm")["verified"])
        self.assertFalse(verify_answer("NOT_FOUND", "anything")["verified"])
        self.assertFalse(verify_answer("Open 24 hours everyday", "Closed for renovation")["verified"])
        self.assertTrue(verify_answer("Open daily 7:00 AM to 11:59 PM", "Hours: Mon-Sun 7 am - 11:59 pm")["verified"])
        self.assertFalse(verify_answer("Open daily 7:00 AM to 11:59 PM", "Target Irvine Spectrum store details, open now")["verified"])


class PlanApi(unittest.TestCase):
    def test_backward_compatible_and_language_optional(self):
        from fastapi.testclient import TestClient
        from app.server import app
        c = TestClient(app)
        j = c.post("/api/plan", json={"transcript": "hello, I need"}).json()
        self.assertIn("restatement", j); self.assertFalse(j["fields"]["allowed"]); self.assertIsNone(j["fields"]["task_type"])
        j = c.post("/api/plan", json={"transcript": "mainu next week blood test karwana hai morning vich", "language": "auto"}).json()
        self.assertEqual(j["language"], "pa"); self.assertEqual(j["task_type"], "quest"); self.assertFalse(j["fields"]["allowed"])
        j = c.post("/api/plan", json={"transcript": "track my usps package 9400100000000000000000", "language": "en"}).json()
        self.assertTrue(j["fields"]["allowed"]); self.assertEqual(j["fields"]["plan"]["allowed_domains"], ["usps.com"])


if __name__ == "__main__":
    unittest.main()
