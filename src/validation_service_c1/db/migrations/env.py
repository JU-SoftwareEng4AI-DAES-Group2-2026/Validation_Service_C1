"""Alembic environment for the C1 database.

The database URL comes from, in order: a connection handed over in
config.attributes["connection"] (tests), the sqlalchemy.url option (set by
migrate.py), or the DATABASE_URL environment variable (alembic CLI).
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool
from sqlmodel import SQLModel

# Registers the tables on SQLModel.metadata; autogenerate compares against it.
from validation_service_c1.db import database_schema  # noqa: F401

config = context.config

# Only the alembic CLI has an .ini file with logging settings.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata


def database_url() -> str:
    return config.get_main_option("sqlalchemy.url") or os.environ["DATABASE_URL"]


def configure(**kwargs) -> None:
    # SQLite cannot ALTER most columns; batch mode copies the table instead.
    # It only changes what autogenerate writes, so PostgreSQL is unaffected.
    context.configure(target_metadata=target_metadata, render_as_batch=True, compare_type=True, **kwargs)


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (alembic upgrade head --sql)."""
    configure(url=database_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
