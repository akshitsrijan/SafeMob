import asyncio

import pytest
from mock_backend import device, hazard, iso, observation

from safemob_mcp.health import HealthMonitor, disagreement, hazard_flags
from safemob_mcp.service import Service


@pytest.fixture
def monitor(make_settings):
    return HealthMonitor(make_settings())


def codes(problems):
    return [p["code"] for p in problems]


def test_healthy_device_has_no_problems(monitor):
    assert monitor.device_problems(device()) == []


def test_quiet_car_is_normal_and_problems_name_the_upload_time(backend, make_settings, monitor):
    quiet = device(online=False, backlog=900, sensors={"imu": {"status": "dead", "last_reading_at": None}})
    quiet["reported_at"] = "2026-01-01T08:00:00.000Z"
    problems = monitor.device_problems(quiet)
    assert codes(problems) == ["backlog_high", "sensor_dead"]
    assert all("last hazard upload" in p["message"] and "2026-01-01T08:00:00.000Z" in p["message"] for p in problems)
    backend.add(device(online=False))

    async def go(**changes):
        service = Service(make_settings(**changes))
        health, one = await service.get_system_health(), await service.get_device_status("car-01")
        every, stats = await service.list_devices(), await service.get_stats()
        await service.close()
        return health, one["data"]["device"], every["data"][0], stats["data"]

    health, *views, stats = asyncio.run(go())
    assert health["status"] == "ok" and "quiet car is normal" in health["note"]
    for view in (*views, health["data"]["devices"][0]):
        assert view["last_upload_at"] and "online" not in view and "last_seen_at" not in view
    assert "devices_online" not in stats
    health, *views, stats = asyncio.run(go(device_heartbeats=True))
    assert codes(health["data"]["problems"]) == ["device_offline"]
    assert views[0]["online"] is False and stats["devices_online"] == 0


def test_offline_dead_and_unknown_sensors(make_settings):
    monitor = HealthMonitor(make_settings(device_heartbeats=True))
    sensors = {
        "imu": {"status": "dead", "last_reading_at": iso(5), "detail": None},
        "gps": {"status": "degraded", "last_reading_at": None, "detail": None},
        "camera": {"status": "ok"},
    }
    assert codes(monitor.device_problems(device(online=False, sensors=sensors))) == ["device_offline", "sensor_dead", "sensor_degraded"]
    assert codes(monitor.device_problems({**device(), "sensors": None})) == ["sensor_health_unknown"]


def test_growing_backlog_needs_distinct_rising_reports(monitor):
    def at(minutes_ago, backlog):
        return codes(monitor.device_problems({**device(backlog=backlog), "reported_at": iso(minutes_ago)}))

    assert at(9, 5) == [] and at(9, 5) == [] and at(9, 5) == []  # the same report read three times
    assert at(8, 9) == []
    assert at(7, 20) == ["backlog_growing"]
    assert at(6, 4) == []  # it drained
    assert codes(monitor.device_problems(device("car-02", backlog=900))) == ["backlog_high"]
    assert codes(monitor.device_problems(device("car-03", backlog=None))) == []


def test_missing_readings_are_not_disagreement():
    assert disagreement(observation(imu=None), 0.6) is None
    assert disagreement(observation(vision=None, imu=False), 0.6) is None
    assert disagreement(observation(vision=0.4, imu=False), 0.6) is None
    assert disagreement(observation(imu=False), 0.6) is True
    assert disagreement(observation(imu=None, vision=0.9, fused=0.5), 0.6) is True
    assert disagreement(observation(imu=True), 0.6) is False


def test_repeated_disagreement(backend, make_settings, monitor):
    two = [observation(imu=False) for _ in range(2)]
    monitor.record_observations(two + two)  # repeats of the same observations count once
    assert codes(monitor.device_problems(device())) == []
    assert hazard_flags(hazard(two), make_settings()) == []
    # Three separate hazards from one vehicle show up as a device problem.
    backend.add(device(), *[hazard([observation(imu=False)]) for _ in range(3)])

    async def go():
        service = Service(make_settings())
        await service.run_cycle()
        problems = (await service.get_system_health())["data"]["problems"]
        await service.close()
        return problems

    assert codes(asyncio.run(go())) == ["camera_sensor_disagreement"]
    assert hazard_flags(hazard(two + [observation(imu=False)]), make_settings()) != []


def test_problems_are_logged_once_and_cleared(backend, make_settings, caplog):
    caplog.set_level("INFO")

    async def go():
        service = Service(make_settings(device_heartbeats=True))
        backend.add(device(online=False))
        await service.run_cycle()
        await service.run_cycle()
        backend.add(device())
        await service.run_cycle()
        await service.close()

    asyncio.run(go())
    lines = [r.getMessage() for r in caplog.records if r.name == "safemob.reporter"]
    assert [line.split()[0] for line in lines] == ["PROBLEM", "CLEARED"]


def test_health_reports_backend_outage_and_no_devices(backend, make_settings):
    async def go():
        service = Service(make_settings())
        empty = await service.get_system_health()
        backend.down = True
        down = await service.get_system_health()
        await service.close()
        return empty, down

    empty, down = asyncio.run(go())
    assert empty["status"] == "unknown" and codes(empty["data"]["problems"]) == ["no_devices"]
    assert down["status"] == "problems" and codes(down["data"]["problems"]) == ["backend_unavailable"]
