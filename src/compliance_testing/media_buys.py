"""``seed_media_buy`` and ``force_media_buy_purge``, written through ``MediaBuyUoW``.

Spec: comply-test-controller.mdx § seed_media_buy ("Creates a media buy fixture at a
specified lifecycle state, bypassing the ``create_media_buy`` flow"), § force_media_buy_purge,
and § "Seeding semantics and ordering". The fixture is a ``core/media-buy.json`` shape.

A seeded buy is stored as ``create_media_buy`` stores one: a ``media_buys`` row whose
``raw_request`` is the fixture, and one ``media_packages`` row per package carrying the
``package_config`` keys ``get_media_buys`` reads. No adapter is called: the buy exists only
in this seller's records, which is what "bypassing the create_media_buy flow" asks for.

KNOWN CEILINGS:

- A buy whose fixture omits ``start_time`` / ``end_time`` runs from the seed instant for
  :data:`_DEFAULT_FLIGHT`.
- A package that names no product is priced at :data:`_DEFAULT_TERMS`; one on an auction
  option has no agreed rate, which ``get_media_buy_delivery`` does not yet derive (#2229).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from adcp.server import TestControllerError
from adcp.types import AccountReferenceById

from src.compliance_testing.accounts import fixture_account, sandbox_account
from src.compliance_testing.seeding import SeedOutcome, refuse_divergence
from src.core.database.models import MediaBuy, PersistedMediaBuyStatus
from src.core.database.repositories.media_buy import MediaBuyRepository
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.format_resolver import booked_contract_record
from src.core.helpers.pricing_helpers import pricing_info_for, select_pricing_option
from src.core.resolved_identity import AccountIdentity, ResolvedIdentity

#: The flight a fixture without dates gets ("Sellers MAY fill in defaults for omitted fields").
_DEFAULT_FLIGHT = timedelta(days=30)
#: The terms a fixture package that names no product is recorded at: a fixed CPM at rate 0.
_DEFAULT_TERMS: dict[str, Any] = {"pricing_model": "cpm", "rate": 0.0, "is_fixed": True}


def _money(value: Any, where: str) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise TestControllerError("INVALID_PARAMS", f"{where} is not a number: {value!r}") from exc


def _instant(value: Any, where: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise TestControllerError("INVALID_PARAMS", f"{where} is not an ISO 8601 date-time: {value!r}") from exc
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _assignments(package_id: str, package: Mapping[str, Any]) -> list[tuple[str, str, int, tuple[str, ...]]]:
    """``(package_id, creative_id, weight, placement_ids)`` for each creative a fixture package assigns.

    ``core/package.json`` ``creative_assignments[]`` carries ``weight`` and ``placement_ids``;
    a bare ``creative_ids`` entry takes the repository defaults (weight 100, every placement).
    """
    named = []
    for item in package.get("creative_assignments") or []:
        if not isinstance(item, Mapping) or not item.get("creative_id"):
            raise TestControllerError("INVALID_PARAMS", "creative_assignments requires a creative_id on each entry")
        weight = item.get("weight", 100)
        if type(weight) is not int or weight < 0:
            raise TestControllerError("INVALID_PARAMS", "creative_assignments.weight must be a non-negative integer")
        named.append((package_id, str(item["creative_id"]), weight, tuple(item.get("placement_ids") or ())))
    return named + [(package_id, str(c), 100, ()) for c in package.get("creative_ids") or []]


def _status(fixture: Mapping[str, Any], media_buy_id: str) -> PersistedMediaBuyStatus:
    raw = str(fixture.get("status") or "active")
    status = PersistedMediaBuyStatus.parse_or_none(raw)
    if status is None:
        raise TestControllerError("INVALID_PARAMS", f"media buy {media_buy_id!r}: unknown status {raw!r}")
    return status


def _fixture_differences(stored: Any, wanted: Any, path: str = "") -> list[str]:
    """Name changed, added and removed fields, including opaque package metadata."""
    if isinstance(stored, dict) and isinstance(wanted, dict):
        differences = []
        for key in sorted(stored.keys() | wanted.keys()):
            child = f"{path}.{key}" if path else key
            if key not in stored or key not in wanted:
                differences.append(child)
            elif key == "context":
                if stored[key] != wanted[key]:
                    differences.append(child)
            else:
                differences.extend(_fixture_differences(stored[key], wanted[key], child))
        return differences
    if isinstance(stored, list) and isinstance(wanted, list) and len(stored) == len(wanted):
        return [
            field
            for i, (left, right) in enumerate(zip(stored, wanted, strict=True))
            for field in _fixture_differences(left, right, f"{path}[{i}]")
        ]
    return [] if stored == wanted else [path]


def _pricing_terms(product: Any, package: Mapping[str, Any], currency: str) -> dict[str, Any]:
    bid = _money(package.get("bid_price"), "bid_price")
    bid_price = float(bid) if bid is not None else None
    named = package.get("pricing_option_id")
    option = select_pricing_option(list(product.pricing_options), named) if product else None
    if option is None:
        if named and product is not None:
            raise TestControllerError(
                "INVALID_PARAMS", f"pricing option {named!r} was not seeded on product {product.product_id!r}"
            )
        return {**_DEFAULT_TERMS, "currency": currency, "bid_price": bid_price}
    return pricing_info_for(option, bid_price=bid_price) | {"currency": option.currency or currency}


def _fixture_state(fixture: Mapping[str, Any]) -> tuple[int | None, datetime | None]:
    """The ``revision`` and ``confirmed_at`` a fixture states, or None for each it omits."""
    revision = fixture.get("revision")
    # core/media-buy.json: revision is a strict integer, minimum 1.
    if revision is not None and (type(revision) is not int or revision < 1):
        raise TestControllerError("INVALID_PARAMS", f"revision must be an integer of at least 1: {revision!r}")
    return revision, _instant(fixture.get("confirmed_at"), "confirmed_at")


def seed_media_buy(identity: AccountIdentity, media_buy_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *media_buy_id* from *fixture* under the caller and its sandbox account, or confirm an equivalent one."""
    account = fixture_account(identity, fixture.get("account")) or identity
    currency = str(fixture.get("currency") or "USD")
    packages = fixture.get("packages") or []
    if not isinstance(packages, list) or not all(isinstance(p, Mapping) for p in packages):
        raise TestControllerError("INVALID_PARAMS", "packages must be an array of objects")
    total = _money(fixture.get("total_budget", fixture.get("budget")), "total_budget")
    status = _status(fixture, media_buy_id)
    start = _instant(fixture.get("start_time"), "start_time") or datetime.now(UTC)
    end = _instant(fixture.get("end_time"), "end_time") or start + _DEFAULT_FLIGHT
    revision, confirmed_at = _fixture_state(fixture)
    buy = MediaBuy(
        media_buy_id=media_buy_id,
        tenant_id=identity.tenant_id,
        principal_id=identity.principal.principal_id,
        account_id=account.account.account_id,
        order_name=f"Order-{media_buy_id}",
        name=fixture.get("name"),
        advertiser_name=identity.principal.name,
        budget=total,
        currency=currency,
        start_date=start.date(),
        end_date=end.date(),
        start_time=start,
        end_time=end,
        status=status,
        creative_deadline=_instant(fixture.get("creative_deadline"), "creative_deadline"),
        raw_request=dict(fixture),
    )
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None
        assert uow.assignments is not None
        assert uow.products is not None and uow.creatives is not None
        existing = uow.media_buys.get_by_id(media_buy_id)
        if existing is not None:
            if (
                existing.principal_id != identity.principal.principal_id
                or existing.account_id != account.account.account_id
            ):
                raise TestControllerError("NOT_FOUND", f"media buy {media_buy_id!r} is not this caller's")
            refuse_divergence("media buy", media_buy_id, _fixture_differences(existing.raw_request, dict(fixture)))
            return SeedOutcome(created=False, message=f"media buy {media_buy_id!r} already seeded")
        wanted_assignments = []
        for i, package in enumerate(packages):
            package_id = str(package.get("package_id") or f"{media_buy_id}_pkg_{i + 1}")
            assignments = _assignments(package_id, package)
            wanted_assignments.extend(assignments)
            named = [entry[1] for entry in assignments]
            held = {c.creative_id for c in uow.creatives.get_by_ids(named, identity.principal.principal_id)}
            if set(named) - held:
                raise TestControllerError(
                    "INVALID_PARAMS",
                    f"packages[{i}] names creatives not seeded before the media buy: {sorted(set(named) - held)}",
                )
            product_id = package.get("product_id")
            product = uow.products.get_by_id_with_pricing(product_id) if product_id else None
            if product_id and (product is None or product.seed_principal_id not in (None, identity.principal_id)):
                raise TestControllerError(
                    "INVALID_PARAMS", f"packages[{i}].product_id {product_id!r} was not seeded before the media buy"
                )
            buy.packages.append(
                MediaBuyRepository.package_row(
                    media_buy_id,
                    package_id,
                    currency,
                    product_id=product_id,
                    pricing_option_id=package.get("pricing_option_id"),
                    budget=_money(package.get("budget"), f"packages[{i}].budget"),
                    paused=bool(package.get("paused", False)),
                    pricing_info=_pricing_terms(product, package, currency),
                    creative_ids=named or None,
                    format_ids=package.get("format_ids"),
                    catalogs=package.get("catalogs"),
                    impressions=package.get("impressions"),
                    targeting_overlay=package.get("targeting_overlay"),
                    package_context=package.get("context"),
                    start_time=package.get("start_time"),
                    end_time=package.get("end_time"),
                    booked_format_contract=booked_contract_record(product.format_contract)
                    if product is not None
                    else None,
                )
            )
        if total is None:
            buy.budget = sum((row.budget for row in buy.packages if row.budget is not None), Decimal(0))
        uow.media_buys.create(buy, seller_committed=status.seller_confirmed)
        # A fixture describes a buy at a state it already reached; MediaBuy refuses both
        # values in its constructor, and the repository is their one writer.
        uow.media_buys.restore_state(buy, revision=revision, confirmed_at=confirmed_at)
        for package_id, creative_id, weight, placement_ids in wanted_assignments:
            uow.assignments.create(
                media_buy_id=media_buy_id,
                package_id=package_id,
                creative_id=creative_id,
                principal_id=identity.principal.principal_id,
                weight=weight,
                placement_ids=list(placement_ids) or None,
            )
    return SeedOutcome(created=True, message=f"media buy {media_buy_id!r} seeded")


