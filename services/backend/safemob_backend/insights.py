"""Contract 1.2: devices, tracks, statistics, model performance and summary reports.

Times are windows from `since` up to but not including `until`. PostgreSQL does the counting and averaging. The
_shape_* functions only put its rows into the contract's format.
"""
import math
from datetime import datetime, timezone

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .contract import format_time, parse_time

MAX_DEVICES = 1000
_LEVELS = ("low", "medium", "high", "critical")
_STATUSES = ("unconfirmed", "confirmed", "resolved")
_POINT_COLUMNS = ("source", "recorded_at", "lat", "lon", "accuracy_m", "method", "heading_deg", "speed_mps",
                  "lidar_far_m", "lidar_near_m", "imu_z_g")
_RUNTIME_COLUMNS = ("model_version", "window_s", "frames", "detections", "fps", "inference_ms_avg", "inference_ms_p95",
                    "recorded_at")


def _all(conn, sql, values):
    return conn.cursor(row_factory=dict_row).execute(sql, values).fetchall()


def _rounded(value, digits=4):
    return None if value is None else round(value, digits)


def _window(since, until):
    return {"since": format_time(since), "until": format_time(until)}


# ---------- devices ----------

def list_devices(conn, online_after_s):
    point = ", ".join(f"p.{c} AS point_{c}" for c in _POINT_COLUMNS)
    runtime = ", ".join(f"m.{c} AS model_{c}" for c in _RUNTIME_COLUMNS)
    rows = _all(conn, f"""
        SELECT d.device_id, d.last_seen_at, d.last_seen_at > now() - make_interval(secs => %(online)s) AS online,
               d.reported_at, d.cache_backlog, d.sensors, o.detected_at AS seen_at, o.payload AS seen, {point}, {runtime}
        FROM (SELECT * FROM devices ORDER BY last_seen_at DESC, device_id LIMIT %(limit)s) d
        LEFT JOIN LATERAL (SELECT * FROM track_points t WHERE t.device_id = d.device_id
                           ORDER BY t.recorded_at DESC LIMIT 1) p ON true
        LEFT JOIN LATERAL (SELECT * FROM model_runtime r WHERE r.device_id = d.device_id
                           ORDER BY r.recorded_at DESC LIMIT 1) m ON true
        LEFT JOIN LATERAL (SELECT b.detected_at, b.payload FROM observations b
                           WHERE b.device_id = d.device_id AND b.location IS NOT NULL
                             AND b.payload ->> 'heading_deg' IS NOT NULL
                             AND b.payload #>> '{{position_vehicle_m,x}}' IS NOT NULL
                           ORDER BY b.detected_at DESC LIMIT 1) o ON true
        ORDER BY d.last_seen_at DESC, d.device_id""", {"online": online_after_s, "limit": MAX_DEVICES})
    return {"devices": [_shape_device(row) for row in rows]}


def _shape_device(row):
    point = {c: row[f"point_{c}"] for c in _POINT_COLUMNS}
    runtime = {c: row[f"model_{c}"] for c in _RUNTIME_COLUMNS}
    sensors = row["sensors"]
    return {
        "device_id": row["device_id"], "online": row["online"], "last_seen_at": format_time(row["last_seen_at"]),
        "reported_at": format_time(row["reported_at"]), "cache_backlog": row["cache_backlog"],
        # The upload may leave these two out. Readers always get them.
        "sensors": sensors if sensors is None else {
            name: {"last_reading_at": None, "detail": None, **sensor} for name, sensor in sensors.items()},
        "last_position": _last_position(row, point),
        "model": {**runtime, "recorded_at": format_time(runtime["recorded_at"])} if runtime["recorded_at"] else None,
    }


def _last_position(row, point):
    """The newer of the last track point and the place from which the car last saw a hazard."""
    if row["seen_at"] and not (point["recorded_at"] and point["recorded_at"] >= row["seen_at"]):
        car = _car_position(row["seen"])
        if car:
            return _shape_point(row["device_id"], {**car, "recorded_at": row["seen_at"]})
    return _shape_point(row["device_id"], point) if point["recorded_at"] else None


