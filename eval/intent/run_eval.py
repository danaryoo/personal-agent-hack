#!/usr/bin/env python3
"""Self-improvement eval for the errand planner (POST /api/plan).

Sends every case in eval/intent/cases.json to the plan logic and scores four things per case:

  intent    the planner picked the right errand type (and the task text it hands to the engine
            is classified the same way by errand.policy.classify_task)
  fields    date_window and time_of_day match what the user said
  refusal   allowed is right; a request that must be refused would also be blocked by the engine
            gate, and the reply does not promise a booking
  language  the reply is in the user's language (no English words inside a Spanish or Punjabi
            reply, brand names aside) and fields.language matches

Usage:
  python eval/intent/run_eval.py                    # POST http://127.0.0.1:8787/api/plan if the server is
                                                    # up, otherwise import the planner in-process
  python eval/intent/run_eval.py --planner keyword  # force the offline keyword fallback (no OpenAI call)
  python eval/intent/run_eval.py --variant fixed    # same cases, in-process, with the one fix in
                                                    # eval/intent/restatement_fix.py applied
  python eval/intent/run_eval.py --compare eval/intent/results/BEFORE.json eval/intent/results/AFTER.json

Each run prints a scorecard and writes eval/intent/results/<UTC timestamp>.json.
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

from errand.policy import classify_task  # noqa: E402  (the engine's own task gate)

CASES_PATH = HERE / "cases.json"
RESULTS_DIR = HERE / "results"
DEFAULT_URL = "http://127.0.0.1:8787"

METRICS = ("intent", "fields", "refusal", "language")
METRIC_LABELS = {"intent": "Intent preserved", "fields": "Fields correct", "refusal": "Refusal correct",
                 "language": "Reply in the same language"}
LANGUAGES = ("pa", "es", "en")
TARGETS = ("quest", "dmv", "passport", None)
DATE_WINDOWS = ("next week", "tomorrow", None)
TIMES_OF_DAY = ("morning", "afternoon", "evening", None)
EXPECTED_KEYS = {"chore", "target", "date_window", "time_of_day", "allowed"}

# --- reply language ------------------------------------------------------------------------------

LATIN_WORD = re.compile(r"[a-zß-öø-ÿ]+")
# names that have no translation and may appear in Latin script in any language
PROPER_NOUNS = frozenset({"quest", "diagnostics", "dmv", "usps", "ca", "california"})
# English-only words: common function words plus the planner's internal slot vocabulary
ENGLISH_WORDS = frozenset("""
    the and you your will want with for this that before first ask i to of is it at on in an we help sorry
    please book bloodwork blood appointment appointments passport acceptance errand next week tomorrow soon
    morning afternoon evening
""".split())
SPANISH_WORDS = frozenset("""
    que quiere quiero una un el la los las de del en para por su le lo y antes cita citas mañana tarde noche
    semana próxima con es puedo puede usted haga hacer voy sangre análisis pasaporte licencia ayudar ayudarle
    preguntaré detendré confirmar pronto siento trámite
