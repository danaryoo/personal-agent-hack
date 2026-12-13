# Run 1 vs Run 2: Quest bloodwork booking (stops at Review and confirm)

Generated 2026-12-13 12:53:08 PST - data: **live Notte runs**

- **Run 1**: engine errand/quest.py, no learned playbook (v0 first-pass flow, fixed sleeps)
- **Run 2**: learning/replay.py with playbooks/quest.json (quest-v1)

| Case | Run | Success | Verified | Steps | Notte actions | Time (s) | Retries | Failed steps | Slot | Trace |
|---|---|---|---|---|---|---|---|---|---|---|
| C1 | run1 | yes | yes | 34 | 28 | 219.0 | 1 | 1 | 2026-12-14 9:30 AM | [trace](https://app.traceroot.ai/traces/fc4a498309784498de4f2d2a950f5e14) |
| C1 | run2 | yes | yes | 31 | 25 | 37.5 | 0 | 0 | 2026-12-14 9:40 AM | [trace](https://app.traceroot.ai/traces/540add0f4bfaccd1d91954c8681633f9) |
| C2 | run1 | yes | yes | 33 | 27 | 56.9 | 0 | 0 | 2026-12-14 1:10 PM | [trace](https://app.traceroot.ai/traces/9700a2558f18289d953e77d4ee60ebad) |
| C2 | run2 | yes | yes | 31 | 25 | 38.9 | 0 | 0 | 2026-12-14 1:40 PM | [trace](https://app.traceroot.ai/traces/715516005f6212ca9a3e776226db2a1b) |
| C3 | run1 | yes | yes | 33 | 27 | 47.5 | 0 | 0 | 2026-12-14 9:10 AM | [trace](https://app.traceroot.ai/traces/6172bfd6abf6885b7272a86bd572c078) |
| C3 | run2 | no | no | 36 | 32 | 248.2 | 1 | 14 |   | [trace](https://app.traceroot.ai/traces/5943e0b25b87ea7091655c301d1e9504) |

| Aggregate | n | Success | Verified | Avg steps | Avg Notte actions | Avg time (s) | Retries | Failed steps | Est. session USD |
|---|---|---|---|---|---|---|---|---|---|
| Run 1 | 3 | 100% | 100% | 33.3 | 27.3 | 107.8 | 1 | 1 | 0.0009 |
| Run 2 | 3 | 67% | 67% | 32.7 | 27.3 | 108.2 | 1 | 14 | 0.00091 |

Change Run 1 -> Run 2: avg_steps 33.3 -> 32.7 (-1.8%), avg_notte_actions 27.3 -> 27.3 (+0.0%), avg_total_s 107.8 -> 108.2 (+0.4%)

## What the playbook learned

- skip 'evaluate_js:page check + Continue (reason)': in 4/4 runs the reason click auto-advanced to the location page; the check never found work to do
- skip 'find open slot <today>': today had no open slot in 1/1 runs
- waits: 15.5s fixed -> 8.0s learned (Notte execute already blocks until the action settles and the next step succeeded first try in all source runs -> 0.5s; 1.5s where content renders after the action (dates/slots, review screen); the verifier catches a short read.)
