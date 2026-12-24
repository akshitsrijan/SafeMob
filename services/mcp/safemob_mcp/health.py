"""Finds problems worth flagging. History is kept in memory and rebuilds itself after a restart."""

from collections import OrderedDict, deque
from typing import Any

from .config import Settings
from .report import clean

MAX_OBSERVATIONS_PER_DEVICE = 50
FUSED_DROP = 0.2


def disagreement(observation: dict[str, Any], min_vision: float) -> bool | None:
    """True or False when camera and sensors can be compared, None when they cannot.

    A LiDAR dropout or an IMU check that was never made (null) is missing data, not disagreement.
    """
    confidence = observation.get("confidence") or {}
    vision, fused = confidence.get("vision"), confidence.get("fused")
    if vision is None or vision < min_vision:
        return None
    if (observation.get("evidence") or {}).get("imu_confirmed") is False:
        return True
    if fused is not None and fused <= vision - FUSED_DROP:
        return True
    return False if (observation.get("evidence") or {}).get("imu_confirmed") else None


def repeated(results: list[bool], min_count: int) -> bool:
    """At least min_count disagreements, making up at least half of the comparable observations."""
    count = sum(results)
    return count >= min_count and count * 2 >= len(results)


def hazard_flags(hazard: dict[str, Any], settings: Settings) -> list[str]:
    results = [
        r for o in hazard.get("observations") or [] if (r := disagreement(o, settings.disagreement_min_vision)) is not None
    ]
    if repeated(results, settings.disagreement_min_count):
        return [f"Camera and sensors disagreed in {sum(results)} of {len(results)} comparable observations"]
    return []


def device_view(device: dict[str, Any], heartbeats: bool) -> dict[str, Any]:
    """Without heartbeats a car is silent until its next hazard, so "online" and "last seen" would mislead."""
    if heartbeats:
        return device
    view = {k: v for k, v in device.items() if k not in ("online", "last_seen_at")}
    return {**view, "last_upload_at": device.get("last_seen_at")}


class HealthMonitor:
    def __init__(self, settings: Settings):
        self._s = settings
        self._backlog: dict[str, deque[tuple[str | None, int]]] = {}
        self._comparisons: dict[str, OrderedDict[str, tuple[str, bool]]] = {}

    def record_observations(self, observations: list[dict[str, Any]]) -> None:
        for observation in observations:
            result = disagreement(observation, self._s.disagreement_min_vision)
            if result is None:
                continue
            seen = self._comparisons.setdefault(observation["device_id"], OrderedDict())
            seen[observation["observation_id"]] = (observation["detected_at"], result)
            if len(seen) > MAX_OBSERVATIONS_PER_DEVICE:
                del seen[min(seen, key=lambda key: seen[key][0])]

    def record_device(self, device: dict[str, Any]) -> None:
        backlog = device.get("cache_backlog")
        if backlog is None:
            return
        history = self._backlog.setdefault(
            device["device_id"], deque(maxlen=self._s.backlog_growth_samples)
        )
        # Reading the same device report twice is one sample, not evidence of a trend.
        if not history or history[-1][0] != device.get("reported_at"):
            history.append((device.get("reported_at"), backlog))

    def device_problems(self, device: dict[str, Any]) -> list[dict[str, Any]]:
        self.record_device(device)
        device_id = device["device_id"]
        problems = []
        when = ""
        if not self._s.device_heartbeats:
            when = f"At the last hazard upload with a status ({clean(device.get('reported_at')) or 'time unknown'}): "

        def add(code: str, level: str, message: str) -> None:
            problems.append({"code": code, "level": level, "device_id": clean(device_id), "message": message})

        if self._s.device_heartbeats and not device.get("online"):
            add("device_offline", "error", f"Not seen since {clean(device.get('last_seen_at'))}")

        backlog = device.get("cache_backlog")
        values = [value for _, value in self._backlog.get(device_id, ())]
        if len(values) == self._s.backlog_growth_samples and all(a < b for a, b in zip(values, values[1:])):
            add("backlog_growing", "warning", f"{when}cache backlog rose from {values[0]} to {values[-1]}")
        if backlog is not None and backlog >= self._s.backlog_high:
            add("backlog_high", "warning", f"{when}{backlog} observations were waiting to upload")

        sensors = device.get("sensors")
        if not sensors:
            add("sensor_health_unknown", "info", "The device has not reported sensor health")
        for name, sensor in (sensors or {}).items():
            state = sensor.get("status")
            if state == "ok":
                continue
            last = clean(sensor.get("last_reading_at")) or "never"
            code, level = {
                "dead": ("sensor_dead", "error"),
                "degraded": ("sensor_degraded", "warning"),
            }.get(state, ("sensor_unknown", "info"))
            add(code, level, f"{when}sensor {clean(name, 100)}: {clean(state)}, last reading {last}")

        results = [result for _, result in self._comparisons.get(device_id, {}).values()]
        if repeated(results, self._s.disagreement_min_count):
            add(
                "camera_sensor_disagreement",
                "warning",
                f"Camera and sensors disagreed in {sum(results)} of the last {len(results)} comparable observations",
            )
        return problems
