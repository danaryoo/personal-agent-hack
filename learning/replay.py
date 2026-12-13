"""Run a distilled playbook (playbooks/quest.json) as a compiled recipe: same Notte browser, same code-enforced
Policy, same StepLog/step records and same verifier as errand/quest.py, but with the learned path (no-op steps
dropped, today skipped when learned) and learned waits.

    from learning.replay import run_errand      # drop-in for errand.engine.run_errand; uses the playbook if given
"""
from __future__ import annotations
import json, os, time, uuid
from datetime import date, timedelta

from errand import engine
from errand.engine import StepLog, date_range, parse_preferences, TIME_OF_DAY, FAKE_PATIENT, policy_probes, _est_cost
from errand.policy import Policy, PolicyViolation, PRICE, classify_task, ALLOWED_TASKS
from errand.quest import DEFAULT_PLAYBOOK, URL, RUNS_DIR, _SLOT_JS, _PAGE_PRICES_JS, _REVIEW_JS, _parse_review
from errand.verify import verify

PLAYBOOK_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "playbooks", "quest.json")


def load_playbook(path: str = PLAYBOOK_PATH) -> dict | None:
    try:
        return json.load(open(path))
    except Exception:  # noqa: BLE001
        return None


def run_quest_playbook(task, patient, language, pb: dict, prefs: dict, pol: Policy, log: StepLog) -> dict:
    from notte_sdk import NotteClient
    S = {**DEFAULT_PLAYBOOK["selectors"], **pb.get("selectors", {})}
    out = {"status": "failed", "flow": "replay", "playbook_version": pb.get("version"), "review_details": {},
           "chosen_slot": None, "verification": None,
           "metrics": {"notte_session_id": None, "notte_viewer_url": None, "notte_replay_url": None}}
    client = NotteClient()
    session = client.Session(proxies=True, solve_captchas=True, idle_timeout_minutes=3, max_duration_minutes=10)

    def act(action, target, note="", retries=0, before_retry=None, element_text="", **kw):
        for attempt in range(retries + 1):
            d = pol.check(action, target, url=kw.get("url"), element_text=element_text)
            if d["policy_decision"] == "blocked":
                log.add(action, target, False, 0, "BLOCKED by policy: " + d["rule"], d)
                return False
            t = time.time(); ok, err = True, ""
            try:
                r = session.execute(type=action, raise_on_failure=False, **kw)
                ok = bool(getattr(r, "success", True)); err = "" if ok else str(getattr(r, "message", ""))[:200]
            except Exception as e:  # noqa: BLE001
                ok, err = False, str(e)[:200]
            log.add(action, target, ok, int((time.time() - t) * 1000), (err or note) + (f" (retry {attempt})" if attempt else ""), d)
            if ok:
                return True
            if attempt < retries:
                log.retries += 1
                if before_retry:
                    before_retry()
                time.sleep(1.0)
        return False

    def js(target, code):
        d = pol.check("evaluate_js", target); t = time.time()
        try:
            v = session.evaluate_js(code=code, raise_on_failure=False)
            if not isinstance(v, str):
                dd = getattr(v, "data", None)
                v = (getattr(dd, "markdown", None) if dd is not None else None) or getattr(v, "message", "") or ""
            v = v.split("Evaluated JavaScript code:")[0].strip(); ok = True
        except Exception as e:  # noqa: BLE001
            v, ok = str(e), False
        log.add("evaluate_js", target, ok, int((time.time() - t) * 1000), (v or "")[:120], d)
        return v or ""

    def price_scan(where):
        raw = js(f"policy price scan ({where})", _PAGE_PRICES_JS)
        try:
            hits = json.loads(raw) if raw else []
        except Exception:  # noqa: BLE001
            hits = []
        priced = [h for h in hits if any(float(p) > pol.spend_cap for p in PRICE.findall(h))]
        d = pol.decide("spend_cap_scan", True, ("priced items on page (will not click): " + " | ".join(priced))
                       if priced else "no priced items on page", where=where)
        log.add("policy_scan", where, True, 0, "POLICY CHECK: page price scan", d)

    session.start()
    out["metrics"]["notte_session_id"] = session.session_id
    try:
        out["metrics"]["notte_viewer_url"] = session.debug_info().debug_url
    except Exception:  # noqa: BLE001
        pass
    slot, chosen_day = "", None
    try:
        for op in pb["path"]:
            kind, label = op["op"], op.get("label") or op.get("step", "").split(":", 1)[-1]
            if kind == "goto":
                act("goto", pb.get("start_url", URL), url=pb.get("start_url", URL))
            elif kind == "click":
                key = op["key"]
                sel = S[key].format(sex=patient.get("sex", "male").lower()) if key == "sex" else S[key]
                br = (lambda k=op.get("before_retry"): act("click", "Reject cookies", selector=S[k])) if op.get("before_retry") else None
                ok = act("click", label, selector=sel, retries=int(op.get("retries", 0)), before_retry=br)
                if not ok and not op.get("optional") and key in ("schedule",):
                    raise RuntimeError(f"{label} failed")
            elif kind == "fill":
                act("fill", op["key"], selector=S[op["key"]], value=patient[op["key"]], clear_before_fill=True)
            elif kind == "price_scan":
                price_scan(op.get("where", ""))
            elif kind == "find_slot":
                hmin, hmax = TIME_OF_DAY.get(prefs.get("time_of_day") or "", (0, 24))
                start, end = date_range(prefs.get("date_window"))
                today = date.today()
                if pb.get("skip_today"):
                    start = max(start, today + timedelta(days=1))
                for dd in range((end - today).days + 1):
                    day = today + timedelta(days=dd)
                    if day < start:
                        continue
                    lab = f"{day.strftime('%A')} {day.day} {day.strftime('%B')} {day.year}"
                    if day != today:
                        if not act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]'):
                            act("click", "next set of dates", selector='button[aria-label="choose next set of dates"]')
                            time.sleep(1.5)
                            act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]')
                        time.sleep(float(op.get("wait_after_s", 1.5)))
                    s = js(f"find open slot {day.isoformat()}", _SLOT_JS % (json.dumps(pb.get("location_contains", DEFAULT_PLAYBOOK["location_contains"])), hmin, hmax, "[]"))
                    if not s:   # slots may still be rendering: one short re-check before moving on
                        time.sleep(1.0)
                        s = js(f"find open slot {day.isoformat()} (re-check)", _SLOT_JS % (json.dumps(pb.get("location_contains", DEFAULT_PLAYBOOK["location_contains"])), hmin, hmax, "[]"))
                    if s and not s.startswith("WRONG_LOCATION"):
                        slot, chosen_day = s, day
                        break
                if not slot:
                    raise RuntimeError("no open slot matching preferences at target location")
                continue
            elif kind == "click_slot":
                act("click", f"slot {slot}", selector=f'button[aria-label="{slot}"] >> nth=0', element_text=slot)
            elif kind == "read_review":
                raw = js("read review screen", _REVIEW_JS)
                try:
                    text = json.loads(raw)["text"]
                except Exception:  # noqa: BLE001
                    text = raw
                if "Review and confirm" not in text:   # learned-wait safety net: one re-read
                    time.sleep(1.5)
                    raw = js("read review screen (re-read)", _REVIEW_JS)
                    try:
                        text = json.loads(raw)["text"]
                    except Exception:  # noqa: BLE001
                        text = raw
                rd = _parse_review(text, patient)
                out["review_details"] = rd
                out["chosen_slot"] = {"date": chosen_day.isoformat(), "time": slot.split(" not selected")[0],
                                      "location": rd.get("location", "") + ", " + rd.get("address", "")}
                v = verify(text, out["chosen_slot"], rd)
                out["verification"] = v
                log.add("verify", "review screen read-back", v["verified"], 0,
                        "verified" if v["verified"] else "MISMATCH: " + json.dumps(v["mismatches"])[:150])
                out["status"] = "review_ready" if v["verified"] else "failed"
                if not v["verified"]:
                    out["error"] = "verifier mismatch"
                try:
                    os.makedirs(RUNS_DIR, exist_ok=True)
                    path = os.path.join(RUNS_DIR, f"{log.run_id}_review.png")
                    with open(path, "wb") as f:
                        f.write(session.observe().screenshot.bytes())
                    out["metrics"]["review_screenshot"] = path
                except Exception as e:  # noqa: BLE001
                    out["metrics"]["review_screenshot_error"] = str(e)[:120]
                continue
            w = op.get("wait_after_s")
            if w:
                time.sleep(float(w))
    except PolicyViolation as e:
        out["status"] = "blocked"; out["error"] = str(e)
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


