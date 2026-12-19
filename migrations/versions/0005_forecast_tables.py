"""Published forecasts (design 7.3/7.4): one run per publish, its points per model, and backtest metrics.

The chat never fits a model; it reads the latest 'published' run for the current snapshot. Writes come from
scripts/forecast.py with the owner account. airport_reader (0004) gets SELECT on the forecast schema only.
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

ROLE = "airport_reader"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE forecast.run (
          forecast_id uuid PRIMARY KEY,
          snapshot_id uuid NOT NULL REFERENCES analytics.snapshot ON DELETE CASCADE,
          airport_code text NOT NULL,
          measure text NOT NULL,
          champion_model_id text,
          train_start date NOT NULL,
          train_end date NOT NULL,
          horizon int NOT NULL CHECK (horizon BETWEEN 1 AND 12),
          created_at timestamptz NOT NULL DEFAULT now(),
          code_version text NOT NULL,
          config jsonb NOT NULL DEFAULT '{}',
          choice_reason text NOT NULL,
          status text NOT NULL CHECK (status IN ('published', 'superseded', 'failed'))
        );
        CREATE INDEX run_lookup ON forecast.run (snapshot_id, airport_code, measure, created_at DESC);
        CREATE TABLE forecast.point (
          forecast_id uuid NOT NULL REFERENCES forecast.run ON DELETE CASCADE,
          model_id text NOT NULL,
          month date NOT NULL,
          value double precision NOT NULL CHECK (value >= 0),
          lower double precision,
          upper double precision,
          PRIMARY KEY (forecast_id, model_id, month)
        );
        CREATE TABLE forecast.backtest (
          forecast_id uuid NOT NULL REFERENCES forecast.run ON DELETE CASCADE,
          model_id text NOT NULL,
          metrics jsonb NOT NULL,
          PRIMARY KEY (forecast_id, model_id)
        );
    """)
    op.execute(f"GRANT USAGE ON SCHEMA forecast TO {ROLE}")
    op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA forecast TO {ROLE}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA forecast GRANT SELECT ON TABLES TO {ROLE}")


def downgrade() -> None:
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA forecast REVOKE SELECT ON TABLES FROM {ROLE}")
    op.execute("DROP TABLE forecast.backtest; DROP TABLE forecast.point; DROP TABLE forecast.run;")
    op.execute(f"REVOKE ALL ON SCHEMA forecast FROM {ROLE}")
