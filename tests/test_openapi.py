"""Keeps the tools in step with Observer Web's OpenAPI document.

`tests/openapi.yaml` is a copy of
https://github.com/deployex/observer_web/blob/main/guides/openapi.yaml. Replacing it with a
newer document makes these tests list what the server still has to catch up on: a path
without a tool, a tool without a path, or a query parameter a tool doesn't take or send.
"""

import inspect
import pathlib
import re

import httpx
import pytest
import yaml

from observer_web_mcp import server
from observer_web_mcp.client import ObserverApiClient

SPEC = yaml.safe_load(pathlib.Path(__file__).with_name("openapi.yaml").read_text())

# Query parameters whose tool argument has a different name, because the API's name is a
# Python keyword or says too little on its own.
ARGUMENT_NAMES = {"from": "from_minutes"}

# Operations whose tool is not named after the operationId.
TOOL_NAMES = {"postTrace": "trace_function", "postCrashdumpLoad": "load_crashdump"}

# The only operations that are not a GET. Anything else that shows up needs a decision here
# before it gets a tool: every other tool is read-only.
WRITE_OPERATIONS = {("post", "/trace"), ("post", "/crashdump/load")}


def tool_name(operation_id: str) -> str:
    """getAppsTree -> get_apps_tree"""
    if operation_id in TOOL_NAMES:
        return TOOL_NAMES[operation_id]
    return re.sub(r"(?<!^)(?=[A-Z])", "_", operation_id).lower()


def resolve(parameter: dict) -> dict:
    if "$ref" not in parameter:
        return parameter

    node = SPEC
    for part in parameter["$ref"].removeprefix("#/").split("/"):
        node = node[part]
    return node


def operations() -> dict[str, dict]:
    found = {}
    for path, item in SPEC["paths"].items():
        for method, operation in item.items():
            parameters = [resolve(p) for p in operation.get("parameters", [])]
            found[tool_name(operation["operationId"])] = {
                "path": path,
                "method": method.upper(),
                "query": {
                    p["name"]: p.get("required", False) for p in parameters if p["in"] == "query"
                },
            }
    return found


OPERATIONS = operations()


@pytest.fixture(autouse=True)
def reset_client():
    server._client = None
    yield
    server._client = None


async def registered_tools() -> set[str]:
    return {tool.name for tool in await server.mcp.list_tools()}


def test_the_only_operations_that_are_not_a_get_are_the_known_ones():
    writes = {
        (method, path)
        for path, item in SPEC["paths"].items()
        for method in item
        if method != "get"
    }

    assert writes == WRITE_OPERATIONS


async def test_every_operation_has_a_tool_and_every_tool_an_operation():
    assert await registered_tools() == set(OPERATIONS)


@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_a_tool_takes_exactly_the_query_parameters_of_its_operation(name):
    query = OPERATIONS[name]["query"]
    signature = inspect.signature(getattr(server, name))

    expected = {ARGUMENT_NAMES.get(param, param) for param in query}
    assert set(signature.parameters) == expected

    for param, required in query.items():
        argument = signature.parameters[ARGUMENT_NAMES.get(param, param)]
        has_default = argument.default is not inspect.Parameter.empty
        assert has_default != required, f"{name}({argument.name}) required-ness differs from the API"


@pytest.mark.parametrize("name", sorted(OPERATIONS))
async def test_a_tool_requests_its_operations_path_with_the_apis_parameter_names(name):
    operation = OPERATIONS[name]
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["method"] = request.method
        seen["params"] = set(request.url.params)
        return httpx.Response(200, json={})

    client = ObserverApiClient("http://placeholder/observer/api")
    client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(handler))
    server._client = client

    arguments = {ARGUMENT_NAMES.get(param, param): "1" for param in operation["query"]}
    await getattr(server, name)(**arguments)

    assert seen["path"].rstrip("/") == ("/observer/api" + operation["path"]).rstrip("/")
    assert seen["method"] == operation["method"]
    assert seen["params"] == set(operation["query"])
