from __future__ import annotations

import logging

import traceroot
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from traceroot import Integration

logger = logging.getLogger(__name__)


def initialize_tracing() -> None:
    traceroot.initialize(integrations=[Integration.OPENAI])


def inject_trace_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier)
    return carrier


def get_tracer():
    return trace.get_tracer("personal-agent.backend")


def shutdown_tracing() -> None:
    shutdown = getattr(traceroot, "shutdown", None)
    if callable(shutdown):
        try:
            shutdown()
        except Exception:
            logger.exception("TraceRoot shutdown failed")
