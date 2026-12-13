"""Playbook learning loop: distill a per-site playbook from a run's step records (or its trace).

    python -m learning.playbook runs/*.json eval/runs/*.json -o playbooks/quest.json

The playbook is an executable recipe (learning/replay.py runs it) plus human-readable knowledge:
    path       ordered ops that worked (no-op / never-needed steps removed)
    selectors  reliable selectors (100% success across source runs)
    skip       steps dropped and why (evidence from the runs)
    waits      learned wait-after-action seconds (v0 used fixed sleeps)
    pitfalls   things that went wrong or need care (from failures/retries + site notes)
    evidence   per-step success rate and latency (p50/p90 ms) across the source runs
"""
from __future__ import annotations
import argparse, glob, json, os, re, statistics, time
from datetime import date

SITE_NOTES = [
    "Flaky 'Schedule appointment' click right after load: dismiss cookies ('Reject Cookies') and retry.",
    "'Who's visiting' form comes first (before reason/location); Continue stays disabled until Sex and 'Is this a mobile phone?' are chosen.",
    "ZIP from the address auto-fills the location search; no city/ZIP search step needed.",
    "Slot buttons: unavailable ones are not disabled; only aria-label ending 'not selected' + visible are real.",
    "Hidden 'Show more times' slots exist in the DOM; clicking them does nothing.",
    "Quest Mobile at-home add-on is priced ($79): never select it (spend cap $0, enforced in errand/policy.py).",
]

# step target (engine record) -> playbook op
def _norm(rec: dict) -> str:
    t = str(rec.get("target", ""))
    t = re.sub(r"\d{4}-\d{2}-\d{2}", "<day>", t)
    t = re.sub(r"\d{1,2}:\d{2} [AP]M not selected", "<time>", t)
    if rec.get("action") == "goto":
        t = "<url>"
    return f"{rec.get('action')}:{t}"

OP_FOR = {
    "goto:<url>": {"op": "goto"},
    "click:Reject cookies": {"op": "click", "key": "reject_cookies", "optional": True},
    "click:Schedule appointment": {"op": "click", "key": "schedule", "retries": 2, "before_retry": "reject_cookies"},
    "click:Continue as a guest": {"op": "click", "key": "guest"},
    "fill:first_name": {"op": "fill", "key": "first_name"}, "fill:last_name": {"op": "fill", "key": "last_name"},
    "fill:dob": {"op": "fill", "key": "dob"}, "click:sex": {"op": "click", "key": "sex"},
    "fill:address": {"op": "fill", "key": "address"}, "fill:city": {"op": "fill", "key": "city"},
    "fill:zip": {"op": "fill", "key": "zip"}, "fill:email": {"op": "fill", "key": "email"},
    "fill:phone": {"op": "fill", "key": "phone"}, "click:mobile? no": {"op": "click", "key": "mobile_no"},
    "click:Continue (who's visiting)": {"op": "click", "key": "continue", "label": "Continue (who's visiting)"},
    "click:Reason: All Other Tests": {"op": "click", "key": "reason"},
    "evaluate_js:policy price scan (location & time)": {"op": "price_scan", "where": "location & time"},
    "click:date <day>": {"op": "find_slot"},
    "click:slot <time>": {"op": "click_slot"},
    "click:Continue (location)": {"op": "click", "key": "continue", "label": "Continue (location)"},
    "evaluate_js:policy price scan (insurance)": {"op": "price_scan", "where": "insurance"},
    "click:Insurance: bring to appointment": {"op": "click", "key": "insurance_bring"},
    "click:Review details": {"op": "click", "key": "review"},
    "evaluate_js:read review screen": {"op": "read_review"},
}
# v0 fixed sleeps in errand/quest.py (seconds after the step) -> learned v1 waits
V0_WAITS = {"goto": 2.0, "click:Continue (who's visiting)": 1.5, "click:Reason: All Other Tests": 1.5,
            "click:date <day>": 2.5, "click:slot <time>": 1.5, "click:Continue (location)": 2.5,
            "click:Insurance: bring to appointment": 1.0, "click:Review details": 3.0}
ASYNC_RENDER = {"goto:<url>", "click:date <day>", "click:Review details", "click:Continue (location)"}  # content renders after the action


def load_runs(paths: list[str]) -> list[dict]:
    out = []
    for p in paths:
        for f in glob.glob(p):
            try:
                r = json.load(open(f))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(r, dict) and r.get("steps"):
                r["_file"] = f
                out.append(r)
    return out


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else None


