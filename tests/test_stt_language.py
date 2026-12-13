"""Punjabi must not be sent to speech-to-text as a language code (OpenAI returns 400). No network."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SessionConfig(unittest.TestCase):
    def config_for(self, lang):
        import httpx
        from fastapi.testclient import TestClient
        from app.server import app
        sent = {}

        async def post(_self, url, **kw):
            sent.update(kw.get("json") or {})
            return httpx.Response(200, json={"value": "x", "expires_at": 1})

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), mock.patch.object(httpx.AsyncClient, "post", post):
            self.assertEqual(TestClient(app).post("/api/realtime/session", json={"language": lang, "lock": True}).status_code, 200)
        return sent["session"]["audio"]["input"]["transcription"]

    def test_punjabi_has_no_language_code_but_names_the_language(self):
        cfg = self.config_for("pa")
        self.assertNotIn("language", cfg)
        self.assertIn("Punjabi", cfg["prompt"])

    def test_other_languages_stay_pinned(self):
        for lang in ("en", "es", "ko"):
            self.assertEqual(self.config_for(lang)["language"], lang)


if __name__ == "__main__":
    unittest.main()
