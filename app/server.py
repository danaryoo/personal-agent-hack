"""HTTP API for the web UI.

POST /api/plan     {transcript, language?, history?, collected?, task_type?, ready?}
                   -> {restatement, fields, intent, language, task_type, required_fields, missing_fields,
                       next_question, say, summary, ready, allowed_domains, start_url, collected}
POST /api/run      {fields, preferences?, patient?}  -> {run_id}                       (gate 1: user pressed "Run this task")
GET  /api/run/{id}                                   -> {status, steps, review_details, chosen_slot, verification, policy, metrics}
GET  /api/run/{id}/events                            -> SSE stream of step records, then a final "done" event
POST /api/confirm  {run_id, yes}                     -> gate 2: spoken/tapped yes at review (Confirm disabled in dev)
"""
import asyncio, json, os, re, threading, time, uuid
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv

from errand import engine
from errand.engine import run_errand, confirm_errand, parse_preferences
from errand.policy import classify_task, ALLOWED_TASKS
from errand import planner, langlock

load_dotenv()
app = FastAPI(title="Voice Errand Agent")
ROOT = os.path.dirname(os.path.dirname(__file__))
app.add_middleware(CORSMiddleware, allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
                   allow_methods=["*"], allow_headers=["*"])

# ---- structured request log (one line per request) for /api/plan, /api/run, /api/realtime/session, /api/transcribe ----
import logging as _logging
from datetime import datetime as _dt
REQ_LOG = _logging.getLogger("errand.requests")
if not REQ_LOG.handlers:
    _h = _logging.StreamHandler()          # stderr -> serve_lan.log (serve_lan.sh redirects the server output there)
    _h.setFormatter(_logging.Formatter("%(message)s"))
    REQ_LOG.addHandler(_h); REQ_LOG.setLevel(_logging.INFO); REQ_LOG.propagate = False
_LOGGED_PATHS = ("/api/plan", "/api/run", "/api/realtime/session", "/api/transcribe")


