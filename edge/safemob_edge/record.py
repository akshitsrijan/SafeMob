"""What the car records besides hazards: the route it drove, and how fast the model runs.

Neither may slow down detection. The route is recorded by the telemetry thread, and the meter only adds numbers.
"""
import math
import threading
import time
from collections import deque

from hazard_geo.pose import east_north_m


class TrackRecorder:
    """Turns telemetry into track points: after 5 m or after 30 s, at most one a second."""
    EVERY_M = 5.0
    EVERY_S = 30.0
    AT_MOST_EVERY_S = 1.0

    def __init__(self, on_point):
        self._on_point = on_point
        self._last = None                       # time, lat, lon

    def add(self, t, telemetry):
        # type: (float, dict) -> bool
        """t is the time of the telemetry in seconds. Returns whether a point was recorded."""
        place = telemetry["location"]
        if place is None:                       # position not known: never invent one
            return False
        if self._last is not None:
            waited = t - self._last[0]
            if 0 <= waited < self.AT_MOST_EVERY_S:
                return False
            moved = math.hypot(*east_north_m(self._last[1], self._last[2], place["lat"], place["lon"]))
            if 0 <= waited < self.EVERY_S and moved < self.EVERY_M:
                return False                    # a clock that went back starts again
        self._last = (t, place["lat"], place["lon"])
        point = {k: telemetry[k] for k in ("device_id", "source", "heading_deg", "speed_mps", "lidar_far_m",
                                           "lidar_near_m", "imu_z_g")}
        point.update(place, recorded_at=telemetry["measured_at"])
        self._on_point(point)
        return True


class ModelMeter:
    """Counts frames and inference times between two reports. Each reader of reports needs its own meter."""
    MIN_WINDOW_S = 1.0                          # two hazards at once: too short to say anything about speed
    SAMPLES = 5000                              # newest times kept for the p95: minutes of driving, little memory

    def __init__(self, model_version, clock=time.monotonic):
        self._model, self._clock = model_version, clock
        self._lock = threading.Lock()
        self._start()

    def _start(self):
        self._since = self._clock()
        self._frames = self._found = self._timed = 0
        self._seconds = 0.0
        self._times = deque(maxlen=self.SAMPLES)

    def add(self, detections, seconds):
        # type: (int, float) -> None
        """One frame. seconds is None when no model ran, as in the simulation."""
        with self._lock:
            self._frames += 1
            self._found += detections
            if seconds is not None:
                self._timed += 1
                self._seconds += seconds
                self._times.append(seconds)

    def take(self, timed=True):
        """The contract's ModelRuntime since the last one, or None when that was only just now.

        Without timed, all speeds are null.
        """
        with self._lock:
            now = self._clock()
            if 0 <= now - self._since < self.MIN_WINDOW_S:
                return None                     # keeps counting, so nothing is lost
            window, frames, found = max(now - self._since, 0.0), self._frames, self._found
            mean = self._seconds / self._timed if self._timed else None
            times = list(self._times)
            self._start()
        times.sort()
        return {
            "model_version": self._model, "window_s": round(window, 3), "frames": frames, "detections": found,
            "fps": round(frames / window, 2) if timed and window > 0 else None,
            "inference_ms_avg": round(1000 * mean, 2) if timed and times else None,
            "inference_ms_p95": round(1000 * times[math.ceil(0.95 * len(times)) - 1], 2) if timed and times else None,
        }
