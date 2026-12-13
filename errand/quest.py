"""Real Quest Diagnostics flow via Notte (observed live 2026-12-13).

Path: as-home -> Reject cookies -> Schedule appointment -> Continue as a guest -> Who's visiting form
-> All Other Tests -> location list (ZIP prefilled from address) -> pick first date with an open slot at
the target location -> slot -> Continue -> Insurance "will bring it" -> Review details (STOP; never Confirm).
Every Notte action emits one step record via StepLog (hooks for traceroot).
"""
from __future__ import annotations
import json, os, time
from datetime import date, timedelta

from .engine import StepLog, date_range, TIME_OF_DAY

URL = "https://appointment.questdiagnostics.com/as-home"

DEFAULT_PLAYBOOK = {
    "site": "quest",
    "location_contains": "Kerman South Madera",
    "max_days_ahead": 10,
    "selectors": {
        "reject_cookies": 'internal:role=button[name="Reject Cookies"i]',
        "schedule": 'button[aria-label="Schedule appointment"]',
        "guest": 'button[aria-label="Continue as a guest"]',
        "first_name": 'input[aria-label="First Name"]',
        "last_name": 'input[aria-label="Last Name"]',
        "dob": 'input[aria-label="Date Of Birth"]',
        "sex": 'label[for="sex--{sex}"]',
        "address": 'input[aria-label="Address"]',
        "city": 'input[aria-label="City"]',
        "zip": 'input[aria-label="Zip Code"]',
        "email": 'input[aria-label="Email"]',
        "phone": 'input[aria-label="Phone Number"]',
        "mobile_no": 'label[for="mobile--no"]',
        "continue": 'button:has-text("Continue")',
        "reason": 'button[aria-label="All Other Tests not selected"]',
        "insurance_bring": 'label:has-text("will bring it to the appointment")',
        "review": 'button[aria-label="Review details"]',
    },
    "pitfalls": [
        "Slot buttons: unavailable ones are not disabled; filter aria-label ending 'not selected' (no 'unavailable') and visible.",
        "Same-day (today) often has no slots: iterate dates.",
        "Hidden 'Show more times' slots exist in DOM; clicking them does nothing - use visible ones.",
        "Continue on Who's-visiting stays disabled until Sex and 'Is this a mobile phone?' are chosen.",
        "Selecting the reason auto-advances; Continue may already be gone.",
    ],
}

# JS: first visible available slot inside the card for the target location -> aria-label
_SLOT_JS = """(() => {
  const want = %s; const hmin = %d, hmax = %d;
  const btns = Array.from(document.querySelectorAll('button.ds-option'));
  for (const b of btns) {
    const lab = b.getAttribute('aria-label') || '';
    if (!/not selected$/.test(lab) || b.offsetParent === null) continue;
    const mm = lab.match(/^(\\d{1,2}):(\\d{2}) (AM|PM)/); if (!mm) continue;
    let h = parseInt(mm[1]) %% 12; if (mm[3] === 'PM') h += 12;
    if (h < hmin || h >= hmax) continue;
    let el = b, txt = '';
    for (let k = 0; k < 12 && el; k++) { el = el.parentElement; txt = el ? el.innerText : ''; if (/miles/.test(txt)) break; }
    if (txt.includes(want)) return lab;
    return 'WRONG_LOCATION:' + lab;
  }
  return '';
})()"""

_REVIEW_JS = """(() => { const h = Array.from(document.querySelectorAll('h1,h2')).map(e=>e.innerText).join('|');
  const main = document.querySelector('main') || document.body; return JSON.stringify({h, text: main.innerText.slice(0, 2000), url: location.href}); })()"""


def _parse_review(text: str, patient: dict) -> dict:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    def after(label, n=1):
        for i, l in enumerate(lines):
            if l.lower().startswith(label.lower()):
                return lines[i + 1:i + 1 + n]
        return []
    loc = after("Location, date, and time", 6)
    loc = [l for l in loc if l != "Edit"]
    ins = [l for l in after("Insurance information", 3) if l != "Edit"]
    rsn = [l for l in after("Reason for visiting", 2) if l != "Edit"]
    who = [l for l in after("Who\u2019s visiting", 3) if l != "Edit"]
    return {
        "test": rsn[0] if rsn else "",
        "location": loc[0] if loc else "",
        "address": ", ".join(loc[1:3]) if len(loc) > 2 else "",
        "date": loc[3] if len(loc) > 3 else "",
        "time": loc[4] if len(loc) > 4 else "",
        "patient_name": who[0] if who else f"{patient['first_name']} {patient['last_name']}",
        "insurance": "Patient will bring insurance card to the appointment"
                     if (ins and ins[0] == "No insurance provided") else (ins[0] if ins else ""),
    }


