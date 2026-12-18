"""A login role that can only read the analytics data, for the API's analytics repository.

The role sees the schemas PostgresAnalyticsRepository queries (raw, core, knowledge, analytics) and
nothing in agent, observability or forecast. It holds no write privilege anywhere; read-only
transactions and a statement timeout are also its defaults. The password comes from
AIRPORT_READER_PASSWORD (default airport_reader_dev) and is reset on every upgrade.
"""
import os

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

ROLE = "airport_reader"
SCHEMAS = ("raw", "core", "knowledge", "analytics")


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def upgrade() -> None:
    password = _literal(os.environ.get("AIRPORT_READER_PASSWORD", "airport_reader_dev"))
    bind = op.get_bind()
    exists = bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": ROLE}).scalar()
    verb = "ALTER" if exists else "CREATE"
    op.execute(f"{verb} ROLE {ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
               f"NOREPLICATION NOBYPASSRLS PASSWORD {password}")
    op.execute(f"ALTER ROLE {ROLE} SET default_transaction_read_only = on")
    op.execute(f"ALTER ROLE {ROLE} SET statement_timeout = '15s'")
    op.execute(f"DO $$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %I TO {ROLE}', current_database()); END $$")
    for schema in SCHEMAS:
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO {ROLE}")
        op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {ROLE}")
        # Tables the owner (the role running migrations and ingest) creates later are readable too.
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} GRANT SELECT ON TABLES TO {ROLE}")


def downgrade() -> None:
    for schema in SCHEMAS:
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE SELECT ON TABLES FROM {ROLE}")
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {ROLE}")
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM {ROLE}")
    op.execute(f"DO $$ BEGIN EXECUTE format('REVOKE ALL ON DATABASE %I FROM {ROLE}', current_database()); END $$")
    # The role is cluster-wide: keep it if another database still grants it something.
    op.execute(f"""DO $$ BEGIN
        DROP ROLE IF EXISTS {ROLE};
    EXCEPTION WHEN dependent_objects_still_exist THEN
        RAISE NOTICE '{ROLE} still has privileges in another database; not dropped';
    END $$""")
