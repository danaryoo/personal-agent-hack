"""Deterministic, verified form fill for the Quest "Who's visiting" form (and the insurance choice).

Every field: fill -> read back -> compare normalized -> on mismatch clear + retype char by char (JS, with input/change events)
-> read back again. Result per field is ok / retried / failed (or skipped when an optional field is not on the page),
logged as a step and summarised in metrics["form_fields"]. A payment/card field or a price on the page stops the run.
All page access goes through two injected callables (act, js), so the logic is testable with a fake page.
"""
from __future__ import annotations
import json, re, time

STATES = {"CA": "California", "AZ": "Arizona", "NV": "Nevada", "OR": "Oregon", "WA": "Washington", "TX": "Texas",
          "NY": "New York", "FL": "Florida"}


class PaymentStop(Exception):
    """A card/payment field or a price appeared: stop immediately."""


def norm_dob(v: str) -> str:
    """Any of 1990-01-01, 1/1/1990, 01-01-1990, 01011990 -> MM/DD/YYYY."""
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", s)
    if m:
        return f"{int(m.group(2)):02d}/{int(m.group(3)):02d}/{m.group(1)}"
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$", s)
    if m:
        return f"{int(m.group(1)):02d}/{int(m.group(2)):02d}/{m.group(3)}"
    d = re.sub(r"\D", "", s)
    return f"{d[:2]}/{d[2:4]}/{d[4:8]}" if len(d) == 8 else s


def norm_phone(v: str) -> str:
    """Exactly 10 digits (a leading US 1 is dropped); anything else is returned as digits and fails the field."""
    d = re.sub(r"\D", "", str(v or ""))
    return d[1:] if len(d) == 11 and d.startswith("1") else d


def build_field_map(patient: dict) -> dict:
    """Explicit field -> expected value, from the (fake) patient data in the exact formats the form expects."""
    st = str(patient.get("state") or "CA").strip()
    st = st.upper() if len(st) == 2 else next((k for k, v in STATES.items() if v.lower() == st.lower()), st)
    return {
        "first_name": str(patient.get("first_name", "")).strip(),
        "last_name": str(patient.get("last_name", "")).strip(),
        "dob": norm_dob(patient.get("dob", "")),
        "sex": str(patient.get("sex") or "male").strip().lower(),
        "address": str(patient.get("address", "")).strip(),
        "city": str(patient.get("city", "")).strip(),
        "state": st,
        "zip": re.sub(r"\D", "", str(patient.get("zip", "")))[:5],
        "email": str(patient.get("email", "")).strip(),
        "phone": norm_phone(patient.get("phone", "")),
        "mobile": "no",
        "insurance": "bring",
    }


def _cmp(kind: str, v: str) -> str:
    v = str(v or "")
    if kind == "select":                        # the form shows "California" for "CA"
        v = STATES.get(v.strip().upper(), v)
    if kind in ("digits", "date", "mask"):
        return re.sub(r"\D", "", v)
    if kind == "email":
        return v.strip().lower()
    return re.sub(r"\s+", " ", v).strip().casefold()


# ---- page JS (selectors are CSS; arguments are JSON-encoded so quoting is safe) ----
_READ_JS = """(() => { const el = document.querySelector(%s); if (!el) return JSON.stringify({found: false});
  const tag = el.tagName.toLowerCase();
  let value = tag === 'select' ? ((el.selectedOptions[0] || {}).text || '') : ('value' in el && el.value !== undefined && el.value !== '' ? el.value : (el.innerText || el.textContent || ''));
  return JSON.stringify({found: true, tag: tag, value: String(value).trim(), checked: !!el.checked}); })()"""

_SET_TEXT_JS = """(() => { const el = document.querySelector(%s); if (!el) return 'missing'; const val = %s;
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
  el.focus(); set.call(el, ''); el.dispatchEvent(new Event('input', {bubbles: true}));
  if (el.type === 'date') { const m = val.match(/^(\\d{2})\\/(\\d{2})\\/(\\d{4})$/); set.call(el, m ? m[3] + '-' + m[1] + '-' + m[2] : val);
    el.dispatchEvent(new Event('input', {bubbles: true})); }
  else { for (const ch of val) { el.dispatchEvent(new KeyboardEvent('keydown', {key: ch, bubbles: true}));
    set.call(el, el.value + ch); el.dispatchEvent(new InputEvent('input', {data: ch, inputType: 'insertText', bubbles: true}));
    el.dispatchEvent(new KeyboardEvent('keyup', {key: ch, bubbles: true})); } }
  el.dispatchEvent(new Event('change', {bubbles: true})); el.blur(); return 'set'; })()"""

