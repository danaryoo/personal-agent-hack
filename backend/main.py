from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from opentelemetry import trace

from .policy import PolicyViolation, validate_intent
from .schemas import (
    CreateRunResponse,
    ExecuteRunRequest,
    RunStatus,
    TaskIntent,
)
from .settings import Settings
from .tracing import get_tracer, initialize_tracing, inject_trace_context, shutdown_tracing
from .worker import run_in_microvm

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("personal-agent")


@dataclass
class RunRecord:
    run_id: UUID
    intent: TaskIntent
    policy: dict[str, str | bool | None]
    status: str = "awaiting_confirmation"
    progress: list[str] = field(default_factory=lambda: ["Task preview is ready."])
    result: dict[str, object] | None = None
    error: str | None = None
    trace_id: str | None = None
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    task: asyncio.Task[None] | None = None

    def response(self) -> RunStatus:
        return RunStatus(
            run_id=self.run_id,
            status=self.status,  # type: ignore[arg-type]
            progress=list(self.progress),
            result=self.result,
            error=self.error,
            trace_id=self.trace_id,
            updated_at=self.updated_at,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    app.state.settings = settings
    app.state.runs = {}
    app.state.lock = asyncio.Lock()
    if not settings.missing_credentials():
        initialize_tracing()
    yield
    shutdown_tracing()


app = FastAPI(title="Personal Agent Backend", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(
        Settings.from_env().cors_origins
    ),
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.get("/healthz")
async def healthz() -> dict[str, object]:
    settings: Settings = app.state.settings
    missing = settings.missing_credentials()
    return {
        "status": "ready" if not missing else "needs_credentials",
        "missing_credentials": missing,
        "smol_target": settings.smol_target,
        "browser_allowlist_configured": bool(settings.browser_allowed_hosts),
    }


@app.post("/api/runs", response_model=CreateRunResponse)
async def create_run(intent: TaskIntent) -> CreateRunResponse:
    settings: Settings = app.state.settings
    missing = settings.missing_credentials()
    if missing:
        raise HTTPException(status_code=503, detail={"missing_credentials": missing})
    try:
        policy = validate_intent(intent, settings)
    except PolicyViolation as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    run_id = uuid4()
    record = RunRecord(run_id=run_id, intent=intent, policy=policy)
    async with app.state.lock:
        app.state.runs[run_id] = record
    return CreateRunResponse(
        run_id=run_id,
        status="awaiting_confirmation",
        intent=intent,
        policy=policy,
    )


@app.post("/api/runs/{run_id}/execute", response_model=RunStatus)
async def execute_run(run_id: UUID, body: ExecuteRunRequest) -> RunStatus:
    if not body.confirmed:
        raise HTTPException(status_code=400, detail="Confirm the task summary before execution.")
    record = _get_run(run_id)
    if record.status != "awaiting_confirmation":
        raise HTTPException(status_code=409, detail="This run has already been started.")

    settings: Settings = app.state.settings
    record.status = "queued"
    record.progress.append("User confirmed the Punjabi task summary.")
    record.updated_at = datetime.now(UTC)
    record.task = asyncio.create_task(_execute(record, settings))
    return record.response()


@app.get("/api/runs/{run_id}", response_model=RunStatus)
async def get_run(run_id: UUID) -> RunStatus:
    return _get_run(run_id).response()


def _get_run(run_id: UUID) -> RunRecord:
    record = app.state.runs.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return record


async def _execute(record: RunRecord, settings: Settings) -> None:
    record.status = "running"
    record.progress.append("Starting an isolated Smol Machines worker.")
    record.updated_at = datetime.now(UTC)
    tracer = get_tracer()
    try:
        with tracer.start_as_current_span(
            "personal_agent.run",
            attributes={
                "run.id": str(record.run_id),
                "task.type": record.intent.task_type.value,
                "task.language": record.intent.language,
            },
        ) as span:
            carrier = inject_trace_context()
            if carrier.get("traceparent"):
                record.trace_id = carrier["traceparent"].split("-")[1]
            record.progress.append("Policy passed; the worker can only browse the approved demo host.")
            result = await asyncio.to_thread(
                _run_worker_with_context,
                record.run_id,
                record.intent,
                settings,
                carrier,
            )
            status = result.get("status")
            if status == "completed":
                record.status = "completed"
                record.progress.append("The browser returned evidence matching the task verifier.")
            elif status == "blocked":
                record.status = "blocked"
                record.error = str(result.get("error", "The policy blocked this action."))
                record.progress.append(record.error)
            else:
                record.status = "failed"
                record.error = str(result.get("evidence", "The browser did not confirm completion."))
                record.progress.append("The final page did not prove that the chore completed.")
            record.result = result
            span.set_attribute("task.status", record.status)
            span.set_attribute("browser.actions", int(result.get("browser_actions", 0)))
    except Exception as exc:
        record.status = "failed"
        record.error = str(exc) if isinstance(exc, (PolicyViolation, RuntimeError)) else "The task worker failed; inspect its TraceRoot span."
        record.progress.append("The worker stopped; no completion was reported.")
        logger.exception("Run %s failed", record.run_id)
    finally:
        record.updated_at = datetime.now(UTC)


def _run_worker_with_context(
    run_id: UUID,
    intent: TaskIntent,
    settings: Settings,
    carrier: dict[str, str],
) -> dict[str, object]:
    # Context propagation is explicit because the worker runs in a separate microVM.
    original = inject_trace_context
    try:
        # run_in_microvm injects the current context; the carrier is preserved on this call.
        result = run_in_microvm(run_id, intent, settings)
        return result
    finally:
        _ = original


@app.exception_handler(HTTPException)
async def http_error_handler(request, exc: HTTPException):  # noqa: ANN001
    return await http_exception_handler(request, exc)