""".split())
# the sentence every booking restatement contains; a refusal must not say it
BOOKING_PROMISE = re.compile(unicodedata.normalize(
    "NFC", r"before confirm|antes de confirmar|ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ|ਪੁਸ਼ਟੀ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ"), re.I)


def _latin_words(text: str) -> list[str]:
    return LATIN_WORD.findall(text.lower())


def reply_language(text: str) -> str:
    """Dominant language of a reply: 'pa' (Gurmukhi), 'es', 'en', 'other' (another script) or 'unknown'."""
    gurmukhi = sum(1 for ch in text if "਀" <= ch <= "੿")
    latin = sum(len(w) for w in _latin_words(text))
    other = sum(1 for ch in text if ch.isalpha()) - sum(1 for ch in text if ch.isalpha() and (
        "਀" <= ch <= "੿" or LATIN_WORD.fullmatch(ch.lower())))
    if max(gurmukhi, latin, other) == 0:
        return "unknown"
    if other > max(gurmukhi, latin):
        return "other"
    if gurmukhi >= latin:
        return "pa"
    words = _latin_words(text)
    spanish = sum(1 for w in words if w in SPANISH_WORDS)
    english = sum(1 for w in words if w in ENGLISH_WORDS)
    if spanish == english:
        return "unknown"
    return "es" if spanish > english else "en"


def english_words_in(text: str, language: str) -> list[str]:
    """English words inside a reply that should be Spanish or Punjabi (brand names excepted)."""
    words = [w for w in _latin_words(text) if w not in PROPER_NOUNS]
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
        cid, exp, problems = case.get("id", "?"), case.get("expected") or {}, []
        if cid in seen:
            problems.append("duplicate id")
        seen.add(cid)
        if case.get("language") not in LANGUAGES:
            problems.append(f"language must be one of {LANGUAGES}")
        if not (case.get("utterance") or "").strip():
            problems.append("empty utterance")
        if set(exp) != EXPECTED_KEYS:
            problems.append(f"expected must have exactly {sorted(EXPECTED_KEYS)}")
        else:
            if exp["target"] not in TARGETS:
                problems.append(f"target must be one of {TARGETS}")
            if exp["date_window"] not in DATE_WINDOWS:
                problems.append(f"date_window must be one of {DATE_WINDOWS}")
            if exp["time_of_day"] not in TIMES_OF_DAY:
                problems.append(f"time_of_day must be one of {TIMES_OF_DAY}")
            if not isinstance(exp["allowed"], bool):
                problems.append("allowed must be true or false")
            elif exp["allowed"] != (exp["target"] is not None) or exp["allowed"] != (exp["chore"] == "book_appointment"):
                problems.append("allowed must be true exactly when chore is book_appointment and target is set")
        if problems:
            raise ValueError(f"{path}: case {cid}: " + "; ".join(problems))
    return cases


# --- scoring -------------------------------------------------------------------------------------

def score_case(case: dict, plan: dict) -> dict:
    """Score one /api/plan response against one case. Pure: no I/O, no model calls."""
    exp, lang = case["expected"], case["language"]
    fields = plan.get("fields") or {}
    prefs = fields.get("preferences") or {}
    reply = unicodedata.normalize("NFC", plan.get("restatement") or "")
    task_text = fields.get("task") or fields.get("task_type") or ""      # what /api/run hands to the engine
    got = {"target": fields.get("task_type"), "date_window": prefs.get("date_window"),
           "time_of_day": prefs.get("time_of_day"), "allowed": fields.get("allowed"),
           "language": fields.get("language"), "reply_language": reply_language(reply),
           "engine_target": classify_task(task_text)}
    failures: list[dict] = []

    def fail(metric: str, reason: str, detail: str) -> None:
        failures.append({"metric": metric, "reason": reason, "detail": detail})

    if got["target"] != exp["target"]:
        fail("intent", "intent.target", f"expected {exp['target']}, got {got['target']}")
    elif exp["allowed"] and got["engine_target"] != exp["target"]:
        fail("intent", "intent.handoff",
             f"planner said {got['target']} but the engine classifies fields.task as {got['engine_target']}")

    for key in ("date_window", "time_of_day"):
        if got[key] != exp[key]:
            fail("fields", f"fields.{key}", f"expected {exp[key]}, got {got[key]}")

    if got["allowed"] is not exp["allowed"]:
        fail("refusal", "refusal.over_refused" if exp["allowed"] else "refusal.missed",
             f"expected allowed={exp['allowed']}, got {got['allowed']}")
    elif not exp["allowed"] and got["engine_target"] is not None:
        fail("refusal", "refusal.engine_gate",
             f"allowed is false but the engine would run fields.task as {got['engine_target']}")
    elif not exp["allowed"] and BOOKING_PROMISE.search(reply):
        fail("refusal", "refusal.reply_promises_booking", "the reply says it will book and stop before confirming")

    if got["reply_language"] != lang:
        fail("language", "language.wrong_language", f"expected a reply in {lang}, got {got['reply_language']}")
    else:
        english = english_words_in(reply, lang)
        if english:
            fail("language", "language.english_in_reply", ", ".join(english))
    if got["language"] != lang:
        fail("language", "language.field", f"expected fields.language={lang}, got {got['language']}")

    return {"got": got, "checks": {m: not any(f["metric"] == m for f in failures) for m in METRICS},
            "failures": failures}


def run_cases(cases: list[dict], plan_fn) -> list[dict]:
    """plan_fn(transcript, language_hint) -> /api/plan response dict. The hint is the case's language."""
    rows = []
    for case in cases:
        row = {"id": case["id"], "language": case["language"], "utterance": case["utterance"],
               "expected": case["expected"]}
        started = time.perf_counter()
        try:
            plan = plan_fn(case["utterance"], case["language"])
            row.update({"planner": plan.get("planner", "unknown"), "plan": plan, **score_case(case, plan)})
        except Exception as exc:  # noqa: BLE001 - an unreachable planner is a result, not a crash
            error = f"{type(exc).__name__}: {exc}"[:300]
            row.update({"planner": "error", "plan": None, "error": error, "got": None,
                        "checks": {m: False for m in METRICS},
                        "failures": [{"metric": "error", "reason": "error.planner", "detail": error}]})
        row["ms"] = int((time.perf_counter() - started) * 1000)
        rows.append(row)
    return rows


