"""Manual end-to-end smoke test: a fake Observer Web API + a real MCP client over stdio.

Not part of the pytest suite - this exercises the actual stdio transport and tool
dispatch, which the mocked unit tests never touch. Run with:

    uv run python smoke_test.py
"""

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

SYSTEM_SNAPSHOT = {
    "node": "myphoenixapp@localhost",
    "info": {"otp_release": "27", "uptime": 12345},
    "limits": [],
    "allocators": [],
}


class FakeObserverApi(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer smoke-token":
            self._json(401, {"error": "unauthorized"})
            return

        # A second header, as a pipeline behind an identity proxy would require - only
        # OBSERVER_WEB_API_HEADERS can supply it.
        if self.headers.get("X-Smoke-Role") != "engineering":
            self._json(403, {"error": "forbidden"})
            return

        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        # Plug/Phoenix path_info drops empty segments, so a trailing slash from httpx's
        # base_url merging (base_url + "" => ".../observer/api/") routes identically to no
        # slash at all - matched here the same way, unlike this fake server's naive compare.
        path = parsed.path.rstrip("/") or "/"

        if path == "/observer/api":
            self._json(200, {"endpoints": ["system"], "nodes": ["myphoenixapp@localhost"]})
        elif path == "/observer/api/system" and query.get("node") == ["myphoenixapp@localhost"]:
            self._json(200, SYSTEM_SNAPSHOT)
        elif path == "/observer/api/system":
            self._json(404, {"error": "unknown node"})
        else:
            self._json(404, {"error": "unknown node"})

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


async def main() -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    http_server = HTTPServer(("127.0.0.1", 0), FakeObserverApi)
    port = http_server.server_address[1]
    thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    thread.start()

    env = {
        **os.environ,
        "OBSERVER_WEB_API_URL": f"http://127.0.0.1:{port}/observer/api",
        "OBSERVER_WEB_API_AUTH_HEADER": "Bearer smoke-token",
        "OBSERVER_WEB_API_HEADERS": json.dumps({"X-Smoke-Role": "engineering"}),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "observer_web_mcp.server"],
        env=env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            tool_names = sorted(tool.name for tool in tools.tools)
            print(f"tools ({len(tool_names)}): {tool_names}")
            assert "get_system" in tool_names
            assert "get_crashdump" in tool_names
            assert "load_crashdump" in tool_names
            assert len(tool_names) == 21, f"expected 21 tools, got {len(tool_names)}"

            result = await session.call_tool("get_index", {})
            assert not result.isError, result.content
            payload = json.loads(result.content[0].text)
            print("get_index ->", payload)
            assert payload["nodes"] == ["myphoenixapp@localhost"]

            result = await session.call_tool("get_system", {"node": "myphoenixapp@localhost"})
            assert not result.isError, result.content
            payload = json.loads(result.content[0].text)
            print("get_system ->", payload)
            assert payload["node"] == "myphoenixapp@localhost"

            result = await session.call_tool("get_system", {"node": "not-a-real-node"})
            assert result.isError
            print("get_system(not-a-real-node) error ->", result.content[0].text)

    http_server.shutdown()
    print("OK")


if __name__ == "__main__":
    asyncio.run(main())
