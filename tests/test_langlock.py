"""Offline: the language lock - greeting per language, script check, wrong-script redo, lock wording. No network."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("OPENAI_API_KEY", None)
from errand import langlock as L

class Lock(unittest.TestCase):
    def test_greeting_per_language_in_its_script(self):
        for code in ("en", "es", "ko", "pa"):
            self.assertTrue(L.script_ok(L.greeting(code), code), code)
        self.assertNotIn("Hello", L.greeting("pa")); self.assertNotIn("Hello", L.greeting("ko"))
    def test_script_check(self):
        self.assertFalse(L.script_ok("Hello, what do you need?", "pa"))
        self.assertFalse(L.script_ok("Hello, what do you need?", "ko"))
        self.assertTrue(L.script_ok("ਤੁਹਾਡਾ ZIP 92618 ਹੈ?", "pa"))
        self.assertFalse(L.script_ok("ਸਤ ਸ੍ਰੀ ਅਕਾਲ", "en"))
        self.assertTrue(L.script_ok("92618", "ko"))
    def test_redo_once_with_translate(self):
        calls = []
        def tr(t, code, sample="", script=None): calls.append((t, code, script)); return "안녕하세요 무엇을 도와드릴까요"
        p = L.enforce({"say": "Hello, how can I help?", "intent": "smalltalk"}, "ko", tr)
        self.assertEqual(p["say"], "안녕하세요 무엇을 도와드릴까요"); self.assertEqual(len(calls), 1); self.assertEqual(p["lang_redo"], ["say"])
    def test_still_wrong_or_failing_translate_uses_fixed_line(self):
        p = L.enforce({"say": "Hello", "intent": "need_task"}, "pa", lambda *a: "still english")
        self.assertTrue(L.script_ok(p["say"], "pa"))
        def boom(*a): raise RuntimeError("x")
        p = L.enforce({"say": "Hello", "intent": "unsafe"}, "ko", boom)
        self.assertTrue(L.script_ok(p["say"], "ko"))
    def test_right_script_untouched_and_auto_untouched(self):
        p = L.enforce({"say": "¿Qué necesita?"}, "es", lambda *a: 1 / 0); self.assertNotIn("lang_redo", p)
        p = L.enforce({"say": "Hello"}, None, lambda *a: "x"); self.assertEqual(p["say"], "Hello")
    def test_rules_pin_language(self):
        self.assertIn("ONLY in Punjabi", L.realtime_rule("pa")); self.assertIn("Hangul", L.planner_rule("ko"))
        self.assertIn("Do not say hello in English", L.realtime_greeting_instruction("pa"))
        self.assertIn("Punjabi", L.stt_prompt("pa"))

class Api(unittest.TestCase):
    def test_plan_locked_reply_in_script_and_greeting_endpoint(self):
        os.environ["PLAN_STUB"] = "1"
        from fastapi.testclient import TestClient
        from app import server
        c = TestClient(server.app)
        j = c.post("/api/plan", json={"transcript": "hello", "language": "pa", "lock": True}).json()
        self.assertTrue(L.script_ok(j["say"], "pa"), j["say"]); self.assertEqual(j["language"], "pa")
        j = c.post("/api/plan", json={"transcript": "hello", "language": "ko", "lock": True}).json()
        self.assertTrue(L.script_ok(j["say"], "ko"), j["say"])
        self.assertEqual(c.get("/api/greeting?language=ko").json()["text"], L.greeting("ko"))
        self.assertIsNone(c.get("/api/greeting?language=auto").json()["text"])
