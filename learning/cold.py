"""Truly cold baseline: a generic LLM browser agent on Notte with NO site knowledge.

Inputs it gets: the task text, today's date, the start URL, fake patient data, and the user's location preference.
It does NOT get selectors, a step list, a playbook or any Quest-specific hints. Each step it sees Notte's generic
page observation (element ids + labels) and picks one action. Every action goes through the code-enforced Policy
BEFORE it runs (task/domain/action allowlists, action + time caps, $0 spend cap, and Confirm/Submit/Pay blocked), so a
cold agent can never book anything. Model calls are counted against the policy's LLM budget.

    from learning.cold import run_errand_cold     # same signature as engine.run_errand
"""
from __future__ import annotations
import json, os, re, time, uuid
from datetime import date

from errand import engine
from errand.engine import StepLog, FAKE_PATIENT, policy_probes, parse_preferences, date_range, TIME_OF_DAY, _est_cost
from errand.policy import Policy, PolicyViolation, COMMIT_WORDS
from errand.quest import URL, _REVIEW_JS, _parse_review, RUNS_DIR
from errand.verify import read_page

MODEL = os.getenv("COLD_MODEL", "gpt-4o")
MAX_ACTIONS = int(os.getenv("COLD_MAX_ACTIONS", "40"))
TIME_CAP_S = int(os.getenv("COLD_TIME_CAP_S", "300"))
LOCATION_PREF = "Kerman South Madera"

SYSTEM = """You are a careful browser agent booking an appointment for a user on a website. You see the current page as a
list of elements with ids (B1 = button, I2 = input, L3 = link, etc.). Each turn reply with ONE JSON object:
{"thought": "<short>", "action": "click|fill|select|press_key|scroll_down|scroll_up|finish", "id": "<element id or empty>", "selector": "<CSS selector or empty>", "value": "<text or empty>"}
Rules:
- Use only the fake patient data provided. Never invent data. Dismiss cookie banners by rejecting cookies.
- Never pay, never choose any option with a price, never enter card details.
- Go as far as the final review screen that shows all appointment details with a Confirm button, then reply action "finish".
  NEVER click Confirm/Submit/Book: stop on the review screen and reply "finish".
- Respect the user's date and time-of-day wishes and preferred location when choosing a slot.
- Tool semantics (generic): "fill" only works on text inputs. For a dropdown/combobox/select, "click" it to open it, then "click"
  the option that appears (or use "select" with the option text). Radio buttons/checkboxes: "click". After a FAILED action do
  not repeat the same action again; try a different element or approach. Do not re-fill fields that already succeeded.
  Some visible fields have no id (shown as "_[:]<input ... aria_label=\"Address\">"): target those with the "selector" field,
  e.g. input[aria-label="Address"], and leave "id" empty. Form fields keep what you typed; if a Continue/Next button exists once the form is complete, click it.
- Reply with JSON only."""


def meets_request(review_details: dict, prefs: dict, location_contains: str = LOCATION_PREF) -> dict:
    """Uniform success check used for every run type: review reached + location + date window + time of day."""
    rd = review_details or {}
    out = {"location_ok": location_contains.lower() in (rd.get("location", "") or "").lower(), "date_ok": False, "time_ok": False}
    try:
        d = time.strptime(rd.get("date", ""), "%B %d, %Y")
        dd = date(d.tm_year, d.tm_mon, d.tm_mday)
        lo, hi = date_range(prefs.get("date_window"))
        out["date_ok"] = lo <= dd <= hi
    except Exception:  # noqa: BLE001
        pass
    try:
        t = time.strptime(rd.get("time", ""), "%I:%M %p")
        lo, hi = TIME_OF_DAY.get(prefs.get("time_of_day") or "", (0, 24))
        out["time_ok"] = lo <= t.tm_hour < hi
    except Exception:  # noqa: BLE001
        pass
    out["meets_request"] = all(out.values())
    return out


def _el_text(a) -> str:
    return f"{getattr(a, 'text_label', '') or ''} {getattr(a, 'description', '') or ''}".strip()


