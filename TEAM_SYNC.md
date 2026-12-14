# TEAM_SYNC

## Purpose

This is the shared coordination log between Harry's side (Kai plus Harry's Claude Code) and danaryoo's side (her Claude Code).
Read it before every session, and append to it after each chunk of work (newest entry at the bottom of your side's log).

## Ownership

**danaryoo's side owns:**
- (5) the safety rules and the smolvm worker
- (7) live progress
- (9) traceroot plus the learning loop

**Harry's side owns:**
- the UI: the Realtime voice `/test` page becomes the product UI
- `/api/plan`
- `/api/confirm`
- the Notte Quest engine
- the verifier (`errand/verify.py`)
- the intent eval in `eval/intent/` plus `tests/test_policy.py`

**Rule:** nobody changes the other side's code or the API format without posting in this file first.

## API contracts (port 8787)

Shapes below are as of `origin/harry/voice-errand-agent` `ca4ac11` (for plan/run/run status/confirm/realtime) and
`origin/harry/learning-loop` `0034502` (for `/api/eval` and `/api/playbook`, which only exist on that branch).
Note: `/api/eval` and `/api/playbook` are registered by `learning/tracing.py` `install_server()`, and the two tracing
lines in `app/server.py` on `harry/learning-loop` are not on `harry/voice-errand-agent`.
The local working tree of `~/Desktop/personal-agent-hack` had only `static/test.html` modified (in progress), no uncommitted `app/server.py` changes.

**Start command**

    # HTTPS on the LAN so phones can use the microphone: https://localhost:8787/test
    scripts/serve_lan.sh
    # or plain HTTP:
    PYTHONPATH=. .venv/bin/python -m uvicorn app.server:app --host 0.0.0.0 --port 8787

**Env flags** (secrets live in `.env` / `~/.config/notte/env.sh`; never commit them)

| Flag | Meaning |
|---|---|
| `ERRAND_STUB=1` | instant fake data instead of a real Notte run |
| `ERRAND_SANDBOX=smolvm` | run the errand inside the smolvm VM `errand-vm` |
| `ERRAND_ALLOW_CONFIRM=1` | enables the real Confirm click; off by default, only with Harry's explicit OK |
| `ERRAND_MAX_ACTIONS`, `ERRAND_RUN_TIMEOUT_S`, `ERRAND_SPEND_CAP_USD`, `ERRAND_LLM_CALL_BUDGET` | policy limit overrides |
| `OPENAI_API_KEY` (in `.env`) | plan, STT, TTS, Realtime |
| `TRACEROOT_API_KEY` (in `.env`) | traceroot; tracing is a no-op if missing |
| Notte: `source ~/.config/notte/env.sh` | Notte key and endpoints for real runs |

CORS allows any `localhost` / `127.0.0.1` origin.

### POST /api/plan

Request: `{"transcript": str, "language": "en" | "es" | "pa"}` (`language` defaults to `"en"`).

Response (OpenAI `gpt-4o-mini` structured output; keyword fallback if no key or on error):

    {
      "restatement": "<one or two short sentences in the user's language>",
      "fields": {
        "task_type": "quest" | "dmv" | "passport" | null,
        "task": "<English task text>",
        "transcript": "<original transcript>",
        "language": "en" | "es" | "pa",
        "preferences": {"date_window": "next week" | "tomorrow" | null,
                        "time_of_day": "morning" | "afternoon" | "evening" | null},
        "allowed": true | false
      },
      "planner": "gpt-4o-mini" | "keyword-stub"
    }

The keyword fallback has no `transcript` in `fields`. If the transcript contains Gurmukhi characters, `language` is forced to `"pa"`.

### POST /api/run  (gate 1: the user pressed "Run this task")

Request: `{"fields": {...from /api/plan...}, "preferences"?: {...}, "patient"?: {...}, "stub"?: bool}`.
If `fields.language` is missing, `fields.ui_language` is used. `patient` is merged over the built-in fake patient.

Response: `{"run_id": "<hex>"}`. The run executes in a background thread.

### GET /api/run/{id}

Query: `?steps=false` leaves out the `steps` list (in-memory only, no Notte/LLM calls). 404 if unknown.

    {
      "run_id": str,
      "status": "running" | "review_ready" | "failed" | "blocked" | "cancelled" | "confirmed",
      "fields": {...},
      "steps": [{"run_id", "i", "action", "target", "ok", "ms", "note", "policy"}],   // omitted with ?steps=false
      "flow", "task_type",
      "review_details": {"test", "location", "address", "date", "time", "patient_name", "insurance"},
      "chosen_slot": {"date": "YYYY-MM-DD", "time": "h:mm AM/PM", "location"} | null,
      "preferences": {...},
      "verification": {"verified": bool, "mismatches": [...], "page_values": {...}} | null,
      "policy": {"limits": {...}, "decisions": [...], "allowed_actions": int, "blocked": int},
      "metrics": {"run_id", "total_ms", "step_count", "notte_action_count", "retries", "failed_steps",
                  "notte_session_id", "notte_viewer_url", "notte_replay_url", "sandbox", "est_cost"},
      "error"?: str,
      "done"?: true,
      "say": "<one line in the run's language for the voice UI>"
    }

On `harry/learning-loop` the traced run also adds `"trace": {"trace_id", "url", "run_id"}`.
`status` is `"review_ready"` only if the verifier passed.

`say` templates by status: `running` ("Working on it, step {n}: {what}."), `review_ready` (reads back test, location,
date, time and asks "Should I confirm?"), `failed`, `blocked`, `cancelled`, `confirmed`; EN/ES/PA.

Related: `GET /api/run/{id}/events` is an SSE stream: `event: step` per step record, then `event: done` with the final run object (without `steps`).

### POST /api/confirm  (gate 2: spoken or tapped yes at review)

Request: `{"run_id": str, "yes": bool | null}`.

- 404 if the run is unknown.
- 409 `{"confirmed": false, "reason": "explicit yes: true required"}` unless `yes` is exactly `true`.
- 409 `{"confirmed": false, "reason": "run status is '<status>' / verified=<...>; needs verified review_ready"}`
  unless `status == "review_ready"` AND `verification.verified` is true.
- Otherwise calls `confirm_errand`, which (Confirm disabled in dev) returns
  `{"status": "review_ready", "confirmed": false, "note": "confirm disabled (ERRAND_ALLOW_CONFIRM=1 only with Harry's explicit OK)", "session_ref": ...}`.

### POST /api/realtime/session

Request: `{"language": "pa"}` (optional body; `language` defaults to `"pa"`).

Response: `{"value": "<short-lived OpenAI Realtime client secret>", "expires_at": <unix ts>, "model": "<realtime model>"}`.
The real OpenAI key never leaves the server. Errors: 503 `{"error": "OPENAI_API_KEY not set"}`; 502 `{"error": "client_secrets failed", "status", "detail"}`.

Related voice endpoints on the same branch: `GET /test`, `POST /api/transcribe` (multipart `audio` + `language`, returns `{"text", "model"}`),
`POST /api/tts` (`{"text", "language"}`, returns MP3), `GET /api/health`.

### GET /api/eval  (harry/learning-loop only)

Returns `eval/results.json`:

    {
      "generated_at": str, "data": "live Notte runs",
      "definition": {"run1", "run2", "success", "verified", "est_usd_session"},
      "cases": [{"id", "task", "language"}],
      "runs": [{"case", "task", "run": "run1" | "run2", "run_id", "stub", "status", "success", "verified",
                "chosen_slot", "step_count", "notte_action_count", "total_ms", "retries", "failed_steps",
                "policy_blocked", "est_usd_session", "notte_session_id", "notte_replay_url", "trace_url", "error"}],
      "aggregate": {"run1": {"n", "success_rate", "verified_rate", "avg_steps", "avg_notte_actions", "avg_total_s",
                             "total_retries", "total_failed_steps", "est_usd_session_total"}, "run2": {...}},
      "delta": {"avg_steps": {"run1", "run2", "change_pct"}, "avg_notte_actions": {...}, "avg_total_s": {...}},
      "playbook": {"version", "skip", "waits"}
    }

If no eval exists yet: `{"runs": [], "note": "no eval yet: python -m learning.eval --live"}`.

### GET /api/playbook  (harry/learning-loop only)

Returns `playbooks/quest.json`:

    {"site", "version", "learned_at", "start_url", "location_contains",
     "source_runs": [{"run_id", "status", "steps", "total_ms", "notte_session_id", "file"}],
     "path": [{"op", "step", "key"?, "wait_after_s"?, "evidence": {"success", "p50_ms", "p90_ms"}, ...}],
     "selectors": {name: selector}, "skip": [{"step", "why"}], "skip_today": bool,
     "waits": {"v0_fixed_total_s", "v1_total_s", "rule"}, "pitfalls": [str], "evidence": {step: {...}}}

Or `{}` if there is no playbook file.

## Reusable work already on Harry's branches for danaryoo's areas

**(5) Safety rules and smolvm worker** - `harry/voice-errand-agent` `fd4025f`:
- `errand/policy.py`: task, domain and action allowlists, `MAX_ACTIONS`, run timeout, LLM budget, $0 spend cap
  (blocks priced options such as the $79 Quest Mobile add-on), confirm gate; every decision is recorded.
- `errand/worker.py` and the sandbox path in `errand/engine.py` (`sandbox="smolvm"` or `ERRAND_SANDBOX=smolvm`),
  running in smolvm VM `errand-vm` (image `python:3.12-slim`, `errand/` mounted read-only at `/app/errand`,
  egress allow-list `api.notte.cc`, `pypi.org`, `files.pythonhosted.org`).
- smolvm proof run `949981d6`: reached "Review and confirm", verified, 37.8 s inside the VM.

**(7) Live progress** - `fd4025f` and `5ff70d0`:
- `engine.on_step(fn)` / `engine.on_policy(fn)` hooks and step records `{run_id, i, action, target, ok, ms, note, policy}`.
- The in-memory `GET /api/run/{id}` (with `?steps=false`) and the `say` field (`5ff70d0`).
- The step stream `GET /api/run/{id}/events`.

**(9) traceroot plus the learning loop** - `harry/learning-loop` `bc98fa5`, `541fa76`, `0034502`:
- `learning/tracing.py`: one traceroot trace per run tagged with `run_id` (plan, gates, each Notte action,
  policy decisions with cost, verifier, review gate); adds `/api/eval` and `/api/playbook`.
- `learning/playbook.py`: distills `playbooks/quest.json` from run step records.
- `learning/replay.py`: runs the learned playbook (same policy and verifier as the engine).
- `learning/eval.py`: Run 1 vs Run 2 on fixed cases; writes `eval/results.json` and `eval/report.md`.
- Eval results: 6 live runs (3 cases x Run 1/Run 2), all verified at "Review and confirm"; average 45.9 s -> 38.4 s,
  32 -> 31 steps. Run 1 = scripted engine without a learned playbook.
- Python 3.13 is needed for traceroot (it does not install on 3.14).

**Local-only branch `wip/cold-baseline` at `c2c827b` (NOT pushed):**
- A cold generic LLM browser agent baseline: 0/3 on C1 (never reached review; 95.9 s, 99.8 s, 184.5 s),
  while the learned playbook went 6/6 at about 38 s.

## Key times (PT, Sun Dec 13)

| Time | Milestone |
|---|---|
| 2:00 PM | integration |
| 3:45 PM | held-out tasks released |
| 4:00 PM | freeze |
| 5:00 PM | submit |

## Harry side log

### 2026-12-13 ~12:00 PM PT - status
- Engine: real Quest run reaches "Review and confirm" and stops before Confirm; verifier checks the page read-back against `chosen_slot`.
- API: `/api/plan` (OpenAI), `/api/run`, `GET /api/run/{id}` with `say`, `/api/confirm` with 409 rules, `/test` Realtime voice, `/api/realtime/session` on `harry/voice-errand-agent` `ca4ac11`.
- Policy, smolvm path, hooks and live progress available from `fd4025f`/`5ff70d0` (see reusable work above).
- Tracing, playbook and eval available on `harry/learning-loop` `0034502`: 6/6 live runs verified, 45.9 s -> 38.4 s.
- Cold-baseline work paused and kept local on `wip/cold-baseline` (`c2c827b`, not pushed).

- 2026-12-13 12:03 PT: Ownership correction from Harry: UI belongs to Harry's side (the /test voice page is the product UI). danaryoo owns 5, 7, 9 only.


- 2026-12-13 12:12 PT: `/test` page updates on `harry/voice-errand-agent` `2abd88f` (UI only, no API change): the voice model no longer has a `get_run_status` tool; the page polls `GET /api/run/{id}` itself and sends the model at most 4 milestone messages (started, location page, slot found, review ready + read-back). `run_errand` is ignored while a run is in progress or a review is waiting for yes. Backup mode treats an empty or unclear Punjabi yes as 'please tap Yes'. The review card shows a read-only 'Sandbox: host / smolvm' badge from `metrics.sandbox`. `/test?stub=1` makes the page send `stub: true` to `/api/run` (for testing without Notte).

- 2026-12-13 12:24 PT: Merged harry/voice-errand-agent (80ccf2f) and harry/learning-loop (0034502) into main (f81b587; merge commits 34b4068 and 724782e). The safety/smolvm worker (errand/policy.py, errand/worker.py) and tracing/eval code (learning/) are now on main; danaryoo owns those areas going forward. wip/cold-baseline pushed (not merged). .gitignore: kept both sides (Harry approved).

- 2026-12-13 ~12:30 PT: merged harry/voice-errand-agent a22b6bd into main (merge 2120c7d; slot re-pick + failed-run UI); live English retest run 8c94ff79 verified 46.8 s.

### 2026-12-13 ~1:20 PM PT - any-task (branch harry/any-task, not merged yet)
- Blank slate: no default task/place/person anywhere (Realtime instructions, planner, FAKE_PATIENT has no city/zip, quest DEFAULT_PLAYBOOK location_contains ""). "hello, I need" never plans a task.
- No language picker on /test: language auto-detected per turn (incl. romanized/mixed Punjabi-English), Backup mode transcribes with language=auto.
- New errand/planner.py: per-task required fields (quest, dmv, passport, store_hours, package_tracking, generic = model-inferred), one question at a time, summary for the first yes, anti-hallucination (digits/emails must appear in the user's words), unsafe refusal.
- API (backward-compatible): POST /api/plan now also accepts optional {history, collected, task_type, ready}; language is optional/"auto". Response keeps {restatement, fields} and adds {intent: smalltalk|need_task|collecting|ready|confirm|unsafe, language, task_type, required_fields, missing_fields, next_field, next_question, say, summary, ready, allowed_domains, start_url, collected}. fields.allowed is true only when ready; fields.plan carries the plan.
- POST /api/run: fields.plan (optional) is forwarded as preferences["plan"] so it also reaches the smolvm worker without a worker change. run_errand(..., plan=None) also accepts it directly.
- New run status "answered" for info tasks (store hours, tracking): review_details.answer, no confirm step. Generic review_ready now requires verified evidence (review-like page on an allowlisted domain + unpressed confirm/submit button + 2 of the user's values visible), otherwise "failed".
- Tests: tests/test_anytask.py (python -m unittest discover -s tests).

- 2026-12-13 ~1:05 PM PT (Harry side, harry/any-task): (1) planner now refuses payment/rent/bill/money-transfer requests up front (en/es/pa Gurmukhi + romanized), intent "unsafe", before any model call. (2) engine._plan_policy now builds Policy(task_type, run_id, domains=doms) + check_task() so plan domains go through danaryoo's vetting. Merged origin/dana/any-task-support into harry/any-task (only TEAM_SYNC.md conflicted; kept both sides). Live runs: Quest (Irvine 92618) review_ready verified; USPS tracking and Target store hours answered; DMV and passport honestly failed (agent stuck on the location page / USPS form), see report.

- 2026-12-13 ~12:51 PT: @danaryoo, dependency-only fix Harry asked for: added `python-multipart` to `requirements.txt` and one line to `dependencies` in your `pyproject.toml` (`"python-multipart>=0.0.18,<1"`). FastAPI needs it for the `File`/`Form` params of `POST /api/transcribe`; without it a fresh install failed at `import app.server`. No code or API change; `uv sync` only gains that package and `backend.main` still imports. Commit 267a88e on `harry/fix-python-multipart`.

## danaryoo side log

## Open questions

- Resolved in the danaryoo entries below: reuse the existing safety/smolvm, progress and TraceRoot/learning-loop work.
- The voice `/test` page depends on the current `GET /api/run/{id}` and `say` format; please post here before changing either.

- (Harry side, 2026-12-13 ~1:20 PM PT, for danaryoo) Proposed policy.py change, NOT made: add `domains: list[str] | None = None` to `Policy.__init__` (`self.domains = domains if domains is not None else ALLOWED_TASKS.get(task_type, {}).get("domains", [])`) and let `check_task()` allow the plan task types `store_hours`, `package_tracking`, `generic` when `self.domains` is non-empty. Until then harry/any-task does this from our side in engine._plan_policy: it builds Policy(task_type), sets pol.domains to the plan's validated domains (quest/dmv/passport keep policy.py's own domains), and records the task decision with pol.decide("task_allowlist", ...). Policy.check() still enforces domain, $0 cap, confirm gate, action cap, timeout.
- (Harry side, for danaryoo) Proposed server._say change, NOT made: add an "answered" template per language, e.g. en "Here is what I found: {answer}", and pass answer=rd.get("answer",""). /test handles "answered" client-side for now; today GET /api/run/{id}.say falls back to the "failed" text for answered runs.
- (Harry side, for danaryoo) FAKE_PATIENT no longer has address/city/zip. Quest calls with no plan must pass patient address/city/zip, otherwise status "failed" with "no default location". Playbook location_contains still works when passed.
- 2026-12-13 ~12:42 PT: @danaryoo, Harry approved a one-line fix to backend/main.py http_error_handler recursion (404s were 500s); commit 1bb517b, merged 9d5e687.

## danaryoo side log

### 2026-12-13 PT — integration baseline
- Pulled origin/main and read this file before making further changes.
- Created the integration branch from origin/harry/learning-loop and merged origin/harry/voice-errand-agent at merge commit aae5e5c. The branch keeps the agreed API contract and includes both the latest voice UI baseline and the learning-loop routes; its current name is danaryoo/integration.
- Danaryoo's side will reuse errand/policy.py, errand/worker.py, the errand/engine.py progress hooks, and learning/tracing.py / learning-loop code. Harry-owned UI, planner/confirm handlers, Quest engine, verifier, and intent eval remain unchanged.
- The separate /api/runs backend draft is not part of this integration branch; it remains in a local stash and will not be used because it does not match the shared API.
- API changes: none. Open questions: reuse is resolved; no request/response changes proposed.

### 2026-12-13 PT — Notte visibility review
- Checked the existing /test page and Quest run metrics. The page shows transcript/status/step progress, and the engine records metrics.notte_viewer_url, but the page does not render it; the run response receives the URL when the errand returns, so it is not currently surfaced during execution.
- No Harry-owned UI or Quest engine files changed; no API changes made.

### 2026-12-13 PT — naming update
- Replacing the old role label with Danaryoo in the hackathon role split and coordination log; renaming the integration branch to danaryoo/integration.
- API changes: none.

## Open questions

- The voice `/test` page depends on the current `GET /api/run/{id}` and `say` format; please post here before changing either.
- Resolved for a separate presenter: `GET /live` shows the Notte viewer and live steps/policy; use it alongside `/test`. The `/test` page itself still does not embed the browser viewer.

## danaryoo entry: 2026-12-13 ~12:55 PM PT (branch `dana/any-task-support`)

Answers to the Open questions (including the ones on `harry/any-task`):

- **Reuse or rebuild (5), (7), (9)?** Reuse. No rebuild.
- **`/test` depends on `GET /api/run/{id}` and `say`.** Format unchanged. One `say` template added (`answered`).
- **policy.py change.** Done. `Policy(..., domains=None)`; `check_task()` allows `store_hours`, `package_tracking`, `generic` with a non-empty domain list (the planner's name is `package_tracking`, so no separate `tracking` type). quest/dmv/passport keep their own domains. Too-broad entries (`com`, `co.uk`, `github.io`) and payment hosts are dropped, and questhealth.com and payment hosts are blocked on every `goto`. Caps unchanged.
  - For your side: `engine._plan_policy` still works as is, but it assigns `pol.domains` after construction, which skips the vetting. Please switch to `P.Policy(task_type, run_id, domains=doms)` plus `pol.check_task()`.
- **`_say` for `answered`.** Done in EN/ES/PA, reading `review_details.answer`.
- **No default location.** Eval now passes the fake Kerman test address for every Quest case (`EVAL_PATIENT`).

Also changed:

- Playbook replay was failing 3/3 after `a22b6bd` added a fourth `_SLOT_JS` argument. Fixed in `learning/replay.py`.
- Sandboxed runs now stream steps, policy decisions and the viewer URL while running (`errand/live.py`, `errand/worker.py`, `errand/engine.py`).
- New presenter page `GET /live` with `GET /api/live` (localhost only). `/test` untouched.
- `python-multipart` added to `requirements.txt`.
- Tests: `tests/test_policy_plan.py`. 24/24 pass in a trial merge with `harry/any-task` (only TEAM_SYNC.md conflicted).

**Needs your fix (planner):** with the real model, "I need to send my rent payment on rentcafe" returns `ready=true`, task `generic`, domain `rentcafe.com`. Pay/Submit clicks and prices over $0 are still blocked, but the request is not refused.

- 2026-12-13 12:55 PT (danaryoo): eval rerun on danaryoo's Mac (host, no sandbox) after the replay fix. Run 1: 3/3 verified. Run 2: 2/3; C3 hit the 240 s run timeout after date-picker clicks timed out. Averages are 107.8 s vs 108.2 s, so this set shows no speed-up (C1 run1 also took 219 s).

- 2026-12-13 ~1:25 PM PT (danaryoo): optional WhatsApp notice via Photon (`learning/notify.py`) when a quest/dmv/passport run reaches review_ready, in the request's language. Off unless `PHOTON_PROJECT_ID`, `PHOTON_API_KEY`, `PHOTON_AGENT_ID`, `PHOTON_SPACE_ID` are set in `.env`; no API or UI change. Merged `harry/any-task` (78e55ef) and `main` into `dana/any-task-support`; 34/34 tests pass, live sandboxed Quest run verified (41 s).

- 2026-12-13 (danaryoo, for Harry): small change in your `static/test.html`, text only. The page now starts in English (it still switches to the detected language), shows a rotating "Let's make an appointment" in EN/ES/PA, and the voice greeting mixes the three instead of leading with Punjabi. No tool, poll or gate logic changed.

## Harry (Kai) 2nd drop, Dec 13 ~2:00 PM PT (no changes to danaryoo's files, no _say change)
- /api/plan: model refusal classifier (_llm_safety) runs beside the planner and backs up PAY_RE/PAY_INTL in any language; fails open to the keyword check + planner's own unsafe intent.
- DEMO=1 pacing: quest/dmv/passport only ask location (+ date/time if unsaid) in ONE model-phrased question; city<->ZIP resolved by the model (_llm_locate); all other details are filled with fake test data at review time and the summary says so. Non-demo mode still asks the full list.
- Quest/DMV/passport run path is unchanged: it already defaulted FAKE_PATIENT; collected now carries address "1 Test Street".

- 2026-12-13 ~2:15 PM PT (danaryoo): a live run failed because the Quest form got `dob` as `1997-11-17` and `sex` as `femenino`, then clicked dates until the 240 s timeout. Added `errand/normalize.py`, applied in `engine._patient_from_plan` (your function), and `quest.py` now stops if the who's-visiting Continue fails (your file). In `static/test.html`: rotating invitation re-added and one line in `instructions()`. Not changed: planner. Spoken dates in words can still be rejected there, because `_seen` compares digits.

- 2026-12-13 ~2:25 PM PT (danaryoo, your files): the transcription hint named Punjabi and turned "Quest appointment" into "Request appointment" in a test. `STT_PROMPT` (server) and the Realtime transcription prompt (`static/test.html`) are now a neutral vocabulary list; `instructions()` says to use English until speech is clearly heard.

- 2026-12-13 ~2:35 PM PT (danaryoo, your file): `static/test.html` now shows the agent's current question large on screen (`#ask`, filled from the plan's `say`, and from the run's `say` at review; hidden while running and after hang-up). No tool, poll or gate logic changed.

- 2026-12-13 ~2:45 PM PT (danaryoo): merged your Drop 2 (0d45396) into `dana/any-task-support`. Conflicts in `app/server.py` and `static/test.html`: kept the language lock; kept the neutral hint when unlocked, the on-screen question and the rotating invitation. Added "Likely words: Quest Diagnostics, DMV." to the locked-language hints, and the "use English until speech is heard" line now applies only when unlocked.

- 2026-12-13 ~2:55 PM PT (danaryoo): (1) the vocabulary I added to the transcription hints was echoed back as the user's city ("Quest Diagnostics, DMV.") and broke a live run; removed, hints now name no words. (2) Server now runs without `DEMO=1`: real details are asked for. In `planner.py`, personal fields are never filled with test values after two asks, and spoken dates of birth and emails are accepted. (3) `/test` shows "You can also type your answer below"; typed text reaches the planner unchanged.

- 2026-12-13 ~3:10 PM PT (danaryoo, your file): `static/test.html` start view, call status and trace link now stay in the chosen language ("Auto" keeps the rotating invitation). Fixed the Punjabi cancelled string (U+0A22 typed for the danda). Text only.

- 2026-12-13 ~3:20 PM PT (danaryoo, your files too): (1) locked Punjabi returned 502: OpenAI rejects language="pa" for transcription; now omitted for pa only. (2) Korean run failed at booking: phone had Korean digit words and name/address were in Hangul, which Quest rejects. `planner.plan_turn(english=...)` (`_llm_english` in server.py) puts city, address and names into English letters; an email or unreadable phone is asked for again. Live: Korean details reached review, verified.

- 2026-12-13 ~3:22 PM PT (danaryoo): merged `harry/any-task` (c451572). Punjabi: kept no-language-code (not Hindi), `PA_STT_PROMPT` removed, your test updated. `quest.py`: your FormFiller plus the early stop if Continue fails. Fixed `formfill._cmp` for selects ("CA" vs "California"), which failed every live run at `state`. 123 tests pass; live sandboxed run verified (45 s).

### 2026-12-13 ~4:04 PM PT — judging alignment review
- Reviewed both event PDFs and the current implementation. Offline suite: 126 tests pass; 10 real-model tests skipped with live credentials disabled.
- The code paths exist for SmolVM, Notte and TraceRoot. `/live` provides the Notte viewer, live steps/policy and run metrics separately from `/test`; no API shape changed.
- Evidence gap for criterion 04: the saved SmolVM proof (`runs_seed/live_949981d6605f4472a763ec787eb1ae28.json`) has a verified Quest run and Notte session but no TraceRoot trace or replay URL. The eval runs with TraceRoot and Notte replay report `sandbox=host`. No saved artifact currently demonstrates all three in one replayable run.
- Criterion 02: `eval/report.md` is a three-case custom eval. Run 1 is 3/3 verified; Run 2 is 2/3, with the Punjabi case timing out at 248.2s. Average time is 107.8s vs 108.2s and browser actions are unchanged, so this report does not show an overall improvement. It predates later language/form fixes and should be refreshed or presented as a regression analysis.
- In the current shell, `ERRAND_SANDBOX` and `ERRAND_ALLOW_CONFIRM` are unset, so execution defaults to host mode and leaves final booking disabled. The Quest hostname is allowlisted, but the repo does not establish that it is a test tenant; the event requires a demo environment/test account. Do not enable final confirmation until the authorized environment and Harry's confirmation are clear.
- `README.md` and `HACKATHON_PLAN.md` still describe the earlier appointment/payment scope; the current app supports broader language/task flows and refuses financial actions.
- API changes: none. No implementation files changed during this review.
- Open items: produce one authorized SmolVM + Notte + TraceRoot run with a saved replay; confirm Quest is an approved demo/test tenant and whether Harry approves enabling final confirmation; refresh or clearly present the before/after eval results.
