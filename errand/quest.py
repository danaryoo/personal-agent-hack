"""Real Quest Diagnostics flow via Notte (observed live 2026-12-13). Stops at "Review and confirm"; never Confirms.

Path: as-home -> Reject cookies -> Schedule appointment -> Continue as a guest -> Who's visiting form
-> All Other Tests -> location list (ZIP prefilled from address) -> earliest date/slot matching preferences at the
target location -> Continue -> Insurance "will bring it" -> Review details -> verifier reads the page back.
Every Notte action is checked by the Policy BEFORE it runs and logged as one step record.
"""
from __future__ import annotations
import json, os, re, time
from datetime import date, timedelta

from .engine import StepLog, date_range, TIME_OF_DAY
from .policy import Policy, PolicyViolation, PRICE
from .verify import verify

URL = "https://appointment.questdiagnostics.com/as-home"
RUNS_DIR = os.getenv("ERRAND_RUNS_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "runs"))

DEFAULT_PLAYBOOK = {
    "site": "quest",
    "location_contains": "",   # no default: nearest location to the ZIP the user gave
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
        "Slot buttons: unavailable ones are not disabled; use aria-label ending 'not selected' (no 'unavailable') and visible.",
        "Same-day (today) often has no slots: iterate dates.",
        "Hidden 'Show more times' slots exist in DOM; clicking them does nothing - use visible ones.",
        "Continue on Who's-visiting stays disabled until Sex and 'Is this a mobile phone?' are chosen.",
        "Selecting the reason auto-advances; Continue may already be gone.",
    ],
}

_SLOT_JS = """(() => {
  const want = %s; const hmin = %d, hmax = %d; const skip = %s;
  const btns = Array.from(document.querySelectorAll('button.ds-option'));
  for (const b of btns) {
    const lab = b.getAttribute('aria-label') || '';
    if (!/(not )?selected$/.test(lab) || b.offsetParent === null) continue;
    if (skip.includes(lab.replace(/ (not )?selected$/, ''))) continue;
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


_TAKEN_JS = """(() => { const t = document.body.innerText || '';
  return (/no longer available/i.test(t) || /select a new time for your appointment/i.test(t)) ? 'taken' : ''; })()"""

_DISMISS_TAKEN_JS = """(() => {
  const dlg = Array.from(document.querySelectorAll('[role=dialog], .modal, [class*=modal], [class*=Modal]'))
    .find(d => /no longer available|select a new time/i.test(d.innerText || ''));
  const root = dlg || document;
  const b = Array.from(root.querySelectorAll('button')).find(x => /^\\s*select a new time\\s*$/i.test(x.innerText || '') && x.offsetParent !== null);
  if (b) { b.click(); return 'clicked select a new time'; }
  const c = root.querySelector('button[aria-label*=lose], button[aria-label*=ismiss]');
  if (c) { c.click(); return 'clicked close'; }
  return 'no dismiss button';
})()"""

_PAGE_PRICES_JS = """(() => { const t = document.body.innerText; const out = [];
  const re = /[^\\n]{0,60}\\$\\s?\\d{1,5}(?:\\.\\d{2})?[^\\n]{0,40}/g; let m; while ((m = re.exec(t)) && out.length < 5) out.push(m[0].trim());
  return JSON.stringify(out); })()"""

_REVIEW_JS = """(() => { const main = document.querySelector('main') || document.body;
  return JSON.stringify({text: main.innerText.slice(0, 2500), url: location.href}); })()"""


_HEADERS = ("who\u2019s visiting", "who's visiting", "reason for visiting", "location, date, and time", "insurance information",
            "review and confirm")


def _sections(text: str) -> dict:
    """Review page text -> {lower-cased section label: its lines}. Read by label, never by line position."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    secs, cur = {}, None
    for l in lines:
        key = l.lower()
        if key in _HEADERS:
            cur = key
            secs[cur] = []
        elif cur is not None and l not in ("Edit", "Cancel", "Confirm"):
            secs[cur].append(l)
    return secs


