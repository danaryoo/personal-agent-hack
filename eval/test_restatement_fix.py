"""Tests for the ONE fix (eval/restatement_fix.py): the keyword fallback's reply uses slot values in the
user's language. Offline. The utterances here are deliberately NOT the ones in cases.json."""
import json

import pytest

import restatement_fix as fix
import run_eval as ev


@pytest.fixture
def baseline():
    return ev.direct_planner(force_keyword=True)


@pytest.fixture
def fixed(baseline):
    return fix.fixed_planner(baseline)


def test_spanish_reply_states_errand_date_and_time_in_spanish(fixed):
    reply = fixed("Necesito una cita en el DMV la semana que viene por la tarde", "es")["restatement"]
    assert reply == ("Quiere que le haga una cita: DMV de California la próxima semana (por la tarde). "
                     "Me detendré antes de confirmar y le preguntaré.")


@pytest.mark.parametrize("utterance, phrases", [
    ("ਪਾਸਪੋਰਟ ਦੀ ਅਪਾਇੰਟਮੈਂਟ ਅਗਲੇ ਹਫ਼ਤੇ ਦੁਪਹਿਰ ਨੂੰ ਚਾਹੀਦੀ ਹੈ", ["ਪਾਸਪੋਰਟ", "ਅਗਲੇ ਹਫ਼ਤੇ", "(ਦੁਪਹਿਰ ਨੂੰ)"]),
    ("ਕੱਲ੍ਹ ਸਵੇਰੇ ਖੂਨ ਦਾ ਟੈਸਟ ਬੁੱਕ ਕਰ ਦਿਓ", ["ਕੁਐਸਟ ਵਿੱਚ ਖੂਨ ਦੀ ਜਾਂਚ", "ਕੱਲ੍ਹ", "(ਸਵੇਰੇ)"]),
])
def test_punjabi_reply_states_errand_date_and_time_in_gurmukhi(fixed, utterance, phrases):
    reply = fixed(utterance, "pa")["restatement"]
    for phrase in phrases:
        assert phrase in reply
    assert ev.english_words_in(reply, "pa") == []
    assert "ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ" in reply          # the stop-before-confirming sentence is still there


@pytest.mark.parametrize("utterance, language", [
    ("Quiero renovar mi pasaporte", "es"),                    # no date: "pronto", not "soon"
    ("Quiero comprar un televisor", "es"),                    # unsupported: no "errand"
    ("ਮੈਨੂੰ ਨਵਾਂ ਫ਼ੋਨ ਖਰੀਦ ਦਿਓ", "pa"),                        # unsupported, Punjabi
])
def test_no_english_words_remain_in_spanish_or_punjabi_replies(fixed, utterance, language):
    reply = fixed(utterance, language)["restatement"]
    assert ev.reply_language(reply) == language
    assert ev.english_words_in(reply, language) == []


@pytest.mark.parametrize("utterance, language", [
    ("Book me a DMV appointment tomorrow afternoon", "en"),
    ("Pay my phone bill", "en"),
    ("Je voudrais un rendez-vous pour mon passeport", "fr"),   # unknown language hint: English, as today
])
def test_english_wording_is_unchanged(baseline, fixed, utterance, language):
    assert fixed(utterance, language) == baseline(utterance, language)


def test_english_reply_literal_is_what_the_server_says_today(fixed):
    reply = fixed("Book me a DMV appointment tomorrow afternoon", "en")["restatement"]
    assert reply == ("You want me to book a CA DMV appointment tomorrow (afternoon). "
                     "I will stop before confirming and ask you first.")


@pytest.mark.parametrize("utterance, language", [
    ("Necesito una cita en el DMV la semana que viene por la tarde", "es"),
    ("ਕੱਲ੍ਹ ਸਵੇਰੇ ਖੂਨ ਦਾ ਟੈਸਟ ਬੁੱਕ ਕਰ ਦਿਓ", "pa"),
])
def test_only_the_reply_changes_not_the_fields_or_planner(baseline, fixed, utterance, language):
    before, after = baseline(utterance, language), fixed(utterance, language)
    assert after["fields"] == before["fields"]
    assert after["planner"] == before["planner"] == "keyword-stub"
    assert after["restatement"] != before["restatement"]


def test_answers_from_the_llm_planner_pass_through_untouched():
    llm_answer = {"restatement": "Voy a reservar su cita.", "planner": "gpt-4o-mini",
                  "fields": {"task_type": "quest", "task": "bloodwork", "transcript": "x", "language": "es",
                             "preferences": {"date_window": None, "time_of_day": None}, "allowed": True}}
    assert fix.fixed_planner(lambda transcript, language: llm_answer)("x", "es") == llm_answer


def test_cli_fixed_variant_runs_the_cases_through_the_fix(tmp_path):
    assert ev.main(["--variant", "fixed", "--planner", "keyword", "--out-dir", str(tmp_path)]) == 0
    run = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert run["meta"]["variant"] == "fixed"
    assert run["meta"]["mode"] == "direct"
    first_spanish = next(c for c in run["cases"] if c["id"] == "es-01")
    assert "la próxima semana (por la mañana)" in first_spanish["plan"]["restatement"]
