"""Generic flow for any allowlisted task without a scripted flow (DMV, passport, store hours, tracking, other errands).

notte-sdk 1.10: session.act(instruction, dry_run=True) proposes ONE action -> POLICY CHECK on the proposal (domain
allowlist from the plan, $0 price cap, confirm/submit/pay gate, action allowlist, MAX_ACTIONS, timeout) -> only if
allowed, execute exactly that action. Stops on "done", on a blocked commit, on a repeated action, on too many failed
widget repairs, or at the step cap. Never books, submits or pays.

status:
  info tasks     -> "answered" only when the extracted answer is backed by text on the page, else "failed"
  booking tasks  -> "review_ready" only with verified evidence (review-like page on an allowlisted domain + a
                    commit button we did NOT press + at least 2 of the user's values visible), else "failed"
"""
from __future__ import annotations
import json, os, re, time
from urllib.parse import urlparse

from .engine import StepLog, date_range
from .policy import Policy, PolicyViolation, COMMIT_WORDS

START_URLS = {"dmv": "https://www.dmv.ca.gov/portal/appointments/",
              "passport": "https://tools.usps.com/rcas.htm"}
INFO_TYPES = ("store_hours", "package_tracking")
GENERIC_MAX_STEPS = int(os.getenv("ERRAND_GENERIC_MAX_STEPS", "22"))
MAX_REPAIRS_PER_TARGET = 2
MAX_FAILED_ACTIONS = 5
RUNS_DIR = os.getenv("ERRAND_RUNS_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "runs"))

RULES = ("Rules: only stay on these domains: {domains}. Never pay, purchase, enter card details, or pick any priced "
         "option. Never click a final Confirm, Submit, Book or Pay button: stop at the summary or review step and do "
         "nothing more. Goal: {goal}")
REPAIR = ("The previous action FAILED: {what} ({msg}). Try a different way for that widget: for a dropdown, click it "
          "and then click the option text; for an autocomplete box, type the first letters and click the matching "
          "suggestion; for a date picker, type the date as MM/DD/YYYY or click the day in the calendar.")
REVIEW_RE = re.compile(r"review|summary|confirm your|verify (your|the)|appointment details|resumen|revis", re.I)
PAGE_JS = """(() => { const m = document.querySelector('main') || document.body;
  const b = [...document.querySelectorAll('button,[role=button],input[type=submit],a.btn')].map(e => (e.innerText || e.value || '').trim()).filter(Boolean).slice(0, 40);
  return JSON.stringify({url: location.href, title: document.title, text: m.innerText.slice(0, 12000), buttons: b}); })()"""


def _dump(a) -> dict:
    try:
        return a.model_dump() if hasattr(a, "model_dump") else dict(a)
    except Exception:  # noqa: BLE001
        return {"repr": str(a)}


def _visible(s: str) -> str:
    """Drop html tags/attributes (e.g. type="submit") so the commit gate only sees words a person would read."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*(>|$)", " ", s or "")).strip()


def _element_text(session, ad: dict) -> str:
    """Visible label of the element the agent proposes to act on (the proposal itself only carries an id like 'B2')."""
    t = _visible(" ".join(str(ad.get(k) or "") for k in ("text_label", "accessible_name", "text", "label", "aria_label")))
    if t.strip() or not ad.get("id"):
        return t
    try:
        obs = session.observe()
        for a in obs.space.interaction_actions:
            if getattr(a, "id", None) == ad.get("id"):
                return _visible(" ".join(str(getattr(a, k, "") or "") for k in ("text_label", "accessible_name", "description")))
    except Exception:  # noqa: BLE001
        pass
    return ""


def field_lines(collected: dict, prefs: dict) -> str:
    vals = {k: v for k, v in (collected or {}).items() if v}
    dw = prefs.get("date_window")
    if dw:
        a, b = date_range(dw)
        vals["dates_between"] = f"{a.strftime('%m/%d/%Y')} and {b.strftime('%m/%d/%Y')}"
    if prefs.get("time_of_day"):
        vals["time_of_day"] = prefs["time_of_day"]
    return "; ".join(f"{k}={v}" for k, v in vals.items())


def verify_review(page: dict, domains: list, collected: dict, blocked_commit) -> dict:
    """Evidence check for review_ready. Pure function (unit-tested)."""
    text = (page.get("text") or "") + " " + (page.get("title") or "")
    host = (urlparse(page.get("url") or "").hostname or "").lower()
    on_domain = any(host == d or host.endswith("." + d) for d in domains)
    review_like = bool(REVIEW_RE.search(text))
    commit_btn = [b for b in page.get("buttons") or [] if COMMIT_WORDS.search(b)]
    hits = [k for k, v in (collected or {}).items() if v and len(str(v)) >= 3 and str(v).lower() in text.lower()]
    mm = []
    if not on_domain: mm.append("page not on an allowlisted domain")
    if not review_like: mm.append("page does not look like a review/summary screen")
    if not (commit_btn or blocked_commit): mm.append("no unpressed confirm/submit button found")
    if len(hits) < 2: mm.append(f"only {len(hits)} of the user's values visible on the page")
    return {"verified": not mm, "mismatches": mm, "evidence": {"url_host": host, "review_like": review_like,
            "commit_buttons": commit_btn[:3], "values_visible": hits}}


def _norm(s: str) -> str:
    return re.sub(r"[\s.]|:00", "", (s or "").lower())


def verify_answer(answer: str, page_text: str) -> dict:
    """The answer must be backed by the page: any times/numbers in it must appear in the page text (normalized,
    '7:00 AM' == '7 am'); word overlap alone is not enough."""
    a = (answer or "").strip()
    if not a or "NOT_FOUND" in a.upper():
        return {"verified": False, "mismatches": ["no answer found on the page"]}
    low = _norm(page_text)
    nums = re.findall(r"\d{1,2}(?::\d{2})?\s?[ap]\.?m\.?|\d{3,}", a, re.I)
    words = re.findall(r"[A-Za-z]{5,}", a)
    nseen = [n for n in nums if _norm(n) in low]
    wseen = [w for w in words if w.lower() in page_text.lower()]
    if nums:
        ok = len(nseen) >= max(1, (len(nums) + 1) // 2)
    else:
        ok = bool(words) and len(wseen) >= max(1, len(words) // 3)
    return {"verified": ok, "mismatches": [] if ok else ["answer numbers/words not found in page text"],
            "evidence": {"numbers_matched": nseen[:6], "numbers_in_answer": nums[:6], "words_matched": wseen[:6]}}


def _page(session) -> dict:
    raw = session.evaluate_js(code=PAGE_JS, raise_on_failure=False)
    if not isinstance(raw, str):
        dd = getattr(raw, "data", None)
        raw = (getattr(dd, "markdown", None) if dd is not None else None) or ""
    raw = raw.split("Evaluated JavaScript code:")[0].strip()
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {"text": raw}


def _scrape_answer(session, question: str) -> str:
    r = session.scrape(instructions=f"Answer this from the page only, in one or two short sentences: {question}. "
                                    f"If the page does not show it, answer exactly NOT_FOUND.", raise_on_failure=False)
    for attr in ("data", "markdown"):
        v = getattr(r, attr, None)
        if v is not None and not isinstance(r, str):
            r = v
    if hasattr(r, "model_dump"):
        r = json.dumps(r.model_dump(), ensure_ascii=False)
    return str(r)[:600]


def run_generic(task, patient, language, prefs, pol: Policy, log: StepLog, plan: dict | None = None) -> dict:
    from notte_sdk import NotteClient
    tt = pol.task_type
    info = tt in INFO_TYPES
    out = {"status": "failed", "flow": "info" if info else "generic", "review_details": {}, "chosen_slot": None,
           "verification": None, "metrics": {"notte_session_id": None, "notte_viewer_url": None, "notte_replay_url": None}}
    collected = dict((plan or {}).get("collected") or {})
    if os.getenv("DEMO") == "1":   # demo: every form field gets an obviously fake test value, so nothing is left empty
        from .planner import fake_profile, fake_for_field
        prof = fake_profile(collected)
        for k in ("first_name", "last_name", "dob", "sex", "phone", "email", "address", "insurance", "license_number", "id_number", "case_number"):
            if not collected.get(k) and prof.get(k):
                collected[k] = prof[k]
        for k in ((plan or {}).get("required_fields") or []):
            if not collected.get(k):
                fv = fake_for_field(k, prof)
                if fv:
                    collected[k] = fv
    if not collected:   # legacy callers: fake test patient
        collected = {k: patient.get(k) for k in ("first_name", "last_name", "dob", "email", "phone", "zip") if patient.get(k)}
    domains = list(pol.domains)
    start = (plan or {}).get("start_url") or START_URLS.get(tt)
    question = (task if tt != "package_tracking" else
                f"What is the current tracking status for {collected.get('tracking_number', '')}? Quote the site's message.")
    max_steps = max(1, min(GENERIC_MAX_STEPS, pol.max_actions - pol.actions))
    client = NotteClient()
    session = client.Session(proxies=True, solve_captchas=True, idle_timeout_minutes=3, max_duration_minutes=8)
    session.start()
    out["metrics"]["notte_session_id"] = session.session_id
    outcome, blocked_commit, answer = "step_cap", None, ""
    try:
        d = pol.check("goto", start or "", url=start)
        t = time.time()
        r = session.execute(type="goto", url=start, raise_on_failure=False) if (start and d["policy_decision"] == "allowed") else None
        ok = bool(r is not None and getattr(r, "success", True))
        log.add("goto", start or "(no start url)", ok, int((time.time() - t) * 1000), "", d)
        if not ok:
            raise RuntimeError("could not open the start page")
        if info:   # cheap path first: read the answer straight off the start page
            time.sleep(2.0)
            t = time.time()
            answer = _scrape_answer(session, question); pol.charge_llm(1)
            log.add("scrape_answer", question[:120], "NOT_FOUND" not in answer.upper(), int((time.time() - t) * 1000), answer[:160])
            if "NOT_FOUND" not in answer.upper():
                outcome = "done"
        if outcome != "done":
            goal = RULES.format(domains=domains, goal=(f"Find the answer to: {question}" if info else task))
            goal += f" Use exactly these values when a form asks (do not make up others): {field_lines(collected, prefs)}."
            hint, last_sig, repeats, fails, per_target = "", None, 0, 0, {}
            for _ in range(max_steps):
                t = time.time()
                prop = session.act(goal + (" " + hint if hint else ""), dry_run=True, raise_on_failure=False)
                pol.charge_llm(1)
                status = getattr(prop, "status", None)
                action = getattr(prop, "action", None)
                ms = int((time.time() - t) * 1000)
                if status in ("done", None) or action is None:
                    log.add("agent_done" if status == "done" else "agent_stop", f"act status={status}", status == "done", ms,
                            str(getattr(prop, "message", "") or "")[:200])
                    outcome = "done" if status == "done" else f"act_{status}"
                    break
                ad = _dump(action)
                atype = str(ad.get("type") or getattr(prop, "operation", "") or "")
                target = str(getattr(prop, "target", "") or "")
                label = " ".join(str(ad.get(k) or "") for k in ("text", "label", "aria_label", "value"))
                if atype in ("click", "check", "select_dropdown_option", "fill") and ad.get("id"):
                    el = _element_text(session, ad)
                    label = (label + " " + el).strip()
                    if not el.strip() and atype in ("click", "check"):
                        log.add("agent_proposed", f"{atype}: {target}"[:160], False, ms,
                                "BLOCKED: could not read the element's label, so the commit gate cannot be checked")
                        outcome = "unverifiable_element"
                        break
                sig = (atype, target, label)
                repeats = repeats + 1 if sig == last_sig else 0
                last_sig = sig
                if repeats == 1:
                    log.add("agent_retry_hint", f"{atype}: {target}"[:160], False, ms,
                            "same action proposed twice: not executed again, asking for a different element")
                    hint = ("Your last action had no visible effect and is not allowed again. Choose a DIFFERENT element, "
                            "e.g. a 'Select' / 'Select Location' / date / time option or a Next/Continue button that moves "
                            "the task forward.")
                    continue
                if repeats >= 2:
                    log.add("agent_stuck", f"{atype}: {target} {label}".strip()[:160], False, ms, "same action proposed 3 times")
                    outcome = "stuck_repeating_action"
                    break
                url = ad.get("url")
                d = pol.check(atype if atype else "click", f"{target} {label}".strip()[:160],
                              url=str(url) if atype in ("goto", "goto_new_tab") and url else None,
                              element_text=f"{target} {label}")
                if d["policy_decision"] == "blocked":
                    log.add("agent_proposed", f"{atype}: {target} {label}".strip()[:160], False, ms,
                            "PROPOSED by agent (dry run, not executed); BLOCKED by policy: " + d["rule"], d)
                    blocked_commit = d if d["rule"] in ("confirm_gate", "spend_cap") else None
                    outcome = "policy_blocked"
                    break
                t2 = time.time()
                ex = session.execute(action, raise_on_failure=False)
                ok = bool(getattr(ex, "success", True))
                msg = str(getattr(ex, "message", "") or "")[:120]
                log.add("agent:" + atype, f"{target} {label}".strip()[:160], ok, ms + int((time.time() - t2) * 1000),
                        f"confidence={getattr(prop, 'confidence', None)} act=" + json.dumps({k: v for k, v in ad.items() if k in ("id", "selector", "value", "text", "option_value") and v}, default=str)[:140] + ("" if ok else " | " + msg), d)
                if ok:
                    hint = ""
                else:
                    fails += 1; log.retries += 1
                    per_target[target] = per_target.get(target, 0) + 1
                    if fails > MAX_FAILED_ACTIONS:
                        outcome = "too_many_failed_actions"; break
                    hint = REPAIR.format(what=f"{atype} on '{target}'", msg=msg)
                    if per_target[target] > MAX_REPAIRS_PER_TARGET:
                        hint += " This widget failed repeatedly: skip it if optional, otherwise stop."
                time.sleep(1.0)
            if info and outcome in ("done", "step_cap"):
                t = time.time()
                answer = _scrape_answer(session, question); pol.charge_llm(1)
                log.add("scrape_answer", question[:120], "NOT_FOUND" not in answer.upper(), int((time.time() - t) * 1000), answer[:160])
        page = _page(session)
        out["metrics"]["generic_outcome"] = outcome
        if info:
            v = verify_answer(answer, page.get("text", ""))
            out["verification"] = v
            out["review_details"] = {"question": question, "answer": answer, "page_title": page.get("title", ""),
                                     "page_url": page.get("url", "")}
            out["status"] = "answered" if v["verified"] else "failed"
        else:
            v = verify_review(page, domains, collected, blocked_commit)
            out["verification"] = v
            out["review_details"] = {"page_title": page.get("title", ""), "page_url": page.get("url", ""),
                                     "summary": (page.get("text", "") or "")[:1200]}
            if blocked_commit:
                out["metrics"]["policy_block"] = blocked_commit
            out["status"] = "review_ready" if v["verified"] else "failed"
        if out["status"] == "failed":
            out["error"] = f"{outcome}: " + "; ".join(v.get("mismatches") or [])
        try:
            os.makedirs(RUNS_DIR, exist_ok=True)
            obs = session.observe()
            path = os.path.join(RUNS_DIR, f"{log.run_id}_generic.png")
            with open(path, "wb") as f:
                f.write(obs.screenshot.bytes())
            out["metrics"]["review_screenshot"] = path
        except Exception as e:  # noqa: BLE001
            out["metrics"]["review_screenshot_error"] = str(e)[:120]
    except PolicyViolation as e:
        out["status"] = "blocked"
        out["error"] = str(e)
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)[:300]
    finally:
        try:
            session.stop()
        except Exception:  # noqa: BLE001
            pass
    return out
