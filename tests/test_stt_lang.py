"""Offline: unsupported transcription languages (Punjabi) are not sent as the language field."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from errand import langlock

class SttLang(unittest.TestCase):
    def test_allowlist(self):
        self.assertEqual(len(langlock.STT_LANGS), 57)
        for c in ("en", "es", "ko", "hi", "ar"):
            self.assertEqual(langlock.stt_language(c), c)
        for c in ("pa", "xx", None):
            self.assertIsNone(langlock.stt_language(c))

class PaHasNoLanguageCode(unittest.TestCase):
    def test_realtime_pa_sends_no_language(self):
        import json
        from unittest import mock
        os.environ["OPENAI_API_KEY"] = "test-key"
        try:
            from fastapi.testclient import TestClient
            from app import server
            seen = {}
            class R:
                status_code = 200
                def json(self): return {"value": "ek_test"}
            class C:
                def __init__(self, *a, **k): pass
                async def __aenter__(self): return self
                async def __aexit__(self, *a): return False
                async def post(self, url, headers=None, json=None):
                    seen.update(json); return R()
            import httpx
            with mock.patch.object(httpx, "AsyncClient", C):
                j = TestClient(server.app).post("/api/realtime/session", json={"language": "pa", "lock": True}).json()
            tr = seen["session"]["audio"]["input"]["transcription"]
            self.assertNotIn("language", tr)          # the prompt alone names Punjabi
            self.assertIn("Gurmukhi", tr["prompt"])
            self.assertIn("Punjabi", seen["session"]["instructions"])
            self.assertIsNone(j["transcription_language"])
        finally:
            os.environ.pop("OPENAI_API_KEY", None)
