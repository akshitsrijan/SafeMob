"""Known-geometry tests. All readings here are mock values."""
import json
import math
import os
import random
import sys
import unittest
from dataclasses import fields, replace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "examples"))

from hazard_geo import *  # noqa: E402,F403
from hazard_geo import (CLASSES, STARTING_RULES_NOT_CALIBRATED as RULES,  # noqa: E402
                        STARTING_WEIGHTS_NOT_CALIBRATED as WEIGHTS, CalibrationError, GpsFix, ImuMount,
                        ImuResult, ImuSample, LidarReading, PoseTracker, assess_severity,
                        classes_without_rules, config_from_dict, confirm_with_imu, course_from_fixes,
                        crossing_window, fuse_confidence, hazard_class, imu_to_vehicle, lidar_profile,
                        load_config, locate_in_vehicle, locate_on_map, vertical_g)
from hazard_geo.pose import east_north_m, offset_latlon  # noqa: E402
from hazard_geo.position import lidar_point, project  # noqa: E402
from hazard_geo.rules import LEVELS, SEVERITY_ORDER, severity_rank_key  # noqa: E402

MOCK = os.path.join(ROOT, "examples", "calibration.mock.json")
CFG = load_config(MOCK)
SIZE = (1280, 720)
NO_SIGMA_MOUNT = dict(height_sigma_m=0.0, pitch_sigma_deg=0.0, roll_sigma_deg=0.0, yaw_sigma_deg=0.0)


def with_mount(**kw):
    return replace(CFG, camera_mount=replace(CFG.camera_mount, **kw))


def box_at(cfg, x, y, half=40, tall=30):
    u, v = project(cfg.camera, cfg.camera_mount, (x, y, 0.0))
    return u - half, v - tall, u + half, v


def locate(cfg, box, readings=(), speed=0.0, on_surface=True, t=100.0):
    return locate_in_vehicle(cfg, box, SIZE, on_surface, readings, t, speed)


class CameraGeometry(unittest.TestCase):
    def test_hand_worked_distance(self):
        # Level camera, 1.3 m up, f = 1000 px: 130 px under the centre is 10 m
        # ahead, and 60 px right of the centre is then 0.6 m to the right.
        p = locate(with_mount(pitch_down_deg=0.0), (660, 450, 740, 490))
        self.assertAlmostEqual(p.x_m, 10.0, places=9)
        self.assertAlmostEqual(p.y_m, -0.6, places=9)

    def test_optical_axis_hits_road_at_height_over_tan_pitch(self):
        p = locate(with_mount(pitch_down_deg=7.0), (600, 300, 680, 360))
        self.assertAlmostEqual(p.x_m, 1.3 / math.tan(math.radians(7.0)), places=9)
        self.assertAlmostEqual(p.y_m, 0.0, places=9)

    def test_signs(self):
        base = with_mount(pitch_down_deg=5.0)
        box = (600, 420, 680, 460)
        straight = locate(base, box)
        self.assertGreater(locate(with_mount(pitch_down_deg=5.0, yaw_left_deg=3.0), box).y_m, 0.3)
        self.assertLess(locate(with_mount(pitch_down_deg=6.0), box).x_m, straight.x_m)
        # rolled clockwise: the camera's lower side swings to the car's left
        self.assertGreater(locate(with_mount(pitch_down_deg=5.0, roll_deg=5.0), box).y_m, 0.0)

    def test_round_trip_with_all_angles_and_distortion(self):
        cfg = replace(with_mount(pitch_down_deg=4.0, roll_deg=2.0, yaw_left_deg=-3.0),
                      camera=replace(CFG.camera, distortion=(-0.3, 0.1, 0.001, -0.002, 0.0)))
        for x in (4.0, 8.0, 15.0):
            for y in (-1.5, 0.0, 1.5):
                p = locate(cfg, box_at(cfg, x, y))
                self.assertAlmostEqual(p.x_m, x, places=5)
                self.assertAlmostEqual(p.y_m, y, places=5)

    def test_camera_alone_never_claims_a_height(self):
        p = locate(CFG, box_at(CFG, 8.0, 0.0))
        self.assertIsNone(p.z_m)
        self.assertIsNone(p.z_sigma_m)

    def test_horizon(self):
        level = with_mount(pitch_down_deg=0.0)
        for bottom in (300, 360):       # above, exactly at
            p = locate(level, (600, 250, 680, bottom))
            self.assertFalse(p.ok)
            self.assertIn("at or above the horizon", p.reason)
            self.assertIsNone(p.accuracy_m)
        p = locate(level, (600, 250, 680, 365))
        self.assertFalse(p.ok)
        self.assertIn("within one sigma", p.reason)

    def test_error_grows_with_distance_and_matches_derivative(self):
        errors = [locate(CFG, box_at(CFG, x, 0.0)).accuracy_m for x in (4, 8, 12, 20)]
        self.assertEqual(errors, sorted(errors))
        # pitch as the only source: dx/dpitch = (x^2 + h^2) / h
        cfg = replace(CFG, camera=replace(CFG.camera, focal_sigma_px=0.0),
                      camera_mount=replace(CFG.camera_mount, **dict(NO_SIGMA_MOUNT, pitch_sigma_deg=0.01)),
                      errors=replace(CFG.errors, bbox_sigma_px=0.0, road_pitch_sigma_deg=0.0))
        p = locate(cfg, box_at(cfg, 10.0, 0.0))
        expected = (100 + 1.69) / 1.3 * math.radians(0.01)
        self.assertAlmostEqual(p.x_sigma_m / expected, 1.0, places=2)

    def test_box_cut_off_by_image_bottom_is_less_certain(self):
        cut = locate(CFG, (600, 600, 680, 719.5))
        whole = locate(CFG, (600, 600, 680, 718))
        self.assertGreater(cut.accuracy_m, whole.accuracy_m * 2)
        self.assertTrue(any("bottom of the image" in n for n in cut.notes))

    def test_bad_input_is_refused(self):
        with self.assertRaises(ValueError):
            locate_in_vehicle(CFG, (1, 1, 2, 2), (640, 480), True, [], 0.0, None)
        for box in ((5, 1, 2, 2), (1, 1, float("nan"), 2), (1, 2, 3)):
            with self.assertRaises(ValueError):
                locate(CFG, box)