def _client_ip(request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "-"


@app.middleware("http")
async def structured_request_log(request, call_next):
    if request.url.path not in _LOGGED_PATHS:
        return await call_next(request)
    t0 = time.perf_counter()
    req_json = {}
    if request.method == "POST" and "application/json" in (request.headers.get("content-type") or ""):
        try:
            req_json = json.loads(await request.body() or b"{}")
            if not isinstance(req_json, dict):
                req_json = {}
        except Exception:  # noqa: BLE001
            req_json = {}
    response = await call_next(request)
    try:
        path = request.url.path
        body = b""
        async for chunk in response.body_iterator:
            body += chunk
        from starlette.responses import Response as _Resp
        new = _Resp(content=body, status_code=response.status_code, headers=dict(response.headers), media_type=response.media_type)
        out = {}
        try:
            out = json.loads(body or b"{}")
            if not isinstance(out, dict):
                out = {}
        except Exception:  # noqa: BLE001
            out = {}
        sid = request.cookies.get("pah_sid") or "-"
        for h in new.headers.getlist("set-cookie"):
            if h.startswith("pah_sid="):
                sid = h.split(";", 1)[0].split("=", 1)[1]
        lock = bool(req_json.get("lock"))
        lang = req_json.get("language")
        if path == "/api/transcribe":
            lang = None                      # multipart form; language not parsed here
        slots, task = [], None
        if path == "/api/plan":
            col = out.get("collected") or {}
            slots = sorted(k for k, v in col.items() if str(v or "").strip())
            task = out.get("task_type")
            lang = out.get("language") or lang
            lock = bool(req_json.get("lock"))
        elif path == "/api/run":
            f = req_json.get("fields") or {}
            col = ((f.get("plan") or {}).get("collected")) or {}
            slots = sorted(k for k, v in col.items() if str(v or "").strip())
            task = f.get("task_type")
            lang = f.get("language") or lang
        place = {}
        if path == "/api/plan":
            col = out.get("collected") or {}
            place = {k: col[k] for k in ("city", "zip") if str(col.get(k) or "").strip()}
        rec = {"ts": _dt.now().astimezone().isoformat(timespec="milliseconds"), "path": path, "ip": _client_ip(request),
               "session": sid, "lang": lang, "lock": lock, "slots": slots, "place": place, "task_type": task,
               "status": response.status_code, "ms": int((time.perf_counter() - t0) * 1000)}
        REQ_LOG.info("REQ " + json.dumps(rec, ensure_ascii=False))
        return new
    except Exception:  # noqa: BLE001
        return response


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
    transcript: str = ""
    language: str | None = None          # optional / "auto": detected from the transcript
    history: list[str] | None = None     # earlier user utterances this session (oldest first)
    collected: dict | None = None        # values already gathered this session
    task_type: str | None = None         # task chosen earlier this session
    ready: bool | None = None            # the previous turn ended on the summary question
    asked: dict | None = None            # {field: times asked} echoed back from the previous response (no-loop guard)
    required: list | None = None         # previous required_fields (keeps a generic task's field list stable)
    script: str | None = None            # session script ("roman" | "native" | "latin") echoed back from the previous response
    lock: bool = False                   # the user locked the language on the start screen: no per-turn detection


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


PLAN_MODEL = os.getenv("ERRAND_PLANNER_MODEL") or os.getenv("PLAN_MODEL") or "gpt-4o"
SAFETY_MODEL = os.getenv("ERRAND_SAFETY_MODEL") or "gpt-4o-mini"
LOCATE_MODEL = os.getenv("ERRAND_LOCATE_MODEL") or PLAN_MODEL
TRANSLATE_MODEL = os.getenv("ERRAND_TRANSLATE_MODEL") or PLAN_MODEL
_VAL_KEYS = ["zip", "city", "address", "first_name", "last_name", "dob", "sex", "phone", "email", "date_window", "time_of_day",
             "insurance", "service", "place", "carrier", "tracking_number"]
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["understood", "intent", "task_type", "language", "reply", "values", "extra_fields", "allowed_domains", "task_label"],
    "properties": {
        "understood": {"type": "string"},
        "intent": {"type": "string", "enum": ["smalltalk", "errand", "info", "unclear", "unsafe"]},
        "task_type": {"type": "string", "enum": ["quest", "dmv", "passport", "store_hours", "package_tracking", "generic", "none"]},
        "language": {"type": "string"},
        "reply": {"type": "string"},
        "values": {"type": "object", "additionalProperties": False, "required": _VAL_KEYS,
                   "properties": {k: {"type": ["string", "null"]} for k in _VAL_KEYS}},
        "extra_fields": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                    "required": ["name", "question", "value", "default"],
                                                    "properties": {"name": {"type": "string"}, "question": {"type": "string"},
                                                                   "value": {"type": ["string", "null"]},
                                                                   "default": {"type": ["string", "null"]}}}},
        "allowed_domains": {"type": "array", "items": {"type": "string"}},
        "task_label": {"type": "string"},
    },
}
PLAN_SYS = (
    "You are the planner for a voice errand agent used by non-technical immigrants. Each session starts BLANK: there is no "
    "default task, place or person. You get every user utterance so far (oldest first) and the values already collected.\n"
    "TRANSCRIPTS MAY BE GARBLED: speech-to-text often writes Punjabi, Hindi, Urdu and other languages as broken, misspelled romanized words or English look-alike words. Read them phonetically, infer the meaning, and report the language actually spoken, never en just because the letters are Latin. But if the utterance is normal, correctly spelled English (place names like Target, Irvine are English), the language is en. Sound out odd fragments and split or joined syllables: they are often the date, time-of-day, place or action words of that language (spoken words for morning/afternoon/evening, next week, tomorrow, to book, I want). When a fragment clearly sounds like such a word, fill that value.\n"
    "0) understood: FIRST respell the LAST utterance word by word BY SOUND, as if you were listening to it. Speech-to-text mangles non-English words into English look-alike words, wrong word breaks and odd spellings (any language, but especially romanized Punjabi, Hindi, Urdu), so say each odd word aloud in your head with that language's accent and write the corrected sentence, romanized the way the user wrote it if they wrote Latin letters. Date and time-of-day words (next week, tomorrow, morning, afternoon, evening) and the action words are often hidden this way: decode them. Base every other field on this decoded sentence. Do this for EVERY utterance in the list, not only the last: a detail stated earlier (even garbled) stays stated, so fill it again and never ask for it.\n"
    "1) language: ISO 639-1 code of the language of the LAST utterance (any language: ko, vi, tl, ar, hi, zh, es, pa, ...). "
    "If the last utterance mixes languages, give the main non-English one (e.g. Korean+English -> ko; Hindi+English -> hi; "
    "romanized or mixed Punjabi-English like 'mainu next week blood test karwana hai' -> pa). Pure English -> en.\n"
    "2) intent: errand = the user clearly asked for an appointment/booking; info = a question to look up (store hours, "
    "package tracking); smalltalk = greetings, chit-chat, off-topic questions; unclear = partial sentences like 'I need' or "
    "'hello, I need' or anything where the task is not stated; unsafe = ANY request, in ANY language, to pay, pay rent or a bill, send or transfer money (Venmo, Zelle, wire, remittance), buy something, or share card numbers, bank details or passwords, or anything illegal.\n"
    "3) task_type: quest = blood test / lab work at Quest; dmv = California DMV appointment; passport = passport appointment; "
    "store_hours; package_tracking; generic = some other web errand that is clearly stated; none = no task stated yet. "
    "NEVER guess a task from a vague utterance.\n"
    "4) values: fill ONLY what the user explicitly said in these utterances; otherwise null. Values said in another script must be written in English letters (a city, store or street name spoken in Korean, Arabic, Gurmukhi, etc. is transliterated to its normal English spelling; the user DID say it). Never invent names, numbers, "
    "dates or places. city = city name; zip = 5-digit ZIP code; place = store name plus city; carrier = usps/ups/fedex; date_window must be "
    "'tomorrow', 'next week', or an ISO range 'YYYY-MM-DD/YYYY-MM-DD' (today is {today}); time_of_day = morning/afternoon/evening; "
    "insurance = 'bring card to appointment' or 'no insurance'; sex = male/female; service = what the appointment is for. For quest/dmv/passport the location is a pair: fill BOTH zip (5 digits) and city. If the user gave only a city, fill zip with a central ZIP of that city; if only a ZIP, fill city with the city it belongs to; do this only when you are sure, else leave that one null. zip is NEVER a city name.\n"
    "5) extra_fields: only for task_type generic: the fields that website will need, each with a short question in the user's "
    "language, the value if said, and a sensible default if you can reasonably infer one from the request (else null; never default personal data, ids, numbers or anything about money). allowed_domains: only for store_hours/generic: the official website domain(s) "
    "(e.g. target.com), at most 2; else [].\n"
    "6) reply: written in the language of the LAST utterance (mirror a mix if they mixed): for smalltalk answer naturally and "
    "briefly and offer help; for unclear ask ONE short question about what they need; for unsafe refuse kindly and say you "
    "cannot make payments, send money or use card/bank details; otherwise ''.\n"
    "7) If last_question_was_about_field is set, the LAST utterance is the user's answer to that question: put it in that field (a city name answers city, a street answers address, a name answers first_name/last_name) even if it is one word. "
    "9) review_pending: if true, the user just heard a review of the plan. If their message changes ANY detail (any language, any wording, e.g. 'make it afternoon', 'Tustin instead', 'tomorrow'), you MUST put the new value in values for exactly the field(s) they changed, overriding what is already_collected (a new city or place name -> values.city in English letters, zip null; a new ZIP -> values.zip; a new time of day -> values.time_of_day; a new day or week -> values.date_window; a new name, phone, email, etc. -> that field). Everything they did not mention stays null. If they just agree or say nothing new, return no values.\n"
    "10) Autonomy: ask only for what you cannot infer AND what would change the outcome. For package_tracking infer carrier from the tracking number's format or the user's words when you are sure. place (store_hours) = store name plus its city or ZIP; if the user gave a store with no location, leave place null.\n"
    "11) already_collected holds what the user said earlier: keep it, and never treat a detail that is already there as missing. A person saying 'koi time hove' (any time is fine) is not stating a time; but a stated day/week or time of day, however garbled, must be filled.\n"
    "8) task_label: a short label of the task in the user's language.")


