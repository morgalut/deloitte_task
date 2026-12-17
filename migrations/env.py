from alembic import context
from sqlalchemy import create_engine

from airport_intel.config import Settings

with create_engine(Settings().database_url).connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
