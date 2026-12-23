"""Builds the static data files of the public demo. Everything here is invented and marked "mock".

    python apps/public_demo/generate.py

The output is the same on every run. Severity and ranking come from packages/hazard_geo.
"""
import csv
import io
import json
import math
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "packages" / "hazard_geo"))
from hazard_geo import (CLASSES, SEVERITY_ORDER, STARTING_RULES_NOT_CALIBRATED as RULES,  # noqa: E402
                        assess_severity, hazard_class, severity_rank_key)

OUT = HERE / "site" / "api" / "v1"
START = datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc)
NOTICE = ("DEMONSTRATION ONLY. Every hazard, vehicle and report here is invented. "
          "Do not use this data for driving or road repair.")
JANPATH, TOLSTOY, SANSAD = "24577096", "563974730", "996679779"
DRIVE = [(JANPATH, 8.0), (TOLSTOY, 4.0), (SANSAD, 8.0)]     # road, speed in m/s
DETECTION_RANGE_M = 10.0

# road, fraction along it, class, pothole depth mm, marked, vision, imu confirmed, cars, status
HAZARDS = [
    (JANPATH, .25, "pothole", 62, None, .88, True, 2, "confirmed"),
    (JANPATH, .60, "speed_bump", None, False, .79, True, 1, "confirmed"),
    (JANPATH, .88, "manhole_cover", None, None, .71, None, 1, "unconfirmed"),
    (TOLSTOY, .30, "debris", None, None, .58, None, 1, "unconfirmed"),
    (TOLSTOY, .65, "pothole", 34, None, .83, True, 1, "confirmed"),
    (SANSAD, .20, "open_manhole", None, None, .91, None, 3, "confirmed"),
    (SANSAD, .55, "waterlogging", None, None, .76, None, 2, "confirmed"),
    (SANSAD, .85, "pothole", 18, None, .69, True, 1, "confirmed"),
    ("523568284", .30, "fallen_tree", None, None, .93, None, 2, "confirmed"),
    ("523568284", .75, "pothole", None, None, .64, None, 1, "unconfirmed"),
    ("563679836", .35, "work_zone", None, None, .87, None, 2, "confirmed"),
    ("563679836", .80, "rock", None, None, .72, None, 1, "unconfirmed"),
    ("712992071", .30, "speed_bump", None, True, .90, True, 2, "confirmed"),
    ("712992071", .75, "pothole", 55, None, .85, True, 1, "confirmed"),
    ("656933877", .30, "open_manhole", None, None, .67, None, 1, "unconfirmed"),
    ("656933877", .70, "debris", None, None, .62, None, 2, "resolved"),
    ("537797267", .50, "rock", None, None, .81, None, 2, "confirmed"),
]
ACTIONS = {"critical": "Warn drivers now and block off the spot.", "high": "Inspect within a day.",
           "medium": "Add to the repair schedule.", "low": "Check on the next routine visit."}


def metres(a, b):
    north = (b[0] - a[0]) * 111_195
    east = (b[1] - a[1]) * 111_195 * math.cos(math.radians(a[0]))
    return math.hypot(north, east), math.degrees(math.atan2(east, north)) % 360


def along(line, fraction):
    """Position and direction at a fraction of the line's length."""
    parts = [metres(a, b) for a, b in zip(line, line[1:])]
    left = sum(p[0] for p in parts) * fraction
    for (a, b), (length, heading) in zip(zip(line, line[1:]), parts):
        if left <= length and length > 0:
            k = left / length
            return round(a[0] + (b[0] - a[0]) * k, 6), round(a[1] + (b[1] - a[1]) * k, 6), round(heading, 1)
        left -= length
    return line[-1][0], line[-1][1], round(parts[-1][1], 1)


def when(minutes):
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def make_id(text):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "safemob-public-demo:" + text))


def severity(name, depth, marked, x=None, speed=None):
    return assess_severity(hazard_class(name), depth, None, False, marked, x, 0.0 if x else None,
                           0.0, 0.0, speed, RULES)


def build_hazard(i, row, roads):
    road, fraction, name, depth, marked, vision, imu, cars, status = row
    lat, lon, heading = along(roads[road]["line"], fraction)
    hazard_id, sev = make_id("hazard:%d" % i), severity(name, depth, marked)
    level, reason = sev.level_without_stopping, "mock: " + sev.reason_without_stopping
    fused = round(min(1.0, vision + (0.1 if imu else 0) + 0.02 * (cars - 1)), 2)
    observations = [{
        "observation_id": make_id("observation:%d:%d" % (i, car)), "device_id": "mock-car-%02d" % (car + 1),
        "source": "mock", "detected_at": when(i * 97 + car * 240), "hazard_class": name, "kind": "static",
        "confidence": {"vision": vision, "fused": fused}, "severity": {"level": level, "reason": reason},
        "position_vehicle_m": {"x": DETECTION_RANGE_M, "y": 0.0, "z": None},
        "location": {"lat": lat, "lon": lon, "accuracy_m": 4.0, "method": "gps"},
        "heading_deg": heading, "speed_mps": 8.0,
        "evidence": {"lidar_far_m": None, "lidar_near_m": None, "imu_z_peak_g": None, "imu_confirmed": imu},
        "bbox_xyxy_px": [560, 400, 700, 440], "model_version": "mock",
    } for car in reversed(range(cars))]
    last, updated = observations[0]["detected_at"], when(i * 97 + (cars - 1) * 240 + 5)
    props = {
        "hazard_id": hazard_id, "hazard_class": name, "kind": "static", "status": status,
        "severity": {"level": level, "reason": reason}, "confidence": {"vision": vision, "fused": fused},
        "accuracy_m": 4.0, "heading_deg": heading, "imu_confirmed": bool(imu), "observation_count": cars,
        "device_count": cars, "sources": ["mock"], "first_seen_at": observations[-1]["detected_at"],
        "last_seen_at": last, "updated_at": updated, "place_name": roads[road]["name"], "has_report": True,
    }
    label = name.replace("_", " ")
    report = {
        "report_id": make_id("report:%d" % i), "hazard_id": hazard_id, "created_at": updated,
        "facts": {"mock": True, "hazard_class": name, "severity": props["severity"],
                  "confidence": props["confidence"], "status": status,
                  "location": {"lat": lat, "lon": lon, "accuracy_m": 4.0, "place_name": props["place_name"]},
                  "evidence": {"imu_confirmed": bool(imu), "observation_count": cars, "device_count": cars}},
        "summary": "Mock report: %s on %s, %s severity, %s, seen by %d mock %s." % (
            label, props["place_name"], level, status, cars, "car" if cars == 1 else "cars"),
        "summary_source": "template", "llm_model": None, "flags": [],
        "suggested_action": "None. Later passes found nothing." if status == "resolved" else ACTIONS[level],
    }
    feature = {"type": "Feature", "id": hazard_id, "geometry": {"type": "Point", "coordinates": [lon, lat]},
               "properties": props}
    return feature, observations, report


