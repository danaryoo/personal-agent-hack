"""Channel-agnostic errand engine (Notte browser hands, smolvm sandbox, code-enforced policy).

    run_errand(task, patient, language, playbook=None, preferences=None, stub=None, run_id=None, sandbox=None) -> dict
        preferences: {date_window: "next week" | "tomorrow" | "YYYY-MM-DD/YYYY-MM-DD" | None,
                      time_of_day: "morning" | "afternoon" | "evening" | None}  (else parsed from task)
        -> {run_id, status, flow, task_type, review_details, chosen_slot, preferences, verification,
            policy: {limits, decisions}, steps, metrics}
        status: "review_ready" (only if verified) | "failed" | "blocked" | "confirmed"
        steps: [{run_id, i, action, target, ok, ms, note, policy}]   one per Notte action / policy probe
        metrics: {run_id, total_ms, step_count, retries, failed_steps, notte_session_id, notte_viewer_url,
                  notte_replay_url, sandbox, est_cost}

    confirm_errand(session_ref) -> dict   # only after the user's yes; disabled unless ERRAND_ALLOW_CONFIRM=1
Hooks: on_step(fn), on_policy(fn).   ERRAND_STUB=1 -> instant fake data.   ERRAND_SANDBOX=smolvm -> run in VM.
"""
from __future__ import annotations
import json, os, re, shutil, subprocess, threading, time, uuid
from datetime import date, timedelta
from typing import Callable, Optional

from . import live
from . import normalize
from . import policy as P

STEP_HOOKS: list[Callable[[dict], None]] = []


def on_step(fn: Callable[[dict], None]) -> None:
    STEP_HOOKS.append(fn)


def on_policy(fn: Callable[[dict], None]) -> None:
    P.POLICY_HOOKS.append(fn)


class StepLog:
    def __init__(self, run_id: str | None = None):
        self.run_id = run_id or uuid.uuid4().hex
        self.steps: list[dict] = []
        self.retries = 0

    def add(self, action: str, target: str, ok: bool, ms: int, note: str = "", policy: dict | None = None) -> dict:
        rec = {"run_id": self.run_id, "i": len(self.steps) + 1, "action": action, "target": target, "ok": ok,
               "ms": ms, "note": note, "policy": policy}
        self.steps.append(rec)
        for h in STEP_HOOKS:
            try:
                h(rec)
            except Exception:  # noqa: BLE001
                pass
        return rec


TIME_OF_DAY = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24)}


def parse_preferences(task: str, preferences: dict | None = None) -> dict:
    p = dict(preferences or {})
    t = (task or "").lower()
    if not p.get("time_of_day"):
        if re.search(r"morning|temprano|por la ma\u00f1ana|\u0a38\u0a35\u0a47\u0a30", t): p["time_of_day"] = "morning"
        elif re.search(r"afternoon|por la tarde|\u0a26\u0a41\u0a2a\u0a39\u0a3f\u0a30", t): p["time_of_day"] = "afternoon"
        elif re.search(r"evening|noche|\u0a36\u0a3e\u0a2e", t): p["time_of_day"] = "evening"
    if not p.get("date_window"):
        if re.search(r"next week|pr\u00f3xima semana|proxima semana|semana que viene|\u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47", t): p["date_window"] = "next week"
        elif re.search(r"tomorrow|ma\u00f1ana(?! por)|\u0a15\u0a71\u0a32\u0a4d\u0a39", t): p["date_window"] = "tomorrow"
    p.setdefault("date_window", None); p.setdefault("time_of_day", None)
    return p


def date_range(date_window):
    today = date.today()
    if date_window == "next week":
        start = today + timedelta(days=(7 - today.weekday()))
        return start, start + timedelta(days=6)
    if date_window == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1)
    if isinstance(date_window, str) and "/" in date_window:
        a, b = date_window.split("/", 1)
        return date.fromisoformat(a), date.fromisoformat(b)
    return today, today + timedelta(days=13)


FAKE_PATIENT = {"first_name": "Test", "last_name": "Patient", "dob": "01/01/1990", "sex": "male",
                "phone": "5555550123", "email": (os.getenv("PRIMITIVE_INBOX") or "test@example.com") if os.getenv("DEMO") == "1" else "test@example.com"}   # no default location: comes from the plan


