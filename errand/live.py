"""Live progress: publish the Notte viewer URL as soon as a browser session starts.

Wraps the SDK's session start so the Quest engine does not need to change.
The viewer URL lets anyone who has it watch the session: keep it out of traces, logs and committed files.
"""
from __future__ import annotations
from contextvars import ContextVar

VIEWERS: dict[str, str] = {}          # run_id -> viewer URL, in memory only
VIEWER_HOOKS: list = []               # fn(run_id, url)
RUN_ID: ContextVar[str | None] = ContextVar("errand_live_run_id", default=None)
_PATCHED = False


def publish(run_id: str, url: str) -> None:
    VIEWERS[run_id] = url
    for h in VIEWER_HOOKS:
        try:
            h(run_id, url)
        except Exception:  # noqa: BLE001
            pass


def watch(run_id: str) -> None:
    """Call before a run: any session started in this thread publishes its viewer URL under run_id."""
    global _PATCHED
    RUN_ID.set(run_id)
    if _PATCHED:
        return
    try:
        from notte_sdk.endpoints.sessions import RemoteSession
    except ImportError:
        return
    original = RemoteSession.start

    def start(self, *args, **kwargs):
        original(self, *args, **kwargs)
        rid = RUN_ID.get()
        if rid:
            try:
                publish(rid, self.debug_info().debug_url)
            except Exception:  # noqa: BLE001
                pass

    RemoteSession.start = start
    _PATCHED = True
