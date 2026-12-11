"""MCP server wrapping Observer Web's JSON API.

Exposes every resource of `Observer.Web.Api`
(https://github.com/deployex/observer_web/blob/main/lib/web/api.ex) as an MCP tool, one to
one - process ranking and detail, ETS/Mnesia tables, network, logs, metrics, running
applications, their supervision trees and crash dumps for any node the API's host can see.
Every tool only reads, except two that are refused unless the credential's access allows
them: `trace_function`, which starts a bounded trace session, and `load_crashdump`, which
parses a crash dump on the API's host.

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
- OBSERVER_WEB_API_TIMEOUT (default "10.0"): per-request timeout, in seconds. `trace_function`
  waits for its session's own timeout plus ten seconds when that is longer.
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
    `nodes` is what every other tool's `node` argument accepts. `version` is the Observer Web
    release serving the mount (absent on older releases). `get_process` and `get_apps_tree`
    need a release that lists `process` under `endpoints`; on an older one they fail with a
    404."""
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
async def get_ets(
    node: str | None = None, sort_by: str | None = None, limit: int | None = None
) -> dict:
    """ETS tables on one node, with size, memory and owner metadata. Without `sort_by` and
    `limit` every table is returned in the node's own order, which can be thousands of rows.
    Pass `limit` (capped at 1000) to get only the largest, ranked by `sort_by`: "memory" (the
    default) or "size" (row count). `total` is always the number of tables on the node. An
    older Observer Web release ignores both arguments and returns every table."""
    return await _get_client().get_ets(node, sort_by, limit)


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
    `get_logs_tail`. An empty `handlers` list comes with a `hint`: the node logs somewhere
    else (usually stdout), so there is nothing to tail - not an error, and not worth
    retrying."""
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
    """Running OTP applications on one node, with description and version. An application's
    name is what `get_apps_tree` accepts as `app`."""
    return await _get_client().get_apps(node)


@mcp.tool()
async def get_apps_tree(
    app: str, node: str | None = None, depth: int | None = None, limit: int | None = None
) -> dict:
    """One running application's supervision tree: the application master, its supervisors
    and workers, plus the ports and processes each worker links to or monitors. `app` is a
    name from `get_apps`. `depth` is how many levels below the root are expanded (default 3,
    capped at 20) and `limit` how many children are listed per node (default 50, capped at
    1000); a node's `children_count` is always the real number, so a larger count than
    listed children means the tree was cut there. A node's `kind` is "application",
    "supervisor", "process", "port" or "reference"; for the first three its `id` is a pid
    `get_process` accepts."""
    return await _get_client().get_apps_tree(app, node, depth, limit)


# ---------------------------------------------------------------------------
# Resources with no `node` argument - a single process, or cluster-wide
# ---------------------------------------------------------------------------


@mcp.tool()
async def get_process(pid: str) -> dict:
    """One process in detail: names, status, message queue length, memory breakdown, and
    its relations (group leader, ancestors, links, monitors, monitored by). `pid` comes from
    `get_processes` or `get_apps_tree` and already identifies its node, so there is no
    `node` argument;
    "#PID<0.123.0>", "<0.123.0>" and "0.123.0" are all accepted. The process's state,
    dictionary and messages are never read or returned. A 404 means the process has exited
    or its node left the cluster - expected for short-lived processes."""
    return await _get_client().get_process(pid)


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
    "desc". An empty `points` list with a `hint` means the host application keeps no metric
    history (`data_retention_period` is not configured), so asking for a longer window won't
    help."""
    return await _get_client().get_metrics_data(node, key, from_minutes, order)


@mcp.tool()
async def get_crashdump() -> dict:
    """`erl_crash.dump` files found in the API's own host-allowlisted directories, newest
    first - unlike every other tool here, this never takes a `node` argument: dumps are only
    ever read from the host the API is mounted on, never fetched from a remote node.
    `configured: false` with an empty `dumps` list means no directory is configured, the
    feature's off state rather than an error; the `hint` says which setting turns it on.
    `loaded` says which dump is loaded or being loaded (`status` is "idle", "loading" or
    "loaded"); it is absent on an Observer Web release without the crash dump tools below."""
    return await _get_client().get_crashdump()


@mcp.tool()
async def load_crashdump(path: str, timeout_seconds: int | None = None) -> dict:
    """Parses one of the dumps `get_crashdump` lists, so the three tools below can read it.
    `path` is a dump's `path` exactly as listed, never a free path. One dump is loaded at a
    time on the API's host, shared with the dashboard's Crashdump page: loading another
    replaces it for everyone, so check `get_crashdump`'s `loaded` first and skip this when
    the dump you want is already there. Returns the dump's general information with
    `status: "loaded"`, or `status: "loading"` with a `percent` when the parser is still at
    work after `timeout_seconds` (default 30, at most 120) - then call this again with the
    same `path`, which waits for the load under way instead of starting another, or poll
    `get_crashdump` until `loaded.status` is "loaded". A 409 means another dump is being
    loaded. Needs the `:load_crashdump` access action; a read-only credential gets a 403 and
    can still read a dump someone else loaded."""
    return await _get_client().load_crashdump(path, timeout_seconds)


