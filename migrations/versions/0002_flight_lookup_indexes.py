"""Index flights by airport and date, so a question reads only that airport's rows."""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX flight_ontime_origin_date ON core.flight_ontime (origin_id, flight_date)")
    op.execute("CREATE INDEX flight_ontime_dest_date ON core.flight_ontime (dest_id, flight_date)")
    op.execute("CREATE INDEX flight_segment_origin_month ON core.flight_segment_month (origin_id, month)")
    for old in ("flight_ontime_ingest_id_origin_id_idx", "flight_ontime_ingest_id_dest_id_idx",
                "flight_segment_month_ingest_id_origin_id_month_idx"):
        op.execute(f"DROP INDEX core.{old}")
    op.execute("ANALYZE core.flight_ontime; ANALYZE core.flight_segment_month")


def downgrade() -> None:
    for new in ("flight_ontime_origin_date", "flight_ontime_dest_date", "flight_segment_origin_month"):
        op.execute(f"DROP INDEX core.{new}")
    op.execute("CREATE INDEX ON core.flight_ontime (ingest_id, origin_id)")
    op.execute("CREATE INDEX ON core.flight_ontime (ingest_id, dest_id)")
    op.execute("CREATE INDEX ON core.flight_segment_month (ingest_id, origin_id, month)")