_SELECT_NATIVE_JS = """(() => { const el = document.querySelector(%s); if (!el) return 'missing'; const want = %s.map(s => s.toLowerCase());
  if (el.tagName.toLowerCase() !== 'select') return 'not-native';
  const o = Array.from(el.options).find(o => want.includes((o.text || '').trim().toLowerCase()) || want.includes((o.value || '').toLowerCase()));
  if (!o) return 'no-option'; el.value = o.value; el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); return 'selected'; })()"""

_OPEN_LISTBOX_JS = "(() => { const el = document.querySelector(%s); if (!el) return 'missing'; el.click(); return 'opened'; })()"

_PICK_OPTION_JS = """(() => { const want = %s.map(s => s.toLowerCase());
  const o = Array.from(document.querySelectorAll('[role=option], [role=listbox] li, ul[role=listbox] > *'))
    .find(x => x.offsetParent !== null && want.includes((x.innerText || '').trim().toLowerCase()));
  if (!o) return 'no-option'; o.click(); return 'picked'; })()"""

_CHOICE_READ_JS = """(() => { const f = %s, t = %s; let lab = null;
  if (f) { lab = document.querySelector('label[for="' + f + '"]'); }
  else { lab = Array.from(document.querySelectorAll('label')).find(l => (l.innerText || '').toLowerCase().includes(t)); }
  if (!lab) return JSON.stringify({found: false});
  const c = lab.control || (lab.htmlFor && document.getElementById(lab.htmlFor)) || lab.querySelector('input');
  return JSON.stringify({found: true, checked: !!(c && c.checked), has_control: !!c}); })()"""

_CHOICE_CLICK_JS = """(() => { const f = %s, t = %s; let lab = null;
  if (f) { lab = document.querySelector('label[for="' + f + '"]'); }
  else { lab = Array.from(document.querySelectorAll('label')).find(l => (l.innerText || '').toLowerCase().includes(t)); }
  if (!lab) return 'missing'; lab.click(); const c = lab.control || (lab.htmlFor && document.getElementById(lab.htmlFor));
  if (c && !c.checked) { c.click(); } return 'clicked'; })()"""

PAY_SCAN_JS = """(() => { const t = document.body.innerText || '';
  const fields = Array.from(document.querySelectorAll('input,select,textarea')).filter(x => x.offsetParent !== null)
    .map(x => ((x.getAttribute('aria-label') || '') + ' ' + (x.name || '') + ' ' + (x.id || '') + ' ' + (x.autocomplete || '') + ' ' + (x.placeholder || '')).toLowerCase());
  const pay = fields.filter(f => /card|cvv|cvc|credit|debit|expir|billing|payment|routing|account number/.test(f));
  const prices = (t.match(/\\$\\s?\\d{1,5}(?:\\.\\d{2})?/g) || []);
  return JSON.stringify({pay_fields: pay.slice(0, 5), prices: prices.slice(0, 5)}); })()"""

# field -> (kind, css selector key in playbook selectors / literal, optional?)
SPEC = [
    ("first_name", "text", "first_name", False),
    ("last_name", "text", "last_name", False),
    ("dob", "date", "dob", False),
    ("sex", "choice", None, False),
    ("address", "text", "address", False),
    ("city", "text", "city", False),
    ("state", "select", 'select[aria-label="State"], [aria-label="State"]', True),
    ("zip", "digits", "zip", False),
    ("email", "email", "email", False),
    ("phone", "mask", "phone", False),
    ("mobile", "choice", None, False),
]


def _j(x) -> str:
    return json.dumps(x)


def _parse(raw: str) -> dict:
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


