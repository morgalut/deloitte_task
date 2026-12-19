"""Order conversation requests across server processes, including requests created concurrently."""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE agent.run ADD COLUMN request_order bigint GENERATED ALWAYS AS IDENTITY")
    op.execute("""CREATE INDEX run_session_pending_order ON agent.run (session_id, request_order)
                  WHERE state IN ('STARTED', 'RUNNING')""")


def downgrade() -> None:
    op.execute("DROP INDEX agent.run_session_pending_order")
    op.execute("ALTER TABLE agent.run DROP COLUMN request_order")