def _parse_review(text: str, patient: dict) -> dict:
    from .verify import DATE_RE, TIME_RE
    secs = _sections(text)
    get = lambda *keys: next((secs[k] for k in keys if k in secs), [])
    loc = get("location, date, and time")
    ins = get("insurance information")
    rsn = get("reason for visiting")
    who = get("who\u2019s visiting", "who's visiting")
    di = next((k for k, l in enumerate(loc) if DATE_RE.search(l)), None)
    ti = next((k for k, l in enumerate(loc) if TIME_RE.search(l)), None)
    name = loc[0] if loc else ""
    addr_lines = loc[1:di] if di is not None else loc[1:3]
    return {
        "test": rsn[0] if rsn else "",
        "location": name,
        "address": ", ".join(addr_lines),
        "date": loc[di] if di is not None else "",
        "time": TIME_RE.search(loc[ti]).group(1) if ti is not None else "",
        "patient_name": who[0] if who else f"{patient['first_name']} {patient['last_name']}",
        "insurance": "Patient will bring insurance card to the appointment"
                     if (ins and ins[0] == "No insurance provided") else (ins[0] if ins else ""),
    }


def run_quest(task, patient, language, playbook, prefs=None, pol: Policy | None = None, log: StepLog | None = None,
              keep_open: bool = False):
    from notte_sdk import NotteClient
    log = log or StepLog()
    pol = pol or Policy("quest", log.run_id)
    pb = {**DEFAULT_PLAYBOOK, **(playbook or {})}
    S = {**DEFAULT_PLAYBOOK["selectors"], **pb.get("selectors", {})}
    prefs = prefs or {}
    out = {"status": "failed", "flow": "scripted", "review_details": {}, "chosen_slot": None, "verification": None,
           "metrics": {"notte_session_id": None, "notte_viewer_url": None, "notte_replay_url": None}}

    def act(action, target, note="", retries=1, before_retry=None, element_text="", **kw):
        for attempt in range(retries + 1):
            d = pol.check(action, target, url=kw.get("url"), element_text=element_text)
            if d["policy_decision"] == "blocked":
                log.add(action, target, False, 0, "BLOCKED by policy: " + d["rule"], d)
                return False
            t = time.time()
            ok, err = True, ""
            try:
                r = session.execute(type=action, raise_on_failure=False, **kw)
                ok = bool(getattr(r, "success", True))
                err = "" if ok else str(getattr(r, "message", ""))[:200]
            except Exception as e:  # noqa: BLE001
                ok, err = False, str(e)[:200]
            log.add(action, target, ok, int((time.time() - t) * 1000),
                    (err or note) + (f" (retry {attempt})" if attempt else ""), d)
            if ok:
                return True
            if attempt < retries:
                log.retries += 1
                if before_retry:
                    before_retry()
                time.sleep(1.5)
        return False

    def js(target, code):
        d = pol.check("evaluate_js", target)
        t = time.time()
        try:
            v = session.evaluate_js(code=code, raise_on_failure=False)
            if not isinstance(v, str):
                dd = getattr(v, "data", None)
                v = (getattr(dd, "markdown", None) if dd is not None else None) or getattr(v, "message", "") or ""
            v = v.split("Evaluated JavaScript code:")[0].strip()
            ok = True
        except Exception as e:  # noqa: BLE001
            v, ok = str(e), False
        log.add("evaluate_js", target, ok, int((time.time() - t) * 1000), (v or "")[:120], d)
        return v or ""

    def page_price_scan(where):
        raw = js(f"policy price scan ({where})", _PAGE_PRICES_JS)
        try:
            hits = json.loads(raw) if raw else []
        except Exception:  # noqa: BLE001
            hits = []
        priced = [h for h in hits if any(float(p) > pol.spend_cap for p in PRICE.findall(h))]
        d = pol.decide("spend_cap_scan", True, ("priced items on page (will not click): " + " | ".join(priced))
                       if priced else "no priced items on page", where=where)
        log.add("policy_scan", where, True, 0, "POLICY CHECK: page price scan", d)

    client = NotteClient()
    keep_open = keep_open or bool((prefs or {}).get("keep_open"))     # the booking step re-attaches to this session after the user's yes
    session = client.Session(proxies=True, solve_captchas=True, idle_timeout_minutes=6 if keep_open else 3,
                             max_duration_minutes=14 if keep_open else 10)
    session.start()
    sid = session.session_id
    out["metrics"]["notte_session_id"] = sid
    try:
        out["metrics"]["notte_viewer_url"] = session.debug_info().debug_url
    except Exception:  # noqa: BLE001
        pass
    try:
        act("goto", URL, url=URL)
        time.sleep(2)
        act("click", "Reject cookies", selector=S["reject_cookies"], retries=0)
        if not act("click", "Schedule appointment", selector=S["schedule"], retries=2,
                   before_retry=lambda: act("click", "Reject cookies", selector=S["reject_cookies"], retries=0)):
            raise RuntimeError("schedule button")
        act("click", "Continue as a guest", selector=S["guest"])
        for key in ("first_name", "last_name", "dob"):
            act("fill", key, selector=S[key], value=patient[key], clear_before_fill=True)
        act("click", "sex", selector=S["sex"].format(sex=patient.get("sex", "male").lower()))
        for key in ("address", "city", "zip", "email", "phone"):
            act("fill", key, selector=S[key], value=patient[key], clear_before_fill=True)
        act("click", "mobile? no", selector=S["mobile_no"])
        act("click", "Continue (who's visiting)", selector=S["continue"])
        time.sleep(1.5)
        act("click", "Reason: All Other Tests", selector=S["reason"])
        time.sleep(1.5)
        if "find a location" not in js("page check", "document.body.innerText.slice(0,3000)"):
            act("click", "Continue (reason)", selector=S["continue"])
            time.sleep(2)
        page_price_scan("location & time")
        hmin, hmax = TIME_OF_DAY.get(prefs.get("time_of_day") or "", (0, 24))
        start, end = date_range(prefs.get("date_window"))
        today = date.today()
        slot, chosen_day = "", None
        for dd in range((end - today).days + 1):
            day = today + timedelta(days=dd)
            if day < start:
                continue
            lab = f"{day.strftime('%A')} {day.day} {day.strftime('%B')} {day.year}"
            if day != today:
                if not act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]', retries=0):
                    act("click", "next set of dates", selector='button[aria-label="choose next set of dates"]', retries=0)
                    time.sleep(2)
                    act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]', retries=0)
                time.sleep(2.5)
            slot = js(f"find open slot {day.isoformat()}", _SLOT_JS % (json.dumps(pb["location_contains"]), hmin, hmax, "[]"))
            if slot and not slot.startswith("WRONG_LOCATION"):
                chosen_day = day
                break
            slot = ""
        if not slot:
            raise RuntimeError("no open slot matching preferences at target location")
        taken: list[str] = []
        repicks = 0
        while True:
            act("click", f"slot {slot}", selector=f'button[aria-label="{slot}"] >> nth=0', element_text=slot)
            time.sleep(1.5)
            act("click", "Continue (location)", selector=S["continue"])
            time.sleep(3)
            if js("check slot-taken dialog", _TAKEN_JS) != "taken":
                break
            # Quest says the chosen slot is no longer available
            if repicks >= 2:
                log.add("slot_repick", "slot taken", False, 0, "slot taken again after 2 re-picks; giving up")
                raise RuntimeError("Quest could not hold a time slot (taken 3 times)")
            repicks += 1
            taken.append(slot.split(" not selected")[0].replace(" selected", ""))
            note = js("dismiss slot-taken dialog", _DISMISS_TAKEN_JS)
            log.add("slot_repick", "slot-taken dialog", True, 0, "slot taken, picked next: " + note)
            time.sleep(2.5)
            slot, chosen_day = "", None
            for dd in range((end - today).days + 1):
                day = today + timedelta(days=dd)
                if day < start:
                    continue
                lab = f"{day.strftime('%A')} {day.day} {day.strftime('%B')} {day.year}"
                if day != today:
                    act("click", f"date {day.isoformat()}", selector=f'div[aria-label="{lab} unselected"]', retries=0)
                    time.sleep(2.5)
                cand = js(f"find open slot {day.isoformat()} (re-pick {repicks})",
                          _SLOT_JS % (json.dumps(pb["location_contains"]), hmin, hmax, json.dumps(taken)))
                if cand and not cand.startswith("WRONG_LOCATION"):
                    slot, chosen_day = cand, day
                    break
            if not slot:
                raise RuntimeError("slot taken, and no other open slot matching preferences")
        page_price_scan("insurance")
        if not act("click", "Insurance: bring to appointment", selector=S["insurance_bring"], retries=1,
                   before_retry=lambda: time.sleep(3)):
            time.sleep(2)
        time.sleep(1.5)
        act("click", "Review details", selector=S["review"], retries=1, before_retry=lambda: time.sleep(3))
        time.sleep(3)
        raw = js("read review screen", _REVIEW_JS)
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
            obs = session.observe()
            path = os.path.join(RUNS_DIR, f"{log.run_id}_review.png")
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
        if not keep_open:
            try:
                session.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                out["metrics"]["notte_replay_url"] = session.replay(wait=True, timeout=45).mp4_url
            except Exception as e:  # noqa: BLE001
                out["metrics"]["notte_replay_error"] = str(e)[:120]
    return out


