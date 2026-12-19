"""Approved views for structured queries, and a login role that can read them and nothing else (design 10.2).

The views run with their owner's rights, so airport_query needs no access to the tables behind them. Its own
defaults are read-only transactions and a 3 second statement timeout. The password comes from
AIRPORT_QUERY_PASSWORD (default airport_query_dev) and is reset on every upgrade.
"""
import os

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

ROLE = "airport_query"
VIEWS = ("airport_monthly", "route_monthly", "delay_monthly")

# The same populations as application/long_haul.py. A flight row is in every scope that includes it, so a query
# must always filter on one service_scope.
SCOPES = """(VALUES ('scheduled_pax', f.class = 'F' AND f.seats > 0),
                    ('scheduled_cargo', f.class = 'G'),
                    ('pax_and_charter', f.class IN ('F', 'L') AND f.seats > 0),
                    ('all_reported', true)) AS s(service_scope, included)"""


def _traffic(name: str, extra: str) -> str:
    return f"""
        CREATE VIEW analytics.{name} AS
        SELECT si.snapshot_id, f.month, f.origin AS airport_code, f.origin_state AS state, s.service_scope{extra},
               sum(f.passengers) AS passengers, sum(f.seats) AS seats, sum(f.departures_performed) AS departures
        FROM core.flight_segment_month f
        JOIN analytics.snapshot_ingest si USING (ingest_id)
        CROSS JOIN LATERAL {SCOPES}
        WHERE s.included
        GROUP BY si.snapshot_id, f.month, f.origin, f.origin_state, s.service_scope{extra.replace(
            ' AS destination_code', '').replace(' AS destination_country', '')}"""


def _movement(movement: str, side: str, prefix: str) -> str:
    ok = f"NOT f.cancelled AND NOT f.diverted AND f.{prefix}_del15 IS NOT NULL"
    return f"""
        SELECT si.snapshot_id, date_trunc('month', f.flight_date)::date AS month, a.code AS airport_code, a.state,
               '{movement}'::text AS movement, count(*) AS reported, count(*) FILTER (WHERE f.cancelled) AS cancelled,
               count(*) FILTER (WHERE {ok}) AS eligible,
               coalesce(sum(f.{prefix}_del15) FILTER (WHERE {ok}), 0) AS delayed,
               sum(greatest(f.{prefix}_delay, 0)::numeric) FILTER (WHERE {ok}) AS late_minutes
        FROM core.flight_ontime f
        JOIN analytics.snapshot_ingest si USING (ingest_id)
        JOIN core.airport a ON a.airport_id = f.{side}  -- only airports whose own state is loaded
        GROUP BY 1, 2, 3, 4"""


def upgrade() -> None:
    op.execute(_traffic("airport_monthly", ""))
    op.execute(_traffic("route_monthly", ", f.dest AS destination_code, f.dest_country AS destination_country"))
    op.execute(f"CREATE VIEW analytics.delay_monthly AS {_movement('departure', 'origin_id', 'dep')} UNION ALL "
               f"{_movement('arrival', 'dest_id', 'arr')}")

    password = "'" + os.environ.get("AIRPORT_QUERY_PASSWORD", "airport_query_dev").replace("'", "''") + "'"
    exists = op.get_bind().execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": ROLE}).scalar()
    op.execute(f"{'ALTER' if exists else 'CREATE'} ROLE {ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
               f"NOREPLICATION NOBYPASSRLS PASSWORD {password}")
    op.execute(f"ALTER ROLE {ROLE} SET default_transaction_read_only = on")
    op.execute(f"ALTER ROLE {ROLE} SET statement_timeout = '3s'")
    op.execute(f"ALTER ROLE {ROLE} SET search_path = analytics")
    op.execute(f"DO $$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %I TO {ROLE}', current_database()); END $$")
    op.execute(f"GRANT USAGE ON SCHEMA analytics TO {ROLE}")
    for view in VIEWS:
        op.execute(f"GRANT SELECT ON analytics.{view} TO {ROLE}")


def downgrade() -> None:
    for view in VIEWS:
        op.execute(f"DROP VIEW analytics.{view}")
    op.execute(f"REVOKE ALL ON SCHEMA analytics FROM {ROLE}")
    op.execute(f"DO $$ BEGIN EXECUTE format('REVOKE ALL ON DATABASE %I FROM {ROLE}', current_database()); END $$")
    # The role is cluster-wide: keep it if another database still grants it something.
    op.execute(f"""DO $$ BEGIN
        DROP ROLE IF EXISTS {ROLE};
    EXCEPTION WHEN dependent_objects_still_exist THEN
        RAISE NOTICE '{ROLE} still has privileges in another database; not dropped';
    END $$""")
