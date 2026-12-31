"""Opt-in AdCP 3.x legacy HMAC registration for one governance agent."""

from adcp.types.domains.collection.collection_list_changed_webhook import CollectionListChangedWebhook
from fastapi import APIRouter, Request, Response
from pydantic import ValidationError

from src.core.collection_list_resolver import invalidate_collection_list
from src.core.config import get_settings
from src.services.webhook_verification import WebhookVerificationError, WebhookVerifier

router = APIRouter()


@router.post("/webhooks/collection-list-changed")
async def collection_list_changed(request: Request) -> Response:
    settings = get_settings().integrations
    url = settings.collection_list_agent_url
    secret = settings.collection_list_webhook_secret
    if not url or not secret or len(secret.get_secret_value()) < 32:
        return Response(status_code=404)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            return Response(status_code=413)
        body.extend(chunk)
    try:
        verified = WebhookVerifier(secret.get_secret_value()).verify_webhook(bytes(body), request.headers)
    except WebhookVerificationError:
        return Response(status_code=401)
    if not verified or verified.get("event") != "collection_list_changed":
        return Response(status_code=400)
    try:
        event = CollectionListChangedWebhook.model_validate(verified)
    except ValidationError:
        return Response(status_code=400)
    invalidate_collection_list(url, event.list_id, event.idempotency_key)
    return Response(status_code=204)
