"""Offline: a filled location (ZIP or city) is never asked again, even if the client drops its state."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OPENAI_API_KEY", None)
os.environ["DEMO"] = "1"
from fastapi.testclient import TestClient
from app import server

class NoReask(unittest.TestCase):
    def turn(self, c, text, ps):
        j = c.post("/api/plan", json={"transcript": text, "language": "en", **ps}).json()
        ps.update(history=ps["history"] + [text], collected=j["collected"], task_type=j["task_type"] or ps["task_type"], ready=j["ready"])
        return j

    def test_zip_given_then_not_asked_again_even_if_client_forgets(self):
        c = TestClient(server.app)
        ps = {"history": [], "collected": {}, "task_type": None, "ready": False}
        self.turn(c, "I need a blood test at Quest next week in the morning", ps)
        j2 = self.turn(c, "92618", ps)
        self.assertEqual(j2["collected"]["zip"], "92618"); self.assertEqual(j2["collected"]["city"], "Irvine")
        ps["collected"] = {}; ps["history"] = []          # client lost its state
        j3 = self.turn(c, "what time", ps)
        self.assertEqual(j3["collected"].get("zip"), "92618")
        self.assertNotEqual(j3["intent"], "collecting")
        self.assertNotRegex((j3["say"] or "").lower(), r"(which|what)[^?]*(zip|city)|código postal")
        self.assertFalse(any(f in ("zip", "city") for f in j3["missing_fields"]))
