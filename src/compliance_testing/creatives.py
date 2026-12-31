"""``seed_creative``, written through the creative sync service ``sync_creatives`` uses.

Spec: comply-test-controller.mdx § seed_creative ("Creates a creative fixture at a specific
lifecycle status ... without round-tripping ``sync_creatives`` first") and § "Seeding
semantics and ordering": the fixture is the ``sync-creatives-request.json`` creative-item
shape. The creative is uploaded through :func:`src.core.tools.creatives.sync_creatives`, the
service behind the tool, so it is validated against its format and stored exactly as a
buyer's upload is; the fixture's ``status`` is then applied, which is the one thing the
seed may do that a buyer's sync may not.

KNOWN CEILINGS:

- A fixture with no ``assets`` gets the 300x250 reference image creative
  (:data:`_DEFAULT_IMAGE`) when its ``format_kind`` is ``image`` or absent, and is refused
  as ``INVALID_PARAMS`` for any other kind: this seller has no default manifest for those.
- Seeded creatives stay in the caller's library after the storyboard that seeded them;
  ``SeedScopes`` retires seeded products and media buys only.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from adcp.server import TestControllerError
from adcp.types import AccountReferenceById, CreativeStatus
from pydantic import ValidationError

from src.compliance_testing.seeding import SeedOutcome, refuse_divergence
from src.core.creative_agent_registry import PUBLIC_DEFAULT_AGENT_URL
from src.core.database.repositories.uow import CreativeUoW
from src.core.resolved_identity import AccountIdentity
from src.core.schemas.creative import SyncCreativesRequest
from src.core.tools.creatives import sync_creatives

#: The creative a fixture without assets gets ("Sellers MAY fill in defaults for omitted
#: fields"): the reference 300x250 image the storyboard tenant's default product sells.
_DEFAULT_IMAGE: dict[str, Any] = {
    "format_id": {"agent_url": PUBLIC_DEFAULT_AGENT_URL, "id": "display_300x250_image"},
    "assets": {
        "banner_image": {
            "asset_type": "image",
            "url": "https://test-assets.adcontextprotocol.org/acme-outdoor/hero-master.jpg",
            "width": 300,
            "height": 250,
        },
        "click_url": {"asset_type": "url", "url": "https://acmeoutdoor.example/"},
    },
}

#: Fixture fields the seed consumes itself rather than handing to the sync.
_SEED_ONLY = frozenset({"status"})


def _status(fixture: Mapping[str, Any], creative_id: str) -> CreativeStatus | None:
    raw = fixture.get("status")
    if raw is None:
        return None
    try:
        return CreativeStatus(str(raw))
    except ValueError as exc:
        raise TestControllerError("INVALID_PARAMS", f"creative {creative_id!r}: unknown status {raw!r}") from exc


def _upload(creative_id: str, fixture: Mapping[str, Any]) -> dict[str, Any]:
    """The ``sync_creatives`` creative item for *fixture*, with the default manifest when it carries none."""
    item: dict[str, Any] = {k: v for k, v in fixture.items() if k not in _SEED_ONLY}
    if not item.get("assets"):
        if (
            item.get("format_kind", "image") != "image"
            or item.get("format_id", _DEFAULT_IMAGE["format_id"]) != _DEFAULT_IMAGE["format_id"]
        ):
            raise TestControllerError(
                "INVALID_PARAMS",
                f"creative {creative_id!r}: a {item.get('format_id') or item.get('format_kind')!r} fixture needs assets; "
                "only an image fixture gets a default manifest",
            )
        item.pop("format_kind", None)
        item = {**_DEFAULT_IMAGE, **item}
    return {"name": creative_id, **item, "creative_id": creative_id}


def _sync(identity: AccountIdentity, upload: dict[str, Any], *, dry_run: bool, fixed_status: bool = False) -> Any:
    """The ``sync_creatives`` result for *upload*, as the service reports it for this caller.

    With *fixed_status* the sync routes as an auto-approving tenant, so no reviewer is
    queued that could later overwrite the status the fixture sets.
    """
    creative_id = upload["creative_id"]
    try:
        req = SyncCreativesRequest.model_validate(
            {
                "account": AccountReferenceById(account_id=identity.account.account_id),
                "creatives": [upload],
                "idempotency_key": f"seed-creative-{uuid.uuid4()}",
                "dry_run": dry_run,
            }
        )
    except ValidationError as exc:
        raise TestControllerError("INVALID_PARAMS", f"creative {creative_id!r}: {exc.errors()[0]['msg']}") from exc
    tenant = identity.tenant.model_copy(update={"approval_mode": "auto-approve"}) if fixed_status else identity.tenant
    result = sync_creatives(
        req, identity=identity, principal_id=identity.principal.principal_id, tenant=tenant
    ).creatives[0]
    if result.errors:
        raise TestControllerError("INVALID_PARAMS", f"creative {creative_id!r} was refused: {result.errors[0].message}")
    return result


def seed_creative(identity: AccountIdentity, creative_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Upload *creative_id* through the sync service and set the fixture's status, or confirm an equivalent one.

    A re-seed is compared the way ``sync_creatives`` compares a resync: a dry-run sync of
    the fixture reports ``unchanged`` for an equivalent one and ``updated``, with the
    changed fields, for a diverging one, which is ``INVALID_PARAMS``. The status, which a
    sync does not set, is compared on its own.
    """
    principal_id = identity.principal.principal_id
    status = _status(fixture, creative_id)
    upload = _upload(creative_id, fixture)
    with CreativeUoW(identity.tenant_id) as uow:
        assert uow.creatives is not None
        existing = uow.creatives.get_by_id(creative_id, principal_id)
        stored_status = existing.status if existing is not None else None
    if existing is not None:
        resync = _sync(identity, upload, dry_run=True)
        fields = [] if resync.action == "unchanged" else sorted(str(c) for c in resync.changes or ()) or ["content"]
        if status is not None and stored_status != status.value:
            fields.append("status")
        refuse_divergence("creative", creative_id, fields)
        return SeedOutcome(created=False, message=f"creative {creative_id!r} already seeded")
    _sync(identity, upload, dry_run=False, fixed_status=status is not None)
    if status is not None:
        with CreativeUoW(identity.tenant_id) as uow:
            assert uow.creatives is not None
            created = uow.creatives.get_by_id(creative_id, principal_id)
            assert created is not None
            created.status = status.value
    return SeedOutcome(created=True, message=f"creative {creative_id!r} seeded")
