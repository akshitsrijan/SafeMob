"""Summary report of a period: confirmed hazards and model performance. Facts are built by code only."""

import re
import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from .report import _NAMESPACE, check_text, clean, numbers_not_in

LEVELS = ("critical", "high", "medium", "low")
MAX_HAZARDS = 200
MAX_LLM_HAZARDS = 20
TEST_LABEL = "[includes mock or replay data]"
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?Z?|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_ACCURACY = re.compile(r"\baccura(?:cy|te|tely)\b", re.IGNORECASE)
_VALIDATION_ONLY = re.compile(r"\b(?:precision|recall|mAP(?:50)?(?:-95)?)\b", re.IGNORECASE)


def period_report_id(since: str, until: str, include_test: bool) -> str:
    """The same for every run and every process, so the backend stores a period's automatic report once."""
    return str(uuid.uuid5(_NAMESPACE, f"summary:{since}:{until}:{include_test}"))


def requested_report_id(since: str, until: str, include_test: bool, text: str | None) -> str:
    """text is what the caller wrote. Without it, the server wrote the summary and the period alone decides."""
    return str(uuid.uuid5(_NAMESPACE, f"requested-summary:{since}:{until}:{include_test}:{text or ''}"))


def _is_test(sources: list[str]) -> bool:
    return any(source in ("mock", "replay") for source in sources)


def build_period_facts(
    since: str,
    until: str,
    features: list[dict[str, Any]],
    list_truncated: bool,
    stats: dict[str, Any],
    performance: dict[str, Any],
    include_test: bool,
    has_test: bool,
) -> dict[str, Any]:
    """SummaryFacts of contract 1.2."""
    start, end = datetime.fromisoformat(since), datetime.fromisoformat(until)
    found = []
    for feature in features:
        p = feature["properties"]
        test = _is_test(p.get("sources") or [])
        if p["status"] != "confirmed" or (test and not include_test):
            continue
        if not start <= datetime.fromisoformat(p["last_seen_at"]) < end:
            continue
        has_test = has_test or test
        lon, lat = feature["geometry"]["coordinates"][:2]
        found.append(
            {
                "hazard_id": feature["id"],
                "hazard_class": p["hazard_class"],
                "severity": p["severity"],
                "confidence": p["confidence"],
                "lat": lat,
                "lon": lon,
                "place_name": p.get("place_name"),
                "last_seen_at": p["last_seen_at"],
            }
        )
    found.sort(key=lambda h: h["last_seen_at"], reverse=True)
    found.sort(key=lambda h: LEVELS.index(h["severity"]["level"]))
    by_status = stats["hazards"]["by_status"]
    total = max(len(found), by_status["confirmed"]) if list_truncated else len(found)
    return clean(
        {
            "window": {"since": since, "until": until},
            "is_mock": has_test,
            "confirmed_total": total,
            "confirmed_truncated": total > min(len(found), MAX_HAZARDS),
            "confirmed_hazards": found[:MAX_HAZARDS],
            "unconfirmed_total": by_status["unconfirmed"],
            "model_performance": performance,
        }
    )


def _counts(facts: dict[str, Any]) -> dict[str, Any]:
    hazards = facts["confirmed_hazards"]
    levels = Counter(h["severity"]["level"] for h in hazards)
    return {
        "listed_by_severity": {level: levels[level] for level in LEVELS},
        "listed_by_class": dict(Counter(h["hazard_class"] for h in hazards).most_common(20)),
    }


def period_llm_view(facts: dict[str, Any]) -> dict[str, Any]:
    """What an outside LLM provider may see: no coordinates and no record or device ids."""
    performance = facts["model_performance"]
    kept = (
        "generated_at", "observations", "vision_confidence_avg", "fused_confidence_avg", "imu_checked", "imu_confirmed",
        "imu_confirmation_rate", "hazards", "hazards_confirmed", "hazard_confirmation_rate",
    )  # fmt: skip
    runtime = performance.get("runtime") or {}
    return {
        "window": facts["window"],
        "confirmed_total": facts["confirmed_total"],
        "unconfirmed_total": facts["unconfirmed_total"],
        "not_all_confirmed_hazards_listed": facts["confirmed_truncated"],
        **_counts(facts),
        "most_severe_confirmed_hazards": [
            {k: h[k] for k in ("hazard_class", "severity", "confidence", "place_name", "last_seen_at")}
            for h in facts["confirmed_hazards"][:MAX_LLM_HAZARDS]
        ],
        "model_performance": {
            **{k: performance.get(k) for k in kept},
            "speed_sampled_only_with_uploads": {k: runtime.get(k) for k in ("samples", "fps_avg", "inference_ms_avg", "inference_ms_p95_max")},
        },
    }


def finish(facts: dict[str, Any], text: str) -> str:
    """Code, not the LLM, adds the measurement time and the test data label."""
    measured = f"Model performance measured at {facts['model_performance']['generated_at']}."
    text = text if measured in text else f"{text} {measured}"
    return f"{TEST_LABEL} {text}" if facts["is_mock"] and not text.startswith(TEST_LABEL) else text


