# Run 1 vs Run 2: Quest bloodwork booking (stops at Review and confirm)

Generated 2026-12-13 11:53:59 PST - data: **live Notte runs**

- **Run 1**: engine errand/quest.py, no learned playbook (v0 first-pass flow, fixed sleeps)
- **Run 2**: learning/replay.py with playbooks/quest.json (quest-v1)

| Case | Run | Success | Verified | Steps | Notte actions | Time (s) | Retries | Failed steps | Slot | Trace |
|---|---|---|---|---|---|---|---|---|---|---|
| C1 | cold | no | no | 44 | 40 | 184.5 | 4 | 13 |   | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=e8c100726bad2d2cb4afa6007ed487e7) |
| C1 | run1 | yes | yes | 32 | 26 | 45.4 | 0 | 0 | 2026-12-14 9:30 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=1a0513ed8c7f3ca5760b4843df497d3a) |
| C1 | run2 | yes | yes | 31 | 25 | 38.2 | 0 | 0 | 2026-12-14 9:10 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=e26857d173268c60b9902413160cb309) |
| C2 | run1 | yes | yes | 32 | 26 | 46.7 | 0 | 0 | 2026-12-14 12:50 PM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=bde8a5883988675d28aa0bc1f8a5db23) |
| C2 | run2 | yes | yes | 31 | 25 | 37.2 | 0 | 0 | 2026-12-14 1:10 PM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=a0342170d9ce9556e88ebf29800352f4) |
| C3 | run1 | yes | yes | 32 | 26 | 45.7 | 0 | 0 | 2026-12-14 9:40 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=4327d247f0554d773d6e48df3f6812eb) |
| C3 | run2 | yes | yes | 31 | 25 | 39.9 | 0 | 0 | 2026-12-14 9:40 AM | [trace](https://app.traceroot.ai/projects/23fac216-10f3-4e5b-8ee5-0adf315bb377/traces?traceId=2ea2d89a0ba309d12e86b879e94dccb8) |

| Aggregate | n | Success | Verified | Avg steps | Avg Notte actions | Avg time (s) | Retries | Failed steps | Est. session USD |
|---|---|---|---|---|---|---|---|---|---|
| Run 1 | 3 | 100% | 100% | 32 | 26 | 45.9 | 0 | 0 | 0.00039 |
| Run 2 | 3 | 100% | 100% | 31 | 25 | 38.4 | 0 | 0 | 0.00032 |

Change Run 1 -> Run 2: avg_steps 32 -> 31 (-3.1%), avg_notte_actions 26 -> 25 (-3.8%), avg_total_s 45.9 -> 38.4 (-16.3%)

## What the playbook learned

- skip 'evaluate_js:page check + Continue (reason)': in 4/4 runs the reason click auto-advanced to the location page; the check never found work to do
- skip 'find open slot <today>': today had no open slot in 1/1 runs
- waits: 15.5s fixed -> 8.0s learned (Notte execute already blocks until the action settles and the next step succeeded first try in all source runs -> 0.5s; 1.5s where content renders after the action (dates/slots, review screen); the verifier catches a short read.)
