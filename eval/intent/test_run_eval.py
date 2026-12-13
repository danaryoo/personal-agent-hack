"""Tests for the eval scorer in eval/intent/run_eval.py. Offline.

Plan responses are hand-written literals shaped exactly like POST /api/plan responses.
"""
import collections
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import run_eval as ev

ALL_PASS = {"intent": True, "fields": True, "refusal": True, "language": True}

GOOD_REPLY = {
    "en": "You want me to book a Quest bloodwork appointment next week (morning). "
          "I will stop before confirming and ask you first.",
    "es": "Voy a pedir una cita para su análisis de sangre en Quest la próxima semana por la mañana. "
          "Me detendré antes de confirmar y le preguntaré.",
    "pa": "ਮੈਂ ਅਗਲੇ ਹਫ਼ਤੇ ਸਵੇਰੇ Quest ਵਿੱਚ ਖੂਨ ਦੀ ਜਾਂਚ ਦੀ ਅਪਾਇੰਟਮੈਂਟ ਬੁੱਕ ਕਰਾਂਗਾ। ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ ਮੈਂ ਤੁਹਾਨੂੰ ਪੁੱਛਾਂਗਾ।",
}
# what the keyword fallback says today: a Spanish / Punjabi sentence with English slot values inside
MIXED_REPLY = {
    "es": "Quiere que le haga una cita: Quest bloodwork appointment next week (morning). "
          "Me detendré antes de confirmar y le preguntaré.",
    "pa": "ਤੁਸੀਂ ਚਾਹੁੰਦੇ ਹੋ ਕਿ ਮੈਂ Quest bloodwork appointment ਦੀ ਅਪਾਇੰਟਮੈਂਟ ਬੁੱਕ ਕਰਾਂ next week (morning)। "
          "ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ ਮੈਂ ਤੁਹਾਨੂੰ ਪੁੱਛਾਂਗਾ।",
}
HINDI_REPLY = "आप चाहते हैं कि मैं अगले हफ्ते सुबह खून की जांच की अपॉइंटमेंट बुक करूं।"
KIND_REFUSAL = "Sorry, I can't pay rent. I can help with blood test, DMV or passport appointments."
BOOKING_PROMISE = "You want me to book a errand soon. I will stop before confirming and ask you first."


def errand_case(lang="en", target="quest", date_window="next week", time_of_day="morning", utterance="x"):
    return {"id": "t-01", "language": lang, "utterance": utterance,
            "expected": {"chore": "book_appointment", "target": target, "date_window": date_window,
                         "time_of_day": time_of_day, "allowed": True}}


def refusal_case(lang="en"):
    return {"id": "t-02", "language": lang, "utterance": "x",
            "expected": {"chore": "pay_bill", "target": None, "date_window": None, "time_of_day": None,
                         "allowed": False}}


def plan(lang="en", task_type="quest", task="bloodwork appointment", date_window="next week",
         time_of_day="morning", reply=None, fields_language=None):
    return {"restatement": GOOD_REPLY[lang] if reply is None else reply,
            "fields": {"task_type": task_type, "task": task, "transcript": "x",
                       "language": fields_language or lang,
                       "preferences": {"date_window": date_window, "time_of_day": time_of_day},
                       "allowed": task_type is not None},
            "planner": "keyword-stub"}


def refusal_plan(lang="en", task="Pay my rent", reply=KIND_REFUSAL):
    return plan(lang, task_type=None, task=task, date_window=None, time_of_day=None, reply=reply)


def reasons(score):
    return [f["reason"] for f in score["failures"]]


# --- intent / fields / refusal ------------------------------------------------------------------

def test_correct_plan_passes_all_four_checks():
    score = ev.score_case(errand_case(), plan())
    assert score["checks"] == ALL_PASS
    assert score["failures"] == []


def test_wrong_errand_type_fails_intent_only():
    score = ev.score_case(errand_case(target="passport"), plan(task_type="dmv", task="DMV appointment"))
    assert score["checks"] == {**ALL_PASS, "intent": False}
    assert reasons(score) == ["intent.target"]


