"""Initialize the PostgreSQL database tables for C1."""

from .database_connection import engine
from .database_schema import Base


def create_tables() -> None:
    """Create the database tables defined in the SQLAlchemy schema.

    Creates any missing tables without deleting existing tables
    or their stored data.

    Returns:
        None
    """
    Base.metadata.create_all(bind=engine)
    print("Database tables created successfully.")


if __name__ == "__main__":
    create_tables()
