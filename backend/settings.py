from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    notte_api_key: str
    traceroot_api_key: str
    traceroot_host_url: str
    openai_model: str
    smol_target: str
    browser_allowed_hosts: frozenset[str]
    hard_payment_cap_usd: Decimal
    max_browser_actions: int
    max_model_turns: int
    max_output_tokens: int
    max_run_seconds: int
    max_page_text_chars: int
    cors_origins: tuple[str, ...]

    @classmethod
    def from_env(cls) -> Settings:
        # The ignored file holds the hackathon keys. Real deployments can use normal env vars.
        load_dotenv(Path.cwd() / ".env.smoke-test", override=False)

        try:
            hard_cap = Decimal(os.getenv("HARD_PAYMENT_CAP_USD", "25.00"))
        except InvalidOperation as exc:
            raise ValueError("HARD_PAYMENT_CAP_USD must be a number") from exc
        if not hard_cap.is_finite() or hard_cap <= 0:
            raise ValueError("HARD_PAYMENT_CAP_USD must be greater than zero")

        hosts = frozenset(
            host.strip().lower().rstrip(".")
            for host in os.getenv("BROWSER_ALLOWED_HOSTS", "").split(",")
            if host.strip()
        )
        origins = tuple(
            origin.strip().rstrip("/")
            for origin in os.getenv(
                "CORS_ORIGINS", "http://localhost:3000,http://localhost:5173"
            ).split(",")
            if origin.strip()
        )
        target = os.getenv("SMOL_TARGET", "local").strip().lower()
        if target not in {"local", "cloud"}:
            raise ValueError("SMOL_TARGET must be 'local' or 'cloud'")

        return cls(
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            notte_api_key=os.getenv("NOTTE_API_KEY", "").strip(),
            traceroot_api_key=os.getenv("TRACEROOT_API_KEY", "").strip(),
            traceroot_host_url=os.getenv(
                "TRACEROOT_HOST_URL", "https://app.traceroot.ai"
            ).strip().rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-6.1-terra").strip(),
            smol_target=target,
            browser_allowed_hosts=hosts,
            hard_payment_cap_usd=hard_cap,
            max_browser_actions=_positive_int("MAX_BROWSER_ACTIONS", 10),
            max_model_turns=_positive_int("MAX_MODEL_TURNS", 8),
            max_output_tokens=_positive_int("MAX_OUTPUT_TOKENS", 800),
            max_run_seconds=_positive_int("MAX_RUN_SECONDS", 240),
            max_page_text_chars=_positive_int("MAX_PAGE_TEXT_CHARS", 6000),
            cors_origins=origins,
        )

    def missing_credentials(self) -> list[str]:
        missing = []
        for key, value in (
            ("OPENAI_API_KEY", self.openai_api_key),
            ("NOTTE_API_KEY", self.notte_api_key),
            ("TRACEROOT_API_KEY", self.traceroot_api_key),
        ):
            if not value:
                missing.append(key)
        return missing


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be at least 1")
    return value
