import os
from dataclasses import dataclass
from urllib.parse import urlsplit

OSM_ATTRIBUTION = "© OpenStreetMap contributors"


@dataclass(frozen=True)
class MapSettings:
    style_url: str = "https://tiles.openfreemap.org/styles/liberty"
    attribution: str = "OpenFreeMap © OpenMapTiles, data " + OSM_ATTRIBUTION
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    user_agent: str = "road-hazard-maps/0.1"
    language: str = "en"
    min_interval_s: float = 1.1  # the limit is one request per second; the rest is margin
    max_wait_s: float = 5.0
    failure_pause_s: float = 60.0

    def __post_init__(self):
        host = (urlsplit(self.style_url).hostname or "").lower()
        if host == "tile.openstreetmap.org" or host.endswith(".tile.openstreetmap.org"):
            raise ValueError("MAP_STYLE_URL must not use tile.openstreetmap.org: its policy restricts app use")
        if self.min_interval_s < 1:
            raise ValueError("min_interval_s must be at least 1 second")
        if "openstreetmap" not in self.attribution.lower():
            text = f"{self.attribution.strip()} {OSM_ATTRIBUTION}".strip()
            object.__setattr__(self, "attribution", text)

    @classmethod
    def from_env(cls, env=os.environ):
        names = {
            "style_url": "MAP_STYLE_URL",
            "attribution": "MAP_ATTRIBUTION",
            "nominatim_url": "NOMINATIM_URL",
            "user_agent": "NOMINATIM_USER_AGENT",
            "language": "NOMINATIM_LANGUAGE",
        }
        return cls(**{field: env[name] for field, name in names.items() if env.get(name)})