def _car_position(seen):
    """Where the car was when it saw the hazard: `location` is the hazard, so step back by its distance from the car.

    The car worked out the location the other way round, from the same three values, so nothing is guessed. The accuracy
    is that of the hazard, which is the car's or worse. None when the distance makes no sense.
    """
    place, ahead, left = seen["location"], seen["position_vehicle_m"]["x"], seen["position_vehicle_m"]["y"]
    if max(abs(ahead), abs(left)) > 1000:
        return None
    h, lat = math.radians(seen["heading_deg"]), math.radians(place["lat"])
    east = ahead * math.sin(h) - left * math.cos(h)
    north = ahead * math.cos(h) + left * math.sin(h)
    # Radii of the WGS84 ellipsoid at this latitude.
    e2 = 0.00669437999014
    w = 1 - e2 * math.sin(lat) ** 2
    across, along = 6378137.0 / math.sqrt(w), 6378137.0 * (1 - e2) / w ** 1.5
    parallel = max(across * math.cos(lat), 1.0)  # not zero at a pole
    lon = place["lon"] - math.degrees(east / parallel)
    return {
        "source": seen["source"], "lat": round(max(-90.0, min(90.0, place["lat"] - math.degrees(north / along))), 7),
        "lon": round((lon + 180) % 360 - 180, 7), "accuracy_m": place["accuracy_m"], "method": place["method"],
        "heading_deg": seen["heading_deg"], "speed_mps": seen["speed_mps"],
        "lidar_far_m": seen["evidence"]["lidar_far_m"], "lidar_near_m": seen["evidence"]["lidar_near_m"],
        "imu_z_g": None,  # an observation has the peak of a bump, not the reading at that moment
    }


def _shape_point(device_id, row):
    return {"device_id": device_id, **row, "recorded_at": format_time(row["recorded_at"])}


def device_track(conn, device_id, since, until, limit):
    """Return the newest points of the window, oldest first, or None when there is no such device."""
    rows = _all(conn, f"""
        SELECT {', '.join(_POINT_COLUMNS)} FROM track_points
        WHERE device_id = %(id)s AND recorded_at >= %(since)s AND recorded_at < %(until)s
        ORDER BY recorded_at DESC LIMIT %(limit)s""",
                {"id": device_id, "since": since, "until": until, "limit": limit + 1})
    if not rows and not conn.execute("SELECT 1 FROM devices WHERE device_id = %s", (device_id,)).fetchone():
        return None
    return {"device_id": device_id, "points": [_shape_point(device_id, row) for row in reversed(rows[:limit])],
            "truncated": len(rows) > limit}


# ---------- statistics ----------

def stats(conn, since, until, include_test, online_after_s):
    values = {"since": since, "until": until, "test": include_test, "online": online_after_s}
    hazards = _all(conn, """
        SELECT hazard_class, severity_level, status, count(*) AS n FROM hazards
        WHERE last_seen_at >= %(since)s AND last_seen_at < %(until)s AND (%(test)s OR NOT is_test)
        GROUP BY hazard_class, severity_level, status""", values)
    hours = _all(conn, """
        SELECT date_trunc('hour', detected_at, 'UTC') AS hour, count(*) AS n FROM observations
        WHERE detected_at >= %(since)s AND detected_at < %(until)s AND (%(test)s OR source = 'live')
        GROUP BY 1 ORDER BY 1""", values)
    # A device that never said what its data is (source NULL) is not known to be a test, so it counts.
    devices = _all(conn, """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE last_seen_at > now() - make_interval(secs => %(online)s)) AS online
        FROM devices WHERE %(test)s OR source IS NULL OR source = 'live'""", values)[0]
    return _shape_stats(since, until, include_test, hazards, hours, devices)


def _shape_stats(since, until, include_test, hazards, hours, devices):
    by_severity, by_status, by_class = dict.fromkeys(_LEVELS, 0), dict.fromkeys(_STATUSES, 0), {}
    for row in hazards:
        by_severity[row["severity_level"]] += row["n"]
        by_status[row["status"]] += row["n"]
        by_class[row["hazard_class"]] = by_class.get(row["hazard_class"], 0) + row["n"]
    return {
        "window": _window(since, until), "include_test": include_test,
        "hazards": {
            "total": sum(by_status.values()), "by_severity": by_severity, "by_status": by_status,
            "by_class": [{"hazard_class": name, "count": n}
                         for name, n in sorted(by_class.items(), key=lambda item: (-item[1], item[0]))]},
        "observations_total": sum(row["n"] for row in hours),
        "observations_by_hour": [{"hour": format_time(row["hour"]), "count": row["n"]} for row in hours],
        "devices_total": devices["total"], "devices_online": devices["online"],
    }


# ---------- model performance ----------

