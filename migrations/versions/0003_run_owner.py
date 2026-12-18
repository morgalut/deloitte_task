"""Runs record the server process that owns them; each process keeps a heartbeat row while it is alive.

At startup (and periodically) a server fails only unfinished runs whose owner has no fresh heartbeat, so a second
server or a test run never fails the runs a live server is still answering.
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE agent.worker (
          owner_id uuid PRIMARY KEY,
          hostname text, pid int,
          started_at timestamptz NOT NULL DEFAULT now(),
          heartbeat_at timestamptz NOT NULL DEFAULT now()
        );
        ALTER TABLE agent.run ADD COLUMN owner_id uuid;
        CREATE INDEX run_unfinished_owner ON agent.run (owner_id) WHERE state IN ('STARTED', 'RUNNING');
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX agent.run_unfinished_owner;
        ALTER TABLE agent.run DROP COLUMN owner_id;
        DROP TABLE agent.worker;
    """)
