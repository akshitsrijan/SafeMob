"""Summary reports of a period. All data is mock; "live" only means that it is not labelled as test data."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import MCP_TOKEN, prompt_of, serve
from mock_backend import device, hazard, iso, observation

from safemob_mcp import cli
from safemob_mcp.server import build_app
from safemob_mcp.service import Service, ToolInputError
from safemob_mcp.summary import build_period_facts, check_period_summary, period_llm_view, template_period_summary


def seen(minutes_ago, source="live", status="confirmed", **changes):
    """A hazard seen at that time and reported already, so only the summary reports are under test."""
    item = hazard([{**observation(**changes), "source": source, "detected_at": iso(minutes_ago)}], status)
    item["properties"].update(sources=[source], last_seen_at=iso(minutes_ago), has_report=True)
    item["report"] = {"report_id": "mock"}
    return item


def run(settings, action=lambda s: s.run_cycle()):
    async def go():
        service = Service(settings)
        try:
            return await action(service)
        finally:
            await service.close()

    return asyncio.run(go())


def test_finished_period_gets_one_report_with_performance_time(backend, make_settings):
    backend.add(seen(90), seen(90, level="critical"), seen(90, status="unconfirmed", imu=False), seen(90, source="mock"))
    settings = make_settings()

    async def cycles(service):
        await service.run_cycle()
        await service.run_cycle()
        await asyncio.gather(*(run_one(settings) for _ in range(3)))

    async def run_one(s):
        service = Service(s)
        await service.run_cycle()
        await service.close()

    run(settings, cycles)
    assert len(backend.summaries) == 1  # empty periods are skipped, repeats and restarts add nothing
    report = backend.summaries[0]
    facts = report["facts"]
    assert facts["confirmed_total"] == 2 and facts["unconfirmed_total"] == 1 and facts["is_mock"] is False
    assert [h["severity"]["level"] for h in facts["confirmed_hazards"]] == ["critical", "high"]
    assert facts["model_performance"]["observations"] == 3
    assert f"measured at {facts['model_performance']['generated_at']}" in report["summary"]
    assert report["summary_source"] == "template" and "mock" not in report["summary"] and "accura" not in report["summary"]
    assert datetime.fromisoformat(report["period_until"]) - datetime.fromisoformat(report["period_since"]) == timedelta(hours=1)


def test_no_report_without_hazards_or_observations(backend, make_settings):
    backend.add(device())  # a car is known, but it detected nothing

    async def go(service):
        await service.run_cycle()
        return await service.submit_summary_report()

    assert run(make_settings(), go)["reason"] == "no_observations"
    assert backend.summaries == [] and backend.reports == []
    assert not any(method == "POST" for method, _ in backend.requests)


def test_speed_is_not_described_as_continuous():
    facts = facts_of(at("2026-01-31T08:30:00Z"))
    facts["model_performance"]["runtime"]["samples"] = 2
    assert "6.2 frames per second in 2 samples, taken with uploads and not continuously" in template_period_summary(facts)
    assert period_llm_view(facts)["model_performance"]["speed_sampled_only_with_uploads"]["samples"] == 2


def test_parallel_first_runs_store_one_report(backend, make_settings):
    backend.add(seen(90))

    async def go():
        services = [Service(make_settings()) for _ in range(3)]
        await asyncio.gather(*(s.report_periods() for s in services))
        for s in services:
            await s.close()

    asyncio.run(go())
    assert len(backend.summaries) == 1


def test_catch_up_is_limited_and_finds_late_uploads(backend, make_settings, monkeypatch):
    backend.add(seen(90), seen(5 * 60), seen(40 * 60))

    async def go(service):
        assert await service.report_periods() == 2  # the one from 40 hours ago is too old
        backend.add(seen(8 * 60))  # a car that was offline uploads now
        assert await service.report_periods() == 0  # no new period has ended
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        monkeypatch.setattr("safemob_mcp.service._now", lambda: later)
        return await service.report_periods()

    assert run(make_settings(), go) == 1


def test_off_and_test_data_only_when_asked(backend, make_settings):
    backend.add(seen(90, source="mock"))
    run(make_settings())
    run(make_settings(summary_interval_s=0, summary_include_test=True))
    assert backend.summaries == []
    run(make_settings(summary_include_test=True))
    assert backend.summaries[0]["facts"]["is_mock"] is True
    assert backend.summaries[0]["summary"].startswith("[includes mock or replay data]")
    backend.summaries.clear()
    backend.hazards.clear()
    backend.add(seen(90))
    run(make_settings(summary_include_test=True))  # nothing mock was in it, so no label
    assert backend.summaries[0]["facts"]["is_mock"] is False


def test_llm_writes_the_period_summary_without_seeing_places_or_ids(backend, llm, make_settings):
    item = seen(90)
    backend.add(item)
    llm.text = "There was 1 confirmed hazard, a high severity pothole. The motion sensor confirmed 1 of 1 checks (100%)."
    settings = make_settings(llm_provider="openai_compatible", llm_base_url=llm.url, llm_model="mock-model")
    run(settings)
    report = backend.summaries[0]
    assert (report["summary_source"], report["llm_model"]) == ("llm", "mock-model")
    assert report["summary"].startswith(llm.text) and "measured at" in report["summary"]
    sent = json.dumps(llm.calls[0])
    assert prompt_of(llm.calls[0])["confirmed_total"] == 1
    assert "0.001" not in sent and "car-01" not in sent and item["id"] not in sent and '"lat"' not in sent


@pytest.mark.parametrize("status, text", [(500, ""), (200, "1 confirmed hazard, with 97% accuracy."), (200, "7 confirmed hazards.")])
def test_llm_failure_or_bad_summary_falls_back(backend, llm, make_settings, status, text):
    backend.add(seen(90))
    llm.status, llm.text = status, text
    run(make_settings(llm_provider="openai_compatible", llm_base_url=llm.url, llm_model="m"))
    assert backend.summaries[0]["summary_source"] == "template" and backend.summaries[0]["llm_model"] is None


def test_older_backend_keeps_hazard_reports_and_shows_in_health(backend, make_settings):
    backend.outdated = True
    backend.add(hazard(), device())

    async def go(service):
        stored = await service.run_cycle()
        return stored, await service.get_system_health()

    stored, health = run(make_settings(), go)
    assert stored == 1 and len(backend.reports) == 1 and health["status"] == "problems"
    assert [p["code"] for p in health["data"]["problems"]] == ["backend_outdated"]


def test_on_demand(backend, make_settings):
    async def go(service):
        assert (await service.submit_summary_report())["reason"] == "no_observations"
        backend.add(seen(30), seen(30, level="low", status="unconfirmed"))
        with pytest.raises(ToolInputError, match="number of confirmed"):
            await service.submit_summary_report("All good.")
        first = await service.submit_summary_report("There was 1 confirmed hazard.")
        assert first["stored"] and first["data"]["llm_model"] == "hermes"
        assert first["data"]["facts"]["model_performance"]["generated_at"]
        assert (await service.submit_summary_report("There was 1 confirmed hazard."))["reason"] == "already_stored"
        assert (await service.submit_summary_report())["reason"] == "already_stored"  # nothing new since then
        backend.add(seen(1))
        again = await service.submit_summary_report()
        assert again["stored"] and again["data"]["summary_source"] == "template"
        window = {"since": iso(60), "until": iso(20)}
        assert (await service.submit_summary_report(**window))["data"]["facts"]["confirmed_total"] == 1
        assert (await service.submit_summary_report(**window))["stored"] is False
        for bad in ({"since": "2026-01-01"}, {"since": iso(1), "until": iso(5)}):
            with pytest.raises(ToolInputError):
                await service.submit_summary_report(**bad)

    run(make_settings(), go)
    assert len(backend.summaries) == 3


def facts_of(*hazards, observations=4):
    performance = {
        "generated_at": "2026-01-31T09:00:05.000Z", "include_test": False, "observations": observations,
        "model_versions": ["yolo26m"], "device_id": None, "fused_confidence_avg": 0.875, "imu_checked": 4, "imu_confirmed": 3,
        "imu_confirmation_rate": 0.75, "runtime": {"fps_avg": 6.25, "latest_at": None},
        "validation": {"precision": 0.9, "recall": 0.38, "map50": 0.5, "map50_95": 0.3, "note": "mock"},
    }  # fmt: skip
    stats = {"hazards": {"by_status": {"confirmed": len(hazards), "unconfirmed": 5, "resolved": 0}}}
    return build_period_facts("2026-01-31T08:00:00Z", "2026-01-31T09:00:00Z", list(hazards), False, stats, performance, False, False)


def at(when, **changes):
    item = seen(1, **changes)
    item["properties"]["last_seen_at"] = when
    return item


def test_summary_checks():
    facts = facts_of(at("2026-01-31T08:30:00.000Z"), at("2026-01-31T10:00:00.000Z"))
    assert facts["confirmed_total"] == 1  # the second was seen after the period
    for text in (
        "1 confirmed hazard and 5 unconfirmed between 08:00 and 09:00. The motion sensor confirmed 75%, at 6.25 fps.",
        "From 2026-01-31T08:00:00Z, 1 confirmed hazard with yolo26m, 55 mm deep. Validation recall was 38%.",
    ):
        assert check_period_summary(facts, text).endswith("measured at 2026-01-31T09:00:05.000Z.")
    for text, reason in [
        ("1 confirmed hazard, 31 potholes.", "31"),  # a digit from a date is not a count
        ("1 confirmed hazard at 11:45.", "11:45"),
        ("1 confirmed hazard, accurate model.", "accuracy"),
        ("1 confirmed hazard, recall 38%.", "validation"),
        ("Several confirmed hazards.", "does not state"),
        ("1 confirmed hazard, see http://mock.invalid", "link"),
    ]:
        with pytest.raises(ValueError, match=reason):
            check_period_summary(facts, text)
    assert check_period_summary(facts_of(), "No hazards were confirmed.")
    assert check_period_summary(facts, template_period_summary(facts))


def test_long_lists_are_cut_and_say_so():
    facts = facts_of(*[at("2026-01-31T08:30:00Z") for _ in range(250)])
    assert (facts["confirmed_total"], len(facts["confirmed_hazards"]), facts["confirmed_truncated"]) == (250, 200, True)
    assert len(period_llm_view(facts)["most_severe_confirmed_hazards"]) == 20


def test_cli_for_the_new_tools(backend, make_settings, monkeypatch, capsys):
    backend.add(seen(30), device())
    backend.tracks["car-01"] = [{"device_id": "car-01", "recorded_at": iso(m), "lat": 0.001, "lon": 0.001} for m in (3, 2, 1)]
    with serve(build_app(make_settings(reporter_enabled=False))) as url:
        monkeypatch.setenv("SAFEMOB_MCP_URL", f"{url}/mcp")
        monkeypatch.setenv("MCP_TOKEN", MCP_TOKEN)

        def call(*arguments):
            code = cli.main(list(arguments))
            return code, json.loads(capsys.readouterr().out)

        assert call("list-devices")[1]["data"][0]["device_id"] == "car-01"
        track = call("get-device-track", "car-01", "--limit", "2")[1]
        assert len(track["data"]) == 2 and track["truncated"] is True
        backend.tracks.clear()
        empty = call("get-device-track", "car-01")
        assert empty[0] == 0 and empty[1]["data"] == [] and "only when" in empty[1]["note"]
        assert call("get-device-track", "car-02")[1]["error"].endswith("not found (HTTP 404)")
        assert call("get-stats", "--since", iso(60))[1]["data"]["observations_total"] == 1
        assert call("get-model-performance", "--device-id", "car-02")[1]["data"]["observations"] == 0
        assert call("submit-summary-report", "--summary", "1 confirmed hazard.")[1]["stored"] is True
        listed = call("list-summary-reports", "--limit", "1")[1]
        assert listed["data"][0]["facts"]["confirmed_total"] == 1 and "not accuracy" in listed["meaning"]
        backend.outdated = True
        code, output = call("get-stats")
        assert code == 1 and "1.2" in output["error"]
