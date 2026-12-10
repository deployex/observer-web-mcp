"""MCP server wrapping Observer Web's read-only JSON API.

Exposes every resource of `Observer.Web.Api`
(https://github.com/deployex/observer_web/blob/main/lib/web/api.ex) as an MCP tool, one to
one - process ranking, ETS/Mnesia tables, network, logs, metrics, running applications and
crash dumps for any node the API's host can see.

Configuration is through environment variables, read once at startup:

- OBSERVER_WEB_API_URL (default "http://localhost:4000/observer/api"): the mount's base URL,
  including whatever path prefix the host application chose for `observer_api/2`.
- OBSERVER_WEB_API_AUTH_HEADER (optional): the full value of the header the mount's own auth
  pipeline expects, e.g. "Bearer <token>" or "Basic <base64>". The API carries no
  authentication of its own - it's mounted behind whatever pipeline the host application
  already uses - so this is sent as-is rather than assumed to be a bearer token.
- OBSERVER_WEB_API_AUTH_HEADER_NAME (default "Authorization"): which header carries that
  value, for a pipeline that doesn't use Authorization.
- OBSERVER_WEB_API_HEADERS (optional): a JSON object of extra headers sent with every
  request, e.g. '{"CF-Access-Client-Id": "...", "CF-Access-Client-Secret": "..."}', for a
  pipeline that needs more than one header. Names and values must be strings. If it names the
  same header as OBSERVER_WEB_API_AUTH_HEADER_NAME, the auth header wins.
- OBSERVER_WEB_API_TIMEOUT (default "10.0"): per-request timeout, in seconds.
"""

from __future__ import annotations

import json
import os

from mcp.server.fastmcp import FastMCP

from .client import ObserverApiClient

mcp = FastMCP("observer-web")

_client: ObserverApiClient | None = None


def _build_client() -> ObserverApiClient:
    url = os.environ.get("OBSERVER_WEB_API_URL", "http://localhost:4000/observer/api")
    timeout = float(os.environ.get("OBSERVER_WEB_API_TIMEOUT", "10.0"))
    return ObserverApiClient(
        url,
        auth_header_name=os.environ.get("OBSERVER_WEB_API_AUTH_HEADER_NAME"),
        auth_header_value=os.environ.get("OBSERVER_WEB_API_AUTH_HEADER"),
        headers=_parse_headers(os.environ.get("OBSERVER_WEB_API_HEADERS")),
        timeout=timeout,
    )


def _parse_headers(raw: str | None) -> dict[str, str]:
    """Parses OBSERVER_WEB_API_HEADERS. Errors never echo the value, since it holds secrets."""
    if not raw or not raw.strip():
        return {}

    try:
        headers = json.loads(raw)
    except ValueError:
        raise ValueError("OBSERVER_WEB_API_HEADERS is not valid JSON") from None

    if not isinstance(headers, dict):
        raise ValueError("OBSERVER_WEB_API_HEADERS must be a JSON object of header names to values")

    for name, value in headers.items():
        if not name or not isinstance(value, str):
            raise ValueError(
                "OBSERVER_WEB_API_HEADERS must map non-empty header names to string values"
            )

    return headers


def _get_client() -> ObserverApiClient:
    global _client
    if _client is None:
        _client = _build_client()
    return _client


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


@mcp.tool()
async def get_index() -> dict:
    """Available endpoints and every node currently visible in the cluster - a value from
    `nodes` is what every other tool's `node` argument accepts."""
    return await _get_client().get_index()


# ---------------------------------------------------------------------------
# Per-node resources - `node` defaults to the node the API is mounted on
# ---------------------------------------------------------------------------


@mcp.tool()
async def get_system(node: str | None = None) -> dict:
    """Runtime info, VM limits and allocator utilization for one node."""
    return await _get_client().get_system(node)


@mcp.tool()
async def get_processes(
    node: str | None = None, sort_by: str | None = None, limit: int | None = None
) -> dict:
    """etop-style process ranking for one node. `sort_by` is "reductions" (cumulative since
    process start, the default), "memory", or "message_queue_len". `limit` caps the rows
    returned (default 50, capped at 1000)."""
    return await _get_client().get_processes(node, sort_by, limit)


@mcp.tool()
async def get_ets(node: str | None = None) -> dict:
    """Every ETS table on one node, with size, memory and owner metadata."""
    return await _get_client().get_ets(node)


@mcp.tool()
async def get_mnesia(node: str | None = None, limit: int | None = None) -> dict:
    """Mnesia tables on one node, ranked by memory and bounded by `limit` (default 50,
    capped at 1000). `running: false` with an empty `tables` list when Mnesia isn't running
    on that node - a node without `:mnesia` in its release, not an error."""
    return await _get_client().get_mnesia(node, limit)


@mcp.tool()
async def get_network(node: str | None = None, limit: int | None = None) -> dict:
    """inet ports and NIF sockets on one node, with transfer counters. Ports are ranked by
    total transfer and sockets by total bytes, each independently bounded by `limit`
    (default 50, capped at 1000). A single sample, so the byte counts are cumulative since
    each port opened, not a rate."""
    return await _get_client().get_network(node, limit)


@mcp.tool()
async def get_logs(node: str | None = None) -> dict:
    """One node's file-backed `:logger` handlers. Handlers without a file
    (console/standard_io) are omitted. A handler's `file` is the exact value to pass to
    `get_logs_tail`."""
    return await _get_client().get_logs(node)


@mcp.tool()
async def get_logs_tail(file: str, node: str | None = None, max_bytes: int | None = None) -> dict:
    """The last chunk of one of a node's logger handler files. `file` must exactly match a
    `file` value from `get_logs` for that node - free-form paths are never accepted, so this
    can't read arbitrary files off the node. `max_bytes` defaults to 65536, capped at
    1048576 (1 MiB)."""
    return await _get_client().get_logs_tail(file, node, max_bytes)


@mcp.tool()
async def get_apps(node: str | None = None) -> dict:
    """Running OTP applications on one node, with description and version."""
    return await _get_client().get_apps(node)


# ---------------------------------------------------------------------------
# Cluster-wide resources - no `node` argument
# ---------------------------------------------------------------------------


@mcp.tool()
async def get_metrics() -> dict:
    """Every active service Telemetry is tracking, across the whole cluster, and the metric
    keys available for each - unlike every other tool here, this lists across all services
    in one call rather than taking a `node` argument. A `service` value here, together with
    one of its `keys`, is what `get_metrics_data` accepts. Under "broadcast" mode `services`
    is always empty: there's no queryable history, only live data over PubSub."""
    return await _get_client().get_metrics()


@mcp.tool()
async def get_metrics_data(
    node: str, key: str, from_minutes: int | None = None, order: str | None = None
) -> dict:
    """One service's time series for one metric key, both from `get_metrics` - `node` there
    is a `service` value, not one of the cluster's distributed node names. `from_minutes` is
    minutes of history (default 15, capped at 10080, a week). `order` is "asc" (default) or
    "desc"."""
    return await _get_client().get_metrics_data(node, key, from_minutes, order)


@mcp.tool()
async def get_crashdump() -> dict:
    """`erl_crash.dump` files found in the API's own host-allowlisted directories, newest
    first - unlike every other tool here, this never takes a `node` argument: dumps are only
    ever read from the host the API is mounted on, never fetched from a remote node.
    `configured: false` with an empty `dumps` list means no directory is configured, the
    feature's off state rather than an error."""
    return await _get_client().get_crashdump()


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
