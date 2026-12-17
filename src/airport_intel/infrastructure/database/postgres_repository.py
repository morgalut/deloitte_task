"""AnalyticsRepository on Postgres. Fact queries only see the ingests of the requested snapshot."""
from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import Engine, text

from airport_intel.application.ports import ServiceDepartures
from airport_intel.domain.airport import REGIONS, Airport
from airport_intel.domain.contracts import Evidence
from airport_intel.domain.errors import AnalysisError

IN_SNAPSHOT = "ingest_id IN (SELECT ingest_id FROM analytics.snapshot_ingest WHERE snapshot_id = :sid)"
# T-100 is downloaded per origin state ("AK-2025"); the other sources are not split by state.
FOR_STATE = "(source_id <> 'BTS_T100' OR starts_with(partition_key, :state || '-'))"
AIRPORT = "SELECT airport_id, code, name, city, state FROM core.airport"

# source_id -> (title, locator); {key} is the partition, e.g. "AK-2025".
SOURCES = {
    "BTS_T100": ("BTS T-100 Segment (All Carriers), {key}",
                 "Fields DEPARTURES_SCHEDULED, DEPARTURES_PERFORMED, SEATS, PASSENGERS, DISTANCE, CLASS; "
                 "filter ORIGIN_STATE_ABR and YEAR = {key}, all months"),
    "BTS_ONTIME": ("BTS On-Time Performance (Reporting Carrier), {key}",
                   "Fields DepDelay, DepDel15, ArrDelay, ArrDel15, Cancelled, Diverted; "
                   "filter Year-Month = {key}, by Origin and Dest"),
    "DATASF_PAX": ("DataSF Air Traffic Passenger Statistics, {key}",
                   "Monthly passenger_count by activity type; airport {key}"),
    "FAA_TAF": ("FAA Terminal Area Forecast {key}",
                "Annual values by airport (LOCID), fiscal year and scenario"),
}


class PostgresAnalyticsRepository:
    def __init__(self, engine: Engine):
        self._engine = engine

    def _rows(self, sql: str, **params):
        with self._engine.connect() as c:
            return c.execute(text(sql), params).all()

    def current_snapshot_id(self) -> UUID | None:
        rows = self._rows("SELECT snapshot_id FROM analytics.snapshot WHERE is_current")
        return rows[0][0] if rows else None

    def snapshot_status(self) -> dict | None:
        rows = self._rows("SELECT snapshot_id, created_at, coverage FROM analytics.snapshot WHERE is_current")
        return dict(rows[0]._mapping) if rows else None

    def list_airports(self, search: str | None = None, region: str | None = None) -> list[Airport]:
        where, params = ["true"], {}
        if search and search.strip():
            # strpos, not LIKE, so that % and _ typed by a user are ordinary characters.
            where.append("strpos(lower(concat_ws(' | ', code, name, city)), lower(:search)) > 0")
            params["search"] = search.strip()
        if region:
            states = {k.lower(): v for k, v in REGIONS.items()}.get(region.strip().lower())
            if states is None:
                raise AnalysisError(f"Unknown region '{region}'. Available: {', '.join(REGIONS)}.")
            where.append("state = ANY(:states)")
            params["states"] = list(states)
        return [Airport(*r) for r in
                self._rows(f"{AIRPORT} WHERE {' AND '.join(where)} ORDER BY code", **params)]

    def get_airport(self, code: str) -> Airport | None:
        rows = self._rows(f"{AIRPORT} WHERE code = :code", code=code.strip().upper())
        return Airport(*rows[0]) if rows else None

    def covered_months(self, snapshot_id: UUID, source_id: str, airport_id: int, start: date,
                       end_exclusive: date) -> int:
        """Months covered by the loaded files, not months with traffic: a seasonal airport has empty months.

        First/last period is enough because ingest rejects a T-100 year without all 12 months.
        """
        return self._rows(f"""
            SELECT count(DISTINCT m) FROM raw.ingest_run
            JOIN core.airport a ON a.airport_id = :airport_id
            CROSS JOIN LATERAL generate_series(date_trunc('month', CAST(first_period AS timestamp)),
                                               CAST(last_period AS timestamp), interval '1 month') m
            WHERE {IN_SNAPSHOT} AND source_id = :source AND {FOR_STATE.replace(':state', 'a.state')}
              AND (source_id <> 'DATASF_PAX' OR split_part(partition_key, '@', 1) = a.code)
              AND m >= :start AND m < :end""",
                          sid=snapshot_id, source=source_id, airport_id=airport_id, start=start,
                          end=end_exclusive)[0][0]

    def departures_by_service(self, snapshot_id: UUID, airport_id: int, start: date, end_exclusive: date,
                              threshold_miles: int) -> list[ServiceDepartures]:
        rows = self._rows(f"""
            SELECT class, seats > 0, sum(departures_performed),
                   coalesce(sum(departures_performed) FILTER (WHERE distance_miles >= :threshold), 0),
                   coalesce(sum(departures_performed) FILTER (WHERE distance_miles IS NULL), 0)
            FROM core.flight_segment_month
            WHERE {IN_SNAPSHOT} AND origin_id = :airport_id AND month >= :start AND month < :end
            GROUP BY 1, 2 ORDER BY 1, 2""",
                          sid=snapshot_id, airport_id=airport_id, start=start, end=end_exclusive,
                          threshold=threshold_miles)
        return [ServiceDepartures(cls, seats, *map(int, counts)) for cls, seats, *counts in rows]

    def evidence(self, snapshot_id: UUID, source_id: str, state: str, start: date,
                 end_exclusive: date) -> list[Evidence]:
        rows = self._rows(f"""
            SELECT split_part(partition_key, '@', 1) AS key, source_url, left(sha256, 12), retrieved_at
            FROM raw.ingest_run
            WHERE {IN_SNAPSHOT} AND source_id = :source AND {FOR_STATE}
              AND (first_period IS NULL OR (first_period < :end AND last_period >= :start))
            ORDER BY key""", sid=snapshot_id, source=source_id, state=state, start=start, end=end_exclusive)
        title, locator = SOURCES.get(source_id, (f"{source_id} {{key}}", "Partition {key}"))
        return [Evidence(id=f"{source_id}:{key}", source_id=source_id, title=title.format(key=key),
                         source_url=url, dataset_version=sha, retrieved_at=at.isoformat(),
                         locator=locator.format(key=key)) for key, url, sha, at in rows]
