"""Validates requests against the files in contracts/, so code and contract cannot drift apart."""
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker


class Contract:
    def __init__(self, folder: Path):
        spec = yaml.safe_load((folder / "openapi.yaml").read_text(encoding="utf-8"))
        hazard = json.loads((folder / "hazard.schema.json").read_text(encoding="utf-8"))
        self._components = spec["components"]
        self._components["schemas"]["HazardObservation"] = {
            key: value for key, value in hazard.items() if key not in ("$id", "$schema")}
        # Observations and track points are checked one by one, so that one bad item cannot block a batch.
        batch = self._components["schemas"]["ObservationBatch"]
        self._components["schemas"]["BatchEnvelope"] = {
            **batch, "properties": {**batch["properties"], **{
                name: {**batch["properties"][name], "items": {}} for name in ("observations", "track")}}}
        self._validators = {}

    def problem(self, schema: str, value) -> str | None:
        """Describe the first problem, or return None when the value is valid."""
        validator = self._validators.get(schema)
        if validator is None:
            validator = self._validators[schema] = Draft202012Validator(
                {"$ref": f"#/components/schemas/{schema}", "components": self._components},
                format_checker=FormatChecker())
        error = next(validator.iter_errors(value), None)
        if error:
            return f"{'/'.join(map(str, error.absolute_path)) or 'body'}: {error.message}"[:500]
        if schema == "BatchEnvelope":
            value = {**value, "observations": [], "track": []}
        return _unstorable(value)


def _unstorable(value) -> str | None:
    """JSON allows some values that PostgreSQL cannot hold."""
    if isinstance(value, float) and not math.isfinite(value):
        return "a number is too large"
    if isinstance(value, str):
        if "\x00" in value or any("\ud800" <= c <= "\udfff" for c in value):
            return "a text value contains an invalid character"
    elif isinstance(value, dict):
        return next((p for item in value.items() for part in item if (p := _unstorable(part))), None)
    elif isinstance(value, list):
        return next((p for item in value if (p := _unstorable(item))), None)
    return None


def load_json(raw: bytes):
    def reject(name):
        raise ValueError(f"{name} is not valid JSON; send null for a missing reading")
    return json.loads(raw, parse_constant=reject)


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.upper()).astimezone(timezone.utc)


def format_time(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
