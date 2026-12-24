"""Contract 1.2 without a database: tokens, request checks, the shape of answers, settings and check_db."""
import json
import re
import sys
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from conftest import TOKENS, auth
from fastapi.testclient import TestClient
from test_contracts import CONTRACTS, ROOT, example, validator

from safemob_backend import check_db, insights, intake
from safemob_backend.app import create_app
from safemob_backend.contract import Contract
from safemob_backend.db import MIGRATIONS
from safemob_backend.intake import _check_track
from safemob_backend.retention import ROUND, Pruner
from safemob_backend.settings import Settings, load_validation

REPORT = f"/v1/reports/{uuid.uuid4()}"
READS = ["/v1/devices", "/v1/devices/x/track", "/v1/stats", "/v1/model/performance", "/v1/reports", REPORT]
SINCE, UNTIL = datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 2, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def client():
    settings = Settings("postgresql://nobody@127.0.0.1:1/none", TOKENS["device"], TOKENS["app"], TOKENS["mcp"])
    return TestClient(create_app(settings))  # not entered as a context, so it never connects


# ---------- requests that are refused before the database is asked ----------

@pytest.mark.parametrize("path", READS)
def test_reads_need_app_or_mcp_token(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers=auth("device")).status_code == 403


def test_only_hermes_may_store_a_summary(client):
    assert client.post("/v1/reports", json={}).status_code == 401
    for role, status in (("device", 403), ("app", 403), ("mcp", 422)):
        assert client.post("/v1/reports", json={}, headers=auth(role)).status_code == status


@pytest.mark.parametrize("path", [
    "/v1/stats?since=yesterday", "/v1/stats?since=2026-01-02T00:00:00Z&until=2026-01-01T00:00:00Z",
    "/v1/stats?until=0001-01-01T00:00:00Z", "/v1/stats?since=0001-01-01T00:00:00%2B14:00", "/v1/stats?include_test=x",
    "/v1/model/performance?device_id=a%20b", "/v1/model/performance?device_id=",
    "/v1/devices/x/track?limit=0", "/v1/devices/x/track?limit=5001", "/v1/devices/a%20b/track",
    "/v1/reports?limit=101", "/v1/reports?before=soon", "/v1/reports/not-a-uuid"])
def test_bad_values(client, path):
    assert client.get(path, headers=auth("app")).status_code == 422


@pytest.mark.parametrize("change", [
    {"summary": ""}, {"summary_source": "human"}, {"facts": {}}, {"extra": 1}, {"report_id": "1"},
    {"period_since": "2026-02-30T00:00:00Z"}, {"period_since": "2027-01-01T00:00:00Z"}, {"summary": "bad \x00 text"}])
def test_bad_summary_reports(client, change):
    body = {**example("summary-report.mock.json"), **change}
    assert client.post("/v1/reports", json=body, headers=auth("mcp")).status_code == 422


# ---------- upload ----------

def point(**changes):
    return {**example("device-track.mock.json")["points"][0], **changes}


def test_bad_track_points_are_left_out_one_by_one():
    contract = Contract(CONTRACTS)
    ahead = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    bad = [5, None, {}, point(lat=91), point(lon=None), point(source="external"), point(extra=1), point(speed_mps=1e300),
           point(device_id="a\x00"), point(recorded_at="2026-02-30T00:00:00Z"), point(recorded_at=ahead)]
    batch = {"observations": [], "track": [point(), *bad, point(recorded_at="2026-12-23T08:10:09Z", imu_z_g=None)]}
    assert contract.problem("BatchEnvelope", batch) is None  # so the hazards in the batch are stored
    points, problems = _check_track(contract, batch["track"])
    assert [p["recorded_at"][17:19] for _, p in points] == ["00", "09"] and len(problems) == len(bad)


def test_upload_limits():
    contract = Contract(CONTRACTS)
    assert contract.problem("BatchEnvelope", {"observations": [], "track": [point()] * 500}) is None
    assert contract.problem("BatchEnvelope", {"observations": [], "track": [point()] * 501})
    status = example("batch.mock.json")["device_status"]
    for model in ({}, {**status["model"], "frames": -1}, {**status["model"], "fps": "fast"}):
        assert contract.problem("BatchEnvelope", {"observations": [], "device_status": {**status, "model": model}})


# ---------- answers ----------

