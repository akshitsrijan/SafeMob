"""Reverse geocoding through Nominatim.

The cache and the rate limit both live in PostgreSQL, so they hold across restarts and across
several server processes.
"""
import logging
import threading
import time

import httpx
import psycopg

from .settings import OSM_ATTRIBUTION, MapSettings

log = logging.getLogger(__name__)

_CACHED = "SELECT road, place_name, display_name FROM geocode_cache WHERE cache_key = %s"


class GeocoderUnavailable(Exception):
    def __init__(self, retry_after_s: float):
        super().__init__("The geocoder is busy or unavailable")
        self.retry_after_s = max(1, round(retry_after_s))


def cache_key(lat: float, lon: float) -> str:
    # Four decimals is about 11 m. Adding 0.0 turns -0.0 into 0.0.
    return f"{round(lat, 4) + 0.0:.4f},{round(lon, 4) + 0.0:.4f}"


def parse(body: dict) -> tuple:
    """Return road, place_name, display_name. All are None when nothing was found."""
    if "error" in body:
        return None, None, None
    address = body.get("address") or {}
    road = address.get("road") or address.get("pedestrian") or address.get("footway")
    area = next((address[k] for k in ("suburb", "village", "town", "city", "county", "state") if address.get(k)), None)
    display = body.get("display_name")
    place = ", ".join(part for part in (road, area) if part) or body.get("name") or display
    return road, place, display


class Geocoder:
    def __init__(self, pool, settings: MapSettings, client: httpx.Client | None = None):
        self.pool = pool
        self.settings = settings
        self.client = client or httpx.Client(timeout=5)
        # Waiting callers each hold a database connection, so only a few may wait.
        self._slots = threading.BoundedSemaphore(2)

    def close(self):
        self.client.close()

    def reverse(self, lat: float, lon: float) -> dict:
        key = cache_key(lat, lon)
        with self.pool.connection() as conn:
            row = conn.execute(_CACHED, (key,)).fetchone()
        cached = row is not None
        if not cached:
            if not self._slots.acquire(timeout=self.settings.max_wait_s):
                raise GeocoderUnavailable(self.settings.max_wait_s)
            try:
                row, cached = self._look_up(key, lat, lon)
            finally:
                self._slots.release()
        road, place, display = row
        return {"lat": lat, "lon": lon, "road": road, "place_name": place, "display_name": display,
                "attribution": OSM_ATTRIBUTION, "cached": cached}

    def _look_up(self, key, lat, lon):
        s = self.settings
        with self.pool.connection() as conn:
            try:
                with conn.transaction():
                    conn.execute("SELECT set_config('lock_timeout', %s, true)", (f"{int(s.max_wait_s * 1000)}ms",))
                    # The row lock is held during the request, so requests never overlap.
                    wait = conn.execute(
                        """SELECT CASE WHEN next_request_at <= clock_timestamp() THEN 0
                                  ELSE extract(epoch FROM next_request_at - clock_timestamp()) END::float8
                           FROM geocode_throttle FOR UPDATE""").fetchone()[0]
                    row = conn.execute(_CACHED, (key,)).fetchone()
                    if row:
                        return row, True
                    if wait > s.max_wait_s:
                        raise GeocoderUnavailable(wait)
                    time.sleep(wait)
                    self._next_request_in(conn, s.min_interval_s)
                    try:
                        row = parse(self._fetch(lat, lon))
                    except (httpx.HTTPError, ValueError, AttributeError) as error:
                        log.warning("Reverse geocoding failed: %s", type(error).__name__)
                        row = None
                        self._next_request_in(conn, s.failure_pause_s)
                    else:
                        conn.execute(
                            "INSERT INTO geocode_cache (cache_key, road, place_name, display_name) VALUES (%s, %s, %s, %s)",
                            (key, *row))
            except psycopg.errors.LockNotAvailable:
                raise GeocoderUnavailable(s.max_wait_s) from None
        if row is None:  # raised here so that the pause above is committed
            raise GeocoderUnavailable(s.failure_pause_s)
        return row, False

    @staticmethod
    def _next_request_in(conn, seconds):
        conn.execute("UPDATE geocode_throttle SET next_request_at = clock_timestamp() + make_interval(secs => %s)",
                     (seconds,))

    def _fetch(self, lat, lon) -> dict:
        response = self.client.get(
            f"{self.settings.nominatim_url.rstrip('/')}/reverse",
            params={"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": 17, "addressdetails": 1},
            headers={"User-Agent": self.settings.user_agent, "Accept-Language": self.settings.language},
        )
        response.raise_for_status()
        return response.json()