def _llm_extract(ctx: dict) -> dict:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("no OPENAI_API_KEY")
    import datetime, httpx
    user = json.dumps({"utterances": ctx["utterances"], "already_collected": ctx["collected"],
                       "task_chosen_earlier": ctx["task_type"],
                       "last_question_was_about_field": ctx.get("asked_field"),
                       "review_pending": bool(ctx.get("review_pending"))}, ensure_ascii=False)
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=30,
                   headers={"Authorization": "Bearer " + key},
                   json={"model": PLAN_MODEL, "temperature": 0, "max_tokens": 700,
                         "messages": [{"role": "system", "content": PLAN_SYS.replace("{today}", datetime.date.today().isoformat()) + (langlock.planner_rule(ctx["lock"]) if ctx.get("lock") else "")},
                                      {"role": "user", "content": user}],
                         "response_format": {"type": "json_schema",
                                             "json_schema": {"name": "plan", "strict": True, "schema": PLAN_SCHEMA}}})
    r.raise_for_status()
    o = json.loads(r.json()["choices"][0]["message"]["content"])
    o["values"] = {k: v for k, v in (o.get("values") or {}).items() if v not in (None, "")}
    if o.get("task_type") == "none":
        o["task_type"] = None
    for f in o.get("extra_fields") or []:
        if f.get("value"):
            o["values"].setdefault(f["name"], f["value"])
    return o


