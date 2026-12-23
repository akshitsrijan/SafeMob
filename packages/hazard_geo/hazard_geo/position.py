"""Bounding box (and LiDAR) to a point in the vehicle frame, with its error."""
import math
from dataclasses import dataclass, replace
from typing import Optional, Sequence, Tuple

from .config import CameraIntrinsics, CameraMount, HazardGeoConfig, LidarMount

CAMERA = "camera_ground_plane"
LIDAR = "lidar_range"


@dataclass(frozen=True)
class LidarReading:
    name: str                   # "far" or "near"
    range_m: Optional[float]    # slant range. None = dropout
    t_s: float


@dataclass(frozen=True)
class VehiclePosition:
    """x_m is None when the hazard could not be placed; `reason` then says why.

    z_m is None unless something measured it. The camera alone only assumes a
    flat road, which is not a height measurement.
    """
    x_m: Optional[float]
    y_m: Optional[float]
    z_m: Optional[float]
    x_sigma_m: Optional[float]
    y_sigma_m: Optional[float]
    z_sigma_m: Optional[float]
    method: Optional[str]       # CAMERA or LIDAR
    lidar_name: Optional[str]
    reason: str
    notes: Tuple[str, ...]

    @property
    def ok(self):
        return self.x_m is not None

    @property
    def accuracy_m(self):
        # type: () -> Optional[float]
        """Horizontal error: root sum square of the x and y standard deviations."""
        return None if self.x_sigma_m is None else math.hypot(self.x_sigma_m, self.y_sigma_m)


# ---------- camera ----------

def _axes(m):
    """Camera forward, right and down as vectors in the vehicle frame."""
    p, r, w = (math.radians(a) for a in (m.pitch_down_deg, m.roll_deg, m.yaw_left_deg))
    f = (math.cos(p) * math.cos(w), math.cos(p) * math.sin(w), -math.sin(p))
    r0 = (math.sin(w), -math.cos(w), 0.0)
    d0 = (f[1] * r0[2] - f[2] * r0[1], f[2] * r0[0] - f[0] * r0[2], f[0] * r0[1] - f[1] * r0[0])
    c, s = math.cos(r), math.sin(r)
    right = tuple(c * a + s * b for a, b in zip(r0, d0))
    down = tuple(c * b - s * a for a, b in zip(r0, d0))
    return f, right, down


def _distort(cam, x, y):
    k1, k2, p1, p2, k3 = cam.distortion
    r2 = x * x + y * y
    g = 1 + r2 * (k1 + r2 * (k2 + r2 * k3))
    return (x * g + 2 * p1 * x * y + p2 * (r2 + 2 * x * x),
            y * g + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y)


def _undistort(cam, xd, yd):
    if not any(cam.distortion):
        return xd, yd
    x, y = xd, yd
    for _ in range(50):
        ex, ey = _distort(cam, x, y)
        ex, ey = ex - xd, ey - yd
        x, y = x - ex, y - ey
        if not (abs(x) < 1e3 and abs(y) < 1e3):
            return None
        if abs(ex) + abs(ey) < 1e-9:
            return x, y
    return None


def pixel_ray(cam, mount, u, v):
    # type: (CameraIntrinsics, CameraMount, float, float) -> Optional[Tuple[float, float, float]]
    """Direction of a pixel in the vehicle frame, or None if the lens model fails there."""
    n = _undistort(cam, (u - cam.cx_px) / cam.fx_px, (v - cam.cy_px) / cam.fy_px)
    if n is None:
        return None
    f, r, d = _axes(mount)
    return tuple(f[i] + n[0] * r[i] + n[1] * d[i] for i in range(3))


def project(cam, mount, point):
    # type: (CameraIntrinsics, CameraMount, Sequence[float]) -> Optional[Tuple[float, float]]
    """Vehicle-frame point to pixel, or None if it is behind the camera."""
    rel = (point[0], point[1], point[2] - mount.height_m)
    f, r, d = _axes(mount)
    depth, across, below = (sum(a * b for a, b in zip(rel, ax)) for ax in (f, r, d))
    if depth <= 1e-6:
        return None
    x, y = _distort(cam, across / depth, below / depth)
    return cam.cx_px + cam.fx_px * x, cam.cy_px + cam.fy_px * y


def _ground(cam, mount, u, v):
    """Where the pixel's ray meets the flat road, or None at or above the horizon."""
    ray = pixel_ray(cam, mount, u, v)
    if ray is None or ray[2] >= -1e-9 or ray[0] <= 0:
        return None
    s = mount.height_m / -ray[2]
    return s * ray[0], s * ray[1]


