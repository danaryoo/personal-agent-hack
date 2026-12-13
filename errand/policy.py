"""Code-enforced trust & spending policy. The model can never change these limits.

Every Notte action passes Policy.check() BEFORE it executes. Decisions (allow/block) are attached to the
step record and emitted to on_policy hooks (traceroot policy spans).
"""
from __future__ import annotations
import os, re, time
from urllib.parse import urlparse
from typing import Callable

# task type -> allowed domains + flow
ALLOWED_TASKS: dict[str, dict] = {
    "quest":    {"domains": ["questdiagnostics.com"], "flow": "scripted", "label": "Quest bloodwork appointment"},
    "dmv":      {"domains": ["dmv.ca.gov"], "flow": "generic", "label": "CA DMV appointment"},
    "passport": {"domains": ["travel.state.gov", "usps.com"], "flow": "generic",
                 "label": "Passport acceptance appointment"},
}
# task types whose websites come from the user's plan; allowed only with a non-empty, vetted domain list
OPEN_TASKS = ("store_hours", "package_tracking", "generic")
# never allowed, whatever a plan says
DENIED_HOSTS = re.compile(r"questhealth|paypal|stripe|venmo|cash\.app|zelle|checkout|coinbase|wise\.com|westernunion|moneygram", re.I)
HOSTNAME = re.compile(r"^(?=.{4,80}$)([a-z0-9-]+\.)+[a-z]{2,}$")
# suffixes that would allow every site under them
SHARED_SUFFIXES = {"co.uk", "org.uk", "com.au", "co.in", "co.jp", "com.mx", "com.br", "github.io", "herokuapp.com",
                   "appspot.com", "web.app", "vercel.app", "netlify.app"}


def clean_domains(domains) -> list[str]:
    """Keep only specific hostnames that are not on the deny list."""
    out = []
    for d in domains or []:
        h = str(d).strip().lower().rstrip(".").removeprefix("www.")
        if HOSTNAME.match(h) and h not in SHARED_SUFFIXES and not DENIED_HOSTS.search(h):
            out.append(h)
    return out


ALLOWED_ACTIONS = {"goto", "click", "fill", "press_key", "scroll_down", "scroll_up", "evaluate_js",
                   "select_dropdown_option", "check", "agent_run"}
# words on an element that commit something irreversible; only allowed after the user's "yes" gate
COMMIT_WORDS = re.compile(r"\b(confirm|submit|pay|purchase|place order|book now|checkout)\b", re.I)
PRICE = re.compile(r"\$\s?(\d{1,5}(?:\.\d{2})?)")

MAX_ACTIONS = int(os.getenv("ERRAND_MAX_ACTIONS", "60"))
RUN_TIMEOUT_S = int(os.getenv("ERRAND_RUN_TIMEOUT_S", "240"))
SPEND_CAP_USD = float(os.getenv("ERRAND_SPEND_CAP_USD", "0"))
LLM_CALL_BUDGET = int(os.getenv("ERRAND_LLM_CALL_BUDGET", "20"))

POLICY_HOOKS: list[Callable[[dict], None]] = []


class PolicyViolation(Exception):
    def __init__(self, decision: dict):
        super().__init__(f"{decision['rule']}: {decision['detail']}")
        self.decision = decision


def classify_task(task: str) -> str | None:
    t = (task or "").lower()
    if re.search(r"dmv|driver|licen[cs]e|licencia|\u0a32\u0a3e\u0a07\u0a38\u0a70\u0a38", t):
        return "dmv"
    if re.search(r"passport|pasaporte|\u0a2a\u0a3e\u0a38\u0a2a\u0a4b\u0a30\u0a1f", t):
        return "passport"
    if re.search(r"blood|lab|quest|sangre|an\u00e1lisis|analisis|laboratorio|\u0a16\u0a42\u0a28|\u0a1f\u0a48\u0a38\u0a1f", t):
        return "quest"
    return None


