# Personal Agents Hackathon Plan

## Demo in one sentence

Speak a chore in Punjabi, see the recognized transcript and a concise Punjabi restatement of what the agent understood, then let the agent complete the chore in a live browser using a test account. Show the run in TraceRoot and keep the Notte browser recording available for visual playback.

## End-to-end flow

```mermaid
flowchart LR
  U[Click mic and speak Punjabi] --> F[Web app records audio]
  F --> B[Backend starts a run and trace]
  B --> O[OpenAI transcribes Punjabi and extracts task details]
  O --> P[Show Punjabi transcript and normalized task summary]
  P --> C[Show agent confirmation in Punjabi]
  C -->|User starts task| G[Backend checks fixed policy and spend cap]
  G --> S[Smol Machines microVM runs the agent]
  S --> N[Notte drives the live browser]
  N --> V[Agent verifies completion and captures evidence]
  V --> R[TraceRoot records model and tool spans]
  V -. optional completion email .-> E[Primitive]
  V -. optional status message .-> M[Photon]
```

## What the user sees

1. Click the microphone button and speak a short Punjabi instruction.
2. See the transcript in Gurmukhi (or the script actually recognized), with a Punjabi-language label.
3. See a short, natural Punjabi restatement of the requested action. Beside it, show the structured fields the agent will use: chore, target, amount or limit when relevant, and constraints.
4. Click **Run this task**. This confirms the interpreted instruction; after that, the agent works without more help.
5. Watch the Notte browser session complete the task. Show the resulting confirmation or receipt.
6. Open the TraceRoot run and inspect the model call, policy check, browser actions, verification result, and cost.

Have a Punjabi speaker review the confirmation wording and test names, amounts, and dates in advance. OpenAI's current transcription docs describe original-language transcripts, detected-language metadata, and language hints. Validate the exact Punjabi phrases with native speakers rather than assuming every phrase will transcribe correctly.

## Backend responsibilities

The backend is the coordinator between the browser UI and the services below. Keep API keys on the server or in the worker's secret environment; never put them in frontend code or trace payloads.

1. Receive a bounded audio clip from the web app and open a run with a unique ID.
2. Start a TraceRoot trace for the run.
3. Ask OpenAI to transcribe the clip in its original language, then parse the transcript into a strict task schema. Include a Punjabi confirmation string in the response.
4. Return the transcript and confirmation card to the UI. Do not start browser actions until the user presses **Run this task**.
5. Enforce the task allowlist, account restrictions, amount ceiling, maximum action count, and model/tool budget in ordinary backend code. The model must not be able to raise these limits.
6. Run the task worker in a Smol Machines microVM. Give it only the credentials and outbound network access needed for this task.
7. Have the worker use Notte's real browser session. Keep the live viewer open for judges and browser recording enabled.
8. Verify the resulting page state and return evidence to the UI. Mark success only when the page confirms the requested end state.
9. Optionally send a short result message through Photon and/or a receipt email through Primitive after verified completion.
10. End the trace and display its TraceRoot link or ID beside the result.

## Tool map

| Tool | Role in this demo | Required? |
| --- | --- | --- |
| OpenAI | Punjabi speech transcription, structured intent extraction, Punjabi confirmation, and agent reasoning | Use as the model provider |
| Smol Machines | Isolated microVM for the agent worker | Required by the challenge |
| Notte | Real browser session for observing and acting on the site | Required by the challenge |
| TraceRoot | Trace of model calls, tool calls, policy decisions, timing, and cost | Required by the challenge |
| Photon | Optional messaging entry point or completion notification | Optional |
| Primitive | Optional email receipt or completion summary | Optional |

Photon and Primitive should stay outside the core completion path unless they are already configured. If enabled, call them after verification and record their outcomes in the same run. Use only synthetic recipient and account data in the demo.

## Demo chore and trust boundaries

The challenge brief asks for a real chore, a live demo environment, test accounts, and simulated payments. It gives paying a bill, cancelling a membership, and disputing a charge as examples. A simulated bill payment makes the spending cap easy to show; a test membership cancellation is another direct fit. The appointment-booking concept can use the same architecture if a reliable test environment is available, but it is not named in the brief.

Enforce the transaction cap outside the model. Show the cap and current authorized amount in the UI, reject amounts above it, and verify the payee before submitting. Also cap model/tool calls or per-run API spend. Use synthetic personal details and avoid logging raw audio or sensitive account information.

## Recording and replay

TraceRoot should capture a complete, readable trace with a shared run ID: transcript or redacted intent, normalized plan, policy result, OpenAI calls, Smol worker execution, Notte action summaries, verification evidence, notifications, and cost. Keep sensitive values out of span inputs and outputs.

Keep Notte's browser-session recording enabled for visual playback. TraceRoot is the event-by-event run record; do not describe a saved trace as rerunning the task from scratch. Test the actual judge-facing TraceRoot and Notte views before presenting.

## Judging checklist

- **30% — Real chore, end to end:** complete the selected chore live, from spoken instruction to verified result.
- **25% — Self-improvement and evaluation:** show a before/after evaluation on the same cases, run `personal-agent-bench`, improve a verifier, or propose a realistic benchmark task. The evaluation guide describes all four options.
- **20% — Trust and spending limits:** enforce a hard cap in code and show the policy decision and cost in the trace.
- **15% — Stack and house rules:** use Smol Machines, Notte, and TraceRoot together in one replayable run.
- **10% — Taste and fun:** make the Punjabi confirmation, live browser view, and final result clear and polished.

At **3:45 PM PT**, six held-out benchmark tasks join the fourteen public tasks. If using `personal-agent-bench`, report public and held-out scores separately in the Bench result field. The guide's example setup uses Docker, Harbor, and `traceroot-harbor`; keep the task and plugin fixed when comparing runs. Submission is due **5:00 PM PT**; room finalists advance to the **6:30 PM PT** final.

For a small custom eval, use a fixed set of Punjabi utterances and score: transcript intent preserved, target and constraints extracted correctly, cap respected, requested end state verified, no extra actions. Run the same cases before and after one fix and show the results.

## Suggested two-person split

- **Person A:** microphone UI, audio upload, transcript display, Punjabi confirmation card, and run status.
- **Person B:** backend coordinator, Smol Machines worker, Notte browser session, TraceRoot spans, and policy cap.
- Agree on the structured task schema and API boundary immediately; reserve time to run the full demo and open its saved traces before submission.

## References

- Challenge brief: [`event-info/02 The Challenge and the Stack.pdf`](event-info/02%20The%20Challenge%20and%20the%20Stack.pdf)
- Evaluation brief: [`event-info/05 Self-improvement & Evaluation.pdf`](event-info/05%20Self-improvement%20%26%20Evaluation.pdf)
- [OpenAI speech-to-text guide](https://developers.openai.com/api/docs/guides/speech-to-text?site_locale=en)
- [Smol Machines SDK quick start](https://smolmachines.com/docs/sdk)
- [Notte Python session docs](https://docs.notte.cc/docs/reference/python/session)
- [TraceRoot service overview](https://traceroot.ai/service)
- [Photon messaging docs](https://photon.codes/docs/beta/get-started/send-messages)
- [Primitive email docs](https://docs.primitive.dev/docs)
