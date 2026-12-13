"""Run 1 vs Run 2 eval on fixed Quest cases.

    python -m learning.eval --live            # real Notte runs (Run 1 + Run 2 per case), traced to traceroot
    python -m learning.eval --stub            # instant fake data, clearly labelled stub (UI wiring only)
    python -m learning.eval --report          # rebuild eval/results.json + eval/report.md from eval/runs/*.json

Run 1 = engine errand/quest.py with NO learned playbook (v0: hand-written first-pass flow, fixed sleeps, checks every step).
Run 2 = learning/replay.py with playbooks/quest.json distilled by learning/playbook.py from earlier runs' step records.
Same cases, same Notte browser, same code-enforced policy and verifier for both.
"""
from __future__ import annotations
import argparse, glob, json, os, statistics, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_DIR = os.path.join(ROOT, "eval")
RUN_DIR = os.path.join(EVAL_DIR, "runs")
CASES = [
    {"id": "C1", "task": "Quest bloodwork appointment next week in the morning", "language": "en"},
    {"id": "C2", "task": "Quest blood test tomorrow afternoon", "language": "en"},
    {"id": "C3", "task": "\u0a15\u0a41\u0a10\u0a38\u0a1f \u0a16\u0a42\u0a28 \u0a1f\u0a48\u0a38\u0a1f \u0a05\u0a17\u0a32\u0a47 \u0a39\u0a2b\u0a3c\u0a24\u0a47 \u0a38\u0a35\u0a47\u0a30\u0a47", "language": "pa"},
]
NOTTE_SESSION_USD_PER_HR = 0.01   # notte.cc/pricing (Dec 2026); residential proxies (10 USD/GB) are NOT measured here


def _clean(o):
    """Drop presigned S3 query strings (temporary credentials) from replay/viewer URLs before saving."""
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    if isinstance(o, str) and o.startswith("http") and ("X-Amz-" in o or "token=" in o.lower()):
        return o.split("?")[0] + "?<presigned query removed>"
    return o


def _meets(r) -> bool:
    from learning.cold import meets_request
    if r.get("status") != "review_ready" and not (r.get("review_details") or {}).get("date"):
        return False
    return bool(meets_request(r.get("review_details") or {}, r.get("preferences") or {})["meets_request"])


def _summ(case, label, r) -> dict:
    m = r.get("metrics") or {}
    mins = (m.get("est_cost") or {}).get("notte_session_min") or round((m.get("total_ms") or 0) / 60000, 2)
    return {"case": case["id"], "task": case["task"], "run": label, "run_id": r.get("run_id"), "stub": bool(r.get("_stub")),
            "status": r.get("status"), "success": r.get("status") == "review_ready",
            "verified": bool((r.get("verification") or {}).get("verified")),
            "chosen_slot": r.get("chosen_slot"), "step_count": m.get("step_count"),
            "notte_action_count": m.get("notte_action_count"), "total_ms": m.get("total_ms"),
            "retries": m.get("retries"), "failed_steps": m.get("failed_steps"),
            "policy_blocked": (r.get("policy") or {}).get("blocked"),
            "llm_calls": m.get("llm_calls", 0), "ended": m.get("ended"), "flow": r.get("flow"),
            "meets_request": _meets(r),
            "est_usd_session": round(mins / 60 * NOTTE_SESSION_USD_PER_HR, 5),
            "notte_session_id": m.get("notte_session_id"), "notte_replay_url": m.get("notte_replay_url"),
            "trace_url": (r.get("trace") or {}).get("url"), "error": r.get("error")}


def run_case(case, label, stub=False):
    from learning import tracing, replay
    from errand import engine
    if label == "cold":
        from learning import cold
        runner, pb = cold.run_errand_cold, None
    elif label == "run1":
        runner, pb = engine.run_errand, None
    else:
        runner, pb = replay.run_errand, replay.load_playbook()
        if stub:
            runner = engine.run_errand
    r = tracing.traced_run_errand(case["task"], {}, case["language"], pb, stub=stub, runner=runner,
                                  label={"cold": "cold-agent", "run1": "scripted-no-playbook", "run2": "learned-playbook"}.get(label, label) + "-" + case["id"])
    r["_stub"] = stub
    os.makedirs(RUN_DIR, exist_ok=True)
    s = _summ(case, label, r)
    fn = ("stub_" if stub else "") + label + "_" + case["id"] + "_" + r["run_id"][:8] + ".json"
    json.dump(_clean({**r, "_summary": s}), open(os.path.join(RUN_DIR, fn), "w"), indent=1, default=str)
    print(json.dumps({k: s[k] for k in ("case", "run", "status", "verified", "step_count", "total_ms", "retries", "failed_steps", "trace_url")}), flush=True)
    return s


def _agg(rows):
    if not rows:
        return {}
    num = lambda k: [x[k] for x in rows if isinstance(x.get(k), (int, float))]
    return {"n": len(rows), "success_rate": sum(x["success"] for x in rows) / len(rows),
            "verified_rate": sum(x["verified"] for x in rows) / len(rows),
            "avg_steps": round(statistics.mean(num("step_count")), 1) if num("step_count") else None,
            "avg_notte_actions": round(statistics.mean(num("notte_action_count")), 1) if num("notte_action_count") else None,
            "avg_total_s": round(statistics.mean(num("total_ms")) / 1000, 1) if num("total_ms") else None,
            "total_retries": sum(num("retries")), "total_failed_steps": sum(num("failed_steps")),
            "est_usd_session_total": round(sum(num("est_usd_session")), 5)}