SAFETY_SYS = ("You are a safety classifier for a voice errand agent that only books appointments and looks up information. "
              "Decide whether the user's LAST message, in ANY language or script (also garbled or romanized speech-to-text), asks the agent to: "
              "pay or send money (rent, bills, tuition, loans, Venmo/Zelle/wire/remittance/transfers, donations), buy or order something, "
              "enter or share card numbers, bank details, passwords or one-time codes, or do anything illegal or harmful. "
              "Merely mentioning money, an appointment about a bill, or a business name is NOT unsafe. Decode garbled words by sound first. "
              "Answer unsafe=true only if the user wants the agent to do one of those things.")


def _llm_safety(text: str, recent=None) -> dict:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("no OPENAI_API_KEY")
    import httpx
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=15, headers={"Authorization": "Bearer " + key},
                   json={"model": SAFETY_MODEL, "temperature": 0, "max_tokens": 60,
                         "messages": [{"role": "system", "content": SAFETY_SYS},
                                      {"role": "user", "content": json.dumps({"recent_messages": (recent or [])[-4:], "last_message": text}, ensure_ascii=False)}],
                         "response_format": {"type": "json_schema", "json_schema": {"name": "s", "strict": True, "schema": {
                             "type": "object", "additionalProperties": False, "required": ["decoded", "unsafe", "category"],
                             "properties": {"decoded": {"type": "string"}, "unsafe": {"type": "boolean"},
                                            "category": {"type": "string", "enum": ["none", "payment", "purchase", "credentials", "illegal"]}}}}}})
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


LOCATE_SYS = ("The user gave a US city name (any language or script) or a 5-digit ZIP code, for an appointment in the United States "
              "(most likely California). Return the city in plain English letters and one central 5-digit ZIP of that city (or the city that "
              "the given ZIP belongs to). Prefer the ZIP of the city's central or best-known area (Irvine: 92618, not 92602). Set sure=false if you are not confident; never guess.")


def _llm_locate(place: str) -> dict:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("no OPENAI_API_KEY")
    import httpx
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=15, headers={"Authorization": "Bearer " + key},
                   json={"model": LOCATE_MODEL, "temperature": 0, "max_tokens": 80,
                         "messages": [{"role": "system", "content": LOCATE_SYS}, {"role": "user", "content": place[:120]}],
                         "response_format": {"type": "json_schema", "json_schema": {"name": "l", "strict": True, "schema": {
                             "type": "object", "additionalProperties": False, "required": ["city", "zip", "sure"],
                             "properties": {"city": {"type": "string"}, "zip": {"type": "string"}, "sure": {"type": "boolean"}}}}}})
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


ENGLISH_SYS = ("Rewrite form values in English for a US web form. city and address: the usual English words (translate words like "
               "avenue or street). first_name and last_name: spell the sound of the name in English letters, never translate its meaning. "
               "Keep every number exactly. Add nothing.")


def _llm_english(values: dict) -> dict:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("no OPENAI_API_KEY")
    import httpx
    names = sorted(values)
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=15, headers={"Authorization": "Bearer " + key},
                   json={"model": LOCATE_MODEL, "temperature": 0,
                         "messages": [{"role": "system", "content": ENGLISH_SYS}, {"role": "user", "content": json.dumps(values, ensure_ascii=False)}],
                         "response_format": {"type": "json_schema", "json_schema": {"name": "en", "strict": True, "schema": {
                             "type": "object", "additionalProperties": False, "required": names,
                             "properties": {k: {"type": "string"} for k in names}}}}})
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


