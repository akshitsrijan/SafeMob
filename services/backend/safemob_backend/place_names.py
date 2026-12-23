"""Looks up the place name of each new hazard once, in the background."""
import logging
import threading

from safemob_maps import Geocoder, GeocoderUnavailable

log = logging.getLogger(__name__)

# Invented positions are not worth a request to a shared public service.
_PENDING = """SELECT hazard_id, ST_Y(location::geometry), ST_X(location::geometry) FROM hazards
              WHERE geocoded_at IS NULL AND sources <> ARRAY['mock'] ORDER BY created_at LIMIT 1"""


class PlaceNameWorker:
    def __init__(self, pool, geocoder: Geocoder):
        self.pool = pool
        self.geocoder = geocoder
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="place-names", daemon=True)

    def start(self):
        self.wake()  # finish anything left from before a restart
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=15)

    def wake(self):
        self._wake.set()

    def name_next(self) -> bool:
        """Name one hazard. Return False when none is waiting."""
        with self.pool.connection() as conn:
            row = conn.execute(_PENDING).fetchone()
        if row is None:
            return False
        hazard_id, lat, lon = row
        place = self.geocoder.reverse(lat, lon)["place_name"]
        with self.pool.connection() as conn:
            conn.execute("UPDATE hazards SET place_name = %s, geocoded_at = now(), updated_at = clock_timestamp() "
                         "WHERE hazard_id = %s", (place, hazard_id))
        return True

    def _run(self):
        # Sleeps until an upload creates a hazard, so an idle server does not query the database.
        while not self._stop.is_set():
            self._wake.wait()
            self._wake.clear()
            try:
                while not self._stop.is_set() and self.name_next():
                    pass
            except GeocoderUnavailable as error:
                self._retry_after(error.retry_after_s)
            except Exception:
                log.exception("Place name lookup failed")
                self._retry_after(60)

    def _retry_after(self, seconds):
        self._stop.wait(seconds)
        self._wake.set()