def model_performance(conn, since, until, device_id, include_test, validation):
    values = {"since": since, "until": until, "device": device_id, "test": include_test}
    # One row per class, and one for everything, in a single pass. count() skips NULL, so "not checked" is not "no".
    observations = _all(conn, """
        SELECT grouping(hazard_class) = 1 AS is_total, hazard_class, count(*) AS observations,
               avg((payload #>> '{confidence,vision}')::float8) AS vision,
               avg((payload #>> '{confidence,fused}')::float8) AS fused,
               count(payload #>> '{evidence,imu_confirmed}') AS imu_checked,
               count(*) FILTER (WHERE (payload #>> '{evidence,imu_confirmed}')::boolean) AS imu_confirmed,
               array_agg(DISTINCT payload ->> 'model_version') AS versions
        FROM observations
        WHERE detected_at >= %(since)s AND detected_at < %(until)s AND (%(test)s OR source = 'live')
          AND (%(device)s::text IS NULL OR device_id = %(device)s)
        GROUP BY GROUPING SETS ((hazard_class), ())
        ORDER BY count(*) DESC, hazard_class""", values)
    hazards = _all(conn, """
        SELECT count(*) AS total, count(*) FILTER (WHERE h.status = 'confirmed') AS confirmed FROM hazards h
        WHERE h.last_seen_at >= %(since)s AND h.last_seen_at < %(until)s AND (%(test)s OR NOT h.is_test)
          AND (%(device)s::text IS NULL OR EXISTS (
               SELECT 1 FROM observations o WHERE o.hazard_id = h.hazard_id AND o.device_id = %(device)s))""", values)[0]
    # Weighted, so that a short or idle report does not count as much as a busy one.
    runtime = _all(conn, """
        SELECT count(*) AS samples, max(recorded_at) AS latest_at,
               sum(fps * window_s) / nullif(sum(window_s) FILTER (WHERE fps IS NOT NULL), 0) AS fps,
               sum(inference_ms_avg * frames) / nullif(sum(frames) FILTER (WHERE inference_ms_avg IS NOT NULL), 0) AS ms,
               max(inference_ms_p95) AS p95, array_agg(DISTINCT model_version) AS versions
        FROM model_runtime
        WHERE recorded_at >= %(since)s AND recorded_at < %(until)s AND (%(test)s OR source IS NULL OR source = 'live')
          AND (%(device)s::text IS NULL OR device_id = %(device)s)""", values)[0]
    return _shape_performance(since, until, device_id, include_test, observations, hazards, runtime, validation)


def _shape_performance(since, until, device_id, include_test, observations, hazards, runtime, validation):
    total = next(row for row in observations if row["is_total"])  # always there, with zeros when nothing matched

    def rate(part, whole):
        return _rounded(part / whole) if whole else None

    return {
        "generated_at": format_time(datetime.now(timezone.utc)), "window": _window(since, until),
        "include_test": include_test, "device_id": device_id,
        "model_versions": sorted({v for row in (total, runtime) for v in row["versions"] or () if v is not None}),
        "observations": total["observations"],
        "vision_confidence_avg": _rounded(total["vision"]), "fused_confidence_avg": _rounded(total["fused"]),
        "imu_checked": total["imu_checked"], "imu_confirmed": total["imu_confirmed"],
        "imu_confirmation_rate": rate(total["imu_confirmed"], total["imu_checked"]),
        "hazards": hazards["total"], "hazards_confirmed": hazards["confirmed"],
        "hazard_confirmation_rate": rate(hazards["confirmed"], hazards["total"]),
        "by_class": [{"hazard_class": row["hazard_class"], "observations": row["observations"],
                      "vision_confidence_avg": _rounded(row["vision"]), "imu_checked": row["imu_checked"],
                      "imu_confirmed": row["imu_confirmed"]} for row in observations if not row["is_total"]],
        "runtime": {"samples": runtime["samples"], "latest_at": format_time(runtime["latest_at"]),
                    "fps_avg": _rounded(runtime["fps"], 2), "inference_ms_avg": _rounded(runtime["ms"], 2),
                    "inference_ms_p95_max": _rounded(runtime["p95"], 2)},
        "validation": validation,
    }


# ---------- summary reports ----------

def _shape_report(row):
    return {**row, "report_id": str(row["report_id"]),
            **{name: format_time(row[name]) for name in ("created_at", "period_since", "period_until")}}


def store_summary_report(conn, report):
    """Return the stored report and whether it is new."""
    with conn.transaction():
        rows = _all(conn, """
            INSERT INTO summary_reports (report_id, period_since, period_until, facts, summary, summary_source, llm_model)
            VALUES (coalesce(%(report_id)s::uuid, gen_random_uuid()), %(since)s, %(until)s, %(facts)s, %(summary)s,
                    %(summary_source)s, %(llm_model)s)
            ON CONFLICT (report_id) DO NOTHING RETURNING *""",
                    {"report_id": None, **report, "since": parse_time(report["period_since"]),
                     "until": parse_time(report["period_until"]), "facts": Jsonb(report["facts"])})
        if rows:
            return _shape_report(rows[0]), True
        return get_summary_report(conn, report["report_id"]), False


def get_summary_report(conn, report_id):
    rows = _all(conn, "SELECT * FROM summary_reports WHERE report_id = %(id)s", {"id": report_id})
    return _shape_report(rows[0]) if rows else None


def list_summary_reports(conn, limit, before=None):
    rows = _all(conn, """
        SELECT * FROM summary_reports WHERE %(before)s::timestamptz IS NULL OR created_at < %(before)s
        ORDER BY created_at DESC, report_id LIMIT %(limit)s""", {"before": before, "limit": limit + 1})
    return {"reports": [_shape_report(row) for row in rows[:limit]], "truncated": len(rows) > limit}
