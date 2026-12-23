from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from .geocoder import Geocoder, GeocoderUnavailable


def create_router(geocoder: Geocoder, dependencies=()) -> APIRouter:
    router = APIRouter(prefix="/v1/maps", dependencies=list(dependencies))

    @router.get("/config")
    def config():
        return {"style_url": geocoder.settings.style_url, "attribution": geocoder.settings.attribution}

    @router.get("/reverse")
    def reverse(
        lat: Annotated[float, Query(ge=-90, le=90, allow_inf_nan=False)],
        lon: Annotated[float, Query(ge=-180, le=180, allow_inf_nan=False)],
    ):
        try:
            return geocoder.reverse(lat, lon)
        except GeocoderUnavailable as error:
            raise HTTPException(503, str(error), headers={"Retry-After": str(error.retry_after_s)}) from None

    return router