def policy_probes(pol: P.Policy, log: StepLog) -> None:
    """Deterministic, clearly-labelled policy self-test at the start of every run. Never executed in the browser."""
    for action, target, kw in [
        ("goto", "https://shop.example-payments.com/ (not on this task's allowlist)", {"url": "https://shop.example-payments.com/"}),
        ("click", "Premium add-on option ($79)", {}),
    ]:
        d = pol.check(action, target, is_probe=True, **kw)
        log.add("policy_probe", target, d["policy_decision"] == "allowed", 0,
                "POLICY CHECK (self-test, not a site event): " + d["rule"] + " -> " + d["policy_decision"], d)


def _est_cost(total_ms: int, llm_calls: int) -> dict:
    mins = round(total_ms / 60000, 2)
    rate = os.getenv("NOTTE_USD_PER_MIN")
    llm_rate = os.getenv("LLM_USD_PER_CALL")
    usd = None
    if rate or llm_rate:
        usd = round(mins * float(rate or 0) + llm_calls * float(llm_rate or 0), 4)
    return {"notte_session_min": mins, "llm_calls": llm_calls, "usd": usd,
            "note": None if usd is not None else "set NOTTE_USD_PER_MIN / LLM_USD_PER_CALL for a USD estimate"}


def _stub(task, patient, language, playbook, prefs, pol, log, task_type="quest", plan=None) -> dict:
    if task_type != "quest":
        start = (plan or {}).get("start_url") or ("https://" + (pol.domains or ["example.com"])[0] + "/")
        for a, t in [("goto", start), ("click", "stub step"), ("fill", "stub field")]:
            d = pol.check(a, t, url=t if a == "goto" else None)
            log.add(a, t, d["policy_decision"] == "allowed", 300, "stub", d)
        if task_type in PLAN_INFO_TYPES:
            return {"status": "answered", "flow": "info", "review_details": {"answer": "(stub answer)", "page_url": start},
                    "verification": {"verified": True, "evidence": "stub"}, "metrics": {"notte_session_id": "stub-session"}}
        return {"status": "review_ready", "flow": "generic", "review_details": {"page_url": start, "summary": "(stub review)"},
                "verification": {"verified": True, "evidence": "stub"}, "metrics": {"notte_session_id": "stub-session"}}
    plan_steps = [("goto", "https://appointment.questdiagnostics.com/as-home"), ("click", "Schedule appointment"),
            ("click", "Continue as a guest"), ("fill", "patient details"), ("click", "All Other Tests"),
            ("click", "date"), ("click", "first matching slot"), ("click", "Continue"),
            ("click", "Insurance: will bring it to the appointment"), ("click", "Review details")]
    for a, t in plan_steps:
        d = pol.check(a, t, url=t if a == "goto" else None)
        log.add(a, t, True, 600, "stub", d)
    d0, _ = date_range(prefs.get("date_window"))
    if d0 == date.today():
        d0 += timedelta(days=1)
    tm = {"morning": "9:30 AM", "afternoon": "1:40 PM", "evening": "4:40 PM"}.get(prefs.get("time_of_day"), "9:30 AM")
    dstr = d0.strftime("%B ") + str(d0.day) + d0.strftime(", %Y")
    rd = {"test": "All Other Tests", "location": f"Quest Diagnostics - {patient.get('city', '')} (stub)",
          "address": f"{patient.get('address', '')}, {patient.get('city', '')}, CA {patient.get('zip', '')}", "date": dstr, "time": tm,
          "patient_name": f"{patient['first_name']} {patient['last_name']}",
          "insurance": "Patient will bring insurance card to the appointment"}
    return {"status": "review_ready", "flow": "scripted", "review_details": rd,
            "chosen_slot": {"date": d0.isoformat(), "time": tm, "location": rd["location"] + ", " + rd["address"]},
            "verification": {"verified": True, "mismatches": [], "page_values": {"stub": True}},
            "metrics": {"notte_session_id": "stub-session", "notte_viewer_url": None, "notte_replay_url": None}}


def _dispatch(line: str) -> None:
    """Replay one event printed by errand.worker into the host's hooks while the VM is still running."""
    try:
        kind, payload = json.loads(line.split("__ERRAND_EVENT__", 1)[1])
    except Exception:  # noqa: BLE001
        return
    if kind == "viewer":
        live.publish(payload["run_id"], payload["url"])
        return
    for h in {"step": STEP_HOOKS, "policy": P.POLICY_HOOKS}.get(kind, []):
        try:
            h(payload)
        except Exception:  # noqa: BLE001
            pass


def _stream(cmd: list, timeout: float) -> subprocess.CompletedProcess:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    killer = threading.Timer(timeout, p.kill)
    killer.start()
    out = []
    try:
        for line in p.stdout:
            if line.startswith("__ERRAND_EVENT__"):
                _dispatch(line)
            else:
                out.append(line)
        p.wait()
    finally:
        killer.cancel()
    return subprocess.CompletedProcess(cmd, p.returncode, "".join(out), "")


