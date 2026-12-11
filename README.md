# observer-web-mcp

An MCP server that wraps [Observer Web](https://github.com/deployex/observer_web)'s
[JSON API](https://github.com/deployex/observer_web/blob/main/lib/web/api.ex), so an agent can
inspect a running cluster - processes, ETS/Mnesia tables, network, logs, metrics, applications,
their supervision trees and crash dumps - and trace a function for a bounded time, without the
dashboard.

## Why

The JSON API already exists for exactly this: it's a read-only snapshot of the same collectors
the dashboard pages render, aimed at automation and AI agents.
An agent talking to Claude Desktop, Claude Code, or any other MCP client is one more such
consumer - it just needs the HTTP calls turned into MCP tools instead of a script.

This wraps every resource in the API's
[OpenAPI document](https://github.com/deployex/observer_web/blob/main/guides/openapi.yaml) one
to one.
Unlike [DeployEx's Agent API](https://github.com/deployex/agent-api-mcp), there's no separate
fleet of hosts to fan a tool out across: a single Observer Web mount already sees every node
visible to it over distributed Erlang, and each tool's `node` argument picks among them.

## Prerequisites

- The JSON API mounted in the target application's router (`observer_api/2` from
  `Observer.Web.Router`), behind whatever pipeline carries that application's own
  authentication.
  See the
  [installation guide](https://github.com/deployex/observer_web/blob/main/guides/installation.md#machine-readable-json-api-opt-in).
- Whatever credential that pipeline expects, if any - the API carries no authentication of its
  own.
- Python 3.10+.

## Install and configure

```bash
uvx observer-web-mcp
```

or, from a local checkout:

```bash
uv run --directory /path/to/observer-web-mcp observer-web-mcp
```

Point an MCP client at it with its own config, for example Claude Code's `.mcp.json` or Claude
Desktop's `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "observer-web": {
      "command": "uvx",
      "args": ["observer-web-mcp"],
      "env": {
        "OBSERVER_WEB_API_URL": "http://10.0.1.11:4000/observer/api",
        "OBSERVER_WEB_API_AUTH_HEADER": "Bearer the-token-your-pipeline-expects"
      }
    }
  }
}
```

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `OBSERVER_WEB_API_URL` | No | `http://localhost:4000/observer/api` | The mount's base URL, including whatever path prefix the host application chose. |
| `OBSERVER_WEB_API_AUTH_HEADER` | No | - | The full value of the header the mount's auth pipeline expects, e.g. `Bearer <token>` or `Basic <base64>`. Omit it if the mount needs none, such as in local development. |
| `OBSERVER_WEB_API_AUTH_HEADER_NAME` | No | `Authorization` | Which header carries that value, for a pipeline that doesn't use `Authorization`. |
| `OBSERVER_WEB_API_HEADERS` | No | - | A JSON object of extra headers sent with every request, for a pipeline that needs more than one. Names and values must be strings. |
| `OBSERVER_WEB_API_TIMEOUT` | No | `10.0` | Per-request timeout, in seconds. `trace_function` waits for its session's timeout plus ten seconds when that is longer. |

`OBSERVER_WEB_API_AUTH_HEADER` is sent as-is rather than assumed to be a bearer token, because
the API itself carries no authentication: the installation guide has it mounted behind
"whatever pipeline carries your API authentication", which could be a bearer token, Basic Auth,
or a custom scheme entirely.

If the pipeline needs more than one header - an identity proxy's client id and secret, or a
gateway key plus a role header - put them all in `OBSERVER_WEB_API_HEADERS` as a JSON object:

```json
{
  "env": {
    "OBSERVER_WEB_API_URL": "https://my-app.example.com/observer/api",
    "OBSERVER_WEB_API_HEADERS": "{\"CF-Access-Client-Id\": \"<id>\", \"CF-Access-Client-Secret\": \"<secret>\"}"
  }
}
```

Both variables can be set together; if they name the same header, `OBSERVER_WEB_API_AUTH_HEADER`
wins.
A malformed `OBSERVER_WEB_API_HEADERS` fails the first tool call with an error that never
echoes the value.

## Tools

| Tool | JSON API resource | Takes `node`? |
|---|---|---|
| `get_index` | `GET /` | No |
| `get_system` | `GET /system` | Yes |
| `get_processes` | `GET /processes` | Yes |
| `get_process` | `GET /process` | No - a pid already identifies its node |
| `get_ets` | `GET /ets` | Yes |
| `get_mnesia` | `GET /mnesia` | Yes |
| `get_network` | `GET /network` | Yes |
| `get_logs` | `GET /logs` | Yes |
| `get_logs_tail` | `GET /logs/tail` | Yes |
| `get_apps` | `GET /apps` | Yes |
| `get_apps_tree` | `GET /apps/tree` | Yes |
| `get_metrics` | `GET /metrics` | No - lists across every service in the cluster |
| `get_metrics_data` | `GET /metrics/data` | No - its `node` argument is a `service` value from `get_metrics`, not a cluster node |
| `get_crashdump` | `GET /crashdump` | No - always the API's own host |
| `load_crashdump` | `POST /crashdump/load` | No - parsed on the API's own host |
| `get_crashdump_info` | `GET /crashdump/info` | No - the loaded dump |
| `get_crashdump_processes` | `GET /crashdump/processes` | No - the loaded dump |
| `get_crashdump_process` | `GET /crashdump/process` | No - the loaded dump |
| `get_trace` | `GET /trace` | No - the tracer runs on the API's own host |
| `get_trace_functions` | `GET /trace/functions` | Yes |
| `trace_function` | `POST /trace` | Yes |

A tool's docstring, visible to the MCP client, carries the same detail `Observer.Web.Api`'s own
module doc gives each resource.
The OpenAPI document remains the source of truth for the HTTP shape underneath.

`get_process`, `get_apps_tree` and the `sort_by`/`limit` arguments of `get_ets` need an
Observer Web release whose `get_index` lists `process` under `endpoints`.
Against an older release the two tools fail with a 404 and `get_ets` returns every table.

## Crash dumps

Reading a dump takes three steps, because the API parses one dump at a time:

1. `get_crashdump` lists the dumps on the API's host and says which one is loaded.
2. `load_crashdump` parses one of them, by its listed `path`. It waits for the parser up to
   `timeout_seconds` (default 30, at most 120); a dump that takes longer answers with
   `status: "loading"`. Calling it again with the same `path` keeps waiting for that load,
   and `get_crashdump` reports when it is done. Until then the three tools below answer
   with a 409 whose message says a dump is being loaded.
3. `get_crashdump_info` says why and when the node crashed, `get_crashdump_processes` ranks
   its processes, and `get_crashdump_process` returns one of them.

What an agent may do is decided by Observer Web, as for tracing:

- `load_crashdump` needs the `:load_crashdump` access action. With `:read_only` access it is
  refused with a 403; the three read tools still work on a dump someone else loaded, on the
  dashboard's Crashdump page or through this server.
- What a dumped process held - its internal state, dictionary, messages, last calls and
  stack - is only returned to a credential with `:inspect_state`. Without it
  `get_crashdump_process` leaves those fields out and sets `state_hidden`. A crash dump holds
  whatever the node had in memory, credentials and user records included.
- One dump is loaded at a time, shared with the dashboard: loading another replaces it for
  everyone looking at the page.

`load_crashdump` is a `POST`, so the same CSRF note as for `trace_function` below applies.
The four tools need an Observer Web release whose `get_crashdump` answers with a `loaded`
field; against an older release they fail with a 404.

## Tracing

`trace_function` is the one tool that acts on the observed system instead of reading it.
It starts a trace session on the node, waits until the session saw `max_messages` events or
`timeout_seconds` passed (at most 60), and returns the result.

Whether an agent may use it is decided by Observer Web, not by this server:

- The credential's access needs the `:start_trace` action. With `:read_only` access the
  tool is refused with a 403 and every other tool keeps working, so a read-only
  credential is how you give an agent this server without tracing.
- The `count` and `duration` tools never see a function's arguments.
  The `display` tool returns them, so it also needs `:inspect_state`.
- One session runs at a time, shared with the dashboard's Tracing and Profiling pages.
  A second request gets a 409 until the first ends.

`trace_function` is a `POST`, so the API has to be mounted where no CSRF token is expected.
Behind a pipeline with CSRF protection the read tools work and `trace_function` fails with
a 403 whose detail is the host's own error page, naming the CSRF check, where a
refusal by Observer Web names the missing access action.

The three trace tools need an Observer Web release whose `get_index` lists `trace` under
`endpoints`; against an older release they fail with a 404.

## What this does not do (yet)

- **No other write operations.** Apart from `trace_function` and `load_crashdump`, the JSON
  API is read-only: nothing here kills a process, sends a message or changes configuration.
- **No cross-node aggregation.** Each per-node tool still takes one `node` at a time, the same
  as the HTTP API.
  An agent wanting, say, every node's `/system` output calls `get_index` for the node list and
  then `get_system` once per node, rather than this server fanning that out itself.

## Development

```bash
uv sync --extra dev
uv run pytest
```

Tests mock the JSON API's HTTP responses with `httpx.MockTransport` - no real Observer Web
mount is needed to run them.

`tests/openapi.yaml` is a copy of Observer Web's
[OpenAPI document](https://github.com/deployex/observer_web/blob/main/guides/openapi.yaml),
and `tests/test_openapi.py` fails when the tools and that copy disagree: a path without a
tool, a tool without a path, or a query parameter a tool doesn't take or doesn't send.
When the API changes, replace the copy with the new document and the failing tests list
what this server still has to catch up on.

`smoke_test.py` is a separate, manual end-to-end check: it starts the real server over stdio, a
fake JSON API over plain HTTP, and a real MCP client, then calls `list_tools` and a few tools
through the actual transport - the part the mocked unit tests never exercise.
Run it with `uv run python smoke_test.py`.

## Releasing

Publishing to PyPI goes through `.github/workflows/publish.yml` via
[trusted publishing](https://docs.pypi.org/trusted-publishers/) - no API token is stored
anywhere, in GitHub or otherwise.

### One-time setup

1. Sign in at [pypi.org](https://pypi.org) and go to Account settings -> Publishing.
2. Add a publisher for `observer-web-mcp`, owner `deployex`, repository `observer-web-mcp`,
   workflow `publish.yml`, environment `pypi`.

### Every release

1. Bump `version` in `pyproject.toml` and merge that.
2. Create a GitHub Release from a tag matching the new version, e.g. `v0.1.0` (the **Releases**
   page on GitHub, or `gh release create v0.1.0 --generate-notes`).
3. Publishing the release triggers `publish.yml`, which builds the package and uploads it to
   PyPI through the trusted-publisher connection above - no manual `uv publish` step, no token
   to rotate.
