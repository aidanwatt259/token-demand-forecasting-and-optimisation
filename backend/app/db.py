"""Shared Neon / PostgreSQL engine."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

_BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(_BACKEND_DIR / ".env")  # backend/.env
load_dotenv(_BACKEND_DIR.parent / ".env")  # repo-root .env (doesn't override)

_engine: Optional[Engine] = None


def database_url() -> Optional[str]:
    url = os.getenv("DATABASE_URL") or os.getenv("NEON_URL") or os.getenv("NEON_API")
    if not url:
        return None
    # Pin the driver explicitly: SQLAlchemy 2.0 defaults "postgresql://" to psycopg2,
    # 2.1 to psycopg 3. We ship psycopg 3.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def query_df(sql, params: Optional[dict] = None, engine: Optional[Engine] = None) -> pd.DataFrame:
    """Run a query into a DataFrame.

    Avoids pandas.read_sql, which imports sqlite3 (broken in some conda builds).
    """
    eng = engine or get_engine()
    if eng is None:
        raise RuntimeError("DATABASE_URL is not configured")
    stmt = text(sql) if isinstance(sql, str) else sql
    with eng.connect() as conn:
        res = conn.execute(stmt, params or {})
        return pd.DataFrame(res.fetchall(), columns=list(res.keys()))


def get_engine() -> Optional[Engine]:
    """Return a pooled engine, or None if no database URL is configured."""
    global _engine
    if _engine is None:
        url = database_url()
        if not url:
            return None
        _engine = create_engine(url, pool_pre_ping=True, pool_recycle=300)
    return _engine
