"""What the LiDAR and IMU say about a hazard, and the fused confidence."""
import math
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from .config import LidarMount
from .position import lidar_range_sigma, valid_range
from .rules import BUMP, HOLE, HazardClass


# ---------- LiDAR road profile ----------

@dataclass(frozen=True)
class Profile:
    """Height of the point the beam hits, against the flat road beside it.

    height_m is None when nothing above the sensor noise was measured.
    A depth from a shallow beam is a minimum: the beam meets the far wall of
    the hole before it reaches the bottom.
    """
    height_m: Optional[float]       # + above the road, - below
    sigma_m: Optional[float]
    reason: str

    @property
    def depth_mm(self):
        # type: () -> Optional[float]
        return -1000 * self.height_m if self.height_m is not None and self.height_m < 0 else None

    @property
    def depth_sigma_mm(self):
        # type: () -> Optional[float]
        return 1000 * self.sigma_m if self.depth_mm is not None else None


def lidar_profile(mount, range_m, road_range_m):
    # type: (LidarMount, Optional[float], Optional[float]) -> Profile
    """road_range_m is the recent median range to plain road, None if not known.

    Comparing with the road just before the hazard cancels the mounting angle.
    Both ranges must come from the same car attitude: braking looks like a hole.
    """
    rng, road = valid_range(mount, range_m), valid_range(mount, road_range_m)
    if rng is None:
        return Profile(None, None, "no valid LiDAR range")
    if road is None:
        return Profile(None, None, "no LiDAR road baseline")
    height = mount.z_m * (road - rng) / road
    # The baseline is a median of many readings, so its own noise is left out.
    sigma = math.hypot(mount.z_m * lidar_range_sigma(mount, rng) / road,
                       height / mount.z_m * mount.height_sigma_m)
    if abs(height) < 2 * sigma:
        return Profile(None, sigma, "LiDAR change of %.0f mm is within its noise (sigma %.0f mm)"
                       % (abs(height) * 1000, sigma * 1000))
    return Profile(height, sigma, "LiDAR %s %.0f mm (sigma %.0f mm)" % (
        "depth at least" if height < 0 else "height about", abs(height) * 1000, sigma * 1000))


# ---------- IMU confirmation ----------

@dataclass(frozen=True)
class ImuSample:
    t_s: float
    vertical_g: float   # gravity removed, from pose.vertical_g()


@dataclass(frozen=True)
class ImuResult:
    confirmed: Optional[bool]       # None = not checked, which is not the same as no
    z_peak_g: Optional[float]       # largest value of the expected first sign
    reason: str


def crossing_window(t_s, distance_m, distance_sigma_m, speed_mps, speed_sigma_mps, front_axle_x_m):
    # type: (float, Optional[float], Optional[float], Optional[float], Optional[float], float) -> Optional[Tuple[float, float]]
    """When the front wheels should reach the hazard: t + d/v, plus or minus two sigma.

    distance is from the camera, so front_axle_x_m (axle ahead of the camera)
    is taken off. None if the distance or speed is unknown or the car is too slow.
    """
    if None in (distance_m, distance_sigma_m, speed_mps, speed_sigma_mps):
        return None
    if speed_mps <= 0 or speed_mps <= 2 * speed_sigma_mps:
        return None
    dt = max(distance_m - front_axle_x_m, 0.0) / speed_mps
    err = 2 * math.hypot(distance_sigma_m / speed_mps, dt * speed_sigma_mps / speed_mps)
    return t_s + max(dt - err, 0.0), t_s + dt + err


def confirm_with_imu(hazard, samples, window, min_peak_g):
    # type: (HazardClass, Sequence[ImuSample], Optional[Tuple[float, float]], float) -> ImuResult
    """Pothole: a negative spike. Speed breaker: positive, then negative.

    Call it once samples cover the whole window. Before that it returns None.
    """
    if hazard.shape not in (HOLE, BUMP):
        return ImuResult(None, None, "%s is not checked with the IMU" % hazard.name)
    if window is None:
        return ImuResult(None, None, "crossing time not known, so the IMU was not checked")
    if not samples or samples[0].t_s > window[0] or samples[-1].t_s < window[1]:
        return ImuResult(None, None, "IMU data does not cover the crossing time")
    inside = [s for s in samples if window[0] <= s.t_s <= window[1]]
    if not inside:
        return ImuResult(None, None, "no IMU samples in the crossing time")
    if hazard.shape == HOLE:
        low = min(s.vertical_g for s in inside)
        ok = low <= -min_peak_g
        return ImuResult(ok, low, "IMU %s at the crossing (%.2f g)" % (
            "drop" if ok else "shows no clear drop", low))
    up = max(inside, key=lambda s: s.vertical_g)
    # the drop may come just after the window, so look at everything later
    low = min(s.vertical_g for s in samples if s.t_s >= up.t_s)
    ok = up.vertical_g >= min_peak_g and low <= -min_peak_g
    return ImuResult(ok, up.vertical_g, "IMU %s at the crossing (%.2f g, then %.2f g)" % (
        "rise then drop" if ok else "shows no clear rise then drop", up.vertical_g, low))


# ---------- fused confidence ----------

@dataclass(frozen=True)
class FusionWeights:
    """Evidence added in log-odds. `calibrated` may be True only after fitting to real drives."""
    lidar_profile: float    # road profile changes the way the class predicts
    lidar_range: float      # LiDAR range at the box, for objects above the road
    imu: float              # IMU event at the crossing time
    max_confidence: float
    calibrated: bool


#: A first guess so that work can start. Not fitted to any data.
STARTING_WEIGHTS_NOT_CALIBRATED = FusionWeights(
    lidar_profile=0.8, lidar_range=0.4, imu=1.5, max_confidence=0.99, calibrated=False)


@dataclass(frozen=True)
class Confidence:
    vision: float
    fused: float
    calibrated: bool
    reason: str


def fuse_confidence(hazard, vision, profile, lidar_on_object, imu, weights):
    # type: (HazardClass, float, Optional[Profile], bool, Optional[ImuResult], FusionWeights) -> Confidence
    """Evidence only ever raises the confidence.

    A LiDAR miss or an unseen IMU event does not cancel a camera detection:
    the beam is narrow and the car may have steered around the hazard.
    """
    if not 0 <= vision <= 1:
        raise ValueError("vision confidence must be 0..1, got %r" % (vision,))
    added, why = 0.0, ["camera %.2f" % vision]
    height = profile.height_m if profile is not None else None
    if height is not None and hazard.shape in (HOLE, BUMP):
        if (height < 0) == (hazard.shape == HOLE):
            added += weights.lidar_profile
            why.append("LiDAR range agrees")
        else:
            why.append("LiDAR range disagrees, not counted")
    elif lidar_on_object and hazard.shape not in (HOLE, BUMP) and not hazard.on_surface:
        added += weights.lidar_range
        why.append("LiDAR range at the box")
    else:
        why.append("no LiDAR support")
    if imu is not None and imu.confirmed:
        added += weights.imu
        why.append("IMU confirmed")
    if added and 0 < vision < weights.max_confidence:
        odds = math.log(vision / (1 - vision)) + added
        fused = max(vision, min(1 / (1 + math.exp(-odds)), weights.max_confidence))
    else:
        fused = vision
    if not weights.calibrated:
        why.append("weights not calibrated")
    return Confidence(vision, fused, weights.calibrated, ", ".join(why))
