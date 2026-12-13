import os
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv
from . import engine

load_dotenv()
app = FastAPI(title="Voice Errand Agent")
ROOT = os.path.dirname(os.path.dirname(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(ROOT, "static")), name="static")

class ErrandIn(BaseModel):
    request: str
    lang: str = "en"
    use_playbook: bool = True

class ConfirmIn(BaseModel):
    run_id: str
    spoken_yes: bool

@app.get("/")
def index(): return FileResponse(os.path.join(ROOT, "static", "index.html"))

@app.get("/api/health")
def health(): return {"ok": True, "openai_key": bool(os.getenv("OPENAI_API_KEY"))}

@app.post("/api/errand")
def run_errand(body: ErrandIn): return engine.errand(body.request, body.lang, body.use_playbook).to_dict()

@app.post("/api/confirm")
def confirm(body: ConfirmIn): return engine.confirm_on_yes(body.run_id, body.spoken_yes)
