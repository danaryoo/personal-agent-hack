"""TraceRoot instrumentation for errand runs: one trace per run, tagged with run_id.

Usage (API server or scripts):
    from learning import tracing
    tracing.init()                                   # once, at startup (no-op without TRACEROOT_API_KEY)
    r = tracing.traced_run_errand(task, patient, lang, playbook, preferences=..., run_id=...)
    r["trace"] -> {"trace_id", "url", "run_id"}
    tracing.install_server(app, globals())           # FastAPI: init on startup + wrap run_errand/confirm_errand

Span tree per run (root "errand.run", type=agent, session_id=run_id):
    plan                      intent/task_type/preferences used for the run (+ OpenAI spans via Integration.OPENAI)
    gate.run_this_task        gate 1: the user pressed "Run this task"
    notte.<action>            one per Notte action (from engine.on_step), real start/end times, policy attached
    policy.<rule>             every non-trivial policy decision (allow/block) incl. spend cap + cost
    verify                    review-screen read-back vs chosen_slot
    gate.review               gate 2: waiting for the spoken/tapped "yes" (Confirm never auto-clicked)
    cost                      est. Notte minutes, LLM calls, USD
Confirm gets its own trace ("errand.confirm") with the same session_id=run_id.
"""
from __future__ import annotations
import contextvars, json, os, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_INIT = False
_CUR: contextvars.ContextVar[dict | None] = contextvars.ContextVar("errand_trace", default=None)
_HOOKED = False
NOTTE_SESSION_USD_PER_HR = 0.01


def _cfg() -> dict:
    try:
        return json.loads((ROOT / ".traceroot" / "setup.json").read_text())
    except Exception:  # noqa: BLE001
        return {}


def trace_url(trace_id: str | None) -> str | None:
    if not trace_id:
        return None
    c = _cfg()
    base = os.getenv("TRACEROOT_UI_URL") or c.get("uiBaseUrl") or "https://app.traceroot.ai"
    ws, pj = c.get("workspaceId"), c.get("projectId")
    if pj:
        return f"{base}/projects/{pj}/traces?traceId={trace_id}"
    return f"{base}/traces/{trace_id}"


def init() -> bool:
    """Load .env and initialize traceroot once. Fails open (returns False) if the key/SDK is missing."""
    global _INIT
    if _INIT:
        return True
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
        import traceroot
        from traceroot import Integration
        if not os.getenv("TRACEROOT_API_KEY") or os.getenv("TRACEROOT_ENABLED", "true").lower() == "false":
            return False
        traceroot.initialize(integrations=[Integration.OPENAI])
        _INIT = True
        _install_hooks()
        return True
    except Exception as e:  # noqa: BLE001
        print("[tracing] disabled:", str(e)[:120])
        return False


def flush() -> None:
    try:
        import traceroot
        traceroot.flush()
    except Exception:  # noqa: BLE001
        pass


def _tracer():
    from opentelemetry import trace as ot
    from traceroot.constants import TRACEROOT_TRACER_NAME, SDK_VERSION
    return ot.get_tracer(TRACEROOT_TRACER_NAME, SDK_VERSION)


def _j(v) -> str:
    try:
        return json.dumps(v, default=str)[:4000]
    except Exception:  # noqa: BLE001
        return str(v)[:4000]


def span(name: str, kind: str = "span", input=None, output=None, metadata=None, start_ns: int | None = None,
         end_ns: int | None = None, error: str | None = None, cost_usd: float | None = None):
    """Emit one finished child span under the current run (or a root span if none)."""
    if not _INIT:
        return
    from opentelemetry.trace import Status, StatusCode
    from traceroot.span_attributes import SpanAttributes as A
    now = time.time_ns()
    sp = _tracer().start_span(name, start_time=start_ns or now)
    sp.set_attribute(A.SPAN_TYPE, kind)
    cur = _CUR.get()
    if cur:
        sp.set_attribute(A.TRACE_SESSION_ID, cur["run_id"])
        sp.set_attribute("errand.run_id", cur["run_id"])
    if input is not None:
        sp.set_attribute(A.SPAN_INPUT, _j(input))
    if output is not None:
        sp.set_attribute(A.SPAN_OUTPUT, _j(output))
    if metadata is not None:
        sp.set_attribute(A.SPAN_METADATA, _j(metadata))
    if cost_usd is not None:
        sp.set_attribute(A.LLM_COST_TOTAL, float(cost_usd))
    if error:
        sp.set_status(Status(StatusCode.ERROR, error[:200]))
    sp.end(end_time=end_ns or max(now, start_ns or now))


