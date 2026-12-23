"""Where the car was, and which way it faced, at the time of a camera frame."""
import math
from bisect import bisect_right
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .config import ErrorModel, ImuMount

GPS = "gps"
DEAD_RECKONING = "dead_reckoning"

_A = 6378137.0                  # WGS84
_E2 = 6.69437999014e-3
_STEP_S = 0.05
G = 9.80665


# ---------- geodesy ----------

def _radii(lat_deg):
    s = math.sin(math.radians(lat_deg))
    w = 1 - _E2 * s * s
    return _A * (1 - _E2) / w ** 1.5, _A / math.sqrt(w)


def offset_latlon(lat, lon, east_m, north_m):
    # type: (float, float, float, float) -> Tuple[float, float]
    """Move a WGS84 point by a short distance (tens to hundreds of metres)."""
    if not (abs(lat) < 89 and abs(lon) <= 180):
        raise ValueError("latitude or longitude out of range")
    m, n = _radii(lat)
    new_lon = lon + math.degrees(east_m / (n * math.cos(math.radians(lat))))
    return lat + math.degrees(north_m / m), (new_lon + 180) % 360 - 180


def east_north_m(lat1, lon1, lat2, lon2):
    # type: (float, float, float, float) -> Tuple[float, float]
    """Short vector from point 1 to point 2."""
    m, n = _radii((lat1 + lat2) / 2)
    dlon = (lon2 - lon1 + 180) % 360 - 180
    return (math.radians(dlon) * n * math.cos(math.radians((lat1 + lat2) / 2)),
            math.radians(lat2 - lat1) * m)


def vehicle_to_east_north(x_m, y_m, heading_deg):
    # type: (float, float, float) -> Tuple[float, float]
    """Heading is clockwise from true north; y is left."""
    h = math.radians(heading_deg)
    return x_m * math.sin(h) - y_m * math.cos(h), x_m * math.cos(h) + y_m * math.sin(h)


# ---------- IMU axes ----------

def imu_to_vehicle(mount, vector):
    # type: (ImuMount, Sequence[float]) -> Tuple[float, float, float]
    """MPU6050 chip axes to vehicle (forward, left, up).

    For the gyro the last value is the yaw rate, positive when turning LEFT,
    which makes the compass heading go down.
    """
    def unit(name):
        v = [0.0, 0.0, 0.0]
        v["XYZ".index(name[1])] = -1.0 if name[0] == "-" else 1.0
        return v
    f, u = unit(mount.forward_axis), unit(mount.up_axis)
    left = (u[1] * f[2] - u[2] * f[1], u[2] * f[0] - u[0] * f[2], u[0] * f[1] - u[1] * f[0])
    return tuple(sum(a * b for a, b in zip(ax, vector)) for ax in (f, left, u))


def vertical_g(mount, accel_mps2):
    # type: (ImuMount, Sequence[float]) -> float
    """Vertical acceleration in g with gravity removed: 0 at rest, negative when dropping."""
    return imu_to_vehicle(mount, accel_mps2)[2] / G - 1.0


# ---------- inputs and outputs ----------

@dataclass(frozen=True)
class GpsFix:
    t_s: float
    lat: float
    lon: float
    hdop: Optional[float]                   # None if the receiver output has none
    horizontal_accuracy_m: Optional[float]  # receiver's own estimate, used first


@dataclass(frozen=True)
class Heading:
    heading_deg: Optional[float]
    sigma_deg: Optional[float]
    source: Optional[str]       # "gps_course", "gyro_bridge" or "held"
    age_s: Optional[float]      # since the last good GPS course
    reason: str


@dataclass(frozen=True)
class Pose:
    """Antenna position. lat is None when there is no usable position."""
    lat: Optional[float]
    lon: Optional[float]
    method: Optional[str]
    fix_age_s: Optional[float]
    position_sigma_m: Optional[float]   # GPS and along-track errors
    travelled_m: float                  # since the fix. Heading error acts on this too
    heading: Heading
    speed_mps: Optional[float]
    reason: str
    notes: Tuple[str, ...]


@dataclass(frozen=True)
class Location:
    lat: Optional[float]
    lon: Optional[float]
    accuracy_m: Optional[float]     # root sum square of the east and north standard deviations
    method: Optional[str]
    reason: str
    notes: Tuple[str, ...]

    @property
    def ok(self):
        return self.lat is not None


def _index_after(rows, t):
    i = len(rows)       # queries are nearly always close to the newest row
    while i and rows[i - 1][0] > t:
        i -= 1
    return i


def _insert(rows, row, keep):
    rows.insert(_index_after(rows, row[0]), row)
    if len(rows) > keep:
        del rows[0]


def _latest(rows, t):
    i = _index_after(rows, t)
    return rows[i - 1] if i else None


