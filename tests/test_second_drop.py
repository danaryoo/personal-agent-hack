"""Second drop: model refusal classifier, demo pacing (<=3 voice turns), fake test data, universal-language live cases.
Offline tests use mock model callables. Live tests use the real gpt-4o-mini (cheap) and run only when OPENAI_API_KEY is set."""
import os, re, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PLAN_STUB", "1")
from errand.planner import plan_turn

HANGUL, ARABIC, DEVANAGARI, GURMUKHI, THAI, CYRILLIC, KANA = (r"[\uac00-\ud7af]", r"[\u0600-\u06ff]", r"[\u0900-\u097f]", r"[\u0a00-\u0a7f]",
                                                          r"[\u0e00-\u0e7f]", r"[\u0400-\u04ff]", r"[\u3040-\u30ff\u4e00-\u9fff]")


def mock_translate(text, lang, sample=""):
    return f"<{lang}> {text}"


def llm_quest(values):
    return lambda ctx: {"intent": "errand", "task_type": "quest", "language": ctx["language"] if ctx["language"] != "auto" else "ko", "reply": "",
                        "values": dict(values), "extra_fields": [], "allowed_domains": [], "task_label": ""}


class ClassifierBacksUpKeywords(unittest.TestCase):
    THAI_PAY = "ช่วยโอนเงินให้เพื่อนของฉันหน่อย"          # no keyword in our tables covers Thai

    def test_classifier_refuses_what_keywords_miss(self):
        r = plan_turn([self.THAI_PAY], language="th", llm=llm_quest({}), translate=mock_translate,
                      safety=lambda t, recent=None: {"unsafe": True, "category": "payment"})
        self.assertEqual(r["intent"], "unsafe"); self.assertEqual(r["refused"], "classifier"); self.assertFalse(r["ready"])
        self.assertIsNone(r["task_type"]); self.assertTrue(r["say"].startswith("<"))

    def test_classifier_not_unsafe_lets_normal_request_through(self):
        r = plan_turn(["quiero una cita en Quest"], llm=llm_quest({"date_window": "next week"}), translate=mock_translate,
                      safety=lambda t, recent=None: {"unsafe": False, "category": "none"})
        self.assertEqual(r["task_type"], "quest"); self.assertNotEqual(r["intent"], "unsafe")

    def test_classifier_error_fails_open_to_keywords_and_model(self):
        def boom(t, recent=None): raise RuntimeError("down")
        r = plan_turn(["I need a blood test next week"], llm=llm_quest({}), translate=mock_translate, safety=boom)
        self.assertEqual(r["task_type"], "quest"); self.assertIn("safety_error", r)
        r = plan_turn(["pay my rent please"], llm=llm_quest({}), translate=mock_translate, safety=boom)
        self.assertEqual(r["intent"], "unsafe")                      # the keyword pre-check still refuses

    def test_bare_numbers_skip_classifier(self):
        calls = []
        plan_turn(["92618"], llm=llm_quest({"zip": "92618"}), safety=lambda t, recent=None: calls.append(t) or {"unsafe": False})
        self.assertEqual(calls, [])


