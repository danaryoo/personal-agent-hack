# errand/ - channel-agnostic errand engine

~~~python
from errand import run_errand, confirm_errand, engine
engine.on_step(lambda rec: print(rec))      # hook: one record per Notte action (for traceroot)
r = run_errand(task="bloodwork appointment near 93630",
               patient={"first_name": "Test", "last_name": "Patient"},
               language="es", playbook=None,          # playbook=None -> cold run
               preferences={"date_window": "next week", "time_of_day": "morning"})  # optional; else parsed from task
# r = {status, review_details, chosen_slot, preferences, steps, metrics}
# chosen_slot: {date (ISO), time, location} = earliest open slot matching preferences
# date_window: "next week" | "tomorrow" | "YYYY-MM-DD/YYYY-MM-DD" | None (= next 14 days); time_of_day: morning|afternoon|evening|None
# status: "review_ready" | "failed" | "confirmed"
# review_details: test, location, address, date, time, patient_name, insurance
# steps: [{i, action, target, ok, ms, note}]
# metrics: {total_ms, step_count, retries, notte_session_id}
confirm_errand(r["metrics"]["notte_session_id"])     # ONLY after spoken "yes"; disabled unless ERRAND_ALLOW_CONFIRM=1
~~~

- ERRAND_STUB=1 (or stub=True) returns realistic fake data instantly (cold run has 2 extra detour steps vs a playbook run).
- Real runs need: source ~/.config/notte/env.sh. Always fake patient data. Never confirm on a real site without Harry's OK.
