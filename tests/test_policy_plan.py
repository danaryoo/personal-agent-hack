"""Plan allowlist, limits, spoken "answered" wording and eval location. No network."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from errand import policy as P  # noqa: E402


class PlanAllowlist(unittest.TestCase):
    def test_open_tasks_use_only_the_plan_domains(self):
        for tt in P.OPEN_TASKS:
            pol = P.Policy(tt, "t", domains=["target.com"])
            self.assertEqual(pol.check_task()["policy_decision"], "allowed", tt)
            self.assertEqual(pol.check("goto", url="https://www.target.com/x")["policy_decision"], "allowed")
            for bad in ("https://evil.example.com/", "https://target.com.evil.com/", "https://www.questhealth.com/"):
                self.assertEqual(pol.check("goto", url=bad)["policy_decision"], "blocked", bad)

    def test_open_task_without_domains_is_blocked(self):
        for domains in (None, [], ["com"], ["co.uk"], ["paypal.com"], ["questhealth.com"]):
            self.assertEqual(P.Policy("generic", "t", domains=domains).check_task()["policy_decision"], "blocked", domains)

    def test_plan_cannot_widen_a_fixed_task(self):
        pol = P.Policy("quest", "t", domains=["evil.example.com", "questhealth.com"])
        self.assertEqual(pol.domains, ["questdiagnostics.com"])

    def test_unknown_task_is_blocked_even_with_domains(self):
        self.assertEqual(P.Policy("rent", "t", domains=["example.com"]).check_task()["policy_decision"], "blocked")

    def test_limits_unchanged(self):
        pol = P.Policy("generic", "t", domains=["target.com"])
        self.assertEqual((pol.max_actions, pol.timeout_s, pol.llm_budget, pol.spend_cap), (60, 240, 20, 0))
        self.assertEqual(pol.check("click", "At-home add-on ($79)")["rule"], "spend_cap")
        for words in ("Pay now", "Confirm appointment"):
            self.assertEqual(pol.check("click", words)["rule"], "confirm_gate")


class Spoken(unittest.TestCase):
    def test_answered_reads_the_answer_in_each_language(self):
        from app import server
        for lang in ("en", "es", "pa"):
            said = server._say({"status": "answered", "fields": {"language": lang},
                                "review_details": {"answer": "8 am to 10 pm"}})
            self.assertIn("8 am to 10 pm", said)
            self.assertNotEqual(said, server.SAY[lang]["failed"].format(err=""))


class EvalLocation(unittest.TestCase):
    def test_every_case_passes_a_location(self):
        from learning import eval as ev, tracing
        for case in ev.CASES:
            with mock.patch.object(tracing, "traced_run_errand", return_value={"run_id": "x" * 8}) as run, \
                    mock.patch.object(ev, "RUN_DIR", os.environ.get("TMPDIR", "/tmp") + "/eval-test"):
                ev.run_case(case, "run1", stub=True)
            patient = run.call_args.args[1]
            self.assertTrue(all(patient.get(k) for k in ("address", "city", "zip")))


if __name__ == "__main__":
    unittest.main()
