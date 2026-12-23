"""One MOCK pothole through the whole library. No real sensor data. Prints JSON.

    python examples/mock_drive.py        (from packages/hazard_geo)
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from hazard_geo import (GpsFix, ImuSample, LidarReading, PoseTracker, STARTING_RULES_NOT_CALIBRATED,
                        STARTING_WEIGHTS_NOT_CALIBRATED, assess_severity, build_observation,
                        confirm_with_imu, crossing_window, fuse_confidence, hazard_class,
                        lidar_profile, load_config, locate_in_vehicle, locate_on_map)  # noqa: E402

T0 = 1766477400.0       # an arbitrary time
FRONT_AXLE_X_M = 0.8    # mock: axle ahead of the camera


def run():
    cfg = load_config(os.path.join(HERE, "calibration.mock.json"))
    tracker = PoseTracker(cfg.errors, cfg.imu)
    tracker.add_fix(GpsFix(T0, 12.0, 77.0, 1.2, None))
    tracker.add_gps_velocity(T0, 8.0, 90.0)
    for i in range(21):
        tracker.add_gyro(T0 + i * 0.01, (0.0, 0.0, 0.0))

    t = T0 + 0.2
    hazard = hazard_class("pothole")
    bbox = (560.0, 400.0, 700.0, 440.0)
    near = 10.95        # against 10.50 m of plain road
    pose = tracker.pose_at(t)
    pos = locate_in_vehicle(cfg, bbox, (1280, 720), hazard.on_surface,
                            [LidarReading("near", near, t), LidarReading("far", None, t)],
                            t, pose.speed_mps)
    loc = locate_on_map(cfg.errors, pos, pose)

    mount = [m for m in cfg.lidars if m.name == "near"][0]
    profile = lidar_profile(mount, near, 10.50)
    speed, speed_sigma = tracker.speed_at(t)
    window = crossing_window(t, pos.x_m, pos.x_sigma_m, speed, speed_sigma, FRONT_AXLE_X_M)
    middle = sum(window) / 2
    imu = confirm_with_imu(hazard, [ImuSample(middle + d / 100.0, -0.7 if d == 0 else 0.0)
                                    for d in range(-300, 301)], window, min_peak_g=0.3)
    confidence = fuse_confidence(hazard, 0.81, profile, pos.lidar_name is not None, imu,
                                 STARTING_WEIGHTS_NOT_CALIBRATED)
    severity = assess_severity(hazard, profile.depth_mm, profile.depth_sigma_mm, True, None, pos.x_m,
                               pos.y_m, pos.x_sigma_m, pos.y_sigma_m, speed, STARTING_RULES_NOT_CALIBRATED)
    obs = build_observation(cfg, "mock", "car-mock", "mock-model", t, hazard, bbox, confidence, severity,
                            pos, loc, pose, {"near": near, "far": None}, imu)
    return obs, confidence, severity, loc


if __name__ == "__main__":
    obs, confidence, severity, loc = run()
    print(json.dumps(obs, indent=2))
    print("confidence:", confidence.reason)
    print("location:", loc.reason)
