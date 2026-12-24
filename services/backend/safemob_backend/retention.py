"""Deletes old track points and model speeds. Hazards, observations and reports are never deleted.

It runs after an upload and at most once an hour per process, so an idle server leaves the database asleep. Each round is
one short transaction that uses the primary key. When two processes prune at once, one of them skips its turn.
"""
import logging
import threading
import time

log = logging.getLogger(__name__)

EVERY_S = 3600
ROUND = 5000
_TABLES = ("track_points", "model_runtime")


class Pruner:
    def __init__(self, pool, days: dict[str, int]):
        """days: table name to days to keep. 0 keeps everything."""
        assert set(days) <= set(_TABLES)
        self._pool = pool
        self._days = {table: n for table, n in days.items() if n > 0}
        self._lock = threading.Lock()
        self._next = 0.0

    def due(self) -> bool:
        """True once per hour, to one caller."""
        with self._lock:
            now = time.monotonic()
            if not self._days or now < self._next:
                return False
            self._next = now + EVERY_S
            return True

    def run(self):
        try:
            for table, days in self._days.items():
                while self._round(table, days) == ROUND:
                    pass
        except Exception:  # a failure here must not matter to anyone else. It is tried again in an hour
            log.exception("Pruning failed")

    def _round(self, table, days) -> int:
        with self._pool.connection() as conn, conn.transaction():
            if not conn.execute("SELECT pg_try_advisory_xact_lock(7305003)").fetchone()[0]:
                return 0
            return conn.execute(f"""
                DELETE FROM {table} WHERE (device_id, recorded_at) IN (
                    SELECT old.device_id, old.recorded_at FROM devices d CROSS JOIN LATERAL (
                        SELECT t.device_id, t.recorded_at FROM {table} t
                        WHERE t.device_id = d.device_id AND t.recorded_at < now() - make_interval(days => %(days)s)
                        ORDER BY t.recorded_at LIMIT %(round)s) old
                    LIMIT %(round)s)""", {"days": days, "round": ROUND}).rowcount