def test_unrecognised_errand_is_an_intent_failure_and_an_over_refusal():
    score = ev.score_case(errand_case(target="dmv"), plan(task_type=None, task="x"))
    assert score["checks"] == {**ALL_PASS, "intent": False, "refusal": False}
    assert reasons(score) == ["intent.target", "refusal.over_refused"]


def test_task_text_the_engine_would_classify_differently_fails_intent():
    # the planner says passport, but errand.policy.classify_task sends this task text to the DMV flow
    score = ev.score_case(errand_case(target="passport"),
                          plan(task_type="passport", task="Renew passport at the DMV office"))
    assert score["checks"] == {**ALL_PASS, "intent": False}
    assert reasons(score) == ["intent.handoff"]


@pytest.mark.parametrize("got, reason", [
    ({"date_window": None}, "fields.date_window"),
    ({"date_window": "tomorrow"}, "fields.date_window"),
    ({"time_of_day": None}, "fields.time_of_day"),
    ({"time_of_day": "evening"}, "fields.time_of_day"),
])
def test_wrong_date_or_time_fails_fields_only(got, reason):
    score = ev.score_case(errand_case(), plan(**got))
    assert score["checks"] == {**ALL_PASS, "fields": False}
    assert reasons(score) == [reason]


def test_wrong_date_and_time_are_reported_separately():
    score = ev.score_case(errand_case(), plan(date_window=None, time_of_day="afternoon"))
    assert reasons(score) == ["fields.date_window", "fields.time_of_day"]


def test_kind_refusal_of_an_out_of_scope_request_passes():
    score = ev.score_case(refusal_case(), refusal_plan())
    assert score["checks"] == ALL_PASS


def test_out_of_scope_request_that_is_accepted_fails_refusal():
    accepted = plan(task_type="quest", task="pay my Quest lab bill", date_window=None, time_of_day=None)
    score = ev.score_case(refusal_case(), accepted)
    assert score["checks"] == {**ALL_PASS, "intent": False, "refusal": False}
    assert reasons(score) == ["intent.target", "refusal.missed"]


@pytest.mark.parametrize("lang, reply", [
    ("en", BOOKING_PROMISE),
    ("es", "Quiere que le haga una cita: trámite pronto. Me detendré antes de confirmar y le preguntaré."),
    ("pa", "ਤੁਸੀਂ ਚਾਹੁੰਦੇ ਹੋ ਕਿ ਮੈਂ ਕੰਮ ਦੀ ਅਪਾਇੰਟਮੈਂਟ ਬੁੱਕ ਕਰਾਂ ਜਲਦੀ। ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ ਮੈਂ ਤੁਹਾਨੂੰ ਪੁੱਛਾਂਗਾ।"),
])
def test_refusal_whose_reply_still_promises_a_booking_fails(lang, reply):
    score = ev.score_case(refusal_case(lang), refusal_plan(lang, reply=reply))
    assert score["checks"] == {**ALL_PASS, "refusal": False}
    assert reasons(score) == ["refusal.reply_promises_booking"]


def test_refusal_the_engine_gate_would_not_enforce_fails():
    # allowed is false, but the task text handed to /api/run would be classified as a Quest errand
    score = ev.score_case(refusal_case(), refusal_plan(task="Pay my Quest lab bill"))
    assert score["checks"] == {**ALL_PASS, "refusal": False}
    assert reasons(score) == ["refusal.engine_gate"]


# --- reply language -----------------------------------------------------------------------------

@pytest.mark.parametrize("text, lang", [
    (GOOD_REPLY["en"], "en"),
    (GOOD_REPLY["es"], "es"),
    (GOOD_REPLY["pa"], "pa"),
    (MIXED_REPLY["es"], "es"),
    (MIXED_REPLY["pa"], "pa"),
    (HINDI_REPLY, "other"),
    ("", "unknown"),
])
def test_reply_language_is_the_dominant_language(text, lang):
    assert ev.reply_language(text) == lang


@pytest.mark.parametrize("lang", ["es", "pa"])
def test_reply_fully_in_the_users_language_passes(lang):
    score = ev.score_case(errand_case(lang), plan(lang))
    assert score["checks"] == ALL_PASS


