"""The simulated drive goes through the real fusion code. Everything here is mock data."""
import json
import math
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from hazard_geo import config_from_dict, load_config
from hazard_geo.pose import east_north_m
from safemob_edge.detector import Detection
from safemob_edge.fusion import Fusion
from safemob_edge.simulator import HAZARDS, Simulator

CALIBRATION = Path(__file__).resolve().parents[2] / "packages/hazard_geo/examples/calibration.mock.json"
CFG = load_config(str(CALIBRATION))
SIZE = (1280, 720)
FIXED = {"pothole", "speed_bump", "manhole_cover", "debris", "open_manhole", "waterlogging"}


def drive(change_reading=lambda r: r, change_boxes=lambda t, b: b, frame_every=1, seed=1):
    live, stored, passes = [], [], []
    fusion = Fusion(CFG, "mock-car-01", "mock", lambda o, a: live.append((o, a)), stored.append, passes.append, True)
    car, n = Simulator(CFG, 1.8e9, seed), 0
    for t, reading, boxes in car.steps():
        reading = change_reading(reading)
        if reading is not None:
            fusion.add_reading(reading)
        if boxes is not None:
            n += 1
            if n % frame_every == 0:
                fusion.add_frame(t, change_boxes(t, boxes), SIZE)
    fusion.flush()
    return car, live, stored, passes


@pytest.fixture(scope="module")
def normal():
    return drive()


def expected():
    return Counter(h[1] for h in HAZARDS if h[1] in FIXED)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_each_fixed_hazard_is_stored_once_in_the_right_place(seed):
    car, _, stored, _ = drive(seed=seed)
    assert Counter(o["hazard_class"] for o in stored) == expected()
    for o in stored:
        where = o["location"]
        errors = [math.hypot(*east_north_m(where["lat"], where["lon"], *car.place(h[0])[:2]))
                  for h in HAZARDS if h[1] == o["hazard_class"]]
        assert min(errors) < 3 * where["accuracy_m"]


def test_moving_hazards_are_live_only(normal):
    _, live, stored, _ = normal
    assert {"pedestrian", "vehicle", "animal_large"} <= {o["hazard_class"] for o, a in live if a}
    assert all(o["kind"] == "static" for o in stored)


def test_live_alert_comes_first_with_the_same_id_and_rises(normal):
    _, live, stored, _ = normal
    order = ["low", "medium", "high", "critical"]
    for o in stored:
        levels = [a["level"] for x, a in live if a and x["observation_id"] == o["observation_id"]]
        assert levels and [order.index(x) for x in levels] == sorted({order.index(x) for x in levels})


def test_potholes_and_bumps_are_confirmed_by_the_imu(normal):
    _, _, stored, _ = normal
    for o in stored:
        if o["hazard_class"] in ("pothole", "speed_bump"):
            assert o["evidence"]["imu_confirmed"] is True
            assert o["confidence"]["fused"] > o["confidence"]["vision"]
    assert "depth at least" in next(o for o in stored if o["hazard_class"] == "pothole")["severity"]["reason"]


def test_a_smooth_road_does_not_confirm(normal):
    flat = drive(lambda r: replace(r, accel_mps2=(0, 0, 9.80665), accel_min=None, accel_max=None))[2]
    assert Counter(o["hazard_class"] for o in flat) == expected()
    assert all(o["evidence"]["imu_confirmed"] is not True for o in flat)


def test_same_drive_gives_the_same_result():
    def clean(stored):
        return [{k: v for k, v in o.items() if k != "observation_id"} for o in stored]
    assert clean(drive()[2]) == clean(drive()[2])


def test_slow_camera_still_finds_every_hazard():
    """Two frames per second, as may happen with YOLO26m on an original Nano."""
    assert Counter(o["hazard_class"] for o in drive(frame_every=5)[2]) == expected()


def test_dead_sensors_are_null_not_zero():
    _, live, stored, _ = drive(lambda r: replace(r, far_m=None, near_m=None, accel_mps2=None, gyro_dps=None,
                                                 accel_min=None, accel_max=None))
    assert Counter(o["hazard_class"] for o in stored) == expected()
    for o in stored:
        assert set(o["evidence"].values()) == {None}
        assert "depth not measured" in o["severity"]["reason"] or o["hazard_class"] != "pothole"


def test_without_gps_there_are_alerts_but_no_invented_position():
    _, live, stored, passes = drive(lambda r: replace(r, lat=None, lon=None, speed_mps=None, course_deg=None))
    assert any(a for _, a in live) and not passes
    assert stored and all(o["location"] is None for o in stored)


def test_no_readings_at_all():
    _, live, stored, _ = drive(lambda r: None)
    assert any(a for _, a in live) and all(o["location"] is None and o["speed_mps"] is None for o in stored)


def test_slow_text_output_is_reported_as_not_checked():
    count = {"n": 0}

    def once_a_second(r):
        count["n"] += 1
        return r if count["n"] % 20 == 1 else None
    stored = drive(once_a_second)[2]
    assert stored and all(o["evidence"]["imu_confirmed"] is None for o in stored)


def test_unknown_class_is_ignored_and_named():
    fusion = Fusion(CFG, "d", "m", lambda *a: pytest.fail("alert"), pytest.fail, simulated=True)
    fusion.add_frame(1.0, [Detection("ufo", 0.99, (600, 400, 700, 450))], SIZE)
    assert fusion.unknown_classes == {"ufo"}


def test_one_weak_frame_is_not_an_alert():
    seen = []
    fusion = Fusion(CFG, "d", "m", lambda o, a: seen.append(o), seen.append, simulated=True)
    fusion.add_frame(1.0, [Detection("pothole", 0.5, (600, 500, 700, 560))], SIZE)
    fusion.flush()
    assert not seen


def test_label_depends_on_the_calibration():
    data = json.loads(CALIBRATION.read_text(encoding="utf-8"))
    data["calibration_status"] = "measured"
    args = ("d", "m", None, None)
    assert Fusion(CFG, *args).source == "replay"
    assert Fusion(config_from_dict(data), *args).source == "live"
    assert Fusion(config_from_dict(data), *args, simulated=True).source == "mock"
