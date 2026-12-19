"""Interfaces the application needs. Infrastructure implements them."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from pydantic import BaseModel

from airport_intel.domain.airport import Airport
from airport_intel.domain.contracts import Evidence, FactRecord
from airport_intel.domain.metrics import DelayTotals, Movement

if TYPE_CHECKING:
    from airport_intel.application.query import QuerySpec


@dataclass(frozen=True)
class ServiceDepartures:
    """Outbound performed departures for one airport, one row per (service class, has seats)."""

    service_class: str  # BTS CLASS: F, G, L or P
    has_seats: bool
    departures: int
    long_haul: int  # distance >= threshold
    unknown_distance: int  # departures on rows without a distance; not in long_haul


@dataclass(frozen=True)
class Traffic:
    """Outbound scheduled passenger service (class F with seats) of one airport in one month."""

    airport_id: int
    month: date
    passengers: int
    seats: int
    performed: int
    # US carriers only: foreign carriers file no scheduled departures (always 0) in T-100.
    us_scheduled: int
    us_performed: int
    foreign_performed: int


@dataclass(frozen=True)
class Punctuality:
    """On-Time records of US reporting carriers, domestic flights."""

    airport_id: int
    reported: int
    cancelled: int
    delays: DelayTotals


class AnalyticsRepository(Protocol):
    def current_snapshot_id(self) -> UUID | None: ...
    def snapshot_status(self, snapshot_id: UUID | None = None) -> dict | None: ...
    def list_airports(self, search: str | None = None, region: str | None = None) -> list[Airport]: ...
    def get_airport(self, code: str) -> Airport | None: ...
    def covered_months(self, snapshot_id: UUID, source_id: str, airport_id: int, start: date,
                       end_exclusive: date) -> int: ...
    def departures_by_service(self, snapshot_id: UUID, airport_id: int, start: date, end_exclusive: date,
                              threshold_miles: int) -> list[ServiceDepartures]: ...
    def monthly_traffic(self, snapshot_id: UUID, airport_ids: list[int], start: date,
                        end_exclusive: date) -> list[Traffic]: ...
    def punctuality(self, snapshot_id: UUID, airport_ids: list[int], start: date, end_exclusive: date,
                    movement: Movement) -> dict[int, Punctuality]: ...
    def delay_minutes_by_cause(self, snapshot_id: UUID, airport_id: int, start: date,
                               end_exclusive: date) -> dict[str, int]: ...
    def cancellations_by_reason(self, snapshot_id: UUID, airport_id: int, start: date,
                                end_exclusive: date) -> dict[str, int]: ...
    def official_enplanements(self, snapshot_id: UUID, codes: list[str],
                              fiscal_years: list[int]) -> dict[tuple[str, int], int]: ...
    def verified_facts(self, airport_code: str) -> list[FactRecord]: ...
    def evidence(self, snapshot_id: UUID, source_id: str, state: str, start: date,
                 end_exclusive: date) -> list[Evidence]: ...
    def monthly_passengers(self, snapshot_id: UUID, airport_code: str,
                           activity: str = "enplaned") -> list[tuple[date, int]]: ...
    # Keys: the forecast.run columns, plus points {model_id: [{month, value, lower, upper}]} and
    # backtest {model_id: metrics}. Only status 'published'; None when nothing is published.
    def latest_forecast(self, snapshot_id: UUID, airport_code: str, measure: str) -> dict | None: ...
    # One dict per row, keyed by dimension and spec.columns, in the spec's order with missing values last.
    # At most limit + 1 rows: the extra one means rows were cut off. Months are dates, counts int, rest float.
    def run_query(self, snapshot_id: UUID, spec: QuerySpec) -> list[dict[str, Any]]: ...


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
