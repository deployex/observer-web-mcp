import httpx
import pytest

from observer_web_mcp import server
from observer_web_mcp.client import ObserverApiClient


def client_returning(payload: dict) -> ObserverApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = ObserverApiClient("http://placeholder/observer/api")
    client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(handler))
    return client


@pytest.fixture(autouse=True)
def reset_client():
    server._client = None
    yield
    server._client = None


async def test_get_system_dispatches_through_the_configured_client():
    server._client = client_returning({"node": "app@host", "info": {"otp_release": "27"}})

    result = await server.get_system("app@host")

    assert result["node"] == "app@host"


async def test_get_logs_tail_forwards_its_arguments():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"tail": {"content": "..."}})

    client = ObserverApiClient("http://placeholder/observer/api")
    client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(handler))
    server._client = client

    await server.get_logs_tail("/var/log/my_app/my_app.log", node="app@host", max_bytes=1024)

    assert seen["params"] == {
        "node": "app@host",
        "file": "/var/log/my_app/my_app.log",
        "max_bytes": "1024",
    }


async def test_get_metrics_takes_no_node_argument():
    server._client = client_returning({"mode": "local", "services": []})

    result = await server.get_metrics()

    assert result == {"mode": "local", "services": []}


async def test_lazily_builds_the_client_once_from_environment(monkeypatch):
    monkeypatch.setenv("OBSERVER_WEB_API_URL", "http://10.0.1.11:4000/observer/api")
    monkeypatch.setenv("OBSERVER_WEB_API_AUTH_HEADER", "Bearer my-token")

    client = server._get_client()

    assert client.base_url == "http://10.0.1.11:4000/observer/api"
    assert server._get_client() is client


async def test_builds_the_client_with_the_extra_headers_from_environment(monkeypatch):
    monkeypatch.setenv(
        "OBSERVER_WEB_API_HEADERS",
        '{"CF-Access-Client-Id": "my-id", "CF-Access-Client-Secret": "my-secret"}',
    )

    client = server._get_client()

    assert client._client.headers["CF-Access-Client-Id"] == "my-id"
    assert client._client.headers["CF-Access-Client-Secret"] == "my-secret"


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_parse_headers_treats_an_unset_or_blank_value_as_no_headers(raw):
    assert server._parse_headers(raw) == {}


@pytest.mark.parametrize(
    "raw",
    [
        "not json secret-value",
        '["secret-value"]',
        '"secret-value"',
        '{"X-Count": 5, "X-Secret": "secret-value"}',
        '{"": "secret-value"}',
        '{"X-Nested": {"inner": "secret-value"}}',
    ],
)
def test_parse_headers_rejects_a_malformed_value_without_echoing_it(raw):
    with pytest.raises(ValueError) as excinfo:
        server._parse_headers(raw)

    assert "OBSERVER_WEB_API_HEADERS" in str(excinfo.value)
    assert "secret-value" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None