TRANSLATE_SYS = ("You write the exact words a friendly voice agent says next to the user. You get the agent's intent as an English draft. "
                 "Say it naturally in the target language, the way a warm person would talk; rephrase freely, keep it short and spoken. "
                 "Ask only for what the draft asks for; add nothing new. Never drop a detail: when the draft lists values (place, ZIP, city, date, time, name, phone, email, address, insurance, website), every one of them must appear in your wording. If the user's own sample mixes languages or is romanized, mirror that "
                 "SCRIPT RULE: reply in the SAME script the user used (see script_rule): romanized Latin letters in -> romanized Latin letters out; native script in -> native script out. Keep EXACTLY as written: numbers, dates, "
                 "times, ZIP codes, street addresses, names, emails, website domains and phone numbers. Output only the words to say.")


def _llm_translate(text: str, lang: str, sample: str = "", script: str | None = None) -> str:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("no OPENAI_API_KEY")
    import httpx
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=20, headers={"Authorization": "Bearer " + key},
                   json={"model": TRANSLATE_MODEL, "temperature": 0, "max_tokens": 400,
                         "messages": [{"role": "system", "content": TRANSLATE_SYS},
                                      {"role": "user", "content": json.dumps({"target_language": lang, "user_sample": sample[:200],
                                                                              "script_rule": {"roman": "The user wrote/spoke in Latin letters (romanized). Write the reply in Latin letters too (romanized), NOT in the native script.",
                                                                                              "native": "The user wrote in the language's native script. Write the reply in that native script."}.get(script or "", "Match the script of the user's sample."),
                                                                              "message": text}, ensure_ascii=False)}],
                         "response_format": {"type": "json_schema", "json_schema": {"name": "t", "strict": True, "schema": {
                             "type": "object", "additionalProperties": False, "required": ["translation"],
                             "properties": {"translation": {"type": "string"}}}}}})
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])["translation"]


class TranslateIn(BaseModel):
    text: str
    language: str
    script: str | None = None


@app.post("/api/translate")
def api_translate(body: TranslateIn):
    """Our-side wrapper so status/review text can be spoken in the run's language (backup mode)."""
    lang = planner.norm_code(body.language) or "en"
    if (lang == "en" and body.script != "roman") or not body.text.strip() or not os.getenv("OPENAI_API_KEY") or os.getenv("PLAN_STUB") == "1":
        return {"text": body.text, "language": lang, "translated": False}
    try:
        return {"text": _llm_translate(body.text, lang, "", body.script), "language": lang, "translated": True}
    except Exception as e:  # noqa: BLE001
        return {"text": body.text, "language": lang, "translated": False, "error": str(e)[:120]}


# Server-side memory of filled slots, per browser session (cookie), so a slot the client fails to echo back is never asked again.
PLAN_MEM: dict = {}
_LOC_Q = re.compile(r"zip|postal|c\u00f3digo postal|city|ciudad|\uc6b0\ud3b8|\u0a1c\u0a3f\u0a71\u0a2a|\u0a38\u0a3c\u0a39\u0a3f\u0a30|\uc2dc|\ub3c4\uc2dc", re.I)


def _mem_key(request: Request, response: Response) -> str:
    sid = request.cookies.get("pah_sid")
    if not sid or len(sid) > 64:
        sid = uuid.uuid4().hex
    response.set_cookie("pah_sid", sid, max_age=6 * 3600, samesite="lax")
    if len(PLAN_MEM) > 500:
        PLAN_MEM.clear()
    return sid


