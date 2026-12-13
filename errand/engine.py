"""Channel-agnostic errand engine (Notte browser hands).

    run_errand(task, patient, language, playbook=None, stub=None) -> dict
        {status, review_details, steps, metrics}
        status: "review_ready" | "failed" | "confirmed"
        review_details: {test, location, address, date, time, patient_name, insurance}
        steps: [{i, action, target, ok, ms, note}]   (one record per Notte action)
        metrics: {total_ms, step_count, retries, notte_session_id}

    confirm_errand(session_ref) -> dict
        Clicks final Confirm ONLY after a spoken "yes". Stubbed: never clicks on a real site.

Set ERRAND_STUB=1 (or stub=True) for instant realistic fake data.
"""
from __future__ import annotations
import os
from typing import Callable, Optional

STEP_HOOKS: list[Callable[[dict], None]] = []   # e.g. traceroot span emitter (learning/)

def on_step(fn: Callable[[dict], None]) -> None:
    STEP_HOOKS.append(fn)

class StepLog:
    def __init__(self):
        self.steps: list[dict] = []
        self.retries = 0
    def add(self, action: str, target: str, ok: bool, ms: int, note: str = "") -> dict:
        rec = {"i": len(self.steps) + 1, "action": action, "target": target, "ok": ok, "ms": ms, "note": note}
        self.steps.append(rec)
        for h in STEP_HOOKS:
            try:
                h(rec)
            except Exception:
                pass
        return rec

FAKE_PATIENT = {"first_name": "Test", "last_name": "Patient", "dob": "01/01/1990",
                "phone": "5555550123", "email": "test@example.com", "zip": "93630"}

def _stub(task: str, patient: dict, language: str, playbook: Optional[dict]) -> dict:
    log = StepLog()
    plan = [("goto", "https://appointment.questdiagnostics.com/as-home"), ("click", "Schedule appointment"),
            ("click", "Continue as Guest"), ("click", "All Other Tests"), ("fill", "ZIP 93630"),
            ("click", "Kerman South Madera - 177 S Madera Ave"), ("click", "first available slot"),
            ("click", "Decline Quest Mobile ($79)"), ("fill", "patient details"),
            ("click", "Insurance: I will bring it to the appointment"), ("click", "Review Details")]
    if playbook is None:  # cold run: realistic detours
        plan[4:4] = [("fill", "city 'Kerman' (no results)"), ("scroll", "results")]
    for a, t in plan:
        log.add(a, t, True, 900 if playbook is None else 600, "stub")
    name = f"{patient.get('first_name', 'Test')} {patient.get('last_name', 'Patient')}"
    return {"status": "review_ready",
            "review_details": {"test": "All Other Tests (bloodwork)",
                               "location": "Quest Diagnostics - Kerman South Madera",
                               "address": "177 S Madera Ave, Kerman, CA 93630",
                               "date": "Tue, Dec 15, 2026", "time": "8:15 AM",
                               "patient_name": name,
                               "insurance": "Will bring insurance to the appointment"},
            "steps": log.steps,
            "metrics": {"total_ms": sum(s["ms"] for s in log.steps), "step_count": len(log.steps),
                        "retries": 0, "notte_session_id": "stub-session"}}

def run_errand(task: str, patient: dict, language: str, playbook: dict | None = None,
               stub: bool | None = None) -> dict:
    if stub is None:
        stub = os.getenv("ERRAND_STUB") == "1"
    patient = {**FAKE_PATIENT, **(patient or {})}
    if stub:
        return _stub(task, patient, language, playbook)
    from .quest import run_quest   # real Notte implementation
    return run_quest(task, patient, language, playbook)

def confirm_errand(session_ref: str) -> dict:
    # Hard safety: only after a spoken "yes", and disabled in dev/testing on real sites.
    if os.getenv("ERRAND_ALLOW_CONFIRM") != "1":
        return {"status": "review_ready", "confirmed": False,
                "note": "confirm disabled (ERRAND_ALLOW_CONFIRM=1 only with Harry's explicit OK)",
                "session_ref": session_ref}
    return {"status": "failed", "confirmed": False, "note": "confirm not implemented yet", "session_ref": session_ref}
