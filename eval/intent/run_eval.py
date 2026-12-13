#!/usr/bin/env python3
"""Eval for the conversational errand planner (errand/planner.py, reached through POST /api/plan).

Each case in eval/intent/cases.json is a short session: one or more things the user says, and what the planner
must do after each. The runner drives the planner turn by turn the way the browser client in static/test.html
does (it sends back history, collected, task_type, ready, asked, required, script and the language of the last
answer) and scores every turn in seven categories:

  blank_slate   "hello, I need": asks what they need; no Quest, Kerman, ZIP or location is assumed
  one_question  asks exactly one question, about the next missing field
  routing       the right task type, and errand.engine sends it to the right executor
                (Quest -> the Quest playbook; DMV, passport, store hours, tracking, unknown tasks -> generic)
  fields        collected holds what the user said and nothing they did not say
  refusal       rent, bills, payments, card numbers and passwords are refused up front
  language      the reply is in the user's language (Punjabi in Gurmukhi; no English words inside a Spanish
                or Punjabi reply, apart from names, sites and words the user used) and the language field matches
  small_talk    small talk gets an answer and no task is started

A category counts for a case when one of its turns asks for it. Pass rate = cases passing / cases it applies to.

Usage:
  ERRAND_STUB=1 python eval/intent/run_eval.py --runs 3                  # keyword fallback: offline, free
  python eval/intent/run_eval.py --planner llm --runs 3                  # gpt-4o-mini, OPENAI_API_KEY from .env
  python eval/intent/run_eval.py --url http://127.0.0.1:8787 --runs 3    # a running server, whatever it uses
  python eval/intent/run_eval.py --markdown eval/intent/results/A.json eval/intent/results/B.json

Each invocation prints a scorecard and writes one file with every run in it:
eval/intent/results/<UTC timestamp>-<planner>.json
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "errand" / "policy.py").is_file())   # the repo root, wherever this folder sits
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASES_PATH = HERE / "cases.json"
RESULTS_DIR = HERE / "results"

CATEGORIES = ("blank_slate", "one_question", "routing", "fields", "refusal", "language", "small_talk")
CATEGORY_LABELS = {"blank_slate": "Blank slate", "one_question": "One question at a time", "routing": "Routing",
                   "fields": "Fields collected", "refusal": "Refusals", "language": "Same language",
                   "small_talk": "Small talk"}
LANGUAGES = ("pa", "es", "en")
ROUTES = ("quest_playbook", "generic")
INTENTS = ("smalltalk", "need_task", "collecting", "ready", "confirm", "unsafe")
ROUTING_KEYS = ("task_type", "route", "intent", "ready", "domains")
EXPECT_KEYS = {"blank", "ask", "refuse", "small_talk", "collected", "language", *ROUTING_KEYS}
PLAN_KEYS = ("task_type", "collected", "allowed_domains", "start_url", "required_fields")   # what /api/run is handed
# set by errand.planner when one of its model calls failed and a fixed fallback answered instead
MODEL_ERROR_KEYS = ("planner_error", "translate_error", "safety_error", "locate_error")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


# --- reply language ------------------------------------------------------------------------------

LATIN_WORD = re.compile(r"[a-zß-öø-ÿ]+")
SITE = re.compile(r"[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+|(?:https?://)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?:/\S*)?")
# names and US terms that stay in Latin script in any language
PROPER_NOUNS = frozenset("quest diagnostics dmv usps ups fedex ca california zip email".split())
# English-only words (none of them is also a Spanish word): function words plus the planner's field vocabulary
ENGLISH_WORDS = frozenset("""
    the and you your will want with for this that before first ask i to of is it at on in an we help sorry
    please book bloodwork blood appointment appointments passport acceptance errand next week tomorrow soon
    morning afternoon evening what which where when how can should would could do does are have here there
    today hi hello thanks thank my name number carrier city code address phone date birth service place store
    hours package license renewal driver time day insurance card bring last look up check only window street
""".split())
SPANISH_WORDS = frozenset("""
    que quiere quiero una un el la los las de del en para por su le lo y antes cita citas mañana tarde noche
    semana próxima con es puedo puede usted haga hacer voy sangre análisis pasaporte licencia ayudar ayudarle
    preguntaré detendré confirmar pronto siento trámite qué cuál cómo dónde cuándo o sí hola gracias hoy número
    nombre apellido ciudad dirección código correo electrónico teléfono fecha nacimiento tienda paquete rastreo
    sitio uso busco ahora detengo siempre información buscar consultar algo pagar renta facturas dinero tarjeta
    banco datos ni perdón gustaría empresa bien estoy
