"""Checks payloads against the published contract: 1.0 from the contracts-v1 tag, 1.2 from the working tree."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from mock_backend import device, hazard, observation
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from safemob_mcp.report import build_facts, template_summary
from safemob_mcp.service import Service

ROOT = Path(__file__).resolve().parents[3]


def read(name: str) -> str:
    result = subprocess.run(["git", "show", f"contracts-v1:contracts/{name}"], cwd=ROOT, capture_output=True, encoding="utf-8")
    if result.returncode:
        pytest.skip("the contracts-v1 tag is not available")
    return result.stdout


@pytest.fixture(scope="module")
def validate():
    api = Resource.from_contents(yaml.safe_load(read("openapi.yaml")), default_specification=DRAFT202012)
    observation_schema = Resource.from_contents(json.loads(read("hazard.schema.json")))
    registry = Registry().with_resources([("openapi.yaml", api), ("hazard.schema.json", observation_schema)])

    def check(name, value):
        schema = {"$ref": f"openapi.yaml#/components/schemas/{name}"}
        Draft202012Validator(schema, registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(value)

    return check


def test_mock_backend_matches_the_contract(validate):
    item = hazard([observation(), observation(imu=None)])
    validate("HazardDetail", item)
    validate("DeviceStatus", device())
    feature = {k: v for k, v in item.items() if k not in ("observations", "report")}
    validate("HazardCollection", {"type": "FeatureCollection", "features": [feature], "truncated": False, "device_status": [device()]})


@pytest.mark.parametrize("observations", [None, [observation(imu=False) for _ in range(4)], [observation(reason="x" * 500, hazard_class="y" * 100)]])
def test_submitted_reports_match_the_contract(validate, backend, make_settings, observations):
    backend.add(hazard(observations))

    async def go():
        service = Service(make_settings())
        await service.run_cycle()
        await service.close()

    asyncio.run(go())
    stored = backend.reports[0]
    validate("Report", stored)
    validate("ReportInput", {k: v for k, v in stored.items() if k not in ("hazard_id", "created_at")})


def test_contract_example_can_be_reported(validate):
    example = json.loads(read("examples/hazard-detail.mock.json"))
    validate("HazardDetail", example)
    assert template_summary(build_facts(example)).startswith("[mock data]")


def test_summary_report_and_mock_answers_match_contract_1_2(backend, make_settings):
    text = (ROOT / "contracts" / "openapi.yaml").read_text(encoding="utf-8")
    api = yaml.safe_load(text)
    if "SummaryReportInput" not in api["components"]["schemas"]:
        pytest.skip("contracts/openapi.yaml is older than 1.2")
    schema_file = json.loads((ROOT / "contracts" / "hazard.schema.json").read_text(encoding="utf-8"))
    registry = Registry().with_resources([
        ("openapi.yaml", Resource.from_contents(api, default_specification=DRAFT202012)),
        ("hazard.schema.json", Resource.from_contents(schema_file)),
    ])

    def check(name, value):
        schema = {"$ref": f"openapi.yaml#/components/schemas/{name}"}
        Draft202012Validator(schema, registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(value)

    backend.add(hazard(), hazard([observation(imu=None)], "unconfirmed"), device())

    async def go():
        service = Service(make_settings())
        await service.submit_summary_report(include_test=True)
        await service.submit_summary_report("There was 1 confirmed hazard.", include_test=True)
        check("Stats", await service.backend.stats(include_test=True))
        check("ModelPerformance", await service.backend.model_performance())
        await service.close()

    asyncio.run(go())
    assert len(backend.summaries) == 2
    for stored in backend.summaries:
        check("SummaryReport", stored)
        check("SummaryReportInput", {k: v for k, v in stored.items() if k != "created_at"})
