# Backend contract (Person B)

This backend accepts the intent that Person A extracted from the Punjabi audio. It returns a reviewable task preview, waits for the user's explicit **Run this task** click, and then executes the browser worker inside a Smol microVM.

## API

`POST /api/runs` creates a preview. Person A sends the transcript and Punjabi summary alongside the structured chore fields:

```json
{
  "task_type": "pay_bill",
  "language": "pa",
  "transcript": "<Punjabi transcript from the microphone>",
  "summary_pa": "<Punjabi restatement shown to the user>",
  "target": "Demo Utilities",
  "site_url": "https://demo.example.test/billing",
  "constraints": ["Use the demo account", "Do not pay more than $25"],
  "max_payment_usd": "25.00",
  "expected_amount_usd": "18.75"
}
```

The API returns a `run_id`, the normalized intent, and the effective policy limits. Only call `POST /api/runs/{run_id}/execute` with `{"confirmed": true}` after the user confirms the summary. Poll `GET /api/runs/{run_id}` for progress, completion evidence, and the TraceRoot ID. `GET /healthz` reports configuration presence without exposing credentials.

Supported chore values: `pay_bill`, `cancel_membership`, `dispute_charge`, `book_appointment`. Payment requires a user cap and is additionally bounded by `HARD_PAYMENT_CAP_USD`. The requested URL must use HTTPS and its hostname must exactly match `BROWSER_ALLOWED_HOSTS`.

## Local setup

From the repository root, install Python 3.12+, then run:

```bash
uv sync
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

The app reads keys from the ignored `.env.smoke-test` file. Set `BROWSER_ALLOWED_HOSTS` to the exact host used by the test chore, such as `demo.example.test`. `SMOL_TARGET=local` uses the Apple Silicon local microVM engine. `SMOL_TARGET=cloud` also requires `SMOL_CLOUD_TOKEN`.

The browser worker uses Notte's hosted MCP server directly through the MCP Python client. The OpenAI model receives only the browser observe/scrape/action tools; the backend starts and stops the browser session. Tool calls run sequentially through the policy gate, and every browser navigation is restricted to the approved task host.

## Person A integration

1. Send the structured intent to `POST /api/runs` after speech-to-text and Punjabi intent confirmation are ready.
2. Render the returned `intent.summary_pa` plus `policy.effective_payment_cap_usd` in the review card.
3. On the user's button click, call `/api/runs/{run_id}/execute` with `confirmed: true`.
4. Poll `GET /api/runs/{run_id}` until `completed`, `blocked`, or `failed`.
5. Show `result.summary_pa`, `result.evidence`, and `trace_id`; keep the Notte live browser viewer visible during the run.
