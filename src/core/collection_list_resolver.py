"""Resolve buyer-managed collections through the signed, guarded MCP transport."""

import asyncio
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

from adcp.types.domains.collection.get_collection_list_response import GetCollectionListResponse
from pydantic import ValidationError

from src.core.exceptions import AdCPInvalidRequestError, AdCPNotFoundError, AdCPServiceUnavailableError
from src.core.helpers.adapter_helpers import request_signer_for_tenant
from src.core.helpers.mcp_tool_payload import extract_tool_payload
from src.core.schemas import CollectionListReference
from src.core.utils.mcp_client import call_mcp_tool

type Members = frozenset[tuple[str, str]]
_lock = Lock()
_cache: OrderedDict[tuple[str, str, str], tuple[datetime, Members]] = OrderedDict()
_events: OrderedDict[tuple[str, str, str], datetime] = OrderedDict()
_generation = 0
_RESOLUTION_TIMEOUT_SECONDS = 10


def invalidate_collection_list(url: str, list_id: str, event: str) -> None:
    """A verified event invalidates this agent's list across tenants, never pinned buys."""
    global _generation
    key = (url, list_id, event)
    now = datetime.now(UTC)
    with _lock:
        if key in _events and now < _events[key]:
            return
        _events[key] = now + timedelta(minutes=10)
        if len(_events) > 2048:
            _events.popitem(last=False)
        _generation += 1
        for cached in list(_cache):
            if cached[1:] == (url, list_id):
                del _cache[cached]


async def resolve_collection_list(ref: CollectionListReference, tenant_id: str, field: str) -> Members:
    """Give signing and all pages a single deadline while the booking transaction is open."""
    try:
        async with asyncio.timeout(_RESOLUTION_TIMEOUT_SECONDS):
            return await _resolve_collection_list(ref, tenant_id, field)
    except TimeoutError as exc:
        raise AdCPServiceUnavailableError(field=field) from exc


async def _resolve_collection_list(ref: CollectionListReference, tenant_id: str, field: str) -> Members:
    """Do not cache delegated access or accept a partial response as a complete exclusion."""
    url = str(ref.agent_url)
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username is not None or parsed.query or parsed.fragment:
        raise AdCPInvalidRequestError(field=field)
    key = (tenant_id, url, ref.list_id)
    now = datetime.now(UTC)
    with _lock:
        generation = _generation
        if not ref.auth_token and key in _cache and now < _cache[key][0]:
            return _cache[key][1]

    args: dict[str, Any] = {"list_id": ref.list_id, "resolve": True}
    auth = {"type": "bearer", "credentials": ref.auth_token} if ref.auth_token else None
    expires = now + timedelta(minutes=5)
    members: set[tuple[str, str]] = set()
    seen: set[str] = set()
    # Closing the thread-scoped signing session must not discard a pending booking or update.
    sign = await asyncio.to_thread(request_signer_for_tenant, tenant_id=tenant_id)
    for _ in range(10):
        result = await call_mcp_tool(
            agent_url=url,
            tool="get_collection_list",
            arguments=args,
            auth=auth,
            timeout=_RESOLUTION_TIMEOUT_SECONDS,
            max_attempts=1,
            sign=sign,
        )
        payload = extract_tool_payload(result)
        if result.is_error or payload.get("adcp_error"):
            if isinstance(payload.get("adcp_error"), dict) and payload["adcp_error"].get("code") in {
                "REFERENCE_NOT_FOUND",
                "LIST_NOT_FOUND",
            }:
                raise AdCPNotFoundError(field=field)
            raise AdCPServiceUnavailableError(field=field)
        try:
            page = GetCollectionListResponse.model_validate(payload)
        except ValidationError:
            raise AdCPServiceUnavailableError(field=field) from None
        if page.list.list_id != ref.list_id or page.collections is None:
            raise AdCPServiceUnavailableError(field=field)
        for item in page.collections:
            if not item.publisher_domain or not item.collection_id:
                raise AdCPServiceUnavailableError(field=field)
            members.add((item.publisher_domain, item.collection_id))
        expires = min(expires, page.cache_valid_until or now)
        if not page.pagination or not page.pagination.has_more:
            break
        cursor = page.pagination.cursor
        if not cursor or cursor in seen:
            raise AdCPServiceUnavailableError(field=field)
        seen.add(cursor)
        args = {**args, "pagination": {"cursor": cursor}}
    else:
        raise AdCPServiceUnavailableError(field=field)
    value = frozenset(members)
    with _lock:
        if not ref.auth_token and expires > now and generation == _generation:
            _cache[key] = (expires, value)
            if len(_cache) > 128:
                _cache.popitem(last=False)
    return value