def _spread(func, centre, sources):
    """Propagate each error source through func by moving it one sigma both ways.

    The larger side is kept, because the error grows much faster towards the
    horizon than away from it. None if any source can push the point off the road.
    """
    sx = sy = 0.0
    for name, sigma in sources:
        if sigma == 0:
            continue
        moved = [func(name, sign * sigma) for sign in (1, -1)]
        if None in moved:
            return None
        sx += max(abs(m[0] - centre[0]) for m in moved) ** 2
        sy += max(abs(m[1] - centre[1]) for m in moved) ** 2
    return math.sqrt(sx), math.sqrt(sy)


def _camera_position(cfg, u, v, clipped):
    cam, mount, err = cfg.camera, cfg.camera_mount, cfg.errors

    def at(name, delta):
        c, m, du, dv = cam, mount, 0.0, 0.0
        if name == "u":
            du = delta
        elif name == "v":
            dv = delta
        elif name == "focal":
            c = replace(cam, fx_px=cam.fx_px + delta, fy_px=cam.fy_px + delta)
        else:
            if name == "height_m" and mount.height_m + delta <= 0:
                return None
            m = replace(mount, **{name: getattr(mount, name) + delta})
        return _ground(c, m, u + du, v + dv)

    centre = _ground(cam, mount, u, v)
    if centre is None:
        return None, "box bottom is at or above the horizon, so it has no point on the road"
    spread = _spread(at, centre, (
        ("u", err.bbox_sigma_px), ("v", err.bbox_sigma_px), ("focal", cam.focal_sigma_px),
        ("height_m", mount.height_sigma_m),
        ("pitch_down_deg", math.hypot(mount.pitch_sigma_deg, err.road_pitch_sigma_deg)),
        ("roll_deg", mount.roll_sigma_deg), ("yaw_left_deg", mount.yaw_sigma_deg)))
    if spread is None:
        return None, "box bottom is within one sigma of the horizon, so the distance is unbounded"
    sx, sy = spread
    if clipped:     # the real contact point is somewhere between the car and this point
        sx = math.hypot(sx, centre[0] / math.sqrt(3))
    return (centre[0], centre[1], sx, sy), ""


# ---------- LiDAR ----------

def _beam(m, d_pitch=0.0, d_yaw=0.0):
    p, w = math.radians(m.pitch_down_deg + d_pitch), math.radians(m.yaw_left_deg + d_yaw)
    return math.cos(p) * math.cos(w), math.cos(p) * math.sin(w), -math.sin(p)


def lidar_point(m, range_m):
    # type: (LidarMount, float) -> Tuple[float, float, float]
    """Vehicle-frame point hit by the centre of the beam."""
    b = _beam(m)
    return m.x_m + range_m * b[0], m.y_m + range_m * b[1], m.z_m + range_m * b[2]


def lidar_range_sigma(m, range_m):
    # type: (LidarMount, float) -> float
    return max(m.range_sigma_abs_m, m.range_sigma_frac * range_m)


def valid_range(m, range_m):
    # type: (LidarMount, Optional[float]) -> Optional[float]
    """The range, or None for a dropout. A TF Mini S reports 0 when it has no echo."""
    if range_m is None or not math.isfinite(range_m):
        return None
    return range_m if m.min_range_m <= range_m <= m.max_range_m else None


def footprint_half_length(m):
    # type: (LidarMount) -> float
    """Half the length of road lit by the beam cone, limited by the sensor's range."""
    def reach(deg):
        if deg <= 0:
            return m.max_range_m
        return min(m.z_m / math.tan(math.radians(deg)), m.max_range_m) if deg < 90 else 0.0
    half = m.beam_fov_deg / 2
    return (reach(m.pitch_down_deg - half) - reach(m.pitch_down_deg + half)) / 2