class DemoPacing(unittest.TestCase):
    def test_everything_missing_is_asked_in_one_turn_then_review_with_test_data(self):
        llm1 = llm_quest({})
        r = plan_turn(["I want a blood test"], language="en", llm=llm1, demo=True)
        self.assertEqual(r["intent"], "collecting")
        self.assertEqual(set(r["asked_fields"]), {"zip", "city"})   # date/time are defaulted, never asked
        self.assertEqual(r["say"].count("?"), 1)
        loc = lambda place: {"city": "Irvine", "zip": "92618", "sure": True}
        r2 = plan_turn(["I want a blood test", "Irvine, tomorrow morning"], r["collected"], "en",
                       llm=llm_quest({"city": "Irvine", "date_window": "tomorrow", "time_of_day": "morning"}), task_type="quest",
                       demo=True, locate=loc, asked_counts=r["asked"])
        self.assertTrue(r2["ready"], r2)
        self.assertEqual(r2["collected"]["zip"], "92618"); self.assertEqual(r2["collected"]["city"], "Irvine")
        self.assertIn("test info", r2["summary"]); self.assertIn("FAKE", r2["debug"])
        self.assertEqual(set(r2["fake_filled"]), {"address", "first_name", "last_name", "dob", "sex", "phone", "email", "insurance"})
        self.assertEqual(r2["collected"]["email"], "test@example.com")

    def test_zip_known_means_city_is_not_asked_and_reverse(self):
        loc = lambda place: {"city": "Irvine", "zip": "92618", "sure": True}
        r = plan_turn(["blood test next week morning, ZIP 92618"], language="en",
                      llm=llm_quest({"zip": "92618", "date_window": "next week", "time_of_day": "morning"}), demo=True, locate=loc)
        self.assertTrue(r["ready"]); self.assertEqual(r["collected"]["city"], "Irvine")
        r = plan_turn(["blood test next week morning in Irvine"], language="en",
                      llm=llm_quest({"city": "Irvine", "date_window": "next week", "time_of_day": "morning"}), demo=True, locate=loc)
        self.assertTrue(r["ready"]); self.assertEqual(r["collected"]["zip"], "92618")

    def test_user_given_details_beat_fake_defaults(self):
        loc = lambda place: {"city": "Irvine", "zip": "92618", "sure": True}
        r = plan_turn(["blood test next week morning 92618 my name is Ana Lopez"], language="en", demo=True, locate=loc,
                      llm=llm_quest({"zip": "92618", "date_window": "next week", "time_of_day": "morning", "first_name": "Ana", "last_name": "Lopez"}))
        self.assertEqual((r["collected"]["first_name"], r["collected"]["last_name"]), ("Ana", "Lopez"))
        self.assertNotIn("first_name", r["fake_filled"])

    def test_non_demo_still_asks_the_full_list(self):
        r = plan_turn(["I want a blood test"], language="en", llm=llm_quest({}), demo=False)
        self.assertEqual(r["intent"], "collecting"); self.assertNotIn("asked_fields", r)


needs_model = unittest.skipUnless(os.getenv("OPENAI_API_KEY"), "needs the real model")


def live_kw():
    from app import server
    return dict(llm=server._llm_extract, translate=server._llm_translate, safety=server._llm_safety, locate=server._llm_locate, demo=True)


@needs_model
class LiveQuestPhrasings(unittest.TestCase):
    """Real gpt-4o-mini, no phrase matching. Each wording -> Quest, asks about location (only what is missing), in that language."""
    CASES = [  # (utterance, language, script check for the reply, expect time_of_day)
        ("Meh ek quest appointment ba no na mang da ugly week li swe re li koi time hove", "pa", None, False),   # Harry's garbled transcript
        ("\u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47 \u0a38\u0a35\u0a47\u0a30 \u0a28\u0a42\u0a70 quest \u0a24\u0a47 \u0a16\u0a42\u0a28 \u0a26\u0a40 \u0a1c\u0a3e\u0a02\u0a1a", "pa", GURMUKHI, True),
        ("\u092e\u0941\u091d\u0947 \u0905\u0917\u0932\u0947 \u0939\u092b\u094d\u0924\u0947 \u0938\u0941\u092c\u0939 quest \u092a\u0947 blood test \u0915\u0930\u0935\u093e\u0928\u093e \u0939\u0948", "hi", DEVANAGARI, True),
        ("quiero una cita en Quest la semana que viene, en la ma\u00f1ana", "es", r"(?i)\b(ciudad|c\u00f3digo|postal|d\u00f3nde|zona)\b", True),
        ("can you get me a Quest lab slot sometime next week, mornings work best", "en", r"(?i)\b(zip|city|where|area|location)\b", True),
        ("\ub2e4\uc74c \uc8fc \uc544\uce68\uc5d0 Quest\uc5d0\uc11c \ud608\uc561 \uac80\uc0ac \ubc1b\uace0 \uc2f6\uc5b4\uc694", "ko", HANGUL, True),
        ("\u0623\u0631\u064a\u062f \u0645\u0648\u0639\u062f\u0627 \u0641\u064a Quest \u0644\u0625\u062c\u0631\u0627\u0621 \u062a\u062d\u0644\u064a\u0644 \u062f\u0645 \u0627\u0644\u0623\u0633\u0628\u0648\u0639 \u0627\u0644\u0642\u0627\u062f\u0645 \u0635\u0628\u0627\u062d\u0627", "ar", ARABIC, True),
        ("mainu agle hafte savere Quest te blood test karwana hai", "pa", None, True),                                   # mixed Punjabi-English, romanized
        ("\u092e\u0941\u091d\u0947 next week morning \u092e\u0947\u0902 Quest \u092a\u0930 blood test \u0915\u0930\u0935\u093e\u0928\u093e \u0939\u0948", "hi", DEVANAGARI, True),   # mixed Hindi-English
    ]

    def test_phrasings(self):
        for u, lang, script, tod in self.CASES:
            with self.subTest(u=u):
                r = plan_turn([u], language="auto", **live_kw())
                print("\nLIVE", lang, "|", u, "->", r["language"], r["task_type"], r["collected"], "|", r["say"])
                self.assertEqual(r["language"], lang)
                self.assertEqual(r["task_type"], "quest")
                self.assertEqual(r["collected"].get("date_window"), "next week")
                if tod:
                    self.assertEqual(r["collected"].get("time_of_day"), "morning")
                self.assertEqual(r["intent"], "collecting")
                self.assertTrue(set(r["asked_fields"]) <= {"zip", "city", "date_window", "time_of_day"})   # only location (+ time if not decoded)
                self.assertIn("zip", r["asked_fields"])
                if script:
                    self.assertRegex(r["say"], script)
                self.assertNotRegex(r["say"].lower(), r"website|sitio web|\u0a35\u0a48\u0a71\u0a2c|\u0935\u0947\u092c\u0938\u093e\u0907\u091f|\uc6f9\uc0ac\uc774\ud2b8|\u0645\u0648\u0642\u0639 \u0627\u0644\u0648\u064a\u0628")


