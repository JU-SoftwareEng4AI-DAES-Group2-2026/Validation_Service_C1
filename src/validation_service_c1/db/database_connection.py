"""Database connection and session configuration for C1."""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.engine import Engine


# Retrieve the database connection string from the environment.
# Returns None if DATABASE_URL is not configured, allowing
# C1 to start without a database.
DATABASE_URL = os.getenv("DATABASE_URL")


# Create the database engine only when DATABASE_URL is configured.
# pool_pre_ping checks whether a database connection is still valid
# before it is reused.
engine = (
    create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
    )
    if DATABASE_URL
    else None
)


# Create the session factory only when a database engine exists.
# If the database is not configured, SessionLocal remains None.
SessionLocal = sessionmaker(bind=engine) if engine is not None else None


def get_engine() -> Engine:
    """Return the configured database engine.

    Returns:
        Engine: The configured SQLAlchemy database engine.

    Raises:
        RuntimeError: If DATABASE_URL is not configured.
    """
    if engine is None:
        raise RuntimeError("Database is not configured. Please set DATABASE_URL.")

    return engine


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy database models."""