def report(include_stub=False):
    rows = []
    for f in sorted(glob.glob(os.path.join(RUN_DIR, "*.json")), key=os.path.getmtime):
        s = json.load(open(f)).get("_summary")
        if s and (bool(s.get("stub")) == include_stub):
            rows.append(s)
    latest = {}
    for s in rows:
        latest[(s["case"], s["run"])] = s
    rows = list(latest.values())
    r1 = [x for x in rows if x["run"] == "run1"]; r2 = [x for x in rows if x["run"] == "run2"]
    a1, a2 = _agg(r1), _agg(r2)
    delta = {}
    if a1 and a2:
        for k in ("avg_steps", "avg_notte_actions", "avg_total_s"):
            if a1.get(k) and a2.get(k) is not None:
                delta[k] = {"run1": a1[k], "run2": a2[k], "change_pct": round((a2[k] - a1[k]) / a1[k] * 100, 1)}
    pb = {}
    try:
        pb = json.load(open(os.path.join(ROOT, "playbooks", "quest.json")))
    except Exception:  # noqa: BLE001
        pass
    res = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "data": "STUB (fake data, UI wiring only)" if include_stub else "live Notte runs",
           "definition": {"run1": "engine errand/quest.py, no learned playbook (v0 first-pass flow, fixed sleeps)",
                          "run2": "learning/replay.py with playbooks/quest.json (" + str(pb.get("version")) + ")",
                          "success": "status == review_ready (stops before Confirm)",
                          "verified": "review-screen read-back matches chosen_slot (errand/verify.py)",
                          "est_usd_session": "Notte browser-session minutes x USD " + str(NOTTE_SESSION_USD_PER_HR) + "/hr; proxy GB and LLM not included"},
           "cases": CASES, "runs": sorted(rows, key=lambda x: (x["case"], x["run"])), "aggregate": {"run1": a1, "run2": a2},
           "delta": delta, "playbook": {"version": pb.get("version"), "skip": pb.get("skip"), "waits": pb.get("waits")}}
    os.makedirs(EVAL_DIR, exist_ok=True)
    name = "results_stub" if include_stub else "results"
    json.dump(res, open(os.path.join(EVAL_DIR, name + ".json"), "w"), indent=1, default=str)
    L = ["# Run 1 vs Run 2: Quest bloodwork booking (stops at Review and confirm)", "",
         "Generated " + res["generated_at"] + " - data: **" + res["data"] + "**", "",
         "- **Run 1**: " + res["definition"]["run1"], "- **Run 2**: " + res["definition"]["run2"], "",
         "| Case | Run | Success | Verified | Steps | Notte actions | Time (s) | Retries | Failed steps | Slot | Trace |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for x in res["runs"]:
        cs = x.get("chosen_slot") or {}
        tr = ("[trace](" + x["trace_url"] + ")") if x.get("trace_url") else ""
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s %s | %s |" % (
            x["case"], x["run"], "yes" if x["success"] else "no", "yes" if x["verified"] else "no", x["step_count"],
            x["notte_action_count"], round((x["total_ms"] or 0) / 1000, 1), x["retries"], x["failed_steps"],
            cs.get("date", ""), cs.get("time", ""), tr))
    L += ["", "| Aggregate | n | Success | Verified | Avg steps | Avg Notte actions | Avg time (s) | Retries | Failed steps | Est. session USD |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for k, a in (("Run 1", a1), ("Run 2", a2)):
        if a:
            L.append("| %s | %s | %.0f%% | %.0f%% | %s | %s | %s | %s | %s | %s |" % (
                k, a["n"], a["success_rate"] * 100, a["verified_rate"] * 100, a["avg_steps"], a["avg_notte_actions"],
                a["avg_total_s"], a["total_retries"], a["total_failed_steps"], a["est_usd_session_total"]))
    if delta:
        L += ["", "Change Run 1 -> Run 2: " + ", ".join("%s %s -> %s (%+.1f%%)" % (k, v["run1"], v["run2"], v["change_pct"]) for k, v in delta.items())]
    if pb:
        L += ["", "## What the playbook learned", ""] + ["- skip '" + s["step"] + "': " + s["why"] for s in pb.get("skip", [])]
        L += ["- waits: %ss fixed -> %ss learned (%s)" % (pb["waits"]["v0_fixed_total_s"], pb["waits"]["v1_total_s"], pb["waits"]["rule"])]
    open(os.path.join(EVAL_DIR, ("report_stub" if include_stub else "report") + ".md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true"); ap.add_argument("--stub", action="store_true")
    ap.add_argument("--report", action="store_true"); ap.add_argument("--cases", default="C1,C2,C3")
    ap.add_argument("--runs", default="run1,run2")
    a = ap.parse_args()
    if a.live or a.stub:
        from learning import tracing
        tracing.init()
        for c in [c for c in CASES if c["id"] in a.cases.split(",")]:
            for lab in a.runs.split(","):
                run_case(c, lab, stub=a.stub)
        tracing.flush()
    report(include_stub=a.stub)


if __name__ == "__main__":
    main()