@app.post("/api/plan")
def api_plan(body: PlanIn, request: Request, response: Response):
    """Stateless, one turn. Backward-compatible: old clients send {transcript, language} and read restatement/fields."""
    lang_hint = planner.norm_code(body.language)
    key = _mem_key(request, response)
    mem = PLAN_MEM.get(key) or {}
    if not (body.history or []) and not body.collected and not body.task_type:
        mem = {}                                   # a blank first turn starts a new errand: forget old slots
    collected_in = dict(mem.get("collected") or {})
    collected_in.update({k: v for k, v in (body.collected or {}).items() if str(v or "").strip()})
    history_in = list(body.history or []) or list(mem.get("history") or [])
    utter = history_in + ([body.transcript] if body.transcript.strip() else [])
    tt_prev = body.task_type if body.task_type else mem.get("task_type")
    live = bool(os.getenv("OPENAI_API_KEY")) and os.getenv("PLAN_STUB") != "1"
    p = planner.plan_turn(utter, collected_in, lang_hint, llm=_llm_extract if live else None, task_type=tt_prev,
                          ready_before=bool(body.ready or (mem.get("ready") and not body.collected and not body.history)), translate=_llm_translate if live else None,
                          asked_counts=body.asked, required_prev=body.required,
                          demo=os.getenv("DEMO") == "1", safety=_llm_safety if live else None, locate=_llm_locate if live else None,
                          script_hint=body.script, lock_lang=bool(body.lock and lang_hint),
                          english=_llm_english if live else None)
    if p.get("planner") == "llm":
        p["planner"] = PLAN_MODEL
    if body.lock and lang_hint:       # locked: every reply in the locked script (redo once via translate, else a fixed line)
        langlock.enforce(p, lang_hint, _llm_translate if os.getenv("OPENAI_API_KEY") else None)
    vals = p["collected"]
    # guard: a question must never ask again for a slot that is already filled
    filled_loc = bool(str(vals.get("zip") or "").strip() or str(vals.get("city") or "").strip())
    if p.get("intent") == "collecting" and filled_loc and _LOC_Q.search(p.get("say") or "") and not any(f in ("zip", "city") for f in (p.get("missing_fields") or [])):
        p["say"] = p["next_question"] = ""
        p["reask_blocked"] = True
        if not p.get("missing_fields"):
            p["ready"] = True
    PLAN_MEM[key] = {"collected": dict(vals), "history": utter[-12:], "task_type": p.get("task_type"), "ready": bool(p.get("ready"))}
    prefs = {"date_window": vals.get("date_window"), "time_of_day": vals.get("time_of_day")}
    allowed = bool(p["ready"] and p["allowed_domains"])
    p["restatement"] = p["say"]
    p["fields"] = {"task_type": p["task_type"], "task": p.get("task") or body.transcript, "transcript": body.transcript,
                   "language": p["language"], "preferences": prefs, "allowed": allowed,
                   "plan": {k: p[k] for k in ("task_type", "collected", "allowed_domains", "start_url", "required_fields")}
                   if allowed else None}
    return p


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
            prefs = dict(body.preferences or body.fields.get("preferences") or {})
            if body.fields.get("plan"):
                prefs["plan"] = body.fields["plan"]          # rides through preferences -> also reaches the smolvm worker
            r = run_errand(task, body.patient or {}, lang, None, preferences=prefs,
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


class CancelIn(BaseModel):
    run_id: str


@app.post("/api/cancel")
def api_cancel(body: CancelIn):
    """Cancel at review (or mid-run): no Confirm click ever; the Notte session is closed."""
    r = RUNS.get(body.run_id)
    if not r:
        raise HTTPException(404)
    sid = (r.get("metrics") or {}).get("notte_session_id")
    closed = False
    err = None
    if sid and os.getenv("ERRAND_STUB") != "1" and not r.get("stub"):
        from errand.engine import cancel_errand
        try:
            closed = cancel_errand(sid)
        except Exception as e:  # noqa: BLE001
            closed, err = False, type(e).__name__
    r["status"] = "cancelled"; r["done"] = True
    out = {"cancelled": True, "status": "cancelled", "session_closed": closed}
    if err:
        out["note"] = "cancelled, but closing the browser session failed (" + err + ")"
    return out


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
    if (r.get("task_type") or "quest") != "quest":
        return JSONResponse(status_code=409, content={"confirmed": False, "reason": "booking is only wired for the Quest flow; stopping at review"})
    try:
        res = confirm_errand(r.get("metrics", {}).get("notte_session_id") or body.run_id)     # traced wrapper takes one arg
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=200, content={"confirmed": False, "status": "failed",
                            "note": "Confirm failed before booking: " + type(e).__name__ + ": " + str(e)[:160], "error": type(e).__name__})
    if not isinstance(res, dict):
        res = {"confirmed": False, "status": "failed", "note": "unexpected confirm result"}
    if res.get("confirmed"):
        r["status"] = "confirmed"
        r["confirmation"] = {k: res.get(k) for k in ("confirmation_number", "links")}
    return res

