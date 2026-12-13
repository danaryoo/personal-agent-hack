"""Real Quest Diagnostics flow via Notte. Work in progress."""


def run_quest(task, patient, language, playbook):
    return {"status": "failed", "review_details": {}, "steps": [],
            "metrics": {"total_ms": 0, "step_count": 0, "retries": 0, "notte_session_id": None},
            "error": "real Quest flow not implemented yet; use ERRAND_STUB=1"}
