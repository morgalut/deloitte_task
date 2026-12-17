"""Typed contracts shared by every layer. No infrastructure, web or LLM imports here."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ServiceScope = Literal["scheduled_pax", "all_reported", "scheduled_cargo", "pax_and_charter"]
Direction = Literal["outbound", "inbound", "both"]
MetricState = Literal["observed", "estimated", "forecast", "scenario", "missing"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class AnalysisScope(Contract):
    airport_ids: list[int] = Field(min_length=1)
    region: str | None = None
    start: date
    end_exclusive: date
    service_scope: ServiceScope = "scheduled_pax"
    direction: Direction = "outbound"
    snapshot_id: UUID
    definition_version: str = "kpi-v1"

    @model_validator(mode="after")
    def _period(self) -> AnalysisScope:
        if self.end_exclusive <= self.start:
            raise ValueError("end_exclusive must be after start")
        return self


class MetricValue(Contract):
    metric_id: str
    value: Decimal | None
    unit: str
    numerator: Decimal | None = None
    denominator: Decimal | None = None
    state: MetricState
    evidence_ids: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)

    @field_validator("value", "numerator", "denominator")
    @classmethod
    def _finite(cls, v: Decimal | None) -> Decimal | None:
        if v is not None and not v.is_finite():
            raise ValueError("value must be finite")
        return v

    @model_validator(mode="after")
    def _missing_is_not_zero(self) -> MetricValue:
        if (self.value is None) != (self.state == "missing"):
            raise ValueError("state must be 'missing' exactly when value is null")
        return self


class FactStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    CONFLICT = "conflict"


class FactRecord(Contract):
    airport_code: str
    metric_id: str
    value: Decimal | None
    lower: Decimal | None = None
    upper: Decimal | None = None
    unit: str
    condition: dict[str, Any]
    period_basis: str
    valid_from: date | None = None
    valid_to: date | None = None
    source_id: str
    source_url: str
    locator: str
    excerpt: str = Field(min_length=10)
    extraction_version: str
    status: FactStatus


class Evidence(Contract):
    id: str
    source_id: str
    title: str
    source_url: str
    dataset_version: str
    retrieved_at: str
    locator: str
