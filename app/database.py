import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

load_dotenv()

_raw_database_url = os.getenv("DATABASE_URL", None)
if _raw_database_url is None:
    raise ValueError("DATABASE_URL is not set")
DATABASE_URL: str = _raw_database_url

# Handle SQLite vs PostgreSQL
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    # Handle Railway-style postgres:// URLs (SQLAlchemy requires postgresql://)
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=5, max_overflow=10)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create all tables for SQLite dev only.

    Production-like databases (PostgreSQL) should be migrated via Alembic to
    avoid schema drift and duplicate-table conflicts.
    """
    from app.models import AcpJobRecord, Bounty, BountyMatchCandidate, Service  # noqa
    if DATABASE_URL.startswith("sqlite"):
        Base.metadata.create_all(bind=engine)