def held_media_buy(uow: MediaBuyUoW, identity: AccountIdentity, media_buy_id: str) -> MediaBuy:
    """*media_buy_id*, when the caller holds it in the targeted sandbox account; ``NOT_FOUND`` otherwise.

    comply-test-controller.mdx, Seeding semantics: "a seller that cannot see the parent ...
    for the caller's account MUST return ``NOT_FOUND``".
    """
    assert uow.media_buys is not None
    buy = uow.media_buys.get_by_id(media_buy_id)
    if (
        buy is None
        or buy.principal_id != identity.principal.principal_id
        or buy.account_id != identity.account.account_id
    ):
        raise TestControllerError("NOT_FOUND", f"media buy {media_buy_id!r} is not in the targeted sandbox account")
    return buy


def purge_media_buy(identity: ResolvedIdentity, media_buy_id: str, *, account_id: str | None = None) -> dict[str, str]:
    """Physically delete *media_buy_id*, leaving the idempotency ledger as it is.

    comply-test-controller.mdx § force_media_buy_purge: "MUST NOT delete, shorten, or rewrite
    an idempotency entry". The ledger is ``idempotency_attempts``, keyed by request, which
    :meth:`MediaBuyRepository.delete_by_ids` does not touch. "Repeating the controller call is
    naturally idempotent": a buy already gone answers ``purged`` again. Only a buy the caller
    holds under the targeted sandbox account may be purged; any other is ``NOT_FOUND``. When the
    request names an account (*account_id*), a buy under any other account is ``NOT_FOUND`` too.
    """
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None
        buy = uow.media_buys.get_by_id(media_buy_id)
        if buy is None:
            return {"previous_state": "purged", "current_state": "purged"}
        if (
            buy.principal_id != identity.principal.principal_id
            or not buy.account_id
            or (account_id is not None and buy.account_id != account_id)
        ):
            raise TestControllerError("NOT_FOUND", f"media buy {media_buy_id!r} not found")
        owner = buy.account_id
    # Account resolution owns a separate unit. Recheck the locked row before deleting it.
    sandbox_account(identity, AccountReferenceById(account_id=owner))
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None
        uow.media_buys.lock_revision(media_buy_id)
        buy = uow.media_buys.get_by_id(media_buy_id)
        if buy is None:
            return {"previous_state": "purged", "current_state": "purged"}
        if buy.principal_id != identity.principal.principal_id or buy.account_id != owner:
            raise TestControllerError("NOT_FOUND", f"media buy {media_buy_id!r} not found")
        previous = str(buy.status)
        uow.media_buys.delete_by_ids([media_buy_id])
    return {"previous_state": previous, "current_state": "purged"}
