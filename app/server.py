"""HTTP API for the web UI.

POST /api/plan     {transcript, language}            -> {restatement, fields}          (stub until OpenAI key)
POST /api/run      {fields, preferences?, patient?}  -> {run_id}                       (gate 1: user pressed "Run this task")
GET  /api/run/{id}                                   -> {status, steps, review_details, chosen_slot, verification, policy, metrics}
GET  /api/run/{id}/events                            -> SSE stream of step records, then a final "done" event
POST /api/confirm  {run_id, yes}                     -> gate 2: spoken/tapped yes at review (Confirm disabled in dev)
"""
import asyncio, json, os, re, threading, uuid
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv

from errand import engine
from errand.engine import run_errand, confirm_errand, parse_preferences
from errand.policy import classify_task, ALLOWED_TASKS

load_dotenv()
app = FastAPI(title="Voice Errand Agent")
ROOT = os.path.dirname(os.path.dirname(__file__))
app.add_middleware(CORSMiddleware, allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
                   allow_methods=["*"], allow_headers=["*"])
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
    yes: bool | None = None


@app.get("/")
def index():
    return FileResponse(os.path.join(ROOT, "static", "index.html"))


@app.get("/api/health")
def health():
    return {"ok": True, "openai_key": bool(os.getenv("OPENAI_API_KEY")), "tasks": sorted(ALLOWED_TASKS)}


PLAN_MODEL = os.getenv("PLAN_MODEL", "gpt-4o-mini")
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["task_type", "restatement", "date_window", "time_of_day", "language", "task_english"],
    "properties": {
        "task_type": {"type": "string", "enum": ["quest", "dmv", "passport", "unsupported"]},
        "restatement": {"type": "string"},
        "date_window": {"type": ["string", "null"], "enum": ["next week", "tomorrow", None]},
        "time_of_day": {"type": ["string", "null"], "enum": ["morning", "afternoon", "evening", None]},
        "language": {"type": "string", "enum": ["en", "es", "pa"]},
        "task_english": {"type": "string"},
    },
}
PLAN_SYS = ("You turn a spoken request into a structured errand. Rules: "
            "1) language = the language the TRANSCRIPT is written/spoken in: 'es' for Spanish, 'pa' for Punjabi, 'en' for English. "
            "2) restatement = one or two short, warm, simple sentences written IN THAT SAME LANGUAGE (Spanish for es, Punjabi in Gurmukhi for pa, English for en) "
            "saying what you will book and that you will stop and ask before confirming; if unsupported, say kindly in that language what you can help with "
            "(blood test, DMV or passport appointments). "
            "3) task_type: quest = blood test / lab work; dmv = CA DMV appointment; passport = passport appointment; otherwise unsupported. "
            "4) date_window: 'next week', 'tomorrow', or null if not stated. 5) time_of_day: morning/afternoon/evening or null. "
            "6) task_english: short English task text. Today is {today}.")


def _plan_openai(transcript: str, language: str) -> dict | None:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    import datetime, httpx
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=30,
                   headers={"Authorization": "Bearer " + key},
                   json={"model": PLAN_MODEL, "temperature": 0,
                         "messages": [{"role": "system", "content": PLAN_SYS.format(today=datetime.date.today().isoformat())},
                                      {"role": "user", "content": f"language hint: {language}\ntranscript: {transcript}"}],
                         "response_format": {"type": "json_schema",
                                             "json_schema": {"name": "plan", "strict": True, "schema": PLAN_SCHEMA}}})
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


