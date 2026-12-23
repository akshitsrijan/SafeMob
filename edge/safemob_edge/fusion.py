"""Joins camera detections with LiDAR, IMU and GPS, using packages/hazard_geo.

One hazard seen in many frames becomes one observation. A live alert goes out
as soon as the hazard is certain enough. The stored observation is finished
after the car has passed, when the IMU has had its say. Both have the same id.

No threads and no clock in here: every call gets its time, so a recorded drive
always gives the same result.
"""
import math
import uuid
from collections import deque
from dataclasses import dataclass
from statistics import median

from hazard_geo import (MEASURED, STARTING_RULES_NOT_CALIBRATED, STARTING_WEIGHTS_NOT_CALIBRATED,
                        GpsFix, ImuSample, LidarReading, PoseTracker, assess_severity,
                        build_observation, confirm_with_imu, course_from_fixes, crossing_window,
                        fuse_confidence, hazard_class, lidar_profile, locate_in_vehicle,
                        locate_on_map, vertical_g)
from hazard_geo.observation import utc_iso
from hazard_geo.pose import east_north_m

LEVELS = ("low", "medium", "high", "critical")


@dataclass(frozen=True)
class Tuning:
    """Starting values, not calibrated on real drives."""
    front_axle_x_m: float = 0.8         # front axle ahead of the camera
    imu_min_peak_g: float = 0.3
    min_hits: int = 2                   # frames before a hazard counts
    sure_confidence: float = 0.75       # one frame is enough above this
    max_distance_m: float = 40.0
    lost_after_s: float = 1.5           # no longer in view
    max_wait_s: float = 12.0            # for the car to reach the hazard
    min_imu_rate_hz: float = 10.0       # slower than this cannot show a bump
    pass_every_m: float = 5.0


class Track:
    def __init__(self, hazard, t):
        self.id = str(uuid.uuid4())
        self.hazard = hazard
        self.first_t = self.last_t = t
        self.hits = 0
        self.best = None        # most accurate sighting: what gets stored
        self.last = None        # newest sighting: used for matching and timing
        self.vision = 0.0
        self.profile = None     # deepest LiDAR profile that agrees with the class
        self.alerted = None     # level of the last live alert


class Sighting:
    def __init__(self, t, det, position, location, pose, ranges, travelled):
        self.t, self.det, self.position, self.location = t, det, position, location
        self.pose, self.ranges, self.travelled = pose, ranges, travelled


def _overlap(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    both = w * h
    return both / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both)


