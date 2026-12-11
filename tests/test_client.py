import asyncio

import httpx
import pytest

from observer_web_mcp.client import ObserverApiClient, ObserverApiError


def make_client(handler, **kwargs) -> ObserverApiClient:
    client = ObserverApiClient("http://localhost:4000/observer/api", **kwargs)
    client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(handler))
    return client


async def test_get_system_sends_the_node_query_param():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"node": "app@host", "info": {}})

    client = make_client(handler)

    result = await client.get_system("app@host")

    assert result == {"node": "app@host", "info": {}}
    assert seen["path"] == "/observer/api/system"
    assert seen["params"] == {"node": "app@host"}


async def test_absent_optional_params_are_not_sent():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"node": "app@host", "tables": []})

    client = make_client(handler)

    await client.get_mnesia()

    assert seen["params"] == {}


async def test_a_403_raises_observer_api_error_with_the_documented_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "forbidden"})

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_ets()

    assert excinfo.value.status_code == 403
    assert "forbidden" in str(excinfo.value)


async def test_a_502_includes_the_reason_field_when_present():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            502, json={"error": "could not read node", "reason": "{:badrpc, :nodedown}"}
        )

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_apps("gone@host")

    assert excinfo.value.status_code == 502
    assert "could not read node" in str(excinfo.value)
    assert "nodedown" in str(excinfo.value)


async def test_a_non_json_error_body_falls_back_to_the_response_text():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="service unavailable")

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_index()

    assert excinfo.value.status_code == 503
    assert "service unavailable" in str(excinfo.value)


async def test_a_long_non_json_error_body_is_cut_short():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="<html>" + "x" * 5000)

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_process("0.123.0")

    assert excinfo.value.status_code == 404
    assert str(excinfo.value).startswith("404: <html>")
    assert len(str(excinfo.value)) < 400


async def test_trace_function_posts_its_parameters_in_the_query_string():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        seen["body"] = request.content
        return httpx.Response(200, json={"ended_by": "max_messages", "calls": 3})

    client = make_client(handler)

    result = await client.trace_function(
        "MyApp.Worker", "handle_call", node="app@host", arity=3, tool="duration", max_messages=6
    )

    assert result == {"ended_by": "max_messages", "calls": 3}
    assert seen["method"] == "POST"
    assert seen["path"] == "/observer/api/trace"
    assert seen["body"] == b""
    assert seen["params"] == {
        "node": "app@host",
        "module": "MyApp.Worker",
        "function": "handle_call",
        "arity": "3",
        "tool": "duration",
        "max_messages": "6",
    }


@pytest.mark.parametrize(
    ("client_timeout", "timeout_seconds", "expected"),
    [
        (10.0, None, 20.0),  # the API's default session timeout, plus the margin
        (10.0, 30, 40.0),
        (10.0, 600, 70.0),  # the API caps a session at 60 seconds
        (10.0, 0, 20.0),  # invalid values fall back to the API's default
        (10.0, "abc", 20.0),
        (120.0, 5, 120.0),  # a longer configured timeout is kept
    ],
)
def test_a_trace_waits_for_its_session_timeout_plus_a_margin(
    client_timeout, timeout_seconds, expected
):
    client = ObserverApiClient("http://localhost:4000/observer/api", timeout=client_timeout)

    assert client._trace_request_timeout(timeout_seconds) == expected


async def test_trace_function_overrides_the_request_timeout_and_other_calls_do_not():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.method] = request.extensions["timeout"]["read"]
        return httpx.Response(200, json={})

    client = ObserverApiClient("http://localhost:4000/observer/api", timeout=7.0)
    client._client = httpx.AsyncClient(
        base_url=client.base_url, timeout=7.0, transport=httpx.MockTransport(handler)
    )

    await client.trace_function("MyApp.Worker", "run", timeout_seconds=30)
    await client.get_trace()

    assert seen["POST"] == 40.0
    assert seen["GET"] == 7.0


async def test_load_crashdump_posts_its_path_in_the_query_string():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        seen["body"] = request.content
        return httpx.Response(200, json={"status": "loaded", "slogan": "Kernel pid terminated"})

    client = make_client(handler)

    result = await client.load_crashdump("/var/lib/app/crash_dumps/app-1.dump")

    assert result == {"status": "loaded", "slogan": "Kernel pid terminated"}
    assert seen["method"] == "POST"
    assert seen["path"] == "/observer/api/crashdump/load"
    assert seen["body"] == b""
    assert seen["params"] == {"path": "/var/lib/app/crash_dumps/app-1.dump"}


async def test_load_crashdump_returns_a_dump_that_is_still_loading():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json={"status": "loading", "percent": 40})

    client = make_client(handler)

    assert await client.load_crashdump("/dumps/app-1.dump") == {"status": "loading", "percent": 40}


@pytest.mark.parametrize(
    ("timeout_seconds", "expected"),
    [(None, 40.0), (60, 70.0), (500, 130.0), ("nope", 40.0), (0, 40.0)],
)
async def test_load_crashdump_waits_for_the_parser_plus_a_margin(timeout_seconds, expected):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["timeout"] = request.extensions["timeout"]["read"]
        return httpx.Response(200, json={})

    client = ObserverApiClient("http://localhost:4000/observer/api", timeout=7.0)
    client._client = httpx.AsyncClient(
        base_url=client.base_url, timeout=7.0, transport=httpx.MockTransport(handler)
    )

    await client.load_crashdump("/dumps/app-1.dump", timeout_seconds=timeout_seconds)

    assert seen["timeout"] == expected


