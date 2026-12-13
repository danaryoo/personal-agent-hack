"""WhatsApp notice: language, and when nothing may be sent. No network."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from learning import notify  # noqa: E402

CFG = {"PHOTON_PROJECT_ID": "p", "PHOTON_API_KEY": "k", "PHOTON_AGENT_ID": "a", "PHOTON_SPACE_ID": "c"}
DONE = {"run_id": "r1", "status": "review_ready", "task_type": "quest", "metrics": {"notte_session_id": "s"},
        "review_details": {"date": "December 14, 2026", "time": "9:30 AM", "location": "Test Lab"}}


class Notify(unittest.TestCase):
    def test_message_follows_the_request_language(self):
        texts = {lang: notify.message(DONE, lang) for lang in ("en", "es", "pa")}
        self.assertEqual(len(set(texts.values())), 3)
        self.assertRegex(texts["pa"], "[਀-੿]")
        for t in texts.values():
            self.assertIn("9:30 AM", t)
        self.assertEqual(notify.message(DONE, "fr"), texts["en"])

    def test_sends_once_for_a_review_ready_run(self):
        with mock.patch.dict(os.environ, CFG), mock.patch.object(notify, "send") as send:
            notify.run_finished(DONE, "es").join(5)
        self.assertEqual(send.call_count, 1)

    def test_sends_nothing_for_stub_failed_or_unconfigured_runs(self):
        with mock.patch.dict(os.environ, CFG), mock.patch.object(notify, "send") as send:
            self.assertIsNone(notify.run_finished({**DONE, "status": "failed"}, "en"))
            self.assertIsNone(notify.run_finished({**DONE, "metrics": {"notte_session_id": "stub-session"}}, "en"))
            self.assertIsNone(notify.run_finished({**DONE, "task_type": "generic"}, "en"))
            with mock.patch.dict(os.environ, {"PHOTON_SPACE_ID": ""}):
                self.assertIsNone(notify.run_finished(DONE, "en"))
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
