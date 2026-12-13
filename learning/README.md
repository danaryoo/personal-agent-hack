# learning/ - traces, playbook learning loop, Run 1 vs Run 2 eval

Setup (Python 3.13; traceroot does not install on 3.14):

    uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements.txt -r learning/requirements.txt
    source ~/.config/notte/env.sh            # Notte key (never print it); TRACEROOT_API_KEY + OPENAI_API_KEY live in .env

| File | What it does |
|---|---|
| tracing.py | One traceroot trace per run (session_id = run_id): plan, gate.run_this_task, notte.* per action, policy.* decisions (blocked ones are red, with amount/cap), verify, gate.review, cost. install_server(app, globals()) wires the FastAPI app and adds GET /api/eval and GET /api/playbook. |
| playbook.py | Distills playbooks/quest.json from step records: path, reliable selectors, skips with evidence, learned waits, pitfalls, per-step success/latency. python -m learning.playbook 'runs_seed/*.json' 'eval/runs/run*.json' -o playbooks/quest.json |
| replay.py | Executes a learned playbook (same Notte browser, Policy, StepLog, verifier as errand/quest.py). replay.run_errand is a drop-in for engine.run_errand. |
| eval.py | Fixed cases C1-C3 (EN + Punjabi). python -m learning.eval --live / --stub / --report -> eval/results.json, eval/report.md |
| smoke_server.py | Starts the API, posts one stub run, prints its trace link. |

Run 1 = engine flow without a learned playbook (fixed sleeps, checks every step). Run 2 = replay of the distilled playbook.
Both stop at Quest's "Review and confirm" screen; Confirm is never clicked.
