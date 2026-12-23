"""In-memory mock of the backend endpoints this service uses. All data is mock.

Run by hand: MOCK_TOKEN=<token> python tests/mock_backend.py [port]
"""

import copy
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route


def iso(minutes_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def observation(device="car-01", vision=0.81, fused=0.9, imu=True, hazard_class="pothole", reason="mock: depth 55 mm", level="high"):
    return {
        "observation_id": str(uuid.uuid4()), "device_id": device, "source": "mock", "detected_at": iso(1),
        "hazard_class": hazard_class, "kind": "static", "confidence": {"vision": vision, "fused": fused},
        "severity": {"level": level, "reason": reason}, "position_vehicle_m": {"x": 10.4, "y": -0.6, "z": -0.05},
        "location": {"lat": 0.001, "lon": 0.001, "accuracy_m": 4.0, "method": "gps"}, "heading_deg": 92.0,
        "speed_mps": 8.3,
        "evidence": {"lidar_far_m": None, "lidar_near_m": 10.9, "imu_z_peak_g": -0.7, "imu_confirmed": imu},
        "bbox_xyxy_px": [412, 300, 520, 361], "model_version": "mock",
    }


def hazard(observations=None, status="confirmed", place_name=None):
    observations = observations or [observation()]
    first = observations[0]
    hazard_id = str(uuid.uuid4())
    return {
        "type": "Feature", "id": hazard_id, "geometry": {"type": "Point", "coordinates": [0.001, 0.001]},
        "properties": {
            "hazard_id": hazard_id, "hazard_class": first["hazard_class"], "kind": "static", "status": status,
            "severity": first["severity"], "confidence": first["confidence"], "accuracy_m": 4.0, "heading_deg": 92.0,
            "imu_confirmed": any(o["evidence"]["imu_confirmed"] for o in observations),
            "observation_count": len(observations), "device_count": len({o["device_id"] for o in observations}),
            "sources": ["mock"], "first_seen_at": iso(2), "last_seen_at": iso(1), "updated_at": iso(),
            "place_name": place_name, "has_report": False,
        },
        "observations": observations, "report": None,
    }


def device(device_id="car-01", online=True, backlog=0, sensors=None):
    if sensors is None:
        sensors = {n: {"status": "ok", "last_reading_at": iso(), "detail": None} for n in ("lidar_far", "lidar_near", "imu", "gps", "camera")}
    return {"device_id": device_id, "last_seen_at": iso(), "online": online, "reported_at": iso(), "cache_backlog": backlog, "sensors": sensors}


class MockBackend:
    def __init__(self, token: str):
        self.token = token
        self.hazards: dict[str, dict] = {}
        self.devices: dict[str, dict] = {}
        self.reports: list[dict] = []
        self.requests: list[tuple[str, str]] = []
        self.reject: set[str] = set()  # hazard ids whose report gets a 422
        self.down = False
        self.app = Starlette(routes=[
            Route("/v1/hazards", self.list_hazards),
            Route("/v1/hazards/{id}", self.get_hazard),
            Route("/v1/hazards/{id}/report", self.post_report, methods=["POST"]),
            Route("/v1/devices/{id}/status", self.get_device),
        ])

    def add(self, *items: dict) -> None:
        for item in items:
            if "device_id" in item:
                self.devices[item["device_id"]] = item
            else:
                self.hazards[item["id"]] = item

    def _refuse(self, request: Request):
        self.requests.append((request.method, request.url.path))
        if self.down:
            return JSONResponse({"detail": "mock outage"}, 503)
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return JSONResponse({"detail": "bad token"}, 401)

    async def list_hazards(self, request: Request):
        if refused := self._refuse(request):
            return refused
        q = request.query_params
        found = sorted(self.hazards.values(), key=lambda h: h["properties"]["updated_at"], reverse=True)
        if "reported" in q:
            found = [h for h in found if h["properties"]["has_report"] == (q["reported"] == "true")]
        for name in ("severity", "status"):
            if name in q:
                found = [h for h in found if (h["properties"][name]["level"] if name == "severity" else h["properties"][name]) in q[name].split(",")]
        if "since" in q:
            found = [h for h in found if h["properties"]["updated_at"] >= q["since"]]
        limit = int(q.get("limit", 1000))
        features = [{k: v for k, v in h.items() if k not in ("observations", "report")} for h in found[:limit]]
        body = {"type": "FeatureCollection", "features": features, "truncated": len(found) > limit}
        if q.get("include") == "device_status":
            body["device_status"] = list(self.devices.values())
        return JSONResponse(body, media_type="application/geo+json")

    async def get_hazard(self, request: Request):
        if refused := self._refuse(request):
            return refused
        found = self.hazards.get(request.path_params["id"])
        return JSONResponse(found) if found else JSONResponse({"detail": "unknown"}, 404)

    async def post_report(self, request: Request):
        if refused := self._refuse(request):
            return refused
        found = self.hazards.get(request.path_params["id"])
        if not found:
            return JSONResponse({"detail": "unknown"}, 404)
        if found["id"] in self.reject:
            return JSONResponse({"detail": "mock rejection"}, 422)
        report = await request.json()
        for stored in self.reports:
            if stored["report_id"] == report["report_id"]:
                return JSONResponse(stored)
        stored = {**report, "hazard_id": found["id"], "created_at": iso()}
        self.reports.append(stored)
        found["report"] = copy.deepcopy(stored)
        found["properties"]["has_report"] = True
        return JSONResponse(stored, 201)

    async def get_device(self, request: Request):
        if refused := self._refuse(request):
            return refused
        found = self.devices.get(request.path_params["id"])
        return JSONResponse(found) if found else JSONResponse({"detail": "unknown"}, 404)


if __name__ == "__main__":
    import uvicorn

    backend = MockBackend(os.environ["MOCK_TOKEN"])
    backend.add(hazard(), hazard([observation(imu=False, level="medium", reason="mock: depth not measured")], "unconfirmed"), device())
    uvicorn.run(backend.app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8000)