_CONFIRM_SCAN_JS = """(() => { const t = document.body.innerText;
  const fields = Array.from(document.querySelectorAll('input,select,textarea')).filter(x => x.offsetParent !== null)
    .map(x => ((x.getAttribute('aria-label') || '') + ' ' + (x.name || '') + ' ' + (x.id || '') + ' ' + (x.autocomplete || '') + ' ' + (x.placeholder || '')).toLowerCase());
  const pay = fields.filter(f => /card|cvv|cvc|credit|debit|expir|billing|payment|routing|account number/.test(f));
  const prices = (t.match(/\\$\\s?\\d{1,5}(?:\\.\\d{2})?/g) || []);
  const payText = /(credit|debit) card|card number|payment method|amount due|pay now|total due/i.test(t);
  return JSON.stringify({pay_fields: pay.slice(0, 5), prices: prices.slice(0, 5), pay_text: payText, text: t.slice(0, 2500), url: location.href}); })()"""

CONF_NUM_RE = re.compile(r"(?:confirmation|reference|appointment)\s*(?:number|no\.?|#|code|id)?\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,})", re.I)


# Selectors in the syntax the rest of quest.py already uses successfully (internal:role / :has-text).
# 'button:text-is("Confirm")' timed out after 15000 ms on the 2:46 live run.
CONFIRM_SELECTORS = ['internal:role=button[name="Confirm"s]', 'button:has-text("Confirm")', 'button[aria-label="Confirm" i]']

