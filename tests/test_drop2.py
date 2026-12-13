"""Offline: language lock keeps the chosen language; /api/cancel marks cancelled. No network."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OPENAI_API_KEY", None)
from errand.planner import plan_turn

class Lock(unittest.TestCase):
    def test_locked_language_is_not_redetected(self):
        r = plan_turn(["I want a blood test next week in Irvine"], language="es", demo=True, lock_lang=True)
        self.assertEqual(r["language"], "es")
    def test_unlocked_still_detects(self):
        r = plan_turn(["I want a blood test next week in Irvine"], language="es", demo=True)
        self.assertEqual(r["language"], "en")

class Cancel(unittest.TestCase):
    def test_cancel_marks_run_cancelled(self):
        from fastapi.testclient import TestClient
        from app import server
        c = TestClient(server.app)
        server.RUNS["cx"] = {"run_id": "cx", "status": "review_ready", "metrics": {}}
        j = c.post("/api/cancel", json={"run_id": "cx"}).json()
        self.assertTrue(j["cancelled"]); self.assertEqual(server.RUNS["cx"]["status"], "cancelled")
        self.assertEqual(c.post("/api/confirm", json={"run_id": "cx", "yes": True}).status_code, 409)
        self.assertEqual(c.post("/api/cancel", json={"run_id": "nope"}).status_code, 404)
