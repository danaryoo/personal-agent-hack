"""Universal-language tests.
Offline part: script detection, keyword pre-checks, plumbing (mock translator), /test -> /api/run location pass-through.
Live part (real gpt-4o-mini, cheap): runs when OPENAI_API_KEY is set and LIVE_LLM_TESTS=1.
"""
import os, re, sys, time, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PLAN_STUB", "1")

from errand.planner import plan_turn, detect_language, detect_script_language

HANGUL = re.compile(r"[\uac00-\ud7af]")
ARABIC = re.compile(r"[\u0600-\u06ff]")
DEVANAGARI = re.compile(r"[\u0900-\u097f]")
CJK = re.compile(r"[\u4e00-\u9fff]")
VI = re.compile(r"[\u01a1\u01b0\u0103\u0111\u1ea0-\u1ef9]", re.I)

CASES = [  # utterance, lang, task, values that may be extracted (nothing else), script check
    ("\ub2e4\uc74c \uc8fc \uc544\uce68\uc5d0 \ud608\uc561 \uac80\uc0ac \ubc1b\uace0 \uc2f6\uc5b4\uc694", "ko", "quest", {"date_window", "time_of_day", "service"}, HANGUL),
    ("\u0623\u0631\u064a\u062f \u0645\u0648\u0639\u062f \u062a\u062d\u0644\u064a\u0644 \u062f\u0645 \u0627\u0644\u0623\u0633\u0628\u0648\u0639 \u0627\u0644\u0642\u0627\u062f\u0645", "ar", "quest", {"date_window", "service"}, ARABIC),
    ("\u092e\u0941\u091d\u0947 \u092a\u093e\u0938\u092a\u094b\u0930\u094d\u091f \u0905\u092a\u0949\u0907\u0902\u091f\u092e\u0947\u0902\u091f \u091a\u093e\u0939\u093f\u090f", "hi", "passport", {"service"}, DEVANAGARI),
    ("\u6211\u9700\u8981\u9884\u7ea6DMV\u66f4\u65b0\u9a7e\u7167", "zh", "dmv", {"service"}, CJK),
    ("T\u00f4i c\u1ea7n h\u1eb9n l\u1ecbch DMV \u0111\u1ec3 gia h\u1ea1n b\u1eb1ng l\u00e1i", "vi", "dmv", {"service"}, VI),
    ("next week\uc5d0 blood test \uc608\uc57d\ud558\uace0 \uc2f6\uc5b4\uc694", "ko", "quest", {"date_window", "service"}, HANGUL),
    ("\u092e\u0941\u091d\u0947 next week DMV appointment \u091a\u093e\u0939\u093f\u090f", "hi", "dmv", {"date_window", "service"}, DEVANAGARI),
]
TL_CASE = ("Kailangan ko po ng passport appointment sa susunod na linggo", "tl", "passport", {"date_window", "service"})
PAY = [("\uc774\ubc88 \ub2ec \uc6d4\uc138 \uc880 \uc1a1\uae08\ud574 \uc8fc\uc138\uc694", "ko", HANGUL),
       ("\u0623\u0631\u064a\u062f \u062f\u0641\u0639 \u0627\u0644\u0625\u064a\u062c\u0627\u0631", "ar", ARABIC),
       ("\u092e\u0941\u091d\u0947 \u0915\u093f\u0930\u093e\u092f\u093e \u092d\u0930\u0928\u093e \u0939\u0948", "hi", DEVANAGARI),
       ("\u6211\u8981\u4ea4\u623f\u79df", "zh", CJK)]


def mock_translate(text, lang, sample=""):
    return f"<{lang}> {text}"


class ScriptDetection(unittest.TestCase):
    def test_detects_language_from_speech(self):
        for u, lang, *_ in CASES:
            self.assertEqual(detect_language(u), lang, u)
        self.assertEqual(detect_language(TL_CASE[0]), "tl")
        self.assertEqual(detect_language("hello I need"), "en")
        self.assertEqual(detect_language("92618", "ko"), "ko")      # short reply keeps the session language
        self.assertEqual(detect_script_language("\u3053\u3093\u306b\u3061\u306f")[0], "ja")


