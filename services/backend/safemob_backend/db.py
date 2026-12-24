from pathlib import Path

import psycopg
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def create_pool(database_url: str) -> ConnectionPool:
    return ConnectionPool(
        database_url,
        min_size=0,  # lets a serverless database go to sleep
        max_size=10,
        check=ConnectionPool.check_connection,
        kwargs={"prepare_threshold": None},  # works behind a transaction-mode pooler
        open=False,
    )


def migrate(database_url: str) -> list[str]:
    """Apply every migration that has not run yet, all in one transaction.

    The lock ends with the transaction and nothing is prepared, so this works through a transaction-mode pooler.
    """
    applied = []
    with psycopg.connect(database_url, prepare_threshold=None) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(7305001)")
        conn.execute("CREATE TABLE IF NOT EXISTS safemob_migrations "
                     "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {row[0] for row in conn.execute("SELECT name FROM safemob_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in done:
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO safemob_migrations (name) VALUES (%s)", (path.name,))
                applied.append(path.name)
    return applied