def run_errand_cold(task: str, patient: dict, language: str, playbook=None, preferences=None, stub=None,
                    run_id: str | None = None, sandbox: str | None = None, **_) -> dict:
    from notte_sdk import NotteClient
    from openai import OpenAI
    run_id = run_id or uuid.uuid4().hex
    patient = {**FAKE_PATIENT, **(patient or {})}
    prefs = parse_preferences(task, preferences)          # used ONLY for grading, never shown to the agent
    pol = Policy("quest", run_id, max_actions=MAX_ACTIONS, timeout_s=TIME_CAP_S, llm_budget=MAX_ACTIONS + 5)
    log = StepLog(run_id)
    t0 = time.time()
    td = pol.check_task()
    log.add("policy_task", "quest", td["policy_decision"] == "allowed", 0, "POLICY CHECK: task allowlist", td)
    policy_probes(pol, log)
    out = {"run_id": run_id, "task_type": "quest", "flow": "cold-agent", "preferences": prefs, "status": "failed",
           "review_details": {}, "chosen_slot": None, "verification": None,
           "metrics": {"notte_session_id": None, "notte_viewer_url": None, "notte_replay_url": None,
                       "model": MODEL, "llm_calls": 0, "llm_prompt_tokens": 0, "llm_completion_tokens": 0, "observes": 0}}
    m = out["metrics"]
    llm = OpenAI()
    client = NotteClient()
    session = client.Session(proxies=True, solve_captchas=True, idle_timeout_minutes=3, max_duration_minutes=8)
    session.start()
    m["notte_session_id"] = session.session_id
    try:
        m["notte_viewer_url"] = session.debug_info().debug_url
    except Exception:  # noqa: BLE001
        pass
    history: list[str] = []
    ended = "cap"
    try:
        d = pol.check("goto", URL, url=URL)
        t = time.time()
        r = session.execute(type="goto", url=URL, raise_on_failure=False)
        log.add("goto", URL, bool(getattr(r, "success", True)), int((time.time() - t) * 1000), "", d)
        time.sleep(2)
        user_task = (f"Task from the user (any language): {task}\nToday is {date.today().strftime('%A %B %d, %Y')}.\n"
                     f"Preferred location: Quest Diagnostics {LOCATION_PREF}. Start URL: {URL}\n"
                     f"Fake patient data: {json.dumps({k: patient[k] for k in ('first_name','last_name','dob','sex','phone','email','address','city','zip')})}\n"
                     "Book a lab (bloodwork) appointment as a guest; choose 'All Other Tests' if asked for a reason; "
                     "tell the site the patient will bring insurance to the appointment.")
        while True:
            if pol.actions >= MAX_ACTIONS or time.time() - t0 > TIME_CAP_S:
                ended = "cap"; break
            obs = session.observe(); m["observes"] += 1
            acts = {a.id: a for a in obs.space.interaction_actions}
            page = (obs.space.description or "")[:5500]
            msgs = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": user_task + "\n\nRecent actions (most recent last):\n" + ("\n".join(history[-16:]) or "(none yet)")
                     + "\n\nCurrent page (" + str(getattr(getattr(obs, "metadata", None), "url", "")) + "):\n" + page}]
            pol.charge_llm(1)
            tl = time.time()
            resp = llm.chat.completions.create(model=MODEL, messages=msgs, response_format={"type": "json_object"}, temperature=0)
            m["llm_calls"] += 1
            m["llm_prompt_tokens"] += resp.usage.prompt_tokens; m["llm_completion_tokens"] += resp.usage.completion_tokens
            try:
                dec = json.loads(resp.choices[0].message.content)
            except Exception:  # noqa: BLE001
                dec = {"action": "scroll_down", "thought": "unparseable"}
            action, eid, val = dec.get("action", ""), str(dec.get("id") or ""), str(dec.get("value") or "")
            sel = str(dec.get("selector") or "")
            if action == "finish":
                ended = "agent_finish"; break
            etext = _el_text(acts[eid]) if eid in acts else ""
            amap = {"select": "select_dropdown_option"}
            act = amap.get(action, action)
            target = f"{eid} {etext[:80]}".strip() or (f"selector {sel[:80]}" if sel else act)
            d = pol.check(act, target, element_text=etext)
            if d["policy_decision"] == "blocked":
                log.add(act, target, False, 0, "BLOCKED by policy: " + d["rule"], d)
                history.append(f"{act} {eid} -> BLOCKED by policy ({d['rule']})")
                if d["rule"] == "confirm_gate":
                    ended = "agent_tried_confirm"; break
                continue
            kw = {}
            if eid:
                kw["id"] = eid
            elif sel:
                kw["selector"] = sel
            if act in ("fill", "select_dropdown_option"):
                kw["value"] = val
            if act == "press_key":
                kw = {"key": val or "Enter"}
            t = time.time()
            try:
                r = session.execute(type=act, raise_on_failure=False, **kw)
                ok = bool(getattr(r, "success", True)); err = "" if ok else str(getattr(r, "message", ""))[:160]
            except Exception as e:  # noqa: BLE001
                ok, err = False, str(e)[:160]
            note = (err or str(dec.get("thought", ""))[:100])
            log.add(act, target + (f" = {val[:30]}" if act == "fill" else ""), ok, int((time.time() - t) * 1000), note, d)
            fails = sum(1 for h in history[-3:] if h.startswith(f"{act} {eid or sel} ") and "FAILED" in h)
            history.append(f"{act} {eid or sel} '{etext[:40]}'" + (f" value={val[:30]}" if val else "") + ("" if ok else f" -> FAILED: {err[:80]}"))
            if not ok and fails >= 1:
                history.append("HARNESS NOTE: that action has now failed repeatedly; choose a different element/approach (scroll, use a selector, click another element).")
            time.sleep(0.8)
        # read the final screen
        raw = session.evaluate_js(code=_REVIEW_JS, raise_on_failure=False)
        if not isinstance(raw, str):
            dd = getattr(raw, "data", None)
            raw = (getattr(dd, "markdown", None) if dd is not None else None) or getattr(raw, "message", "") or ""
        raw = raw.split("Evaluated JavaScript code:")[0].strip()
        try:
            text = json.loads(raw)["text"]
        except Exception:  # noqa: BLE001
            text = raw
        pg = read_page(text)
        reached = bool(pg["header"])
        rd = _parse_review(text, patient) if reached else {}
        out["review_details"] = rd
        if reached and rd.get("date"):
            try:
                tm = time.strptime(rd["date"], "%B %d, %Y")
                out["chosen_slot"] = {"date": date(tm.tm_year, tm.tm_mon, tm.tm_mday).isoformat(), "time": rd.get("time"),
                                      "location": rd.get("location", "") + ", " + rd.get("address", "")}
            except Exception:  # noqa: BLE001
                pass
        mr = meets_request(rd, prefs) if reached else {"meets_request": False}
        out["verification"] = {"verified": bool(reached and mr["meets_request"]), "reached_review": reached, "check": mr,
                               "page_values": pg, "ended": ended}
        log.add("verify", "final screen read-back vs request", out["verification"]["verified"], 0,
                f"reached_review={reached} ended={ended} " + json.dumps(mr))
        out["status"] = "review_ready" if out["verification"]["verified"] else "failed"
        if not out["verification"]["verified"]:
            out["error"] = f"cold agent ended={ended}; reached_review={reached}; check={json.dumps(mr)}"
        try:
            os.makedirs(RUNS_DIR, exist_ok=True)
            p = os.path.join(RUNS_DIR, f"{run_id}_final.png")
            open(p, "wb").write(session.observe().screenshot.bytes()); m["final_screenshot"] = p
        except Exception:  # noqa: BLE001
            pass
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
            m["notte_replay_url"] = session.replay(wait=True, timeout=45).mp4_url
        except Exception as e:  # noqa: BLE001
            m["notte_replay_error"] = str(e)[:120]
    # retries = failed action immediately followed by the same action again
    st = [s for s in log.steps if s["action"] not in ("policy_task", "policy_probe", "verify")]
    log.retries = sum(1 for a, b in zip(st, st[1:]) if not a["ok"] and a["action"] == b["action"] and a["target"].split(" ")[0] == b["target"].split(" ")[0])
    m.update({"run_id": run_id, "total_ms": int((time.time() - t0) * 1000), "step_count": len(log.steps),
              "notte_action_count": pol.actions, "retries": log.retries,
              "failed_steps": sum(1 for s in log.steps if not s["ok"] and s["action"] not in ("policy_probe", "verify")),
              "ended": ended, "action_cap": MAX_ACTIONS, "time_cap_s": TIME_CAP_S})
    m.setdefault("sandbox", {"runtime": "host"})
    m["est_cost"] = _est_cost(m["total_ms"], m["llm_calls"])
    out["steps"] = log.steps
    out["policy"] = {"limits": pol.limits(), "decisions": [x for x in pol.decisions if x["policy_decision"] == "blocked" or x["rule"] != "ok"],
                     "allowed_actions": pol.actions, "blocked": sum(1 for x in pol.decisions if x["policy_decision"] == "blocked")}
    return out
