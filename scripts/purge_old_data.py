"""Delete old chat data (privacy / retention). Run periodically, e.g. daily via cron.

Usage: python scripts/purge_old_data.py [days]     (default: 30)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import get_conn  # noqa: E402


def main() -> None:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    with get_conn() as conn:
        m = conn.execute("DELETE FROM messages WHERE created_at < now() - make_interval(days => %s)", (days,)).rowcount
        s = conn.execute("DELETE FROM saved_jobs WHERE created_at < now() - make_interval(days => %s)", (days,)).rowcount
        p = conn.execute("DELETE FROM user_profile WHERE updated_at < now() - make_interval(days => %s)", (days,)).rowcount
    print(f"Purged data older than {days} days: {m} messages, {s} saved jobs, {p} profiles")


if __name__ == "__main__":
    main()
