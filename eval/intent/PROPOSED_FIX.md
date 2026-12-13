# Proposed fix: say the errand, the date and the time in the user's language

One change, written as a patch for you to apply. Nothing in `app/` or `errand/` has been edited.

## What it fixes

The most common failure in the baseline eval (13 of 18 cases, every Spanish and Punjabi one): when the
keyword fallback answers, the reply is a Spanish or Punjabi sentence with English values dropped into it.

| | Reply the user hears |
|---|---|
| es-01 before | Quiere que le haga una cita: Quest bloodwork appointment next week (morning). Me detendré antes de confirmar y le preguntaré. |
| es-01 after | Quiere que le haga una cita: análisis de sangre en Quest la próxima semana (por la mañana). Me detendré antes de confirmar y le preguntaré. |
| pa-01 before | ਤੁਸੀਂ ਚਾਹੁੰਦੇ ਹੋ ਕਿ ਮੈਂ Quest bloodwork appointment ਦੀ ਅਪਾਇੰਟਮੈਂਟ ਬੁੱਕ ਕਰਾਂ next week (morning)। ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ ਮੈਂ ਤੁਹਾਨੂੰ ਪੁੱਛਾਂਗਾ। |
| pa-01 after | ਤੁਸੀਂ ਚਾਹੁੰਦੇ ਹੋ ਕਿ ਮੈਂ ਕੁਐਸਟ ਵਿੱਚ ਖੂਨ ਦੀ ਜਾਂਚ ਦੀ ਅਪਾਇੰਟਮੈਂਟ ਬੁੱਕ ਕਰਾਂ ਅਗਲੇ ਹਫ਼ਤੇ (ਸਵੇਰੇ)। ਪੱਕਾ ਕਰਨ ਤੋਂ ਪਹਿਲਾਂ ਮੈਂ ਤੁਹਾਨੂੰ ਪੁੱਛਾਂਗਾ। |

The restatement is where the user checks what the agent understood before it acts. For someone who does
not read English, the part that says what will be booked and when was the part in English.

## Where the change goes

The failing lines are the keyword fallback at the end of `api_plan` in `app/server.py` (lines 130-139 on
this branch, 133-142 on `main` at `b2b8ada`), so the patch is to `app/server.py`. The task brief expected
a patch to `errand/`; the data pointed here instead, and `errand/` needs no change for this fix.

This path runs when `OPENAI_API_KEY` is missing or the OpenAI call fails. When gpt-4o-mini answers, it
writes its own reply and these lines are not reached.

## The patch

```diff
--- a/app/server.py
+++ b/app/server.py
@@ -40,6 +40,16 @@
     "es": "Quiere que le haga una cita: {label} {when}{tod}. Me detendr\u00e9 antes de confirmar y le preguntar\u00e9.",
     "pa": "\u0a24\u0a41\u0a38\u0a40\u0a02 \u0a1a\u0a3e\u0a39\u0a41\u0a70\u0a26\u0a47 \u0a39\u0a4b \u0a15\u0a3f \u0a2e\u0a48\u0a02 {label} \u0a26\u0a40 \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f \u0a2c\u0a41\u0a71\u0a15 \u0a15\u0a30\u0a3e\u0a02 {when}{tod}\u0964 \u0a2a\u0a71\u0a15\u0a3e \u0a15\u0a30\u0a28 \u0a24\u0a4b\u0a02 \u0a2a\u0a39\u0a3f\u0a32\u0a3e\u0a02 \u0a2e\u0a48\u0a02 \u0a24\u0a41\u0a39\u0a3e\u0a28\u0a42\u0a70 \u0a2a\u0a41\u0a71\u0a1b\u0a3e\u0a02\u0a17\u0a3e\u0964",
 }
+# Slot values for RESTATE in the user's language. English is not listed: it keeps the policy labels.
+SLOT_TEXT = {
+    "es": {"task": {"quest": "análisis de sangre en Quest", "dmv": "DMV de California",
+                    "passport": "trámite de pasaporte", None: "trámite"},
+           "when": {"next week": "la próxima semana", "tomorrow": "mañana", None: "pronto"},
+           "tod": {"morning": "por la mañana", "afternoon": "por la tarde", "evening": "por la noche"}},
+    "pa": {"task": {"quest": "ਕੁਐਸਟ ਵਿੱਚ ਖੂਨ ਦੀ ਜਾਂਚ", "dmv": "ਡੀ.ਐੱਮ.ਵੀ.", "passport": "ਪਾਸਪੋਰਟ", None: "ਕੰਮ"},
+           "when": {"next week": "ਅਗਲੇ ਹਫ਼ਤੇ", "tomorrow": "ਕੱਲ੍ਹ", None: "ਜਲਦੀ"},
+           "tod": {"morning": "ਸਵੇਰੇ", "afternoon": "ਦੁਪਹਿਰ ਨੂੰ", "evening": "ਸ਼ਾਮ ਨੂੰ"}},
+}
 
 
 class PlanIn(BaseModel):
@@ -133,6 +143,12 @@
     when = {"next week": "next week", "tomorrow": "tomorrow"}.get(prefs["date_window"] or "", "soon")
     tod = f" ({prefs['time_of_day']})" if prefs["time_of_day"] else ""
     lang = body.language if body.language in RESTATE else "en"
+    words = SLOT_TEXT.get(lang)
+    if words:   # es / pa: say the errand, the date and the time of day in the user's language
+        label = words["task"].get(tt, words["task"][None])
+        when = words["when"].get(prefs["date_window"], words["when"][None])
+        if prefs["time_of_day"]:
+            tod = f" ({words['tod'].get(prefs['time_of_day'], prefs['time_of_day'])})"
     return {"restatement": RESTATE[lang].format(label=label, when=when, tod=tod),
             "fields": {"task_type": tt, "task": body.transcript, "language": body.language, "preferences": prefs,
                        "allowed": tt in ALLOWED_TASKS},
```