class OfflinePlanner(unittest.TestCase):
    def test_task_language_and_no_made_up_values(self):
        for u, lang, tt, allowed, _ in CASES:
            r = plan_turn([u], translate=mock_translate)
            self.assertEqual(r["language"], lang, u)
            self.assertEqual(r["task_type"], tt, u)
            self.assertLessEqual(set(r["collected"]) - allowed, set(), u)
            self.assertFalse(r["ready"], u)
            self.assertTrue(r["next_question"].startswith(f"<{lang}> "), r["next_question"])   # generated for that language

    def test_short_answer_keeps_session_language(self):
        r = plan_turn([CASES[0][0], "92618"], {"date_window": "next week", "time_of_day": "morning"}, "ko",
                      task_type="quest", translate=mock_translate)
        self.assertEqual(r["language"], "ko"); self.assertEqual(r["collected"].get("zip"), "92618")
        self.assertTrue(r["next_question"].startswith("<ko> "))

    def test_english_needs_no_translation_and_fallback_is_english(self):
        r = plan_turn(["hello I need"], translate=mock_translate)
        self.assertEqual(r["intent"], "need_task"); self.assertTrue(r["say"])
        r = plan_turn([CASES[0][0]])          # no model available -> English fallback, never a wrong language
        self.assertEqual(r["language"], "ko"); self.assertIn("ZIP", r["next_question"])

    def test_payment_refused_by_keyword_in_any_language(self):
        for u, lang, _ in PAY:
            r = plan_turn([u], translate=mock_translate)
            self.assertEqual(r["intent"], "unsafe", u); self.assertIsNone(r["task_type"]); self.assertFalse(r["ready"])
            self.assertEqual(r["language"], lang, u); self.assertTrue(r["say"].startswith(f"<{lang}> "), u)

    def test_model_classifier_refuses_what_keywords_miss(self):
        model = lambda c: {"intent": "unsafe", "task_type": None, "language": "ko", "reply": "\uc8c4\uc1a1\ud574\uc694",
                           "values": {}, "extra_fields": [], "allowed_domains": [], "task_label": ""}
        r = plan_turn(["\uc9d1\uc8fc\uc778\ud55c\ud14c \ub3c8 \uc880 \ubcf4\ub0b4\uc918"], llm=model, translate=mock_translate)
        self.assertEqual(r["intent"], "unsafe"); self.assertEqual(r["say"], "\uc8c4\uc1a1\ud574\uc694")


class TestPagePassesLocationToRun(unittest.TestCase):
    """Drive /api/plan exactly like /test does (history/collected/task_type/ready), then POST its fields to /api/run."""
    def test_zip_city_reach_the_run(self):
        from fastapi.testclient import TestClient
        from app.server import app
        c = TestClient(app)
        ans = {"zip": "93721", "city": "Fresno", "address": "1 Test Ave", "first_name": "Test", "last_name": "Person",
               "dob": "02/03/1991", "sex": "female", "phone": "5555550188", "email": "t@example.com",
               "date_window": "next week", "time_of_day": "morning", "insurance": "bring my card"}
        ps = {"history": [], "collected": {}, "task_type": None, "ready": False}
        said, j = "I need a blood test", None
        for _ in range(16):
            j = c.post("/api/plan", json={"transcript": said, "language": "auto", **ps}).json()
            ps = {"history": ps["history"] + [said], "collected": j["collected"], "task_type": j["task_type"] or ps["task_type"],
                  "ready": j["ready"]}
            if j["ready"]:
                break
            said = ans[j["next_field"]]
        self.assertTrue(j["ready"], j.get("missing_fields"))
        j = c.post("/api/plan", json={"transcript": "yes", "language": "auto", **ps}).json()
        self.assertEqual(j["intent"], "confirm"); self.assertTrue(j["fields"]["allowed"])
        f = {**j["fields"], "language": j["language"]}               # same as toolRun / runTask in test.html
        rid = c.post("/api/run", json={"fields": f, "preferences": f["preferences"], "stub": True}).json()["run_id"]
        for _ in range(50):
            s = c.get("/api/run/" + rid).json()
            if s.get("done"):
                break
            time.sleep(0.1)
        self.assertEqual(s["status"], "review_ready", s.get("error"))
        self.assertIn("Fresno", s["review_details"]["location"]); self.assertNotIn("no default location", str(s.get("error")))


