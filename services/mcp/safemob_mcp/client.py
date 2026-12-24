"""Backend API client. This is the only way this service reaches hazard data."""

import re
import uuid
from typing import Any

import httpx2

DEVICE_ID = re.compile(r"[A-Za-z0-9._:-]{1,100}")


class BackendError(Exception):
    """Message is safe to show: it never contains the URL, a token or a response body."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class EndpointMissing(BackendError):
    """The backend is older than contract 1.2."""

    def __init__(self):
        super().__init__("the backend does not have the contract 1.2 endpoints yet (HTTP 404); update it", 404)


def _device_path(device_id: str) -> str:
    if not DEVICE_ID.fullmatch(device_id) or device_id in (".", ".."):
        raise BackendError("device_id may only contain letters, digits and . _ : -")
    return f"/v1/devices/{device_id}"


def hazard_uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise BackendError("hazard_id must be a UUID") from None


class BackendClient:
    def __init__(self, base_url: str, token: str, timeout_s: float = 15.0):
        self._http = httpx2.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout_s,
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx2.HTTPError as error:
            raise BackendError(f"backend unreachable ({type(error).__name__})") from None
        status = response.status_code
        if status not in (200, 201):
            reasons = {
                401: "backend rejected the token",
                403: "backend token lacks permission",
                404: "not found",
                422: "backend rejected the values",
            }
            raise BackendError(f"{reasons.get(status, 'backend error')} (HTTP {status})", status)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise BackendError("backend returned an unexpected response")
        return status, body

    async def list_hazards(
        self,
        *,
        bbox: str | None = None,
        since: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        reported: bool | None = None,
        limit: int = 1000,
        include_devices: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"bbox": bbox, "since": since, "severity": severity, "status": status, "limit": limit}
        if reported is not None:
            params["reported"] = "true" if reported else "false"
        if include_devices:
            params["include"] = "device_status"
        _, body = await self._request("GET", "/v1/hazards", params={k: v for k, v in params.items() if v is not None})
        if not isinstance(body.get("features"), list):
            raise BackendError("backend returned an unexpected response")
        return body

    async def get_hazard(self, hazard_id: str) -> dict[str, Any]:
        _, body = await self._request("GET", f"/v1/hazards/{hazard_uuid(hazard_id)}")
        return body

    async def submit_report(self, hazard_id: str, report: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Returns (created, stored report). created is False when this report_id already existed."""
        status, body = await self._request("POST", f"/v1/hazards/{hazard_uuid(hazard_id)}/report", json=report)
        return status == 201, body

    async def device_status(self, device_id: str) -> dict[str, Any]:
        _, body = await self._request("GET", f"{_device_path(device_id)}/status")
        return body

    # Contract 1.2

    async def _get(self, path: str, expect: str, **params: Any) -> dict[str, Any]:
        """expect is a key every valid answer has. A 404 on these fixed paths means an older backend."""
        values = {k: str(v).lower() if isinstance(v, bool) else v for k, v in params.items() if v is not None}
        try:
            _, body = await self._request("GET", path, params=values)
        except BackendError as error:
            if error.status == 404:
                raise EndpointMissing from None
            raise
        if expect not in body:
            raise BackendError("backend returned an unexpected response")
        return body

    async def list_devices(self) -> dict[str, Any]:
        return await self._get("/v1/devices", "devices")

    async def device_track(
        self, device_id: str, *, since: str | None = None, until: str | None = None, limit: int = 1000
    ) -> dict[str, Any]:
        params = {k: v for k, v in {"since": since, "until": until, "limit": limit}.items() if v is not None}
        _, body = await self._request("GET", f"{_device_path(device_id)}/track", params=params)
        if not isinstance(body.get("points"), list):
            raise BackendError("backend returned an unexpected response")
        return body

    async def stats(self, *, since: str | None = None, until: str | None = None, include_test: bool = False) -> dict[str, Any]:
        return await self._get("/v1/stats", "hazards", since=since, until=until, include_test=include_test)

    async def model_performance(
        self, *, since: str | None = None, until: str | None = None, device_id: str | None = None, include_test: bool = False
    ) -> dict[str, Any]:
        if device_id is not None:
            _device_path(device_id)
        return await self._get(
            "/v1/model/performance", "generated_at", since=since, until=until, device_id=device_id, include_test=include_test
        )

    async def list_summaries(self, *, limit: int = 20, before: str | None = None) -> dict[str, Any]:
        return await self._get("/v1/reports", "reports", limit=limit, before=before)

    async def submit_summary(self, report: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Returns (created, stored report). created is False when this report_id already existed."""
        try:
            status, body = await self._request("POST", "/v1/reports", json=report)
        except BackendError as error:
            if error.status in (404, 405):
                raise EndpointMissing from None
            raise
        return status == 201, body
