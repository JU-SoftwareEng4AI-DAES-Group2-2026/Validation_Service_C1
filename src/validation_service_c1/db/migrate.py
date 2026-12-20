"""Bring the C1 database schema up to date with the Alembic migrations.

    python -m validation_service_c1.db.migrate          # upgrade DATABASE_URL to the latest revision

The container runs this before it starts uvicorn. The migrations ship inside
the package (db/migrations), so this works without alembic.ini or the source tree.
For writing new migrations use the alembic CLI from the repository root; see db/README.md.
"""

import logging
import os

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection

SCRIPT_LOCATION = "validation_service_c1.db:migrations"


def alembic_config(url: str | None = None, connection: Connection | None = None) -> Config:
    """An Alembic config for the packaged migrations.

    Args:
        url: Database URL. None means the DATABASE_URL environment variable.
        connection: An open connection to migrate instead (used by the tests).
    """
    config = Config()
    config.set_main_option("script_location", SCRIPT_LOCATION)
    if url is not None:
        # The .ini syntax treats % as interpolation.
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def upgrade(url: str | None = None, revision: str = "head", connection: Connection | None = None) -> None:
    """Apply all migrations up to `revision`. Already-applied ones are skipped."""
    command.upgrade(alembic_config(url, connection), revision)


def downgrade(revision: str, url: str | None = None, connection: Connection | None = None) -> None:
    """Revert migrations down to `revision` ("base" removes all C1 tables)."""
    command.downgrade(alembic_config(url, connection), revision)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
    # The database is optional: without DATABASE_URL, C1 runs without persistence.
    if os.getenv("DATABASE_URL"):
        upgrade()
    else:
        logging.getLogger(__name__).warning("DATABASE_URL is not set; skipping migrations.")
