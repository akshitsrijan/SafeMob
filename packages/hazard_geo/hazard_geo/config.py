"""Calibration and tuning inputs.

No field has a default. A forgotten value must fail here, not turn into a
plausible but wrong position on the map.

Every ``*_sigma_*`` is one standard deviation of a real error source.
Frame: metres, x forward, y left, z up, origin on the road below the camera.
"""
import json
import math
from dataclasses import dataclass, fields
from typing import Any, Dict, List, Tuple

MEASURED = "measured"
EXAMPLE = "example_not_measured"


class CalibrationError(ValueError):
    """A calibration value is missing or impossible."""


def _check(cond, message):
    if not cond:
        raise CalibrationError(message)


def _finite(obj):
    for f in fields(obj):
        v = getattr(obj, f.name)
        if f.type in (float, "float"):
            _check(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),
                   "%s.%s must be a finite number, got %r" % (type(obj).__name__, f.name, v))
            if "_sigma" in f.name:
                _check(v >= 0, "%s.%s must not be negative" % (type(obj).__name__, f.name))


@dataclass(frozen=True)
class CameraIntrinsics:
    """Pinhole model for the exact image size that the boxes refer to."""
    fx_px: float
    fy_px: float
    cx_px: float
    cy_px: float
    image_width_px: int
    image_height_px: int
    distortion: Tuple[float, ...]   # OpenCV k1, k2, p1, p2, k3. All 0 only if frames are rectified
    focal_sigma_px: float

    def __post_init__(self):
        _finite(self)
        _check(self.fx_px > 0 and self.fy_px > 0, "focal lengths must be positive")
        _check(self.image_width_px > 0 and self.image_height_px > 0, "image size must be positive")
        d = tuple(float(k) for k in self.distortion)
        _check(len(d) == 5 and all(math.isfinite(k) for k in d),
               "distortion must be the 5 numbers k1, k2, p1, p2, k3")
        object.__setattr__(self, "distortion", d)


@dataclass(frozen=True)
class CameraMount:
    height_m: float         # lens above the road
    pitch_down_deg: float   # positive = looking down
    roll_deg: float         # positive = clockwise seen from behind the camera
    yaw_left_deg: float     # positive = looking left of the car's forward axis
    height_sigma_m: float
    pitch_sigma_deg: float
    roll_sigma_deg: float
    yaw_sigma_deg: float

    def __post_init__(self):
        _finite(self)
        _check(self.height_m > 0, "camera height must be positive")
        _check(abs(self.pitch_down_deg) < 90, "camera pitch must be within +/-90 deg")


@dataclass(frozen=True)
class LidarMount:
    name: str               # contract name: "far" or "near"
    x_m: float              # lens position in the vehicle frame
    y_m: float
    z_m: float
    pitch_down_deg: float
    yaw_left_deg: float
    beam_fov_deg: float     # full cone angle
    min_range_m: float
    max_range_m: float
    height_sigma_m: float
    pitch_sigma_deg: float
    yaw_sigma_deg: float
    range_sigma_abs_m: float    # the larger of the two is used
    range_sigma_frac: float

    def __post_init__(self):
        _finite(self)
        _check(self.z_m > 0, "LiDAR height must be positive")
        _check(0 < self.min_range_m < self.max_range_m, "LiDAR range limits are wrong")
        _check(self.beam_fov_deg > 0, "LiDAR beam angle must be positive")


_AXES = ("+X", "-X", "+Y", "-Y", "+Z", "-Z")


@dataclass(frozen=True)
class ImuMount:
    """Which MPU6050 chip axis points forward and which points up."""
    forward_axis: str
    up_axis: str

    def __post_init__(self):
        _check(self.forward_axis in _AXES and self.up_axis in _AXES,
               "IMU axes must be one of " + ", ".join(_AXES))
        _check(self.forward_axis[1] != self.up_axis[1], "IMU forward and up must be different axes")


