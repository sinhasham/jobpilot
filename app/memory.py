"""Agent memory: recent chat history + long-term user preferences (both in Postgres)."""
from psycopg.types.json import Jsonb

from .db import get_conn

HISTORY_LIMIT = 10  # last N messages sent back to the model


def load_history(user_id: str, limit: int = HISTORY_LIMIT) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE user_id = %s ORDER BY id DESC LIMIT %s",
            (user_id, limit),
        ).fetchall()
    return [{"role": r, "content": c} for r, c in reversed(rows)]


MAX_STORED_MESSAGES = 200   # per user; older ones are deleted so storage can't grow unbounded
MAX_CONTENT_CHARS = 4000


def save_message(user_id: str, role: str, content: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (user_id, role, content) VALUES (%s, %s, %s)",
            (user_id, role, content[:MAX_CONTENT_CHARS]),
        )
        conn.execute(
            """DELETE FROM messages WHERE user_id = %s AND id < (
                   SELECT COALESCE(MIN(id), 0) FROM (
                       SELECT id FROM messages WHERE user_id = %s ORDER BY id DESC LIMIT %s
                   ) keep)""",
            (user_id, user_id, MAX_STORED_MESSAGES),
        )


def get_prefs(user_id: str) -> dict:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT preferences FROM user_profile WHERE user_id = %s", (user_id,)
        ).fetchone()
    return row[0] if row else {}


def merge_prefs(user_id: str, updates: dict) -> dict:
    """Merge non-empty values into the stored preferences and return the result."""
    clean = {k: v for k, v in updates.items() if v not in (None, "", [])}
    with get_conn() as conn:
        row = conn.execute(
            """INSERT INTO user_profile (user_id, preferences) VALUES (%s, %s)
               ON CONFLICT (user_id) DO UPDATE
               SET preferences = user_profile.preferences || EXCLUDED.preferences,
                   updated_at = now()
               RETURNING preferences""",
            (user_id, Jsonb(clean)),
        ).fetchone()
    return row[0]
