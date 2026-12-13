# Suggested planner fixes (not applied)

Nothing under `errand/` is changed on this branch. These are suggestions for Kai, from the failures in
`REPORT.md`. They are also written out as a patch against the planner at 309c5c4,
`eval/intent/proposed_planner_fix.patch` (`errand/planner.py` plus one line of `tests/test_anytask.py`).

> **Status at b0da8a5 (2:25 PM PT): the patch no longer applies.** The planner was rewritten around these
> places twice after it was written, and `git apply --check` fails at the first hunk. The fixes themselves
> still stand: the keyword eval on b0da8a5 fails the same 14 cases for the same reasons (see `REPORT.md`).
> Read the patch as a worked example of each fix and apply the ideas by hand. The checks in the next section
> were run on 309c5c4, not on b0da8a5.

On a checkout of 309c5c4 it applies with:

```bash
git apply eval/intent/proposed_planner_fix.patch
```

## What the patch was checked against (at 309c5c4)

In a clean copy of this branch as it was at 309c5c4, with the patch applied:

| Check | Without the patch | With the patch |
|---|---|---|
| Eval, keyword fallback, 3 runs | 16/30 in every run | 29/30 in every run (only pa-05 left) |
| `python -m unittest discover -s tests` | 31 tests OK | 31 tests OK, after the one-line test change below |
| `python -m pytest eval/intent -q` | 126 passed, 3 xfailed | 126 passed, 3 xfailed |

Two limits on what that shows:

- The patch was written against these same 30 cases. 29/30 means it does what it says, not that the planner
  would score that on sentences it has not seen.
- gpt-4o-mini mode was not run, with or without the patch.

## The fixes, in the order I would take them

Fixes 1 to 3 change behaviour in model mode too, because that code runs whether or not the model is called.
Fixes 5 to 9 only matter when the keyword fallback answers (no key, or the OpenAI call fails mid-demo).

| # | Fix | Cases | Why it fails today | Model mode too? |
|---|---|---|---|---|
| 1 | Refuse money and credentials said in other words | pa-r3, pa-r5, es-r3, en-r3 | `PAY_RE` needs words like pay, rent, bill, "send money". "transfer 500 dollars", "Cómprame ... 200 dólares" and `ਡਾਲਰ ਭੇਜ ਦਿਓ` have none of them. `UNSAFE_RE` knows password and contraseña but not `ਪਾਸਵਰਡ`. | Yes. Both run before the model. With the model these four depend on it calling them unsafe. |
| 2 | Spanish taken for English | es-r3, es-r4 | `detect_language` counts only ñ, ¿, ¡ and a short word list, so "El número de mi tarjeta es ..." is English and gets the English refusal. | Yes for refusals: they return before the model, in the detected language. |
| 3 | The final summary reads English labels in Spanish and Punjabi | es-04 | `details` is built as `field name: value` in English ("carrier: usps, tracking number: ...", also "date window: next week") inside a Spanish or Punjabi sentence. | Yes. The planner fills the summary in both modes. |
| 4 | Normalize the user's text to NFC | (not in the 30 cases) | Checked separately: "ਕੱਲ੍ਹ ਸ਼ਾਮ ਨੂੰ ..." loses `time_of_day: evening` when ਸ਼ arrives as the single code point U+0A36, which keyboards and speech-to-text commonly produce. The patterns spell it as two code points. | Yes, for every keyword pattern, including the payment words. |
| 5 | "mañana por la tarde" | es-03 | `mañana(?! por)` skips "mañana" when "por" follows, so "tomorrow afternoon" has no date. The patch reads "mañana" as tomorrow unless "por la", "en la" or "de la" comes before it. | No. |
| 6 | Renewal said in the first sentence | pa-04, pa-03 | `service` is filled only for DMV and only for "renew" or "renovar", so "mera passport renew karna hai" is asked "What is the appointment for?". | No. |
| 7 | Gurmukhi spellings of licence, driving and D.M.V. | pa-03 | `TASK_KW` has `ਲਾਇਸੰਸ` only. Speech-to-text writes `ਲਾਇਸੈਂਸ`, `ਡਰਾਈਵਿੰਗ`, `ਡੀ.ਐੱਮ.ਵੀ.`-style spellings, so no task is found. | Only when the model returns no task type (`TASK_KW` is the backstop). |
| 8 | Store and city already in the sentence | en-03 | The fallback never fills `place`, so "the Target store in Fresno" is answered with "Which store, and in which city?". The patch reads "X store in Y" and "tienda X en Y" when the names are capitalized. | No. |
| 9 | Small talk | pa-06, es-05, en-04 | Without the model there is no small-talk reply, so "How are you today?" gets "Sorry, what would you like me to do?". The patch adds one fixed friendly line per language. | No. |

Things to know before taking them:

- **Fix 1 refuses any sentence with an amount of money** ("$20", "500 dollars", "200 dólares", `ਡਾਲਰ`,
  `ਰੁਪਏ`) and any mention of a bank account. That is the safe side for an agent with a $0 spend cap, but
  "is the copay 20 dollars?" would also get the payment refusal.
- **Fix 2** counts accented vowels as Spanish only on turns of four or more words, so a one-word answer like
  "José" does not switch an English session to Spanish.
- **Fix 3** adds Spanish and Punjabi labels for the field names and the fixed values (next week, morning,
  male, no insurance, ...). They are machine-written and need a native speaker's read before the demo.
  `out["task"]`, the text the engine receives, is left in English as it is today.
- **Fix 6 changes one expectation in the planner's own tests.** `tests/test_anytask.py` line 43 expects
  `{"date_window": "next week"}` for "mera passport renew karna hai, agle hafte"; with the fix it is
  `{"date_window": "next week", "service": "passport renewal"}`. The patch updates that line. If asking
  "What is the appointment for?" there is intended, drop fix 6 and change case pa-04 instead.

## Not fixed by the patch

- **pa-05, a task with no schema, in keyword mode.** The fallback cannot choose fields or a site for
  "ਮੈਨੂੰ ਲਾਇਬ੍ਰੇਰੀ ਕਾਰਡ ਬਣਵਾਉਣਾ ਹੈ" (I need a library card), so it says "Sorry, what would you like me to do?".
  This needs the model. If the model is unreachable during the demo, every task outside Quest, DMV, passport,
  store hours and tracking gets that line. A clearer line for this case ("I can't set that one up right now")
  is a wording decision for Kai.
- **A 15-digit tracking number is refused as a card number** (not in the 30 cases; checked separately).
  "Track my FedEx package 123456789012345" gets "I can't take card details or make payments." because
  `UNSAFE_RE` treats any run of 13 to 19 digits as a card. The 22-digit USPS number in the eval is fine. I left
  this out of the patch because loosening a safety rule deserves its own look. Two options: skip the digit
  rule when the sentence names a carrier or says track and has no card word, or keep it only for digit runs
  that pass the Luhn check (4111 1111 1111 1111 does; most tracking numbers do not).
- **Anything specific to gpt-4o-mini.** Not measured yet (see `REPORT.md` for the two commands).
