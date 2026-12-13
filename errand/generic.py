"""Generic fallback for allowlisted tasks with no scripted flow (e.g. held-out tasks).

notte-sdk 1.10 removed client.Agent; its replacement is session.act(instruction) (one step per call).
This loop: propose the next action with dry_run=True (nothing runs) -> POLICY CHECK on the proposed action
(domain of a goto, price on the target, confirm/submit/pay gate, action allowlist, MAX_ACTIONS, timeout)
-> only if allowed, execute exactly the proposed action -> record one step. Stops when act reports "done",
when the policy blocks a commit action, or when the step cap is reached. Stops at a review/summary; never
books, submits or pays.
"""
from __future__ import annotations
import os, time

from .engine import StepLog
from .policy import Policy, PolicyViolation, ALLOWED_TASKS

START_URLS = {"dmv": "https://www.dmv.ca.gov/portal/appointments/",
              "passport": "https://travel.state.gov/content/travel/en/passports/need-passport/apply-in-person.html"}
GENERIC_MAX_STEPS = int(os.getenv("ERRAND_GENERIC_MAX_STEPS", "15"))
RUNS_DIR = os.getenv("ERRAND_RUNS_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "runs"))

RULES = ("Rules: only stay on these domains: {domains}. Never pay, purchase, enter card details, or pick any priced "
         "option. Never click a final Confirm, Submit, Book or Pay button: stop at the summary or review step and do "
         "nothing more. Use only this fake test data if a form asks: {patient}. Goal: {goal}")

PAGE_JS = """(() => { const m = document.querySelector('main') || document.body;
  return JSON.stringify({url: location.href, title: document.title, text: m.innerText.slice(0, 1500)}); })()"""


def _dump(a) -> dict:
    try:
        return a.model_dump() if hasattr(a, "model_dump") else dict(a)
    except Exception:  # noqa: BLE001
        return {"repr": str(a)}


def run_generic(task, patient, language, prefs, pol: Policy, log: StepLog) -> dict:
    import json
    from notte_sdk import NotteClient
    out = {"status": "failed", "flow": "generic", "review_details": {}, "chosen_slot": None, "verification": None,
           "metrics": {"notte_session_id": None, "notte_viewer_url": None, "notte_replay_url": None}}
    tt = pol.task_type
    domains = ALLOWED_TASKS[tt]["domains"]
    max_steps = max(1, min(GENERIC_MAX_STEPS, pol.max_actions - pol.actions))
    start = START_URLS.get(tt)
    client = NotteClient()
    session = client.Session(proxies=True, solve_captchas=True, idle_timeout_minutes=3, max_duration_minutes=8)
    session.start()
    out["metrics"]["notte_session_id"] = session.session_id
    try:
        out["metrics"]["notte_viewer_url"] = session.debug_info().debug_url
    except Exception:  # noqa: BLE001
        pass
    outcome, blocked_commit = "step_cap", None
    try:
        d = pol.check("goto", start or "", url=start)
        t = time.time()
        r = session.execute(type="goto", url=start, raise_on_failure=False) if d["policy_decision"] == "allowed" else None
        ok = bool(r is not None and getattr(r, "success", True))
        log.add("goto", start, ok, int((time.time() - t) * 1000), "", d)
        goal = RULES.format(domains=domains, goal=task,
                            patient={k: patient.get(k) for k in ("first_name", "last_name", "dob", "email", "phone", "zip")})
        goal += f" Preferences: {prefs}."
        for _ in range(max_steps):
            t = time.time()
            prop = session.act(goal, dry_run=True, raise_on_failure=False)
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
            label = " ".join(str(ad.get(k) or "") for k in ("text", "label", "description", "aria_label", "value"))
            url = ad.get("url")
            d = pol.check(atype if atype else "click", f"{target} {label}".strip()[:160],
                          url=str(url) if atype in ("goto", "goto_new_tab") and url else None,
                          element_text=f"{target} {label}")
            if d["policy_decision"] == "blocked":
                log.add("agent_proposed", f"{atype}: {target} {label}".strip()[:160], False, ms,
                        "PROPOSED by agent (dry run, not executed); BLOCKED by policy: " + d["rule"], d)
                blocked_commit = d
                outcome = "policy_blocked"
                break
            t2 = time.time()
            ex = session.execute(action, raise_on_failure=False)
            ok = bool(getattr(ex, "success", True))
            log.add("agent:" + atype, f"{target} {label}".strip()[:160], ok, ms + int((time.time() - t2) * 1000),
                    f"confidence={getattr(prop, 'confidence', None)}" + ("" if ok else " | " + str(getattr(ex, 'message', ''))[:120]), d)
            time.sleep(1.0)
        raw = session.evaluate_js(code=PAGE_JS, raise_on_failure=False)
        if not isinstance(raw, str):
            dd = getattr(raw, "data", None)
            raw = (getattr(dd, "markdown", None) if dd is not None else None) or ""
        raw = raw.split("Evaluated JavaScript code:")[0].strip()
        try:
            page = json.loads(raw)
        except Exception:  # noqa: BLE001
            page = {"text": raw}
        out["review_details"] = {"page_title": page.get("title", ""), "page_url": page.get("url", ""),
                                 "summary": (page.get("text", "") or "")[:1200]}
        out["verification"] = {"verified": False, "mismatches": [],
                               "note": "generic flow: page text captured for human read-back; not auto-verified"}
        out["metrics"]["generic_outcome"] = outcome
        if blocked_commit:
            out["metrics"]["policy_block"] = blocked_commit
        # A generic run never reports review_ready on its own: the read-back is for a human.
        out["status"] = "failed" if outcome.startswith("act_") else "review_ready"
        if out["status"] == "failed":
            out["error"] = outcome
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
        try:
            out["metrics"]["notte_replay_url"] = session.replay(wait=True, timeout=45).mp4_url
        except Exception as e:  # noqa: BLE001
            out["metrics"]["notte_replay_error"] = str(e)[:120]
    return out