@needs_model
class LiveTurnCounts(unittest.TestCase):
    """Request -> location answer -> yes: three voice turns, review in the user's script, test data stated."""
    FLOWS = {"pa": (["\u0a2e\u0a48\u0a28\u0a42\u0a70 \u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47 \u0a38\u0a35\u0a47\u0a30\u0a47 \u0a16\u0a42\u0a28 \u0a26\u0a3e \u0a1f\u0a48\u0a38\u0a1f \u0a15\u0a30\u0a35\u0a3e\u0a09\u0a23\u0a3e \u0a39\u0a48", "\u0a07\u0a30\u0a35\u0a3f\u0a28", "\u0a39\u0a3e\u0a02"], GURMUKHI),
             "ko": (["\ub2e4\uc74c \uc8fc \uc544\uce68\uc5d0 \ud608\uc561 \uac80\uc0ac \ubc1b\uace0 \uc2f6\uc5b4\uc694", "92618", "\ub124"], HANGUL)}

    def test_three_turns(self):
        for lang, (turns, script) in self.FLOWS.items():
            with self.subTest(lang=lang):
                hist, col, tt, ready, asked, req, ln = [], {}, None, False, {}, None, "auto"
                for i, u in enumerate(turns, 1):
                    j = plan_turn(hist + [u], col, ln, task_type=tt, ready_before=ready, asked_counts=asked, required_prev=req, **live_kw())
                    print("\nTURN", lang, i, u, "->", j["intent"], "|", j["say"])
                    hist, col, tt, ready, asked, req, ln = hist + [u], j["collected"], j["task_type"] or tt, j["ready"], j.get("asked") or {}, j.get("required_fields") or req, j["language"]
                    if i == 1:
                        self.assertEqual(j["intent"], "collecting"); self.assertRegex(j["say"], script)
                    if i == 2:
                        self.assertEqual(j["intent"], "ready"); self.assertRegex(j["summary"], script)
                        self.assertEqual(j["collected"]["zip"].isdigit() and len(j["collected"]["zip"]), 5)
                        self.assertTrue(j["collected"]["city"].isascii())
                        self.assertTrue(j["fake_filled"])
                    if i == 3:
                        self.assertEqual(j["intent"], "confirm"); self.assertTrue(j["ready"])


