import time
import uuid

import pytest
from conftest import TOKENS, auth, observation
from test_contracts import example, validator

from safemob_backend.db import migrate
from safemob_backend.mock_data import build_batch
from safemob_backend.settings import Settings

READS = ["/v1/hazards", f"/v1/hazards/{uuid.uuid4()}", "/v1/devices/x/status", "/v1/maps/config",
         "/v1/maps/reverse?lat=0&lon=0"]


@pytest.mark.parametrize("path", READS)
def test_reads_need_app_or_mcp_token(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(path, headers=auth("device")).status_code == 403
    for role in ("app", "mcp"):
        assert client.get(path, headers=auth(role)).status_code in (200, 404)


def test_write_tokens(client):
    batch, report = "/v1/observations:batch", f"/v1/hazards/{uuid.uuid4()}/report"
    for path, allowed in ((batch, "device"), (report, "mcp")):
        assert client.post(path, json={}).status_code == 401
        for role in TOKENS:
            status = client.post(path, json={}, headers=auth(role)).status_code
            assert status == (422 if role == allowed else 403)


def test_no_open_endpoints(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_hazards_are_valid_geojson(client, upload, hazards):
    upload(observation(), observation("mock-car-02", at=1), observation(north_m=500, heading_deg=None))
    response = client.get("/v1/hazards", headers=auth("app"))
    assert response.headers["content-type"].startswith("application/geo+json")
    collection = response.json()
    validator("HazardCollection").validate(collection)
    for feature in collection["features"]:  # RFC 7946: longitude first
        lon, lat = feature["geometry"]["coordinates"]
        assert lon == pytest.approx(0.001) and 0.0009 < lat < 0.006


def test_filters(upload, hazards):
    upload(observation(severity={"level": "critical"}), observation(north_m=500, evidence={"imu_confirmed": True}))
    count = lambda **params: len(hazards(**params)["features"])
    assert count(bbox="0,0,0.002,0.002") == 1
    assert count(bbox="1,1,2,2") == 0
    assert count(severity="critical") == 1 and count(severity="critical,medium") == 2
    assert count(status="confirmed") == 1 and count(status="resolved") == 0
    newest = hazards()["features"][0]["properties"]["updated_at"]
    assert count(since=newest) >= 1 and count(since="2100-01-01T00:00:00Z") == 0
    limited = hazards(limit=1)
    assert len(limited["features"]) == 1 and limited["truncated"] and not hazards()["truncated"]


@pytest.mark.parametrize("query", ["bbox=1,2,3", "bbox=2,0,1,1", "bbox=nan,0,1,1", "bbox=a,b,c,d", "severity=awful",
                                   "status=", "limit=0", "since=yesterday"])
def test_bad_filters(client, query):
    assert client.get(f"/v1/hazards?{query}", headers=auth("app")).status_code == 422


def test_report_flow(client, upload, hazards):
    hazard_id = upload(observation())[0]["hazard_id"]
    url, report = f"/v1/hazards/{hazard_id}/report", example("report.mock.json")
    detail = lambda: client.get(f"/v1/hazards/{hazard_id}", headers=auth("mcp")).json()

    validator("HazardDetail").validate(detail())
    assert detail()["report"] is None and len(hazards(reported=False)["features"]) == 1

    created = client.post(url, json=report, headers=auth("mcp"))
    assert created.status_code == 201
    validator("Report").validate(created.json())
    again = client.post(url, json=report, headers=auth("mcp"))
    assert again.status_code == 200 and again.json() == created.json()
    validator("HazardDetail").validate(detail())
    assert detail()["report"] == created.json()
    assert hazards(reported=False)["features"] == []
    assert hazards(reported=True)["features"][0]["properties"]["has_report"] is True

    without_id = {k: v for k, v in report.items() if k != "report_id"} | {"summary": "mock: newer"}
    assert client.post(url, json=without_id, headers=auth("mcp")).status_code == 201
    assert detail()["report"]["summary"] == "mock: newer"

    other = upload(observation(north_m=500))[0]["hazard_id"]
    assert client.post(f"/v1/hazards/{other}/report", json=report, headers=auth("mcp")).status_code == 409
    missing = client.post(f"/v1/hazards/{uuid.uuid4()}/report", json=without_id, headers=auth("mcp"))
    assert missing.status_code == 404


def test_device_status(client, upload, hazards, db):
    status = example("device-status.mock.json")
    status = {k: status[k] for k in ("device_id", "reported_at", "cache_backlog", "sensors")}
    upload(device_status=status)
    upload(device_status={**status, "reported_at": "2020-01-01T00:00:00Z", "cache_backlog": 99})  # late and stale
    upload(observation("mock-car-02"))
    get = lambda device: client.get(f"/v1/devices/{device}/status", headers=auth("mcp"))
    body = get("mock-car-01").json()
    validator("DeviceStatus").validate(body)
    assert body["online"] and body["cache_backlog"] == 2 and body["sensors"]["lidar_far"]["status"] == "dead"
    assert get("mock-car-02").json()["sensors"] is None  # unknown, not healthy
    assert get("nobody").status_code == 404
    db.execute("UPDATE devices SET last_seen_at = now() - interval '1 hour'")
    everyone = hazards(include="device_status")
    validator("HazardCollection").validate(everyone)
    assert [(d["device_id"], d["online"]) for d in everyone["device_status"]] == [
        ("mock-car-01", False), ("mock-car-02", False)]
    assert "device_status" not in hazards()


def test_place_name_is_looked_up_once_per_hazard(make_client, nominatim):
    client = make_client(geocode_hazards=True)
    send = lambda item: client.post("/v1/observations:batch", headers=auth("device"), json={"observations": [item]})
    read = lambda: client.get("/v1/hazards", headers=auth("app")).json()["features"][0]["properties"]["place_name"]
    send(observation(source="replay"))
    deadline = time.monotonic() + 10
    while read() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert read() == "Mock Road, Mock Town"
    send(observation("mock-car-02", source="replay", north_m=5))
    for _ in range(20):
        read()
    time.sleep(1.5)
    assert len(nominatim.requests) == 1


def test_mock_hazards_are_not_sent_to_the_geocoder(client, upload, nominatim):
    upload(observation())
    assert client.app.state.worker.name_next() is False and nominatim.requests == []


def test_mock_data(upload, hazards):
    batch = build_batch(0.001, 0.001)
    upload(*batch["observations"], device_status=batch["device_status"], passes=batch["passes"])
    first = hazards()["features"]
    assert {f["properties"]["status"] for f in first} == {"unconfirmed", "confirmed", "resolved"}
    assert all(f["properties"]["sources"] == ["mock"] for f in first)
    batch = build_batch(0.001, 0.001)
    upload(*batch["observations"], device_status=batch["device_status"], passes=batch["passes"])
    assert len(hazards()["features"]) == len(first)


def test_migrating_again_does_nothing(database_url):
    assert migrate(database_url) == []


@pytest.mark.parametrize("tokens", [("a" * 16, "a" * 16, "b" * 16), ("short", "a" * 16, "b" * 16)])
def test_weak_or_repeated_tokens_are_refused(tokens):
    with pytest.raises(ValueError):
        Settings("unused", *tokens)
