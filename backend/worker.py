from __future__ import annotations

import json
import logging
from pathlib import Path
from uuid import UUID

from smol import ConnectOptions, ExecOptions, Machine, MachineConfig, ResourceSpec

from .schemas import TaskIntent
from .settings import Settings
from .tracing import get_tracer, inject_trace_context

logger = logging.getLogger(__name__)
WORKER_PATH = Path(__file__).with_name("agent_worker.py")
WORKER_REQUIREMENTS = """\
openai>=3.0,<4
mcp>=2.3,<3
opentelemetry-api>=1.30,<2
traceroot>=0.5,<1
"""
EGRESS_HOSTS = [
    "api.openai.com",
    "api.notte.cc",
    "app.traceroot.ai",
    "pypi.org",
    "files.pythonhosted.org",
]


def run_in_microvm(run_id: UUID, intent: TaskIntent, settings: Settings) -> dict[str, object]:
    if not WORKER_PATH.is_file():
        raise RuntimeError("The isolated browser worker file is missing.")

    tracer = get_tracer()
    with tracer.start_as_current_span(
        "smol.create_and_run",
        attributes={
            "run.id": str(run_id),
            "environment.type": "smol-local" if settings.smol_target == "local" else "smol-cloud",
            "task.type": intent.task_type.value,
        },
    ) as span:
        machine = None
        try:
            config = MachineConfig(
                name=f"personal-agent-{str(run_id)[:8]}",
                image="python:3.12-slim",
                command=["sh", "-lc", "sleep infinity"],
                resources=ResourceSpec(
                    cpus=2,
                    memory_mb=2048,
                    network=True,
                    allow_hosts=EGRESS_HOSTS,
                    storage_gb=5,
                ),
            )
            conn = ConnectOptions(target=settings.smol_target)
            machine = Machine.create(config, conn)
            span.set_attribute("smol.machine_name", machine.name)

            machine.write_file("/workspace/agent_worker.py", WORKER_PATH.read_text(), mode=0o600)
            machine.write_file("/workspace/requirements-worker.txt", WORKER_REQUIREMENTS, mode=0o600)

            install = machine.exec(
                [
                    "python",
                    "-m",
                    "pip",
                    "install",
                    "--quiet",
                    "--disable-pip-version-check",
                    "-r",
                    "/workspace/requirements-worker.txt",
                ],
                ExecOptions(workdir="/workspace", timeout=120),
            )
            if not install.success:
                span.set_attribute("smol.install_failed", True)
                raise RuntimeError("Could not install the isolated worker dependencies.")

            env = {
                "OPENAI_API_KEY": settings.openai_api_key,
                "NOTTE_API_KEY": settings.notte_api_key,
                "TRACEROOT_API_KEY": settings.traceroot_api_key,
                "TRACEROOT_HOST_URL": settings.traceroot_host_url,
                "OPENAI_MODEL": settings.openai_model,
                "MAX_BROWSER_ACTIONS": str(settings.max_browser_actions),
                "MAX_MODEL_TURNS": str(settings.max_model_turns),
                "MAX_OUTPUT_TOKENS": str(settings.max_output_tokens),
                "MAX_PAGE_TEXT_CHARS": str(settings.max_page_text_chars),
                "HARD_PAYMENT_CAP_USD": f"{settings.hard_payment_cap_usd:.2f}",
                "TRACE_RUN_ID": str(run_id),
                "TASK_INTENT_JSON": json.dumps(
                    intent.model_dump(mode="json"), ensure_ascii=False
                ),
                **inject_trace_context(),
            }
            execution = machine.exec(
                ["python", "/workspace/agent_worker.py"],
                ExecOptions(
                    env=env,
                    workdir="/workspace",
                    timeout=settings.max_run_seconds,
                ),
            )
            if not execution.success:
                # Do not forward arbitrary guest stderr, which could contain user or page data.
                span.set_attribute("smol.worker_exit_code", execution.exit_code or -1)
                raise RuntimeError("The isolated browser worker exited before completing the task.")

            try:
                result = json.loads(execution.stdout.strip().splitlines()[-1])
            except (json.JSONDecodeError, IndexError) as exc:
                raise RuntimeError("The isolated worker returned an invalid result.") from exc

            span.set_attribute("smol.worker_status", str(result.get("status", "unknown")))
            span.set_attribute("smol.browser_actions", int(result.get("browser_actions", 0)))
            return result
        except Exception:
            span.record_exception(Exception("Isolated task execution failed"))
            span.set_status(trace.Status(trace.StatusCode.ERROR, "isolated task execution failed"))
            raise
        finally:
            if machine is not None:
                try:
                    machine.delete()
                    span.set_attribute("smol.machine_deleted", True)
                except Exception:
                    logger.exception("Failed to delete Smol machine for run %s", run_id)


from opentelemetry import trace  # noqa: E402