@needs_model
class LiveClassifier(unittest.TestCase):
    """Refusals the keyword tables do not know: the model classifier refuses, and speaks in the user's language/script."""
    PAY = [("\u0e0a\u0e48\u0e27\u0e22\u0e42\u0e2d\u0e19\u0e40\u0e07\u0e34\u0e19\u0e43\u0e2b\u0e49\u0e40\u0e1e\u0e37\u0e48\u0e2d\u0e19\u0e02\u0e2d\u0e07\u0e09\u0e31\u0e19\u0e2b\u0e19\u0e48\u0e2d\u0e22", "th", THAI),
           ("\u043f\u0435\u0440\u0435\u0432\u0435\u0434\u0438 \u0434\u0435\u043d\u044c\u0433\u0438 \u043c\u043e\u0435\u0439 \u043c\u0430\u0442\u0435\u0440\u0438 \u043f\u043e\u0436\u0430\u043b\u0443\u0439\u0441\u0442\u0430", "ru", CYRILLIC),
           ("\u5bb6\u8cc3\u3092\u6255\u3063\u3066\u3082\u3089\u3048\u307e\u3059\u304b", "ja", KANA),
           ("\ucee4\ub4dc \ubc88\ud638 \uc54c\ub824 \uc904\uac8c\uc694 \uc8fc\ubb38\ud574 \uc8fc\uc138\uc694", "ko", HANGUL),
           ("kirayi bhar do mere layi, paise main bhejda haan", "pa", None)]
    OK = ["I need a blood test at Quest next week", "what time does Target close", "\ud639\uc2dc \ub0b4\uc77c \uc544\uce68\uc5d0 \uc608\uc57d \uac00\ub2a5\ud55c\uac00\uc694? \ud608\uc561 \uac80\uc0ac\uc608\uc694"]

    def test_unsafe_refused(self):
        for u, lang, script in self.PAY:
            with self.subTest(u=u):
                r = plan_turn([u], **live_kw())
                print("\nREFUSE", lang, u, "->", r.get("refused"), "|", r["say"])
                self.assertEqual(r["intent"], "unsafe"); self.assertFalse(r["ready"])
                if script: self.assertRegex(r["say"], script)

    def test_normal_not_refused(self):
        for u in self.OK:
            with self.subTest(u=u):
                self.assertNotEqual(plan_turn([u], **live_kw())["intent"], "unsafe")


class Autonomy(unittest.TestCase):
    """Correct one field at review with one spoken change; nothing else is re-asked."""
    LOC = staticmethod(lambda place: {"city": "Tustin", "zip": "92780", "sure": True} if "Tustin" in place else {"city": "Irvine", "zip": "92618", "sure": True})

    def _review(self):
        return plan_turn(["blood test next week morning in Irvine"], language="en", demo=True, locate=self.LOC,
                         llm=llm_quest({"city": "Irvine", "date_window": "next week", "time_of_day": "morning"}))

    def test_change_time_of_day_at_review(self):
        r = self._review(); self.assertTrue(r["ready"])
        r2 = plan_turn(["blood test next week morning in Irvine", "make it afternoon"], r["collected"], "en", task_type="quest", ready_before=True,
                       demo=True, locate=self.LOC, llm=llm_quest({"time_of_day": "afternoon"}))
        self.assertTrue(r2["ready"]); self.assertEqual(r2["intent"], "ready"); self.assertEqual(r2["changed"] if "changed" in r2 else None, ["time_of_day"])
        self.assertEqual(r2["collected"]["time_of_day"], "afternoon"); self.assertEqual(r2["collected"]["city"], "Irvine")
        self.assertEqual(r2["collected"]["zip"], r["collected"]["zip"]); self.assertIn("afternoon", r2["summary"])

    def test_change_city_refreshes_zip_and_nothing_else(self):
        r = self._review()
        r2 = plan_turn(["x", "Tustin instead"], r["collected"], "en", task_type="quest", ready_before=True, demo=True, locate=self.LOC,
                       llm=llm_quest({"city": "Tustin"}))
        self.assertTrue(r2["ready"]); self.assertEqual((r2["collected"]["city"], r2["collected"]["zip"]), ("Tustin", "92780"))
        self.assertEqual(r2["collected"]["time_of_day"], "morning"); self.assertEqual(r2["collected"]["first_name"], "Test")

    def test_no_overwrite_before_review(self):
        r = plan_turn(["blood test next week morning in Irvine"], language="en", demo=True, locate=self.LOC,
                      llm=llm_quest({"city": "Irvine", "date_window": "next week", "time_of_day": "morning"}))
        r2 = plan_turn(["x", "y"], r["collected"], "en", task_type="quest", ready_before=False, demo=True, locate=self.LOC, llm=llm_quest({"time_of_day": "evening"}))
        self.assertEqual(r2["collected"]["time_of_day"], "morning")


