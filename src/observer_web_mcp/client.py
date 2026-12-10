"""Thin async client for one Observer Web mount's JSON API.

Wraps the HTTP resources documented in `Observer.Web.Api`
(https://github.com/deployex/observer_web/blob/main/lib/web/api.ex) and specified in
https://github.com/deployex/observer_web/blob/main/guides/openapi.yaml.
"""

from __future__ import annotations

from typing import Any

import httpx

_MAX_ERROR_DETAIL = 300


class ObserverApiError(Exception):
    """A non-2xx response from the API, or a transport failure reaching it."""

    def __init__(self, message: str, *, status_code: int | None = None, host: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.host = host


class ObserverApiClient:
    """One Observer Web mount's JSON API, at `base_url`

    (e.g. "http://localhost:4000/observer/api")."""

    def __init__(
        self,
        base_url: str,
        *,
        auth_header_name: str | None = None,
        auth_header_value: str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ):
        self.base_url = base_url.rstrip("/")
        # `headers` covers pipelines that need more than one header (an identity proxy's
        # client id and secret, a gateway key plus a role header); the single auth header is
        # applied last, so it wins if both name the same header.
        headers = dict(headers or {})
        if auth_header_value:
            headers[auth_header_name or "Authorization"] = auth_header_value
        self._client = httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, path: str, params: dict[str, Any] | None = None) -> dict:
        params = {k: v for k, v in (params or {}).items() if v is not None}

        try:
            response = await self._client.get(path, params=params)
        except httpx.TransportError as exc:
            raise ObserverApiError(
                f"{self.base_url} is unreachable: {exc}", host=self.base_url
            ) from exc

        if response.status_code >= 400:
            raise ObserverApiError(
                _error_detail(response), status_code=response.status_code, host=self.base_url
            )

        if not response.content:
            return {}

        return response.json()

    # -- Discovery ------------------------------------------------------------

    async def get_index(self) -> dict:
        return await self._request("/")

    # -- Per-node resources -----------------------------------------------------

    async def get_system(self, node: str | None = None) -> dict:
        return await self._request("/system", {"node": node})

    async def get_processes(
        self, node: str | None = None, sort_by: str | None = None, limit: int | None = None
    ) -> dict:
        return await self._request("/processes", {"node": node, "sort_by": sort_by, "limit": limit})

    async def get_ets(
        self, node: str | None = None, sort_by: str | None = None, limit: int | None = None
    ) -> dict:
        return await self._request("/ets", {"node": node, "sort_by": sort_by, "limit": limit})

    async def get_mnesia(self, node: str | None = None, limit: int | None = None) -> dict:
        return await self._request("/mnesia", {"node": node, "limit": limit})

    async def get_network(self, node: str | None = None, limit: int | None = None) -> dict:
        return await self._request("/network", {"node": node, "limit": limit})

    async def get_logs(self, node: str | None = None) -> dict:
        return await self._request("/logs", {"node": node})

    async def get_logs_tail(
        self, file: str, node: str | None = None, max_bytes: int | None = None
    ) -> dict:
        return await self._request("/logs/tail", {"node": node, "file": file, "max_bytes": max_bytes})

    async def get_apps(self, node: str | None = None) -> dict:
        return await self._request("/apps", {"node": node})

    async def get_apps_tree(
        self,
        app: str,
        node: str | None = None,
        depth: int | None = None,
        limit: int | None = None,
    ) -> dict:
        return await self._request(
            "/apps/tree", {"node": node, "app": app, "depth": depth, "limit": limit}
        )

    # -- Resources with no `node` parameter: a single process, or cluster-wide --

    async def get_process(self, pid: str) -> dict:
        return await self._request("/process", {"pid": pid})

    async def get_metrics(self) -> dict:
        return await self._request("/metrics")

    async def get_metrics_data(
        self, node: str, key: str, from_minutes: int | None = None, order: str | None = None
    ) -> dict:
        return await self._request(
            "/metrics/data", {"node": node, "key": key, "from": from_minutes, "order": order}
        )

    async def get_crashdump(self) -> dict:
        return await self._request("/crashdump")


def _error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        detail = payload.get("error", response.text)
        if payload.get("reason"):
            detail = f"{detail}: {payload['reason']}"
    except (ValueError, AttributeError, TypeError):
        # A route the mount doesn't have answers with the host application's own error
        # page, which can be a large HTML document - keep only its start.
        detail = (response.text or response.reason_phrase)[:_MAX_ERROR_DETAIL]
    return f"{response.status_code}: {detail}"
