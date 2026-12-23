"""Hazard classes and severity, from section 6 of the session plan."""
import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

LOW, MEDIUM, HIGH, CRITICAL = "low", "medium", "high", "critical"
LEVELS = (LOW, MEDIUM, HIGH, CRITICAL)
STATIC, DYNAMIC = "static", "dynamic"
HOLE, BUMP, OBJECT, FLAT = "hole", "bump", "object", "flat"


@dataclass(frozen=True)
class HazardClass:
    name: str
    kind: str           # STATIC or DYNAMIC
    shape: str          # HOLE and BUMP have an IMU and LiDAR signature
    on_surface: bool    # lies in the road surface rather than standing on it
    level: str          # before depth, markings, lane and stopping distance
    in_plan: bool       # False: the level is this package's assumption, not from section 6


def _c(name, kind, shape, on_surface, level, in_plan):
    return name, HazardClass(name, kind, shape, on_surface, level, in_plan)


#: Rules for the names in the model's dataset config. The names themselves must
#: still be read from model.names: check them with classes_without_rules().
CLASSES = dict([
    _c("pothole", STATIC, HOLE, True, MEDIUM, True),
    _c("speed_bump", STATIC, BUMP, True, MEDIUM, True),
    _c("manhole_cover", STATIC, FLAT, True, LOW, False),
    _c("open_manhole", STATIC, HOLE, True, CRITICAL, True),
    _c("waterlogging", STATIC, FLAT, True, MEDIUM, False),
    _c("debris", STATIC, OBJECT, False, LOW, True),
    _c("rock", STATIC, OBJECT, False, MEDIUM, True),
    _c("fallen_tree", STATIC, OBJECT, False, HIGH, False),
    _c("work_zone", STATIC, OBJECT, False, MEDIUM, False),
    _c("pedestrian", DYNAMIC, OBJECT, False, HIGH, False),
    _c("two_wheeler", DYNAMIC, OBJECT, False, LOW, False),
    _c("vehicle", DYNAMIC, OBJECT, False, LOW, False),
    _c("animal_large", DYNAMIC, OBJECT, False, HIGH, True),
    _c("animal_small", DYNAMIC, OBJECT, False, HIGH, True),
])  # type: Dict[str, HazardClass]


#: Hazard classes from most to least dangerous. A starting order for the demo, not
#: calibrated. The measured level of one hazard always comes before this order.
SEVERITY_ORDER = (
    "open_manhole",
    "pedestrian", "animal_large", "fallen_tree", "animal_small",
    "pothole", "speed_bump", "rock", "work_zone", "waterlogging",
    "debris", "two_wheeler", "vehicle", "manhole_cover",
)
STATUS_ORDER = ("confirmed", "unconfirmed", "resolved")


def severity_rank_key(level, hazard_name, status, fused):
    # type: (str, str, str, Optional[float]) -> Tuple[int, int, int, int, float]
    """Sort key, most urgent first: open before resolved, then level, class, status, confidence."""
    order = SEVERITY_ORDER.index(hazard_name) if hazard_name in SEVERITY_ORDER else len(SEVERITY_ORDER)
    return (int(status == "resolved"), -LEVELS.index(level), order, STATUS_ORDER.index(status),
            -(fused or 0.0))


def classes_without_rules(model_names):
    # type: (Iterable[str]) -> List[str]
    return [n for n in model_names if n not in CLASSES]


def hazard_class(name):
    # type: (str) -> HazardClass
    if name not in CLASSES:
        raise KeyError("no rule for hazard class %r, add it to hazard_geo.rules.CLASSES" % (name,))
    return CLASSES[name]


@dataclass(frozen=True)
class SeverityRules:
    pothole_medium_mm: float
    pothole_high_mm: float
    pothole_level_without_depth: str
    bump_level_when_marked: str
    bump_level_when_unmarked: str
    bump_level_when_marking_unknown: str
    out_of_lane_level: str          # pedestrian or animal clearly away from the lane
    lane_half_width_m: float
    near_lane_margin_m: float
    reaction_time_s: float
    deceleration_mps2: float
    calibrated: bool