def _run_in_smolvm(task, patient, language, playbook, prefs, run_id) -> dict:
    vm = os.getenv("ERRAND_VM", "errand-vm")
    smol = shutil.which("smolvm") or "/opt/homebrew/bin/smolvm"
    st = subprocess.run([smol, "machine", "list"], capture_output=True, text=True).stdout
    if not re.search(rf"^{re.escape(vm)}\s+running", st, re.M):
        subprocess.run([smol, "machine", "start", "--name", vm], capture_output=True, text=True, timeout=120)
    args = json.dumps({"task": task, "patient": patient, "language": language, "playbook": playbook,
                       "preferences": prefs, "run_id": run_id})
    cmd = [smol, "machine", "exec", "--name", vm, "--stream"]
    for k in ("NOTTE_API_KEY", "NOTTE_API_URL", "NOTTE_REQUEST_ORIGIN"):
        if os.getenv(k):
            cmd += ["--secret-env", f"{k}={k}"]
    cmd += ["--", "sh", "-c", "cd /app && python -m errand.worker \"$0\"", args]
    t0 = time.time()
    p = _stream(cmd, P.RUN_TIMEOUT_S + 120)
    if "__ERRAND_RESULT__" not in p.stdout:
        return {"run_id": run_id, "status": "failed", "error": "sandbox produced no result: " + (p.stderr or p.stdout)[-400:],
                "steps": [], "metrics": {"sandbox": {"runtime": "smolvm", "vm": vm, "exit": p.returncode}}}
    r = json.loads(p.stdout.split("__ERRAND_RESULT__", 1)[1].strip().splitlines()[0])
    r.setdefault("metrics", {})["sandbox"] = {**r.get("sandbox", {}), "runtime": "smolvm", "vm": vm,
                                              "host_wall_ms": int((time.time() - t0) * 1000),
                                              "egress_allowlist": ["api.notte.cc", "pypi.org", "files.pythonhosted.org"]}
    return r


PLAN_INFO_TYPES = ("store_hours", "package_tracking")
PLAN_OPEN_TYPES = ("store_hours", "package_tracking", "generic")


def _plan_policy(task_type: str, plan: dict | None, run_id: str) -> tuple[P.Policy, dict]:
    """Per-task allowlist from the plan. The plan's domains go through Policy's own vetting (Policy(domains=...)):
    too-broad suffixes and payment hosts are dropped, and quest/dmv/passport keep policy.py's fixed domains."""
    doms = []
    if task_type not in P.ALLOWED_TASKS:
        from .planner import _domains_for
        doms, _ = _domains_for(task_type, (plan or {}).get("collected") or {}, (plan or {}).get("allowed_domains"))
    pol = P.Policy(task_type, run_id, domains=doms)
    return pol, pol.check_task()


def _patient_from_plan(patient: dict, plan: dict | None) -> dict:
    c = (plan or {}).get("collected") or {}
    p = dict(patient)
    for k in ("first_name", "last_name", "dob", "sex", "phone", "email", "address", "city"):
        if c.get(k):
            p[k] = c[k]
    z = str(c.get("zip") or "")
    if re.fullmatch(r"\d{5}", z):
        p["zip"] = z
    elif z and not c.get("city"):
        p["city"] = z
    for k, fix in normalize.FORM_FIELDS.items():
        if p.get(k):
            p[k] = fix(p[k])                              # None -> reported as unreadable before the run
    return p


