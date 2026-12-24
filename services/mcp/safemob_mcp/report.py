"""Report facts, suggested action and fallback summary, all built by code from the hazard record."""

import json
import re
import unicodedata
import uuid
from typing import Any

MAX_TEXT = 500
MAX_SUMMARY = 1200
_NAMESPACE = uuid.UUID("6f1f0a52-5c0e-5b0b-9d55-0a4c6d1f7e21")
_LINK_OR_MARKUP = re.compile(r"https?:|www\.|[<>`]|\]\(", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def clean(value: Any, limit: int = MAX_TEXT) -> Any:
    """Make text from outside safe to pass on: one line, no control or invisible characters, bounded."""
    if isinstance(value, str):
        text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in value)
        text = " ".join(text.split())
        return text if len(text) <= limit else text[: limit - 3] + "..."
    if isinstance(value, dict):
        return {clean(str(k), 100): clean(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, limit) for v in value]
    return value


def auto_report_id(hazard_id: str) -> str:
    """The same for every run and every process, so the backend stores a hazard's first report once."""
    return str(uuid.uuid5(_NAMESPACE, f"{hazard_id}:first-report"))


def revision_report_id(hazard_id: str, summary: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{hazard_id}:revision:{summary}"))


def build_facts(hazard: dict[str, Any]) -> dict[str, Any]:
    """Missing readings stay null."""
    p = hazard["properties"]
    lon, lat = hazard["geometry"]["coordinates"][:2]
    observations = hazard.get("observations") or []
    newest = observations[0] if observations else {}
    evidence = newest.get("evidence") or {}
    # The merged record only says true or false. Null keeps "never checked" apart from "checked, not found".
    checks = [(o.get("evidence") or {}).get("imu_confirmed") for o in observations]
    imu_confirmed = True if p.get("imu_confirmed") else False if False in checks else None
    return clean(
        {
            "hazard_class": p["hazard_class"],
            "severity": p["severity"],
            "confidence": p["confidence"],
            "location": {
                "lat": lat,
                "lon": lon,
                "accuracy_m": p.get("accuracy_m"),
                "place_name": p.get("place_name"),
                "heading_deg": p.get("heading_deg"),
            },
            "evidence": {
                "imu_confirmed": imu_confirmed,
                "observation_count": p.get("observation_count"),
                "device_count": p.get("device_count"),
                "sources": p.get("sources") or [],
                "newest_observation": {
                    "observation_id": newest.get("observation_id"),
                    "detected_at": newest.get("detected_at"),
                    "position_vehicle_m": newest.get("position_vehicle_m"),
                    "lidar_far_m": evidence.get("lidar_far_m"),
                    "lidar_near_m": evidence.get("lidar_near_m"),
                    "imu_z_peak_g": evidence.get("imu_z_peak_g"),
                    "imu_confirmed": evidence.get("imu_confirmed"),
                    "model_version": newest.get("model_version"),
                },
            },
            "status": p["status"],
            "first_seen_at": p.get("first_seen_at"),
            "last_seen_at": p.get("last_seen_at"),
            "record_updated_at": p.get("updated_at"),
        }
    )


def suggested_action(facts: dict[str, Any]) -> str:
    name = facts["hazard_class"].lower()
    level = facts["severity"]["level"]
    if facts["status"] == "resolved":
        return "No road action needed: it is marked as resolved. Keep the record."
    if any(word in name for word in ("pothole", "crack", "drain", "manhole")):
        action = "Inspect the road surface and arrange a repair."
    elif any(word in name for word in ("breaker", "bump", "hump")):
        action = "Check that the speed breaker is marked and signed."
    elif any(word in name for word in ("debris", "rock", "stone", "tree", "branch")):
        action = "Arrange removal of the obstruction."
    else:
        action = "Inspect the location."
    urgency = {
        "critical": "Urgent: warn drivers and send someone now. ",
        "high": "High priority. ",
        "medium": "",
        "low": "Routine. ",
    }.get(level, "")
    check = "" if facts["status"] == "confirmed" else " It is unconfirmed, so verify it first."
    return f"{urgency}{action}{check}"


def _is_mock(facts: dict[str, Any]) -> bool:
    return "mock" in facts["evidence"]["sources"]


def label(facts: dict[str, Any], summary: str) -> str:
    """Code, not the LLM, decides whether a summary is marked as mock."""
    return f"[mock data] {summary}" if _is_mock(facts) and not summary.startswith("[mock data]") else summary


def _plural(count: Any, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def template_summary(facts: dict[str, Any]) -> str:
    severity, evidence = facts["severity"], facts["evidence"]
    fused = facts["confidence"].get("fused")
    confidence = "unknown" if fused is None else f"{fused:.0%}"
    where = f" near {facts['location']['place_name']}" if facts["location"].get("place_name") else ""
    motion = {
        True: "the motion sensor confirmed it",
        False: "the motion sensor did not confirm it",
        None: "the motion sensor could not check it",
    }[evidence["imu_confirmed"]]
    return label(
        facts,
        f"{severity['level'].capitalize()} severity {facts['hazard_class']}{where}, {facts['status']}. "
        f"Severity reason: {severity['reason']}. Fused confidence {confidence}. "
        f"Based on {_plural(evidence['observation_count'], 'observation')} from "
        f"{_plural(evidence['device_count'], 'vehicle')}; {motion}.",
    )


def llm_view(facts: dict[str, Any]) -> dict[str, Any]:
    """What an outside LLM provider may see: no coordinates and no record or device ids."""
    evidence = facts["evidence"]
    return {
        "hazard_class": facts["hazard_class"],
        "severity": facts["severity"],
        "confidence": facts["confidence"],
        "status": facts["status"],
        "place_name": facts["location"]["place_name"],
        "imu_confirmed": evidence["imu_confirmed"],
        "observation_count": evidence["observation_count"],
        "device_count": evidence["device_count"],
        "first_seen_at": facts["first_seen_at"],
        "last_seen_at": facts["last_seen_at"],
    }


def numbers_not_in(source: Any, summary: str) -> list[str]:
    values = [float(n) for n in _NUMBER.findall(json.dumps(source))]
    plain = {round(v, digits) for v in values for digits in range(4)}
    percent = plain | {round(v * 100, digits) for v in values for digits in range(3)}
    return [
        number
        for number, sign in re.findall(r"(\d+(?:\.\d+)?)(\s*(?:%|percent))?", summary)
        if float(number) not in (percent if sign else plain)
    ]


def _unknown_numbers(facts: dict[str, Any], summary: str) -> list[str]:
    # Digits inside ids and version names are not measurements.
    newest = {k: v for k, v in facts["evidence"]["newest_observation"].items() if k not in ("observation_id", "model_version")}
    return numbers_not_in({**facts, "evidence": {**facts["evidence"], "newest_observation": newest}}, summary)


def check_text(text: Any) -> str:
    """Checks that apply to every written summary. Raises ValueError with the reason."""
    if not isinstance(text, str):
        raise ValueError("the summary is not text")
    summary = clean(text, MAX_SUMMARY + 1)
    if not summary:
        raise ValueError("the summary is empty")
    if len(summary) > MAX_SUMMARY:
        raise ValueError(f"the summary is longer than {MAX_SUMMARY} characters")
    if _LINK_OR_MARKUP.search(summary):
        raise ValueError("the summary contains a link or markup")
    return summary


def check_summary(facts: dict[str, Any], text: Any) -> str:
    """Accept a written summary only if it stays within the facts. Raises ValueError with the reason."""
    summary = check_text(text)
    level = facts["severity"]["level"]
    if not re.search(rf"\b{re.escape(level)}\b", summary, re.IGNORECASE):
        raise ValueError(f"the summary does not state the recorded severity ({level})")
    others = "|".join(name for name in ("low", "medium", "high", "critical") if name != level)
    if re.search(rf"\b({others})[- ]severity\b|\bseverity(?: level)?(?: is|:)? ({others})\b", summary, re.IGNORECASE):
        raise ValueError(f"the summary contradicts the recorded severity ({level})")
    if unknown := _unknown_numbers(facts, summary):
        raise ValueError(f"the summary contains numbers that are not in the facts: {', '.join(unknown[:5])}")
    return label(facts, summary)


def build_report(
    hazard: dict[str, Any],
    *,
    report_id: str,
    flags: list[str],
    summary: str | None = None,
    llm_model: str | None = None,
) -> dict[str, Any]:
    facts = build_facts(hazard)
    return {
        "report_id": report_id,
        "facts": facts,
        "summary": summary or template_summary(facts),
        "summary_source": "llm" if summary else "template",
        "llm_model": llm_model if summary else None,
        "suggested_action": suggested_action(facts),
        "flags": [clean(f) for f in flags[:50]],
    }
