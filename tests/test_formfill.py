import json, unittest
from errand import formfill as F
from errand.engine import StepLog


def _arg(code, marker):
    i = code.index(marker) + len(marker)
    return json.JSONDecoder().raw_decode(code[i:])[0]


class FakePage:
    """Fake DOM: selector -> field. mode 'wrong_once': first act-fill reads back wrong; 'stuck': never takes the value."""
    def __init__(self, fields):
        self.f = fields  # css -> dict(value, mode, mask, tag, options, checked)
        self.acts = []

    def act(self, action, target, selector=None, value=None, **kw):
        self.acts.append((action, target))
        fld = self.f.get(selector)
        if action == "fill" and fld is not None:
            if fld.get("mode") == "stuck":
                fld["value"] = "garbage"
            elif fld.get("mode") == "wrong_once" and not fld.get("tried"):
                fld["tried"] = True; fld["value"] = value[:-1]
            else:
                fld["value"] = self._mask(fld, value)
        return True

    @staticmethod
    def _mask(fld, v):
        if fld.get("mask") == "phone":
            d = "".join(c for c in v if c.isdigit())
            return f"({d[:3]}) {d[3:6]}-{d[6:10]}"
        return v

    def js(self, target, code):
        if "pay_fields" in code:
            return json.dumps({"pay_fields": [], "prices": []})
        if "selectedOptions" in code:  # read
            sel = _arg(code, "document.querySelector(")
            fld = self.f.get(sel)
            return json.dumps({"found": False}) if fld is None else json.dumps({"found": True, "value": fld["value"], "checked": False})
        if "const set = Object.getOwnPropertyDescriptor" in code:  # retype char by char
            sel = _arg(code, "document.querySelector("); val = _arg(code, "const val = ")
            fld = self.f[sel]; fld["value"] = self._mask(fld, val) if fld.get("mode") != "stuck" else "garbage"
            return "set"
        if "want.includes" in code and "o.value = o.value" not in code and "el.options" in code:
            sel = _arg(code, "document.querySelector(")
            fld = self.f[sel]; want = _arg(code, "const want = ") if False else None
            fld["value"] = fld["options"][0]; return "selected"
        return ""


def _S():
    return {"first_name": "#fn", "last_name": "#ln", "dob": "#dob", "address": "#ad", "city": "#ci", "zip": "#zp",
            "email": "#em", "phone": "#ph", "sex": 'label[for="sex--{sex}"]', "mobile_no": 'label[for="mobile--no"]',
            "insurance_bring": "label.ins"}


class FormFillTests(unittest.TestCase):
    def test_map_formats(self):
        m = F.build_field_map({"first_name": "Test", "last_name": "Patient", "dob": "1990-1-1", "sex": "Male",
                               "phone": "+1 (555) 555-0123", "email": "a@b.co", "address": "1 Test St", "city": "Irvine", "zip": "92618-1234"})
        self.assertEqual((m["dob"], m["phone"], m["zip"], m["state"], m["sex"]), ("01/01/1990", "5555550123", "92618", "CA", "male"))

    def _run(self, fields, patient=None):
        pg = FakePage(fields); log = StepLog("t")
        ff = F.FormFiller(pg.act, pg.js, log, _S(), sleep=lambda s: None)
        patient = patient or {"first_name": "Test", "last_name": "Patient", "dob": "01/01/1990", "sex": "male", "phone": "5555550123",
                              "email": "x@y.co", "address": "1 Test Street", "city": "Irvine", "zip": "92618"}
        return pg, log, ff, patient

    def _fields(self, **over):
        base = {"#fn": {"value": ""}, "#ln": {"value": ""}, "#dob": {"value": "", "mask": None}, "#ad": {"value": ""}, "#ci": {"value": ""},
                "#zp": {"value": ""}, "#em": {"value": ""}, "#ph": {"value": "", "mask": "phone"}}
        for k, v in over.items():
            base["#" + k].update(v)
        return base

    def test_wrong_once_is_retried_and_masked_phone_ok(self):
        pg, log, ff, pat = self._run(self._fields(ci={"mode": "wrong_once"}))
        ff.payment_scan("t")
        for key, kind, sel, _ in F.SPEC:
            if kind != "choice":
                ff.fill_text(key, kind, _S().get(sel, sel), F.build_field_map(pat)[key])
        self.assertEqual(ff.results["city"], "retried")
        self.assertEqual(ff.results["phone"], "ok")      # "(555) 555-0123" vs "5555550123": digits only
        self.assertEqual(ff.results["state"], "skipped")  # optional, not on the page
        self.assertTrue(all(r["ok"] for r in log.steps if r["action"] == "field_check"))

    def test_stuck_field_is_failed_and_raises(self):
        pg, log, ff, pat = self._run(self._fields(ln={"mode": "stuck"}))
        ff.choose = lambda *a, **k: ff.results.__setitem__(a[0], "ok")   # radios are covered separately
        with self.assertRaises(RuntimeError) as cm:
            ff.fill_all(F.build_field_map(pat))
        self.assertIn("last_name", str(cm.exception))
        self.assertEqual(ff.results["last_name"], "failed")
        bad = [r for r in log.steps if r["action"] == "field_check" and not r["ok"]]
        self.assertEqual([r["target"] for r in bad], ["last_name"])
        self.assertEqual(log.retries, 1)

    def test_native_select(self):
        flds = self._fields(); flds['select[aria-label="State"], [aria-label="State"]'] = {"value": "Select", "options": ["CA"]}
        pg, log, ff, pat = self._run(flds)
        ff.fill_text("state", "select", 'select[aria-label="State"], [aria-label="State"]', "CA")
        self.assertEqual(ff.results["state"], "retried")   # first read-back is "Select": retried via option-text select, then ok

    def test_payment_stops(self):
        pg, log, ff, pat = self._run(self._fields())
        pg.js = lambda t, c: json.dumps({"pay_fields": ["card number"], "prices": []}) if "pay_fields" in c else ""
        ff.js = pg.js
        with self.assertRaises(F.PaymentStop):
            ff.fill_all(F.build_field_map(pat))


if __name__ == "__main__":
    unittest.main()