class Policy:
    def __init__(self, task_type: str, run_id: str, max_actions: int = MAX_ACTIONS, timeout_s: int = RUN_TIMEOUT_S,
                 spend_cap: float = SPEND_CAP_USD, llm_budget: int = LLM_CALL_BUDGET,
                 domains: list[str] | None = None):
        self.task_type, self.run_id = task_type, run_id
        self.max_actions, self.timeout_s, self.spend_cap, self.llm_budget = max_actions, timeout_s, spend_cap, llm_budget
        # quest/dmv/passport keep their fixed domains; a plan can only supply domains for open task types
        if task_type in ALLOWED_TASKS:
            self.domains = list(ALLOWED_TASKS[task_type]["domains"])
        else:
            self.domains = clean_domains(domains) if task_type in OPEN_TASKS else []
        self.t0 = time.time()
        self.actions = 0
        self.llm_calls = 0
        self.confirm_ok = False          # flipped only by the explicit user "yes" gate
        self.decisions: list[dict] = []

    def limits(self) -> dict:
        return {"task_allowlist": sorted([*ALLOWED_TASKS, *OPEN_TASKS]), "domains": self.domains, "max_actions": self.max_actions,
                "timeout_s": self.timeout_s, "spend_cap_usd": self.spend_cap, "llm_call_budget": self.llm_budget}

    def _emit(self, d: dict) -> dict:
        d.update({"run_id": self.run_id, "t_ms": int((time.time() - self.t0) * 1000)})
        self.decisions.append(d)
        for h in POLICY_HOOKS:
            try:
                h(d)
            except Exception:  # noqa: BLE001
                pass
        return d

    def decide(self, rule: str, ok: bool, detail: str = "", **extra) -> dict:
        return self._emit({"policy_decision": "allowed" if ok else "blocked", "rule": rule, "detail": detail, **extra})

    def check_task(self) -> dict:
        if self.task_type not in ALLOWED_TASKS and not (self.task_type in OPEN_TASKS and self.domains):
            return self.decide("task_allowlist", False, f"task type {self.task_type!r} not allowlisted")
        return self.decide("task_allowlist", True, self.task_type)

    def check(self, action: str, target: str = "", url: str | None = None, element_text: str = "",
              is_probe: bool = False) -> dict:
        """Call BEFORE executing an action. Returns decision; blocked => caller must not execute."""
        if action not in ALLOWED_ACTIONS:
            return self.decide("action_allowlist", False, f"action {action!r} not allowed", target=target)
        if not is_probe:
            if self.actions >= self.max_actions:
                raise PolicyViolation(self.decide("max_actions", False, f"{self.actions} >= {self.max_actions}"))
            if time.time() - self.t0 > self.timeout_s:
                raise PolicyViolation(self.decide("run_timeout", False, f"> {self.timeout_s}s"))
        if action == "goto" and url:
            host = (urlparse(url).hostname or "").lower()
            if DENIED_HOSTS.search(host) or not any(host == d or host.endswith("." + d) for d in self.domains):
                return self.decide("domain_allowlist", False, f"{host} not in {self.domains}", target=url)
        text = f"{target} {element_text}"
        if action in ("click", "check", "select_dropdown_option"):
            prices = [float(p) for p in PRICE.findall(text)]
            over = [p for p in prices if p > self.spend_cap]
            if over:
                amt = max(over)
                return self.decide("spend_cap", False, "priced option USD %g > cap USD %g" % (amt, self.spend_cap),
                                   amount=amt, cap=self.spend_cap, target=target)
            if COMMIT_WORDS.search(text) and not self.confirm_ok:
                return self.decide("confirm_gate", False, "irreversible commit needs the user's spoken/tapped yes",
                                   target=target)
        if not is_probe:
            self.actions += 1
        return self.decide("ok", True, "", target=target)

    def charge_llm(self, n: int = 1) -> None:
        self.llm_calls += n
        if self.llm_calls > self.llm_budget:
            raise PolicyViolation(self.decide("llm_budget", False, f"{self.llm_calls} > {self.llm_budget}"))