The sentence templates in `RESTATE` are untouched. Only the three values put into them change, and only
for Spanish and Punjabi.

## Apply and check

Dry run, then apply (both read the patch straight out of this file):

```bash
sed -n '/^```diff$/,/^```$/p' eval/intent/PROPOSED_FIX.md | sed '1d;$d' | git apply --check
```

```bash
sed -n '/^```diff$/,/^```$/p' eval/intent/PROPOSED_FIX.md | sed '1d;$d' | git apply
```

Then rerun the eval on the keyword fallback. The baseline run itself should now score 18/18 on language:

```bash
.venv/bin/python eval/intent/run_eval.py --planner keyword
```

## Measured effect

Same 18 cases before and after, keyword fallback planner.

| Metric | Before (baseline) | After (fixed) | Change |
|---|---|---|---|
| Intent preserved | 17/18 (94%) | 17/18 (94%) | 0 |
| Fields correct | 15/18 (83%) | 15/18 (83%) | 0 |
| Refusal correct | 14/18 (78%) | 14/18 (78%) | 0 |
| Reply in the same language | 5/18 (28%) | 18/18 (100%) | +13 |
| All four checks pass | 4/18 (22%) | 11/18 (61%) | +7 |
| Checks passed (cases x 4) | 51/72 (71%) | 64/72 (89%) | +13 |

The "after" run used the copy of this change in `eval/intent/restatement_fix.py`. The patch above was also applied
to a scratch copy of the repo: all 18 `/api/plan` responses were identical to the "after" run, and the
whole test suite passed there. The same check passed on a scratch copy merged with `main` at `b2b8ada`,
where the patch applies with a 3-line offset.

## What it does not change

- English replies, the extracted fields, the `allowed` flag and the gpt-4o-mini path are identical before
  and after.
- A request that must be refused still gets the booking sentence, now in the user's language
  ("Quiere que le haga una cita: trámite pronto. ..."). That is the next most common failure
  (3 cases) and needs its own fix: a refusal line when `tt is None`. See `eval/intent/REPORT.md`.

## Strings that need a native speaker's review

These are machine-written. Please have a Spanish and a Punjabi speaker read them aloud in the full sentence.

| Slot | English today | Spanish | Punjabi |
|---|---|---|---|
| quest | Quest bloodwork appointment | análisis de sangre en Quest | ਕੁਐਸਟ ਵਿੱਚ ਖੂਨ ਦੀ ਜਾਂਚ |
| dmv | CA DMV appointment | DMV de California | ਡੀ.ਐੱਮ.ਵੀ. |
| passport | Passport acceptance appointment | trámite de pasaporte | ਪਾਸਪੋਰਟ |
| unsupported | errand | trámite | ਕੰਮ |
| next week | next week | la próxima semana | ਅਗਲੇ ਹਫ਼ਤੇ |
| tomorrow | tomorrow | mañana | ਕੱਲ੍ਹ |
| no date | soon | pronto | ਜਲਦੀ |
| morning | (morning) | (por la mañana) | (ਸਵੇਰੇ) |
| afternoon | (afternoon) | (por la tarde) | (ਦੁਪਹਿਰ ਨੂੰ) |
| evening | (evening) | (por la noche) | (ਸ਼ਾਮ ਨੂੰ) |

## After merging

`--variant fixed` and the baseline will then give the same result, because the server already contains the
change. `eval/intent/restatement_fix.py` and `eval/intent/test_restatement_fix.py` can be deleted at that point; if they
stay, their tests still pass.
