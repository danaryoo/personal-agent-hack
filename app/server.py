import os
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv
from errand import run_errand, confirm_errand

load_dotenv()
app = FastAPI(title="Voice Errand Agent")
ROOT = os.path.dirname(os.path.dirname(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(ROOT, "static")), name="static")


class ErrandIn(BaseModel):
    task: str
    language: str = "en"
    patient: dict = {}
    use_playbook: bool = False


class ConfirmIn(BaseModel):
    session_ref: str
    spoken_yes: bool


@app.get("/")
def index():
    return FileResponse(os.path.join(ROOT, "static", "index.html"))


@app.get("/api/health")
def health():
    return {"ok": True, "openai_key": bool(os.getenv("OPENAI_API_KEY"))}


@app.post("/api/errand")
def api_errand(body: ErrandIn):
    return run_errand(body.task, body.patient, body.language, {} if body.use_playbook else None)


@app.post("/api/confirm")
def api_confirm(body: ConfirmIn):
    if not body.spoken_yes:
        return {"confirmed": False, "note": "no spoken yes"}
    return confirm_errand(body.session_ref)