class LidarOverride(unittest.TestCase):
    near = [m for m in CFG.lidars if m.name == "near"][0]

    def box_on_beam(self, rng):
        u, v = project(CFG.camera, CFG.camera_mount, lidar_point(self.near, rng))
        return u - 60, v - 20, u + 60, v + 5

    def test_range_replaces_camera_distance(self):
        p = locate(CFG, self.box_on_beam(10.4), [LidarReading("near", 10.4, 100.0)])
        self.assertEqual((p.method, p.lidar_name), ("lidar_range", "near"))
        self.assertAlmostEqual(p.x_m, 10.4 * math.cos(math.radians(7.071)), places=9)
        self.assertAlmostEqual(p.z_m, 1.28 - 10.4 * math.sin(math.radians(7.071)), places=9)
        self.assertGreater(p.z_sigma_m, 0)

    def test_box_beside_the_beam_uses_camera(self):
        p = locate(CFG, box_at(CFG, 10.0, 1.5), [LidarReading("near", 10.4, 100.0)])
        self.assertEqual(p.method, "camera_ground_plane")

    def test_dropouts_are_not_distances(self):
        box = self.box_on_beam(10.4)
        for bad in (None, 0, 0.0, -1.0, 12.5, float("nan")):
            p = locate(CFG, box, [LidarReading("near", bad, 100.0)])
            self.assertEqual(p.method, "camera_ground_plane", bad)
            self.assertIn("LiDAR near: no valid range", p.notes)

    def test_stale_reading_is_ignored_and_age_costs_accuracy(self):
        box = self.box_on_beam(10.4)
        old = locate(CFG, box, [LidarReading("near", 10.4, 99.0)], speed=8.0)
        self.assertEqual(old.method, "camera_ground_plane")
        now = locate(CFG, box, [LidarReading("near", 10.4, 100.0)], speed=8.0)
        late = locate(CFG, box, [LidarReading("near", 10.4, 99.91)], speed=8.0)
        self.assertGreater(late.accuracy_m, now.accuracy_m)

    def test_works_when_camera_cannot_range(self):
        # an object 3 m ahead whose box bottom is hidden above the horizon line
        u, v = project(CFG.camera, CFG.camera_mount, lidar_point(self.near, 3.0))
        cfg = with_mount(pitch_down_deg=-3.0)
        u, v = project(cfg.camera, cfg.camera_mount, lidar_point(self.near, 3.0))
        p = locate(cfg, (u - 80, v - 200, u + 80, v + 1), [LidarReading("near", 3.0, 100.0)],
                   on_surface=False)
        self.assertEqual(p.method, "lidar_range")

    def test_disagreement_is_reported_and_widens_the_error(self):
        cfg = CFG
        u, v = project(cfg.camera, cfg.camera_mount, lidar_point(self.near, 5.0))
        p = locate(cfg, (u - 50, v - 50, u + 50, v + 5), [LidarReading("near", 5.0, 100.0)],
                   on_surface=False)
        self.assertTrue(any("disagree" in n for n in p.notes))
        self.assertGreater(p.x_sigma_m, 3.0)

    def test_beam_strip_on_the_road_counts_as_error(self):
        box, r = self.box_on_beam(10.4), [LidarReading("near", 10.4, 100.0)]
        self.assertGreater(locate(CFG, box, r, on_surface=True).x_sigma_m,
                           3 * locate(CFG, box, r, on_surface=False).x_sigma_m)