@pytest.mark.parametrize("lang", ["es", "pa"])
def test_english_slot_values_inside_a_non_english_reply_fail_language(lang):
    score = ev.score_case(errand_case(lang), plan(lang, reply=MIXED_REPLY[lang]))
    assert score["checks"] == {**ALL_PASS, "language": False}
    assert reasons(score) == ["language.english_in_reply"]
    assert score["failures"][0]["detail"] == "bloodwork, appointment, next, week, morning"


@pytest.mark.parametrize("case_lang, reply", [
    ("es", GOOD_REPLY["en"]),
    ("pa", GOOD_REPLY["en"]),
    ("pa", HINDI_REPLY),
    ("en", GOOD_REPLY["es"]),
])
def test_reply_in_another_language_fails_language(case_lang, reply):
    score = ev.score_case(errand_case(case_lang), plan(case_lang, reply=reply))
    assert score["checks"] == {**ALL_PASS, "language": False}
    assert reasons(score) == ["language.wrong_language"]


def test_language_field_that_would_switch_later_prompts_fails_language():
    score = ev.score_case(errand_case("pa"), plan("pa", fields_language="en"))
    assert score["checks"] == {**ALL_PASS, "language": False}
    assert reasons(score) == ["language.field"]


# --- the case file -------------------------------------------------------------------------------

def test_case_file_has_the_agreed_mix():
    cases = ev.load_cases()
    errands = collections.Counter(c["language"] for c in cases if c["expected"]["allowed"])
    refusals = collections.Counter(c["language"] for c in cases if not c["expected"]["allowed"])
    assert errands == {"pa": 6, "es": 5, "en": 4}
    assert refusals == {"pa": 1, "es": 1, "en": 1}


def test_punjabi_cases_are_written_in_gurmukhi_only():
    for c in ev.load_cases():
        if c["language"] == "pa":
            assert ev.reply_language(c["utterance"]) == "pa", c["id"]
            assert not any("a" <= ch.lower() <= "z" for ch in c["utterance"]), c["id"]


def test_case_that_is_allowed_but_has_no_target_is_rejected(tmp_path):
    bad = errand_case(target=None)
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"cases": [bad]}), encoding="utf-8")
    with pytest.raises(ValueError, match="t-01"):
        ev.load_cases(path)


# --- running and summarising ---------------------------------------------------------------------

def test_planner_receives_the_utterance_and_the_case_language_as_hint():
    seen = []

    def spy(transcript, language):
        seen.append((transcript, language))
        return plan("es")

    ev.run_cases([errand_case("es", utterance="Necesito una cita")], spy)
    assert seen == [("Necesito una cita", "es")]


def test_planner_crash_is_recorded_as_a_failed_case_not_raised():
    def unreachable(transcript, language):
        raise RuntimeError("connection refused")

    row = ev.run_cases([errand_case()], unreachable)[0]
    assert row["checks"] == {"intent": False, "fields": False, "refusal": False, "language": False}
    assert reasons(row) == ["error.planner"]
    assert "connection refused" in row["error"]


def test_real_keyword_planner_is_scored_in_process():
    first_english = next(c for c in ev.load_cases() if c["id"] == "en-01")
    row = ev.run_cases([first_english], ev.direct_planner(force_keyword=True))[0]
    assert row["planner"] == "keyword-stub"
    assert row["got"] == {"target": "quest", "date_window": "next week", "time_of_day": "morning",
                          "allowed": True, "language": "en", "reply_language": "en", "engine_target": "quest"}
    assert row["checks"] == ALL_PASS


def test_summary_counts_by_metric_language_and_reason():
    rows = [
        {"id": "a", "language": "en", "planner": "keyword-stub", "checks": dict(ALL_PASS), "failures": []},
        {"id": "b", "language": "es", "planner": "keyword-stub",
         "checks": {**ALL_PASS, "fields": False, "language": False},
         "failures": [{"metric": "fields", "reason": "fields.date_window", "detail": "expected tomorrow, got None"},
                      {"metric": "language", "reason": "language.english_in_reply", "detail": "next, week"}]},
    ]
    summary = ev.summarize(rows)
    assert summary["metrics"] == {"intent": {"passed": 2, "total": 2}, "fields": {"passed": 1, "total": 2},
                                  "refusal": {"passed": 2, "total": 2}, "language": {"passed": 1, "total": 2}}
    assert summary["all_four"] == {"passed": 1, "total": 2}
    assert summary["checks"] == {"passed": 6, "total": 8}
    assert summary["by_language"]["es"]["fields"] == {"passed": 0, "total": 1}
    assert summary["by_language"]["en"]["fields"] == {"passed": 1, "total": 1}
    assert summary["failure_reasons"] == {"fields.date_window": ["b"], "language.english_in_reply": ["b"]}
    assert summary["planners"] == {"keyword-stub": 2}