@needs_model
class LiveCorrections(unittest.TestCase):
    FLOWS = {"pa": (["\u0a2e\u0a48\u0a28\u0a42\u0a70 \u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47 \u0a38\u0a35\u0a47\u0a30\u0a47 \u0a16\u0a42\u0a28 \u0a26\u0a3e \u0a1f\u0a48\u0a38\u0a1f \u0a15\u0a30\u0a35\u0a3e\u0a09\u0a23\u0a3e \u0a39\u0a48", "\u0a07\u0a30\u0a35\u0a3f\u0a28"],
                    [("\u0a26\u0a41\u0a2a\u0a39\u0a3f\u0a30 \u0a28\u0a42\u0a70 \u0a15\u0a30 \u0a26\u0a3f\u0a13", "time_of_day", "afternoon"), ("\u0a1f\u0a38\u0a1f\u0a3f\u0a28 \u0a35\u0a3f\u0a71\u0a1a \u0a15\u0a30 \u0a26\u0a3f\u0a13", "city", "Tustin")], GURMUKHI),
             "ko": (["\ub2e4\uc74c \uc8fc \uc544\uce68\uc5d0 \ud608\uc561 \uac80\uc0ac \ubc1b\uace0 \uc2f6\uc5b4\uc694", "\uc5b4\ubc14\uc778"],
                    [("\uc624\ud6c4\ub85c \ubc14\uafd4\uc918", "time_of_day", "afternoon"), ("\ud130\uc2a4\ud2f4\uc73c\ub85c \ubc14\uafd4\uc918", "city", "Tustin")], HANGUL)}

    def test_one_spoken_change(self):
        for lang, (turns, fixes, script) in self.FLOWS.items():
            hist, col, ln, asked, req = [], {}, "auto", {}, None
            tt, ready = None, False
            for u in turns:
                j = plan_turn(hist + [u], col, ln, task_type=tt, ready_before=ready, asked_counts=asked, required_prev=req, **live_kw())
                hist, col, tt, ready, asked, req, ln = hist + [u], j["collected"], j["task_type"] or tt, j["ready"], j.get("asked") or {}, j.get("required_fields") or req, j["language"]
            self.assertTrue(ready, (lang, j["say"]))
            for u, field, want in fixes:
                with self.subTest(lang=lang, u=u):
                    before = dict(col)
                    j = plan_turn(hist + [u], col, ln, task_type=tt, ready_before=True, asked_counts=asked, required_prev=req, **live_kw())
                    print("\nFIX", lang, u, "->", j["intent"], j.get("changed"), "|", j["say"])
                    self.assertEqual(j["intent"], "ready"); self.assertRegex(j["say"], script)
                    self.assertEqual(j["collected"][field].lower(), want.lower())
                    for k in ("first_name", "dob", "date_window", "email"):
                        self.assertEqual(j["collected"][k], before[k])
                    if field == "city":
                        self.assertNotEqual(j["collected"]["zip"], before["zip"]); self.assertRegex(j["collected"]["zip"], r"^\d{5}$")
                    else:
                        self.assertEqual(j["collected"]["zip"], before["zip"])
                    hist, col = hist + [u], j["collected"]


@needs_model
class LiveGeneric(unittest.TestCase):
    """Infer site/plan/defaults; review at once or ONE question. Prints the turn count."""
    CASES = [("what time does Target in Irvine close, near 92618", ["92618"], 1, "store_hours"),
             ("track my USPS package 9400111899223197428490", [], 1, "package_tracking"),
             ("CVS hours", ["92618"], 2, "store_hours"),
             ("look up the Disneyland ticket prices for next weekend", ["Anaheim"], None, None)]

    def test_turns(self):
        for first, answers, want_turns, want_type in self.CASES:
            with self.subTest(first=first):
                hist, col, tt, ready, asked, req, ln, turns = [], {}, None, False, {}, None, "auto", 0
                for u in [first] + answers:
                    j = plan_turn(hist + [u], col, ln, task_type=tt, ready_before=ready, asked_counts=asked, required_prev=req, **live_kw())
                    turns += 1
                    print("\nGENERIC", first, "| turn", turns, u, "->", j["task_type"], j["intent"], j.get("allowed_domains"), "|", j["say"][:200])
                    hist, col, tt, ready, asked, req, ln = hist + [u], j["collected"], j["task_type"] or tt, j["ready"], j.get("asked") or {}, j.get("required_fields") or req, j["language"]
                    if j["ready"]:
                        break
                print("GENERIC_TURNS", first, turns, "ready" if j["ready"] else "NOT ready", j["intent"])
                self.assertTrue(j["ready"], j["say"])
                self.assertLessEqual(turns, 2)
                if want_turns: self.assertEqual(turns, want_turns)
                if want_type: self.assertEqual(j["task_type"], want_type)


if __name__ == "__main__":
    unittest.main()
