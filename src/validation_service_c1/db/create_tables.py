"""Initialize the PostgreSQL database tables for C1."""

from validation_service_c1.db.database_connection import get_engine
from .database_schema import Base


def create_tables() -> None:
    """Create the database tables defined in the SQLAlchemy schema.

    Creates any missing tables without deleting existing tables
    or their stored data.

    Returns:
        None
    """
    Base.metadata.create_all(bind=get_engine())
    print("Database tables created successfully.")


if __name__ == "__main__":
    create_tables()