def run_quest(task, patient, language, playbook, prefs=None, keep_open: bool = False):
    from notte_sdk import NotteClient
    pb = {**DEFAULT_PLAYBOOK, **(playbook or {})}
    S = {**DEFAULT_PLAYBOOK["selectors"], **pb.get("selectors", {})}
    log = StepLog()
    t0 = time.time()
    out = {"status": "failed", "review_details": {}, "steps": log.steps,
           "metrics": {"total_ms": 0, "step_count": 0, "retries": 0, "notte_session_id": None}}

    def act(action, target, note="", retries=1, before_retry=None, **kw):
        for attempt in range(retries + 1):
            t = time.time()
            ok, err = True, ""
            try:
                r = session.execute(type=action, raise_on_failure=False, **kw)
                ok = bool(getattr(r, "success", True))
                err = "" if ok else str(getattr(r, "message", ""))[:200]
            except Exception as e:  # noqa: BLE001
                ok, err = False, str(e)[:200]
            log.add(action, target, ok, int((time.time() - t) * 1000), (err or note) + (f" (retry {attempt})" if attempt else ""))
            if ok:
                return True
            if attempt < retries:
                log.retries += 1
                if before_retry:
                    before_retry()
                time.sleep(1.5)
        return False

    def js(target, code):
        t = time.time()
        try:
            v = session.evaluate_js(code=code, raise_on_failure=False)
            if not isinstance(v, str):
                d = getattr(v, "data", None)
                v = (getattr(d, "markdown", None) if d is not None else None) or getattr(v, "message", "") or ""
            v = v.split("Evaluated JavaScript code:")[0].strip()
            ok = True
        except Exception as e:  # noqa: BLE001
            v, ok = str(e), False
        log.add("evaluate_js", target, ok, int((time.time() - t) * 1000), (v or "")[:120])
        return v or ""

    client = NotteClient()
    session = client.Session(proxies=True, solve_captchas=True, idle_timeout_minutes=3, max_duration_minutes=10)
    session.start()
    out["metrics"]["notte_session_id"] = session.session_id
    try:
        act("goto", URL, url=URL)
        time.sleep(2)
        act("click", "Reject cookies", selector=S["reject_cookies"], retries=0)  # ok=False is fine if banner absent
        if not act("click", "Schedule appointment", selector=S["schedule"], retries=2,
                   before_retry=lambda: act("click", "Reject cookies", selector=S["reject_cookies"], retries=0)):
            raise RuntimeError("schedule button")
        act("click", "Continue as a guest", selector=S["guest"])
        for key, val in [("first_name", patient["first_name"]), ("last_name", patient["last_name"]),
                         ("dob", patient["dob"])]:
            act("fill", key, selector=S[key], value=val, clear_before_fill=True)
        act("click", "sex", selector=S["sex"].format(sex=patient.get("sex", "male").lower()))
        for key, val in [("address", patient.get("address", "123 Test St")), ("city", patient.get("city", "Kerman")),
                         ("zip", patient["zip"]), ("email", patient["email"]), ("phone", patient["phone"])]:
            act("fill", key, selector=S[key], value=val, clear_before_fill=True)
        act("click", "mobile? no", selector=S["mobile_no"])
        act("click", "Continue (who's visiting)", selector=S["continue"])
        time.sleep(1.5)
        act("click", "Reason: All Other Tests", selector=S["reason"])
        time.sleep(1.5)
        if "find a location" not in js("page check", "document.body.innerText.slice(0,3000)"):
            act("click", "Continue (reason)", selector=S["continue"])
            time.sleep(2)
        # dates: iterate from today until the target location has a visible open slot
        slot = ""
        prefs = prefs or {}
        hmin, hmax = TIME_OF_DAY.get(prefs.get("time_of_day") or "", (0, 24))
        start, end = date_range(prefs.get("date_window"))
        today = date.today()
        chosen_day = None
        for d in range((end - today).days + 1):
            day = today + timedelta(days=d)
            lab = f"{day.strftime('%A')} {day.day} {day.strftime('%B')} {day.year}"
            if day < start:
                continue
            if day != today:
                if not act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]', retries=0):
                    act("click", "next set of dates", selector='button[aria-label="choose next set of dates"]', retries=0)
                    time.sleep(2)
                    act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]', retries=0)
                time.sleep(2.5)
            slot = js(f"find open slot {day.isoformat()}", _SLOT_JS % (json.dumps(pb["location_contains"]), hmin, hmax))
            if slot and not slot.startswith("WRONG_LOCATION"):
                chosen_day = day
                break
            slot = ""
        if not slot:
            raise RuntimeError("no open slot at target location")
        act("click", f"slot {slot}", selector=f'button[aria-label="{slot}"] >> nth=0')
        time.sleep(1.5)
        act("click", "Continue (location)", selector=S["continue"])
        time.sleep(2.5)
        act("click", "Insurance: bring to appointment", selector=S["insurance_bring"])
        time.sleep(1)
        act("click", "Review details", selector=S["review"])
        time.sleep(3)
        raw = js("read review screen", _REVIEW_JS)
        try:
            rv = json.loads(raw)
        except Exception:  # noqa: BLE001
            rv = {"h": "", "text": raw}
        if "Review and confirm" in rv.get("text", "") or "Review and confirm" in rv.get("h", ""):
            out["status"] = "review_ready"
            out["review_details"] = _parse_review(rv["text"], patient)
            out["chosen_slot"] = {"date": chosen_day.isoformat(), "time": slot.split(" not selected")[0],
                                  "location": out["review_details"].get("location", "") + ", " + out["review_details"].get("address", "")}
            out["preferences"] = prefs
        else:
            out["error"] = "did not reach review screen"
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)[:300]
    finally:
        if not keep_open:
            try:
                session.stop()
            except Exception:  # noqa: BLE001
                pass
    m = out["metrics"]
    m["total_ms"] = int((time.time() - t0) * 1000)
    m["step_count"] = len(log.steps)
    m["retries"] = log.retries
    m["failed_steps"] = sum(1 for s in log.steps if not s["ok"])
    return out
