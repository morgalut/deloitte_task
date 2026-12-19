"""Real ingested data against figures measured independently before the app existed (design section 16)."""
import psycopg
import pytest

from airport_intel.config import Settings
from airport_intel.infrastructure.database.ingest import PARSER_VERSION, run
from airport_intel.infrastructure.providers.bts import STATE_NAMES
from airport_intel.infrastructure.providers.http import RawStore

pytestmark = pytest.mark.snapshot
CURRENT = "ingest_id IN (SELECT ingest_id FROM analytics.snapshot_ingest WHERE snapshot_id = %s)"


def test_anc_segments(dsn, snapshot):
    with psycopg.connect(dsn) as c:
        row = c.execute(f"""SELECT count(*), sum(departures_performed),
              sum(departures_performed) FILTER (WHERE distance_miles >= 3000)
            FROM core.flight_segment_month WHERE {CURRENT} AND origin='ANC' AND month >= '2025-01-01'""",
                        (snapshot,)).fetchone()
    assert tuple(map(int, row)) == (5720, 88001, 27305)


def test_sfo_annual_enplanements(dsn, snapshot):
    with psycopg.connect(dsn) as c:
        rows = c.execute(f"""SELECT extract(year FROM month)::int, sum(passenger_count)::bigint
            FROM core.airport_passenger_month
            WHERE {CURRENT} AND activity='enplaned' AND month < '2026-01-01' GROUP BY 1 ORDER BY 1""",
                         (snapshot,)).fetchall()
    assert dict(rows) == {2018: 28736291, 2019: 28665071, 2020: 8180718, 2021: 12162180,
                          2022: 21047572, 2023: 24992086, 2024: 26054586, 2025: 27250806}


def test_segment_grain_is_unique(dsn, snapshot):
    with psycopg.connect(dsn) as c:
        dup = c.execute(f"""SELECT count(*) FROM (SELECT 1 FROM core.flight_segment_month WHERE {CURRENT}
            GROUP BY month, origin_id, dest_id, carrier, carrier_entity, region, aircraft_type,
                     aircraft_config, class, data_source HAVING count(*) > 1) d""", (snapshot,)).fetchone()[0]
    assert dup == 0


def test_ingesting_again_changes_nothing(dsn, snapshot):
    store = RawStore(Settings().raw_dir)
    if not store.latest("BTS_T100", "AK-2025"):
        pytest.skip("raw files are not cached on this machine")
    # run() publishes. If this loader has not produced the current snapshot, it would replace it with a new one.
    with psycopg.connect(dsn) as c:
        old = c.execute("""SELECT count(*) FROM raw.ingest_run JOIN analytics.snapshot_ingest USING (ingest_id)
            WHERE snapshot_id = %s AND split_part(partition_key, '@', 2) <> %s""",
                        (snapshot, PARSER_VERSION)).fetchone()[0]
    if old:
        pytest.skip("the current snapshot is from an older loader: run `uv run python -m scripts.ingest`")
    sid, created, loads = run(dsn, store, list(STATE_NAMES), 2025, range(1, 13), False, log=lambda m: None)
    assert (str(sid), created) == (snapshot, False)
    assert all(x.reused for x in loads)