@mcp.tool()
async def get_crashdump_info() -> dict:
    """Why and when the node of the loaded dump crashed: `slogan` is the reason the VM gave,
    `created` the time, `node_name` the node, and `num_procs`, `num_ets`, `num_timers`,
    `num_atoms` and `mem_tot` (bytes) what it held - the counts are strings, as the dump has
    them. Start here: the slogan alone often names the cause (a memory allocation that
    failed, a full atom table, a kernel process that died). A 409 means no dump is loaded:
    its message says whether to call `load_crashdump` first or to wait for the dump that is
    being loaded. The same goes for the two tools below."""
    return await _get_client().get_crashdump_info()


@mcp.tool()
async def get_crashdump_processes(
    sort_by: str | None = None,
    limit: int | None = None,
    search: str | None = None,
) -> dict:
    """The processes of the loaded dump at the moment of the crash, ranked by `sort_by`:
    "memory" (default), "reductions" or "message_queue_len". For a node that ran out of
    memory, look at the top by memory and by message_queue_len: one process with a queue
    of millions is the usual finding. `limit` defaults to 50, at most 1000. `search` keeps
    the processes whose name or pid contains it, whatever the case; `total` counts every
    process of the dump and `matched` the ones `search` kept. A 409 means no dump is loaded."""
    return await _get_client().get_crashdump_processes(sort_by, limit, search)


@mcp.tool()
async def get_crashdump_process(pid: str) -> dict:
    """One process of the loaded dump, by a `pid` from `get_crashdump_processes`
    ("<0.123.0>"): what it was (state, current function, memory, links, monitors) and, when
    the credential has the `:inspect_state` access action, what it held (`int_state`, `dict`,
    `msg_q`, `last_calls`, `stack_dump`). That is production data - it can hold credentials
    and user records. Without `:inspect_state` those fields are left out and `state_hidden`
    is true. A 404 means the dump has no such process, a 409 that no dump is loaded."""
    return await _get_client().get_crashdump_process(pid)


# ---------------------------------------------------------------------------
# Tracing - `trace_function` is the only tool that acts on the observed system
# ---------------------------------------------------------------------------


@mcp.tool()
async def get_trace() -> dict:
    """Whether a trace session is running (`status` is "idle" or "running"), and the tools,
    match specs and limits `trace_function` accepts. The tracer holds one session at a time,
    shared with the dashboard's Tracing and Profiling pages, so check this before tracing
    when a "trace already running" error would be a surprise. Read-only. Needs an Observer
    Web release that lists `trace` under `get_index`'s `endpoints`."""
    return await _get_client().get_trace()


@mcp.tool()
async def get_trace_functions(module: str, node: str | None = None) -> dict:
    """The functions of one module loaded on a node, as "name/arity" strings - what
    `trace_function` accepts as `function` (the name) and `arity`. `module` is written as
    Elixir prints it: "MyApp.Worker" or ":lists". Read-only. A 404 means the node hasn't
    loaded that module."""
    return await _get_client().get_trace_functions(module, node)


@mcp.tool()
async def trace_function(
    module: str,
    function: str,
    node: str | None = None,
    arity: int | None = None,
    tool: str | None = None,
    max_messages: int | None = None,
    timeout_seconds: int | None = None,
    match_spec: str | None = None,
) -> dict:
    """Traces calls to one function on a live node and returns when the session ends. Unlike
    every other tool here this acts on the observed system: tracing adds overhead to every
    process on the node while it runs, and only one session can run at a time, so it also
    blocks a person using the dashboard's Tracing page. Use it for a specific question about a
    specific function, with small limits.

    The call blocks until `max_messages` trace events were seen or `timeout_seconds` passed
    (default 10, capped at 60); `ended_by` says which. `module` and `function` come from
    `get_trace_functions`; without `arity` every arity of the function is traced.

    `tool` picks what comes back:
    - "count" (default): how often each function was called (`calls`, `counts`).
    - "duration": calls and min/max/avg/total time in microseconds (`durations`). A call
      spends two events, entering and returning, so `max_messages=20` measures ten calls.
    - "display": one formatted line per event with the call's arguments (`messages`).
      `match_spec` adds "return_trace" (return values), "exception_trace" or "caller".
      Arguments and return values are production data and may hold credentials or personal
      data: prefer "count" or "duration", which never see an argument.

    `max_messages` defaults to 100 (capped at 1000) for "count" and "duration", and to 5
    (capped at 50) for "display". An `ended_by` of "timeout" with no calls means the function
    was not called in that window, not that tracing failed.

    Errors: 403 when the credential's access lacks `:start_trace`, or `:inspect_state` for
    "display" - the `reason` names it, and retrying won't help; 409 when another session is
    running - try again later; 404 for an unknown node, module or function."""
    return await _get_client().trace_function(
        module, function, node, arity, tool, max_messages, timeout_seconds, match_spec
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
