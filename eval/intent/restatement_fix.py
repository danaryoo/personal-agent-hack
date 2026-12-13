"""The ONE fix from the eval (see eval/intent/REPORT.md and eval/intent/PROPOSED_FIX.md).

What the baseline found: when the keyword fallback answers (no OpenAI key, or the OpenAI call failed),
app/server.py fills its Spanish and Punjabi sentence templates with English slot values, so the user
hears "Quiere que le haga una cita: Quest bloodwork appointment next week (morning)."

This file is a copy of that reply wording (the end of api_plan in app/server.py) with one change: the
three slot values ({label}, {when}, {tod}) are looked up in the user's language. The sentence templates,
the extracted fields and the English wording stay exactly as they are. app/ and errand/ are not touched;
the same change is written out as a patch in eval/intent/PROPOSED_FIX.md.

The Spanish and Punjabi strings are machine-written and need a native speaker's review before shipping.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "errand" / "policy.py").is_file())  # the repo root
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.server import RESTATE  # noqa: E402  (the sentence templates, unchanged)
from errand.policy import ALLOWED_TASKS  # noqa: E402

# Slot values for RESTATE in the user's language. English is not listed: it keeps today's wording.
SLOT_TEXT = {
    "es": {"task": {"quest": "análisis de sangre en Quest", "dmv": "DMV de California",
                    "passport": "trámite de pasaporte", None: "trámite"},
           "when": {"next week": "la próxima semana", "tomorrow": "mañana", None: "pronto"},
           "tod": {"morning": "por la mañana", "afternoon": "por la tarde", "evening": "por la noche"}},
    "pa": {"task": {"quest": "ਕੁਐਸਟ ਵਿੱਚ ਖੂਨ ਦੀ ਜਾਂਚ", "dmv": "ਡੀ.ਐੱਮ.ਵੀ.", "passport": "ਪਾਸਪੋਰਟ", None: "ਕੰਮ"},
           "when": {"next week": "ਅਗਲੇ ਹਫ਼ਤੇ", "tomorrow": "ਕੱਲ੍ਹ", None: "ਜਲਦੀ"},
           "tod": {"morning": "ਸਵੇਰੇ", "afternoon": "ਦੁਪਹਿਰ ਨੂੰ", "evening": "ਸ਼ਾਮ ਨੂੰ"}},
}


def restatement(task_type: str | None, preferences: dict, language: str) -> str:
    """The fallback restatement from app/server.py::api_plan, plus the SLOT_TEXT lookup (the fix)."""
    # --- copied unchanged from app/server.py ---
    label = ALLOWED_TASKS.get(task_type, {}).get("label", "errand")
    when = {"next week": "next week", "tomorrow": "tomorrow"}.get(preferences["date_window"] or "", "soon")
    tod = f" ({preferences['time_of_day']})" if preferences["time_of_day"] else ""
    lang = language if language in RESTATE else "en"
    # --- the fix: say the errand, the date and the time of day in the user's language ---
    words = SLOT_TEXT.get(lang)
    if words:
        label = words["task"].get(task_type, words["task"][None])
        when = words["when"].get(preferences["date_window"], words["when"][None])
        if preferences["time_of_day"]:
            tod = f" ({words['tod'].get(preferences['time_of_day'], preferences['time_of_day'])})"
    # --- copied unchanged from app/server.py ---
    return RESTATE[lang].format(label=label, when=when, tod=tod)


def fixed_planner(plan_fn):
    """Wrap a planner: keyword-fallback answers get the fixed reply, every other answer passes through."""
    def plan(transcript: str, language: str) -> dict:
        out = plan_fn(transcript, language)
        if out.get("planner") != "keyword-stub":
            return out          # the LLM planner writes its own reply; this fix does not apply to it
        fields = out["fields"]
        return {**out, "restatement": restatement(fields["task_type"], fields["preferences"], fields["language"])}
    return plan
