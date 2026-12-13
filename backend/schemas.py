from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator


class ChoreType(StrEnum):
    PAY_BILL = "pay_bill"
    CANCEL_MEMBERSHIP = "cancel_membership"
    DISPUTE_CHARGE = "dispute_charge"
    BOOK_APPOINTMENT = "book_appointment"


class TaskIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: ChoreType
    language: Literal["pa"] = "pa"
    transcript: str = Field(min_length=1, max_length=4000)
    summary_pa: str = Field(min_length=1, max_length=1200)
    target: str = Field(min_length=1, max_length=200)
    site_url: AnyHttpUrl
    constraints: list[str] = Field(default_factory=list, max_length=12)
    max_payment_usd: Decimal | None = Field(default=None, gt=0, decimal_places=2)
    expected_amount_usd: Decimal | None = Field(default=None, gt=0, decimal_places=2)

    @field_validator("transcript", "summary_pa", "target")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Text must not be blank")
        return value

    @field_validator("constraints")
    @classmethod
    def trim_constraints(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]


class CreateRunResponse(BaseModel):
    run_id: UUID
    status: Literal["awaiting_confirmation"]
    intent: TaskIntent
    policy: dict[str, str | bool | None]


class ExecuteRunRequest(BaseModel):
    confirmed: bool


class RunStatus(BaseModel):
    run_id: UUID
    status: Literal["awaiting_confirmation", "queued", "running", "completed", "blocked", "failed"]
    progress: list[str]
    result: dict[str, object] | None = None
    error: str | None = None
    trace_id: str | None = None
    updated_at: datetime
