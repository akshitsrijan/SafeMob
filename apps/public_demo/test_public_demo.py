"""Checks the generated public files against contracts/ and the severity ranking.

    uv run --no-project --with pytest --with jsonschema --with pyyaml --with rfc3339-validator \
        python -m pytest apps/public_demo
"""
import csv
import json
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate  # noqa: E402

API = HERE / "site" / "api" / "v1"
CONTRACTS = HERE.parents[1] / "contracts"


def load(name):
    return json.loads((API / name).read_text(encoding="utf-8"))


def validate(schema_name, value):
    api = yaml.safe_load((CONTRACTS / "openapi.yaml").read_text(encoding="utf-8"))
    hazard = json.loads((CONTRACTS / "hazard.schema.json").read_text(encoding="utf-8"))
    hazard_resource = Resource.from_contents(hazard, default_specification=DRAFT202012)
    registry = Registry().with_resources([
        ("http://contract/openapi.yaml", Resource.from_contents(api, default_specification=DRAFT202012)),
        ("http://contract/hazard.schema.json", hazard_resource)])
    if "$id" in hazard:
        registry = registry.with_resource(hazard["$id"], hazard_resource)
    schema = {"$ref": "http://contract/openapi.yaml#/components/schemas/" + schema_name}
    jsonschema.Draft202012Validator(schema, registry=registry,
                                    format_checker=jsonschema.FormatChecker()).validate(value)


def test_collection_and_details_follow_the_contract():
    collection = load("hazards.geojson")
    validate("HazardCollection", collection)
    files = {p.stem for p in (API / "hazards").glob("*.json")}
    assert files == {f["id"] for f in collection["features"]}
    for f in collection["features"]:
        detail = load("hazards/%s.json" % f["id"])
        validate("HazardDetail", detail)
        assert detail["properties"] == f["properties"]


def test_validation_notices_a_wrong_value():
    collection = load("hazards.geojson")
    collection["features"][0]["properties"]["severity"]["level"] = "extreme"
    with pytest.raises(jsonschema.ValidationError):
        validate("HazardCollection", collection)


def test_everything_is_labelled_as_a_demonstration():
    collection = load("hazards.geojson")
    assert collection["notice"].startswith("DEMONSTRATION ONLY")
    assert all(f["properties"]["sources"] == ["mock"] for f in collection["features"])
    with open(API / "hazards.csv", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == len(collection["features"]) and all(r["source"] == "mock" for r in rows)


def test_ranking_puts_severe_open_hazards_first():
    props = [f["properties"] for f in load("hazards.geojson")["features"]]
    assert [p["severity_rank"] for p in props] == list(range(1, len(props) + 1))
    order = ["critical", "high", "medium", "low"]
    open_levels = [order.index(p["severity"]["level"]) for p in props if p["status"] != "resolved"]
    assert open_levels == sorted(open_levels)
    assert "resolved" not in [p["status"] for p in props[:len(open_levels)]]


def test_drive_escalates_the_alert_but_not_the_map():
    alerts = load("drive.json")["alerts"]
    assert any(a["alert"]["level"] == "critical" and a["map_level"] == "low" for a in alerts)
    by_id = {f["id"]: f["properties"]["severity"]["level"] for f in load("hazards.geojson")["features"]}
    assert all(by_id[a["hazard_id"]] == a["map_level"] for a in alerts if a["kind"] == "static")


def test_generator_output_is_what_is_committed(tmp_path, monkeypatch):
    monkeypatch.setattr(generate, "OUT", tmp_path)
    generate.main()
    new = {p.relative_to(tmp_path): p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.*") if p.is_file()}
    old = {p.relative_to(API): p.read_text(encoding="utf-8") for p in API.rglob("*.*") if p.is_file()}
    assert new == old