class PoseTracker:
    """Feed it sensor readings, then ask for the pose at a frame's timestamp.

    All times are seconds on one clock (Unix UTC). Pass None for anything that
    was not measured. NMEA leaves the course empty when the car is slow: pass
    None then, not 0, because 0 means north.
    """

    def __init__(self, errors, imu):
        # type: (ErrorModel, ImuMount) -> None
        self._e = errors
        self._imu = imu
        self._fixes = []        # type: List[tuple]     t, GpsFix
        self._courses = []      # type: List[tuple]     t, deg, sigma
        self._speeds = []       # type: List[tuple]     t, m/s, sigma
        # t, left rate, turned left deg, seconds without gyro, absolute turn deg
        self._gyro_t = []       # type: List[float]
        self._gyro = []         # type: List[tuple]

    # ----- inputs. Each returns True if the reading was used -----

    def add_fix(self, fix):
        # type: (GpsFix) -> bool
        if fix.lat is None or fix.lon is None or not (abs(fix.lat) < 89 and abs(fix.lon) <= 180):
            return False
        if fix.lat == 0 and fix.lon == 0:   # firmware start value, not a position
            return False
        _insert(self._fixes, (fix.t_s, fix), 60)
        return True

    def add_gps_velocity(self, t_s, speed_mps, course_deg):
        # type: (float, Optional[float], Optional[float]) -> bool
        """Returns True only if the course was good enough to set the heading."""
        if speed_mps is None:
            return False
        s = self._e.gps_velocity_sigma_mps
        self.add_speed(t_s, speed_mps, s)
        if course_deg is None or speed_mps < self._e.min_course_speed_mps:
            return False
        self.add_heading(t_s, course_deg, math.degrees(math.atan2(s, speed_mps)))
        return True

    def add_heading(self, t_s, heading_deg, sigma_deg):
        # type: (float, float, float) -> None
        """A trusted heading from elsewhere, for example course_from_fixes()."""
        _insert(self._courses, (t_s, heading_deg % 360, sigma_deg), 600)

    def add_speed(self, t_s, speed_mps, sigma_mps):
        # type: (float, Optional[float], float) -> bool
        if speed_mps is None:
            return False
        _insert(self._speeds, (t_s, speed_mps, sigma_mps), 600)
        return True

    def add_gyro(self, t_s, gyro_xyz_dps):
        # type: (float, Optional[Sequence[float]]) -> bool
        """Raw chip axes in deg/s. Samples must arrive in time order."""
        if gyro_xyz_dps is None or (self._gyro_t and t_s <= self._gyro_t[-1]):
            return False
        rate = imu_to_vehicle(self._imu, gyro_xyz_dps)[2]
        if not self._gyro:
            row = (t_s, rate, 0.0, 0.0, 0.0)
        else:
            t0, r0, turned, gap, total = self._gyro[-1]
            dt = t_s - t0
            if dt <= self._e.max_gyro_gap_s:
                step = (rate + r0) / 2 * dt
                row = (t_s, rate, turned + step, gap, total + abs(step))
            else:
                row = (t_s, rate, turned, gap + dt, total)
        self._gyro_t.append(t_s)
        self._gyro.append(row)
        if len(self._gyro) > 40000:         # over 6 minutes at 100 Hz
            del self._gyro[:10000], self._gyro_t[:10000]
        return True

    # ----- outputs -----

    def _turn_state(self, t):
        """Turned angle, seconds without gyro and absolute turn, all up to time t."""
        i = bisect_right(self._gyro_t, t)
        if i == 0:      # before the first sample: all of it is without gyro
            if not self._gyro:
                return 0.0, t, 0.0
            t0, _, turned, gap, total = self._gyro[0]
            return turned, gap + t - t0, total
        t0, rate, turned, gap, total = self._gyro[i - 1]
        dt = t - t0
        if i < len(self._gyro):             # between two samples
            t1, r1 = self._gyro[i][:2]
            if t1 - t0 <= self._e.max_gyro_gap_s:
                step = (rate + (rate + (r1 - rate) * dt / (t1 - t0))) / 2 * dt
                return turned + step, gap, total + abs(step)
            return turned, gap + dt, total
        if dt <= self._e.max_gyro_gap_s:    # just after the newest sample
            return turned + rate * dt, gap, total + abs(rate * dt)
        return turned, gap + dt, total

    def heading_at(self, t_s):
        # type: (float) -> Heading
        anchor = _latest(self._courses, t_s)
        if anchor is None:
            return Heading(None, None, None, None, "no heading yet: the car has not moved fast enough")
        t0, course, s0 = anchor
        a, b = self._turn_state(t0), self._turn_state(t_s)
        age = t_s - t0
        blind = min(max(b[1] - a[1], 0.0), age)
        e = self._e
        sigma = math.sqrt(s0 ** 2 + (e.gyro_bias_sigma_dps * (age - blind)) ** 2
                          + (e.gyro_scale_sigma_frac * (b[2] - a[2])) ** 2
                          + (e.unmeasured_turn_sigma_dps * blind) ** 2)
        if sigma > e.max_heading_sigma_deg:
            return Heading(None, None, None, age,
                           "heading lost: last good GPS course was %.1f s ago" % age)
        if age == 0:
            source, why = "gps_course", "GPS course"
        elif blind < age / 2:
            source, why = "gyro_bridge", "GPS course %.1f s ago, turned with the gyro" % age
        else:
            source, why = "held", "GPS course %.1f s ago, held without gyro" % age
        return Heading((course - (b[0] - a[0])) % 360, sigma, source, age, why)

    def speed_at(self, t_s):
        # type: (float) -> Tuple[Optional[float], Optional[float]]
        """Last known speed and its error, which grows while it is held."""
        row = _latest(self._speeds, t_s)
        if row is None or t_s - row[0] > self._e.max_dead_reckoning_s:
            return None, None
        return row[1], row[2] + self._e.acceleration_sigma_mps2 * (t_s - row[0])

    def pose_at(self, t_s):
        # type: (float) -> Pose
        e = self._e
        heading = self.heading_at(t_s)
        speed, _ = self.speed_at(t_s)
        notes = []

        def none(reason, age=None):
            return Pose(None, None, None, age, None, 0.0, heading, speed, reason, tuple(notes))

        row = _latest(self._fixes, t_s)
        if row is None:
            return none("no GPS fix before this frame")
        fix = row[1]
        age = t_s - fix.t_s
        if age > e.max_dead_reckoning_s:
            return none("GPS fix is %.1f s old, too old to use" % age, age)

        if fix.horizontal_accuracy_m is not None and fix.horizontal_accuracy_m > 0:
            sigma = fix.horizontal_accuracy_m
        elif fix.hdop is not None and fix.hdop > 0:     # firmware prints 0 for a missing HDOP
            sigma = fix.hdop * e.gps_uere_m
        else:
            sigma = e.gps_sigma_without_hdop_m
            notes.append("GPS gave no accuracy or HDOP, configured error used")

        # Move the fix forward to the frame time
        east = north = dist = along = 0.0
        steps = int(math.ceil(age / _STEP_S)) if age > 0 else 0
        for i in range(steps):
            dt = age / steps
            t = fix.t_s + (i + 0.5) * dt
            v, sv = self.speed_at(t)
            h = self.heading_at(t)
            if v is None:
                return none("speed not known, so the fix cannot be moved to the frame time", age)
            if h.heading_deg is None:
                h = heading         # a course that arrived just after the fix
            if h.heading_deg is None:
                return none(h.reason, age)
            de, dn = vehicle_to_east_north(v * dt, 0.0, h.heading_deg)
            east, north, dist, along = east + de, north + dn, dist + abs(v) * dt, along + sv * dt
        lat, lon = offset_latlon(fix.lat, fix.lon, east, north)
        if speed is None:
            notes.append("speed unknown, so timing error is not in the accuracy")
        sync = e.time_sync_sigma_s * abs(speed or 0.0)
        method = GPS if age <= e.gps_fresh_s else DEAD_RECKONING
        return Pose(lat, lon, method, age, math.sqrt(sigma ** 2 + along ** 2 + sync ** 2),
                    dist, heading, speed, "GPS fix %.1f s old" % age, tuple(notes))


