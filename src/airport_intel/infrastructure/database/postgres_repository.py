"""AnalyticsRepository on Postgres. Fact queries only see the ingests of the requested snapshot."""
from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from psycopg.errors import QueryCanceled
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from airport_intel.application.ports import Punctuality, ServiceDepartures, Traffic
from airport_intel.application.query import QuerySpec
from airport_intel.domain.airport import REGIONS, Airport
from airport_intel.domain.contracts import Evidence, FactRecord
from airport_intel.domain.errors import AnalysisError
from airport_intel.domain.metrics import DelayTotals, Movement
from airport_intel.infrastructure.database.query_compiler import compile_query

IN_SNAPSHOT = "ingest_id IN (SELECT ingest_id FROM analytics.snapshot_ingest WHERE snapshot_id = :sid)"
# T-100 is downloaded per origin state ("AK-2025"). Other files cover every state, unless the load kept only some
# and named them after the parser version ("2025-01@p2@AK+CA"). Loads before p2 did not record that.
FOR_STATE = """(CASE WHEN source_id = 'BTS_T100' THEN starts_with(partition_key, :state || '-')
                     ELSE split_part(partition_key, '@', 3) = ''
                          OR :state = ANY(string_to_array(split_part(partition_key, '@', 3), '+')) END)"""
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
    def __init__(self, engine: Engine, query_engine: Engine | None = None):
        """query_engine connects as airport_query; without it run_query refuses rather than use a wider role."""
        self._engine, self._query_engine = engine, query_engine

    def _rows(self, sql: str, **params):
        with self._engine.connect() as c:
            return c.execute(text(sql), params).all()

    def current_snapshot_id(self) -> UUID | None:
        rows = self._rows("SELECT snapshot_id FROM analytics.snapshot WHERE is_current")
        return rows[0][0] if rows else None

    def snapshot_status(self, snapshot_id: UUID | None = None) -> dict | None:
        where = "snapshot_id = :sid" if snapshot_id is not None else "is_current"
        rows = self._rows(f"SELECT snapshot_id, created_at, coverage FROM analytics.snapshot WHERE {where}",
                          **({"sid": snapshot_id} if snapshot_id is not None else {}))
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

    def monthly_traffic(self, snapshot_id: UUID, airport_ids: list[int], start: date,
                        end_exclusive: date) -> list[Traffic]:
        # DATA_SOURCE: first letter D/I = domestic/international, second U/F = US/foreign carrier.
        us = "FILTER (WHERE data_source IN ('DU', 'IU'))"
        rows = self._rows(f"""
            SELECT origin_id, month, sum(passengers), sum(seats), sum(departures_performed),
                   coalesce(sum(departures_scheduled) {us}, 0), coalesce(sum(departures_performed) {us}, 0),
                   coalesce(sum(departures_performed) FILTER (WHERE data_source IN ('DF', 'IF')), 0)
            FROM core.flight_segment_month
            WHERE {IN_SNAPSHOT} AND origin_id = ANY(:ids) AND month >= :start AND month < :end
              AND class = 'F' AND seats > 0
            GROUP BY 1, 2 ORDER BY 1, 2""",
                          sid=snapshot_id, ids=airport_ids, start=start, end=end_exclusive)
        return [Traffic(aid, month, *map(int, sums)) for aid, month, *sums in rows]

    def punctuality(self, snapshot_id: UUID, airport_ids: list[int], start: date, end_exclusive: date,
                    movement: Movement) -> dict[int, Punctuality]:
        side, p = ("origin_id", "dep") if movement == "departure" else ("dest_id", "arr")
        rows = self._rows(f"""
            -- reported and cancelled give the cancellation rate; ok marks the flights a delay rate counts.
            SELECT airport_id, count(*), count(*) FILTER (WHERE cancelled),
                   count(*) FILTER (WHERE ok), coalesce(sum(flag) FILTER (WHERE ok), 0),
                   sum(greatest(delay, 0)) FILTER (WHERE ok), sum(delay) FILTER (WHERE ok AND flag = 1)
            FROM (SELECT {side} AS airport_id, cancelled, {p}_del15 AS flag,
                         {p}_delay::numeric AS delay,
                         NOT cancelled AND NOT diverted AND {p}_del15 IS NOT NULL AS ok
                  FROM core.flight_ontime
                  WHERE {IN_SNAPSHOT} AND {side} = ANY(:ids)
                    AND flight_date >= :start AND flight_date < :end) f
            GROUP BY 1""", sid=snapshot_id, ids=airport_ids, start=start, end=end_exclusive)
        return {r[0]: Punctuality(r[0], r[1], r[2], DelayTotals(r[3], int(r[4]), r[5], r[6]))
                for r in rows}

    def delay_minutes_by_cause(self, snapshot_id: UUID, airport_id: int, start: date,
                               end_exclusive: date) -> dict[str, int]:
        causes = ("carrier", "weather", "nas", "security", "late_aircraft")
        row = self._rows(f"""
            SELECT {", ".join(f"sum({c}_delay::numeric)" for c in causes)} FROM core.flight_ontime
            WHERE {IN_SNAPSHOT} AND dest_id = :aid AND flight_date >= :start AND flight_date < :end
              AND NOT cancelled AND NOT diverted AND arr_del15 = 1""",
                         sid=snapshot_id, aid=airport_id, start=start, end=end_exclusive)[0]
        return {c: int(v) for c, v in zip(causes, row, strict=True) if v is not None}

    def cancellations_by_reason(self, snapshot_id: UUID, airport_id: int, start: date,
                                end_exclusive: date) -> dict[str, int]:
        return {code or "unknown": n for code, n in self._rows(f"""
            SELECT cancellation_code, count(*) FROM core.flight_ontime
            WHERE {IN_SNAPSHOT} AND origin_id = :aid AND flight_date >= :start AND flight_date < :end
              AND cancelled GROUP BY 1 ORDER BY 2 DESC, 1""",
                          sid=snapshot_id, aid=airport_id, start=start, end=end_exclusive)}

    def official_enplanements(self, snapshot_id: UUID, codes: list[str],
                              fiscal_years: list[int]) -> dict[tuple[str, int], int]:
        return {(code, fy): v for code, fy, v in self._rows(f"""
            SELECT airport_code, fiscal_year, value FROM core.airport_forecast_annual
            WHERE {IN_SNAPSHOT} AND metric = 'enplanements' AND airport_code = ANY(:codes)
              AND fiscal_year = ANY(:years)""", sid=snapshot_id, codes=codes, years=fiscal_years)}

    def verified_facts(self, airport_code: str) -> list[FactRecord]:
        return [FactRecord.model_validate(r) for (r,) in self._rows(
            """SELECT record FROM knowledge.fact
               WHERE status = 'verified' AND record->>'airport_code' = :code ORDER BY fact_id""",
            code=airport_code)]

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

    def monthly_passengers(self, snapshot_id: UUID, airport_code: str,
                           activity: str = "enplaned") -> list[tuple[date, int]]:
        """DataSF monthly passengers, oldest first. If two ingests of a snapshot overlap, the newest wins."""
        return [(m, int(v)) for m, v in self._rows(f"""
            SELECT DISTINCT ON (p.month) p.month, p.passenger_count
            FROM core.airport_passenger_month p JOIN raw.ingest_run r USING (ingest_id)
            WHERE p.{IN_SNAPSHOT} AND p.airport_code = :code AND p.activity = :activity
            ORDER BY p.month, r.retrieved_at DESC""",
            sid=snapshot_id, code=airport_code.strip().upper(), activity=activity)]

    def latest_forecast(self, snapshot_id: UUID, airport_code: str, measure: str) -> dict | None:
        """The newest published forecast for the snapshot with its points and backtest metrics, or None."""
        runs = self._rows("""
            SELECT forecast_id, snapshot_id, airport_code, measure, champion_model_id, train_start, train_end,
                   horizon, created_at, code_version, config, choice_reason, status
            FROM forecast.run
            WHERE snapshot_id = :sid AND airport_code = :code AND measure = :measure AND status = 'published'
            ORDER BY created_at DESC LIMIT 1""", sid=snapshot_id, code=airport_code.strip().upper(),
                          measure=measure)
        if not runs:
            return None
        run = dict(runs[0]._mapping)
        fid = run["forecast_id"]
        points: dict[str, list[dict]] = {}
        for model_id, month, value, lower, upper in self._rows(
                "SELECT model_id, month, value, lower, upper FROM forecast.point WHERE forecast_id = :fid "
                "ORDER BY model_id, month", fid=fid):
            points.setdefault(model_id, []).append(
                {"month": month, "value": value, "lower": lower, "upper": upper})
        backtest = {model_id: metrics for model_id, metrics in self._rows(
            "SELECT model_id, metrics FROM forecast.backtest WHERE forecast_id = :fid ORDER BY model_id",
            fid=fid)}
        return {**run, "points": points, "backtest": backtest}

    def run_query(self, snapshot_id: UUID, spec: QuerySpec) -> list[dict[str, Any]]:
        if self._query_engine is None:
            raise RuntimeError("structured queries need the airport_query connection")
        sql, params = compile_query(spec, snapshot_id)
        try:
            with self._query_engine.connect() as c:
                rows = c.execute(text(sql), params).mappings().all()
        except DBAPIError as e:
            if isinstance(e.orig, QueryCanceled):
                raise AnalysisError("This table took too long to calculate. Ask for a shorter period or fewer "
                                    "airports.") from e
            raise
        # Postgres returns sums and ratios as Decimal.
        convert = {m: int if spec.subject.metrics[m].kind == "count" else float for m in spec.columns}
        return [{k: convert[k](v) if k in convert and v is not None else v for k, v in r.items()} for r in rows]
