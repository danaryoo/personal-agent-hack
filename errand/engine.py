"""Channel-agnostic errand engine (Notte browser hands).

    run_errand(task, patient, language, playbook=None, preferences=None, stub=None) -> dict
        preferences: {date_window: "next week" | "tomorrow" | "YYYY-MM-DD/YYYY-MM-DD" | None,
                      time_of_day: "morning" | "afternoon" | "evening" | None}  (else parsed from task)
        {status, review_details, chosen_slot, preferences, steps, metrics}
        chosen_slot: {date (ISO), time, location}  - earliest open slot matching preferences
        status: "review_ready" | "failed" | "confirmed"
        review_details: {test, location, address, date, time, patient_name, insurance}
        steps: [{i, action, target, ok, ms, note}]   (one record per Notte action)
        metrics: {total_ms, step_count, retries, notte_session_id}

    confirm_errand(session_ref) -> dict
        Clicks final Confirm ONLY after a spoken "yes". Stubbed: never clicks on a real site.

Set ERRAND_STUB=1 (or stub=True) for instant realistic fake data.
"""
from __future__ import annotations
import os, re
from datetime import date, timedelta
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


TIME_OF_DAY = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24)}


def parse_preferences(task: str, preferences: dict | None = None) -> dict:
    """Normalize {date_window, time_of_day}. date_window: "next week" | "tomorrow" | "YYYY-MM-DD/YYYY-MM-DD" | None."""
    p = dict(preferences or {})
    t = (task or "").lower()
    if not p.get("time_of_day"):
        if re.search(r"morning|temprano|por la mañana|ਸਵੇਰ", t): p["time_of_day"] = "morning"
        elif re.search(r"afternoon|por la tarde|ਦੁਪਹਿਰ", t): p["time_of_day"] = "afternoon"
        elif re.search(r"evening|noche|ਸ਼ਾਮ", t): p["time_of_day"] = "evening"
    if not p.get("date_window"):
        if re.search(r"next week|próxima semana|proxima semana|semana que viene|ਅਗਲੇ ਹਫ਼ਤੇ", t): p["date_window"] = "next week"
        elif re.search(r"tomorrow|mañana(?! por)|ਕੱਲ੍ਹ", t): p["date_window"] = "tomorrow"
    p.setdefault("date_window", None); p.setdefault("time_of_day", None)
    return p


def date_range(date_window):
    """-> (start_date, end_date) inclusive."""
    today = date.today()
    if date_window == "next week":
        start = today + timedelta(days=(7 - today.weekday()))
        return start, start + timedelta(days=6)
    if date_window == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1)
    if isinstance(date_window, str) and "/" in date_window:
        a, b = date_window.split("/", 1)
        return date.fromisoformat(a), date.fromisoformat(b)
    return today, today + timedelta(days=13)


FAKE_PATIENT = {"first_name": "Test", "last_name": "Patient", "dob": "01/01/1990",
                "phone": "5555550123", "email": "test@example.com", "zip": "93630"}

def _stub(task: str, patient: dict, language: str, playbook: Optional[dict], prefs: dict) -> dict:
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
    d0, _ = date_range(prefs.get("date_window"))
    if d0 == date.today():
        d0 = d0 + timedelta(days=1)
    tm = {"morning": "9:10 AM", "afternoon": "1:40 PM", "evening": "5:10 PM"}.get(prefs.get("time_of_day"), "9:10 AM")
    dstr = d0.strftime("%B ") + str(d0.day) + d0.strftime(", %Y")
    return {"status": "review_ready",
            "review_details": {"test": "All Other Tests (bloodwork)",
                               "location": "Quest Diagnostics - Kerman South Madera",
                               "address": "177 S Madera Ave, Kerman, CA 93630",
                               "date": dstr, "time": tm,
                               "patient_name": name,
                               "insurance": "Will bring insurance to the appointment"},
            "chosen_slot": {"date": d0.isoformat(), "time": tm,
                            "location": "Quest Diagnostics - Kerman South Madera, 177 S Madera Ave"},
            "preferences": prefs,
            "steps": log.steps,
            "metrics": {"total_ms": sum(s["ms"] for s in log.steps), "step_count": len(log.steps),
                        "retries": 0, "notte_session_id": "stub-session"}}

def run_errand(task: str, patient: dict, language: str, playbook: dict | None = None,
               preferences: dict | None = None, stub: bool | None = None) -> dict:
    if stub is None:
        stub = os.getenv("ERRAND_STUB") == "1"
    patient = {**FAKE_PATIENT, **(patient or {})}
    prefs = parse_preferences(task, preferences)
    if stub:
        return _stub(task, patient, language, playbook, prefs)
    from .quest import run_quest   # real Notte implementation
    return run_quest(task, patient, language, playbook, prefs)

def confirm_errand(session_ref: str) -> dict:
    # Hard safety: only after a spoken "yes", and disabled in dev/testing on real sites.
    if os.getenv("ERRAND_ALLOW_CONFIRM") != "1":
        return {"status": "review_ready", "confirmed": False,
                "note": "confirm disabled (ERRAND_ALLOW_CONFIRM=1 only with Harry's explicit OK)",
                "session_ref": session_ref}
    return {"status": "failed", "confirmed": False, "note": "confirm not implemented yet", "session_ref": session_ref}