@dataclass(frozen=True)
class ErrorModel:
    """Error sources that are not part of one sensor's mounting."""
    bbox_sigma_px: float            # how far the detector's box edge is off
    road_pitch_sigma_deg: float     # braking, bumps and road gradient against a flat road
    time_sync_sigma_s: float        # camera / GPS / LiDAR timestamp mismatch
    max_lidar_age_s: float          # LiDAR reading further than this from the frame is ignored
    gps_uere_m: float               # horizontal error = HDOP x this
    gps_sigma_without_hdop_m: float     # used, and noted, when the receiver gives no accuracy
    gps_velocity_sigma_mps: float
    antenna_x_m: float              # GPS antenna in the vehicle frame
    antenna_y_m: float
    min_course_speed_mps: float     # GPS course below this speed is ignored
    gyro_bias_sigma_dps: float
    gyro_scale_sigma_frac: float
    max_gyro_gap_s: float           # longer spacing between gyro samples is a gap
    unmeasured_turn_sigma_dps: float    # heading drift while there is no gyro
    max_heading_sigma_deg: float    # beyond this the held heading is dropped
    acceleration_sigma_mps2: float  # growth of the error of a held speed
    gps_fresh_s: float              # up to this age the method is "gps"
    max_dead_reckoning_s: float     # after this there is no location

    def __post_init__(self):
        _finite(self)
        for n in ("gps_uere_m", "gps_sigma_without_hdop_m", "min_course_speed_mps",
                  "max_gyro_gap_s", "max_heading_sigma_deg", "max_dead_reckoning_s"):
            _check(getattr(self, n) > 0, n + " must be positive")
        _check(0 <= self.gps_fresh_s <= self.max_dead_reckoning_s,
               "gps_fresh_s must be between 0 and max_dead_reckoning_s")
        _check(self.max_lidar_age_s >= 0, "max_lidar_age_s must not be negative")


@dataclass(frozen=True)
class HazardGeoConfig:
    calibration_status: str     # MEASURED or EXAMPLE
    camera: CameraIntrinsics
    camera_mount: CameraMount
    lidars: Tuple[LidarMount, ...]
    imu: ImuMount
    errors: ErrorModel

    def __post_init__(self):
        _check(self.calibration_status in (MEASURED, EXAMPLE),
               "calibration_status must be %r or %r" % (MEASURED, EXAMPLE))
        object.__setattr__(self, "lidars", tuple(self.lidars))
        names = [m.name for m in self.lidars]
        _check(len(set(names)) == len(names) and set(names) <= {"far", "near"},
               "LiDAR names must be 'far' and 'near', each used once")


def _collect(cls, data, path, problems):
    if not isinstance(data, dict):
        problems.append(path + " (section missing)")
        return None
    known = {f.name for f in fields(cls)}
    for key in sorted(set(data) - known):
        if not key.startswith("_"):     # keys starting with _ are comments
            problems.append("%s.%s (unknown name)" % (path, key))
    out = {}
    for f in fields(cls):
        if data.get(f.name) is None:
            problems.append("%s.%s" % (path, f.name))
        else:
            out[f.name] = data[f.name]
    return out


def config_from_dict(data):
    # type: (Dict[str, Any]) -> HazardGeoConfig
    """Build a config, or raise one CalibrationError that lists every missing value."""
    problems = []   # type: List[str]
    parts = {}
    for key, cls in (("camera", CameraIntrinsics), ("camera_mount", CameraMount),
                     ("imu", ImuMount), ("errors", ErrorModel)):
        parts[key] = (cls, _collect(cls, data.get(key), key, problems))
    lidars = data.get("lidars")
    if not isinstance(lidars, list):
        problems.append("lidars (must be a list, empty if none is fitted)")
        lidars = []
    lidar_args = [_collect(LidarMount, d, "lidars[%d]" % i, problems) for i, d in enumerate(lidars)]
    if data.get("calibration_status") is None:
        problems.append("calibration_status")
    if problems:
        raise CalibrationError("calibration is incomplete, missing or wrong: " + ", ".join(problems))
    built = {k: cls(**args) for k, (cls, args) in parts.items()}
    return HazardGeoConfig(calibration_status=data["calibration_status"],
                           lidars=tuple(LidarMount(**a) for a in lidar_args), **built)


def load_config(path):
    # type: (str) -> HazardGeoConfig
    with open(path, encoding="utf-8") as fh:
        return config_from_dict(json.load(fh))