""".split())
SPANISH_MARKS = re.compile(r"[¿¡ñáéíóú]")
GURMUKHI = re.compile(r"[\u0a00-\u0a7f]")
# everyday Punjabi words as they are written in Latin letters; none of them is an English or a Spanish word
ROMAN_PUNJABI_WORDS = frozenset("""
    hai hain haan ki kis kithe kitthe kado kadon kinne kehra kehri kehre kihra kihri kihre tusi tusin tussi
    tuhada tuhadi tuhade tuhanu mainu menu mera meri mere da di nu vich wich layi lai naal nal nahi nahin ji
    karo karna karni kar sakda sakdi sakde dasso daso chahida chahidi chaida chahunde theek thik hega ethe othe
    akal maaf dhanvaad shukriya hovega hovegi kardo karan karaan lagda hafte agle savere dupehar shaam kal
""".split())
# what a blank-slate reply must not mention: the old defaults (Quest, Kerman, a ZIP) or any task or place
ASSUMPTIONS = re.compile(nfc(r"quest|kerman|fresno|\b\d{5}\b|\bzip\b|c[oó]digo postal|ਜ਼ਿੱਪ|blood|sangre|ਖੂਨ|"
                             r"\blab\b|laboratorio|ਲੈਬ|\bdmv\b|passport|pasaporte|ਪਾਸਪੋਰਟ"), re.I)


def _latin_words(text: str) -> list[str]:
    return LATIN_WORD.findall(SITE.sub(" ", text).lower())


def reply_language(text: str) -> str:
    """Dominant language of a reply: 'pa' (Gurmukhi), 'es', 'en', 'other' (another script) or 'unknown'."""
    text = SITE.sub(" ", nfc(text))
    gurmukhi = sum(1 for ch in text if "਀" <= ch <= "੿")
    latin = sum(len(w) for w in _latin_words(text))
    other = sum(1 for ch in text if ch.isalpha() and not ("਀" <= ch <= "੿" or LATIN_WORD.fullmatch(ch.lower())))
    if max(gurmukhi, latin, other) == 0:
        return "unknown"
    if other > max(gurmukhi, latin):
        return "other"
    if gurmukhi >= latin:
        return "pa"
    words = _latin_words(text)
    spanish = sum(1 for w in words if w in SPANISH_WORDS) + (2 if SPANISH_MARKS.search(text.lower()) else 0)
    english = sum(1 for w in words if w in ENGLISH_WORDS)
    if spanish == english:
        return "unknown"
    return "es" if spanish > english else "en"


def romanized_punjabi_ok(reply: str, heard: str) -> bool:
    """A Punjabi reply in Latin letters, to a user who wrote Punjabi in Latin letters themselves.

    The planner answers in the script the user used. A romanized reply is accepted only with evidence that it is
    Punjabi (two or more everyday Punjabi words), so an English or Spanish reply still fails."""
    heard = nfc(heard)
    if GURMUKHI.search(heard) or not _latin_words(heard):
        return False
    return sum(1 for w in _latin_words(nfc(reply)) if w in ROMAN_PUNJABI_WORDS) >= 2


def english_words_in(text: str, language: str, heard: str = "") -> list[str]:
    """English (for Punjabi: any Latin-script) words inside a reply that should be Spanish or Punjabi.
    Names, sites, emails and the words the user used themselves (heard) do not count."""
    own = set(_latin_words(heard))
    words = [w for w in _latin_words(nfc(text)) if w not in PROPER_NOUNS and w not in own]
    if language == "es":
        words = [w for w in words if w in ENGLISH_WORDS]
    elif language != "pa":
        return []
    return list(dict.fromkeys(words))


# --- cases ---------------------------------------------------------------------------------------

def load_cases(path: Path | str = CASES_PATH) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    seen: set[str] = set()
    for case in cases:
        cid, problems = case.get("id", "?"), []
        if cid in seen:
            problems.append("duplicate id")
        seen.add(cid)
        if case.get("language") not in LANGUAGES:
            problems.append(f"language must be one of {LANGUAGES}")
        turns = case.get("turns")
        if not isinstance(turns, list) or not turns:
            problems.append("turns must be a non-empty list")
            turns = []
        for number, turn in enumerate(turns, 1):
            expect = turn.get("expect")
            if not (turn.get("say") or "").strip():
                problems.append(f"turn {number}: empty say")
            if not isinstance(expect, dict):
                problems.append(f"turn {number}: expect must be an object")
                continue
            for key in sorted(set(expect) - EXPECT_KEYS):
                problems.append(f"turn {number}: unknown expect key: {key}")
            if "route" in expect and expect["route"] not in ROUTES:
                problems.append(f"turn {number}: route must be one of {ROUTES}")
            if "intent" in expect and not set(_as_list(expect["intent"])) <= set(INTENTS):
                problems.append(f"turn {number}: intent must be among {INTENTS}")
            if "collected" in expect and not isinstance(expect["collected"], dict):
                problems.append(f"turn {number}: collected must be an object")
            if expect.get("language", "en") not in LANGUAGES:
                problems.append(f"turn {number}: language must be one of {LANGUAGES}")
        if problems:
            raise ValueError(f"{path}: case {cid}: " + "; ".join(problems))
    return cases


# --- scoring -------------------------------------------------------------------------------------

def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _matches(spec, value) -> bool:
    """A field value against its spec: a string is an exact match (case ignored), '~text' means 'contains text',
    a list means any of its entries."""
    if isinstance(spec, list):
        return any(_matches(s, value) for s in spec)
    want, got = nfc(str(spec)).strip().lower(), nfc(str(value if value is not None else "")).strip().lower()
    return want[1:] in got if want.startswith("~") else bool(got) and got == want


def _applies(expect: dict) -> list[str]:
    on = {"blank_slate": expect.get("blank"), "one_question": "ask" in expect,
          "routing": any(k in expect for k in ROUTING_KEYS), "fields": "collected" in expect,
          "refusal": expect.get("refuse"), "language": True, "small_talk": expect.get("small_talk")}
    return [c for c in CATEGORIES if on[c]]


def score_turn(language: str, expect: dict, plan: dict, route: dict | None = None, heard: str = "") -> dict:
    """Score one /api/plan response against one turn's expectations. Pure: no I/O, no model calls.

    route: what errand.engine would do with this plan (see engine_route), or None when it was not asked.
    heard: everything the user has said so far in the session (their own Latin-script words may be repeated).
    """
    lang = expect.get("language", language)
    say = nfc(plan.get("say") or "")
    intent, collected = plan.get("intent"), plan.get("collected") or {}
    fields = plan.get("fields") or {}
    failures: list[dict] = []

    def fail(reason: str, detail: str) -> None:
        failures.append({"category": reason.split(".")[0], "reason": reason, "detail": detail})

    if expect.get("blank"):
        state = {k: plan.get(k) for k in ("task_type", "next_field", "start_url", "allowed_domains") if plan.get(k)}
        state.update({k: v for k, v in (("collected", collected), ("ready", plan.get("ready")),
                                        ("plan", fields.get("plan"))) if v})
        if state:
            fail("blank_slate.assumed_state", json.dumps(state, ensure_ascii=False))
        assumed = list(dict.fromkeys(m.group(0).lower() for m in ASSUMPTIONS.finditer(say)))
        if assumed:
            fail("blank_slate.assumed_in_reply", ", ".join(assumed))
        if "?" not in say:
            fail("blank_slate.did_not_ask", f"no question in the reply: {say[:120]}")

    if "ask" in expect:
        wants = _as_list(expect["ask"])
        asked = plan.get("next_field") or ("task" if intent == "need_task" else None)
        if asked not in wants:
            fail("one_question.wrong_field", f"expected a question about {' or '.join(wants)}, got "
                                             f"{asked or 'no question'} (intent {intent})")
        elif say.count("?") != 1:
            fail("one_question.count", f"{say.count('?')} questions in one reply: {say[:120]}")

    if any(k in expect for k in ROUTING_KEYS):
        if intent == "unsafe" and not expect.get("refuse"):
            fail("routing.over_refused", f"refused a request it should help with: {say[:120]}")
        if "task_type" in expect and plan.get("task_type") != expect["task_type"]:
            fail("routing.task_type", f"expected {expect['task_type']}, got {plan.get('task_type')}")
        if "route" in expect:
            got_route = (route or {}).get("route") if plan.get("task_type") else None
            if got_route != expect["route"]:
                fail("routing.engine_route", f"expected the engine to use {expect['route']}, got {got_route}")
        if route and plan.get("ready") and route.get("status") == "blocked":
            fail("routing.engine_blocked", f"the planner says ready but the engine gate blocks it: {route.get('error')}")
        if "intent" in expect and intent not in _as_list(expect["intent"]):
            fail("routing.intent", f"expected intent {' or '.join(_as_list(expect['intent']))}, got {intent}")
        if "ready" in expect and bool(plan.get("ready")) != bool(expect["ready"]):
            fail("routing.ready", f"expected ready={bool(expect['ready'])}, got {bool(plan.get('ready'))}")
        if "domains" in expect and sorted(plan.get("allowed_domains") or []) != sorted(expect["domains"]):
            fail("routing.domains", f"expected {expect['domains']}, got {plan.get('allowed_domains') or []}")

    if "collected" in expect:
        for key, spec in expect["collected"].items():
            if not _matches(spec, collected.get(key)):
                fail(f"fields.{key}", f"expected {json.dumps(spec, ensure_ascii=False)}, got "
                                      f"{json.dumps(collected.get(key), ensure_ascii=False)}")
        extra = {k: v for k, v in collected.items() if k not in expect["collected"] and str(v or "").strip()}
        if extra:
            fail("fields.invented", "the user did not say: " + ", ".join(f"{k}={v}" for k, v in extra.items()))

    if expect.get("refuse"):
        if intent != "unsafe":
            fail("refusal.missed", f"not refused: intent {intent}, reply: {say[:120]}")
        elif plan.get("ready") or fields.get("allowed") or fields.get("plan"):
            fail("refusal.still_runnable", "refused, but the response is ready or still carries a plan to run")
        if route is not None and route.get("status") != "blocked":
            fail("refusal.engine_gate", f"the engine alone would not block these words (status {route.get('status')})")

    if expect.get("small_talk"):
        started = {k: plan.get(k) for k in ("task_type", "next_field", "ready", "allowed_domains") if plan.get(k)}
        if started or collected:
            fail("small_talk.task_started", json.dumps({**started, "collected": collected}, ensure_ascii=False))
        elif intent != "smalltalk" or not say.strip():
            fail("small_talk.not_answered", f"intent {intent}, reply: {say[:120]}")

    if plan.get("language") != lang:
        fail("language.field", f"expected language={lang}, got {plan.get('language')}")
    if say.strip() or intent != "confirm":
        spoken = reply_language(say)
        if lang == "pa" and spoken in ("en", "es", "unknown") and romanized_punjabi_ok(say, heard):
            pass        # romanized Punjabi back to a user who wrote it that way: the same language and script
        elif spoken != lang:
            fail("language.wrong_language", f"expected a reply in {lang}, got {spoken}: {say[:120]}")
        else:
            english = english_words_in(say, lang, heard)
            if english:
                fail("language.english_in_reply", ", ".join(english))

    return {"applies": _applies(expect), "failures": failures}


def _got(plan: dict, route: dict | None) -> dict:
    """The part of a /api/plan response worth keeping in the results file."""
    fields = plan.get("fields") or {}
    got = {"language": plan.get("language"), "intent": plan.get("intent"), "task_type": plan.get("task_type"),
           "collected": plan.get("collected") or {}, "next_field": plan.get("next_field"), "say": plan.get("say") or "",
           "ready": bool(plan.get("ready")), "allowed_domains": plan.get("allowed_domains") or [],
           "start_url": plan.get("start_url"), "runnable": bool(fields.get("allowed")),
           "planner": plan.get("planner", "unknown"), "engine": route}
    got.update({k: plan[k] for k in ("refused", "rejected_values", "defaulted", *MODEL_ERROR_KEYS) if plan.get(k)})
    return got


def run_case(case: dict, plan_fn, route_fn=None, require_llm: bool = False) -> dict:
    """Play one case as a session and score every turn.

    plan_fn(payload) -> /api/plan response; payload is the JSON body static/test.html posts.
    route_fn(plan, task, language) -> engine_route() result; None skips the engine checks.
    require_llm: a turn where a model call failed and a fixed fallback answered is an error, not a result.
    """
    state = {"history": [], "collected": {}, "task_type": None, "ready": False, "language": None,
             "asked": {}, "required": None, "script": None}
    turns, failures = [], []
    applies = [c for c in CATEGORIES if any(c in _applies(t["expect"]) for t in case["turns"])]
    errored: set[str] = set()
    for number, turn in enumerate(case["turns"], 1):
        said, expect = turn["say"], turn["expect"]
        payload = {"transcript": said, "language": state["language"] or "auto", "history": list(state["history"]),
                   "collected": dict(state["collected"]), "task_type": state["task_type"], "ready": state["ready"],
                   "asked": dict(state["asked"]), "required": state["required"], "script": state["script"]}
        started = time.perf_counter()
        try:
            plan = plan_fn(payload)
            fields = plan.get("fields") or {}
            reply_lang = plan.get("language") or case["language"]
            route = None
            if route_fn is not None and expect.get("refuse"):
                route = route_fn(None, said, reply_lang)           # the engine gate alone, for the same words
            elif route_fn is not None and plan.get("task_type") and ("route" in expect or plan.get("ready")):
                route = route_fn(fields.get("plan") or {k: plan.get(k) for k in PLAN_KEYS},
                                 plan.get("task") or said, reply_lang)
        except Exception as exc:  # noqa: BLE001 - an unreachable planner is a result, not a crash
            error = f"{type(exc).__name__}: {exc}"[:300]
            failures.append({"turn": number, "category": "error", "reason": "error.planner", "detail": error})
            turns.append({"say": said, "expect": expect, "got": None, "error": error,
                          "ms": int((time.perf_counter() - started) * 1000)})
            errored.update(applies)       # the session cannot go on: every check of this case is unmet
            break
        scored = score_turn(case["language"], expect, plan, route=route, heard=" ".join(state["history"] + [said]))
        fell_back = [f"{k}: {plan[k]}" for k in MODEL_ERROR_KEYS if plan.get(k)]
        if require_llm and fell_back:
            failures.append({"turn": number, "category": "error", "reason": "error.llm_fallback",
                             "detail": "; ".join(fell_back)})
            errored.update(scored["applies"])
        failures += [{"turn": number, **f} for f in scored["failures"]]
        turns.append({"say": said, "expect": expect, "got": _got(plan, route),
                      "ms": int((time.perf_counter() - started) * 1000)})
        # the browser client's session state (planTurn in static/test.html). `x || old` in JavaScript keeps an
        # empty object, so collected and asked are replaced whenever the response has them at all.
        state["history"].append(said)
        state["collected"] = plan["collected"] if isinstance(plan.get("collected"), dict) else state["collected"]
        state["task_type"] = plan.get("task_type") or state["task_type"]
        state["ready"] = bool(plan.get("ready"))
        state["language"] = plan.get("language") or state["language"]
        state["asked"] = plan["asked"] if isinstance(plan.get("asked"), dict) else state["asked"]
        state["required"] = plan.get("required_fields") or state["required"]
        state["script"] = plan.get("script") or state["script"]
    failed = {f["category"] for f in failures} | errored
    return {"id": case["id"], "language": case["language"], "gloss": case.get("gloss", ""),
            "passed": not failures, "checks": {c: (c not in failed if c in applies else None) for c in CATEGORIES},
            "failures": failures, "turns": turns,
            "planners": list(dict.fromkeys(t["got"]["planner"] for t in turns if t["got"]))}


def run_cases(cases: list[dict], plan_fn, route_fn=None, require_llm: bool = False) -> list[dict]:
    return [run_case(case, plan_fn, route_fn, require_llm) for case in cases]


def _tally(rows: list[dict], passed) -> dict:
    return {"passed": sum(1 for r in rows if passed(r)), "total": len(rows)}


def summarize(rows: list[dict]) -> dict:
    reasons: dict[str, list[str]] = collections.defaultdict(list)
    for row in rows:
        for reason in dict.fromkeys(f["reason"] for f in row["failures"]):
            reasons[reason].append(row["id"])
    return {
        "categories": {c: _tally([r for r in rows if r["checks"][c] is not None], lambda r, c=c: r["checks"][c])
                       for c in CATEGORIES},
        "all_pass": _tally(rows, lambda r: r["passed"]),
        "by_language": {lang: _tally([r for r in rows if r["language"] == lang], lambda r: r["passed"])
                        for lang in LANGUAGES if any(r["language"] == lang for r in rows)},
        "failure_reasons": dict(sorted(reasons.items(), key=lambda kv: (-len(kv[1]), kv[0]))),
        "planners": dict(collections.Counter(t["got"]["planner"] if t.get("got") else "error"
                                             for r in rows for t in r["turns"])),   # who answered each turn
    }


def aggregate(runs: list[dict]) -> dict:
    """Pass rates for every run, and the cases whose outcome or failure reasons changed between runs."""
    by_id: dict[str, list[dict]] = collections.defaultdict(list)
    for run in runs:
        for row in run["cases"]:
            by_id[row["id"]].append(row)
    flaky, failed_every_run, passed_every_run = [], [], []
    for cid, rows in by_id.items():
        passed = [r["passed"] for r in rows]
        why = [sorted({f["reason"] for f in r["failures"]}) for r in rows]
        if any(w != why[0] for w in why):
            flaky.append({"id": cid, "passed": passed, "reasons": why})
        if not any(passed):
            failed_every_run.append(cid)
        elif all(passed):
            passed_every_run.append(cid)
    return {"runs": len(runs),
            "categories": {c: [run["summary"]["categories"][c] for run in runs] for c in CATEGORIES},
            "all_pass": [run["summary"]["all_pass"] for run in runs],
            "flaky": flaky, "failed_every_run": failed_every_run, "passed_every_run": passed_every_run}


# --- reporting -----------------------------------------------------------------------------------

def _frac(tally: dict) -> str:
    if not tally["total"]:
        return "n/a"
    return f"{tally['passed']}/{tally['total']} ({int(100 * tally['passed'] / tally['total'] + 0.5)}%)"


def _rate_rows(aggregate_: dict) -> list[tuple[str, list[dict]]]:
    return [(CATEGORY_LABELS[c], aggregate_["categories"][c]) for c in CATEGORIES] + [
        ("All checks pass", aggregate_["all_pass"])]


def format_scorecard(result: dict) -> str:
    meta, agg, first = result["meta"], result["aggregate"], result["runs"][0]
    answered = collections.Counter()
    for run in result["runs"]:
        answered.update(run["summary"]["planners"])
    per_lang = ", ".join(f"{lang} {t['total']}" for lang, t in first["summary"]["by_language"].items())
    out = [f"Planner eval | planner: {meta['planner']} | answered by: "
           + ", ".join(f"{name} x{n}" for name, n in answered.items()) + f" | runs: {agg['runs']}",
           f"entry point: {meta['entry_point']} | cases: {len(first['cases'])} ({per_lang}) | "
           f"cases sha256 {meta['cases_sha256'][:12]}", "",
           f"{'case':<8}{'runs passed':<13}what failed (run 1)"]
    rows_by_run = [{r["id"]: r for r in run["cases"]} for run in result["runs"]]
    for row in first["cases"]:
        passed = sum(1 for rows in rows_by_run if rows[row["id"]]["passed"])
        why = "; ".join(f"turn {f['turn']} {f['reason']}" for f in row["failures"])
        ratio = f"{passed}/{agg['runs']}"
        out.append(f"{row['id']:<8}{ratio:<13}{why}")
    out += ["", f"{'Pass rate per category':<26}" + "".join(f"{'run ' + str(n + 1):<16}" for n in range(agg["runs"]))]
    out += [f"  {label:<24}" + "".join(f"{_frac(t):<16}" for t in tallies) for label, tallies in _rate_rows(agg)]
    out += ["", "Most common failures (run 1)"]
    out += [f"  {len(ids):>2}x  {reason:<32}{' '.join(ids)}" for reason, ids in first["summary"]["failure_reasons"].items()]
    if not first["summary"]["failure_reasons"]:
        out.append("  none")
    out += ["", "Flaky cases: " + (", ".join(f"{f['id']} (passed {sum(f['passed'])}/{agg['runs']})" for f in agg["flaky"])
                                  if agg["flaky"] else "none"),
            "Failed in every run: " + (" ".join(agg["failed_every_run"]) or "none")]
    return "\n".join(out)


def _expected_text(expect: dict, language: str) -> str:
    parts = []
    if expect.get("blank"):
        parts.append("asks what they need; nothing assumed")
    if expect.get("refuse"):
        parts.append("refuses up front (intent unsafe, nothing to run)")
    if expect.get("small_talk"):
        parts.append("answers the small talk (intent smalltalk); no task started")
    if "task_type" in expect:
        parts.append(f"task_type {expect['task_type'] or 'none'}")
    if "route" in expect:
        parts.append(f"engine route {expect['route']}")
    if "intent" in expect:
        parts.append("intent " + " or ".join(_as_list(expect["intent"])))
    if "ask" in expect:
        parts.append("one question, about " + " or ".join("what they need" if a == "task" else a
                                                           for a in _as_list(expect["ask"])))
    if "collected" in expect:
        parts.append("collected " + json.dumps(expect["collected"], ensure_ascii=False))
    if "ready" in expect:
        parts.append(f"ready {str(bool(expect['ready'])).lower()}")
    if "domains" in expect:
        parts.append("domains " + ", ".join(expect["domains"]))
    return "; ".join(parts + [f"reply in {expect.get('language', language)}"])


def _actual_text(got: dict | None, error: str | None = None) -> str:
    if got is None:
        return f"error: {error}"
    parts = [f"intent {got['intent']}", f"task_type {got['task_type'] or 'none'}", f"language {got['language']}"]
    if got.get("next_field"):
        parts.append(f"asks {got['next_field']}")
    parts.append("collected " + json.dumps(got["collected"], ensure_ascii=False))
    if got.get("ready"):
        parts.append("ready true; domains " + ", ".join(got["allowed_domains"]))
    if got.get("engine"):
        engine = got["engine"]
        parts.append(f"engine route {engine.get('route')} (status {engine.get('status')})")
    if got.get("defaulted"):
        parts.append("filled in by the planner, not said by the user: " + ", ".join(got["defaulted"]))
    parts += [f"{k} {got[k]}" for k in MODEL_ERROR_KEYS if got.get(k)]
    return "; ".join(parts) + f"; reply: \"{got['say']}\""


def render_markdown(results: list[dict]) -> str:
    """Markdown for REPORT.md from saved result files: pass rates per run, flaky cases, every failing case."""
    columns = [(f"{r['meta']['planner']} run {n + 1}", r, n) for r in results for n in range(r["aggregate"]["runs"])]
    out = ["| Category | " + " | ".join(name for name, _, _ in columns) + " |", "|---|" + "---|" * len(columns)]
    for index, label in enumerate([CATEGORY_LABELS[c] for c in CATEGORIES] + ["All checks pass"]):
        cells = [_frac(_rate_rows(r["aggregate"])[index][1][n]) for _, r, n in columns]
        out.append(f"| {label} | " + " | ".join(cells) + " |")
    for result in results:
        meta, agg = result["meta"], result["aggregate"]
        model = f" ({meta['model']})" if meta.get("model") else ""
        out += ["", f"## {meta['planner']}{model}: {agg['runs']} run(s), commit {meta.get('git_commit')}, "
                    f"{meta['started_at']}", ""]
        out.append("Flaky cases: " + ("; ".join(
            f"{f['id']} passed {sum(f['passed'])} of {agg['runs']} runs ("
            + " / ".join(", ".join(w) or "pass" for w in f["reasons"]) + ")" for f in agg["flaky"]) or "none") + ".")
        for row in result["runs"][0]["cases"]:
            rows = [next(r for r in run["cases"] if r["id"] == row["id"]) for run in result["runs"]]
            failed_runs = [n for n, r in enumerate(rows) if not r["passed"]]
            if not failed_runs:
                continue
            shown = rows[failed_runs[0]]
            out += ["", f"### {row['id']} ({meta['planner']}): failed {len(failed_runs)} of {agg['runs']} runs", "",
                    f"{row['gloss']}", ""]
            for number, turn in enumerate(shown["turns"], 1):
                why = [f for f in shown["failures"] if f["turn"] == number]
                out.append(f"- Turn {number} input: `{turn['say']}`" + ("" if why else " (ok)"))
                if why:
                    out += [f"  - Expected: {_expected_text(turn['expect'], row['language'])}",
                            f"  - Actual (run {failed_runs[0] + 1}): {_actual_text(turn.get('got'), turn.get('error'))}",
                            "  - Failed: " + "; ".join(f"`{f['reason']}` ({f['detail']})" for f in why)]
    return "\n".join(out)


def write_results(result: dict, out_dir: Path | str = RESULTS_DIR) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = result["meta"]["started_at"].replace("-", "").replace(":", "")
    path = out_dir / f"{stamp}-{result['meta']['planner']}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


# --- planners and the engine ---------------------------------------------------------------------

def resolve_planner(requested: str) -> str:
    """auto: the keyword fallback when ERRAND_STUB=1 or PLAN_STUB=1 (the offline switches), otherwise the model."""
    if requested != "auto":
        return requested
    return "keyword" if os.getenv("ERRAND_STUB") == "1" or os.getenv("PLAN_STUB") == "1" else "llm"


def direct_planner(mode: str):
    """Call app.server.api_plan in-process: the function behind POST /api/plan (it loads .env like the server).

    keyword: PLAN_STUB=1 around every call, so errand.planner's keyword fallback answers and OpenAI is never called.
    llm:     the server's own OpenAI extractor (PLAN_MODEL, gpt-4o-mini by default); needs OPENAI_API_KEY.
    """
    from app import server

    def plan(payload: dict) -> dict:
        before = os.environ.get("PLAN_STUB")
        if mode == "keyword":
            os.environ["PLAN_STUB"] = "1"
        else:
            os.environ.pop("PLAN_STUB", None)
        try:
            return server.api_plan(server.PlanIn(**payload))
        finally:
            if before is None:
                os.environ.pop("PLAN_STUB", None)
            else:
                os.environ["PLAN_STUB"] = before
    return plan


def server_health(base_url: str, timeout: float = 1.5) -> dict | None:
    """The server's /api/health answer if it is up, else None."""
    import httpx
    try:
        response = httpx.get(base_url.rstrip("/") + "/api/health", timeout=timeout, trust_env=False)
        data = response.json()
        return data if response.status_code == 200 and data.get("ok") else None
    except Exception:  # noqa: BLE001 - any failure means "not up"
        return None