_CONFIRM_LOCATE_JS = """(() => {
  const vis = e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const label = e => ((e.innerText || '') + ' ' + (e.getAttribute('aria-label') || '')).trim();
  const cands = Array.from(document.querySelectorAll('button, [role=button], input[type=submit]')).filter(vis);
  const btn = cands.find(e => /^confirm$/i.test((e.innerText || e.value || '').trim()) || /^confirm$/i.test(e.getAttribute('aria-label') || ''));
  const cookie = cands.find(e => /reject cookies|accept cookies|accept all/i.test(label(e)));
  if (!btn) return JSON.stringify({found: false, cookie_banner: !!cookie, buttons: cands.map(label).slice(0, 12)});
  btn.scrollIntoView({block: 'center', inline: 'center'});
  const r = btn.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  const covered = top && top !== btn && !btn.contains(top) ? ((top.innerText || top.tagName || '').trim().slice(0, 60) || top.tagName) : null;
  return JSON.stringify({found: true, disabled: !!(btn.disabled || btn.getAttribute('aria-disabled') === 'true'),
                         covered_by: covered, cookie_banner: !!cookie, tag: btn.tagName}); })()"""


def _locate_confirm(session, pol, log) -> dict:
    """Find the Confirm button, scroll it into view, and report disabled/covered state. Never clicks anything."""
    d = pol.check("evaluate_js", "locate Confirm button")
    try:
        v = session.evaluate_js(code=_CONFIRM_LOCATE_JS, raise_on_failure=False)
        if not isinstance(v, str):
            dd = getattr(v, "data", None)
            v = (getattr(dd, "markdown", None) if dd is not None else None) or getattr(v, "message", "") or ""
        v = v.split("Evaluated JavaScript code:")[0].strip()
        res = json.loads(v)
    except Exception as e:  # noqa: BLE001
        res = {"found": True, "probe_error": type(e).__name__}     # probe failed: fall back to trying the selectors
    log.add("evaluate_js", "locate Confirm button", True, 0, json.dumps(res)[:120], d)
    return res


