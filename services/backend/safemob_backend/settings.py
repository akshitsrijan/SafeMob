import os
from dataclasses import dataclass, field
from pathlib import Path

from safemob_maps import MapSettings


@dataclass(frozen=True)
class MergeRules:
    """Starting values for section 6 of the session plan, to be calibrated on real drives."""
    base_radius_m: float = 10.0
    max_radius_m: float = 30.0
    good_accuracy_m: float = 5.0       # the radius widens by whatever accuracy_m exceeds this
    max_heading_diff_deg: float = 45.0
    clear_passes_to_resolve: int = 3
    clear_pass_radius_m: float = 10.0
    clear_pass_max_accuracy_m: float = 10.0
    clear_pass_after_seen_s: int = 120  # a pass this soon after a detection is the same pass
    clear_pass_separation_s: int = 600  # one car counts once in this time


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    device_token: str = field(repr=False)
    app_token: str = field(repr=False)
    mcp_token: str = field(repr=False)
    contracts_dir: Path = Path(__file__).resolve().parents[3] / "contracts"
    online_after_s: int = 120
    geocode_hazards: bool = True
    merge: MergeRules = MergeRules()
    maps: MapSettings = MapSettings()

    def __post_init__(self):
        tokens = [self.device_token, self.app_token, self.mcp_token]
        if any(len(token) < 16 for token in tokens) or len(set(tokens)) != 3:
            raise ValueError("DEVICE_TOKEN, APP_TOKEN and MCP_TOKEN must be three different secrets of 16+ characters")

    @classmethod
    def from_env(cls, env=os.environ):
        missing = [n for n in ("DATABASE_URL", "DEVICE_TOKEN", "APP_TOKEN", "MCP_TOKEN") if not env.get(n)]
        if missing:
            raise ValueError("Missing environment variables: " + ", ".join(missing))
        optional = {}
        if env.get("CONTRACTS_DIR"):
            optional["contracts_dir"] = Path(env["CONTRACTS_DIR"])
        if env.get("DEVICE_ONLINE_SECONDS"):
            optional["online_after_s"] = int(env["DEVICE_ONLINE_SECONDS"])
        return cls(
            database_url=env["DATABASE_URL"], device_token=env["DEVICE_TOKEN"],
            app_token=env["APP_TOKEN"], mcp_token=env["MCP_TOKEN"],
            geocode_hazards=env.get("GEOCODE_HAZARDS", "true").lower() not in ("0", "false", "no"),
            maps=MapSettings.from_env(env), **optional)
