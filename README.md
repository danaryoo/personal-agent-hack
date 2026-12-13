# Voice Errand Agent (Personal Agents Hackathon)
Voice-first errand agent for Spanish / Punjabi / English speakers.
Stack: Python FastAPI · OpenAI Realtime (voice) · Notte (browser) · smolvm (sandbox) · traceroot (traces).

    uv venv && uv pip install -r requirements.txt
    source ~/.config/notte/env.sh
    .venv/bin/uvicorn app.server:app --port 8787