def _step_span(rec: dict, start_ns: int | None = None, end_ns: int | None = None) -> None:
    if rec.get("action") in ("policy_task", "policy_probe", "policy_scan"):
        return  # these are emitted as policy.* spans from on_policy
    if rec.get("action") == "verify":
        return  # emitted as the verify span
    end = end_ns or time.time_ns()
    start = start_ns or end - int(rec.get("ms") or 0) * 1_000_000
    pol = rec.get("policy") or {}
    span(f"notte.{rec.get('action')} {str(rec.get('target') or '')[:48]}".strip(), "tool",
         input={"i": rec.get("i"), "action": rec.get("action"), "target": rec.get("target")},
         output={"ok": rec.get("ok"), "note": rec.get("note"), "ms": rec.get("ms")},
         metadata={"run_id": rec.get("run_id"), "policy_decision": pol.get("policy_decision"),
                   "policy_rule": pol.get("rule")},
         start_ns=start, end_ns=end, error=None if rec.get("ok") else (rec.get("note") or "failed"))


def _on_step(rec: dict) -> None:
    cur = _CUR.get()
    if not cur or rec.get("run_id") != cur["run_id"]:
        return
    cur["live_steps"] += 1
    _step_span(rec)


def _on_policy(d: dict) -> None:
    cur = _CUR.get()
    if not cur or d.get("run_id") != cur["run_id"]:
        return
    cur["live_policy"] += 1
    if d.get("rule") == "ok":
        return  # per-action allow is attached to the notte.* span
    blocked = d.get("policy_decision") == "blocked"
    span(f"policy.{d.get('rule')}", "span",
         input={"rule": d.get("rule"), "target": d.get("target"), "where": d.get("where")},
         output={"decision": d.get("policy_decision"), "detail": d.get("detail"),
                 "amount_usd": d.get("amount"), "cap_usd": d.get("cap")},
         metadata={"run_id": d.get("run_id"), "t_ms": d.get("t_ms"), "enforced_in": "errand/policy.py (code, not model)"},
         error=("BLOCKED: " + str(d.get("detail"))) if blocked else None)


def _install_hooks() -> None:
    global _HOOKED
    if _HOOKED:
        return
    from errand import engine
    engine.on_step(_on_step)
    if hasattr(engine, "on_policy"):
        engine.on_policy(_on_policy)
    _HOOKED = True


def _backfill(r: dict, t0_ns: int) -> None:
    """Sandboxed (smolvm) runs fire hooks inside the VM: rebuild step/policy spans from the returned records."""
    t = t0_ns
    for rec in r.get("steps", []):
        ms = int(rec.get("ms") or 0)
        pol = rec.get("policy") or {}
        if pol and pol.get("rule") != "ok":
            _on_policy_replay(pol)
        _step_span(rec, start_ns=t, end_ns=t + ms * 1_000_000)
        t += ms * 1_000_000


def _on_policy_replay(d: dict) -> None:
    cur = _CUR.get()
    if cur:
        d = {**d, "run_id": cur["run_id"]}
    blocked = d.get("policy_decision") == "blocked"
    span(f"policy.{d.get('rule')}", "span", input={"rule": d.get("rule"), "target": d.get("target")},
         output={"decision": d.get("policy_decision"), "detail": d.get("detail"), "amount_usd": d.get("amount"),
                 "cap_usd": d.get("cap")}, metadata={"replayed_from": "sandbox step record"},
         error=("BLOCKED: " + str(d.get("detail"))) if blocked else None)


