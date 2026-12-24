import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from safemob_maps import MapSettings

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]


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
    contracts_dir: Path = ROOT / "contracts"
    thresholds_file: Path = ROOT / "models" / "thresholds.json"
    store_without_hazards: bool = False  # false: a batch without a hazard writes nothing, and no track or passes
    track_retention_days: int = 30     # 0 keeps everything
    runtime_retention_days: int = 90
    online_after_s: int = 120
    geocode_hazards: bool = True
    merge: MergeRules = MergeRules()
    maps: MapSettings = MapSettings()

    def __post_init__(self):
        tokens = [self.device_token, self.app_token, self.mcp_token]
        if any(len(token) < 16 for token in tokens) or len(set(tokens)) != 3:
            raise ValueError("DEVICE_TOKEN, APP_TOKEN and MCP_TOKEN must be three different secrets of 16+ characters")
        if not all(0 <= days <= 36500 for days in (self.track_retention_days, self.runtime_retention_days)):
            raise ValueError("TRACK_RETENTION_DAYS and RUNTIME_RETENTION_DAYS must be 0 to 36500")

    @classmethod
    def from_env(cls, env=os.environ):
        missing = [n for n in ("DATABASE_URL", "DEVICE_TOKEN", "APP_TOKEN", "MCP_TOKEN") if not env.get(n)]
        if missing:
            raise ValueError("Missing environment variables: " + ", ".join(missing))
        optional = {}
        if env.get("CONTRACTS_DIR"):
            optional["contracts_dir"] = Path(env["CONTRACTS_DIR"])
        if env.get("THRESHOLDS_FILE"):
            optional["thresholds_file"] = Path(env["THRESHOLDS_FILE"])
        for name, setting in (("DEVICE_ONLINE_SECONDS", "online_after_s"),
                              ("TRACK_RETENTION_DAYS", "track_retention_days"),
                              ("RUNTIME_RETENTION_DAYS", "runtime_retention_days")):
            if env.get(name):
                optional[setting] = int(env[name])
        if env.get("STORE_WITHOUT_HAZARDS"):
            optional["store_without_hazards"] = env["STORE_WITHOUT_HAZARDS"].strip().lower() in ("1", "true", "yes")
        return cls(
            database_url=env["DATABASE_URL"], device_token=env["DEVICE_TOKEN"],
            app_token=env["APP_TOKEN"], mcp_token=env["MCP_TOKEN"],
            geocode_hazards=env.get("GEOCODE_HAZARDS", "true").lower() not in ("0", "false", "no"),
            maps=MapSettings.from_env(env), **optional)


def load_validation(path: Path) -> dict | None:
    """The model's results on its validation set, or None when the file is missing or unusable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        best = data["f1_optimal"]
        figures = {"precision": best["precision"], "recall": best["recall"], "map50": best["mAP50"],
                   "map50_95": best["mAP50_95"]}
        if not all(type(v) in (int, float) and 0 <= v <= 1 for v in figures.values()):
            raise ValueError("a figure is not between 0 and 1")
        # The file's own note is about the confidence limits, which are not the point these figures belong to.
        note = "Validation set, at the confidence with the best F1. Not measured on the road."
        if data.get("note"):
            note += f" Note in the file about the confidence limits: {data['note']}"
        return {**figures, "note": note}
    except FileNotFoundError:
        log.warning("No model thresholds file, so validation results are not shown. Set THRESHOLDS_FILE")
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("The model thresholds file cannot be used, so validation results are not shown (%s)",
                    type(error).__name__)
    return None
