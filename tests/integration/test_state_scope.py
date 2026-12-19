"""A monthly file loaded for some states does not count as coverage, or evidence, for the others."""
from datetime import date
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import create_engine, text

from airport_intel.application.periods import check_months
from airport_intel.config import Settings
from airport_intel.domain.errors import PeriodNotCovered
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository

pytestmark = pytest.mark.db
START, END = date(1991, 1, 1), date(1991, 2, 1)


class OneTransaction:
    """Lets the repository see uncommitted rows, so the test leaves nothing behind."""

    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("key,covered", [("1991-01@p2@CA+VT", {"CA"}), ("1991-01@p2@AK+CA", {"AK", "CA"}),
                                         ("1991-01@p1", {"AK", "CA"})])
def test_on_time_coverage_is_per_state(dsn, snapshot, key, covered):
    engine = create_engine(Settings().database_url)
    with engine.connect() as c:
        sid, iid = uuid4(), uuid4()
        c.execute(text("INSERT INTO analytics.snapshot (snapshot_id, manifest_hash, coverage, is_current) "
                       "VALUES (:s, :h, '{}', false)"), {"s": sid, "h": str(sid)})
        columns = [r[0] for r in c.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'raw' "
            "AND table_name = 'ingest_run' AND is_generated = 'NEVER' ORDER BY ordinal_position"))]
        new = {"ingest_id": ":i", "partition_key": ":k", "first_period": "'1991-01-01'",
               "last_period": "'1991-01-31'"}
        c.execute(text(f"INSERT INTO raw.ingest_run ({', '.join(columns)}) "
                       f"SELECT {', '.join(new.get(x, x) for x in columns)} FROM raw.ingest_run "
                       "WHERE source_id = 'BTS_ONTIME' LIMIT 1"), {"i": iid, "k": key})
        c.execute(text("INSERT INTO analytics.snapshot_ingest (snapshot_id, ingest_id) VALUES (:s, :i)"),
                  {"s": sid, "i": iid})
        repo = PostgresAnalyticsRepository(OneTransaction(c))
        for code, state in (("ANC", "AK"), ("LAX", "CA")):
            airport = repo.get_airport(code)
            assert bool(repo.evidence(sid, "BTS_ONTIME", state, START, END)) == (state in covered)
            if state in covered:
                check_months(repo, sid, "BTS_ONTIME", airport, START, END)
            else:
                with pytest.raises(PeriodNotCovered, match="covers 0 of the 1 months"):
                    check_months(repo, sid, "BTS_ONTIME", airport, START, END)
        c.rollback()
    with psycopg.connect(dsn) as check:
        assert not check.execute("SELECT 1 FROM analytics.snapshot WHERE snapshot_id = %s", (sid,)).fetchone()
