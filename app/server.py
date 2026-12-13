"""HTTP API for the web UI.

POST /api/plan     {transcript, language}            -> {restatement, fields}          (stub until OpenAI key)
POST /api/run      {fields, preferences?, patient?}  -> {run_id}                       (gate 1: user pressed "Run this task")
GET  /api/run/{id}                                   -> {status, steps, review_details, chosen_slot, verification, policy, metrics}
GET  /api/run/{id}/events                            -> SSE stream of step records, then a final "done" event
POST /api/confirm  {run_id, yes}                     -> gate 2: spoken/tapped yes at review (Confirm disabled in dev)
"""
import asyncio, json, os, threading, uuid
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv

from errand import engine
from errand.engine import run_errand, confirm_errand, parse_preferences
from errand.policy import classify_task, ALLOWED_TASKS

load_dotenv()
app = FastAPI(title="Voice Errand Agent")
ROOT = os.path.dirname(os.path.dirname(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(ROOT, "static")), name="static")
RUNS: dict[str, dict] = {}


def _hook(rec: dict):
    r = RUNS.get(rec.get("run_id"))
    if r is not None:
        r["steps"].append(rec)


engine.on_step(_hook)

from learning import tracing  # noqa: E402  traceroot: one trace per run (init on startup, wraps run/confirm)
tracing.install_server(app, globals())

RESTATE = {
    "en": "You want me to book a {label} {when}{tod}. I will stop before confirming and ask you first.",
    "es": "Quiere que le haga una cita: {label} {when}{tod}. Me detendr\u00e9 antes de confirmar y le preguntar\u00e9.",
    "pa": "\u0a24\u0a41\u0a38\u0a40\u0a02 \u0a1a\u0a3e\u0a39\u0a41\u0a70\u0a26\u0a47 \u0a39\u0a4b \u0a15\u0a3f \u0a2e\u0a48\u0a02 {label} \u0a26\u0a40 \u0a05\u0a2a\u0a3e\u0a07\u0a70\u0a1f\u0a2e\u0a48\u0a02\u0a1f \u0a2c\u0a41\u0a71\u0a15 \u0a15\u0a30\u0a3e\u0a02 {when}{tod}\u0964 \u0a2a\u0a71\u0a15\u0a3e \u0a15\u0a30\u0a28 \u0a24\u0a4b\u0a02 \u0a2a\u0a39\u0a3f\u0a32\u0a3e\u0a02 \u0a2e\u0a48\u0a02 \u0a24\u0a41\u0a39\u0a3e\u0a28\u0a42\u0a70 \u0a2a\u0a41\u0a71\u0a1b\u0a3e\u0a02\u0a17\u0a3e\u0964",
}


class PlanIn(BaseModel):
    transcript: str
    language: str = "en"


class RunIn(BaseModel):
    fields: dict
    preferences: dict | None = None
    patient: dict | None = None
    stub: bool | None = None


class ConfirmIn(BaseModel):
    run_id: str
    yes: bool


@app.get("/")
def index():
    return FileResponse(os.path.join(ROOT, "static", "index.html"))


@app.get("/api/health")
def health():
    return {"ok": True, "openai_key": bool(os.getenv("OPENAI_API_KEY")), "tasks": sorted(ALLOWED_TASKS)}


@app.post("/api/plan")
def api_plan(body: PlanIn):
    # TODO: OpenAI structured extraction when OPENAI_API_KEY is set; keyword stub for now.
    tt = classify_task(body.transcript)
    prefs = parse_preferences(body.transcript)
    label = ALLOWED_TASKS.get(tt, {}).get("label", "errand")
    when = {"next week": "next week", "tomorrow": "tomorrow"}.get(prefs["date_window"] or "", "soon")
    tod = f" ({prefs['time_of_day']})" if prefs["time_of_day"] else ""
    lang = body.language if body.language in RESTATE else "en"
    return {"restatement": RESTATE[lang].format(label=label, when=when, tod=tod),
            "fields": {"task_type": tt, "task": body.transcript, "language": body.language, "preferences": prefs,
                       "allowed": tt in ALLOWED_TASKS},
            "planner": "keyword-stub"}


@app.post("/api/run")
def api_run(body: RunIn):
    run_id = uuid.uuid4().hex
    RUNS[run_id] = {"run_id": run_id, "status": "running", "steps": [], "fields": body.fields}
    task = body.fields.get("task") or body.fields.get("task_type", "")
    lang = body.fields.get("language", "en")

    def work():
        try:
            r = run_errand(task, body.patient or {}, lang, None, preferences=body.preferences or body.fields.get("preferences"),
                           stub=body.stub, run_id=run_id)
            steps = RUNS[run_id]["steps"]
            RUNS[run_id].update(r)
            if not steps:
                RUNS[run_id]["steps"] = r.get("steps", [])
        except Exception as e:  # noqa: BLE001
            RUNS[run_id].update({"status": "failed", "error": str(e)[:300]})
        RUNS[run_id]["done"] = True

    threading.Thread(target=work, daemon=True).start()
    return {"run_id": run_id}


@app.get("/api/run/{run_id}")
def api_get(run_id: str):
    if run_id not in RUNS:
        raise HTTPException(404)
    return RUNS[run_id]


@app.get("/api/run/{run_id}/events")
async def api_events(run_id: str):
    if run_id not in RUNS:
        raise HTTPException(404)

    async def gen():
        sent = 0
        while True:
            r = RUNS[run_id]
            steps = r["steps"]
            while sent < len(steps):
                yield f"event: step\ndata: {json.dumps(steps[sent])}\n\n"
                sent += 1
            if r.get("done"):
                yield f"event: done\ndata: {json.dumps({k: v for k, v in r.items() if k != 'steps'})}\n\n"
                return
            await asyncio.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/api/confirm")
def api_confirm(body: ConfirmIn):
    r = RUNS.get(body.run_id)
    if not r:
        raise HTTPException(404)
    if not body.yes:
        r["status"] = "cancelled"
        return {"confirmed": False, "status": "cancelled"}
    if r.get("status") != "review_ready":
        return {"confirmed": False, "note": "run is not verified review_ready"}
    return confirm_errand(r.get("metrics", {}).get("notte_session_id") or body.run_id)