def _lidar_position(cfg, m, rng, box, age_s, speed_mps, on_surface, notes):
    """(x, y, z, sx, sy, sz) if the box covers the beam, else None."""
    cam, mount, err = cfg.camera, cfg.camera_mount, cfg.errors
    hit = lidar_point(m, rng)
    px = project(cam, mount, hit)
    if px is None or not (box[0] <= px[0] <= box[2] and box[1] <= px[1] <= box[3]):
        return None
    x = hit[0]
    p = math.radians(m.pitch_down_deg)
    s_rng = lidar_range_sigma(m, rng)
    s_pitch = math.radians(math.hypot(m.pitch_sigma_deg, err.road_pitch_sigma_deg))
    s_age = err.time_sync_sigma_s if age_s is None else math.hypot(err.time_sync_sigma_s, age_s)
    moved = 0.0
    if speed_mps is not None:
        moved = abs(speed_mps) * s_age
    else:
        notes.append("speed unknown, so LiDAR timing error is not in the accuracy")
    strip = footprint_half_length(m) / math.sqrt(3) if on_surface else 0.0
    sx = math.sqrt((s_rng * math.cos(p)) ** 2 + (rng * math.sin(p) * s_pitch) ** 2
                   + moved ** 2 + strip ** 2)
    sz = math.sqrt((s_rng * math.sin(p)) ** 2 + (rng * math.cos(p) * s_pitch) ** 2
                   + m.height_sigma_m ** 2)
    # The beam gives the distance. The box centre gives the bearing, since the
    # beam may hit any part of the object.
    u, v = (box[0] + box[2]) / 2, box[3]

    def bearing(cam_, mount_, du):
        ray = pixel_ray(cam_, mount_, u + du, v)
        return None if ray is None or ray[0] <= 1e-6 else ray[1] / ray[0]

    b = bearing(cam, mount, 0.0)
    b_px = bearing(cam, mount, err.bbox_sigma_px)
    b_f = bearing(replace(cam, fx_px=cam.fx_px + cam.focal_sigma_px), mount, 0.0)
    b_r = bearing(cam, replace(mount, roll_deg=mount.roll_deg + mount.roll_sigma_deg), 0.0)
    if None in (b, b_px, b_f, b_r):
        return None
    sy = math.sqrt(x * x * ((b_px - b) ** 2 + (b_f - b) ** 2 + (b_r - b) ** 2
                            + (math.radians(mount.yaw_sigma_deg) * (1 + b * b)) ** 2)
                   + (b * sx) ** 2)
    return x, x * b, hit[2], sx, sy, sz


# ---------- public ----------

def locate_in_vehicle(cfg, bbox_xyxy_px, image_size_px, on_surface, lidar_readings, t_s, speed_mps):
    # type: (HazardGeoConfig, Sequence[float], Tuple[int, int], bool, Sequence[LidarReading], float, Optional[float]) -> VehiclePosition
    """Place one detection in the vehicle frame.

    on_surface: True for hazards in or on the road surface (pothole, speed
    bump, manhole, water). The LiDAR then lights a long strip of road and the
    hazard may be anywhere in it, which is added to the error.
    """
    notes = []

    def failed(reason):
        return VehiclePosition(None, None, None, None, None, None, None, None, reason, tuple(notes))

    cam, mount = cfg.camera, cfg.camera_mount
    if tuple(image_size_px) != (cam.image_width_px, cam.image_height_px):
        raise ValueError("box is for a %sx%s image but the calibration is for %dx%d" % (
            image_size_px[0], image_size_px[1], cam.image_width_px, cam.image_height_px))
    box = tuple(float(c) for c in bbox_xyxy_px)
    if len(box) != 4 or not all(math.isfinite(c) for c in box) or box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox must be x1, y1, x2, y2 with x1 < x2 and y1 < y2, got %r" % (bbox_xyxy_px,))

    clipped = box[3] >= cam.image_height_px - 1
    if clipped:
        notes.append("box touches the bottom of the image, so the hazard may be closer")
    if box[0] <= 0 or box[2] >= cam.image_width_px - 1:
        notes.append("box touches the side of the image, so its centre may be off")
    camera, why = _camera_position(cfg, (box[0] + box[2]) / 2, box[3], clipped)

    best, best_name = None, None
    mounts = {m.name: m for m in cfg.lidars}
    for r in lidar_readings:
        m = mounts.get(r.name)
        if m is None:
            raise ValueError("no LiDAR named %r in the calibration" % (r.name,))
        rng = valid_range(m, r.range_m)
        if rng is None:
            notes.append("LiDAR %s: no valid range" % r.name)
            continue
        age = abs(t_s - r.t_s)
        if age > cfg.errors.max_lidar_age_s:
            notes.append("LiDAR %s: reading is %.2f s from the frame, ignored" % (r.name, age))
            continue
        got = _lidar_position(cfg, m, rng, box, age, speed_mps, on_surface, notes)
        if got and (best is None or got[3] < best[3]):
            best, best_name = got, r.name

    if best is None:
        if camera is None:
            return failed(why)
        x, y, sx, sy = camera
        return VehiclePosition(x, y, None, sx, sy, None, CAMERA, None,
                               "distance from the box bottom on an assumed flat road", tuple(notes))

    x, y, z, sx, sy, sz = best
    if camera is None:
        notes.append("camera distance not available: " + why)
    else:
        gap = abs(camera[0] - x)
        if gap > 3 * math.hypot(sx, camera[2]):
            notes.append("camera and LiDAR distances disagree by %.1f m" % gap)
            sx = math.hypot(sx, gap)
    return VehiclePosition(x, y, z, sx, sy, sz, LIDAR, best_name,
                           "distance from LiDAR %s, bearing from the camera" % best_name, tuple(notes))
