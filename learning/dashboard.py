"""Presenter view: live browser, step log, policy blocks and evals for the latest run.

GET /live      the page
GET /api/live  latest run plus its viewer URL. Served to this computer only: the URL grants access to the session.
"""
from __future__ import annotations
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

from errand import live

PAGE = Path(__file__).with_name("live.html")
LOCAL = {"127.0.0.1", "::1"}
HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def install(app, runs: dict) -> None:
    @app.get("/live")
    def live_page():
        return FileResponse(PAGE)

    @app.get("/api/live")
    def api_live(request: Request):
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if not request.client or request.client.host not in LOCAL or host not in HOSTS:
            raise HTTPException(403, "open this page on the computer running the server")
        if not runs:
            return {"run": None}
        run_id = next(reversed(runs))
        r = runs[run_id]
        keys = ("run_id", "status", "fields", "verification", "chosen_slot", "trace", "error")
        metrics = r.get("metrics") or {}
        return {"run": {**{k: r.get(k) for k in keys}, "steps": list(r.get("steps") or []),
                        "sandbox": (metrics.get("sandbox") or {}).get("runtime"),
                        "total_ms": metrics.get("total_ms"), "task_type": r.get("task_type"),
                        "notte_action_count": metrics.get("notte_action_count"),
                        "retries": metrics.get("retries"), "failed_steps": metrics.get("failed_steps"),
                        "viewer_url": live.VIEWERS.get(run_id) or metrics.get("notte_viewer_url")}}