def confirm_quest(session_id: str, run_id: str, runs_dir: str | None = None) -> dict:
    """Gate 2, after the user's verified yes. Re-attaches to the review session and clicks Quest's Confirm once.
    Only called by engine.confirm_errand (needs ERRAND_ALLOW_CONFIRM=1). Stops (no click) if a card/payment field or a price shows."""
    from .engine import attach_session
    log = StepLog(run_id)
    pol = Policy("quest", run_id)
    out = {"status": "failed", "confirmed": False, "confirmation_number": None, "confirmation_text": None, "screenshot": None, "links": []}
    session = attach_session(session_id)

    def read(target):
        d = pol.check("evaluate_js", target)
        v = session.evaluate_js(code=_CONFIRM_SCAN_JS, raise_on_failure=False)
        if not isinstance(v, str):
            dd = getattr(v, "data", None)
            v = (getattr(dd, "markdown", None) if dd is not None else None) or getattr(v, "message", "") or ""
        v = v.split("Evaluated JavaScript code:")[0].strip()
        log.add("evaluate_js", target, True, 0, v[:100], d)
        try:
            return json.loads(v)
        except Exception:  # noqa: BLE001
            return {"text": v, "pay_fields": [], "prices": [], "pay_text": False}

    def shot(tag):
        try:
            os.makedirs(runs_dir or RUNS_DIR, exist_ok=True)
            path = os.path.join(runs_dir or RUNS_DIR, f"{run_id}_{tag}.png")
            with open(path, "wb") as f:
                f.write(session.observe().screenshot.bytes())
            return path
        except Exception:  # noqa: BLE001
            return None

    try:
        page = read("pre-confirm page scan")
        if "review and confirm" not in (page.get("text") or "").lower():
            out["error"] = "the review screen is no longer open (session expired?)"; return out
        if page.get("pay_fields") or page.get("pay_text") or page.get("prices"):
            out["status"] = "stopped_payment"
            out["error"] = "STOPPED: card/payment field or price on the review page: " + json.dumps(
                {k: page.get(k) for k in ("pay_fields", "prices", "pay_text")})
            out["screenshot"] = shot("stopped"); return out
        pol.confirm_ok = True            # the sanctioned switch: set only here, after the verified review + explicit yes + env var
        d = pol.check("click", "Confirm", element_text="Confirm")
        if d["policy_decision"] == "blocked":
            out["error"] = "BLOCKED by policy: " + d["rule"]; return out
        loc = _locate_confirm(session, pol, log)
        out["confirm_locator"] = loc
        if not loc.get("found"):
            out["error"] = "Confirm click failed: no Confirm button found on the review screen"; out["screenshot"] = shot("confirm_missing"); return out
        if loc.get("disabled"):
            out["error"] = "Confirm click failed: the Confirm button is disabled"; out["screenshot"] = shot("confirm_disabled"); return out
        if loc.get("covered_by"):
            out["error"] = "Confirm click failed: the Confirm button is covered by " + str(loc.get("covered_by"))[:80]; out["screenshot"] = shot("confirm_covered"); return out
        ok, msg = False, ""
        for sel in CONFIRM_SELECTORS:
            t = time.time()
            r = session.execute(type="click", selector=sel, raise_on_failure=False)
            ok = bool(getattr(r, "success", True))
            msg = "" if ok else str(getattr(r, "message", ""))[:160]
            log.add("click", "Confirm [" + sel + "]", ok, int((time.time() - t) * 1000), msg, d)
            if ok:
                break
        if not ok:
            out["error"] = "Confirm click failed: " + msg; out["screenshot"] = shot("confirm_failed"); return out
        time.sleep(4)
        after = read("post-confirm page")
        txt = after.get("text") or ""
        out["confirmation_text"] = txt[:1200]
        m = CONF_NUM_RE.search(txt)
        out["confirmation_number"] = m.group(1) if m else None
        out["links"] = [l for l in ("cancel", "reschedule") if l in txt.lower()]
        out["screenshot"] = shot("confirmed")
        if after.get("pay_fields") or after.get("pay_text"):
            out["status"] = "stopped_payment"; out["error"] = "STOPPED: a payment step appeared after Confirm"; return out
        done = re.search(r"confirmed|you.re all set|appointment (is )?(scheduled|booked)|see you", txt, re.I)
        out["confirmed"] = bool(done or out["confirmation_number"])
        out["status"] = "confirmed" if out["confirmed"] else "unclear"
    except Exception as e:  # noqa: BLE001
        out["error"] = type(e).__name__ + ": " + str(e)[:200]
    finally:
        try:
            session.stop()
        except Exception:  # noqa: BLE001
            pass
    out["steps"] = [dict(i=r.get("i"), action=r.get("action"), target=r.get("target"), ok=r.get("ok")) for r in (getattr(log, "steps", []) or [])] if hasattr(log, "steps") else []
    return out
