"""HTTP adapters for the existing MCP session fixture, without restating its frames."""

import json

import httpx2

from tests.e2e._stdlib_json_http import mcp_capabilities_post


def mcp_handshake_response(frame, *, discover_status: int = 200):
    """Delegate session and discovery frames to the repository's existing peer."""
    if frame["method"] == "tools/call":
        return None
    status, payload = mcp_capabilities_post(json.dumps(frame).encode(), {"get_products": {}})
    if frame["method"] == "server/discover":
        status = discover_status
    return httpx2.Response(status, json=payload) if payload is not None else httpx2.Response(status)


def mcp_tool_server(
    monkeypatch,
    tool_body,
    *,
    status: int = 200,
    discover_status: int = 200,
    headers: dict[str, str] | None = None,
    streaming: bool = False,
):
    """Serve one tool fixture through the SDK's real client and mock HTTP."""
    from tests.harness._base import BaseTestEnv
    from tests.harness.transport import E2EConfig

    async def streamed_body(data: bytes):
        yield data

    def respond(request):
        if request.method != "POST":
            return httpx2.Response(405)
        frame = json.loads(request.content)
        handshake = mcp_handshake_response(frame, discover_status=discover_status)
        if handshake is not None:
            return handshake
        if isinstance(tool_body, bytes):
            content = streamed_body(tool_body) if streaming else tool_body
            return httpx2.Response(status, content=content, headers=headers)
        body = {**tool_body, "id": frame["id"]}
        if streaming:
            return httpx2.Response(status, content=streamed_body(json.dumps(body).encode()), headers=headers)
        return httpx2.Response(status, json=body, headers=headers)

    real_client = httpx2.AsyncClient

    def client_factory(**kwargs):
        return real_client(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr("mcp.shared._httpx_utils.httpx2.AsyncClient", client_factory)
    return BaseTestEnv(e2e_config=E2EConfig(base_url="http://mcp-test", postgres_url="postgresql://unused/db"))
