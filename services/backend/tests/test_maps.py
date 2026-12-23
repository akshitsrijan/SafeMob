from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import auth
from test_contracts import validator

from safemob_maps import MapSettings


def reverse(client, lat, lon):
    return client.get("/v1/maps/reverse", params={"lat": lat, "lon": lon}, headers=auth("app"))


def test_results_are_cached_and_attributed(client, make_client, nominatim):
    first, second = reverse(client, 0.001, 0.001).json(), reverse(client, 0.00101, 0.00101).json()
    validator("ReverseResult").validate(first)
    assert (first["cached"], second["cached"]) == (False, True)
    assert first["place_name"] == second["place_name"] == "Mock Road, Mock Town"
    assert "OpenStreetMap" in first["attribution"] and "OpenStreetMap" in second["attribution"]
    assert reverse(make_client(), 0.001, 0.001).json()["cached"]  # survives a restart
    assert len(nominatim.requests) == 1
    assert nominatim.requests[0].headers["user-agent"] == "road-hazard-maps/0.1"


def test_empty_results_are_cached_too(client, nominatim):
    nominatim.body = {"error": "Unable to geocode"}
    assert reverse(client, 0.5, 0.5).json()["place_name"] is None
    assert reverse(client, 0.5, 0.5).json()["cached"]
    assert len(nominatim.requests) == 1


def test_at_most_one_request_per_second_across_two_servers(make_client, nominatim):
    servers = [make_client(), make_client()]
    with ThreadPoolExecutor(4) as threads:
        codes = [r.status_code for r in threads.map(lambda i: reverse(servers[i % 2], 0.01 * i, 0), range(4))]
    assert codes == [200] * 4 and len(nominatim.times) == 4
    assert min(b - a for a, b in zip(nominatim.times, nominatim.times[1:])) >= 1.0


def test_failures_are_not_cached_and_pause_requests(client, nominatim, db):
    nominatim.status = 429
    first = reverse(client, 0.2, 0.2)
    assert first.status_code == 503 and first.headers["retry-after"] == "60"
    assert reverse(client, 0.2, 0.2).status_code == 503
    assert len(nominatim.requests) == 1  # the second call stayed inside the pause
    nominatim.status = 200
    db.execute("UPDATE geocode_throttle SET next_request_at = '-infinity'")
    assert reverse(client, 0.2, 0.2).status_code == 200


def test_bad_coordinates(client, nominatim):
    for lat, lon in ((91, 0), (0, 181), ("nan", 0)):
        assert reverse(client, lat, lon).status_code == 422
    assert nominatim.requests == []


def test_config(make_client):
    client = make_client(maps=MapSettings(style_url="https://example.org/style.json", attribution="Example Tiles"))
    body = client.get("/v1/maps/config", headers=auth("app")).json()
    validator("MapConfig").validate(body)
    assert body == {"style_url": "https://example.org/style.json",
                    "attribution": "Example Tiles © OpenStreetMap contributors"}


def test_osm_tile_server_is_refused():
    with pytest.raises(ValueError):
        MapSettings.from_env({"MAP_STYLE_URL": "https://a.tile.openstreetmap.org/style.json"})