def course_from_fixes(first, second, position_sigma_m):
    # type: (GpsFix, GpsFix, float) -> Optional[Tuple[float, float]]
    """Course and its error from two fixes, for firmware that prints no course.

    position_sigma_m is the error of one fix RELATIVE to the other, including
    the rounding of printed coordinates. None if the fixes are too close together.
    """
    east, north = east_north_m(first.lat, first.lon, second.lat, second.lon)
    dist = math.hypot(east, north)
    noise = math.sqrt(2) * position_sigma_m
    if second.t_s <= first.t_s or dist <= 3 * noise:
        return None
    return math.degrees(math.atan2(east, north)) % 360, math.degrees(math.atan2(noise, dist))


def locate_on_map(errors, position, pose):
    # type: (ErrorModel, object, Pose) -> Location
    """Vehicle-frame position plus pose to latitude and longitude."""
    notes = tuple(position.notes) + tuple(pose.notes)
    for bad, reason in ((not position.ok, position.reason), (pose.lat is None, pose.reason),
                        (pose.heading.heading_deg is None, pose.heading.reason)):
        if bad:
            return Location(None, None, None, None, reason, notes)
    dx, dy = position.x_m - errors.antenna_x_m, position.y_m - errors.antenna_y_m
    lat, lon = offset_latlon(pose.lat, pose.lon,
                             *vehicle_to_east_north(dx, dy, pose.heading.heading_deg))
    # One heading error swings both the hazard and the path driven since the fix
    lever = math.hypot(dx, dy) + pose.travelled_m
    swing = 2 * lever * math.sin(math.radians(min(pose.heading.sigma_deg, 180.0)) / 2)
    accuracy = math.sqrt(pose.position_sigma_m ** 2 + position.accuracy_m ** 2 + swing ** 2)
    return Location(lat, lon, accuracy, pose.method,
                    "%s; heading: %s; %s" % (pose.reason, pose.heading.reason, position.reason), notes)