class Fusion:
    """on_live(observation, alert or None) and on_store(observation) are called back."""

    def __init__(self, cfg, device_id, model_version, on_live, on_store, on_pass=None,
                 simulated=False, tuning=Tuning()):
        self.cfg, self.tuning = cfg, tuning
        self.device_id, self.model_version = device_id, model_version
        # Hardware without a measured calibration must not reach the live map. The backend keeps
        # "replay" apart from live data.
        self.source = "mock" if simulated else "live" if cfg.calibration_status == MEASURED else "replay"
        self._on_live, self._on_store, self._on_pass = on_live, on_store, on_pass
        self.poses = PoseTracker(cfg.errors, cfg.imu)
        self.reading = None
        self.unknown_classes = set()
        self._tracks = []
        self._lidar = {m.name: deque(maxlen=400) for m in cfg.lidars}
        self._imu = deque(maxlen=4000)
        self._imu_times = deque(maxlen=40)
        self._fixes = deque(maxlen=40)
        self._travelled = 0.0
        self._last_t = None
        self._last_pass = None

    # ---------- sensors ----------

    def add_reading(self, r):
        self.reading = r
        speed, _ = self.poses.speed_at(r.t_s)
        if self._last_t is not None and speed:
            self._travelled += speed * min(max(r.t_s - self._last_t, 0.0), 1.5)
        self._last_t = r.t_s
        for name, value in (("far", r.far_m), ("near", r.near_m)):
            if name in self._lidar:
                self._lidar[name].append((r.t_s, value))
        if r.gyro_dps is not None:
            self.poses.add_gyro(r.t_s, r.gyro_dps)
        if r.accel_mps2 is not None:
            self._imu_times.append(r.t_s)
            seen = [vertical_g(self.cfg.imu, r.accel_mps2)]
            if r.accel_min is not None and r.accel_max is not None:
                seen += [vertical_g(self.cfg.imu, r.accel_max), vertical_g(self.cfg.imu, r.accel_min)]
            # highest first, so a rise and drop inside one reading keep a sensible order
            for g in (max(seen), min(seen)):
                self._imu.append(ImuSample(r.t_s, g))
        self._add_gps(r)

    def _add_gps(self, r):
        if r.speed_mps is not None:
            self.poses.add_gps_velocity(r.t_s, r.speed_mps, r.course_deg)
        if r.lat is None or r.lon is None:
            return
        t = r.t_s - r.fix_age_s
        if self._fixes and (t <= self._fixes[-1].t_s + 0.02 or
                            (r.lat, r.lon) == (self._fixes[-1].lat, self._fixes[-1].lon)
                            and t - self._fixes[-1].t_s < 0.9):
            return                                      # the same fix again
        fix = GpsFix(t, r.lat, r.lon, r.hdop, None)
        if not self.poses.add_fix(fix):
            return
        self._fixes.append(fix)
        if r.course_deg is None:                        # firmware that prints no course
            for old in reversed(self._fixes):
                if t - old.t_s > 4:
                    break
                course = course_from_fixes(old, fix, 1.0)
                if course:
                    self.poses.add_heading(t, course[0], course[1])
                    break

    def _ranges(self, t):
        """Newest range of each LiDAR near time t, and its plain-road baseline."""
        out = {}
        for name, rows in self._lidar.items():
            near = min(rows, key=lambda row: abs(row[0] - t)) if rows else None
            road = [v for at, v in rows if v is not None and t - 4 <= at < t - 0.3]
            out[name] = (near[0] if near else t, near[1] if near else None,
                         median(road) if len(road) >= 10 else None)
        return out

    def _imu_samples(self):
        """Empty when readings come too slowly to show a bump, so "not checked" is reported."""
        times = self._imu_times
        if len(times) < 10 or (len(times) - 1) / max(times[-1] - times[0], 1e-6) < self.tuning.min_imu_rate_hz:
            return []
        return list(self._imu)

    # ---------- camera ----------

    def add_frame(self, t, detections, size):
        pose = self.poses.pose_at(t)
        ranges = self._ranges(t)
        readings = [LidarReading(n, r, at) for n, (at, r, _) in ranges.items()]
        used = set()
        for det in sorted(detections, key=lambda d: -d.confidence):
            try:
                hazard = hazard_class(det.name)
            except KeyError:
                self.unknown_classes.add(det.name)      # no rule for it: never guess one
                continue
            position = locate_in_vehicle(self.cfg, det.box, size, hazard.on_surface, readings, t,
                                         pose.speed_mps)
            if position.ok and position.x_m > self.tuning.max_distance_m:
                continue
            sight = Sighting(t, det, position, locate_on_map(self.cfg.errors, position, pose), pose,
                             ranges, self._travelled)
            track = self._match(sight, hazard, used)
            if track is None:
                track = Track(hazard, t)
                self._tracks.append(track)
            used.add(track.id)
            self._update(track, sight)
        self._add_pass(t, pose)
        self.tick(t)

    def _match(self, s, hazard, used):
        best, best_gap = None, 1.0
        for track in self._tracks:
            old = track.last
            if track.id in used or track.hazard.name != hazard.name or \
                    s.t - track.last_t > self.tuning.lost_after_s:
                continue
            if s.position.ok and old.position.ok:
                a, b = s.position, old.position
                moved = s.travelled - old.travelled if s.pose.speed_mps is not None else 0.0
                # Along the road the camera is much less certain than across it.
                along = max(2.5, min(2 * math.hypot(a.x_sigma_m, b.x_sigma_m), 10.0))
                across = 1.2 if hazard.kind == "static" else 2.0
                gap = max(abs(a.x_m - (b.x_m - moved)) / along,
                          abs(a.y_m - b.y_m) / max(across, 2 * math.hypot(a.y_sigma_m, b.y_sigma_m)))
            else:
                gap = 1.0 - _overlap(s.det.box, old.det.box) + 0.5
            if gap < best_gap:
                best, best_gap = track, gap
        return best

    def _update(self, track, s):
        track.hits += 1
        track.last_t, track.last = s.t, s
        track.vision = max(track.vision, s.det.confidence)
        name = s.position.lidar_name
        if name:
            mount = [m for m in self.cfg.lidars if m.name == name][0]
            profile = lidar_profile(mount, s.ranges[name][1], s.ranges[name][2])
            agrees = profile.height_m is not None and (profile.height_m < 0) == (track.hazard.shape == "hole")
            if agrees and (track.profile is None or abs(profile.height_m) > abs(track.profile.height_m)):
                track.profile = profile

        def quality(x):
            return (x.location.ok, x.position.ok, -(x.position.accuracy_m or 0.0))
        if track.best is None or quality(s) >= quality(track.best):
            track.best = s
        if track.hits >= self.tuning.min_hits or s.det.confidence >= self.tuning.sure_confidence:
            severity = self._severity(track, s)
            if track.alerted is None or LEVELS.index(severity.level) > LEVELS.index(track.alerted):
                track.alerted = severity.level
                self._on_live(self._observation(track, s, severity, None),
                              {"level": severity.level, "reason": severity.reason})

    def _severity(self, track, s):
        p, pr = s.position, track.profile
        return assess_severity(track.hazard, pr.depth_mm if pr else None, pr.depth_sigma_mm if pr else None,
                               True, None, p.x_m, p.y_m, p.x_sigma_m, p.y_sigma_m, s.pose.speed_mps,
                               STARTING_RULES_NOT_CALIBRATED)

    def _observation(self, track, s, severity, imu):
        confidence = fuse_confidence(track.hazard, track.vision, track.profile, s.position.lidar_name is not None,
                                     imu, STARTING_WEIGHTS_NOT_CALIBRATED)
        return build_observation(self.cfg, self.source, self.device_id, self.model_version, s.t, track.hazard,
                                 s.det.box, confidence, severity, s.position, s.location, s.pose,
                                 {n: r[1] for n, r in s.ranges.items()}, imu, track.id)

    # ---------- finishing ----------

    def _window(self, track):
        s = track.last
        speed, sigma = self.poses.speed_at(s.t)
        return crossing_window(s.t, s.position.x_m, s.position.x_sigma_m, speed, sigma,
                               self.tuning.front_axle_x_m)

    def tick(self, t):
        """Finish hazards that the car has passed or that left the view."""
        keep = []
        for track in self._tracks:
            if t - track.last_t <= self.tuning.lost_after_s:
                keep.append(track)
                continue
            checks_imu = track.hazard.shape in ("hole", "bump")
            window = self._window(track) if checks_imu else None
            if window and t < window[1] + 0.3 and t - track.last_t < self.tuning.max_wait_s:
                keep.append(track)
                continue
            self._finish(track, window)
        self._tracks = keep

    def flush(self):
        """End of the drive: finish everything that is still open."""
        for track in self._tracks:
            self._finish(track, self._window(track) if track.hazard.shape in ("hole", "bump") else None)
        self._tracks = []

    def _finish(self, track, window):
        if track.alerted is None or track.hazard.kind != "static":
            return          # never certain, or a moving hazard, which is not a map hazard
        samples = self._imu_samples()
        if window:
            # The sample list must reach past the window, but not far: later bumps are not this one.
            samples = [s for s in samples if window[0] - 1 <= s.t_s <= window[1] + 0.5]
        imu = confirm_with_imu(track.hazard, samples, window, self.tuning.imu_min_peak_g)
        observation = self._observation(track, track.best, self._severity(track, track.best), imu)
        self._on_store(observation)
        self._on_live(observation, None)

    def _add_pass(self, t, pose):
        """Points driven with the detector running, which is how a repaired hazard gets resolved."""
        if not self._on_pass or pose.lat is None or pose.heading.heading_deg is None:
            return
        if self._last_pass:
            east, north = east_north_m(self._last_pass[0], self._last_pass[1], pose.lat, pose.lon)
            if math.hypot(east, north) < self.tuning.pass_every_m:
                return
        elif not pose.speed_mps:
            return
        self._last_pass = (pose.lat, pose.lon)
        self._on_pass({"device_id": self.device_id, "source": self.source, "passed_at": utc_iso(t),
                       "lat": round(pose.lat, 7), "lon": round(pose.lon, 7),
                       "accuracy_m": round(pose.position_sigma_m, 2),
                       "heading_deg": round(pose.heading.heading_deg, 1) % 360})

    # ---------- telemetry ----------

    def telemetry(self, t):
        pose, r = self.poses.pose_at(t), self.reading
        fresh = r is not None and t - r.t_s < 2.5
        return {
            "device_id": self.device_id, "source": self.source, "measured_at": utc_iso(t),
            "location": None if pose.lat is None else {
                "lat": round(pose.lat, 7), "lon": round(pose.lon, 7),
                "accuracy_m": round(pose.position_sigma_m, 2), "method": pose.method},
            "heading_deg": None if pose.heading.heading_deg is None else round(pose.heading.heading_deg, 1) % 360,
            "speed_mps": None if pose.speed_mps is None else round(pose.speed_mps, 2),
            "lidar_far_m": r.far_m if fresh else None, "lidar_near_m": r.near_m if fresh else None,
            "imu_z_g": round(vertical_g(self.cfg.imu, r.accel_mps2), 3) if fresh and r.accel_mps2 else None,
        }
