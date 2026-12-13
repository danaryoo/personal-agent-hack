"""Generic fallback for allowlisted tasks with no scripted flow (e.g. held-out tasks): a Notte agent run
under the same policy: task/domain allowlist, step cap (<= remaining MAX_ACTIONS), run timeout, $0 spend cap,
and a hard stop-before-submit/confirm/pay instruction. Post-run, every agent step is audited by the policy."""
from __future__ import annotations
import time

from .engine import StepLog
from .policy import Policy, ALLOWED_TASKS

START_URLS = {"dmv": "https://www.dmv.ca.gov/portal/appointments/",
              "passport": "https://travel.state.gov/content/travel/en/passports/need-passport/apply-in-person.html"}

RULES = ("RULES (enforced): only use these domains: {domains}. Never pay, purchase, enter card details, or choose "
         "any priced option (spend cap is $0). Never click a final Confirm/Submit/Book/Pay button: stop on the final "
         "review screen and report every detail shown there. Use only this fake test data: {patient}.")


def run_generic(task, patient, language, prefs, pol: Policy, log: StepLog) -> dict:
    from notte_sdk import NotteClient
    out = {"status": "failed", "flow": "generic", "review_details": {}, "chosen_slot": None, "verification": None,
           "metrics": {"notte_session_id": None, "notte_viewer_url": None, "notte_replay_url": None}}
    tt = pol.task_type
    domains = ALLOWED_TASKS[tt]["domains"]
    max_steps = max(1, min(15, pol.max_actions - pol.actions))
    d = pol.check("agent_run", f"Notte agent, max_steps={max_steps}")
    if d["policy_decision"] == "blocked":
        log.add("agent_run", tt, False, 0, "BLOCKED by policy", d)
        return out
    client = NotteClient()
    t = time.time()
    with client.Session(proxies=True, idle_timeout_minutes=3, max_duration_minutes=8) as session:
        out["metrics"]["notte_session_id"] = session.session_id
        try:
            out["metrics"]["notte_viewer_url"] = session.debug_info().debug_url
        except Exception:  # noqa: BLE001
            pass
        agent = client.Agent(session=session, max_steps=max_steps)
        instr = (f"{task}\nPreferences: {prefs}\nStart at {START_URLS.get(tt, '')}\n"
                 + RULES.format(domains=domains, patient={k: patient[k] for k in ('first_name', 'last_name', 'dob', 'email', 'phone', 'zip')}))
        try:
            resp = agent.run(task=instr)
            answer = str(getattr(resp, "answer", ""))[:1500]
            ok = bool(getattr(resp, "success", False))
            n = len(getattr(resp, "steps", []) or [])
        except Exception as e:  # noqa: BLE001
            answer, ok, n = str(e)[:300], False, 0
    pol.charge_llm(n)
    pol.actions += n
    log.add("agent_run", f"{tt}: {n} agent steps", ok, int((time.time() - t) * 1000), answer[:200], d)
    out["status"] = "review_ready" if ok else "failed"
    out["review_details"] = {"agent_report": answer}
    out["verification"] = {"verified": False, "mismatches": [], "note": "generic flow: needs human read-back"}
    return out
