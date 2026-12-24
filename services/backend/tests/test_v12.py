"""Contract 1.2 against a real database: tracks, model speed, statistics, summary reports and pruning."""
import shutil
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from conftest import T0, auth, observation, passing
from psycopg.conninfo import make_conninfo
from test_contracts import example, validator

from safemob_backend import check_db
from safemob_backend import db as db_module

WINDOW = {"since": T0.isoformat(), "until": (T0 + timedelta(hours=24)).isoformat()}


def when(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def point(at=0.0, device="mock-car-01", source="mock", **changes):
    return {"device_id": device, "source": source, "recorded_at": when(at), "lat": 0.001, "lon": 0.001 + at / 1e5,
            "accuracy_m": 4.0, "method": "gps", "heading_deg": 90.0, "speed_mps": 8.0, "lidar_far_m": None,
            "lidar_near_m": 10.5, "imu_z_g": 1.0, **changes}


def status(device="mock-car-01", at=0.0, **model):
    return {"device_id": device, "reported_at": when(at), "cache_backlog": 0, "sensors": {"imu": {"status": "ok"}},
            "model": {"model_version": "m1", "window_s": 30.0, "frames": 300, "detections": 5, "fps": 10.0,
                      "inference_ms_avg": 80.0, "inference_ms_p95": 95.0, **model}}


@pytest.fixture
def send(client):
    def post(**body):
        response = client.post("/v1/observations:batch", headers=auth("device"), json={"observations": [], **body})
        assert response.status_code == 200, response.text
        validator("BatchResult").validate(response.json())
        return response.json()
    return post


@pytest.fixture
def get(client):
    def read(path, schema=None, **params):
        response = client.get(path, params=params, headers=auth("app"))
        assert response.status_code == 200, response.text
        if schema:
            validator(schema).validate(response.json())
        return response.json()
    return read


# ---------- tracks and devices ----------

def test_track_is_stored_once_and_read_back(send, get):
    points = [point(i) for i in range(5)]
    assert send(track=points)["track"] == {"stored": 5, "duplicate": 0, "rejected": 0, "reason": None}
    again = send(track=[*points, points[0], point(5)])["track"]
    assert (again["stored"], again["duplicate"]) == (1, 6)
    track = get("/v1/devices/mock-car-01/track", "DeviceTrack", **WINDOW)
    assert track == {"device_id": "mock-car-01", "points": [*points, point(5)], "truncated": False}
    newest = get("/v1/devices/mock-car-01/track", limit=2, **WINDOW)
    assert newest["points"] == [point(4), point(5)] and newest["truncated"]
    part = get("/v1/devices/mock-car-01/track", since=when(1), until=when(3))
    assert part["points"] == [point(1), point(2)]  # since is included, until is not
    assert get("/v1/devices/mock-car-01/track")["points"] == []  # the last 24 hours


def test_unknown_device_has_no_track(client):
    assert client.get("/v1/devices/nobody/track", headers=auth("app")).status_code == 404


def test_a_bad_point_does_not_lose_hazards_or_other_points(send, hazards):
    result = send(observations=[observation()], track=[point(0), point(1, lat=95), "x", point(2)])
    assert result["results"][0]["outcome"] == "stored" and len(hazards()["features"]) == 1
    assert (result["track"]["stored"], result["track"]["rejected"]) == (2, 2) and result["track"]["reason"]


def test_devices(send, get):
    assert get("/v1/devices", "DeviceList") == {"devices": []}
    send(observations=[observation("mock-car-02")])
    send(track=[point(1), point(0)], device_status=status(at=1, fps=None))
    send(track=[point(-60)])  # an old point that arrives late is not the last position
    first, second = get("/v1/devices", "DeviceList")["devices"]
    assert (first["device_id"], second["device_id"]) == ("mock-car-01", "mock-car-02") and first["online"]
    assert first["last_position"] == point(1)
    assert first["model"] == {**status(at=1, fps=None)["model"], "recorded_at": when(1)}
    assert first["sensors"] == {"imu": {"status": "ok", "last_reading_at": None, "detail": None}}
    assert second["last_position"] is second["model"] is second["sensors"] is None


def test_last_position_without_a_track_is_where_the_car_saw_the_hazard(send, get):
    send(observations=[observation(), observation(at=60, location=None)])
    found = get("/v1/devices", "DeviceList")["devices"][0]["last_position"]
    assert found["recorded_at"] == when(0) and found["lat"] == pytest.approx(0.001, abs=1e-6)
    assert (0.001 - found["lon"]) * 111320 == pytest.approx(10, abs=0.1)  # heading east, hazard 10 m ahead


# ---------- nothing without a hazard ----------

def test_by_default_only_hazards_reach_the_database(make_client, db):
    client = make_client(store_without_hazards=False, track_retention_days=30, runtime_retention_days=30)
    tables = ("devices", "observations", "hazards", "track_points", "model_runtime", "clear_passes")
    counts = lambda: [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables]

    def post(*observations):
        body = {"observations": list(observations), "track": [point()], "passes": [passing(at=3600 * 5)],
                "device_status": {**status(), "reported_at": datetime.now(timezone.utc).isoformat()}}
        response = client.post("/v1/observations:batch", headers=auth("device"), json=body)
        assert response.status_code == 200
        validator("BatchResult").validate(response.json())
    post()
    post(observation(confidence={"vision": 2}))
    assert counts() == [0] * 6
    seen = observation()
    post(seen)
    assert counts() == [1, 1, 1, 0, 1, 0]
    post(seen)  # a duplicate is still a hazard, so the newer status counts
    assert counts() == [1, 1, 1, 0, 2, 0]


# ---------- statistics ----------

def test_stats(send, get, db):
    send(observations=[observation(), observation(at=3600, north_m=500, evidence={"imu_confirmed": True}),
                       observation("car-01", at=7200, source="live", hazard_class="debris"),
                       observation("car-01", at=7300, source="live", kind="dynamic", hazard_class="dog")])
    everything = get("/v1/stats", "Stats", include_test=True, **WINDOW)
    assert everything["hazards"]["total"] == 3 and everything["hazards"]["by_status"]["confirmed"] == 1
    assert everything["hazards"]["by_class"] == [{"hazard_class": "pothole", "count": 2},
                                                 {"hazard_class": "debris", "count": 1}]
    assert everything["observations_by_hour"] == [{"hour": when(3600 * h), "count": n} for h, n in ((0, 1), (1, 1), (2, 2))]
    assert everything["observations_total"] == 4 and everything["devices_total"] == 2
    live = get("/v1/stats", "Stats", **WINDOW)
    assert (live["hazards"]["total"], live["observations_total"], live["devices_total"]) == (1, 2, 1)
    db.execute("UPDATE devices SET last_seen_at = now() - interval '1 hour'")
    assert get("/v1/stats", include_test=True)["devices_online"] == 0
    empty = get("/v1/stats", "Stats")
    assert empty["hazards"]["total"] == 0 and empty["observations_by_hour"] == [] and empty["devices_total"] == 1


def test_performance_of_nothing(get):
    empty = get("/v1/model/performance", "ModelPerformance")
    assert (empty["observations"], empty["hazards"], empty["by_class"], empty["model_versions"]) == (0, 0, [], [])
    assert empty["vision_confidence_avg"] is empty["imu_confirmation_rate"] is empty["hazard_confirmation_rate"] is None
    assert empty["runtime"]["samples"] == 0 and empty["runtime"]["fps_avg"] is None


def test_performance(send, get):
    send(observations=[observation(confidence={"vision": 0.6, "fused": 0.9}, evidence={"imu_confirmed": True}),
                       observation(at=60, north_m=500, evidence={"imu_confirmed": False}),
                       observation(at=120, north_m=1000, hazard_class="debris"),
                       observation("mock-car-02", at=180, north_m=1500, hazard_class="debris", model_version="m2")],
         device_status=status(at=100))
    send(device_status=status(at=130, window_s=10.0, frames=100, fps=20.0, inference_ms_avg=40.0, inference_ms_p95=50.0))
    send(device_status=status(at=130))  # the same report again
    send(device_status=status(at=160, fps=None, inference_ms_avg=None, inference_ms_p95=None))
    found = get("/v1/model/performance", "ModelPerformance", include_test=True, **WINDOW)
    assert found["model_versions"] == ["m1", "m2", "mock"] and found["observations"] == 4
    assert found["vision_confidence_avg"] == pytest.approx(0.75) and found["fused_confidence_avg"] == pytest.approx(0.825)
    assert (found["imu_checked"], found["imu_confirmed"], found["imu_confirmation_rate"]) == (2, 1, 0.5)
    assert (found["hazards"], found["hazards_confirmed"], found["hazard_confirmation_rate"]) == (4, 1, 0.25)
    assert [(c["hazard_class"], c["observations"], c["imu_checked"]) for c in found["by_class"]] == [
        ("debris", 2, 0), ("pothole", 2, 2)]
    assert found["runtime"] == {"samples": 3, "latest_at": when(160), "fps_avg": 12.5, "inference_ms_avg": 70.0,
                                "inference_ms_p95_max": 95.0}
    assert found["validation"]["precision"] == pytest.approx(0.789, abs=0.001)

    second = get("/v1/model/performance", include_test=True, device_id="mock-car-02", **WINDOW)
    assert (second["observations"], second["hazards"], second["runtime"]["samples"]) == (1, 1, 0)
    live = get("/v1/model/performance", **WINDOW)
    assert (live["observations"], live["hazards"], live["runtime"]["samples"]) == (0, 0, 0)


def test_speed_of_a_live_car_counts_as_live(send, get):
    send(track=[point(device="car-01", source="live")], device_status=status("car-01"))
    send(device_status=status("car-01", at=30))  # nothing in this upload says what it is, but the car said so before
    assert get("/v1/model/performance", **WINDOW)["runtime"]["samples"] == 2


# ---------- summary reports ----------

def test_summary_reports(client, get, db):
    report = example("summary-report.mock.json")
    post = lambda body: client.post("/v1/reports", json=body, headers=auth("mcp"))
    first = post(report)
    assert first.status_code == 201
    validator("SummaryReport").validate(first.json())
    assert {k: first.json()[k] for k in report} == report
    again = post({**report, "summary": "another text"})
    assert again.status_code == 200 and again.json() == first.json()
    without_id = {k: v for k, v in report.items() if k != "report_id"}
    others = [post(without_id).json() for _ in range(2)]
    db.execute("UPDATE summary_reports SET created_at = created_at - interval '1 hour' WHERE report_id = %s",
               (report["report_id"],))
    page = get("/v1/reports", "SummaryReportList", limit=2)
    assert {r["report_id"] for r in page["reports"]} == {r["report_id"] for r in others} and page["truncated"]
    rest = get("/v1/reports", before=page["reports"][-1]["created_at"])
    assert rest["reports"][-1]["report_id"] == report["report_id"] and not rest["truncated"]
    assert get(f"/v1/reports/{report['report_id']}", "SummaryReport")["facts"] == report["facts"]
    assert client.get(f"/v1/reports/{uuid.uuid4()}", headers=auth("app")).status_code == 404


# ---------- pruning ----------

def test_pruning_deletes_only_old_tracks_and_speeds(make_client, db):
    client = make_client(track_retention_days=30, runtime_retention_days=30)
    # Old and recent relative to now, so that the test keeps working on any date.
    now = datetime.now(timezone.utc)
    old, recent = (now - timedelta(days=40)).isoformat(), (now - timedelta(days=1)).isoformat()
    body = {"observations": [observation(detected_at=old)], "passes": [passing()],
            "track": [point(recorded_at=old), point(recorded_at=recent)],
            "device_status": {**status(), "reported_at": old}}
    db.execute("INSERT INTO summary_reports (period_since, period_until, facts, summary, summary_source) "
               "VALUES ('2020-01-01', '2020-01-02', '{}', 'mock', 'template')")
    assert client.post("/v1/observations:batch", headers=auth("device"), json=body).status_code == 200
    count = lambda table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    assert (count("track_points"), count("model_runtime")) == (1, 0)
    assert (count("observations"), count("hazards"), count("summary_reports"), count("devices")) == (1, 1, 1, 1)


def test_only_one_process_prunes_at_a_time(make_client, db, send):
    old = datetime.now(timezone.utc) - timedelta(days=40)
    send(track=[point(recorded_at=(old + timedelta(seconds=i)).isoformat()) for i in range(3)])
    pruner = make_client(track_retention_days=30).app.state.pruner
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(7305003)")
        assert pruner._round("track_points", 30) == 0
    assert pruner._round("track_points", 30) == 3


# ---------- migration ----------

@pytest.fixture
def old_database(database_url, tmp_path, monkeypatch):
    """A second temporary database that has only 0001."""
    name = f"safemob_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    try:
        url = make_conninfo(database_url, dbname=name)
        shutil.copy(db_module.MIGRATIONS / "0001_init.sql", tmp_path)
        with monkeypatch.context() as patch:
            patch.setattr(db_module, "MIGRATIONS", tmp_path)
            assert db_module.migrate(url) == ["0001_init.sql"]
        yield url
    finally:
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


def test_upgrading_a_database_with_data(old_database):
    with psycopg.connect(old_database, autocommit=True) as conn:
        conn.execute("INSERT INTO devices (device_id) VALUES ('car-01'), ('silent')")
        for source, day in (("mock", 1), ("live", 2)):
            conn.execute("INSERT INTO observations (observation_id, device_id, source, detected_at, hazard_class, kind, payload) "
                         "VALUES (gen_random_uuid(), 'car-01', %s, %s, 'pothole', 'static', '{}')",
                         (source, datetime(2026, 1, day, tzinfo=timezone.utc)))
        assert check_db.inspect(conn)["pending"] == ["0002_tracks_runtime_reports.sql"]
        assert db_module.migrate(old_database) == ["0002_tracks_runtime_reports.sql"]
        assert conn.execute("SELECT device_id, source FROM devices ORDER BY 1").fetchall() == [
            ("car-01", "live"), ("silent", None)]
        assert conn.execute("SELECT count(*) FROM observations").fetchone() == (2,)


def test_check_db(database_url, old_database, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert check_db.main() == 0
    assert "up to date" in capsys.readouterr().out
    with psycopg.connect(old_database, autocommit=True) as conn:
        conn.execute("CREATE TABLE track_points (x int)")
        lines, ready = check_db.report(check_db.inspect(conn))
    assert not ready and "Existing names that clash with ours: track_points" in lines