def test_devices_shape():
    empty = dict.fromkeys([f"point_{c}" for c in insights._POINT_COLUMNS] + [f"model_{c}" for c in insights._RUNTIME_COLUMNS])
    row = {**empty, "device_id": "mock-car-01", "online": True, "last_seen_at": SINCE, "reported_at": None,
           "cache_backlog": None, "sensors": None, "seen_at": None, "seen": None}
    bare = insights._shape_device(row)
    assert bare["sensors"] is None and bare["last_position"] is None and bare["model"] is None
    full = insights._shape_device({
        **row, "sensors": {"imu": {"status": "ok"}},
        **{f"point_{k}": v for k, v in point().items() if k != "device_id"}, "point_recorded_at": UNTIL,
        **{f"model_{k}": v for k, v in example("batch.mock.json")["device_status"]["model"].items()},
        "model_recorded_at": UNTIL})
    assert full["sensors"]["imu"] == {"status": "ok", "last_reading_at": None, "detail": None}
    assert full["last_position"] == point(recorded_at="2026-01-02T00:00:00.000Z") and full["model"]["fps"] is None
    validator("DeviceList").validate({"devices": [bare, full]})


def test_last_position_is_the_place_of_the_car_not_of_the_hazard():
    """Put a hazard on the map the way the car does it, and go back."""
    sys.path.insert(0, str(ROOT / "packages" / "hazard_geo"))
    from hazard_geo.pose import offset_latlon, vehicle_to_east_north
    for lat, lon, heading, ahead, left in ((28.6, 77.2, 92.0, 10.4, -0.6), (-33.9, 151.2, 200.0, 25.0, 3.0),
                                           (0.0, 179.99999, 90.0, 20.0, 0.0), (60.0, 10.0, 359.9, 3.5, 0.0)):
        there = offset_latlon(lat, lon, *vehicle_to_east_north(ahead, left, heading))
        seen = {**example("observation.mock.json"), "heading_deg": heading,
                "position_vehicle_m": {"x": ahead, "y": left, "z": None},
                "location": {"lat": there[0], "lon": there[1], "accuracy_m": 5.0, "method": "gps"}}
        track = dict.fromkeys(insights._POINT_COLUMNS)
        row = {"device_id": "mock-car-01", "seen_at": UNTIL, "seen": seen}
        found = insights._last_position(row, track)
        validator("TrackPoint").validate(found)
        assert found["lat"] == pytest.approx(lat, abs=2e-7) and found["lon"] == pytest.approx(lon, abs=3e-7)
        assert found["imu_z_g"] is None and found["recorded_at"] == "2026-01-02T00:00:00.000Z"
        assert found["lidar_near_m"] == seen["evidence"]["lidar_near_m"]
    newer = {k: v for k, v in point().items() if k != "device_id"} | {"recorded_at": UNTIL + timedelta(seconds=1)}
    assert insights._last_position(row, newer)["lat"] == point()["lat"]  # a newer track point is better
    far = {**row, "seen": {**seen, "position_vehicle_m": {"x": 1e300, "y": 0, "z": None}}}
    assert insights._last_position(far, track) is None


# ---------- nothing without a hazard ----------

class NoDatabase:
    def connection(self):
        raise AssertionError("the database was used")


class Recorder:
    """Stands in for the pool and notes what would be written."""
    def __init__(self, monkeypatch):
        self.written = []
        monkeypatch.setattr(intake, "_write", lambda conn, rules, results, valid, status, passes, points:
                            self.written.append((len(valid), status, passes, points)) or (len(points), False))

    def connection(self):
        return nullcontext()


def full_batch(**changes):
    batch = example("batch.mock.json")
    return {**batch, "passes": batch["passes"], **changes}


@pytest.mark.parametrize("observations", [[], ["not an object"], [{**example("observation.mock.json"), "source": "external"}]])
def test_a_batch_without_a_hazard_does_not_touch_the_database(observations):
    result, stored, _ = intake.ingest(NoDatabase(), Contract(CONTRACTS), None, full_batch(observations=observations), False)
    validator("BatchResult").validate(result)
    assert not stored and result["ignored"] == ["device_status", "passes", "track"]
    assert [r["outcome"] for r in result["results"]] == ["rejected"] * len(observations)
    assert (result["track"]["stored"], result["track"]["rejected"]) == (0, 3) and "STORE_WITHOUT" in result["track"]["reason"]


def test_an_empty_upload_is_answered_over_http_without_a_database(client):
    body = full_batch(observations=[])
    response = client.post("/v1/observations:batch", json=body, headers=auth("device"))
    assert response.status_code == 200 and response.json()["results"] == []  # the pool of this client is closed


def test_next_to_a_hazard_only_the_status_of_its_car_is_stored(monkeypatch):
    pool, contract = Recorder(monkeypatch), Contract(CONTRACTS)
    batch = full_batch()
    result, stored, _ = intake.ingest(pool, contract, None, batch, False)
    validator("BatchResult").validate(result)
    assert stored and pool.written == [(2, batch["device_status"], [], [])] and result["ignored"] == ["passes", "track"]
    other = {**batch["device_status"], "device_id": "another-car"}
    result, _, _ = intake.ingest(pool, contract, None, {"observations": batch["observations"], "device_status": other}, False)
    assert pool.written[1][1] is None and result["ignored"] == ["device_status"]