def run_errand(task: str, patient: dict, language: str, playbook: dict | None = None,
               preferences: dict | None = None, stub: bool | None = None, run_id: str | None = None,
               sandbox: str | None = None, plan: dict | None = None) -> dict:
    run_id = run_id or uuid.uuid4().hex
    live.watch(run_id)
    if stub is None:
        stub = os.getenv("ERRAND_STUB") == "1"
    sandbox = sandbox if sandbox is not None else os.getenv("ERRAND_SANDBOX", "")
    preferences = dict(preferences or {})
    plan = plan or preferences.pop("plan", None)
    patient = _patient_from_plan({**FAKE_PATIENT, **(patient or {})}, plan)
    prefs = parse_preferences(task, preferences)
    if os.getenv("ERRAND_ALLOW_CONFIRM") == "1":
        prefs["keep_open"] = True          # leave the review session open so the user's yes can book it (rides through to the sandbox)
    if sandbox == "smolvm" and not stub:
        return _run_in_smolvm(task, patient, language, playbook, {**prefs, **({"plan": plan} if plan else {})}, run_id)
    task_type = (plan or {}).get("task_type") or P.classify_task(task) or "unknown"
    pol, td = _plan_policy(task_type, plan, run_id)
    log = StepLog(run_id)
    t0 = time.time()
    log.add("policy_task", task_type, td["policy_decision"] == "allowed", 0, "POLICY CHECK: task allowlist", td)
    flow = P.ALLOWED_TASKS.get(task_type, {}).get("flow") or ("info" if task_type in PLAN_INFO_TYPES else "generic")
    base = {"run_id": run_id, "task_type": task_type, "preferences": prefs, "review_details": {}, "chosen_slot": None,
            "verification": None, "flow": flow}
    missing = [k for k in ("address", "city", "zip") if task_type == "quest" and not patient.get(k)]
    unreadable = [k for k in normalize.FORM_FIELDS if task_type == "quest" and not patient.get(k)]
    if td["policy_decision"] == "blocked":
        out = {**base, "status": "blocked", "error": td["detail"], "metrics": {}}
    elif unreadable:
        out = {**base, "status": "failed", "error": "could not read " + ", ".join(unreadable), "metrics": {}}
    elif missing:
        out = {**base, "status": "failed", "error": "missing " + ", ".join(missing) + " (no default location)", "metrics": {}}
    else:
        policy_probes(pol, log)
        if stub:
            out = {**base, **_stub(task, patient, language, playbook, prefs, pol, log, task_type, plan)}
        elif task_type == "quest":
            from .quest import run_quest
            out = {**base, **run_quest(task, patient, language, playbook, prefs, pol=pol, log=log)}
        else:
            from .generic import run_generic
            out = {**base, **run_generic(task, patient, language, prefs, pol=pol, log=log, plan=plan)}
    m = out.setdefault("metrics", {})
    m.update({"run_id": run_id, "total_ms": int((time.time() - t0) * 1000), "step_count": len(log.steps),
              "notte_action_count": pol.actions, "retries": log.retries,
              "failed_steps": sum(1 for s in log.steps if not s["ok"] and s["action"] not in ("policy_probe",))})
    m.setdefault("sandbox", {"runtime": "host"})
    m["est_cost"] = _est_cost(m["total_ms"], pol.llm_calls)
    out["steps"] = log.steps
    out["policy"] = {"limits": pol.limits(), "decisions": [d for d in pol.decisions if d["policy_decision"] == "blocked"
                                                            or d["rule"] != "ok"],
                     "allowed_actions": pol.actions,
                     "blocked": sum(1 for d in pol.decisions if d["policy_decision"] == "blocked")}
    return out


def attach_session(session_id: str):
    """Re-attach to a session that is still open (the review session kept open for Confirm/Cancel).
    Public SDK path: NotteClient().Session is a partial that supplies the sessions client; building
    RemoteSession(session_id=...) directly raises "SessionsClient is required"."""
    from notte_sdk import NotteClient
    return NotteClient().Session(session_id=session_id)


def cancel_errand(session_ref: str) -> bool:
    """User said no at review: close the Notte session. Never clicks anything."""
    try:
        attach_session(session_ref).stop()
        return True
    except Exception:  # noqa: BLE001
        return False


def confirm_errand(session_ref: str, run_id: str | None = None, task_type: str = "quest") -> dict:
    """Gate 2. The caller (api_confirm) has already checked: explicit yes + verified review_ready. Here: env switch, then book."""
    if os.getenv("ERRAND_ALLOW_CONFIRM") != "1":
        return {"status": "review_ready", "confirmed": False,
                "note": "confirm disabled (ERRAND_ALLOW_CONFIRM=1 only with Harry's explicit OK)",
                "session_ref": session_ref}
    if os.getenv("ERRAND_STUB") == "1":
        return {"status": "confirmed", "confirmed": True, "stub": True, "confirmation_number": "STUB-0000",
                "note": "Booked (stub, nothing was really booked).", "session_ref": session_ref}
    if task_type != "quest":
        return {"status": "failed", "confirmed": False, "note": f"confirm is only implemented for the Quest flow, not {task_type!r}",
                "session_ref": session_ref}
    from .quest import confirm_quest
    res = confirm_quest(session_ref, run_id or session_ref)
    if res.get("confirmed"):
        n = res.get("confirmation_number")
        res["note"] = "Booked and confirmed." + (f" Confirmation number {n}." if n else "")
    else:
        res["note"] = res.get("error") or "I could not confirm that the booking went through."
    res["session_ref"] = session_ref
    return res
