"""Database connection and session configuration for C1."""

import os

from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy import create_engine


DATABASE_URL = os.environ["DATABASE_URL"]

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy database models."""
