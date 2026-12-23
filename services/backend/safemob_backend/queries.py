"""Reads hazards, reports and devices in the contract's format."""
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .contract import format_time

_HAZARD = """
    SELECT h.*, ST_X(h.location::geometry) AS lon, ST_Y(h.location::geometry) AS lat,
           EXISTS (SELECT 1 FROM reports r WHERE r.hazard_id = h.hazard_id) AS has_report
    FROM hazards h
"""


def list_hazards(conn, bbox=None, since=None, severity=None, status=None, reported=None, limit=1000):
    where, values = ["true"], {"limit": limit + 1}
    if bbox:
        where.append("h.location::geometry && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)")
        values.update(zip("wsen", bbox))
    if since:
        where.append("h.updated_at >= %(since)s")
        values["since"] = since
    if severity:
        where.append("h.severity_level = ANY(%(severity)s)")
        values["severity"] = severity
    if status:
        where.append("h.status = ANY(%(status)s)")
        values["status"] = status
    if reported is not None:
        where.append(("" if reported else "NOT ") + "EXISTS (SELECT 1 FROM reports r WHERE r.hazard_id = h.hazard_id)")
    rows = conn.cursor(row_factory=dict_row).execute(
        f"{_HAZARD} WHERE {' AND '.join(where)} ORDER BY h.updated_at DESC, h.hazard_id LIMIT %(limit)s",
        values).fetchall()
    return {"type": "FeatureCollection", "features": [_feature(row) for row in rows[:limit]],
            "truncated": len(rows) > limit}


def get_hazard(conn, hazard_id):
    row = conn.cursor(row_factory=dict_row).execute(f"{_HAZARD} WHERE h.hazard_id = %s", (hazard_id,)).fetchone()
    if row is None:
        return None
    observations = conn.execute(
        "SELECT payload FROM observations WHERE hazard_id = %s ORDER BY detected_at DESC, observation_id", (hazard_id,))
    report = conn.cursor(row_factory=dict_row).execute(
        "SELECT * FROM reports WHERE hazard_id = %s ORDER BY created_at DESC LIMIT 1", (hazard_id,)).fetchone()
    return {**_feature(row), "observations": [r[0] for r in observations], "report": _report(report)}


def _feature(row):
    return {
        "type": "Feature",
        "id": str(row["hazard_id"]),
        "geometry": {"type": "Point", "coordinates": [row["lon"], row["lat"]]},
        "properties": {
            "hazard_id": str(row["hazard_id"]),
            "hazard_class": row["hazard_class"],
            "kind": "static",
            "status": row["status"],
            "severity": {"level": row["severity_level"], "reason": row["severity_reason"]},
            "confidence": {"vision": row["confidence_vision"], "fused": row["confidence_fused"]},
            "accuracy_m": row["accuracy_m"],
            "heading_deg": row["heading_deg"],
            "imu_confirmed": row["imu_confirmed"],
            "observation_count": row["observation_count"],
            "device_count": row["device_count"],
            "sources": row["sources"],
            "first_seen_at": format_time(row["first_seen_at"]),
            "last_seen_at": format_time(row["last_seen_at"]),
            "updated_at": format_time(row["updated_at"]),
            "place_name": row["place_name"],
            "has_report": row["has_report"],
        },
    }


def _report(row):
    if row is None:
        return None
    return {**row, "report_id": str(row["report_id"]), "hazard_id": str(row["hazard_id"]),
            "created_at": format_time(row["created_at"])}


def store_report(conn, hazard_id, report):
    """Return the stored report and whether it is new, or (None, False) when the hazard does not exist."""
    with conn.transaction():
        updated = conn.execute("UPDATE hazards SET updated_at = clock_timestamp() WHERE hazard_id = %s AND NOT EXISTS "
                               "(SELECT 1 FROM reports WHERE report_id = %s) RETURNING 1",
                               (hazard_id, report.get("report_id"))).fetchone()
        cursor = conn.cursor(row_factory=dict_row)
        if updated:
            row = cursor.execute(
                """INSERT INTO reports (report_id, hazard_id, facts, summary, summary_source, llm_model, suggested_action, flags)
                   VALUES (coalesce(%(report_id)s::uuid, gen_random_uuid()), %(hazard_id)s, %(facts)s, %(summary)s,
                           %(summary_source)s, %(llm_model)s, %(suggested_action)s, %(flags)s)
                   ON CONFLICT (report_id) DO NOTHING RETURNING *""",
                {"report_id": None, "llm_model": None, **report, "hazard_id": hazard_id,
                 "facts": Jsonb(report["facts"]), "flags": Jsonb(report.get("flags", []))}).fetchone()
            if row:
                return _report(row), True
        elif not conn.execute("SELECT 1 FROM hazards WHERE hazard_id = %s", (hazard_id,)).fetchone():
            return None, False
        row = cursor.execute("SELECT * FROM reports WHERE report_id = %s", (report["report_id"],)).fetchone()
        return _report(row), False


def device_status(conn, online_after_s, device_id=None):
    """Return every device, or only the one asked for."""
    rows = conn.cursor(row_factory=dict_row).execute(
        """SELECT device_id, last_seen_at, last_seen_at > now() - make_interval(secs => %(limit)s) AS online,
                  reported_at, cache_backlog, sensors
           FROM devices WHERE %(id)s::text IS NULL OR device_id = %(id)s ORDER BY device_id""",
        {"limit": online_after_s, "id": device_id}).fetchall()
    return [{**row, "last_seen_at": format_time(row["last_seen_at"]), "reported_at": format_time(row["reported_at"])}
            for row in rows]