class MapPosition(unittest.TestCase):
    def tracker(self, course=0.0, speed=8.0, hdop=1.0):
        t = PoseTracker(CFG.errors, CFG.imu)
        t.add_fix(GpsFix(100.0, 12.0, 77.0, hdop, None))
        t.add_gps_velocity(100.0, speed, course)
        return t

    def test_known_offsets(self):
        # Length of one degree at the equator and at 45 N on WGS84
        lat, lon = offset_latlon(0.0, 77.0, 111319.49, 0.0)
        self.assertAlmostEqual(lon, 78.0, places=5)
        lat, lon = offset_latlon(45.0, 0.0, 0.0, 1111.32)
        self.assertAlmostEqual(lat, 45.01, places=6)
        self.assertLess(offset_latlon(10.0, 179.99999, 10.0, 0.0)[1], -179.9)
        with self.assertRaises(ValueError):
            offset_latlon(89.9, 0.0, 1.0, 1.0)

    def test_hazard_direction_for_each_heading(self):
        pos = locate(CFG, box_at(CFG, 10.0, 2.0))       # 10 m ahead, 2 m left
        for course, east, north in ((0, -2, 10), (90, 10, 2), (180, 2, -10), (270, -10, -2)):
            pose = self.tracker(course).pose_at(100.0)
            loc = locate_on_map(CFG.errors, pos, pose)
            e, n = east_north_m(12.0, 77.0, loc.lat, loc.lon)
            self.assertAlmostEqual(e, east, places=3)
            self.assertAlmostEqual(n, north, places=3)
            self.assertEqual(loc.method, "gps")

    def test_antenna_offset(self):
        errors = replace(CFG.errors, antenna_x_m=-1.0, antenna_y_m=0.5)
        loc = locate_on_map(errors, locate(CFG, box_at(CFG, 10.0, 2.0)), self.tracker(0).pose_at(100.0))
        e, n = east_north_m(12.0, 77.0, loc.lat, loc.lon)
        self.assertAlmostEqual(e, -1.5, places=3)
        self.assertAlmostEqual(n, 11.0, places=3)

    def test_fix_is_moved_to_the_frame_time(self):
        pose = self.tracker(90).pose_at(100.5)
        e, n = east_north_m(12.0, 77.0, pose.lat, pose.lon)
        self.assertAlmostEqual(e, 4.0, places=3)
        self.assertEqual(pose.method, "gps")

    def test_dead_reckoning_round_a_bend(self):
        # 90 deg LEFT over 9 s at 8 m/s, from north: ends facing west on a circle
        # of radius v / w.
        t = self.tracker(0)
        for i in range(901):
            t.add_gyro(100 + i / 100, (0.0, 0.0, 10.0))
        t.add_speed(105.0, 8.0, 0.2)
        pose = t.pose_at(109.0)
        radius = 8.0 / math.radians(10.0)
        e, n = east_north_m(12.0, 77.0, pose.lat, pose.lon)
        self.assertAlmostEqual(pose.heading.heading_deg, 270.0, places=6)
        self.assertAlmostEqual(e, -radius, delta=0.05)
        self.assertAlmostEqual(n, radius, delta=0.05)
        self.assertEqual(pose.method, "dead_reckoning")

    def test_accuracy_grows_during_an_outage(self):
        pos, t = locate(CFG, box_at(CFG, 8.0, 0.0)), self.tracker(0)
        got = [locate_on_map(CFG.errors, pos, t.pose_at(100.0 + s)).accuracy_m for s in (0, 1, 2, 4, 8)]
        self.assertEqual(got, sorted(got))
        self.assertGreater(got[-1], 3 * got[0])

    def test_accuracy_depends_on_every_stage(self):
        pos = locate(CFG, box_at(CFG, 8.0, 0.0))
        good = locate_on_map(CFG.errors, pos, self.tracker(hdop=1.0).pose_at(100.0)).accuracy_m
        poor = locate_on_map(CFG.errors, pos, self.tracker(hdop=4.0).pose_at(100.0)).accuracy_m
        self.assertGreater(poor, good + 5)
        for hdop in (None, 0.0):
            pose = self.tracker(hdop=hdop).pose_at(100.0)
            self.assertAlmostEqual(math.hypot(5.0, 0.4), pose.position_sigma_m)
            self.assertTrue(any("no accuracy or HDOP" in n for n in pose.notes))

    def test_no_location_cases_say_why(self):
        pos = locate(CFG, box_at(CFG, 8.0, 0.0))
        empty = PoseTracker(CFG.errors, CFG.imu)
        no_heading = PoseTracker(CFG.errors, CFG.imu)
        no_heading.add_fix(GpsFix(100.0, 12.0, 77.0, 1.0, None))
        no_heading.add_gps_velocity(100.0, 0.5, 123.0)
        no_speed = PoseTracker(CFG.errors, CFG.imu)
        no_speed.add_fix(GpsFix(100.0, 12.0, 77.0, 1.0, None))
        for tracker, t, words in ((empty, 100.0, "no GPS fix"), (no_heading, 100.0, "no heading yet"),
                                  (self.tracker(), 99.0, "no GPS fix before"),
                                  (self.tracker(), 120.0, "too old"), (no_speed, 100.5, "speed not known")):
            loc = locate_on_map(CFG.errors, pos, tracker.pose_at(t))
            self.assertFalse(loc.ok)
            self.assertEqual((loc.lat, loc.lon, loc.accuracy_m, loc.method), (None,) * 4)
            self.assertIn(words, loc.reason)
        above = locate(with_mount(pitch_down_deg=0.0), (600, 250, 680, 300))
        self.assertIn("horizon", locate_on_map(CFG.errors, above, self.tracker().pose_at(100.0)).reason)

    def test_zero_zero_and_missing_fixes_are_refused(self):
        t = PoseTracker(CFG.errors, CFG.imu)
        self.assertFalse(t.add_fix(GpsFix(1.0, 0.0, 0.0, 1.0, None)))
        self.assertFalse(t.add_fix(GpsFix(1.0, None, None, None, None)))


