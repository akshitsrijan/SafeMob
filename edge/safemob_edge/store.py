"""Keeps hazards on disk until the backend confirms them, and uploads them when it can."""
import http.client
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request


class Cache:
    MAX_PASSES = 20000          # oldest go first. Hazards are never dropped
    MAX_TRACK = 50000           # about 14 hours of driving, 15 MB

    def __init__(self, path):
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS observations "
                             "(id TEXT PRIMARY KEY, body TEXT NOT NULL, rejected TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS passes (n INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        # The track has its own connection and lock, and does not wait for the disk. A hazard being saved in the
        # detection loop therefore never waits behind a track point. A power cut can cost the last few points.
        self._track_db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._track_lock = threading.Lock()
        with self._track_lock:
            self._track_db.execute("PRAGMA synchronous=NORMAL")
            self._track_db.execute("CREATE TABLE IF NOT EXISTS track (n INTEGER PRIMARY KEY, body TEXT NOT NULL)")

    def add(self, observation):
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO observations (id, body) VALUES (?, ?)",
                             (observation["observation_id"], json.dumps(observation)))

    def add_pass(self, item):
        with self._lock:
            n = self._db.execute("INSERT INTO passes (body) VALUES (?)", (json.dumps(item),)).lastrowid
            if n % 500 == 0:
                self._db.execute("DELETE FROM passes WHERE n <= ?", (n - self.MAX_PASSES,))

    def waiting(self, limit):
        with self._lock:
            rows = self._db.execute("SELECT body FROM observations WHERE rejected IS NULL "
                                    "ORDER BY rowid LIMIT ?", (limit,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def passes(self, limit):
        with self._lock:
            rows = self._db.execute("SELECT n, body FROM passes ORDER BY n LIMIT ?", (limit,)).fetchall()
        return [r[0] for r in rows], [json.loads(r[1]) for r in rows]

    def backlog(self):
        with self._lock:
            return self._db.execute("SELECT count(*) FROM observations WHERE rejected IS NULL").fetchone()[0]

    def done(self, ids, pass_numbers=()):
        with self._lock:
            self._db.executemany("DELETE FROM observations WHERE id = ?", [(i,) for i in ids])
            self._db.executemany("DELETE FROM passes WHERE n = ?", [(n,) for n in pass_numbers])

    def reject(self, observation_id, reason):
        """Kept for looking at later, but not sent again."""
        with self._lock:
            self._db.execute("UPDATE observations SET rejected = ? WHERE id = ?", (reason, observation_id))

    def add_track(self, point):
        with self._track_lock:
            n = self._track_db.execute("INSERT INTO track (body) VALUES (?)", (json.dumps(point),)).lastrowid
            if n % 500 == 0:
                self._track_db.execute("DELETE FROM track WHERE n <= ?", (n - self.MAX_TRACK,))

    def track(self, limit):
        """The oldest points, and the number of the last one for track_done."""
        with self._track_lock:
            rows = self._track_db.execute("SELECT n, body FROM track ORDER BY n LIMIT ?", (limit,)).fetchall()
        return (rows[-1][0] if rows else 0), [json.loads(r[1]) for r in rows]

    def track_done(self, last):
        with self._track_lock:
            self._track_db.execute("DELETE FROM track WHERE n <= ?", (last,))

    def drop_route(self):
        """Forget points and passes from an earlier run, when only hazards may be sent."""
        with self._track_lock:
            self._track_db.execute("DELETE FROM track")
        with self._lock:
            self._db.execute("DELETE FROM passes")

    def close(self):
        with self._track_lock:
            self._track_db.close()
        with self._lock:
            self._db.close()


class Uploader(threading.Thread):
    """Sends hazards the moment they are stored. The car's status goes along with them.

    Normally nothing is sent without a hazard. With without_hazards=True, the status also goes every 30 s, and the route
    has requests of its own, so that whatever happens to it cannot hold up a hazard.
    """
    BATCH = 50
    CHECK_CACHE_S = 30.0        # only looks at the disk. Hazards do not wait for this: wake() starts the upload
    TRACK_BATCH = 200           # small, because a hazard waits for a request that is already on its way
    TRACK_EVERY_S = 10.0
    RETRY_TRACK_S = 30.0
    OLD_BACKEND_S = 600.0       # a backend without contract 1.2 is asked again after this

    def __init__(self, cache, backend_url, token, status, status_every_s=30.0, without_hazards=False):
        super().__init__(name="uploader", daemon=True)
        self._cache, self._status, self._token = cache, status, token
        self._url = backend_url.rstrip("/") + "/v1/observations:batch"
        self._without_hazards, self._status_every = without_hazards, status_every_s
        self._next_status = time.monotonic() + 5        # the sensors need a moment to start
        self._next_track = self._model_from = 0.0
        self._stop_now, self._wake = threading.Event(), threading.Event()
        self._failing = False

    def upload_once(self, with_status=False):
        # type: (bool) -> int
        """Sends one batch. Returns how many observations it had. Raises OSError if it failed.

        with_status sends the status even without a hazard, if that is allowed.
        """
        items = self._cache.waiting(self.BATCH)
        numbers, passes = self._cache.passes(500) if self._without_hazards else ([], [])
        if not items and not (self._without_hazards and (with_status or len(passes) >= 100)):
            return 0
        body = {"observations": items}
        if passes:
            body["passes"] = passes
        if items or with_status:
            status = self._status_now(len(items))
            if status:
                body["device_status"] = status
        results = self._send_hazards(body)
        settled = []
        for item, result in zip(items, results):
            if result["outcome"] in ("stored", "duplicate"):
                settled.append(item["observation_id"])
            elif result["outcome"] == "rejected":
                self._cache.reject(item["observation_id"], result["reason"] or "")
                print("Backend rejected a hazard: %s" % result["reason"], flush=True)
        self._cache.done(settled, numbers)
        return len(items)

    def _status_now(self, sending):
        """The status at this moment, or None if that fails: a hazard must not wait for it."""
        try:
            status = self._status()
        except Exception as e:
            print("The car's status could not be added: %s" % e, flush=True)
            return None
        if status.get("cache_backlog") is not None:     # what is left once this batch has arrived
            status["cache_backlog"] = max(0, status["cache_backlog"] - sending)
        if time.monotonic() < self._model_from:
            status.pop("model", None)
        return status

    def _send_hazards(self, body):
        """A backend that refuses the status, or does not know "model" yet, still gets the hazards."""
        without_model = False
        while True:
            try:
                results = self._send(body)["results"]
                break
            except urllib.error.HTTPError as e:
                if e.code not in (400, 422) or not body["observations"] or "device_status" not in body:
                    raise
                if "model" in body["device_status"]:
                    del body["device_status"]["model"]
                    without_model = True
                else:
                    del body["device_status"]
                    without_model = False
        if without_model:
            self._model_from = time.monotonic() + self.OLD_BACKEND_S
        return results

    def _send(self, body):
        request = urllib.request.Request(self._url, json.dumps(body).encode("utf-8"), {
            "Content-Type": "application/json", "Authorization": "Bearer " + self._token})
        with urllib.request.urlopen(request, timeout=20) as reply:
            return json.loads(reply.read().decode("utf-8"))

    def upload_track(self, at_once=False):
        # type: (bool) -> bool
        """Sends the oldest points if it is time to. Returns whether more are waiting. Never raises."""
        if not at_once and time.monotonic() < self._next_track:
            return False
        wait, more = self.TRACK_EVERY_S, False
        try:
            last, points = self._cache.track(self.TRACK_BATCH)
            if points:
                result = self._send({"observations": [], "track": points}).get("track")
                if result is None:          # accepted but not understood, so the points were not stored
                    wait = self.OLD_BACKEND_S
                else:
                    if result["rejected"]:
                        print("Backend rejected %d route points: %s" % (result["rejected"], result["reason"]), flush=True)
                    self._cache.track_done(last)
                    more = len(points) == self.TRACK_BATCH
        except urllib.error.HTTPError as e:
            if e.code in (400, 422):
                wait = self.OLD_BACKEND_S
                print("The backend does not accept the route yet. It is kept here.", flush=True)
            else:
                wait = self.RETRY_TRACK_S
        except Exception as e:              # hazards share this thread, so nothing about the route may end it
            wait = self.RETRY_TRACK_S
            if not isinstance(e, OSError):  # offline is reported by the hazard upload
                print("The route could not be uploaded: %s" % e, flush=True)
        self._next_track = 0.0 if more else time.monotonic() + wait
        return more

    def run(self):
        idle = 1.0 if self._without_hazards else self.CHECK_CACHE_S
        back_off, said = 1.0, None
        while not self._stop_now.is_set():
            try:
                due = self._without_hazards and time.monotonic() >= self._next_status
                sent = self.upload_once(due)
                if due:
                    self._next_status = time.monotonic() + self._status_every
                recovered, self._failing = self._failing, False
                if said:
                    print("Backend connected again", flush=True)
                wait, back_off, said = idle, 1.0, None
                if sent == self.BATCH or recovered:     # after trouble look again: wake() was ignored meanwhile
                    continue
                if self._without_hazards and self.upload_track():
                    continue
            except (OSError, ValueError, KeyError, http.client.HTTPException) as e:    # URLError is an OSError
                self._failing = True
                why = "HTTP %d" % e.code if isinstance(e, urllib.error.HTTPError) else str(e)
                if why != said:
                    said = why
                    print("Backend not reachable (%s). %d hazards are kept here." % (why, self._cache.backlog()),
                          flush=True)
                wait = back_off = min(back_off * 2, 30.0)
            self._wake.wait(wait)
            self._wake.clear()

    def wake(self):
        """A hazard was stored: send it now, unless the backend is failing. Then the back-off decides."""
        if not self._failing:
            self._wake.set()

    def stop(self):
        self._stop_now.set()
        self._wake.set()