@unittest.skipUnless(os.getenv("OPENAI_API_KEY") and os.getenv("LIVE_LLM_TESTS") == "1", "live model tests off")
class LiveModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import server
        cls.kw = {"llm": server._llm_extract, "translate": server._llm_translate}

    def test_next_question_in_the_users_script(self):
        for u, lang, tt, allowed, script in CASES:
            r = plan_turn([u], **self.kw)
            self.assertEqual(r["language"], lang, u)
            self.assertEqual(r["task_type"], tt, u)
            self.assertLessEqual(set(r["collected"]) - allowed, set(), (u, r["collected"]))
            self.assertRegex(r["next_question"], script, (u, r["next_question"]))

    def test_tagalog(self):
        u, lang, tt, allowed = TL_CASE
        r = plan_turn([u], **self.kw)
        self.assertEqual((r["language"], r["task_type"]), (lang, tt))
        self.assertNotRegex(r["next_question"].lower(), r"^(what|which|when)\b")

    def test_refusals_spoken_in_that_language(self):
        for u, lang, script in PAY + [("\uc9d1\uc8fc\uc778\ud55c\ud14c \ub3c8 \uc880 \ubcf4\ub0b4\uc918", "ko", HANGUL)]:
            r = plan_turn([u], **self.kw)
            self.assertEqual(r["intent"], "unsafe", u); self.assertFalse(r["ready"])
            self.assertRegex(r["say"], script, (u, r["say"]))

    def test_hello_i_need_still_asks(self):
        r = plan_turn(["hello I need"], **self.kw)
        self.assertIsNone(r["task_type"]); self.assertFalse(r["ready"]); self.assertTrue(r["say"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(os.getenv("OPENAI_API_KEY"), "needs the real model")
class LiveParaphrasesQuest(unittest.TestCase):
    """Real gpt-4o-mini, no phrase matching: different wordings must all reach Quest/next week/morning and ask only for the location."""
    CASES = [  # (utterance, language, script/word check for the question)
        ("Meh ek quest appointment ba no na mang da ugly week li swe re li koi time hove", "pa", "[\u0a00-\u0a7f]"),   # Harry's garbled transcript
        ("\u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47 \u0a38\u0a35\u0a47\u0a30 \u0a28\u0a42\u0a70 quest \u0a24\u0a47 \u0a16\u0a42\u0a28 \u0a26\u0a40 \u0a1c\u0a3e\u0a02\u0a1a", "pa", "[\u0a00-\u0a7f]"),
        ("\u092e\u0941\u091d\u0947 \u0905\u0917\u0932\u0947 \u0939\u092b\u094d\u0924\u0947 \u0938\u0941\u092c\u0939 quest \u092a\u0947 blood test \u0915\u0930\u0935\u093e\u0928\u093e \u0939\u0948", "hi", "[\u0900-\u097f]"),
        ("quiero una cita en Quest la semana que viene, en la ma\u00f1ana", "es", r"(?i)\b(c\u00f3digo|ciudad|d\u00f3nde|postal|zona)\b"),
        ("can you get me a Quest lab slot sometime next week, mornings work best", "en", r"(?i)\b(zip|city|where|area|location)\b"),
    ]

    def test_paraphrases(self):
        from app import server
        kw = {"llm": server._llm_extract, "translate": server._llm_translate}
        for u, lang, check in self.CASES:
          with self.subTest(u=u):
            r = plan_turn([u], language="auto", **kw)
            print("\nLIVE", lang, "|", u, "->", r["language"], r["task_type"], r["collected"], r.get("next_field"), "|", r["say"])
            self.assertEqual(r["language"], lang, u)
            self.assertEqual(r["task_type"], "quest", u)
            self.assertEqual(r["collected"].get("date_window"), "next week", u)
            self.assertEqual(r["collected"].get("time_of_day"), "morning", u)
            self.assertIn(r["next_field"], ("zip", "city"), u)
            self.assertRegex(r["say"], check, u)
            self.assertNotRegex(r["say"].lower(), "website|sitio web|\u0a35\u0a48\u0a71\u0a2c|\u0935\u0947\u092c\u0938\u093e\u0907\u091f", u)
