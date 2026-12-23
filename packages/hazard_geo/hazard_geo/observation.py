"""Put the results into the hazard observation of the shared contract."""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Sequence

from .config import MEASURED, HazardGeoConfig
from .evidence import Confidence, ImuResult
from .pose import Location, Pose
from .position import VehiclePosition, valid_range
from .rules import HazardClass, Severity


def _r(value, digits):
    return None if value is None else round(value, digits)


def utc_iso(t_s):
    # type: (float) -> str
    ms = int(round(t_s * 1000))
    base = datetime.fromtimestamp(ms // 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return "%s.%03dZ" % (base, ms % 1000)


def build_observation(cfg, source, device_id, model_version, t_s, hazard, bbox_xyxy_px, confidence,
                      severity, position, location, pose, lidar_ranges_m, imu, observation_id=None):
    # type: (HazardGeoConfig, str, str, str, float, HazardClass, Sequence[float], Confidence, Severity, VehiclePosition, Location, Pose, Mapping[str, Optional[float]], Optional[ImuResult], Optional[str]) -> Dict[str, Any]
    """Contract dictionary. Anything not measured is None.

    Severity is the hazard's own level. Send severity.level and severity.reason as
    `alert` in the live stream message: it depends on this car's speed.

    Refuses to label an observation "live" while the calibration is only an example.
    """
    if source not in ("live", "replay", "external", "mock"):
        raise ValueError("unknown source %r" % (source,))
    if source == "live" and cfg.calibration_status != MEASURED:
        raise ValueError("calibration is not measured, so observations cannot be labelled live")
    mounts = {m.name: m for m in cfg.lidars}

    def lidar(name):
        rng = lidar_ranges_m.get(name)
        return _r(valid_range(mounts[name], rng) if name in mounts else None, 3)

    return {
        "observation_id": observation_id or str(uuid.uuid4()),
        "device_id": device_id,
        "source": source,
        "detected_at": utc_iso(t_s),
        "hazard_class": hazard.name,
        "kind": hazard.kind,
        "confidence": {"vision": _r(confidence.vision, 4), "fused": _r(confidence.fused, 4)},
        "severity": {"level": severity.level_without_stopping,
                     "reason": severity.reason_without_stopping},
        "position_vehicle_m": None if not position.ok else {
            "x": _r(position.x_m, 3), "y": _r(position.y_m, 3), "z": _r(position.z_m, 3)},
        "location": None if not location.ok else {
            "lat": _r(location.lat, 7), "lon": _r(location.lon, 7),
            "accuracy_m": _r(location.accuracy_m, 2), "method": location.method},
        "heading_deg": None if pose.heading.heading_deg is None
        else round(pose.heading.heading_deg, 1) % 360,
        "speed_mps": None if pose.speed_mps is None else round(abs(pose.speed_mps), 2),
        "evidence": {
            "lidar_far_m": lidar("far"),   # None for a dropout
            "lidar_near_m": lidar("near"),
            "imu_z_peak_g": _r(imu.z_peak_g, 3) if imu is not None else None,
            "imu_confirmed": imu.confirmed if imu is not None else None,
        },
        "bbox_xyxy_px": [round(max(float(c), 0.0), 1) for c in bbox_xyxy_px],
        "model_version": model_version,
    }
