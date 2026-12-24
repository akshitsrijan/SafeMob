"""Uploads invented data, all marked source "mock", through the API.

    python -m safemob_backend.mock_data --url http://localhost:8000 --lat 0.001 --lon 0.001

DEVICE_TOKEN is read from the environment. Running it again creates no duplicates. One hazard becomes resolved only if the
server has STORE_WITHOUT_HAZARDS=true, because that needs passes.
"""
import argparse
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx

START = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
HOUR = 3600


def build_batch(lat: float, lon: float) -> dict:
    def when(seconds):
        return (START + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def observation(name, car, seconds, north_m, hazard_class, level, reason, vision, imu=None, kind="static"):
        return {
            "observation_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"mock:{lat}:{lon}:{name}")),
            "device_id": f"mock-car-{car:02}", "source": "mock", "detected_at": when(seconds),
            "hazard_class": hazard_class, "kind": kind,
            "confidence": {"vision": vision, "fused": min(1.0, vision + (0.1 if imu else 0))},
            "severity": {"level": level, "reason": f"mock: {reason}"},
            "position_vehicle_m": {"x": 10.0, "y": -0.5, "z": None},
            "location": {"lat": lat + north_m / 110_574, "lon": lon, "accuracy_m": 4.0, "method": "gps"},
            "heading_deg": 0.0, "speed_mps": 8.0,
            "evidence": {"lidar_far_m": None, "lidar_near_m": None, "imu_z_peak_g": -0.7 if imu else None,
                         "imu_confirmed": imu},
            "bbox_xyxy_px": [400, 300, 500, 360], "model_version": "mock",
        }

    def clear_pass(seconds, north_m):
        return {"device_id": "mock-car-02", "source": "mock", "passed_at": when(seconds),
                "lat": lat + north_m / 110_574, "lon": lon, "accuracy_m": 4.0, "heading_deg": 0.0}

    ok = {"status": "ok", "last_reading_at": when(HOUR), "detail": None}
    return {
        "observations": [
            observation("two-cars-a", 1, 0, 0, "pothole", "medium", "depth not measured", 0.81),
            observation("two-cars-b", 2, 600, 3, "pothole", "medium", "depth not measured", 0.74),
            observation("imu", 1, 20, 150, "pothole", "high", "depth 55 mm", 0.88, imu=True),
            observation("camera-only", 1, 40, 300, "debris", "low", "small object", 0.55),
            observation("gone", 1, 60, 450, "debris", "medium", "rocks", 0.67),
            observation("moving", 1, 80, 600, "animal", "high", "near the lane", 0.77, kind="dynamic"),
        ],
        "device_status": {
            "device_id": "mock-car-01", "reported_at": when(HOUR), "cache_backlog": 0,
            "sensors": {"camera": ok, "lidar_near": ok, "imu": ok, "gps": ok,
                        "lidar_far": {"status": "dead", "last_reading_at": None, "detail": "mock: no data"}}},
        "passes": [clear_pass(HOUR * n, 450) for n in (1, 2, 3)],
    }


def main():
    parser = argparse.ArgumentParser(description="Upload mock data through the API")
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--lat", type=float, default=0.001)
    parser.add_argument("--lon", type=float, default=0.001)
    args = parser.parse_args()
    if not os.environ.get("DEVICE_TOKEN"):
        sys.exit("Set DEVICE_TOKEN first")
    response = httpx.post(f"{args.url.rstrip('/')}/v1/observations:batch", json=build_batch(args.lat, args.lon),
                          headers={"Authorization": f"Bearer {os.environ['DEVICE_TOKEN']}"}, timeout=60)
    response.raise_for_status()
    for result in response.json()["results"]:
        print(result["outcome"], result["hazard_id"] or "(no map hazard)", result["reason"] or "")


if __name__ == "__main__":
    main()
