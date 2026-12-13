# Run 1 vs Run 2: Quest bloodwork booking (stops at Review and confirm)

Generated 2026-12-13 11:35:18 PST - data: **STUB (fake data, UI wiring only)**

- **Run 1**: engine errand/quest.py, no learned playbook (v0 first-pass flow, fixed sleeps)
- **Run 2**: learning/replay.py with playbooks/quest.json (quest-v1)

| Case | Run | Success | Verified | Steps | Notte actions | Time (s) | Retries | Failed steps | Slot | Trace |
|---|---|---|---|---|---|---|---|---|---|---|
| C1 | run1 | yes | yes | 13 | 10 | 0.0 | 0 | 0 | 2026-12-14 9:30 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=7b6b713180acaa0aefad517ef877c102) |
| C1 | run2 | yes | yes | 13 | 10 | 0.0 | 0 | 0 | 2026-12-14 9:30 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=62b7cac3e646a66b8e4a1a66d0e0f4cb) |
| C2 | run1 | yes | yes | 13 | 10 | 0.0 | 0 | 0 | 2026-12-14 1:40 PM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=b24bd5b63dc01e64b20881f4ef534870) |
| C2 | run2 | yes | yes | 13 | 10 | 0.0 | 0 | 0 | 2026-12-14 1:40 PM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=fb40462500c175898bb5b9ef38c7d842) |
| C3 | run1 | yes | yes | 13 | 10 | 0.0 | 0 | 0 | 2026-12-14 9:30 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=c9d0f7a4db41044ebed283a8ad7da06a) |
| C3 | run2 | yes | yes | 13 | 10 | 0.0 | 0 | 0 | 2026-12-14 9:30 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=46031f1ded4e3315f1915a408ae6ca9d) |

| Aggregate | n | Success | Verified | Avg steps | Avg Notte actions | Avg time (s) | Retries | Failed steps | Est. session USD |
|---|---|---|---|---|---|---|---|---|---|
| Run 1 | 3 | 100% | 100% | 13 | 10 | 0.0 | 0 | 0 | 0.0 |
| Run 2 | 3 | 100% | 100% | 13 | 10 | 0.0 | 0 | 0 | 0.0 |

Change Run 1 -> Run 2: avg_steps 13 -> 13 (+0.0%), avg_notte_actions 10 -> 10 (+0.0%)

## What the playbook learned

- skip 'evaluate_js:page check + Continue (reason)': in 4/4 runs the reason click auto-advanced to the location page; the check never found work to do
- skip 'find open slot <today>': today had no open slot in 1/1 runs
- waits: 15.5s fixed -> 8.0s learned (Notte execute already blocks until the action settles and the next step succeeded first try in all source runs -> 0.5s; 1.5s where content renders after the action (dates/slots, review screen); the verifier catches a short read.)
