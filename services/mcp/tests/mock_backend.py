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
        self.outdated = False  # answers like contract 1.1, without the 1.2 endpoints
        self.summaries: list[dict] = []
        self.tracks: dict[str, list[dict]] = {}
        self.app = Starlette(routes=[
            Route("/v1/hazards", self.list_hazards),
            Route("/v1/hazards/{id}", self.get_hazard),
            Route("/v1/hazards/{id}/report", self.post_report, methods=["POST"]),
            Route("/v1/devices/{id}/status", self.get_device),
            Route("/v1/devices", self.list_devices),
            Route("/v1/devices/{id}/track", self.get_track),
            Route("/v1/stats", self.get_stats),
            Route("/v1/model/performance", self.get_performance),
            Route("/v1/reports", self.list_summaries),
            Route("/v1/reports", self.post_summary, methods=["POST"]),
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

    # Contract 1.2

    def _refuse_new(self, request: Request):
        if refused := self._refuse(request):
            return refused
        if self.outdated:
            return JSONResponse({"detail": "Not Found"}, 404)

    @staticmethod
    def _window(q) -> tuple[datetime, datetime]:
        until = datetime.fromisoformat(q["until"]) if "until" in q else datetime.now(timezone.utc)
        return datetime.fromisoformat(q["since"]) if "since" in q else until - timedelta(hours=24), until

    def _in_window(self, q):
        since, until = self._window(q)
        test = q.get("include_test") == "true"

        def fits(when, sources):
            return since <= datetime.fromisoformat(when) < until and (test or not {"mock", "replay"} & set(sources))

        hazards = [h for h in self.hazards.values() if fits(h["properties"]["last_seen_at"], h["properties"]["sources"])]
        observations = [o for h in self.hazards.values() for o in h["observations"] if fits(o["detected_at"], [o["source"]])]
        return {"since": since.isoformat(), "until": until.isoformat()}, test, hazards, observations

    async def list_devices(self, request: Request):
        if refused := self._refuse_new(request):
            return refused
        return JSONResponse({"devices": [{**d, "last_position": None, "model": None} for d in self.devices.values()]})

    async def get_track(self, request: Request):
        if refused := self._refuse_new(request):
            return refused
        device_id, limit = request.path_params["id"], int(request.query_params.get("limit", 1000))
        if device_id not in self.devices:
            return JSONResponse({"detail": "unknown"}, 404)
        points = self.tracks.get(device_id, [])
        return JSONResponse({"device_id": device_id, "points": points[-limit:], "truncated": len(points) > limit})

    async def get_stats(self, request: Request):
        if refused := self._refuse_new(request):
            return refused
        window, test, hazards, observations = self._in_window(request.query_params)
        count = lambda name, value: sum((h["properties"][name]["level"] if name == "severity" else h["properties"][name]) == value for h in hazards)  # noqa: E731
        return JSONResponse({
            "window": window, "include_test": test,
            "hazards": {
                "total": len(hazards),
                "by_severity": {v: count("severity", v) for v in ("low", "medium", "high", "critical")},
                "by_status": {v: count("status", v) for v in ("unconfirmed", "confirmed", "resolved")},
                "by_class": [],
            },
            "observations_total": len(observations), "observations_by_hour": [],
            "devices_total": len(self.devices), "devices_online": sum(d["online"] for d in self.devices.values()),
        })

    async def get_performance(self, request: Request):
        if refused := self._refuse_new(request):
            return refused
        q = request.query_params
        window, test, hazards, observations = self._in_window(q)
        observations = [o for o in observations if q.get("device_id") in (None, o["device_id"])]
        checks = [o["evidence"]["imu_confirmed"] for o in observations if o["evidence"]["imu_confirmed"] is not None]
        confirmed = sum(h["properties"]["status"] == "confirmed" for h in hazards)
        average = lambda name: round(sum(o["confidence"][name] for o in observations) / len(observations), 4) if observations else None  # noqa: E731
        return JSONResponse({
            "generated_at": iso(), "window": window, "include_test": test, "device_id": q.get("device_id"),
            "model_versions": sorted({o["model_version"] for o in observations}), "observations": len(observations),
            "vision_confidence_avg": average("vision"), "fused_confidence_avg": average("fused"),
            "imu_checked": len(checks), "imu_confirmed": sum(checks),
            "imu_confirmation_rate": sum(checks) / len(checks) if checks else None,
            "hazards": len(hazards), "hazards_confirmed": confirmed,
            "hazard_confirmation_rate": confirmed / len(hazards) if hazards else None, "by_class": [],
            "runtime": {"samples": 0, "latest_at": None, "fps_avg": None, "inference_ms_avg": None, "inference_ms_p95_max": None},
            "validation": None,
        })

    async def list_summaries(self, request: Request):
        if refused := self._refuse_new(request):
            return refused
        limit = int(request.query_params.get("limit", 20))
        return JSONResponse({"reports": self.summaries[::-1][:limit], "truncated": len(self.summaries) > limit})

    async def post_summary(self, request: Request):
        if refused := self._refuse_new(request):
            return refused
        report = await request.json()
        for stored in self.summaries:
            if stored["report_id"] == report["report_id"]:
                return JSONResponse(stored)
        self.summaries.append({**report, "created_at": iso()})
        return JSONResponse(self.summaries[-1], 201)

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