def same_text(stored: str, new: str) -> bool:
    """Compare without the measurement time, which differs between two tries."""
    return stored.rpartition(" Model performance measured at ")[0] == new.rpartition(" Model performance measured at ")[0]


def nothing_new(stored: dict[str, Any], facts: dict[str, Any]) -> bool:
    """A stored report over an equally long period with the same findings."""

    def key(f: dict[str, Any]) -> tuple[Any, ...]:
        start, end = (datetime.fromisoformat(f["window"][k]) for k in ("since", "until"))
        performance = f["model_performance"]
        return end - start, f["confirmed_total"], f["unconfirmed_total"], performance["observations"], performance["include_test"]

    return key(stored["facts"]) == key(facts)


def template_period_summary(facts: dict[str, Any]) -> str:
    performance, counts = facts["model_performance"], _counts(facts)
    total = facts["confirmed_total"]
    levels = ", ".join(f"{n} {level}" for level, n in counts["listed_by_severity"].items() if n)
    classes = ", ".join(f"{n} {name}" for name, n in counts["listed_by_class"].items())
    shown = "Listed" if facts["confirmed_truncated"] else "By severity"
    parts = [
        f"From {facts['window']['since']} to {facts['window']['until']}: {total} confirmed "
        f"{'hazard' if total == 1 else 'hazards'} and {facts['unconfirmed_total']} unconfirmed."
    ]
    if levels:
        parts.append(f"{shown}: {levels}. By type: {classes}.")
    parts.append(f"The model made {performance['observations']} observations.")
    if performance.get("fused_confidence_avg") is not None:
        parts.append(f"Average fused confidence {performance['fused_confidence_avg']:.0%}.")
    if performance.get("imu_checked"):
        parts.append(f"The motion sensor confirmed {performance['imu_confirmed']} of {performance['imu_checked']} checks.")
    else:
        parts.append("The motion sensor made no checks.")
    runtime = performance.get("runtime") or {}
    if runtime.get("fps_avg") is None:
        parts.append("No model speed was recorded.")
    else:
        parts.append(
            f"Average speed {runtime['fps_avg']:.1f} frames per second in {runtime.get('samples')} samples, "
            "taken with uploads and not continuously."
        )
    return clean(finish(facts, " ".join(parts)), 4000)


def check_period_summary(facts: dict[str, Any], text: Any) -> str:
    """Accept a written summary only if it stays within the facts. Raises ValueError with the reason."""
    summary = check_text(text)
    if _ACCURACY.search(summary):
        raise ValueError("a confirmation rate is not accuracy, so do not use that word")
    if _VALIDATION_ONLY.search(summary) and "validation" not in summary.lower():
        raise ValueError("precision, recall and mAP were only measured on the validation set, so say so")
    total = facts["confirmed_total"]
    stated = re.search(rf"(?<![\d.]){total}(?![\d]|\.\d)", summary) or (total == 0 and re.search(r"\bno\b", summary, re.IGNORECASE))
    if not stated or not re.search(r"\bconfirmed\b", summary, re.IGNORECASE):
        raise ValueError(f"the summary does not state the number of confirmed hazards ({total})")

    # Times are compared as times, so that their digits do not pass for measurements.
    performance = facts["model_performance"]
    times = [*facts["window"].values(), performance["generated_at"], (performance.get("runtime") or {}).get("latest_at")]
    times += [h["last_seen_at"] for h in facts["confirmed_hazards"]]
    known = " ".join(t.replace("T", " ") for t in times if t)
    unknown = [t for t in _TIME.findall(summary) if t.replace("T", " ").rstrip("Z") not in known]
    rest = _TIME.sub(" ", summary)
    for version in performance.get("model_versions") or []:
        rest = rest.replace(version, " ")
    start, end = (datetime.fromisoformat(facts["window"][k]) for k in ("since", "until"))
    seconds = (end - start).total_seconds()
    measured = {
        "facts": {k: facts[k] for k in ("confirmed_total", "unconfirmed_total")},
        "counts": _counts(facts),
        "hazards": [{k: h[k] for k in ("severity", "confidence", "place_name")} for h in facts["confirmed_hazards"]],
        "performance": {k: v for k, v in performance.items() if k not in ("generated_at", "window", "model_versions", "device_id")},
        "duration": [seconds / 60, seconds / 3600, seconds / 86400],
    }
    if measured["performance"].get("runtime"):
        measured["performance"]["runtime"] = {k: v for k, v in performance["runtime"].items() if k != "latest_at"}
    unknown += numbers_not_in(measured, rest)
    if unknown:
        raise ValueError(f"the summary contains numbers that are not in the facts: {', '.join(unknown[:5])}")
    return finish(facts, summary)


def build_period_report(
    facts: dict[str, Any], *, report_id: str, summary: str | None = None, llm_model: str | None = None
) -> dict[str, Any]:
    return {
        "report_id": report_id,
        "period_since": facts["window"]["since"],
        "period_until": facts["window"]["until"],
        "facts": facts,
        "summary": summary or template_period_summary(facts),
        "summary_source": "llm" if summary else "template",
        "llm_model": llm_model if summary else None,
    }