class HeadingHold(unittest.TestCase):
    def tracker(self):
        t = PoseTracker(CFG.errors, CFG.imu)
        t.add_gps_velocity(10.0, 8.0, 350.0)
        return t

    def test_slow_course_is_ignored(self):
        t = self.tracker()
        self.assertFalse(t.add_gps_velocity(11.0, 1.0, 45.0))
        self.assertFalse(t.add_gps_velocity(11.0, 8.0, None))
        self.assertFalse(t.add_gps_velocity(11.0, None, 45.0))
        self.assertAlmostEqual(t.heading_at(11.0).heading_deg, 350.0)

    def test_right_turn_wraps_through_north(self):
        t = self.tracker()
        for i in range(201):
            t.add_gyro(10 + i / 100, (0.0, 0.0, -10.0))
        h = t.heading_at(12.0)
        self.assertAlmostEqual(h.heading_deg, 10.0, places=6)
        self.assertEqual(h.source, "gyro_bridge")

    def test_gyro_bridge_beats_plain_hold(self):
        held, bridged = self.tracker(), self.tracker()
        for i in range(301):
            bridged.add_gyro(10 + i / 100, (0.0, 0.0, 0.0))
        self.assertEqual(held.heading_at(13.0).source, "held")
        self.assertGreater(held.heading_at(13.0).sigma_deg, 5 * bridged.heading_at(13.0).sigma_deg)
        s = [bridged.heading_at(10 + x).sigma_deg for x in (0, 1, 2, 3)]
        self.assertEqual(s, sorted(s))
        self.assertGreater(s[3], s[0])

    def test_gyro_gap_is_not_integrated(self):
        t = self.tracker()
        t.add_gyro(10.0, (0, 0, 20.0))
        t.add_gyro(12.0, (0, 0, 20.0))
        h = t.heading_at(12.0)
        self.assertAlmostEqual(h.heading_deg, 350.0)
        self.assertGreater(h.sigma_deg, 9.9)
        self.assertEqual(h.source, "held")

    def test_heading_is_dropped_when_too_uncertain(self):
        h = self.tracker().heading_at(30.0)
        self.assertIsNone(h.heading_deg)
        self.assertIn("heading lost", h.reason)

    def test_query_in_the_past_ignores_later_data(self):
        t = self.tracker()
        t.add_gps_velocity(12.0, 8.0, 90.0)
        self.assertAlmostEqual(t.heading_at(11.0).heading_deg, 350.0)

    def test_old_gyro_samples_are_trimmed_without_a_jump(self):
        t = PoseTracker(replace(CFG.errors, gyro_bias_sigma_dps=0.0, unmeasured_turn_sigma_dps=0.0), CFG.imu)
        t.add_gps_velocity(0.0, 8.0, 90.0)
        for i in range(40100):
            t.add_gyro(i / 100, (0, 0, -1.0 if i < 2000 else 0.0))
        self.assertLess(len(t._gyro), 40000)
        # the 20 deg turn was trimmed away, so it is neither used nor invented
        self.assertAlmostEqual(t.heading_at(400.0).heading_deg, 90.0)

    def test_gyro_out_of_order_or_missing(self):
        t = self.tracker()
        self.assertTrue(t.add_gyro(10.0, (0, 0, 0)))
        self.assertFalse(t.add_gyro(9.0, (0, 0, 0)))
        self.assertFalse(t.add_gyro(11.0, None))

    def test_course_from_fixes(self):
        a = GpsFix(0.0, 12.0, 77.0, None, None)
        b = GpsFix(1.0, *offset_latlon(12.0, 77.0, 20.0, 0.0), hdop=None, horizontal_accuracy_m=None)
        course, sigma = course_from_fixes(a, b, 1.0)
        self.assertAlmostEqual(course, 90.0, places=3)
        self.assertAlmostEqual(sigma, math.degrees(math.atan(math.sqrt(2) / 20)), places=3)
        self.assertIsNone(course_from_fixes(a, b, 10.0))


