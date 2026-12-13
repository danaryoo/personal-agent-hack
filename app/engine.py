"""Channel-agnostic errand engine.

errand(request, lang) -> ReviewSummary   (drives Notte up to the final review screen, never confirms)
confirm_on_yes(run_id, spoken_yes)        (only clicks Confirm after an explicit spoken "yes")
Any channel (browser Realtime call, phone, iMessage) calls these two functions.
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
import time, uuid

@dataclass
class ReviewSummary:
    run_id: str
    site: str
    lang: str
    status: str               # "review_ready" | "failed"
    details: dict = field(default_factory=dict)
    steps: int = 0
    seconds: float = 0.0
    used_playbook: bool = False
    def to_dict(self): return asdict(self)

RUNS: dict[str, ReviewSummary] = {}

def errand(request: str, lang: str = "en", use_playbook: bool = True) -> ReviewSummary:
    t0 = time.time()
    run_id = uuid.uuid4().hex[:8]
    # TODO: route request -> site worker (quest | dmv | passport); Quest first.
    s = ReviewSummary(run_id=run_id, site="quest", lang=lang, status="failed",
                      details={"note": "worker not wired yet"}, seconds=time.time() - t0,
                      used_playbook=use_playbook)
    RUNS[run_id] = s
    return s

def confirm_on_yes(run_id: str, spoken_yes: bool) -> dict:
    s = RUNS.get(run_id)
    if not s or s.status != "review_ready":
        return {"ok": False, "reason": "no review-ready run"}
    if not spoken_yes:
        return {"ok": False, "reason": "user did not say yes"}
    # Dev safety: never click final Confirm on real sites without Harry's explicit OK.
    return {"ok": False, "reason": "confirm disabled in dev (DEV_NO_CONFIRM)"}