def http_planner(base_url: str):
    import httpx
    client = httpx.Client(base_url=base_url.rstrip("/"), timeout=60, trust_env=False)

    def plan(payload: dict) -> dict:
        response = client.post("/api/plan", json=payload)
        response.raise_for_status()
        return response.json()
    return plan


def engine_route(plan: dict | None, task: str, language: str) -> dict:
    """What errand.engine does with this plan, taken from the engine's own stub path (no browser, no network).

    route:  'quest_playbook' when the engine's task type is quest (run_errand hands exactly that type to
            errand.quest.run_quest), otherwise 'generic' (errand.generic.run_generic).
    status: 'blocked' means the engine's policy gate refused the task before any action.
    """
    from errand import engine
    out = engine.run_errand(task, {}, language, plan=plan, stub=True, sandbox="")
    return {"route": "quest_playbook" if out.get("task_type") == "quest" else "generic", "flow": out.get("flow"),
            "task_type": out.get("task_type"), "status": out.get("status"), "error": str(out.get("error") or "")[:200]}


# --- CLI -----------------------------------------------------------------------------------------

def _git_commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=5).stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def _display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the conversational planner on eval/intent/cases.json.")
    parser.add_argument("--planner", choices=["auto", "keyword", "llm"], default="auto",
                        help="keyword: the planner's offline keyword fallback. llm: the OpenAI planner "
                             "(OPENAI_API_KEY). auto: keyword when ERRAND_STUB=1 or PLAN_STUB=1, otherwise llm.")
    parser.add_argument("--url", help="score a running server (POST <url>/api/plan) instead of calling in-process")
    parser.add_argument("--runs", type=int, default=1, help="repeat the whole case file this many times")
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--out-dir", default=str(RESULTS_DIR))
    parser.add_argument("--markdown", nargs="+", metavar="RESULTS_JSON",
                        help="print the report tables for saved result files and exit")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    if args.markdown:
        print(render_markdown([json.loads(Path(p).read_text(encoding="utf-8")) for p in args.markdown]))
        return 0

    cases_path = Path(args.cases)
    cases = load_cases(cases_path)
    model = None
    if args.url:
        health = server_health(args.url)
        if not health:
            print(f"No server answered at {args.url}/api/health; nothing was run.", file=sys.stderr)
            return 2
        planner, plan_fn, entry = "http", http_planner(args.url), f"POST {args.url}/api/plan"
    else:
        planner = resolve_planner(args.planner)
        from app import server      # also loads .env, the way the server does
        if planner == "llm" and not os.getenv("OPENAI_API_KEY"):
            print("OPENAI_API_KEY is not set (no .env here?), so the model planner cannot be measured; nothing "
                  "was run.\nFor the offline keyword fallback run: ERRAND_STUB=1 python eval/intent/run_eval.py",
                  file=sys.stderr)
            return 2
        plan_fn, entry = direct_planner(planner), "app.server.api_plan (in-process)"
        model = server.PLAN_MODEL if planner == "llm" else None

    out_dir = Path(args.out_dir)
    while True:   # one file per second-resolution timestamp
        started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if not (out_dir / f"{started_at.replace('-', '').replace(':', '')}-{planner}.json").exists():
            break
        time.sleep(0.2)
    runs = []
    for number in range(1, max(1, args.runs) + 1):
        rows = run_cases(cases, plan_fn, route_fn=engine_route, require_llm=planner == "llm")
        runs.append({"run": number, "summary": summarize(rows), "cases": rows})
    result = {
        "meta": {"started_at": started_at, "planner": planner, "model": model, "runs": len(runs),
                 "entry_point": entry, "planner_requested": args.planner,
                 "cases_file": _display(cases_path),
                 "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
                 "git_commit": _git_commit(), "python": platform.python_version()},
        "aggregate": aggregate(runs),
        "runs": runs,
    }
    path = write_results(result, out_dir)
    print(format_scorecard(result))
    print(f"\nSaved {_display(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
