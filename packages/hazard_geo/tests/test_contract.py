"""Check the output against the shared contract, tag contracts-v1."""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "examples"))

from hazard_geo import (STARTING_RULES_NOT_CALIBRATED, STARTING_WEIGHTS_NOT_CALIBRATED, GpsFix,  # noqa: E402
                        PoseTracker, assess_severity, build_observation, fuse_confidence, hazard_class,
                        load_config, locate_in_vehicle, locate_on_map)

try:
    import jsonschema
except ImportError:
    jsonschema = None


def schema():
    try:
        return json.loads(subprocess.check_output(
            ["git", "show", "contracts-v1:contracts/hazard.schema.json"], cwd=ROOT,
            stderr=subprocess.DEVNULL).decode("utf-8"))
    except (OSError, subprocess.CalledProcessError):
        return None


def observation(name, bbox, fix, hazard_t=100.0, depth=None):
    cfg = load_config(os.path.join(ROOT, "examples", "calibration.mock.json"))
    tracker = PoseTracker(cfg.errors, cfg.imu)
    if fix:
        tracker.add_fix(GpsFix(100.0, 12.0, 77.0, 1.0, None))
        tracker.add_gps_velocity(100.0, 8.0, 359.99)
    hazard, pose = hazard_class(name), tracker.pose_at(hazard_t)
    pos = locate_in_vehicle(cfg, bbox, (1280, 720), hazard.on_surface, [], hazard_t, pose.speed_mps)
    loc = locate_on_map(cfg.errors, pos, pose)
    conf = fuse_confidence(hazard, 0.8, None, False, None, STARTING_WEIGHTS_NOT_CALIBRATED)
    sev = assess_severity(hazard, depth, None, False, None, pos.x_m, pos.y_m, pos.x_sigma_m,
                          pos.y_sigma_m, pose.speed_mps, STARTING_RULES_NOT_CALIBRATED)
    return build_observation(cfg, "mock", "car-mock", "mock-model", hazard_t, hazard, bbox, conf, sev,
                             pos, loc, pose, {"far": 0, "near": None}, None)


@unittest.skipIf(jsonschema is None, "jsonschema is not installed")
class Contract(unittest.TestCase):
    def setUp(self):
        s = schema()
        if s is None:
            self.skipTest("tag contracts-v1 not found, contract NOT checked")
        cls = jsonschema.validators.validator_for(s)
        self.validator = cls(s, format_checker=jsonschema.FormatChecker())

    def check(self, obs):
        errors = ["%s: %s" % ("/".join(map(str, e.absolute_path)), e.message)
                  for e in self.validator.iter_errors(json.loads(json.dumps(obs)))]
        self.assertEqual(errors, [])

    def test_full(self):
        import mock_drive
        self.check(mock_drive.run()[0])

    def test_camera_only_every_class(self):
        from hazard_geo import CLASSES
        for name in CLASSES:
            self.check(observation(name, (600, 400, 680, 450), True))

    def test_dead_reckoning(self):
        self.check(observation("rock", (600, 400, 680, 450), True, hazard_t=103.0))

    def test_awkward_values(self):
        obs = observation("rock", (-3.0, 400, 680, 450), True)
        self.assertEqual(obs["bbox_xyxy_px"][0], 0.0)
        self.assertIsNone(obs["evidence"]["lidar_far_m"])
        self.assertEqual(obs["heading_deg"], 0.0)       # 359.99 must not become 360.0
        self.check(obs)

    def test_validator_catches_a_wrong_value(self):
        obs = observation("rock", (600, 400, 680, 450), True)
        obs["detected_at"] = "yesterday"
        with self.assertRaises(AssertionError):
            self.check(obs)

    def test_no_gps(self):
        self.check(observation("pothole", (600, 400, 680, 450), False))

    def test_above_horizon(self):
        self.check(observation("animal_large", (600, 100, 680, 200), True))


if __name__ == "__main__":
    unittest.main()
