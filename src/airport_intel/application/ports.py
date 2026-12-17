"""Interfaces the application needs. Infrastructure implements them."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel

from airport_intel.domain.airport import Airport
from airport_intel.domain.contracts import Evidence


@dataclass(frozen=True)
class ServiceDepartures:
    """Outbound performed departures for one airport, one row per (service class, has seats)."""

    service_class: str  # BTS CLASS: F, G, L or P
    has_seats: bool
    departures: int
    long_haul: int  # distance >= threshold
    unknown_distance: int  # departures on rows without a distance; not in long_haul


class AnalyticsRepository(Protocol):
    def current_snapshot_id(self) -> UUID | None: ...
    def snapshot_status(self) -> dict | None: ...
    def list_airports(self, search: str | None = None, region: str | None = None) -> list[Airport]: ...
    def get_airport(self, code: str) -> Airport | None: ...
    def covered_months(self, snapshot_id: UUID, source_id: str, airport_id: int, start: date,
                       end_exclusive: date) -> int: ...
    def departures_by_service(self, snapshot_id: UUID, airport_id: int, start: date, end_exclusive: date,
                              threshold_miles: int) -> list[ServiceDepartures]: ...
    def evidence(self, snapshot_id: UUID, source_id: str, state: str, start: date,
                 end_exclusive: date) -> list[Evidence]: ...


@dataclass(frozen=True)
class LLMReply[T: BaseModel]:
    value: T
    input_tokens: int | None  # None means the provider did not report it
    output_tokens: int | None


class LLMError(Exception):
    """A failed model call. `reason` is a short safe code; provider messages never travel in it."""

    def __init__(self, reason: str, *, retryable: bool = False, input_tokens: int | None = None,
                 output_tokens: int | None = None):
        super().__init__(reason)
        self.reason, self.retryable = reason, retryable
        self.input_tokens, self.output_tokens = input_tokens, output_tokens


class LLMProvider(Protocol):
    model: str

    def generate[T: BaseModel](self, *, system: str, prompt: str, schema: type[T], max_output_tokens: int,
                               timeout_s: float) -> LLMReply[T]: ...