def test_the_setting_brings_the_rest_back(monkeypatch):
    pool, batch = Recorder(monkeypatch), full_batch(observations=[])
    result, stored, _ = intake.ingest(pool, Contract(CONTRACTS), None, batch, True)
    assert stored and "ignored" not in result and result["track"]["stored"] == 3
    (count, status, passes, points), = pool.written
    assert (count, status, passes, len(points)) == (0, batch["device_status"], batch["passes"], 3)


def test_stats_shape():
    def row(name, level, status, n):
        return {"hazard_class": name, "severity_level": level, "status": status, "n": n}
    stats = insights._shape_stats(SINCE, UNTIL, False, [
        row("debris", "low", "unconfirmed", 1), row("pothole", "high", "confirmed", 2), row("pothole", "low", "resolved", 3)],
        [{"hour": SINCE, "n": 7}, {"hour": SINCE + timedelta(hours=5), "n": 1}], {"total": 3, "online": 1})
    validator("Stats").validate(stats)
    assert stats["hazards"] == {
        "total": 6, "by_severity": {"low": 4, "medium": 0, "high": 2, "critical": 0},
        "by_status": {"unconfirmed": 1, "confirmed": 2, "resolved": 3},
        "by_class": [{"hazard_class": "pothole", "count": 5}, {"hazard_class": "debris", "count": 1}]}
    assert stats["observations_total"] == 8
    validator("Stats").validate(insights._shape_stats(SINCE, UNTIL, True, [], [], {"total": 0, "online": 0}))


def performance(**changes):
    total = {"is_total": True, "hazard_class": None, "observations": 0, "vision": None, "fused": None, "imu_checked": 0,
             "imu_confirmed": 0, "versions": None, **changes}
    runtime = {"samples": 0, "latest_at": None, "fps": None, "ms": None, "p95": None, "versions": None}
    return insights._shape_performance(SINCE, UNTIL, None, False, [total], {"total": 0, "confirmed": 0}, runtime, None)


def test_nothing_measured_is_null_not_zero():
    empty = performance()
    validator("ModelPerformance").validate(empty)
    assert empty["imu_confirmation_rate"] is None and empty["hazard_confirmation_rate"] is None
    assert empty["vision_confidence_avg"] is None and empty["model_versions"] == [] and empty["by_class"] == []
    assert empty["runtime"] == {"samples": 0, "latest_at": None, "fps_avg": None, "inference_ms_avg": None,
                                "inference_ms_p95_max": None}
    assert performance(imu_checked=3)["imu_confirmation_rate"] == 0  # checked and never confirmed is a real zero


@pytest.mark.parametrize("name", ["stats.mock.json", "model-performance.mock.json", "devices.mock.json",
                                  "device-track.mock.json", "summary-report.mock.json"])
def test_examples_have_the_keys_of_the_web_app(name):
    """Every key in the examples is in contract.ts, which the web app is built on."""
    source = (ROOT / "apps/web/src/contract.ts").read_text(encoding="utf-8")
    free = {"camera", "lidar_near", "lidar_far", "imu", "gps"}

    def keys(value):
        if isinstance(value, dict):
            return set(value) | {k for v in value.values() for k in keys(v)}
        return {k for v in value for k in keys(v)} if isinstance(value, list) else set()
    wrappers = {"devices", "points", "truncated", "low", "medium", "high", "critical", "unconfirmed", "confirmed", "resolved"}
    assert not {k for k in keys(example(name)) - free - wrappers if not re.search(rf"\b{k}\??:", source)}


# ---------- settings ----------

def test_validation_figures_come_from_the_model_file(tmp_path):
    file = json.loads((ROOT / "models/thresholds.json").read_text(encoding="utf-8"))
    found = load_validation(ROOT / "models/thresholds.json")
    assert (found["precision"], found["recall"]) == (file["f1_optimal"]["precision"], file["f1_optimal"]["recall"])
    assert (found["map50"], found["map50_95"]) == (file["f1_optimal"]["mAP50"], file["f1_optimal"]["mAP50_95"])
    assert file["note"] in found["note"] and "Validation set" in found["note"]
    assert load_validation(tmp_path / "missing.json") is None
    for text in ("{", "[]", "{}", '{"f1_optimal": {"precision": "x"}}'):
        (tmp_path / "bad.json").write_text(text, encoding="utf-8")
        assert load_validation(tmp_path / "bad.json") is None