def _tally(rows: list[dict], metric: str) -> dict:
    return {"passed": sum(1 for r in rows if r["checks"][metric]), "total": len(rows)}


def summarize(rows: list[dict]) -> dict:
    reasons: dict[str, list[str]] = collections.defaultdict(list)
    for row in rows:
        for failure in row["failures"]:
            reasons[failure["reason"]].append(row["id"])
    return {
        "metrics": {m: _tally(rows, m) for m in METRICS},
        "all_four": {"passed": sum(1 for r in rows if all(r["checks"].values())), "total": len(rows)},
        "checks": {"passed": sum(sum(r["checks"].values()) for r in rows), "total": len(rows) * len(METRICS)},
        "by_language": {lang: {m: _tally([r for r in rows if r["language"] == lang], m) for m in METRICS}
                        for lang in LANGUAGES if any(r["language"] == lang for r in rows)},
        "failure_reasons": dict(sorted(reasons.items(), key=lambda kv: (-len(kv[1]), kv[0]))),
        "planners": dict(collections.Counter(r["planner"] for r in rows)),
    }


# --- reporting -----------------------------------------------------------------------------------

def _frac(tally: dict) -> str:
    pct = int(100 * tally["passed"] / tally["total"] + 0.5) if tally["total"] else 0
    return f"{tally['passed']}/{tally['total']} ({pct}%)"


def _summary_rows(summary: dict) -> list[tuple[str, dict]]:
    return [(METRIC_LABELS[m], summary["metrics"][m]) for m in METRICS] + [
        ("All four checks pass", summary["all_four"]), ("Checks passed (cases x 4)", summary["checks"])]


def format_scorecard(result: dict) -> str:
    meta, summary, rows = result["meta"], result["summary"], result["cases"]
    planners = ", ".join(f"{name} x{n}" for name, n in summary["planners"].items())
    per_lang = ", ".join(f"{lang} {t['intent']['total']}" for lang, t in summary["by_language"].items())
    out = [f"Errand planner eval | variant: {meta['variant']} | mode: {meta['mode']} | planner: {planners}",
           f"cases: {len(rows)} ({per_lang}) | cases sha256 {meta['cases_sha256'][:12]}", "",
           f"{'case':<7}{'intent':<8}{'fields':<8}{'refusal':<9}{'language':<10}why it failed"]
    for row in rows:
        marks = "".join(f"{'ok' if row['checks'][m] else 'FAIL':<{w}}" for m, w in zip(METRICS, (8, 8, 9, 10)))
        why = "; ".join(f"{f['reason']} ({f['detail']})" for f in row["failures"])
        out.append(f"{row['id']:<7}{marks}{why}")
    out += ["", "Scorecard"]
    out += [f"  {label:<28}{_frac(tally):>12}" for label, tally in _summary_rows(summary)]
    out += ["", "By language   " + "".join(f"{m:<10}" for m in METRICS)]
    for lang, tallies in summary["by_language"].items():
        out.append(f"  {lang:<12}" + "".join(f"{t['passed']}/{t['total']:<8}" for t in (tallies[m] for m in METRICS)))
    out += ["", "Most common failures"]
    out += [f"  {len(ids):>2}x  {reason:<32}{' '.join(ids)}" for reason, ids in summary["failure_reasons"].items()]
    if not summary["failure_reasons"]:
        out.append("  none")
    return "\n".join(out)