@app.post("/api/plan")
def api_plan(body: PlanIn):
    try:
        o = _plan_openai(body.transcript, body.language)
    except Exception as e:  # noqa: BLE001
        o = None
        err = str(e)[:200]
    if o:
        if re.search(r"[\u0a00-\u0a7f]", body.transcript):
            o["language"] = "pa"
        tt = o["task_type"] if o["task_type"] in ALLOWED_TASKS else None
        prefs = {"date_window": o["date_window"], "time_of_day": o["time_of_day"]}
        task = o["task_english"] or body.transcript
        if tt == "quest" and not classify_task(task):
            task = "bloodwork appointment: " + task
        return {"restatement": o["restatement"],
                "fields": {"task_type": tt, "task": task, "transcript": body.transcript, "language": o["language"],
                           "preferences": prefs, "allowed": tt is not None},
                "planner": PLAN_MODEL}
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
    if not body.fields.get("language") and body.fields.get("ui_language"):
        body.fields["language"] = body.fields["ui_language"]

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


SAY = {
    "en": {"running": "Working on it, step {n}: {what}.", "review_ready": "I reached the review screen: {test} at {loc}, {date} at {time}. Should I confirm? Say yes or no.",
           "failed": "Sorry, that did not work: {err}.", "blocked": "I can't do that one: {err}.", "cancelled": "Okay, I cancelled it.",
           "confirmed": "Done, it is confirmed.", "answered": "Here is what I found: {answer}"},
    "es": {"running": "Estoy trabajando, paso {n}: {what}.", "review_ready": "Llegué a la pantalla de revisión: {test} en {loc}, el {date} a las {time}. ¿Confirmo? Diga sí o no.",
           "failed": "Lo siento, no funcionó: {err}.", "blocked": "No puedo hacer eso: {err}.", "cancelled": "Está bien, lo cancelé.",
           "confirmed": "Listo, está confirmado.", "answered": "Esto es lo que encontré: {answer}"},
    "pa": {"running": "ਮੈਂ ਕੰਮ ਕਰ ਰਿਹਾ ਹਾਂ, ਕਦਮ {n}: {what}।",
           "review_ready": "ਮੈਂ ਜਾਂਚ ਵਾਲੇ ਪੰਨੇ ਤੱਕ ਪਹੁੰਚ ਗਿਆ ਹਾਂ: {test}, {loc}, {date}, {time}। ਕੀ ਮੈਂ ਪੱਕਾ ਕਰਾਂ? ਹਾਂ ਜਾਂ ਨਹੀਂ ਕਹੋ।",
           "failed": "ਮਾਫ਼ ਕਰਨਾ, ਇਹ ਨਹੀਂ ਹੋਇਆ: {err}।", "blocked": "ਮੈਂ ਇਹ ਨਹੀਂ ਕਰ ਸਕਦਾ: {err}।",
           "cancelled": "ਠੀਕ ਹੈ, ਮੈਂ ਰੱਦ ਕਰ ਦਿੱਤਾ।", "confirmed": "ਹੋ ਗਿਆ, ਪੱਕਾ ਹੈ।",
           "answered": "ਮੈਨੂੰ ਇਹ ਪਤਾ ਲੱਗਾ: {answer}"},
}


def _say(r: dict) -> str:
    lang = (r.get("fields") or {}).get("language", "en")
    t = SAY.get(lang, SAY["en"])
    st = r.get("status", "running")
    steps = r.get("steps") or []
    rd = r.get("review_details") or {}
    if st == "running":
        last = next((x for x in reversed(steps) if x.get("action") not in ("evaluate_js",)), None)
        return t["running"].format(n=len(steps), what=(last or {}).get("target", "starting")[:40])
    return t.get(st, t["failed"]).format(test=rd.get("test", ""), loc=rd.get("location", "").replace("Quest Diagnostics - ", "Quest "),
                                         date=rd.get("date", ""), time=rd.get("time", ""), err=r.get("error", ""),
                                         answer=rd.get("answer", ""))