#: Depth limits and levels are the plan's starting values. The levels for an
#: unknown depth or marking, and the lane and braking numbers, are assumptions.
STARTING_RULES_NOT_CALIBRATED = SeverityRules(
    pothole_medium_mm=25.0, pothole_high_mm=50.0, pothole_level_without_depth=MEDIUM,
    bump_level_when_marked=MEDIUM, bump_level_when_unmarked=HIGH,
    bump_level_when_marking_unknown=MEDIUM, out_of_lane_level=MEDIUM,
    lane_half_width_m=1.75, near_lane_margin_m=1.0,
    reaction_time_s=1.5, deceleration_mps2=5.0, calibrated=False)


@dataclass(frozen=True)
class Severity:
    level: str                      # for the live alert: critical if the car may not stop in time
    reason: str
    level_without_stopping: str     # stored on the map: the hazard alone, ignoring the car's speed
    reason_without_stopping: str


def stopping_distance_m(closing_mps, rules):
    # type: (float, SeverityRules) -> float
    v = max(closing_mps, 0.0)
    return v * rules.reaction_time_s + v * v / (2 * rules.deceleration_mps2)


def assess_severity(hazard, depth_mm, depth_sigma_mm, depth_is_minimum, marked, x_m, y_m,
                    x_sigma_m, y_sigma_m, closing_mps, rules):
    # type: (HazardClass, Optional[float], Optional[float], bool, Optional[bool], Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], SeverityRules) -> Severity
    """None means not measured, and the reason says so.

    x_m is measured from the camera. closing_mps is the car's speed for a
    static hazard, or the closing speed for a moving one. depth_is_minimum is
    True for a depth from lidar_profile(): see evidence.Profile.
    """
    if depth_mm is not None and not (math.isfinite(depth_mm) and depth_mm >= 0):
        raise ValueError("depth_mm must be 0 or more, or None if it was not measured")
    level, why = hazard.level, []   # type: Tuple[str, List[str]]
    lateral = None if y_m is None else max(abs(y_m) - (y_sigma_m or 0.0), 0.0)

    if hazard.shape == HOLE and hazard.level != CRITICAL:
        if depth_mm is None:
            level = rules.pothole_level_without_depth
            why.append("depth not measured, %s used until it is" % level)
        else:
            level = (LOW if depth_mm < rules.pothole_medium_mm else
                     MEDIUM if depth_mm <= rules.pothole_high_mm else HIGH)
            err = "" if depth_sigma_mm is None else " (sigma %.0f mm)" % depth_sigma_mm
            why.append("depth %s%.0f mm%s" % ("at least " if depth_is_minimum else "", depth_mm, err))
    elif hazard.shape == BUMP:
        level = (rules.bump_level_when_marking_unknown if marked is None else
                 rules.bump_level_when_marked if marked else rules.bump_level_when_unmarked)
        why.append("speed breaker, " + ("marking not determined" if marked is None else
                                        "marked" if marked else "unmarked"))
    elif hazard.kind == DYNAMIC and hazard.level == HIGH:
        if lateral is None:
            why.append("%s, lane position not known" % hazard.name)
        elif lateral <= rules.lane_half_width_m + rules.near_lane_margin_m:
            why.append("%s in or near the lane" % hazard.name)
        else:
            level = rules.out_of_lane_level
            why.append("%s %.1f m to the side" % (hazard.name, abs(y_m)))
    elif hazard.level == CRITICAL:
        why.append("open drain or missing cover")
    else:
        why.append(hazard.name + ("" if hazard.in_plan else ", level is an assumption"))

    alone, why_alone = level, "; ".join(why)
    if x_m is None or closing_mps is None:
        why.append("stopping distance not checked, %s not known" % (
            "position" if x_m is None else "speed"))
    elif closing_mps > 0 and lateral is not None and lateral <= rules.lane_half_width_m:
        need = stopping_distance_m(closing_mps, rules)
        have = max(x_m - (x_sigma_m or 0.0), 0.0)
        if need > have:
            level = CRITICAL
            why.append("in path at %.1f m, about %.1f m needed to stop" % (x_m, need))
    return Severity(level, "; ".join(why), alone, why_alone)