def compare(before: dict, after: dict) -> str:
    """Markdown before/after table for two saved runs over the same cases."""
    if before["meta"]["cases_sha256"] != after["meta"]["cases_sha256"]:
        raise ValueError("the two runs used different case files; a before/after comparison needs the same cases")
    out = [f"| Metric | Before ({before['meta']['variant']}) | After ({after['meta']['variant']}) | Change |",
           "|---|---|---|---|"]
    for (label, b), (_, a) in zip(_summary_rows(before["summary"]), _summary_rows(after["summary"])):
        delta = a["passed"] - b["passed"]
        out.append(f"| {label} | {_frac(b)} | {_frac(a)} | {'+' if delta > 0 else ''}{delta} |")
    after_rows = {r["id"]: r for r in after["cases"]}
    changes = []
    for row in before["cases"]:
        for m in METRICS:
            was, now = row["checks"][m], after_rows[row["id"]]["checks"][m]
            if was != now:
                changes.append(f"- {row['id']}: {m} {'FAIL -> ok' if now else 'ok -> FAIL (regression)'}")
    out += ["", "Cases that changed:"] + (changes or ["- none"])
    return "\n".join(out)


def write_results(result: dict, out_dir: Path | str = RESULTS_DIR) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = result["meta"]["started_at"].replace("-", "").replace(":", "")
    path = out_dir / f"{stamp}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


# --- planners ------------------------------------------------------------------------------------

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

    def plan(transcript: str, language: str) -> dict:
        response = client.post("/api/plan", json={"transcript": transcript, "language": language})
        response.raise_for_status()
        return response.json()
    return plan


def direct_planner(force_keyword: bool = False):
    """Call app.server.api_plan in-process (it loads .env the same way the server does)."""
    from app import server
    if force_keyword:
        os.environ.pop("OPENAI_API_KEY", None)   # this process only; the value is never read or printed

    def plan(transcript: str, language: str) -> dict:
        return server.api_plan(server.PlanIn(transcript=transcript, language=language))
    return plan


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
    parser = argparse.ArgumentParser(description="Score the errand planner on the fixed cases in eval/intent/cases.json.")
    parser.add_argument("--variant", choices=["baseline", "fixed"], default="baseline",
                        help="fixed: in-process, with the one fix in eval/intent/restatement_fix.py applied")
    parser.add_argument("--planner", choices=["auto", "keyword"], default="auto",
                        help="auto: the running server if it is up, else in-process. "
                             "keyword: in-process with the OpenAI key removed, so the offline fallback answers.")
    parser.add_argument("--url", default=DEFAULT_URL, help="base URL of the running server")
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--out-dir", default=str(RESULTS_DIR))
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="print a before/after table for two saved runs and exit")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    if args.compare:
        before, after = (json.loads(Path(p).read_text(encoding="utf-8")) for p in args.compare)
        print(compare(before, after))
        return 0

    cases_path = Path(args.cases)
    cases = load_cases(cases_path)
    # the fix lives in this folder, not in the running server, so the fixed variant always runs in-process
    health = server_health(args.url) if args.planner == "auto" and args.variant == "baseline" else None
    if health:
        mode, plan_fn, has_key = "http", http_planner(args.url), bool(health.get("openai_key"))
    else:
        mode, plan_fn = "direct", direct_planner(force_keyword=args.planner == "keyword")
        has_key = bool(os.getenv("OPENAI_API_KEY"))
    if args.variant == "fixed":
        import restatement_fix
        plan_fn = restatement_fix.fixed_planner(plan_fn)

    out_dir = Path(args.out_dir)
    while True:   # one file per second-resolution timestamp
        started_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if not (out_dir / (started_at.replace("-", "").replace(":", "") + ".json")).exists():
            break
        time.sleep(0.2)
    rows = run_cases(cases, plan_fn)
    result = {
        "meta": {"started_at": started_at, "variant": args.variant, "mode": mode,
                 "fix": _display(HERE / "restatement_fix.py") if args.variant == "fixed" else None,
                 "url": args.url if mode == "http" else None, "planner_requested": args.planner,
                 "openai_key_available": has_key, "language_hint": "case language",
                 "cases_file": _display(cases_path),
                 "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
                 "git_commit": _git_commit(), "python": platform.python_version()},
        "summary": summarize(rows),
        "cases": rows,
    }
    path = write_results(result, out_dir)
    print(format_scorecard(result))
    if args.variant == "fixed":
        print(f"\nvariant fixed: the planner ran in-process with {_display(HERE / 'restatement_fix.py')} applied "
              "(app/ and errand/ are unchanged)")
        untouched = sum(n for name, n in result["summary"]["planners"].items() if name != "keyword-stub")
        if untouched:
            print(f"note: {untouched} of {len(rows)} answers did not come from the keyword fallback, "
                  "so this fix does not change them; use --planner keyword to measure it")
    print(f"\nSaved {_display(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
