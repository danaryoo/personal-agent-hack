from __future__ import annotations

import re
from decimal import Decimal
from urllib.parse import urlparse

from .schemas import ChoreType, TaskIntent
from .settings import Settings


COMMIT_WORDS = re.compile(
    r"\b(pay|submit|confirm|cancel|file|dispute|book|reserve|schedule|place order)\b",
    re.IGNORECASE,
)
MONEY_RE = re.compile(
    r"(?:\$\s*|USD\s*)(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
    r"|\b(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)\s*USD\b",
    re.IGNORECASE,
)


class PolicyViolation(ValueError):
    pass


def validate_intent(intent: TaskIntent, settings: Settings) -> dict[str, str | bool | None]:
    if not settings.browser_allowed_hosts:
        raise PolicyViolation("Set BROWSER_ALLOWED_HOSTS before creating a browser task.")

    parsed = urlparse(str(intent.site_url))
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https":
        raise PolicyViolation("The demo site must use HTTPS.")
    if hostname not in settings.browser_allowed_hosts:
        raise PolicyViolation("The requested site is outside the configured demo allowlist.")

    if intent.task_type == ChoreType.PAY_BILL:
        if intent.max_payment_usd is None:
            raise PolicyViolation("A maximum payment amount is required for bill payment.")
        if intent.max_payment_usd > settings.hard_payment_cap_usd:
            raise PolicyViolation(
                f"The requested cap exceeds the hard limit of ${settings.hard_payment_cap_usd:.2f}."
            )
        if (
            intent.expected_amount_usd is not None
            and intent.expected_amount_usd > intent.max_payment_usd
        ):
            raise PolicyViolation("The expected bill amount exceeds the requested payment cap.")
        effective_cap = min(intent.max_payment_usd, settings.hard_payment_cap_usd)
    else:
        if intent.max_payment_usd is not None or intent.expected_amount_usd is not None:
            raise PolicyViolation("Payment amounts are only accepted for the pay_bill chore.")
        effective_cap = Decimal("0.00")

    return {
        "allowed": True,
        "site_host": hostname,
        "hard_payment_cap_usd": f"{settings.hard_payment_cap_usd:.2f}",
        "effective_payment_cap_usd": f"{effective_cap:.2f}",
        "requires_user_confirmation": True,
    }


def is_commit_candidate(label: str) -> bool:
    return bool(COMMIT_WORDS.search(label))


def page_amounts(text: str) -> list[Decimal]:
    amounts: list[Decimal] = []
    for match in MONEY_RE.finditer(text):
        raw = match.group(1) or match.group(2)
        if not raw:
            continue
        try:
            amounts.append(Decimal(raw.replace(",", "")))
        except Exception:
            continue
    return amounts


def check_payment_page(text: str, intent: TaskIntent, settings: Settings) -> None:
    cap = min(intent.max_payment_usd or Decimal("0.00"), settings.hard_payment_cap_usd)
    amounts = page_amounts(text)
    if not amounts:
        raise PolicyViolation("Could not verify a payment amount on the current page; stopped before submitting.")
    if any(amount > cap for amount in amounts):
        raise PolicyViolation("The current page shows an amount above the hard payment cap.")
    if intent.expected_amount_usd is not None and intent.expected_amount_usd not in amounts:
        raise PolicyViolation("The current page does not show the expected bill amount.")


def action_target_host(action: dict[str, object]) -> str | None:
    if action.get("type") != "goto":
        return None
    url = str(action.get("url", ""))
    return (urlparse(url).hostname or "").lower().rstrip(".")