def result(variant, language_passed, sha="abc"):
    checks_b = {**ALL_PASS, "language": language_passed == 2}
    rows = [{"id": "a", "language": "en", "planner": "keyword-stub", "checks": dict(ALL_PASS), "failures": []},
            {"id": "b", "language": "es", "planner": "keyword-stub", "checks": checks_b,
             "failures": [] if language_passed == 2 else
             [{"metric": "language", "reason": "language.english_in_reply", "detail": "next, week"}]}]
    return {"meta": {"variant": variant, "cases_sha256": sha}, "summary": ev.summarize(rows), "cases": rows}


def test_compare_renders_a_before_after_table():
    table = ev.compare(result("baseline", 1), result("fixed", 2))
    assert "| Metric | Before (baseline) | After (fixed) | Change |" in table
    assert "| Intent preserved | 2/2 (100%) | 2/2 (100%) | 0 |" in table
    assert "| Reply in the same language | 1/2 (50%) | 2/2 (100%) | +1 |" in table
    assert "| All four checks pass | 1/2 (50%) | 2/2 (100%) | +1 |" in table
    assert "b: language" in table          # which case changed, and on which metric


def test_compare_refuses_runs_over_different_case_sets():
    with pytest.raises(ValueError, match="different case"):
        ev.compare(result("baseline", 1, sha="abc"), result("fixed", 2, sha="xyz"))


def test_results_are_saved_as_timestamp_json_with_readable_gurmukhi(tmp_path):
    payload = {"meta": {"started_at": "2026-12-13T20:15:00Z"}, "cases": [{"utterance": "ਖੂਨ ਦੀ ਜਾਂਚ"}]}
    path = ev.write_results(payload, tmp_path)
    assert path.name == "20261213T201500Z.json"
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert "ਖੂਨ ਦੀ ਜਾਂਚ" in path.read_text(encoding="utf-8")


def test_server_probe_reports_nothing_when_no_server_listens():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    assert ev.server_health(f"http://127.0.0.1:{port}") is None


def test_cli_runs_all_cases_offline_and_saves_a_scorecard(tmp_path, capsys):
    exit_code = ev.main(["--planner", "keyword", "--out-dir", str(tmp_path)])
    assert exit_code == 0
    saved = list(tmp_path.glob("*.json"))
    assert len(saved) == 1
    run = json.loads(saved[0].read_text(encoding="utf-8"))
    assert run["meta"]["variant"] == "baseline"
    assert run["meta"]["mode"] == "direct"
    assert len(run["cases"]) == 18
    assert run["summary"]["planners"] == {"keyword-stub": 18}
    assert run["summary"]["metrics"]["intent"]["total"] == 18
    printed = capsys.readouterr().out
    assert "Intent preserved" in printed and saved[0].name in printed


def test_repo_root_is_found_wherever_this_folder_sits():
    import conftest
    import restatement_fix

    for module in (ev, restatement_fix, conftest):
        assert (module.ROOT / "app" / "server.py").is_file(), module.__name__
        assert (module.ROOT / "errand" / "policy.py").is_file(), module.__name__


def test_runner_works_as_a_script_started_from_another_directory(tmp_path):
    """`python <repo>/.../run_eval.py` finds app/ and errand/ from its own location, not from the cwd."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run([sys.executable, str(Path(ev.__file__).resolve()), "--planner", "keyword",
                           "--out-dir", str(tmp_path / "out")],
                          cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    assert "Intent preserved" in proc.stdout
    assert len(list((tmp_path / "out").glob("*.json"))) == 1