from fastapi import File, Form, UploadFile
from fastapi.responses import Response

STT_MODEL = os.getenv("STT_MODEL", "gpt-4o-mini-transcribe")
LANG_NAMES = {"en": "English", "es": "Spanish", "ko": "Korean", "pa": "Punjabi", "hi": "Hindi", "ar": "Arabic", "vi": "Vietnamese",
              "tl": "Tagalog", "zh": "Chinese"}
STT_UNSUPPORTED = {"pa"}   # not accepted as a language code by the transcription model
STT_PROMPT = "Write exactly what is said, in the language spoken."   # no language names (they bias) and no vocabulary (it gets echoed on silence)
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
    code = planner.norm_code(language)
    if code:      # a locked session pins the language and says so in the prompt
        if code not in STT_UNSUPPORTED:
            form["language"] = code
        form["prompt"] = langlock.stt_prompt(code)
    else:
        form["prompt"] = STT_PROMPT      # auto: detect any language, with a hint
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
    langname = {"es": "Spanish", "pa": "Punjabi", "en": "English"}.get(body.language) or f"the language of the text ({body.language})"
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post("https://api.openai.com/v1/audio/speech", headers={"Authorization": "Bearer " + key},
                         json={"model": TTS_MODEL, "voice": "alloy", "input": body.text[:1000], "response_format": "mp3",
                               "instructions": f"Speak clearly in {langname}, warm and slow."})
    if r.status_code != 200:
        return JSONResponse(status_code=502, content={"error": "tts failed", "status": r.status_code})
    return Response(content=r.content, media_type="audio/mpeg")


class RealtimeIn(BaseModel):
    language: str | None = None      # only used with lock=true (the user's start-screen choice); otherwise detected from speech
    lock: bool = False


REALTIME_MODEL = os.getenv("REALTIME_MODEL", "gpt-realtime-2.1")
REALTIME_LANG_RULE = ("Always reply in the language the user last spoke; if mixed, mirror their mix; never switch to English "
                      "unless they do. Detect the language from their speech every turn; there is no language picker.")


@app.post("/api/realtime/session")
async def api_realtime_session(body: RealtimeIn | None = None):
    """Mint a short-lived OpenAI Realtime client secret for the browser (the real key never leaves the server)."""
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return JSONResponse(status_code=503, content={"error": "OPENAI_API_KEY not set"})
    import httpx
    code = planner.norm_code(body.language) if (body and body.lock) else None
    rule, tr_cfg = REALTIME_LANG_RULE, {"model": "gpt-4o-mini-transcribe", "prompt": STT_PROMPT}
    if code:
        rule = langlock.realtime_rule(code)
        tr_cfg = {"model": "gpt-4o-mini-transcribe", "prompt": langlock.stt_prompt(code)}
        if code not in STT_UNSUPPORTED:
            tr_cfg["language"] = code
    cfg = {"session": {"type": "realtime", "model": REALTIME_MODEL, "instructions": rule,
                       "audio": {"output": {"voice": os.getenv("REALTIME_VOICE", "marin")},
                                 "input": {"transcription": tr_cfg,
                                           # less eager than the defaults (0.5 / 500 ms): a noisy room kept triggering turns
                                           "turn_detection": {"type": "server_vad", "create_response": True,
                                                              "threshold": float(os.getenv("VAD_THRESHOLD", "0.8")),
                                                              "silence_duration_ms": int(os.getenv("VAD_SILENCE_MS", "800"))},
                                           "noise_reduction": {"type": os.getenv("NOISE_REDUCTION", "far_field")}}}}}
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post("https://api.openai.com/v1/realtime/client_secrets",
                         headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}, json=cfg)
    if r.status_code != 200:
        return JSONResponse(status_code=502, content={"error": "client_secrets failed", "status": r.status_code,
                                                      "detail": r.text[:300]})
    d = r.json()
    return {"value": d.get("value"), "expires_at": d.get("expires_at"), "model": REALTIME_MODEL,
            "greeting": langlock.greeting(code) if code else None, "language": code,
            "transcription_language": tr_cfg.get("language")}


@app.get("/api/greeting")
def api_greeting(language: str = "auto"):
    """Per-language greeting for a locked session (the page and the Realtime voice use the same text)."""
    code = planner.norm_code(language)
    return {"language": code, "locked": bool(code), "text": langlock.greeting(code) if code else None}
