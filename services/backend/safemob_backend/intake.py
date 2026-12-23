"""Stores uploads and merges observations into hazards (section 6, crowd-sourcing)."""
from uuid import UUID

from psycopg.types.json import Jsonb

from .contract import Contract, parse_time
from .settings import MergeRules

_POINT = "ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography"
_IS_TEST = {"live": False, "replay": True, "mock": True}


def ingest(conn, contract: Contract, rules: MergeRules, batch: dict) -> tuple[list[dict], bool]:
    """Return one result per observation, and whether a new hazard was created."""
    results, valid = [], []
    for index, item in enumerate(batch["observations"]):
        given_id = item.get("observation_id") if isinstance(item, dict) else None
        result = {"index": index, "observation_id": given_id if isinstance(given_id, str) else None,
                  "outcome": "rejected", "hazard_id": None, "reason": _problem(contract, item)}
        results.append(result)
        if result["reason"] is None:
            valid.append((parse_time(item["detected_at"]), index, item))
    valid.sort(key=lambda entry: entry[:2])

    status = batch.get("device_status")
    passes = batch.get("passes", [])
    created = False
    with conn.transaction():
        # Two uploads at the same moment must not create two hazards for one pothole.
        conn.execute("SELECT pg_advisory_xact_lock(7305002)")
        devices = {item["device_id"] for _, _, item in valid} | {p["device_id"] for p in passes}
        if status:
            devices.add(status["device_id"])
        for device_id in sorted(devices):
            conn.execute("""INSERT INTO devices (device_id) VALUES (%s)
                            ON CONFLICT (device_id) DO UPDATE SET last_seen_at = now()""", (device_id,))
        for detected_at, index, item in valid:
            outcome, hazard_id, is_new = _store(conn, rules, detected_at, item)
            created = created or is_new
            results[index].update(outcome=outcome, hazard_id=str(hazard_id) if hazard_id else None)
        _record_clear_passes(conn, rules, passes)
        if status:
            conn.execute("""UPDATE devices SET reported_at = %(at)s, cache_backlog = %(backlog)s, sensors = %(sensors)s
                            WHERE device_id = %(id)s AND (reported_at IS NULL OR reported_at <= %(at)s)""",
                         {"id": status["device_id"], "at": parse_time(status["reported_at"]),
                          "backlog": status["cache_backlog"], "sensors": Jsonb(status["sensors"])})
    return results, created


def _problem(contract, item) -> str | None:
    problem = contract.problem("HazardObservation", item)
    if problem:
        return problem
    if item["source"] == "external":
        return "source: external records are not vehicle observations and are not accepted here"
    try:
        parse_time(item["detected_at"])
    except (ValueError, OverflowError):
        return "detected_at: not a real date and time"
    return None


def _store(conn, rules, detected_at, item):
    observation_id = UUID(item["observation_id"])
    location = item["location"]
    row = {
        "id": observation_id, "device": item["device_id"], "source": item["source"], "at": detected_at,
        "class": item["hazard_class"], "kind": item["kind"], "payload": Jsonb(item),
        "lat": location and location["lat"], "lon": location and location["lon"],
    }
    # ST_MakePoint returns NULL when a coordinate is NULL.
    inserted = conn.execute(
        f"""INSERT INTO observations (observation_id, device_id, source, detected_at, hazard_class, kind, location, payload)
            VALUES (%(id)s, %(device)s, %(source)s, %(at)s, %(class)s, %(kind)s,
                    ST_SetSRID(ST_MakePoint(%(lon)s::float8, %(lat)s::float8), 4326)::geography, %(payload)s)
            ON CONFLICT (observation_id) DO NOTHING RETURNING 1""", row).fetchone()
    if not inserted:
        existing = conn.execute("SELECT hazard_id FROM observations WHERE observation_id = %s",
                                (observation_id,)).fetchone()
        return "duplicate", existing[0], False
    if item["kind"] != "static" or location is None:
        return "stored", None, False

    row.update(
        is_test=_IS_TEST[item["source"]], accuracy=location["accuracy_m"], heading=item["heading_deg"],
        level=item["severity"]["level"], reason=item["severity"]["reason"],
        vision=item["confidence"]["vision"], fused=item["confidence"]["fused"],
        base=rules.base_radius_m, widest=rules.max_radius_m, good=rules.good_accuracy_m,
        max_turn=rules.max_heading_diff_deg)
    match = conn.execute(
        f"""SELECT hazard_id FROM hazards
            WHERE hazard_class = %(class)s AND is_test = %(is_test)s
              AND ST_DWithin(location, {_POINT}, %(widest)s)
              AND ST_Distance(location, {_POINT}) <=
                  LEAST(%(widest)s, %(base)s + GREATEST(0, GREATEST(accuracy_m, %(accuracy)s) - %(good)s))
              AND (heading_deg IS NULL OR %(heading)s::float8 IS NULL
                   OR 180 - abs(abs(heading_deg - %(heading)s::float8) - 180) <= %(max_turn)s)
            ORDER BY ST_Distance(location, {_POINT}), created_at LIMIT 1""", row).fetchone()
    if match:
        hazard_id = match[0]
    else:
        hazard_id = conn.execute(
            f"""INSERT INTO hazards (hazard_class, is_test, status, severity_level, severity_reason, confidence_vision,
                    confidence_fused, location, accuracy_m, heading_deg, imu_confirmed, observation_count, device_count,
                    sources, first_seen_at, last_seen_at)
                VALUES (%(class)s, %(is_test)s, 'unconfirmed', %(level)s, %(reason)s, %(vision)s, %(fused)s, {_POINT},
                    %(accuracy)s, %(heading)s, false, 1, 1, ARRAY[%(source)s], %(at)s, %(at)s)
                RETURNING hazard_id""", row).fetchone()[0]
    conn.execute("UPDATE observations SET hazard_id = %s WHERE observation_id = %s", (hazard_id, observation_id))
    _recompute(conn, rules, hazard_id)
    return "stored", hazard_id, match is None