def build_drive(features, roads):
    """A simulated car. Alerts use its speed, so they can be more severe than the map."""
    route, alerts, start = [], [], 0.0
    by_row = dict(zip(range(len(HAZARDS)), features))
    for road, speed in DRIVE:
        line = roads[road]["line"]
        length = sum(metres(a, b)[0] for a, b in zip(line, line[1:]))
        done = 0.0
        for a, b in zip(line, line[1:]):
            route.append({"at_m": round(start + done, 1), "lat": a[0], "lon": a[1], "speed_mps": speed})
            done += metres(a, b)[0]
        for i, row in enumerate(HAZARDS):
            if row[0] != road:
                continue
            sev = severity(row[2], row[3], row[4], DETECTION_RANGE_M, speed)
            alerts.append({"at_m": round(start + length * row[1] - DETECTION_RANGE_M, 1),
                           "hazard_id": by_row[i]["id"], "hazard_class": row[2], "kind": "static",
                           "alert": {"level": sev.level, "reason": "mock: " + sev.reason},
                           "map_level": sev.level_without_stopping})
        start += length
    sev = severity("animal_large", None, None, DETECTION_RANGE_M, DRIVE[1][1])
    alerts.append({"at_m": round(start * 0.52, 1), "hazard_id": None, "hazard_class": "animal_large",
                   "kind": "dynamic", "alert": {"level": sev.level, "reason": "mock: " + sev.reason},
                   "map_level": None})
    end = roads[DRIVE[-1][0]]["line"][-1]
    route.append({"at_m": round(start, 1), "lat": end[0], "lon": end[1], "speed_mps": DRIVE[-1][1]})
    return {"notice": NOTICE, "source": "mock", "length_m": round(start, 1), "route": route,
            "alerts": sorted(alerts, key=lambda a: a["at_m"])}


def write(name, value):
    path = OUT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value, indent=1, ensure_ascii=False) + "\n"
    path.write_bytes(text.encode("utf-8"))


def main():
    data = json.loads((HERE / "roads.json").read_text(encoding="utf-8"))
    roads = data["roads"]
    built = [build_hazard(i, row, roads) for i, row in enumerate(HAZARDS)]
    drive = build_drive([b[0] for b in built], roads)

    def key(item):
        p = item[0]["properties"]
        return severity_rank_key(p["severity"]["level"], p["hazard_class"], p["status"], p["confidence"]["fused"])

    built.sort(key=key)
    for rank, (feature, observations, report) in enumerate(built, 1):
        feature["properties"]["severity_rank"] = rank
        write("hazards/%s.json" % feature["id"],
              dict(feature, notice=NOTICE, observations=observations, report=report))
    features = [b[0] for b in built]
    write("hazards.geojson", {"type": "FeatureCollection", "notice": NOTICE, "attribution": data["attribution"],
                              "truncated": False, "features": features})
    table = io.StringIO()
    out = csv.writer(table, lineterminator="\n")
    out.writerow(["severity_rank", "hazard_id", "hazard_class", "severity", "status", "confidence", "lat", "lon",
                  "accuracy_m", "road", "last_seen_at", "source"])
    for f in features:
        p, (lon, lat) = f["properties"], f["geometry"]["coordinates"]
        out.writerow([p["severity_rank"], f["id"], p["hazard_class"], p["severity"]["level"], p["status"],
                      p["confidence"]["fused"], lat, lon, p["accuracy_m"], p["place_name"], p["last_seen_at"], "mock"])
    write("hazards.csv", table.getvalue())
    write("severity-ranking.json", {
        "notice": "Starting order for the demo. It has not been calibrated on real drives.",
        "sorted_by": ["open before resolved", "severity level", "hazard class", "status", "confidence"],
        "classes": [{"rank": i, "hazard_class": n, "usual_level": CLASSES[n].level, "kind": CLASSES[n].kind}
                    for i, n in enumerate(SEVERITY_ORDER, 1)]})
    write("drive.json", drive)
    print("%d mock hazards written to %s" % (len(features), OUT))


if __name__ == "__main__":
    main()
