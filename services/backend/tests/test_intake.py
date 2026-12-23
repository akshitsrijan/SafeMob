import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import auth, observation, passing
from test_contracts import CONTRACTS, example, validator

HOUR = 3600


def only(collection):
    assert len(collection["features"]) == 1
    return collection["features"][0]["properties"]


def test_same_batch_twice_creates_no_duplicates(upload, hazards, db):
    batch = [observation(at=i, north_m=100 * i) for i in range(5)]
    first, second = upload(*batch), upload(*batch)
    assert [r["outcome"] for r in first] == ["stored"] * 5
    assert [r["outcome"] for r in second] == ["duplicate"] * 5
    assert [r["hazard_id"] for r in first] == [r["hazard_id"] for r in second]
    assert db.execute("SELECT count(*) FROM observations").fetchone() == (5,)
    found = hazards()["features"]
    assert len(found) == 5 and all(f["properties"]["observation_count"] == 1 for f in found)


def test_two_devices_on_one_pothole_give_one_confirmed_hazard(upload, hazards):
    upload(observation("mock-car-01"))
    assert only(hazards())["status"] == "unconfirmed"
    upload(observation("mock-car-02", north_m=6, at=60))
    hazard = only(hazards())
    assert (hazard["status"], hazard["device_count"], hazard["observation_count"]) == ("confirmed", 2, 2)


def test_contract_example_batch(client, hazards):
    response = client.post("/v1/observations:batch", headers=auth("device"), json=example("batch.mock.json"))
    validator("BatchResult").validate(response.json())
    assert only(hazards())["status"] == "confirmed"


def test_same_car_twice_is_not_confirmation(upload, hazards):
    upload(observation(), observation(at=HOUR))
    hazard = only(hazards())
    assert (hazard["status"], hazard["device_count"], hazard["observation_count"]) == ("unconfirmed", 1, 2)


def test_imu_confirms_with_one_car(upload, hazards):
    upload(observation(evidence={"imu_confirmed": True}))
    assert only(hazards())["status"] == "confirmed"


@pytest.mark.parametrize("second,count", [
    ({"north_m": 9}, 1),
    ({"north_m": 12}, 2),
    ({"north_m": 12, "location": {"accuracy_m": 9.0}}, 1),    # radius widens to 14 m
    ({"north_m": 33, "location": {"accuracy_m": 100.0}}, 2),  # but never beyond 30 m
    ({"hazard_class": "speed breaker"}, 2),
    ({"heading_deg": 270.0}, 2),
    ({"heading_deg": 130.0}, 1),
    ({"heading_deg": None}, 1),
    ({"source": "replay"}, 1),
    ({"source": "live"}, 2),                                  # mock never merges with live
])
def test_merge_rules(upload, hazards, second, count):
    second = dict(second)
    second_location = second.pop("location", None)
    other = observation("mock-car-02", **second)
    if second_location:
        other["location"].update(second_location)
    upload(observation(), other)
    assert len(hazards()["features"]) == count


def test_heading_wraps_around_north(upload, hazards):
    upload(observation(heading_deg=350.0), observation("mock-car-02", heading_deg=10.0))
    heading = only(hazards())["heading_deg"]
    assert min(heading, 360 - heading) < 0.001


def test_merged_values(upload, hazards):
    upload(observation(severity={"level": "critical", "reason": "mock: open drain"}, confidence={"vision": 0.5, "fused": 0.6}),
           observation("mock-car-02", confidence={"vision": 0.7, "fused": 0.9}))
    hazard = only(hazards())
    assert hazard["severity"] == {"level": "critical", "reason": "mock: open drain"}
    assert hazard["confidence"] == {"vision": 0.7, "fused": 0.9}
    assert hazard["sources"] == ["mock"]


def test_dynamic_and_unlocated_observations_are_not_map_hazards(upload, hazards, db):
    results = upload(observation(kind="dynamic", hazard_class="dog"), observation(location=None))
    assert [(r["outcome"], r["hazard_id"]) for r in results] == [("stored", None)] * 2
    assert hazards()["features"] == []
    assert db.execute("SELECT count(*) FROM observations").fetchone() == (2,)


def test_missing_readings_stay_null(client, upload):
    hazard_id = upload(observation())[0]["hazard_id"]
    stored = client.get(f"/v1/hazards/{hazard_id}", headers=auth("app")).json()["observations"][0]
    assert stored["evidence"]["lidar_near_m"] is None and stored["position_vehicle_m"]["z"] is None


def test_bad_items_do_not_block_good_ones(upload, hazards):
    results = upload(observation(confidence={"vision": 2}), observation(source="external"), "not an object",
                     observation(severity={"reason": "bad \x00 text"}),
                     observation(detected_at="2026-02-30T00:00:00Z"), observation())
    assert [r["outcome"] for r in results] == ["rejected"] * 5 + ["stored"]
    assert all(r["reason"] for r in results if r["outcome"] == "rejected")


@pytest.mark.parametrize("value", ["NaN", "1e999"])
def test_numbers_that_are_not_finite(client, value):
    raw = json.dumps({"observations": [observation(speed_mps=12345.5)]}).replace("12345.5", value)
    response = client.post("/v1/observations:batch", headers=auth("device"), content=raw)
    rejected = response.status_code == 400 or response.json()["results"][0]["outcome"] == "rejected"
    assert rejected


def test_parallel_uploads_still_give_one_hazard(client, hazards):
    def send(i):
        return client.post("/v1/observations:batch", headers=auth("device"),
                           json={"observations": [observation(f"mock-car-{i}")]}).status_code
    with ThreadPoolExecutor(8) as threads:
        assert set(threads.map(send, range(8))) == {200}
    assert only(hazards())["device_count"] == 8


def test_three_clear_passes_resolve_and_a_new_detection_reopens(upload, hazards):
    upload(observation(evidence={"imu_confirmed": True}))
    upload(passes=[passing(at=HOUR), passing(at=HOUR + 5), passing("mock-car-02", at=2 * HOUR)])
    assert only(hazards())["status"] == "confirmed"  # two points of one pass count once
    upload(passes=[passing(at=3 * HOUR)])
    assert only(hazards())["status"] == "resolved"
    upload(observation(at=4 * HOUR))
    assert only(hazards())["status"] == "confirmed"


def test_passes_that_do_not_count(upload, hazards):
    upload(observation())
    upload(passes=[passing(at=1), passing(at=HOUR, north_m=50), passing(at=2 * HOUR, heading_deg=270.0),
                   passing(at=3 * HOUR, accuracy_m=50.0), passing(at=4 * HOUR, source="live"),
                   passing(at=5 * HOUR), passing(at=6 * HOUR)])
    assert only(hazards())["status"] == "unconfirmed"


def test_migration_equals_contract():
    migration = CONTRACTS.parent / "services/backend/migrations/0001_init.sql"
    assert migration.read_text(encoding="utf-8") == (CONTRACTS / "schema.sql").read_text(encoding="utf-8")
