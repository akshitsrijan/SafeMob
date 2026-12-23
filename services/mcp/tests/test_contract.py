"""Checks payloads against the published contract, read from the contracts-v1 tag."""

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