def run_errand(task: str, patient: dict, language: str, playbook: dict | None = None,
               preferences: dict | None = None, stub: bool | None = None, run_id: str | None = None,
               sandbox: str | None = None) -> dict:
    """Drop-in for engine.run_errand. Quest + a learned playbook (has 'path') -> replay; otherwise the engine."""
    if stub is None:
        stub = os.getenv("ERRAND_STUB") == "1"
    if not playbook or "path" not in playbook or stub or sandbox == "smolvm" or classify_task(task) != "quest":
        return engine.run_errand(task, patient, language, playbook, preferences=preferences, stub=stub,
                                 run_id=run_id, sandbox=sandbox)
    run_id = run_id or uuid.uuid4().hex
    patient = {**FAKE_PATIENT, **(patient or {})}
    prefs = parse_preferences(task, preferences)
    pol = Policy("quest", run_id); log = StepLog(run_id); t0 = time.time()
    td = pol.check_task()
    log.add("policy_task", "quest", td["policy_decision"] == "allowed", 0, "POLICY CHECK: task allowlist", td)
    policy_probes(pol, log)
    base = {"run_id": run_id, "task_type": "quest", "preferences": prefs}
    out = {**base, **run_quest_playbook(task, patient, language, playbook, prefs, pol, log)}
    m = out.setdefault("metrics", {})
    m.update({"run_id": run_id, "total_ms": int((time.time() - t0) * 1000), "step_count": len(log.steps),
              "notte_action_count": pol.actions, "retries": log.retries,
              "failed_steps": sum(1 for s in log.steps if not s["ok"] and s["action"] != "policy_probe")})
    m.setdefault("sandbox", {"runtime": "host"})
    m["est_cost"] = _est_cost(m["total_ms"], pol.llm_calls)
    out["steps"] = log.steps
    out["policy"] = {"limits": pol.limits(), "decisions": [d for d in pol.decisions if d["rule"] != "ok"],
                     "allowed_actions": pol.actions, "blocked": sum(1 for d in pol.decisions if d["policy_decision"] == "blocked")}
    return out
