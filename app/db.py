"""DB access through a small connection pool, with timeouts so one slow query can't hang the app."""
import atexit
import os
import threading

from dotenv import load_dotenv
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

load_dotenv()

_DEV_DEFAULT = "postgresql://jobpilot:jobpilot@localhost:5432/jobpilot"
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    if os.getenv("APP_ENV") == "production":
        raise RuntimeError("DATABASE_URL must be set in production")
    DATABASE_URL = _DEV_DEFAULT

_pool: ConnectionPool | None = None
_lock = threading.Lock()


def _configure(conn) -> None:
    register_vector(conn)
    conn.commit()  # pool requires the connection to be idle after configure


def _get_pool() -> ConnectionPool:
    global _pool
    with _lock:
        if _pool is None:
            _pool = ConnectionPool(
                DATABASE_URL,
                min_size=1,
                max_size=int(os.getenv("DB_POOL_MAX", "10")),
                timeout=10,  # wait at most 10s for a free connection
                kwargs={"connect_timeout": 5, "options": "-c statement_timeout=15000"},
                configure=_configure,
                open=True,
            )
            atexit.register(_pool.close)
    return _pool


def get_conn():
    """Use as: `with get_conn() as conn:` (commits on success, rolls back on error)."""
    return _get_pool().connection()
