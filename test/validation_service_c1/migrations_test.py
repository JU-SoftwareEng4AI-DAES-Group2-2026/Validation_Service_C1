"""Tests for the Alembic migrations in db/migrations.

The key check: after `upgrade head` the database matches the SQLModel models
exactly. It fails when a model changes without a new migration.
"""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlmodel import SQLModel

from validation_service_c1.db import migrate

C1_TABLES = {"sensor_readings", "processed_readings"}


def test_migrations_match_the_models(sqlite_engine):
    """No difference between the migrated schema and the models (a missing migration fails here)."""
    with sqlite_engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, SQLModel.metadata) == []


def test_migrations_have_a_single_head():
    """Two heads mean two branches of migrations that were never merged."""
    script = ScriptDirectory.from_config(migrate.alembic_config())
    assert len(script.get_heads()) == 1


def test_upgrade_records_the_head_revision(sqlite_engine):
    script = ScriptDirectory.from_config(migrate.alembic_config())
    with sqlite_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == script.get_current_head()


def test_upgrade_by_url_then_downgrade_to_base(tmp_path):
    """The path the container uses (a URL), and the way back."""
    url = f"sqlite:///{tmp_path / 'c1.db'}"
    engine = create_engine(url)

    migrate.upgrade(url)
    assert C1_TABLES <= set(inspect(engine).get_table_names())

    migrate.upgrade(url)  # running it again changes nothing

    migrate.downgrade("base", url)
    assert not C1_TABLES & set(inspect(engine).get_table_names())
    engine.dispose()
