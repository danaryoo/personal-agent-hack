# errand/ - channel-agnostic errand engine

Python API (one `run_id` flows through every step, policy decision and trace):

~~~python
from errand import engine
from errand.engine import run_errand, confirm_errand
engine.on_step(lambda rec: ...)     # one record per Notte action / policy probe: {run_id, i, action, target, ok, ms, note, policy}
engine.on_policy(lambda d: ...)     # every policy decision: {run_id, policy_decision: allowed|blocked, rule, detail, amount?, cap?, t_ms}
r = run_errand(task="bloodwork next week morning", patient={}, language="es",
               playbook=None, preferences={"date_window": "next week", "time_of_day": "morning"},
               stub=None, run_id=None, sandbox=None)       # sandbox="smolvm" or ERRAND_SANDBOX=smolvm
# r = {run_id, status, flow, task_type, review_details, chosen_slot, preferences, verification, policy, steps, metrics}
# status: review_ready (ONLY if the verifier read the live page back and it matched) | failed | blocked | confirmed
# chosen_slot: {date (ISO), time, location}; verification: {verified, mismatches, page_values}
# policy: {limits: {task_allowlist, domains, max_actions, timeout_s, spend_cap_usd, llm_call_budget}, decisions, blocked}
# metrics: {run_id, total_ms, step_count, notte_action_count, retries, failed_steps, notte_session_id,
#           notte_viewer_url, notte_replay_url, review_screenshot, sandbox, est_cost}
confirm_errand(session_ref)   # gate 2; disabled unless ERRAND_ALLOW_CONFIRM=1 (needs Harry's explicit OK)
~~~

## Trust & limits (errand/policy.py, plain code, the model can't change them)
- Task allowlist: quest (scripted), dmv / passport (generic Notte-agent fallback, flow="generic"). Anything else -> status "blocked".
- Domain allowlist per task; action allowlist; MAX_ACTIONS=60; run timeout 240 s; LLM call budget 20; **spend cap $0**.
- Every Notte action is checked BEFORE it executes. Clicks on anything with a price above the cap are blocked (rule spend_cap);
  Confirm/Submit/Pay/Book clicks are blocked until the user's yes (rule confirm_gate).
- Every run starts with 2 clearly labelled POLICY CHECK self-test probes (never executed in the browser):
  goto https://www.questhealth.com/ -> blocked (domain_allowlist); click "Quest Mobile add-on ($79)" -> blocked (spend_cap, amount 79, cap 0).
- Pages are scanned for $ amounts (policy_scan steps) so priced items are recorded and never clicked.
- Env overrides: ERRAND_MAX_ACTIONS, ERRAND_RUN_TIMEOUT_S, ERRAND_SPEND_CAP_USD, ERRAND_LLM_CALL_BUDGET.

## HTTP API (app/server.py, port 8787; CORS allows any localhost / 127.0.0.1 origin; /api/voice/* is owned by pah-voice)
| Method | Path | Body | Returns |
|---|---|---|---|
| POST | /api/plan | {transcript, language} | {restatement (in the user's language), fields:{task_type, task, transcript, language, preferences, allowed}, planner} - OpenAI gpt-4o-mini structured output; keyword fallback |
| POST | /api/run | {fields, preferences?, patient?, stub?} | {run_id}  - gate 1 ("Run this task") |
| GET | /api/run/{id}?steps=false | | in-memory only (~2 ms, no Notte/LLM calls): status, review_details, chosen_slot, verification, policy, metrics, **say** (one-line progress in the run's language) |
| GET | /api/run/{id}/events | | SSE: event "step" per step record, then "done" |
| POST | /api/confirm | {run_id, yes} | gate 2; 409 unless yes is exactly true AND status == review_ready AND verified; Confirm click disabled in dev |

## Env
- ERRAND_STUB=1 -> instant realistic fake data.  ERRAND_SANDBOX=smolvm -> run inside smolvm VM "errand-vm".
- Real runs: source ~/.config/notte/env.sh. Always fake patient data.