def distill(runs: list[dict], site: str = "quest", min_wait: float = 0.5, async_wait: float = 1.5) -> dict:
    from errand.quest import DEFAULT_PLAYBOOK, URL
    scripted = [r for r in runs if r.get("flow") in (None, "scripted", "replay") and r.get("steps")]
    ok_runs = [r for r in scripted if r.get("status") == "review_ready"]
    ev: dict[str, dict] = {}
    for r in scripted:
        for s in r["steps"]:
            if s.get("action", "").startswith("policy") or s.get("action") == "verify":
                continue
            k = _norm(s)
            e = ev.setdefault(k, {"n": 0, "ok": 0, "ms": [], "notes": set()})
            e["n"] += 1; e["ok"] += 1 if s.get("ok") else 0; e["ms"].append(int(s.get("ms") or 0))
            if not s.get("ok") and s.get("note"):
                e["notes"].add(str(s["note"])[:120])
    retries = sum(int((r.get("metrics") or {}).get("retries") or 0) for r in scripted)

    skip, pitfalls = [], []
    # 1) the "page check" after the reason click: did a "Continue (reason)" ever follow it?
    pc = ev.get("evaluate_js:page check")
    cont_reason = ev.get("click:Continue (reason)")
    if pc and not cont_reason:
        skip.append({"step": "evaluate_js:page check + Continue (reason)",
                     "why": f"in {pc['n']}/{pc['n']} runs the reason click auto-advanced to the location page; the check never found work to do"})
    # 2) today's slot search: did it ever find a slot?
    today_hits, today_checks = 0, 0
    for r in scripted:
        steps = r["steps"]
        for i, s in enumerate(steps):
            if s.get("action") == "evaluate_js" and str(s.get("target", "")).startswith("find open slot"):
                prev = steps[i - 1] if i else {}
                if not str(prev.get("target", "")).startswith("date "):   # first day searched without a date click = today
                    today_checks += 1
                    today_hits += 1 if (s.get("note") or "").strip() else 0
    skip_today = today_checks > 0 and today_hits == 0
    if skip_today:
        skip.append({"step": "find open slot <today>", "why": f"today had no open slot in {today_checks}/{today_checks} runs"})
    # failures / retries -> pitfalls
    for k, e in ev.items():
        if e["ok"] < e["n"]:
            pitfalls.append(f"{k}: failed {e['n'] - e['ok']}/{e['n']} times ({'; '.join(sorted(e['notes']))[:160]})")
    if retries:
        pitfalls.append(f"{retries} retries needed across {len(scripted)} runs")
    pitfalls += SITE_NOTES

    # path from the best (fewest steps) successful run
    pref = [r for r in ok_runs if any(s.get("action") == "verify" for s in r["steps"])] or ok_runs
    best = min(pref, key=lambda r: len(r["steps"])) if pref else None
    path, seen = [], set()
    for s in (best or {}).get("steps", []):
        k = _norm(s)
        if k in seen or k not in OP_FOR:
            continue
        seen.add(k)
        op = dict(OP_FOR[k], step=k)
        e = ev.get(k, {})
        if k in V0_WAITS or k == "goto:<url>":
            op["wait_after_s"] = async_wait if k in ASYNC_RENDER else min_wait
        op["evidence"] = {"success": f"{e.get('ok', 0)}/{e.get('n', 0)}", "p50_ms": _pct(e.get("ms", []), .5),
                          "p90_ms": _pct(e.get("ms", []), .9)}
        path.append(op)
    reliable = sorted({OP_FOR[k]["key"] for k, e in ev.items() if k in OP_FOR and "key" in OP_FOR[k] and e["ok"] == e["n"]})
    v0_wait_total = sum(V0_WAITS.values())
    v1_wait_total = sum(op.get("wait_after_s", 0) for op in path)
    return {
        "site": site, "version": "quest-v1", "learned_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "start_url": URL, "location_contains": DEFAULT_PLAYBOOK["location_contains"],
        "source_runs": [{"run_id": r.get("run_id") or (r.get("metrics") or {}).get("run_id"),
                         "status": r.get("status"), "steps": len(r["steps"]),
                         "total_ms": (r.get("metrics") or {}).get("total_ms"),
                         "notte_session_id": (r.get("metrics") or {}).get("notte_session_id"),
                         "file": os.path.basename(r.get("_file", ""))} for r in scripted],
        "path": path,
        "selectors": {k: v for k, v in DEFAULT_PLAYBOOK["selectors"].items() if k in reliable},
        "skip": skip, "skip_today": skip_today,
        "waits": {"v0_fixed_total_s": v0_wait_total, "v1_total_s": v1_wait_total,
                  "rule": f"Notte execute already blocks until the action settles and the next step succeeded first try in all source runs -> {min_wait}s; {async_wait}s where content renders after the action (dates/slots, review screen); the verifier catches a short read."},
        "pitfalls": pitfalls,
        "evidence": {k: {"success": f"{e['ok']}/{e['n']}", "p50_ms": _pct(e["ms"], .5), "p90_ms": _pct(e["ms"], .9)}
                     for k, e in sorted(ev.items())},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("-o", "--out", default="playbooks/quest.json")
    a = ap.parse_args()
    pb = distill(load_runs(a.inputs))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(pb, open(a.out, "w"), indent=2)
    print(f"wrote {a.out}: {len(pb['source_runs'])} source runs, {len(pb['path'])} ops, skip={[s['step'] for s in pb['skip']]}, "
          f"waits {pb['waits']['v0_fixed_total_s']}s -> {pb['waits']['v1_total_s']}s")


if __name__ == "__main__":
    main()
