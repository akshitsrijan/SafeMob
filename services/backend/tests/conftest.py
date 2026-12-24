"""Tests run against a real PostGIS server named by TEST_DATABASE_URL.

Each run CREATES a new database on that server and DROPS it afterwards, so never point it at the server that holds
real data. Without the variable these tests are skipped.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from safemob_backend.app import create_app
from safemob_backend.db import migrate
from safemob_backend.settings import Settings
from safemob_maps import MapSettings

TOKENS = {"device": "test-device-token-0", "app": "test-app-token-0000", "mcp": "test-mcp-token-0000"}
T0 = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
METRE_LAT = 1 / 110_574  # degrees of latitude per metre at the equator


def auth(role):
    return {"Authorization": f"Bearer {TOKENS[role]}"}


@pytest.fixture(scope="session")
def database_url():
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.skip("Set TEST_DATABASE_URL to a PostGIS server to run the database tests")
    name = f"safemob_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    try:
        url = make_conninfo(server, dbname=name)
        assert migrate(url) == ["0001_init.sql", "0002_tracks_runtime_reports.sql"]
        yield url
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def db(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("TRUNCATE devices, hazards, observations, clear_passes, reports, external_hazards, geocode_cache, "
                     "track_points, model_runtime, summary_reports")
        conn.execute("UPDATE geocode_throttle SET next_request_at = '-infinity'")
        yield conn


class StubNominatim:
    """Stands in for the public service. Tests never call the real one."""

    def __init__(self):
        self.requests, self.times, self.status = [], [], 200
        self.body = {"display_name": "Mock Road, Mock Town", "address": {"road": "Mock Road", "town": "Mock Town"}}

    def __call__(self, request):
        import time
        self.requests.append(request)
        self.times.append(time.monotonic())
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def nominatim():
    return StubNominatim()


@pytest.fixture
def make_client(db, database_url, nominatim):
    clients = []

    def make(**changes):
        # The test data is old, so pruning is off unless a test turns it on. Tracks and passes are normally refused.
        options = {"geocode_hazards": False, "store_without_hazards": True, "track_retention_days": 0, "runtime_retention_days": 0, "maps": MapSettings(nominatim_url="http://nominatim.invalid"), **changes}
        settings = Settings(database_url=database_url, device_token=TOKENS["device"], app_token=TOKENS["app"],
                            mcp_token=TOKENS["mcp"], **options)
        client = TestClient(create_app(settings, httpx.Client(transport=httpx.MockTransport(nominatim))))
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def observation(device="mock-car-01", north_m=0.0, at=0.0, **changes):
    """A mock observation `north_m` metres from a fixed point, `at` seconds after T0."""
    value = {
        "observation_id": str(uuid.uuid4()), "device_id": device, "source": "mock",
        "detected_at": (T0 + timedelta(seconds=at)).isoformat().replace("+00:00", "Z"),
        "hazard_class": "pothole", "kind": "static", "confidence": {"vision": 0.8, "fused": 0.8},
        "severity": {"level": "medium", "reason": "mock"}, "position_vehicle_m": {"x": 10, "y": 0, "z": None},
        "location": {"lat": 0.001 + north_m * METRE_LAT, "lon": 0.001, "accuracy_m": 4.0, "method": "gps"},
        "heading_deg": 90.0, "speed_mps": 8.0,
        "evidence": {"lidar_far_m": None, "lidar_near_m": None, "imu_z_peak_g": None, "imu_confirmed": None},
        "bbox_xyxy_px": [1, 2, 3, 4], "model_version": "mock",
    }
    for key, change in changes.items():
        value[key] = {**value[key], **change} if isinstance(change, dict) and isinstance(value[key], dict) else change
    return value


def passing(device="mock-car-01", at=0.0, north_m=0.0, **changes):
    return {"device_id": device, "source": "mock", "passed_at": (T0 + timedelta(seconds=at)).isoformat(),
            "lat": 0.001 + north_m * METRE_LAT, "lon": 0.001, "accuracy_m": 4.0, "heading_deg": 90.0, **changes}


@pytest.fixture
def upload(client):
    from test_contracts import validator

    def send(*observations, **extra):
        response = client.post("/v1/observations:batch", headers=auth("device"),
                               json={"observations": list(observations), **extra})
        assert response.status_code == 200, response.text
        validator("BatchResult").validate(response.json())
        return response.json()["results"]
    return send


@pytest.fixture
def hazards(client):
    def get(**params):
        response = client.get("/v1/hazards", params=params, headers=auth("app"))
        assert response.status_code == 200, response.text
        return response.json()
    return get
