"""Safemob hazard location, fused confidence and severity.

Standard library only, Python 3.8 or newer. Typical use for one tracked hazard:

    cfg     = load_config("calibration.json")
    tracker = PoseTracker(cfg.errors, cfg.imu)      # feed it GPS, speed and gyro
    hazard  = hazard_class(model.names[i])
    pose    = tracker.pose_at(t)
    pos     = locate_in_vehicle(cfg, bbox, (w, h), hazard.on_surface, readings, t, pose.speed_mps)
    loc     = locate_on_map(cfg.errors, pos, pose)

then lidar_profile, crossing_window, confirm_with_imu, fuse_confidence,
assess_severity and build_observation. examples/mock_drive.py runs all of it.

accuracy_m is the root sum square of the independent one-sigma errors, so about
two thirds of true positions should fall inside it. It is only as good as the
sigmas in the calibration file.
"""
from .config import (EXAMPLE, MEASURED, CalibrationError, CameraIntrinsics, CameraMount, ErrorModel,
                     HazardGeoConfig, ImuMount, LidarMount, config_from_dict, load_config)
from .evidence import (STARTING_WEIGHTS_NOT_CALIBRATED, Confidence, FusionWeights, ImuResult,
                       ImuSample, Profile, confirm_with_imu, crossing_window, fuse_confidence,
                       lidar_profile)
from .observation import build_observation
from .pose import (GpsFix, Heading, Location, Pose, PoseTracker, course_from_fixes, imu_to_vehicle,
                   locate_on_map, vertical_g)
from .position import LidarReading, VehiclePosition, locate_in_vehicle
from .rules import (CLASSES, SEVERITY_ORDER, STARTING_RULES_NOT_CALIBRATED, HazardClass, Severity,
                    SeverityRules, assess_severity, classes_without_rules, hazard_class,
                    severity_rank_key)
