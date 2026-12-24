"""The application server, and the car's messages against contracts/."""
import json
import sys
import time
from pathlib import Path

import jsonschema
import pytest
import yaml
from fastapi.testclient import TestClient
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "edge"), str(ROOT / "packages" / "hazard_geo")]
from app import server  # noqa: E402
from app.server import create_app  # noqa: E402
from hazard_geo import load_config  # noqa: E402
from safemob_edge.fusion import Fusion  # noqa: E402
from safemob_edge.simulator import Simulator  # noqa: E402

TOKENS = {"DEVICE_TOKEN": "device-token-123456789012", "APP_TOKEN": "app-token-123456789012",
          "MCP_TOKEN": "mcp-token-123456789012"}


@pytest.fixture
def client(monkeypatch):
    for k, v in dict(TOKENS, DATABASE_URL="postgresql://nobody@127.0.0.1:1/none", GEOCODE_HAZARDS="false").items():
        monkeypatch.setenv(k, v)

    def make(address="127.0.0.1", host="localhost:8000"):
        # Not entered as a context, so no database is needed.
        return TestClient(create_app(), base_url="http://" + host, client=(address, 5000))
    return make


def test_pages_and_public_settings(client, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "BUILT_WEB", tmp_path)      # nothing built here
    c = client()
    page = c.get("/")
    assert page.status_code == 200 and "SafeMob" in page.text and "default-src 'self'" in page.headers["content-security-policy"]
    for f in ("app.js", "style.css", "vendor/maplibre-gl.js", "vendor/maplibre-gl.css", "icon.svg"):
        assert c.get("/" + f).status_code == 200
    text = c.get("/app/config").text
    assert "severity_order" in text and not any(t in text for t in TOKENS.values())


def test_built_web_app(client, monkeypatch, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<title>SafeMob built</title>")
    (tmp_path / "assets" / "index-abc.js").write_text("export {}")
    monkeypatch.setattr(server, "BUILT_WEB", tmp_path)
    c = client()
    for path in ("/", "/dashboard", "/performance", "/reports", "/reports/some-id", "/devices", "/hazards/some-id"):
        page = c.get(path)
        assert page.status_code == 200 and "SafeMob built" in page.text, path
        assert "default-src 'self'" in page.headers["content-security-policy"]
        assert page.headers["cache-control"] == "no-cache"
    script = c.get("/assets/index-abc.js")
    assert script.headers["content-type"].startswith("text/javascript") and "immutable" in script.headers["cache-control"]
    missing = c.get("/assets/old.js")
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-cache"
    for path in ("/v1/unknown", "/v1/dashboard", "/app/unknown", "/unknown", "/reports/a/b"):
        assert c.get(path, headers={"Authorization": "Bearer " + TOKENS["APP_TOKEN"]}).status_code == 404, path


def test_data_needs_a_token(client):
    c = client()
    assert c.get("/v1/hazards").status_code == 401
    assert c.get("/v1/maps/config", headers={"Authorization": "Bearer " + TOKENS["APP_TOKEN"]}).status_code == 200


def test_only_a_browser_on_this_computer_signs_in_by_itself(client):
    good = {"X-SafeMob": "1"}
    assert client().post("/app/local-session", headers=good).json() == {"token": TOKENS["APP_TOKEN"]}
    assert client().post("/app/local-session").status_code == 403
    assert client(address="192.168.1.9").post("/app/local-session", headers=good).status_code == 403
    assert client(host="evil.example:8000").post("/app/local-session", headers=good).status_code == 403


@pytest.fixture(scope="module")
def validate():
    api = yaml.safe_load((ROOT / "contracts/openapi.yaml").read_text(encoding="utf-8"))
    hazard = Resource.from_contents(json.loads((ROOT / "contracts/hazard.schema.json").read_text(encoding="utf-8")),
                                    default_specification=DRAFT202012)
    registry = Registry().with_resources([
        ("http://c/openapi.yaml", Resource.from_contents(api, default_specification=DRAFT202012)),
        ("http://c/hazard.schema.json", hazard)])

    def check(name, value):
        jsonschema.Draft202012Validator({"$ref": "http://c/openapi.yaml#/components/schemas/" + name}, registry=registry,
                                        format_checker=jsonschema.FormatChecker()).validate(json.loads(json.dumps(value)))
    return check


def test_car_messages_follow_the_contract(validate):
    cfg = load_config(str(ROOT / "packages/hazard_geo/examples/calibration.mock.json"))
    messages, stored, passes = [], [], []

    def live(observation, alert):
        messages.append(dict({"type": "hazard", "sent_at": "2026-12-23T08:00:00.000Z", "data": observation},
                             **({"alert": alert} if alert else {})))
    fusion = Fusion(cfg, "mock-car-01", "mock", live, stored.append, passes.append, True)
    validate("StreamMessage", {"type": "telemetry", "sent_at": "2026-12-23T08:00:00.000Z", "data": fusion.telemetry(1.8e9)})
    for i, (t, reading, boxes) in enumerate(Simulator(cfg, 1.8e9).steps()):
        fusion.add_reading(reading)
        if boxes is not None:
            fusion.add_frame(t, boxes, (1280, 720))
        if i % 100 == 0:
            validate("StreamMessage", {"type": "telemetry", "sent_at": "2026-12-23T08:00:00.000Z",
                                       "data": fusion.telemetry(t)})
    for m in messages:
        validate("StreamMessage", m)
    validate("ObservationBatch", {"observations": stored, "passes": passes[:500]})


def test_health_follows_the_contract(validate, monkeypatch, tmp_path):
    for k, v in TOKENS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["x", "--simulate", "--cache", str(tmp_path / "c.sqlite")])
    from safemob_edge.__main__ import Car, arguments
    car = Car(arguments())
    dead = car.health()
    validate("DeviceStatusInput", dead)
    assert {s["status"] for s in dead["sensors"].values()} == {"dead"}
    t, reading, boxes = next(Simulator(car.cfg, time.time()).steps())
    car.on_reading(reading)
    car.on_frame(t, boxes, (1280, 720))
    alive = car.health()
    validate("DeviceStatusInput", alive)
    assert alive["sensors"]["imu"]["status"] == alive["sensors"]["camera"]["status"] == "ok"
    car.cache.close()
