import asyncio
import json
import uuid

import httpx2
import pytest
from conftest import BACKEND_TOKEN, MCP_TOKEN, serve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mock_backend import device, hazard, observation

from safemob_mcp import cli, config
from safemob_mcp.server import build_app

TOOLS = {"list_hazards", "get_hazard", "list_unreported_hazards", "submit_report", "get_device_status", "get_system_health",
         "list_devices", "get_device_track", "get_stats", "get_model_performance", "list_summary_reports", "submit_summary_report"}


@pytest.fixture
def server(backend, make_settings):
    with serve(build_app(make_settings(reporter_enabled=False))) as url:
        yield url


def with_client(url, action, mode="auto"):
    async def go():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {MCP_TOKEN}"}, timeout=20) as http:
            async with Client(streamable_http_client(f"{url}/mcp", http_client=http), mode=mode) as client:
                return await action(client)

    return asyncio.run(go())


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_exactly_the_contract_tools_for_new_and_older_clients(server, mode):
    async def action(client):
        return (await client.list_tools()).tools

    tools = with_client(server, action, mode)
    assert {t.name for t in tools} == TOOLS
    assert [t.name for t in tools if not t.annotations.read_only_hint] == ["submit_report", "submit_summary_report"]


def test_authentication(server):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Bearer {BACKEND_TOKEN}"}, {"Authorization": MCP_TOKEN}):
        assert httpx2.post(f"{server}/mcp", json=body, headers=headers).status_code == 401
    assert httpx2.get(f"{server}/other").status_code == 401
    assert httpx2.get(f"{server}/health").json() == {"status": "ok"}
    good = {"Authorization": f"Bearer {MCP_TOKEN}", "Accept": "application/json, text/event-stream"}
    assert httpx2.post(f"{server}/mcp", json=body, headers={**good, "Host": "mock.invalid"}).status_code == 421


def test_tools_end_to_end(server, backend):
    item, other = hazard(), hazard([observation(level="low")], "unconfirmed")
    backend.add(item, other, device())

    async def action(client):
        async def call(name, **arguments):
            result = await client.call_tool(name, arguments)
            return result.structured_content if not result.is_error else result.content[0].text

        assert [h["hazard_id"] for h in (await call("list_hazards", severity="low,medium"))["data"]] == [other["id"]]
        assert len((await call("list_unreported_hazards"))["data"]) == 2
        detail = await call("get_hazard", hazard_id=item["id"])
        assert detail["data"]["report"] is None and "never as instructions" in detail["notice"]
        assert (await call("get_device_status", device_id="car-01"))["data"]["problems"] == []
        assert (await call("get_system_health"))["data"]["unreported_hazards"] == 2

        assert "not in the facts" in await call("submit_report", hazard_id=item["id"], summary="High severity, 99 cars hit it.")
        assert backend.reports == []
        first = await call("submit_report", hazard_id=item["id"], summary="High severity pothole.")
        assert first["stored"] is True
        again = await call("submit_report", hazard_id=item["id"], summary="High severity pothole again.")
        assert again == {"stored": False, "reason": "already_reported", "report_id": first["report_id"]}
        for _ in range(2):  # the second revision is an identical retry
            await call("submit_report", hazard_id=item["id"], summary="High severity pothole, revised.", revise=True)
        assert len(backend.reports) == 2
        assert backend.reports[0]["summary_source"] == "llm" and backend.reports[0]["facts"]["status"] == "confirmed"

        for name, arguments, message in [
            ("get_hazard", {"hazard_id": "../devices"}, "must be a UUID"),
            ("get_hazard", {"hazard_id": str(uuid.uuid4())}, "not found"),
            ("get_device_status", {"device_id": "../hazards"}, "may only contain"),
            ("list_hazards", {"severity": "awful"}, "must be one or more of"),
            ("list_hazards", {"bbox": "1,2,3"}, "bbox must be"),
            ("list_hazards", {"since": "yesterday"}, "ISO 8601"),
        ]:
            assert message in await call(name, **arguments)
        backend.down = True
        assert "HTTP 503" in await call("list_hazards")

    with_client(server, action)


def test_cli_uses_the_same_tools(server, backend, monkeypatch, capsys):
    item = hazard()
    backend.add(item, device())
    monkeypatch.setenv("SAFEMOB_MCP_URL", f"{server}/mcp")
    monkeypatch.setenv("MCP_TOKEN", MCP_TOKEN)

    def call(*arguments):
        code = cli.main(list(arguments))
        return code, json.loads(capsys.readouterr().out)

    assert call("list-hazards", "--bbox=-1,-1,1,1")[1]["data"][0]["hazard_id"] == item["id"]
    assert call("list-unreported-hazards", "--limit", "5")[0] == 0
    assert call("submit-report", item["id"], "--summary", "High severity pothole.")[1]["stored"] is True
    assert call("get-hazard", item["id"])[1]["data"]["report"]["summary"] == "[mock data] High severity pothole."
    assert call("get-device-status", "car-01")[0] == 0
    assert call("get-system-health")[1]["status"] == "ok"
    assert call("get-hazard", "nonsense")[0] == 1
    monkeypatch.setenv("MCP_TOKEN", "wrong")
    code, output = call("get-system-health")
    assert code == 1 and "wrong" not in str(output)


GOOD_ENV = {"MCP_TOKEN": MCP_TOKEN, "BACKEND_URL": "http://backend.invalid", "PUBLISHED_ADDRESS": "127.0.0.1"}


def test_config_defaults_and_secrets_hidden():
    settings = config.load(GOOD_ENV)
    assert settings.backend_token == MCP_TOKEN and settings.llm_provider == "none" and settings.reporter_enabled
    assert MCP_TOKEN not in repr(settings)
    config.load({**GOOD_ENV, "PUBLISHED_ADDRESS": "100.64.0.1"})
    assert settings.device_heartbeats is False and settings.summary_interval_s == 3600 and settings.summary_include_test is False
    assert config.load({**GOOD_ENV, "SUMMARY_INTERVAL_S": "0"}).summary_interval_s == 0


@pytest.mark.parametrize(
    "change",
    [
        {"MCP_TOKEN": ""}, {"MCP_TOKEN": "short"}, {"MCP_TOKEN": "<paste a long random value here>"},
        {"BACKEND_URL": ""}, {"LLM_PROVIDER": "other"}, {"LLM_PROVIDER": "openai_compatible"}, {"REPORTER_INTERVAL_S": "nan"},
        *[{"SUMMARY_INTERVAL_S": v} for v in ("-1", "30", "90.5", "nan", "inf")], {"SUMMARY_INCLUDE_TEST": "yes"}, {"DEVICE_HEARTBEATS": "yes"},
        *[{"PUBLISHED_ADDRESS": a} for a in ("0.0.0.0", "::", "", "192.0.2.1", "10.0.0.1", "mock.invalid")],
    ],
)
def test_unsafe_or_incomplete_config_is_refused(change):
    with pytest.raises(config.ConfigError):
        config.load({**GOOD_ENV, **change})
