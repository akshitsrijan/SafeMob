import hmac
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse

from safemob_maps import Geocoder, create_router

from . import queries
from .contract import Contract, load_json, parse_time
from .db import create_pool
from .intake import ingest
from .place_names import PlaceNameWorker
from .settings import Settings

LEVELS = ("low", "medium", "high", "critical")
STATUSES = ("unconfirmed", "confirmed", "resolved")


class GeoJSONResponse(JSONResponse):
    media_type = "application/geo+json"


def _allow(settings: Settings, *roles: str):
    tokens = {"device": settings.device_token, "app": settings.app_token, "mcp": settings.mcp_token}

    def check(request: Request):
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        role = None
        if scheme.lower() == "bearer":
            role = next((name for name, token in tokens.items()
                         if hmac.compare_digest(token.encode(), given.strip().encode())), None)
        if role is None:
            raise HTTPException(401, "Missing or unknown token", headers={"WWW-Authenticate": "Bearer"})
        if role not in roles:
            raise HTTPException(403, "This token may not do that")

    return Depends(check)


async def _json_body(request: Request):
    try:
        return load_json(await request.body())
    except (ValueError, RecursionError) as error:
        raise HTTPException(400, f"Invalid JSON: {error}") from None


def _choices(text: str | None, allowed: tuple, name: str) -> list[str] | None:
    if text is None:
        return None
    values = [part.strip() for part in text.split(",")]
    if not set(values) <= set(allowed):
        raise HTTPException(422, f"{name} must be one or more of: {', '.join(allowed)}")
    return values


def _bbox(text: str | None) -> list[float] | None:
    if text is None:
        return None
    try:
        west, south, east, north = map(float, text.split(","))
    except ValueError:
        raise HTTPException(422, "bbox must be west,south,east,north") from None
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise HTTPException(422, "bbox must be west,south,east,north in degrees, with west <= east and south <= north")
    return [west, south, east, north]


def create_app(settings: Settings | None = None, geocoder_client: httpx.Client | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    contract = Contract(settings.contracts_dir)
    pool = create_pool(settings.database_url)
    geocoder = Geocoder(pool, settings.maps, geocoder_client)
    worker = PlaceNameWorker(pool, geocoder)

    @asynccontextmanager
    async def lifespan(app):
        pool.open()
        if settings.geocode_hazards:
            worker.start()
        yield
        if settings.geocode_hazards:
            worker.stop()
        geocoder.close()
        pool.close()

    # The interactive docs are off because every endpoint must need a token.
    app = FastAPI(title="Safemob backend", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.pool, app.state.worker = pool, worker
    can_upload = _allow(settings, "device")
    can_read = _allow(settings, "app", "mcp")
    can_report = _allow(settings, "mcp")

    def check(schema, body):
        problem = contract.problem(schema, body)
        if problem:
            raise HTTPException(422, problem)

    @app.post("/v1/observations:batch", dependencies=[can_upload])
    def upload(body=Depends(_json_body)):
        check("BatchEnvelope", body)
        try:
            for item in body.get("passes", []):
                parse_time(item["passed_at"])
            if "device_status" in body:
                parse_time(body["device_status"]["reported_at"])
        except (ValueError, OverflowError):
            raise HTTPException(422, "passed_at or reported_at is not a real date and time") from None
        with pool.connection() as conn:
            results, created = ingest(conn, contract, settings.merge, body)
        if created:
            worker.wake()
        return {"results": results}

    @app.get("/v1/hazards", dependencies=[can_read], response_class=GeoJSONResponse)
    def list_hazards(
        bbox: str | None = None,
        since: datetime | None = None,
        severity: str | None = None,
        status: str | None = None,
        reported: bool | None = None,
        limit: Annotated[int, Query(ge=1, le=5000)] = 1000,
        include: Literal["device_status"] | None = None,
    ):
        if since and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        area = _bbox(bbox)
        levels, statuses = _choices(severity, LEVELS, "severity"), _choices(status, STATUSES, "status")
        with pool.connection() as conn:
            result = queries.list_hazards(conn, area, since, levels, statuses, reported, limit)
            if include:
                result["device_status"] = queries.device_status(conn, settings.online_after_s)
        return GeoJSONResponse(result)

    @app.get("/v1/hazards/{hazard_id}", dependencies=[can_read], response_class=GeoJSONResponse)
    def get_hazard(hazard_id: UUID):
        with pool.connection() as conn:
            hazard = queries.get_hazard(conn, hazard_id)
        if hazard is None:
            raise HTTPException(404, "No such hazard")
        return GeoJSONResponse(hazard)

    @app.post("/v1/hazards/{hazard_id}/report", dependencies=[can_report])
    def submit_report(hazard_id: UUID, body=Depends(_json_body)):
        check("ReportInput", body)
        with pool.connection() as conn:
            report, is_new = queries.store_report(conn, hazard_id, body)
        if report is None:
            raise HTTPException(404, "No such hazard")
        if report["hazard_id"] != str(hazard_id):
            raise HTTPException(409, "This report_id belongs to another hazard")
        return JSONResponse(report, 201 if is_new else 200)

    @app.get("/v1/devices/{device_id}/status", dependencies=[can_read])
    def get_device_status(device_id: Annotated[str, Path(max_length=100, pattern="^[A-Za-z0-9._:-]+$")]):
        with pool.connection() as conn:
            found = queries.device_status(conn, settings.online_after_s, device_id)
        if not found:
            raise HTTPException(404, "No such device")
        return found[0]

    app.include_router(create_router(geocoder, [can_read]))
    return app
