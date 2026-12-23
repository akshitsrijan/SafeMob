"""Keeps hazards on disk until the backend confirms them, and uploads them when it can."""
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request


class Cache:
    MAX_PASSES = 20000          # oldest go first. Hazards are never dropped

    def __init__(self, path):
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS observations "
                             "(id TEXT PRIMARY KEY, body TEXT NOT NULL, rejected TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS passes (n INTEGER PRIMARY KEY, body TEXT NOT NULL)")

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

    def close(self):
        with self._lock:
            self._db.close()


class Uploader(threading.Thread):
    BATCH = 50

    def __init__(self, cache, backend_url, token, status, status_every_s=30.0):
        super().__init__(name="uploader", daemon=True)
        self._cache, self._status, self._token = cache, status, token
        self._url = backend_url.rstrip("/") + "/v1/observations:batch"
        self._status_every = status_every_s
        self._next_status = time.monotonic() + 5        # the sensors need a moment to start
        self._stop_now, self._wake = threading.Event(), threading.Event()
        self.online = False

    def upload_once(self, with_status):
        # type: (bool) -> int
        """Sends one batch. Returns how many observations are settled. Raises OSError if it failed."""
        items = self._cache.waiting(self.BATCH)
        numbers, passes = self._cache.passes(500)
        if not items and not with_status and len(passes) < 100:
            return 0
        body = {"observations": items}
        if passes:
            body["passes"] = passes
        if with_status:
            body["device_status"] = self._status()
        request = urllib.request.Request(self._url, json.dumps(body).encode("utf-8"), {
            "Content-Type": "application/json", "Authorization": "Bearer " + self._token})
        with urllib.request.urlopen(request, timeout=20) as reply:
            results = json.loads(reply.read().decode("utf-8"))["results"]
        settled = []
        for item, result in zip(items, results):
            if result["outcome"] in ("stored", "duplicate"):
                settled.append(item["observation_id"])
            elif result["outcome"] == "rejected":
                self._cache.reject(item["observation_id"], result["reason"] or "")
                print("Backend rejected a hazard: %s" % result["reason"], flush=True)
        self._cache.done(settled, numbers)
        return len(items)

    def run(self):
        wait, said = 1.0, None
        while not self._stop_now.is_set():
            try:
                due = time.monotonic() >= self._next_status
                sent = self.upload_once(due)
                if due:
                    self._next_status = time.monotonic() + self._status_every
                if due or sent:
                    self.online = True
                if said:
                    print("Backend connected again", flush=True)
                wait, said = 1.0, None
                if sent == self.BATCH:
                    continue
            except (OSError, ValueError, KeyError) as e:    # URLError is an OSError
                self.online = False
                why = "HTTP %d" % e.code if isinstance(e, urllib.error.HTTPError) else str(e)
                if why != said:
                    said = why
                    print("Backend not reachable (%s). %d hazards are kept here." % (why, self._cache.backlog()),
                          flush=True)
                wait = min(wait * 2, 30.0)
            self._wake.wait(wait)
            self._wake.clear()

    def wake(self):
        if self.online:         # do not shorten the back-off while offline
            self._wake.set()

    def stop(self):
        self._stop_now.set()
        self._wake.set()