def _recompute(conn, rules, hazard_id):
    """Rebuild a hazard from its observations, so the result does not depend on upload order."""
    conn.execute(
        """
        WITH obs AS (
            SELECT device_id, source, detected_at,
                   ST_Y(location::geometry) AS lat, ST_X(location::geometry) AS lon,
                   (payload #>> '{location,accuracy_m}')::float8 AS accuracy,
                   (payload ->> 'heading_deg')::float8 AS heading,
                   (payload #>> '{confidence,vision}')::float8 AS vision,
                   (payload #>> '{confidence,fused}')::float8 AS fused,
                   (payload #>> '{evidence,imu_confirmed}')::boolean AS imu,
                   payload #>> '{severity,level}' AS level,
                   payload #>> '{severity,reason}' AS reason
            FROM observations WHERE hazard_id = %(id)s
        ), total AS (
            SELECT count(*) AS n, count(DISTINCT device_id) AS devices, array_agg(DISTINCT source) AS sources,
                   min(detected_at) AS first_seen, max(detected_at) AS last_seen,
                   coalesce(bool_or(imu), false) AS imu, max(vision) AS vision, max(fused) AS fused,
                   min(accuracy) AS accuracy,
                   sum(lat / greatest(accuracy, 1) ^ 2) / sum(1 / greatest(accuracy, 1) ^ 2) AS lat,
                   sum(lon / greatest(accuracy, 1) ^ 2) / sum(1 / greatest(accuracy, 1) ^ 2) AS lon,
                   degrees(atan2(avg(sin(radians(heading))), avg(cos(radians(heading))))) AS heading
            FROM obs
        ), worst AS (
            SELECT level, reason FROM obs
            ORDER BY array_position(ARRAY['low', 'medium', 'high', 'critical'], level) DESC, fused DESC, detected_at DESC
            LIMIT 1
        )
        UPDATE hazards h SET
            observation_count = n, device_count = devices, sources = total.sources,
            first_seen_at = first_seen, last_seen_at = last_seen, imu_confirmed = imu,
            confidence_vision = vision, confidence_fused = fused, accuracy_m = accuracy,
            location = ST_SetSRID(ST_MakePoint(lon, lat), 4326)::geography,
            heading_deg = CASE WHEN heading < 0 THEN heading + 360 ELSE heading END,
            severity_level = level, severity_reason = reason,
            status = CASE WHEN imu OR devices >= 2 THEN 'confirmed' ELSE 'unconfirmed' END,
            updated_at = clock_timestamp()
        FROM total, worst WHERE h.hazard_id = %(id)s
        """, {"id": hazard_id})
    _resolve_if_clear(conn, rules, hazard_id)


def _record_clear_passes(conn, rules, passes):
    """A pass counts when the car drove over the spot well after the last detection and saw nothing."""
    if not passes:
        return
    rows = conn.execute(
        """
        SELECT h.hazard_id, p.device_id, p.passed_at
        FROM jsonb_to_recordset(%(passes)s) AS p(device_id text, source text, passed_at timestamptz, lat float8,
                                                 lon float8, accuracy_m float8, heading_deg float8)
        JOIN hazards h
          ON h.is_test = (p.source <> 'live')
         AND ST_DWithin(h.location, ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326)::geography, %(radius)s)
         AND 180 - abs(abs(h.heading_deg - p.heading_deg) - 180) <= %(max_turn)s
        WHERE p.accuracy_m <= %(max_accuracy)s
          AND p.passed_at > h.last_seen_at + make_interval(secs => %(after)s)
        ORDER BY p.passed_at
        """,
        {"passes": Jsonb(passes), "radius": rules.clear_pass_radius_m, "max_turn": rules.max_heading_diff_deg,
         "max_accuracy": rules.clear_pass_max_accuracy_m, "after": rules.clear_pass_after_seen_s}).fetchall()
    touched = set()
    for hazard_id, device_id, passed_at in rows:
        inserted = conn.execute(
            """INSERT INTO clear_passes (hazard_id, device_id, passed_at)
               SELECT %(h)s, %(d)s, %(at)s WHERE NOT EXISTS (
                   SELECT 1 FROM clear_passes WHERE hazard_id = %(h)s AND device_id = %(d)s
                   AND passed_at BETWEEN %(at)s - make_interval(secs => %(gap)s) AND %(at)s + make_interval(secs => %(gap)s))
               RETURNING 1""",
            {"h": hazard_id, "d": device_id, "at": passed_at, "gap": rules.clear_pass_separation_s}).fetchone()
        if inserted:
            touched.add(hazard_id)
    for hazard_id in touched:
        _resolve_if_clear(conn, rules, hazard_id)


def _resolve_if_clear(conn, rules, hazard_id):
    # Passes from before a later detection do not count, so a new detection reopens the hazard.
    conn.execute(
        """UPDATE hazards h SET status = 'resolved', updated_at = clock_timestamp()
           WHERE hazard_id = %(id)s AND status <> 'resolved' AND %(needed)s <= (
               SELECT count(*) FROM clear_passes c WHERE c.hazard_id = h.hazard_id
               AND c.passed_at > h.last_seen_at + make_interval(secs => %(after)s))""",
        {"id": hazard_id, "needed": rules.clear_passes_to_resolve, "after": rules.clear_pass_after_seen_s})