class FormFiller:
    def __init__(self, act, js, log, selectors: dict, sleep=time.sleep):
        self.act, self.js, self.log, self.S, self.sleep = act, js, log, selectors, sleep
        self.results: dict[str, str] = {}

    def _rec(self, key, ok, ms, note):
        self.log.add("field_check", key, ok, ms, note)

    def payment_scan(self, where: str):
        d = _parse(self.js(f"payment stop scan ({where})", PAY_SCAN_JS))
        if d.get("pay_fields") or d.get("prices"):
            self.log.add("policy_scan", where, False, 0, "STOPPED: payment/card field or price on form page: " + json.dumps(d)[:120])
            raise PaymentStop("STOPPED: a card/payment field or price appeared: " + json.dumps(d)[:160])

    def _css(self, sel_key):
        s = self.S.get(sel_key, sel_key)
        return s

    def _read(self, key, kind, css):
        d = _parse(self.js(f"read back {key}", _READ_JS % _j(css)))
        return d

    def _retry_set(self, key, kind, css, want):
        if kind == "select":
            cands = [want, STATES.get(want, want)]
            r = self.js(f"retry select {key}", _SELECT_NATIVE_JS % (_j(css), _j(cands)))
            if r == "not-native":
                self.js(f"retry open listbox {key}", _OPEN_LISTBOX_JS % _j(css))
                self.sleep(0.4)
                self.js(f"retry pick option {key}", _PICK_OPTION_JS % _j(cands))
        else:
            self.js(f"retry type {key}", _SET_TEXT_JS % (_j(css), _j(want)))
        self.sleep(0.3)

    def fill_text(self, key, kind, css, want):
        t0 = time.time()
        pre = _parse(self.js(f"probe {key}", _READ_JS % _j(css)))
        optional = key == "state"
        if not pre.get("found"):
            if optional:
                self.results[key] = "skipped"
                self._rec(key, True, 0, "skipped: field not on this page")
                return
            # selector may not be plain CSS (playbook override): fill via the action, then we cannot read back
        if kind == "select":
            ok = self.act("select_dropdown_option", f"select {key}", selector=self.S.get(key, css), value=want, retries=0)
        else:
            ok = self.act("fill", key, selector=self.S.get(key, css), value=want, clear_before_fill=True)
        got = self._read(key, kind, css)
        if not got.get("found"):
            self.results[key] = "unverified" if ok else "failed"
            self._rec(key, ok, int((time.time() - t0) * 1000), "filled, could not read back (selector not readable)" if ok else "FAILED: fill action failed and field unreadable")
            return
        if _cmp(kind, got.get("value")) == _cmp(kind, want):
            self.results[key] = "ok"
            self._rec(key, True, int((time.time() - t0) * 1000), "ok")
            return
        self.log.retries += 1
        self._retry_set(key, kind, css, want)
        got2 = self._read(key, kind, css)
        if _cmp(kind, got2.get("value")) == _cmp(kind, want):
            self.results[key] = "retried"
            self._rec(key, True, int((time.time() - t0) * 1000), "retried: first read-back mismatched, ok after clear + retype")
        else:
            self.results[key] = "failed"
            self._rec(key, False, int((time.time() - t0) * 1000),
                      f"FAILED after 1 retry: expected {_cmp(kind, want)!r} read {_cmp(kind, got2.get('value'))!r}")

    def choose(self, key, label_for=None, label_text="", selector=None):
        t0 = time.time()
        args = (_j(label_for or ""), _j((label_text or "").lower()))
        ok = self.act("click", f"{key} choice", selector=selector, retries=0)
        st = _parse(self.js(f"read back {key}", _CHOICE_READ_JS % args))
        if not st.get("found") or not st.get("has_control", True):
            self.results[key] = "unverified" if ok else "failed"
            self._rec(key, ok, int((time.time() - t0) * 1000), "clicked, could not read back" if ok else "FAILED: click failed")
            return
        if st.get("checked"):
            self.results[key] = "ok"; self._rec(key, True, int((time.time() - t0) * 1000), "ok"); return
        self.log.retries += 1
        self.js(f"retry click {key}", _CHOICE_CLICK_JS % args)
        self.sleep(0.3)
        st2 = _parse(self.js(f"read back {key}", _CHOICE_READ_JS % args))
        if st2.get("checked"):
            self.results[key] = "retried"; self._rec(key, True, int((time.time() - t0) * 1000), "retried: ok after second click")
        else:
            self.results[key] = "failed"; self._rec(key, False, int((time.time() - t0) * 1000), "FAILED after 1 retry: option not selected")

    def fill_all(self, fmap: dict):
        self.payment_scan("who's visiting form (before fill)")
        for key, kind, sel, _opt in SPEC:
            want = fmap.get(key, "")
            if kind == "choice":
                if key == "sex":
                    sx = want if want in ("male", "female") else "male"
                    self.choose("sex", label_for=f"sex--{sx}", selector=self.S["sex"].format(sex=sx))
                else:
                    self.choose("mobile", label_for=f"mobile--{want}", selector=self.S["mobile_no"])
                continue
            if not want:
                self.results[key] = "failed"; self._rec(key, False, 0, "FAILED: no value in the patient data"); continue
            css = self.S.get(sel, sel) if sel in self.S else sel
            self.fill_text(key, kind, css, want)
        self.payment_scan("who's visiting form (after fill)")
        bad = [k for k, v in self.results.items() if v == "failed"]
        if bad:
            raise RuntimeError("form fields not entered correctly: " + ", ".join(bad))

    def choose_insurance(self):
        self.payment_scan("insurance")
        self.choose("insurance", label_text="will bring it to the appointment", selector=self.S["insurance_bring"])
        if self.results.get("insurance") == "failed":
            raise RuntimeError("form fields not entered correctly: insurance")

