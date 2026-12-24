"""The contract files are valid, and every example matches its schema."""
import copy
import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate

ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"
SPEC = yaml.safe_load((CONTRACTS / "openapi.yaml").read_text(encoding="utf-8"))
HAZARD = json.loads((CONTRACTS / "hazard.schema.json").read_text(encoding="utf-8"))


def validator(name):
    # Inline the external file so references resolve without a base URL.
    spec = copy.deepcopy(SPEC)
    spec["components"]["schemas"]["HazardObservation"] = {
        k: v for k, v in HAZARD.items() if k not in ("$id", "$schema")}
    schema = {"$ref": f"#/components/schemas/{name}", "components": spec["components"]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


def example(name):
    return json.loads((CONTRACTS / "examples" / name).read_text(encoding="utf-8"))


def test_schemas_are_valid():
    Draft202012Validator.check_schema(HAZARD)
    validate(SPEC, base_uri=(CONTRACTS / "openapi.yaml").as_uri())


@pytest.mark.parametrize("name,schema", [
    ("observation.mock.json", "HazardObservation"),
    ("batch.mock.json", "ObservationBatch"),
    ("batch-result.mock.json", "BatchResult"),
    ("hazards.mock.geojson", "HazardCollection"),
    ("hazard-detail.mock.json", "HazardDetail"),
    ("report.mock.json", "ReportInput"),
    ("device-status.mock.json", "DeviceStatus"),
    ("maps-config.mock.json", "MapConfig"),
    ("maps-reverse.mock.json", "ReverseResult"),
    ("devices.mock.json", "DeviceList"),
    ("device-track.mock.json", "DeviceTrack"),
    ("stats.mock.json", "Stats"),
    ("model-performance.mock.json", "ModelPerformance"),
    ("summary-report.mock.json", "SummaryReportInput"),
])
def test_examples_match(name, schema):
    validator(schema).validate(example(name))


def test_stream_examples_match():
    messages = example("stream.mock.json")
    assert {m["type"] for m in messages} == {"hazard", "health", "telemetry"}
    for message in messages:
        validator("StreamMessage").validate(message)


@pytest.mark.parametrize("change,valid", [
    ({"hazard_class": "any name the model has"}, True),
    ({"location": None}, True),
    ({"source": "external", "severity": None, "model_version": None}, True),
    ({"severity": None}, False),
    ({"confidence": {"vision": 0.5, "fused": None}}, False),
    ({"observation_id": "not-a-uuid"}, False),
    ({"detected_at": "yesterday"}, False),
    ({"unknown_field": 1}, False),
])
def test_observation_rules(change, valid):
    observation = {**example("observation.mock.json"), **change}
    assert validator("HazardObservation").is_valid(observation) is valid
