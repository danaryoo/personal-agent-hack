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
