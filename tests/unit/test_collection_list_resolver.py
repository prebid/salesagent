"""Exercise governance wire shapes, cache separation and authenticated invalidation."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from adcp.webhook_auth import AdcpLegacyHmacStrategy
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp.client.client import CallToolResult
from pydantic import SecretStr

from src.core import collection_list_resolver as resolver
from src.core.config import get_settings
from src.core.exceptions import AdCPServiceUnavailableError
from src.core.schemas import CollectionListReference
from src.routes.collection_webhooks import router

URL = "https://gov.example/mcp"
PATH = "/webhooks/collection-list-changed"
SECRET = "dedicated-governance-test-secret-1234"


def reply(identifier, cursor=None):
    payload = {
        "list": {"list_id": "programs", "name": "Programs"},
        "collections": [{"name": "Show", "publisher_domain": "owner.example", "collection_id": identifier}],
        "cache_valid_until": (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
    }
    if cursor:
        payload["pagination"] = {"has_more": True, "cursor": cursor}
    return CallToolResult(content=[], structured_content=payload, meta=None)


@pytest.fixture
def remote(monkeypatch):
    resolver._cache.clear()
    resolver._events.clear()
    mock = AsyncMock(return_value=reply("classic"))
    monkeypatch.setattr(resolver, "call_mcp_tool", mock)
    monkeypatch.setattr(resolver, "request_signer_for_tenant", lambda **kwargs: None)
    yield mock
    resolver._cache.clear()
    resolver._events.clear()


async def fetch(tenant="one", **kwargs):
    ref = CollectionListReference(agent_url=URL, list_id="programs", **kwargs)
    return await resolver.resolve_collection_list(ref, tenant, "collection_list")


async def test_all_pages_scoped_cache_and_no_token_reuse(remote):
    remote.side_effect = [
        reply("retro", "page2"),
        reply("classic"),
        reply("other"),
        reply("private"),
        reply("private2"),
    ]
    assert await fetch() == {("owner.example", "classic"), ("owner.example", "retro")}
    assert remote.await_args.kwargs["arguments"]["pagination"] == {"cursor": "page2"}
    assert len(await fetch()) == 2
    assert await fetch("two") == {("owner.example", "other")}
    for token, identifier in [("a", "private"), ("b", "private2")]:
        assert await fetch(auth_token=token) == {("owner.example", identifier)}
        assert remote.await_args.kwargs["auth"] == {"type": "bearer", "credentials": token}
    assert len(await fetch()) == 2
    assert remote.await_count == 5


async def test_incomplete_exclusion_fails_closed(remote):
    remote.return_value = reply("retro", "cycle")
    with pytest.raises(AdCPServiceUnavailableError):
        await fetch()
    assert not resolver._cache


async def test_only_verified_fresh_webhook_invalidates_once(monkeypatch, remote):
    settings = get_settings().integrations
    monkeypatch.setattr(settings, "collection_list_agent_url", URL)
    monkeypatch.setattr(settings, "collection_list_webhook_secret", SecretStr(SECRET))
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    await fetch()
    body = json.dumps(
        {
            "event": "collection_list_changed",
            "idempotency_key": "event-1234567890123456",
            "list_id": "programs",
            "resolved_at": datetime.now(UTC).isoformat(),
            "signature": "body-is-not-authoritative",
        }
    ).encode()
    signer = AdcpLegacyHmacStrategy(secret=SECRET.encode(), key_id="gov")
    headers = signer.build_auth_headers(method="POST", url=PATH, body=body)
    assert client.post(PATH, content=body + b" ", headers=headers).status_code == 401
    assert client.post(PATH, content=body, headers={**headers, "X-AdCP-Timestamp": "1"}).status_code == 401
    await fetch()
    assert remote.await_count == 1
    assert client.post(PATH, content=body, headers=headers).status_code == 204
    await fetch()
    assert remote.await_count == 2
    assert client.post(PATH, content=body, headers=headers).status_code == 204
    await fetch()
    assert remote.await_count == 2


async def test_stalled_page_rejects_incomplete_list(monkeypatch, remote):
    async def read_page(**kwargs):
        if "pagination" not in kwargs["arguments"]:
            return reply("retro", "page2")
        await asyncio.sleep(5)
        return reply("classic")

    remote.side_effect = read_page
    monkeypatch.setattr(resolver, "_RESOLUTION_TIMEOUT_SECONDS", 0.1)
    with pytest.raises(AdCPServiceUnavailableError) as raised:
        await fetch()
    assert isinstance(raised.value.__cause__, TimeoutError)
    assert remote.await_count == 2
    assert not resolver._cache
