"""Offline: re-attach uses the public client path; confirm/cancel return JSON errors; demo email. No network."""
import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OPENAI_API_KEY", None)


class FakeSessions:
    def __init__(self): self.stopped = []
    def status(self, session_id): return mock.Mock(status="active")
    def stop(self, session_id): self.stopped.append(session_id)


class FakeSession:
    def __init__(self, sid): self.session_id, self.stopped = sid, False
    def stop(self): self.stopped = True


class FakeClient:
    """Mimics the public NotteClient().Session(session_id=...) factory; records the ids it was asked for."""
    asked = []
    @property
    def Session(self):
        def make(session_id=None, **kw):
            FakeClient.asked.append(session_id)
            return FakeSession(session_id)
        return make


class Reattach(unittest.TestCase):
    def test_direct_remote_session_is_the_bug(self):
        from notte_sdk.endpoints.sessions import RemoteSession
        with self.assertRaises(ValueError):
            RemoteSession(session_id="dummy")

    def test_attach_session_builds_with_client(self):
        from errand import engine
        with mock.patch("notte_sdk.NotteClient", FakeClient):
            s = engine.attach_session("dummy-id")
        self.assertEqual(s.session_id, "dummy-id")

    def test_cancel_errand_stops_via_attached_session(self):
        from errand import engine
        with mock.patch("notte_sdk.NotteClient", FakeClient):
            self.assertTrue(engine.cancel_errand("dummy-id"))

    def test_confirm_quest_reattaches_without_client_error(self):
        from errand import quest
        calls = []
        class S:
            def evaluate_js(self, code, raise_on_failure=False):
                import json
                return json.dumps({"text": "nothing here", "pay_fields": [], "prices": [], "pay_text": False})
            def stop(self): calls.append("stop")
        with mock.patch.object(quest, "__name__", quest.__name__), mock.patch("errand.engine.attach_session", lambda sid: S()):
            res = quest.confirm_quest("dummy-id", "run-x", "/tmp/errand_test_runs")
        self.assertFalse(res["confirmed"]); self.assertIn("no longer open", res.get("error", "")); self.assertEqual(calls, ["stop"])


class JsonErrors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app import server
        cls.server, cls.c = server, TestClient(server.app, raise_server_exceptions=False)

    def test_confirm_exception_is_json_not_bare_500(self):
        self.server.RUNS["e1"] = {"run_id": "e1", "status": "review_ready", "task_type": "quest", "verification": {"verified": True}, "metrics": {"notte_session_id": "s"}}
        def boom(*a, **k): raise ValueError("SessionsClient is required")
        with mock.patch.dict(os.environ, {"ERRAND_ALLOW_CONFIRM": "1"}), mock.patch.object(self.server, "confirm_errand", boom):
            r = self.c.post("/api/confirm", json={"run_id": "e1", "yes": True})
        self.assertEqual(r.status_code, 200); j = r.json(); self.assertFalse(j["confirmed"]); self.assertIn("SessionsClient", j["note"])

    def test_cancel_exception_is_json(self):
        self.server.RUNS["e2"] = {"run_id": "e2", "status": "review_ready", "metrics": {"notte_session_id": "s"}}
        def boom(*a, **k): raise ValueError("SessionsClient is required")
        with mock.patch.dict(os.environ, {"ERRAND_STUB": ""}), mock.patch("errand.engine.cancel_errand", boom):
            r = self.c.post("/api/cancel", json={"run_id": "e2"})
        self.assertEqual(r.status_code, 200); self.assertTrue(r.json()["cancelled"]); self.assertFalse(r.json()["session_closed"])


class DemoEmail(unittest.TestCase):
    def test_primitive_inbox_used_in_demo_only(self):
        import importlib
        from errand import planner
        with mock.patch.dict(os.environ, {"DEMO": "1", "PRIMITIVE_INBOX": "patient@example.invalid"}):
            self.assertEqual(planner.fake_profile({"city": "Irvine"})["email"], "patient@example.invalid")
        with mock.patch.dict(os.environ, {"PRIMITIVE_INBOX": "patient@example.invalid"}):
            os.environ.pop("DEMO", None)
            self.assertEqual(planner.fake_profile({"city": "Irvine"})["email"], "test@example.com")