async def test_the_crashdump_read_tools_send_their_parameters():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={})

    client = make_client(handler)

    await client.get_crashdump_info()
    await client.get_crashdump_processes(sort_by="message_queue_len", limit=5, search="worker")
    await client.get_crashdump_process("<0.42.0>")

    assert seen == [
        ("GET", "/observer/api/crashdump/info", {}),
        (
            "GET",
            "/observer/api/crashdump/processes",
            {"sort_by": "message_queue_len", "limit": "5", "search": "worker"},
        ),
        ("GET", "/observer/api/crashdump/process", {"pid": "<0.42.0>"}),
    ]


async def test_a_409_without_a_loaded_dump_keeps_its_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": "no dump loaded", "hint": "load one"})

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_crashdump_info()

    assert excinfo.value.status_code == 409
    assert "no dump loaded" in str(excinfo.value)
    assert "load one" in str(excinfo.value)


async def test_a_409_while_a_dump_is_being_loaded_says_to_wait():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "error": "no dump loaded",
                "loaded": {"status": "loading", "path": "/dumps/app-1.dump", "percent": 40},
                "hint": "A dump is being loaded. POST /crashdump/load with the same path waits.",
            },
        )

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_crashdump_processes()

    assert "A dump is being loaded" in str(excinfo.value)


async def test_a_409_from_a_running_session_keeps_its_reason():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409, json={"error": "trace already running", "reason": "one session at a time"}
        )

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.trace_function("MyApp.Worker", "run")

    assert excinfo.value.status_code == 409
    assert "trace already running" in str(excinfo.value)
    assert "one session at a time" in str(excinfo.value)


async def test_a_transport_failure_raises_observer_api_error_naming_the_host():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_index()

    assert "localhost:4000" in str(excinfo.value)
    assert excinfo.value.host == "http://localhost:4000/observer/api"


async def test_a_response_with_no_body_returns_an_empty_dict():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    client = make_client(handler)

    result = await client.get_crashdump()

    assert result == {}


async def test_the_configured_auth_header_is_sent():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={})

    client = ObserverApiClient(
        "http://localhost:4000/observer/api", auth_header_value="Bearer my-token"
    )
    client._client = httpx.AsyncClient(
        base_url=client.base_url,
        headers={"Authorization": "Bearer my-token"},
        transport=httpx.MockTransport(handler),
    )

    await client.get_index()

    assert seen["authorization"] == "Bearer my-token"


async def test_a_custom_auth_header_name_is_honoured():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["x-api-key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json={})

    client = ObserverApiClient(
        "http://localhost:4000/observer/api",
        auth_header_name="X-Api-Key",
        auth_header_value="secret",
    )
    client._client = httpx.AsyncClient(
        base_url=client.base_url,
        headers={"X-Api-Key": "secret"},
        transport=httpx.MockTransport(handler),
    )

    await client.get_index()

    assert seen["x-api-key"] == "secret"


async def test_extra_headers_are_sent_with_every_request():
    client = ObserverApiClient(
        "http://localhost:4000/observer/api",
        headers={"CF-Access-Client-Id": "my-id", "CF-Access-Client-Secret": "my-secret"},
    )

    assert client._client.headers["CF-Access-Client-Id"] == "my-id"
    assert client._client.headers["CF-Access-Client-Secret"] == "my-secret"
    assert "Authorization" not in client._client.headers


async def test_extra_headers_and_the_auth_header_are_combined():
    client = ObserverApiClient(
        "http://localhost:4000/observer/api",
        auth_header_value="Bearer my-token",
        headers={"X-Role": "engineering"},
    )

    assert client._client.headers["Authorization"] == "Bearer my-token"
    assert client._client.headers["X-Role"] == "engineering"


async def test_the_auth_header_wins_over_an_extra_header_of_the_same_name():
    client = ObserverApiClient(
        "http://localhost:4000/observer/api",
        auth_header_name="X-Api-Key",
        auth_header_value="from-auth-header",
        headers={"X-Api-Key": "from-extra-headers"},
    )

    assert client._client.headers["X-Api-Key"] == "from-auth-header"


async def _serve(handler):
    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    return server, f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/observer/api"


async def test_a_request_after_an_error_page_does_not_reuse_the_closed_connection():
    """A host's own error page (a CSRF rejection, a crash in its pipeline) is followed by the
    server closing the connection without a `Connection: close` header."""
    connections = 0

    async def handler(reader, writer):
        nonlocal connections
        connections += 1
        try:
            while True:
                request_line = await reader.readline()
                if not request_line:
                    break
                while (await reader.readline()) not in (b"\r\n", b""):
                    pass

                if request_line.startswith(b"POST"):
                    body = b"<html>error page</html>"
                    writer.write(
                        b"HTTP/1.1 403 Forbidden\r\ncontent-type: text/html\r\n"
                        + f"content-length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                    await writer.drain()
                    break

                body = b'{"status": "idle"}'
                writer.write(
                    b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                    + f"content-length: {len(body)}\r\n\r\n".encode()
                    + body
                )
                await writer.drain()
        finally:
            writer.close()

    server, url = await _serve(handler)
    client = ObserverApiClient(url)

    try:
        for _ in range(5):
            with pytest.raises(ObserverApiError) as excinfo:
                await client.trace_function("MyApp.Worker", "run")

            assert excinfo.value.status_code == 403
            assert await client.get_trace() == {"status": "idle"}

        assert connections == 10
    finally:
        await client.aclose()
        server.close()
        await server.wait_closed()


async def test_a_transport_error_without_a_message_still_names_what_happened():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("")

    client = make_client(handler)

    with pytest.raises(ObserverApiError) as excinfo:
        await client.get_index()

    assert str(excinfo.value) == "http://localhost:4000/observer/api is unreachable: ReadError"