def test_settings_from_the_environment(tmp_path):
    env = {"DATABASE_URL": "unused", "DEVICE_TOKEN": TOKENS["device"], "APP_TOKEN": TOKENS["app"],
           "MCP_TOKEN": TOKENS["mcp"]}
    normal = Settings.from_env(env)
    assert normal.store_without_hazards is False
    assert Settings.from_env({**env, "STORE_WITHOUT_HAZARDS": "true"}).store_without_hazards is True
    assert Settings.from_env({**env, "STORE_WITHOUT_HAZARDS": "false"}).store_without_hazards is False
    assert (normal.track_retention_days, normal.runtime_retention_days) == (30, 90) and normal.thresholds_file.exists()
    changed = Settings.from_env({**env, "TRACK_RETENTION_DAYS": "0", "RUNTIME_RETENTION_DAYS": "7",
                                 "THRESHOLDS_FILE": str(tmp_path / "t.json")})
    assert (changed.track_retention_days, changed.runtime_retention_days) == (0, 7)
    assert changed.thresholds_file == tmp_path / "t.json"
    with pytest.raises(ValueError):
        Settings.from_env({**env, "TRACK_RETENTION_DAYS": "-1"})


# ---------- pruning ----------

def test_pruning_is_due_once_an_hour_and_never_raises(monkeypatch, caplog):
    pruner = Pruner(None, {"track_points": 30, "model_runtime": 0})
    assert pruner.due() and not pruner.due()
    rounds = []
    monkeypatch.setattr(pruner, "_round", lambda table, days: rounds.append((table, days)) or (ROUND if len(rounds) < 3 else 1))
    pruner.run()
    assert rounds == [("track_points", 30)] * 3  # 0 days means keep, and full rounds are followed by another
    monkeypatch.undo()
    pruner.run()                                 # there is no pool, so this fails
    assert "Pruning failed" in caplog.text
    assert not Pruner(None, {"track_points": 0, "model_runtime": 0}).due()


# ---------- migrations and check_db ----------

def test_schema_file_is_all_migrations_in_order():
    schema = (CONTRACTS / "schema.sql").read_text(encoding="utf-8")
    files = sorted(MIGRATIONS.glob("*.sql"))
    assert [f.name for f in files] == ["0001_init.sql", "0002_tracks_runtime_reports.sql"]
    assert schema.endswith("\n".join(f.read_text(encoding="utf-8").rstrip("\n") + "\n" for f in files))
    header = schema[:schema.index(files[0].read_text(encoding="utf-8")[:40])]
    assert all(not line or line.startswith("--") for line in header.splitlines())


FACTS = {"version_number": 160004, "version": "16.4", "replica": False, "schema": "public", "may_create_tables": True,
         "postgis_installed": None, "postgis_available": "3.4", "postgis_usable": False, "may_create_extension": True,
         "record_unreadable": False, "applied": [], "pending": ["0001_init.sql"], "clashes": []}


@pytest.mark.parametrize("change,ready,words", [
    ({}, True, "available, not installed"),
    ({"may_create_extension": False}, True, "NOTE: PostgreSQL's own rules"),
    ({"postgis_available": None}, False, "not available"),
    ({"postgis_installed": "3.4", "postgis_usable": False}, False, "search_path"),
    ({"version_number": 130000}, False, "14 or newer"),
    ({"may_create_tables": False}, False, "may not create tables"),
    ({"replica": True}, False, "read-only copy"),
    ({"clashes": ["devices", "reports"]}, False, "devices, reports"),
    ({"record_unreadable": True}, False, "safemob_migrations"),
    ({"postgis_installed": "3.4", "postgis_usable": True, "pending": [], "applied": ["0001_init.sql"],
      "may_create_tables": False}, True, "up to date"),
])
def test_check_db_report(change, ready, words):
    lines, result = check_db.report({**FACTS, **change})
    assert result is ready and words in "\n".join(lines)


def test_check_db_knows_what_the_migrations_make():
    names = {n for f in MIGRATIONS.glob("*.sql") for n in check_db.created_by(f.read_text(encoding="utf-8"))}
    assert {"devices", "hazards", "observations", "reports", "track_points", "model_runtime", "summary_reports",
            "observations_detected_at"} <= names


@pytest.mark.parametrize("url,message", [
    ("postgresql://user:s3cret/@db.example/x", None),
    ("postgresql://user:s3cret@db.example/x", "password authentication failed for user \"user\" at db.example"),
    ("postgresql://user:s3cret@db.example/x", "failed to resolve host 'cret@db.example'"),
    ("postgresql://user:s3cret@db.example/x", "strange s3cret"),
])
def test_check_db_never_prints_the_address(monkeypatch, capsys, url, message):
    def refuse(*_, **__):
        raise psycopg.OperationalError(message)
    monkeypatch.setattr(psycopg, "connect", refuse)
    monkeypatch.setenv("DATABASE_URL", url)
    assert check_db.main() == 2
    output = "".join(capsys.readouterr())
    assert output and not any(secret in output for secret in ("cret", "db.example", "user:"))