class ImuAxes(unittest.TestCase):
    def test_flat_board(self):
        m = ImuMount("+X", "+Z")
        self.assertEqual(imu_to_vehicle(m, (1, 2, 3)), (1, 2, 3))
        self.assertAlmostEqual(vertical_g(m, (0, 0, 9.80665)), 0.0)
        self.assertAlmostEqual(vertical_g(m, (0, 0, 0.3 * 9.80665)), -0.7)

    def test_upright_board_yaws_about_another_axis(self):
        m = ImuMount("+Z", "-Y")    # board on the enclosure lid
        self.assertEqual(imu_to_vehicle(m, (1, 2, 3)), (3, -1, -2))
        self.assertAlmostEqual(vertical_g(m, (0, -9.80665, 0)), 0.0)

    def test_frame_is_right_handed(self):
        axes = [s + a for s in "+-" for a in "XYZ"]
        for f in axes:
            for u in axes:
                if f[1] == u[1]:
                    with self.assertRaises(CalibrationError):
                        ImuMount(f, u)
                    continue
                m = [imu_to_vehicle(ImuMount(f, u), e) for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
                a, b, c = m
                det = (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                       + a[2] * (b[0] * c[1] - b[1] * c[0]))
                self.assertEqual(det, 1)


class Evidence(unittest.TestCase):
    near = LidarOverride.near
    pothole, bump, debris = (hazard_class(n) for n in ("pothole", "speed_bump", "debris"))

    def test_profile_from_similar_triangles(self):
        p = lidar_profile(self.near, 11.0, 10.0)
        self.assertAlmostEqual(p.depth_mm, 128.0)
        self.assertAlmostEqual(p.depth_sigma_mm, math.hypot(1280 * 0.11 / 10, 0.1 * 20), places=6)
        self.assertIn("at least", p.reason)
        self.assertAlmostEqual(lidar_profile(self.near, 9.0, 10.0).height_m, 0.128)

    def test_depth_is_none_when_not_measured(self):
        for rng, road in ((None, 10.0), (0, 10.0), (11.0, None), (10.1, 10.0)):
            p = lidar_profile(self.near, rng, road)
            self.assertIsNone(p.depth_mm)
            self.assertIsNone(p.height_m)
        self.assertIsNone(lidar_profile(self.near, 9.0, 10.0).depth_mm)     # raised, not deep

    def test_crossing_window(self):
        a, b = crossing_window(100.0, 10.8, 0.4, 8.0, 0.0, 0.8)
        self.assertAlmostEqual((a + b) / 2, 101.25)
        self.assertAlmostEqual(b - a, 0.2)
        for d, s, v in ((None, None, 8.0), (10.0, 0.4, None), (10.0, 0.4, 0.0)):
            self.assertIsNone(crossing_window(100.0, d, s, v, 0.1, 0.8))

    def samples(self, **at):
        peaks = {int(k[1:]): v for k, v in at.items()}
        return [ImuSample(i / 100, peaks.get(i, 0.0)) for i in range(301)]

    def test_imu_patterns(self):
        w = (1.0, 2.0)
        r = confirm_with_imu(self.pothole, self.samples(t150=-0.7), w, 0.3)
        self.assertEqual((r.confirmed, r.z_peak_g), (True, -0.7))
        self.assertFalse(confirm_with_imu(self.pothole, self.samples(t150=0.7), w, 0.3).confirmed)
        self.assertFalse(confirm_with_imu(self.pothole, self.samples(t50=-0.7), w, 0.3).confirmed)
        self.assertTrue(confirm_with_imu(self.bump, self.samples(t150=0.6, t170=-0.5), w, 0.3).confirmed)
        self.assertFalse(confirm_with_imu(self.bump, self.samples(t130=-0.5, t150=0.6), w, 0.3).confirmed)

    def test_imu_not_checked_is_none_not_false(self):
        full = self.samples()
        for hazard, s, w in ((self.pothole, full, None), (self.pothole, full, (1.0, 5.0)),
                             (self.pothole, [], (1.0, 2.0)), (self.debris, full, (1.0, 2.0))):
            self.assertIsNone(confirm_with_imu(hazard, s, w, 0.3).confirmed)

    def test_confidence(self):
        hole = lidar_profile(self.near, 11.0, 10.0)
        yes, no = ImuResult(True, -0.7, ""), ImuResult(False, 0.0, "")
        f = lambda h, v, p, on, i: fuse_confidence(h, v, p, on, i, WEIGHTS)  # noqa: E731
        self.assertEqual(f(self.pothole, 0.8, None, False, None).fused, 0.8)
        one = f(self.pothole, 0.8, hole, True, None).fused
        two = f(self.pothole, 0.8, hole, True, yes).fused
        self.assertTrue(0.8 < one < two < 1)
        # a miss, a disagreement or an unseen bump never cancels the camera
        self.assertEqual(f(self.debris, 0.8, None, False, None).fused, 0.8)
        self.assertEqual(f(self.bump, 0.8, hole, True, no).fused, 0.8)
        self.assertGreater(f(self.debris, 0.8, None, True, None).fused, 0.8)
        for v in (0.0, 1.0):
            self.assertEqual(f(self.pothole, v, hole, True, yes).fused, v)
        with self.assertRaises(ValueError):
            f(self.pothole, 1.2, None, False, None)

    def test_starting_weights_are_labelled(self):
        c = fuse_confidence(self.pothole, 0.8, None, False, None, WEIGHTS)
        self.assertFalse(c.calibrated)
        self.assertIn("not calibrated", c.reason)
        self.assertFalse(RULES.calibrated)


class SeverityTest(unittest.TestCase):
    def level(self, name, depth=None, marked=None, x=50.0, y=0.0, v=0.0):
        return assess_severity(hazard_class(name), depth, None, False, marked, x, y, 0.0, 0.0, v, RULES)

    def test_depth_limits(self):
        for mm, level in ((0, "low"), (24.9, "low"), (25, "medium"), (50, "medium"), (50.1, "high")):
            self.assertEqual(self.level("pothole", mm).level, level, mm)
        self.assertEqual(self.level("pothole", 55).reason, "depth 55 mm")
        with self.assertRaises(ValueError):
            self.level("pothole", -55)

    def test_unmeasured_depth_is_said(self):
        self.assertIn("depth not measured", self.level("pothole").reason)

    def test_other_hazards(self):
        self.assertEqual(self.level("speed_bump", marked=True).level, "medium")
        self.assertEqual(self.level("speed_bump", marked=False).level, "high")
        self.assertIn("not determined", self.level("speed_bump").reason)
        self.assertEqual(self.level("rock").level, "medium")
        self.assertEqual(self.level("debris").level, "low")
        self.assertEqual(self.level("open_manhole", y=9.0).level, "critical")
        self.assertEqual(self.level("animal_large").level, "high")
        self.assertEqual(self.level("animal_large", y=8.0).level, "medium")
        self.assertEqual(self.level("animal_large", y=None).level, "high")

    def test_cannot_stop_in_time(self):
        # 10 m/s: 15 m reaction + 10 m braking = 25 m
        s = self.level("rock", x=24.0, v=10.0)
        self.assertEqual((s.level, s.level_without_stopping), ("critical", "medium"))
        self.assertEqual(self.level("rock", x=26.0, v=10.0).level, "medium")
        self.assertEqual(self.level("rock", x=24.0, y=4.0, v=10.0).level, "medium")
        self.assertEqual(self.level("vehicle", x=10.0, v=-1.0).level, "low")

    def test_map_reason_leaves_out_the_stopping_distance(self):
        s = self.level("rock", x=24.0, v=10.0)
        self.assertIn("needed to stop", s.reason)
        self.assertNotIn("stop", s.reason_without_stopping)

    def test_ranking(self):
        self.assertEqual(sorted(SEVERITY_ORDER), sorted(CLASSES))
        levels = [LEVELS.index(CLASSES[n].level) for n in SEVERITY_ORDER]
        self.assertEqual(levels, sorted(levels, reverse=True))
        expected = [("critical", "open_manhole", "unconfirmed", 0.5), ("high", "pothole", "confirmed", 0.9),
                    ("high", "pothole", "confirmed", 0.6), ("high", "pothole", "unconfirmed", 0.99),
                    ("medium", "rock", "confirmed", 0.9), ("low", "debris", "confirmed", None),
                    ("critical", "open_manhole", "resolved", 0.9)]
        self.assertEqual(sorted(reversed(expected), key=lambda h: severity_rank_key(*h)), expected)
        self.assertEqual(severity_rank_key("low", "ufo", "confirmed", 0.5)[2], len(SEVERITY_ORDER))

    def test_unknown_speed_or_position_is_said(self):
        self.assertIn("speed not known", self.level("rock", v=None).reason)
        self.assertIn("position not known", self.level("rock", x=None).reason)

    def test_class_names(self):
        self.assertEqual(classes_without_rules(list(CLASSES) + ["ufo"]), ["ufo"])
        with self.assertRaises(KeyError):
            hazard_class("ufo")


class Calibration(unittest.TestCase):
    def data(self):
        with open(MOCK, encoding="utf-8") as fh:
            return json.load(fh)

    def test_no_field_has_a_default(self):
        from dataclasses import MISSING
        from hazard_geo import config
        for name in ("CameraIntrinsics", "CameraMount", "LidarMount", "ImuMount", "ErrorModel",
                     "HazardGeoConfig"):
            for f in fields(getattr(config, name)):
                self.assertTrue(f.default is MISSING and f.default_factory is MISSING, f.name)

    def test_each_missing_value_is_named(self):
        for section in ("camera", "camera_mount", "imu", "errors"):
            for key in self.data()[section]:
                for change in ("delete", "null"):
                    d = self.data()
                    if change == "delete":
                        del d[section][key]
                    else:
                        d[section][key] = None
                    with self.assertRaises(CalibrationError) as e:
                        config_from_dict(d)
                    self.assertIn("%s.%s" % (section, key), str(e.exception))

    def test_blank_template_lists_everything(self):
        with self.assertRaises(CalibrationError) as e:
            load_config(os.path.join(ROOT, "examples", "calibration.template.json"))
        for name in ("camera_mount.height_m", "camera_mount.pitch_down_deg", "lidars[1].z_m",
                     "imu.up_axis", "calibration_status"):
            self.assertIn(name, str(e.exception))

    def test_impossible_and_misspelt_values(self):
        for section, key, value in (("camera_mount", "height_m", 0), ("camera", "fx_px", "1000"),
                                    ("camera", "distortion", [0, 0]), ("imu", "up_axis", "+X"),
                                    ("errors", "bbox_sigma_px", -1), ("camera_mount", "hieght_m", 1.3)):
            d = self.data()
            d[section][key] = value
            with self.assertRaises(CalibrationError, msg=key):
                config_from_dict(d)


class AccuracyIsHonest(unittest.TestCase):
    """Draw every stated error at random and compare the scatter with accuracy_m."""

    def test_monte_carlo(self):
        rng = random.Random(7)
        gauss = lambda s: rng.gauss(0.0, s)  # noqa: E731
        e, m = CFG.errors, CFG.camera_mount
        for x, y in ((6.0, 0.0), (10.0, 1.5)):
            box = box_at(CFG, x, y)
            t = PoseTracker(e, CFG.imu)
            t.add_fix(GpsFix(100.0, 12.0, 77.0, 1.0, None))
            t.add_gps_velocity(100.0, 5.0, 30.0)
            pose = t.pose_at(100.0)
            stated = locate_on_map(e, locate(CFG, box), pose).accuracy_m
            true_lat, true_lon = offset_latlon(12.0, 77.0, *_en(x, y, 30.0))
            sq, inside, n = 0.0, 0, 4000
            for _ in range(n):
                f = gauss(CFG.camera.focal_sigma_px)
                cam = replace(CFG.camera, fx_px=1000 + f, fy_px=1000 + f)
                real = replace(m, height_m=m.height_m + gauss(m.height_sigma_m),
                               pitch_down_deg=m.pitch_down_deg + gauss(math.hypot(m.pitch_sigma_deg,
                                                                                  e.road_pitch_sigma_deg)),
                               roll_deg=gauss(m.roll_sigma_deg), yaw_left_deg=gauss(m.yaw_sigma_deg))
                u, v = (box[0] + box[2]) / 2 + gauss(e.bbox_sigma_px), box[3] + gauss(e.bbox_sigma_px)
                p = locate(replace(CFG, camera=cam, camera_mount=real), (u - 40, v - 30, u + 40, v))
                # one-dimensional GPS sigma of accuracy / sqrt(2) on each axis
                g = pose.position_sigma_m / math.sqrt(2)
                ee, nn = _en(p.x_m, p.y_m, 30.0 + gauss(pose.heading.sigma_deg))
                lat, lon = offset_latlon(12.0, 77.0, ee + gauss(g), nn + gauss(g))
                d = math.hypot(*east_north_m(true_lat, true_lon, lat, lon))
                sq += d * d
                inside += d <= stated
            self.assertAlmostEqual(stated / math.sqrt(sq / n), 1.0, delta=0.12)
            self.assertTrue(0.60 < inside / n < 0.75, inside / n)


def _en(x, y, heading):
    from hazard_geo.pose import vehicle_to_east_north
    return vehicle_to_east_north(x, y, heading)


class WholeChain(unittest.TestCase):
    def test_mock_drive(self):
        import mock_drive
        obs, confidence, severity, loc = mock_drive.run()
        json.dumps(obs, allow_nan=False)
        self.assertEqual(obs["source"], "mock")
        self.assertGreater(obs["location"]["accuracy_m"], 0)
        self.assertIn("LiDAR near", loc.reason)
        self.assertLess(obs["position_vehicle_m"]["z"], 0)
        self.assertIn("at least 55 mm", severity.reason)
        self.assertTrue(obs["evidence"]["imu_confirmed"])
        self.assertIsNone(obs["evidence"]["lidar_far_m"])
        self.assertGreater(obs["confidence"]["fused"], obs["confidence"]["vision"])

    def test_example_calibration_cannot_be_labelled_live(self):
        with self.assertRaises(ValueError):
            build_observation(CFG, "live", "d", "m", 0.0, hazard_class("pothole"), (1, 1, 2, 2), None, None,  # noqa: F405
                              None, None, None, {}, None)


if __name__ == "__main__":
    unittest.main()