@app.get("/api/run/{run_id}")
def api_get(run_id: str, steps: bool = True):
    r = RUNS.get(run_id)
    if r is None:
        raise HTTPException(404)
    out = {k: v for k, v in r.items() if steps or k != "steps"}   # in-memory only: no Notte/LLM calls
    out["say"] = _say(r)
    return out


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
    if body.yes is not True:
        return JSONResponse(status_code=409, content={"confirmed": False, "reason": "explicit yes: true required"})
    if r.get("status") != "review_ready" or not (r.get("verification") or {}).get("verified"):
        return JSONResponse(status_code=409, content={"confirmed": False,
                            "reason": f"run status is {r.get('status')!r} / verified={(r.get('verification') or {}).get('verified')}; needs verified review_ready"})
    return confirm_errand(r.get("metrics", {}).get("notte_session_id") or body.run_id)

from fastapi import File, Form, UploadFile
from fastapi.responses import Response

STT_MODEL = os.getenv("STT_MODEL", "gpt-4o-mini-transcribe")
TTS_MODEL = os.getenv("TTS_MODEL", "gpt-4o-mini-tts")


@app.get("/test")
def test_page():
    return FileResponse(os.path.join(ROOT, "static", "test.html"))


@app.post("/api/transcribe")
async def api_transcribe(audio: UploadFile = File(...), language: str = Form("auto")):
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return JSONResponse(status_code=503, content={"error": "OPENAI_API_KEY not set"})
    import httpx
    data = await audio.read()
    form = {"model": STT_MODEL}
    if language in ("es", "en"):
        form["language"] = language      # Punjabi: let the model auto-detect
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post("https://api.openai.com/v1/audio/transcriptions", headers={"Authorization": "Bearer " + key},
                         data=form, files={"file": (audio.filename or "clip.webm", data, audio.content_type or "audio/webm")})
    if r.status_code != 200:
        return JSONResponse(status_code=502, content={"error": "transcription failed", "status": r.status_code,
                                                      "detail": r.text[:200]})
    return {"text": r.json().get("text", ""), "model": STT_MODEL}


class TTSIn(BaseModel):
    text: str
    language: str = "en"


@app.post("/api/tts")
async def api_tts(body: TTSIn):
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return JSONResponse(status_code=503, content={"error": "OPENAI_API_KEY not set"})
    import httpx
    langname = {"es": "Spanish", "pa": "Punjabi", "en": "English"}.get(body.language, "English")
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post("https://api.openai.com/v1/audio/speech", headers={"Authorization": "Bearer " + key},
                         json={"model": TTS_MODEL, "voice": "alloy", "input": body.text[:1000], "response_format": "mp3",
                               "instructions": f"Speak clearly in {langname}, warm and slow."})
    if r.status_code != 200:
        return JSONResponse(status_code=502, content={"error": "tts failed", "status": r.status_code})
    return Response(content=r.content, media_type="audio/mpeg")


class RealtimeIn(BaseModel):
    language: str = "pa"


REALTIME_MODEL = os.getenv("REALTIME_MODEL", "gpt-realtime-2.1")


@app.post("/api/realtime/session")
async def api_realtime_session(body: RealtimeIn | None = None):
    """Mint a short-lived OpenAI Realtime client secret for the browser (the real key never leaves the server)."""
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return JSONResponse(status_code=503, content={"error": "OPENAI_API_KEY not set"})
    import httpx
    cfg = {"session": {"type": "realtime", "model": REALTIME_MODEL,
                       "audio": {"output": {"voice": os.getenv("REALTIME_VOICE", "marin")},
                                 "input": {"transcription": {"model": "gpt-4o-mini-transcribe"},
                                           "turn_detection": {"type": "server_vad", "create_response": True}}}}}
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post("https://api.openai.com/v1/realtime/client_secrets",
                         headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}, json=cfg)
    if r.status_code != 200:
        return JSONResponse(status_code=502, content={"error": "client_secrets failed", "status": r.status_code,
                                                      "detail": r.text[:300]})
    d = r.json()
    return {"value": d.get("value"), "expires_at": d.get("expires_at"), "model": REALTIME_MODEL}
