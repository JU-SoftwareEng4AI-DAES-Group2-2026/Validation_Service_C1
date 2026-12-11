"""Database connection and session configuration for C1.

The tables are defined in database_schema.py (SQLModel) and created by the
Alembic migrations (python -m validation_service_c1.db.migrate).
"""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.environ["DATABASE_URL"]

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
)

# A plain SQLAlchemy session: C1 runs Core INSERT/UPDATE statements through it,
# which sqlmodel.Session marks as deprecated.
SessionLocal = sessionmaker(bind=engine)
