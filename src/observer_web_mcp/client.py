"""Thin async client for one Observer Web mount's JSON API.

Wraps the HTTP resources documented in `Observer.Web.Api`
(https://github.com/deployex/observer_web/blob/main/lib/web/api.ex) and specified in
https://github.com/deployex/observer_web/blob/main/guides/openapi.yaml.
"""

from __future__ import annotations

from typing import Any

import httpx

_MAX_ERROR_DETAIL = 300

# A trace request blocks until its session ends, so it waits this much longer than the
# session's own timeout before giving up on the response.
_TRACE_TIMEOUT_MARGIN = 10.0
_DEFAULT_TRACE_TIMEOUT_SECONDS = 10
_MAX_TRACE_TIMEOUT_SECONDS = 60

# Loading a crash dump blocks until the parser is done or its own timeout passes, the same way.
_LOAD_TIMEOUT_MARGIN = 10.0
_DEFAULT_LOAD_TIMEOUT_SECONDS = 30
_MAX_LOAD_TIMEOUT_SECONDS = 120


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
        self._timeout = timeout
        # No connection is kept for the next request. A web server that answers with its own
        # error page (a CSRF rejection, an exception in the host's pipeline) closes the
        # connection afterwards without saying so, and a request reusing it fails. Tool calls
        # are seconds apart at best, so a new connection each time costs little.
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout,
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        method: str = "GET",
        timeout: float | None = None,
    ) -> dict:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        # Passing a timeout only when one is given keeps the client's own for every other call.
        options = {} if timeout is None else {"timeout": timeout}

        try:
            response = await self._client.request(method, path, params=params, **options)
        except httpx.TransportError as exc:
            # Some transport errors carry no message of their own (a dropped connection is a
            # bare ReadError), so the kind of error is always named.
            raise ObserverApiError(
                f"{self.base_url} is unreachable: {type(exc).__name__}: {exc}".rstrip(": "),
                host=self.base_url,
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

    async def load_crashdump(self, path: str, timeout_seconds: int | None = None) -> dict:
        # In the query string, as for a trace: it works whether or not the host's pipeline
        # parses a JSON body.
        return await self._request(
            "/crashdump/load",
            {"path": path, "timeout_seconds": timeout_seconds},
            method="POST",
            timeout=self._blocking_request_timeout(
                timeout_seconds,
                _DEFAULT_LOAD_TIMEOUT_SECONDS,
                _MAX_LOAD_TIMEOUT_SECONDS,
                _LOAD_TIMEOUT_MARGIN,
            ),
        )

    async def get_crashdump_info(self) -> dict:
        return await self._request("/crashdump/info")

    async def get_crashdump_processes(
        self,
        sort_by: str | None = None,
        limit: int | None = None,
        search: str | None = None,
    ) -> dict:
        return await self._request(
            "/crashdump/processes", {"sort_by": sort_by, "limit": limit, "search": search}
        )

    async def get_crashdump_process(self, pid: str) -> dict:
        return await self._request("/crashdump/process", {"pid": pid})

    # -- Tracing ----------------------------------------------------------------

    async def get_trace(self) -> dict:
        return await self._request("/trace")

    async def get_trace_functions(self, module: str, node: str | None = None) -> dict:
        return await self._request("/trace/functions", {"node": node, "module": module})

    async def trace_function(
        self,
        module: str,
        function: str,
        node: str | None = None,
        arity: int | None = None,
        tool: str | None = None,
        max_messages: int | None = None,
        timeout_seconds: int | None = None,
        match_spec: str | None = None,
    ) -> dict:
        # Parameters go in the query string: the API reads a JSON body only when the host's
        # pipeline parses one, and the query string works on every mount.
        return await self._request(
            "/trace",
            {
                "node": node,
                "module": module,
                "function": function,
                "arity": arity,
                "tool": tool,
                "max_messages": max_messages,
                "timeout_seconds": timeout_seconds,
                "match_spec": match_spec,
            },
            method="POST",
            timeout=self._trace_request_timeout(timeout_seconds),
        )

    def _trace_request_timeout(self, timeout_seconds: int | None) -> float:
        return self._blocking_request_timeout(
            timeout_seconds,
            _DEFAULT_TRACE_TIMEOUT_SECONDS,
            _MAX_TRACE_TIMEOUT_SECONDS,
            _TRACE_TIMEOUT_MARGIN,
        )

    def _blocking_request_timeout(
        self, timeout_seconds: int | None, default: int, maximum: int, margin: float
    ) -> float:
        """How long to wait for the response of a request that blocks on the API's side: its
        own timeout, as the API will bound it, plus a margin - or the configured timeout when
        that is longer."""
        try:
            seconds = int(timeout_seconds) if timeout_seconds is not None else 0
        except (TypeError, ValueError):
            seconds = 0

        if seconds <= 0:
            seconds = default

        seconds = min(seconds, maximum)
        return max(self._timeout, seconds + margin)


def _error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        detail = payload.get("error", response.text)
        if payload.get("reason"):
            detail = f"{detail}: {payload['reason']}"
        # A hint says what to do next, e.g. to wait for the dump that is being loaded
        # instead of loading one.
        if payload.get("hint"):
            detail = f"{detail} ({payload['hint']})"
    except (ValueError, AttributeError, TypeError):
        # A route the mount doesn't have answers with the host application's own error
        # page, which can be a large HTML document - keep only its start.
        detail = (response.text or response.reason_phrase)[:_MAX_ERROR_DETAIL]
    return f"{response.status_code}: {detail}"
