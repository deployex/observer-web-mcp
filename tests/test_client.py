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