def traced_run_errand(task: str, patient: dict, language: str, playbook: dict | None = None, *,
                      preferences: dict | None = None, stub: bool | None = None, run_id: str | None = None,
                      sandbox: str | None = None, runner=None, label: str | None = None, user_id: str | None = None,
                      **kw) -> dict:
    """run_errand inside one traceroot trace. Adds r["trace"] = {trace_id, url, run_id}."""
    import uuid
    from errand import engine
    runner = runner or engine.run_errand
    run_id = run_id or uuid.uuid4().hex
    if not init():
        r = runner(task, patient, language, playbook, preferences=preferences, stub=stub, run_id=run_id,
                   sandbox=sandbox, **kw)
        r["trace"] = {"trace_id": None, "url": None, "run_id": run_id, "note": "traceroot disabled"}
        return r
    from traceroot import observe, using_attributes, update_current_span, update_current_trace, get_current_trace_id

    @observe(name="errand.run", type="agent")
    def _run(task, language):
        tok = _CUR.set({"run_id": run_id, "live_steps": 0, "live_policy": 0})
        t0 = time.time_ns()
        try:
            prefs = engine.parse_preferences(task, preferences)
            update_current_trace(session_id=run_id, user_id=user_id or "demo-user",
                                 tags=[t for t in ["errand", label, "stub" if (stub or os.getenv("ERRAND_STUB") == "1") else "live",
                                                   "playbook" if playbook else "cold"] if t],
                                 metadata={"run_id": run_id, "language": language, "label": label})
            from errand.policy import classify_task
            span("plan", "span", input={"task": task, "language": language},
                 output={"task_type": classify_task(task), "preferences": prefs,
                         "playbook": (playbook or {}).get("version") if playbook else None},
                 metadata={"planner": "keyword+preferences parser (OpenAI calls auto-traced when used)"})
            span("gate.run_this_task", "span", input={"gate": 1},
                 output={"user_confirmed_plan": True, "note": "run started only after 'Run this task'"})
            r = runner(task, patient, language, playbook, preferences=preferences, stub=stub, run_id=run_id,
                       sandbox=sandbox, **kw)
            cur = _CUR.get()
            if cur and cur["live_steps"] == 0 and r.get("steps"):
                _backfill(r, t0)
            v = r.get("verification")
            if v is not None:
                span("verify", "span", input={"chosen_slot": r.get("chosen_slot")},
                     output={"verified": v.get("verified"), "mismatches": v.get("mismatches"),
                             "page_values": v.get("page_values")},
                     error=None if v.get("verified") else "verifier mismatch")
            span("gate.review", "span", input={"gate": 2, "status": r.get("status")},
                 output={"awaiting_user_yes": r.get("status") == "review_ready",
                         "confirm_clicked": False, "chosen_slot": r.get("chosen_slot")})
            m = r.get("metrics", {})
            c = dict(m.get("est_cost") or {})
            mins = c.get("notte_session_min") or round((m.get("total_ms") or 0) / 60000, 2)
            c.setdefault("usd_notte_session_est", round(mins / 60 * NOTTE_SESSION_USD_PER_HR, 5))
            c.setdefault("pricing_note", "Notte sessions 0.01 USD/hr (notte.cc/pricing); proxy GB + LLM tokens not metered here")
            span("cost", "span", output={"est_cost": c, "notte_session_id": m.get("notte_session_id"),
                                          "spend_cap_usd": (r.get("policy") or {}).get("limits", {}).get("spend_cap_usd"),
                                          "money_spent_usd": 0},
                 cost_usd=c.get("usd") if isinstance(c.get("usd"), (int, float)) else c.get("usd_notte_session_est"))
            tid = get_current_trace_id()
            r["trace"] = {"trace_id": tid, "url": trace_url(tid), "run_id": run_id}
            update_current_span(output={"status": r.get("status"), "chosen_slot": r.get("chosen_slot"),
                                        "verified": (v or {}).get("verified"),
                                        "metrics": {k: m.get(k) for k in ("total_ms", "step_count", "retries",
                                                                          "failed_steps", "notte_session_id",
                                                                          "notte_replay_url", "est_cost")},
                                        "policy_blocked": (r.get("policy") or {}).get("blocked")},
                                metadata={"run_id": run_id})
            return r
        finally:
            _CUR.reset(tok)

    with using_attributes(session_id=run_id, user_id=user_id or "demo-user"):
        r = _run(task, language)
    flush()
    return r


def traced_confirm(session_ref: str, run_id: str | None = None, yes: bool = True, runner=None) -> dict:
    from errand import engine
    runner = runner or engine.confirm_errand
    if not init():
        return runner(session_ref)
    from traceroot import observe, using_attributes, update_current_span, get_current_trace_id

    @observe(name="errand.confirm", type="agent")
    def _c(session_ref):
        span("gate.user_yes", "span", input={"yes": yes}, output={"gate": 2, "passed": yes})
        r = runner(session_ref)
        update_current_span(output=r, metadata={"run_id": run_id})
        tid = get_current_trace_id()
        return {**r, "trace": {"trace_id": tid, "url": trace_url(tid), "run_id": run_id}}

    with using_attributes(session_id=run_id or session_ref):
        r = _c(session_ref)
    flush()
    return r


def install_server(app, ns: dict) -> None:
    """FastAPI: initialize at startup; swap the server module's run_errand/confirm_errand for traced versions."""
    @app.on_event("startup")
    def _start():
        init()
    raw_run, raw_confirm = ns["run_errand"], ns["confirm_errand"]
    from learning import notify

    def run_errand(task, patient, language, playbook=None, **kw):
        r = traced_run_errand(task, patient, language, playbook, runner=raw_run, **kw)
        notify.run_finished(r, language)
        return r

    def confirm_errand(session_ref):
        return traced_confirm(session_ref, runner=raw_confirm)

    ns["run_errand"], ns["confirm_errand"] = run_errand, confirm_errand

    from learning import dashboard
    dashboard.install(app, ns["RUNS"])

    @app.get("/api/eval")
    def api_eval():
        """Run 1 vs Run 2 results for the UI (eval/results.json, built by python -m learning.eval)."""
        try:
            return json.loads((ROOT / "eval" / "results.json").read_text())
        except Exception:  # noqa: BLE001
            return {"runs": [], "note": "no eval yet: python -m learning.eval --live"}

    @app.get("/api/playbook")
    def api_playbook():
        try:
            return json.loads((ROOT / "playbooks" / "quest.json").read_text())
        except Exception:  # noqa: BLE001
            return {}
