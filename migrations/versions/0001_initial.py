"""Initial schema."""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

DDL = """
CREATE SCHEMA raw; CREATE SCHEMA core; CREATE SCHEMA knowledge;
CREATE SCHEMA analytics; CREATE SCHEMA forecast; CREATE SCHEMA agent; CREATE SCHEMA observability;

-- One row per distinct downloaded artifact. The same bytes are never ingested twice.
CREATE TABLE raw.ingest_run (
  ingest_id uuid PRIMARY KEY,
  source_id text NOT NULL,
  partition_key text NOT NULL,
  source_url text NOT NULL,
  sha256 char(64) NOT NULL,
  artifact_path text NOT NULL,
  retrieved_at timestamptz NOT NULL,
  rows_in bigint NOT NULL, rows_out bigint NOT NULL, rows_rejected bigint NOT NULL,
  first_period date, last_period date,
  UNIQUE (source_id, partition_key, sha256)
);
CREATE TABLE raw.quarantine (
  id bigserial PRIMARY KEY,
  ingest_id uuid NOT NULL REFERENCES raw.ingest_run ON DELETE CASCADE,
  reason text NOT NULL, row_data jsonb NOT NULL
);

CREATE TABLE core.airport (
  airport_id int PRIMARY KEY, code text NOT NULL UNIQUE, name text NOT NULL, city text NOT NULL,
  state text NOT NULL, icao text, latitude double precision, longitude double precision
);

CREATE TABLE core.flight_segment_month (
  ingest_id uuid NOT NULL REFERENCES raw.ingest_run ON DELETE CASCADE,
  month date NOT NULL,
  origin_id int NOT NULL, origin text NOT NULL, origin_state text,
  dest_id int NOT NULL, dest text NOT NULL, dest_state text, dest_country text,
  carrier text NOT NULL, carrier_name text, carrier_entity text NOT NULL, region text NOT NULL,
  aircraft_type int NOT NULL, aircraft_config int NOT NULL, class text NOT NULL, data_source text NOT NULL,
  departures_scheduled bigint NOT NULL CHECK (departures_scheduled >= 0),
  departures_performed bigint NOT NULL CHECK (departures_performed >= 0),
  seats bigint NOT NULL CHECK (seats >= 0), passengers bigint NOT NULL CHECK (passengers >= 0),
  distance_miles int CHECK (distance_miles >= 0)
);
CREATE INDEX ON core.flight_segment_month (ingest_id, origin_id, month);

CREATE TABLE core.flight_ontime (
  ingest_id uuid NOT NULL REFERENCES raw.ingest_run ON DELETE CASCADE,
  flight_date date NOT NULL, carrier text NOT NULL, flight_number text NOT NULL,
  origin_id int NOT NULL, origin text NOT NULL, dest_id int NOT NULL, dest text NOT NULL,
  crs_dep_time text NOT NULL,
  dep_delay real, dep_del15 smallint, arr_delay real, arr_del15 smallint,
  cancelled boolean NOT NULL, cancellation_code text, diverted boolean NOT NULL,
  carrier_delay real, weather_delay real, nas_delay real, security_delay real, late_aircraft_delay real,
  PRIMARY KEY (ingest_id, flight_date, carrier, flight_number, origin_id, dest_id, crs_dep_time)
);
CREATE INDEX ON core.flight_ontime (ingest_id, origin_id);
CREATE INDEX ON core.flight_ontime (ingest_id, dest_id);

CREATE TABLE core.airport_passenger_month (
  ingest_id uuid NOT NULL REFERENCES raw.ingest_run ON DELETE CASCADE,
  airport_code text NOT NULL, month date NOT NULL, activity text NOT NULL,
  passenger_count bigint NOT NULL CHECK (passenger_count >= 0),
  PRIMARY KEY (ingest_id, airport_code, month, activity)
);
CREATE TABLE core.airport_forecast_annual (
  ingest_id uuid NOT NULL REFERENCES raw.ingest_run ON DELETE CASCADE,
  airport_code text NOT NULL, fiscal_year int NOT NULL, scenario text NOT NULL, metric text NOT NULL,
  value bigint NOT NULL,
  PRIMARY KEY (ingest_id, airport_code, fiscal_year, scenario, metric)
);

CREATE TABLE knowledge.fact (
  fact_id text PRIMARY KEY, record jsonb NOT NULL, status text NOT NULL, verified_at date
);

-- A snapshot is a fixed set of ingests; exactly one is current.
CREATE TABLE analytics.snapshot (
  snapshot_id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
  manifest_hash char(64) NOT NULL UNIQUE, coverage jsonb NOT NULL, is_current boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX one_current_snapshot ON analytics.snapshot (is_current) WHERE is_current;
CREATE TABLE analytics.snapshot_ingest (
  snapshot_id uuid REFERENCES analytics.snapshot ON DELETE CASCADE,
  ingest_id uuid REFERENCES raw.ingest_run, PRIMARY KEY (snapshot_id, ingest_id)
);

CREATE TABLE agent.conversation (
  session_id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(), last_plan jsonb
);
CREATE TABLE agent.run (
  run_id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES agent.conversation,
  snapshot_id uuid REFERENCES analytics.snapshot,
  idempotency_key text, question text NOT NULL, state text NOT NULL,
  answer jsonb, trace_id text,
  started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
  UNIQUE (session_id, idempotency_key)
);
CREATE TABLE observability.run_event (
  event_id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES agent.run ON DELETE CASCADE,
  sequence int NOT NULL, event_type text NOT NULL, stage text, status text NOT NULL,
  ts timestamptz NOT NULL DEFAULT now(), duration_ms int, payload jsonb NOT NULL DEFAULT '{}',
  UNIQUE (run_id, sequence)
);
"""


def upgrade() -> None:
    op.execute(DDL)


def downgrade() -> None:
    for s in ("observability", "agent", "forecast", "analytics", "knowledge", "core", "raw"):
        op.execute(f"DROP SCHEMA {s} CASCADE")
