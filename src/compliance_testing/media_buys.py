"""``seed_media_buy`` and ``force_media_buy_purge``, written through ``MediaBuyUoW``.

Spec: comply-test-controller.mdx § seed_media_buy ("Creates a media buy fixture at a
specified lifecycle state, bypassing the ``create_media_buy`` flow"), § force_media_buy_purge,
and § "Seeding semantics and ordering". The fixture is a ``core/media-buy.json`` shape.

A seeded buy is stored as ``create_media_buy`` stores one: a ``media_buys`` row whose
``raw_request`` is the fixture, and one ``media_packages`` row per package carrying the
``package_config`` keys ``get_media_buys`` reads. No adapter is called: the buy exists only
in this seller's records, which is what "bypassing the create_media_buy flow" asks for.

KNOWN CEILINGS:

- Fields the fixture states and this seller has no column or config key for (a package's
  ``context``, ``targeting_overlay`` beyond what the config carries, ``format_ids``) are
  stored only in ``raw_request``; ``get_media_buys`` serves what it reads off the rows.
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

from src.compliance_testing import seeding
from src.compliance_testing.accounts import fixture_account
from src.compliance_testing.seeding import SeedOutcome, diverging, refuse_divergence
from src.core.database.models import MediaBuy, MediaPackage, PersistedMediaBuyStatus
from src.core.database.repositories.uow import MediaBuyUoW
from src.core.format_resolver import BOOKED_FORMAT_CONTRACT, booked_contract_record
from src.core.helpers.pricing_helpers import pricing_info_for
from src.core.resolved_identity import AccountIdentity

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
    named = [
        (package_id, str(a["creative_id"]), int(a.get("weight", 100)), tuple(a.get("placement_ids") or ()))
        for a in package.get("creative_assignments") or []
        if a.get("creative_id")
    ]
    return named + [(package_id, str(c), 100, ()) for c in package.get("creative_ids") or []]


def _creative_ids(package: Mapping[str, Any]) -> list[str]:
    """The creatives a fixture package names, under either spelling ``core/package.json`` allows."""
    named = [str(a["creative_id"]) for a in package.get("creative_assignments") or [] if a.get("creative_id")]
    return named + [str(c) for c in package.get("creative_ids") or []]


def _status(fixture: Mapping[str, Any], media_buy_id: str) -> PersistedMediaBuyStatus:
    raw = str(fixture.get("status") or "active")
    status = PersistedMediaBuyStatus.parse_or_none(raw)
    if status is None:
        raise TestControllerError("INVALID_PARAMS", f"media buy {media_buy_id!r}: unknown status {raw!r}")
    return status


def _package_row(media_buy_id: str, index: int, package: Mapping[str, Any], currency: str) -> MediaPackage:
    package_id = str(package.get("package_id") or f"{media_buy_id}_pkg_{index + 1}")
    budget = _money(package.get("budget"), f"packages[{index}].budget")
    return MediaPackage(
        media_buy_id=media_buy_id,
        package_id=package_id,
        budget=budget,
        bid_price=_money(package.get("bid_price"), f"packages[{index}].bid_price"),
        package_config={
            "package_id": package_id,
            "product_id": package.get("product_id"),
            "pricing_option_id": package.get("pricing_option_id"),
            "budget": {"total": float(budget), "currency": currency} if budget is not None else None,
            "creative_ids": _creative_ids(package) or None,
            "paused": bool(package.get("paused", False)),
            "start_time": package.get("start_time"),
            "end_time": package.get("end_time"),
        },
    )


def _validate_and_snapshot_packages(
    uow: MediaBuyUoW, identity: AccountIdentity, packages: list[Mapping[str, Any]], rows: list[MediaPackage]
) -> None:
    """``INVALID_PARAMS`` for a package naming a product or creative that was not seeded first.

    comply-test-controller.mdx, Seeding semantics and ordering: "a ``seed_media_buy``
    referencing a creative/product/plan that was not seeded first, MUST return
    ``INVALID_PARAMS`` rather than auto-create the parent".
    """
    assert uow.products is not None and uow.creatives is not None
    for index, package in enumerate(packages):
        product_id = package.get("product_id")
        if product_id:
            product = uow.products.get_by_id(str(product_id))
            if product is None:
                raise TestControllerError(
                    "INVALID_PARAMS", f"packages[{index}].product_id {product_id!r} was not seeded before the media buy"
                )
            # As on create without a selector, the package takes the entire product
            # declaration as it stood at booking. Replay never refreshes this snapshot.
            row = rows[index]
            row.package_config = {
                **row.package_config,
                BOOKED_FORMAT_CONTRACT: booked_contract_record(product.format_contract),
            }
        named = _creative_ids(package)
        held = {c.creative_id for c in uow.creatives.get_by_ids(named, identity.principal.principal_id)}
        missing = [creative_id for creative_id in named if creative_id not in held]
        if missing:
            raise TestControllerError(
                "INVALID_PARAMS", f"packages[{index}] names creatives not seeded before the media buy: {missing}"
            )


#: Optional fixture fields compared on a re-seed only when the fixture states them: a field it
#: omits took the seller's default, which cannot diverge from it.
_STATED = ("name", "start_time", "end_time", "confirmed_at", "revision")


def _pricing_terms(uow: MediaBuyUoW, package: Mapping[str, Any], currency: str) -> dict[str, Any]:
    """The ``pricing_info`` a package's row stores, which ``get_media_buy_delivery`` reports it at.

    From the named product's pricing option (``pricing_option_id``, or its first option), as
    ``create_media_buy`` records it, with the package's ``bid_price``. A fixture package with
    no product has no terms to read; it is recorded at the CPM default
    (:data:`_DEFAULT_TERMS`).
    """
    assert uow.products is not None
    bid = package.get("bid_price")
    bid_price = float(bid) if bid is not None else None
    product = uow.products.get_by_id_with_pricing(str(package["product_id"])) if package.get("product_id") else None
    options = list(product.pricing_options) if product is not None else []
    named = package.get("pricing_option_id")
    option = next((o for o in options if o.pricing_option_id == named), None) if named else (options or [None])[0]
    if option is None:
        if named and product is not None:
            raise TestControllerError(
                "INVALID_PARAMS", f"pricing option {named!r} was not seeded on product {product.product_id!r}"
            )
        return {**_DEFAULT_TERMS, "currency": currency, "bid_price": bid_price}
    return pricing_info_for(option, bid_price=bid_price) | {"currency": option.currency or currency}


def _buy_shape(
    buy: MediaBuy,
    packages: list[MediaPackage],
    assignments: list[tuple[str, str, int, tuple[str, ...]]],
    fixture: Mapping[str, Any],
    stated: tuple[int | None, datetime | None] | None = None,
) -> dict[str, Any]:
    """The fields a re-seed is compared on. *stated* overrides the row's revision and confirmed_at
    with the fixture's, for the buy a fixture describes before it is stored."""
    shape: dict[str, Any] = {
        "status": str(buy.status),
        "currency": buy.currency,
        "budget": Decimal(str(buy.budget)) if buy.budget is not None else None,
        "account_id": buy.account_id,
        "packages": sorted(
            (
                p.package_id,
                (p.package_config or {}).get("product_id"),
                (p.package_config or {}).get("pricing_option_id"),
                Decimal(str(p.budget)) if p.budget is not None else None,
                p.bid_price,
                (p.package_config or {}).get("paused", False),
                (p.package_config or {}).get("start_time"),
                (p.package_config or {}).get("end_time"),
            )
            for p in packages
        ),
        "creative_assignments": sorted(assignments),
    }
    shape.update({name: getattr(buy, name) for name in _STATED if name in fixture})
    if stated is not None:
        revision, confirmed_at = stated
        shape.update({"revision": revision} if "revision" in fixture else {})
        shape.update({"confirmed_at": confirmed_at} if "confirmed_at" in fixture else {})
    return shape


def _fixture_state(fixture: Mapping[str, Any]) -> tuple[int | None, datetime | None]:
    """The ``revision`` and ``confirmed_at`` a fixture states, or None for each it omits."""
    revision = fixture.get("revision")
    return (int(revision) if revision is not None else None), _instant(fixture.get("confirmed_at"), "confirmed_at")


def seed_media_buy(identity: AccountIdentity, media_buy_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *media_buy_id* from *fixture* under the caller and its sandbox account, or confirm an equivalent one."""
    account = fixture_account(identity, fixture.get("account")) or identity
    currency = str(fixture.get("currency") or "USD")
    packages = [p for p in fixture.get("packages") or [] if isinstance(p, Mapping)]
    package_rows = [_package_row(media_buy_id, i, p, currency) for i, p in enumerate(packages)]
    total = _money(fixture.get("total_budget", fixture.get("budget")), "total_budget")
    if total is None:
        total = sum((row.budget for row in package_rows if row.budget is not None), Decimal(0))
    start = _instant(fixture.get("start_time"), "start_time") or datetime.now(UTC)
    end = _instant(fixture.get("end_time"), "end_time") or start + _DEFAULT_FLIGHT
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
        status=_status(fixture, media_buy_id),
        raw_request=dict(fixture),
        packages=package_rows,
    )
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None
        assert uow.assignments is not None
        wanted_assignments = [
            entry
            for row, package in zip(package_rows, packages, strict=True)
            for entry in _assignments(row.package_id, package)
        ]
        existing = uow.media_buys.get_by_id(media_buy_id)
        if existing is not None:
            if existing.principal_id != identity.principal.principal_id:
                raise TestControllerError("NOT_FOUND", f"media buy {media_buy_id!r} is not this caller's")
            stored_assignments = [
                (a.package_id, a.creative_id, a.weight, tuple(a.placement_ids or ()))
                for a in uow.assignments.get_by_media_buy(media_buy_id)
            ]
            stored = _buy_shape(existing, uow.media_buys.get_packages(media_buy_id), stored_assignments, fixture)
            wanted = _buy_shape(buy, package_rows, wanted_assignments, fixture, _fixture_state(fixture))
            refuse_divergence("media buy", media_buy_id, diverging(stored, wanted))
            return SeedOutcome(created=False, message=f"media buy {media_buy_id!r} already seeded")
        _validate_and_snapshot_packages(uow, identity, packages, package_rows)
        for row, package in zip(package_rows, packages, strict=True):
            row.package_config = {**row.package_config, "pricing_info": _pricing_terms(uow, package, currency)}
        uow.media_buys.create(buy)
        revision, confirmed_at = _fixture_state(fixture)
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
    seeding.SEED_SCOPES.created_media_buy(identity.tenant_id, media_buy_id)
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


def purge_media_buy(identity: AccountIdentity, media_buy_id: str) -> dict[str, str]:
    """Physically delete *media_buy_id*, leaving the idempotency ledger as it is.

    comply-test-controller.mdx § force_media_buy_purge: "MUST NOT delete, shorten, or rewrite
    an idempotency entry". The ledger is ``idempotency_attempts``, keyed by request, which
    :meth:`MediaBuyRepository.delete_by_ids` does not touch. "Repeating the controller call is
    naturally idempotent": a buy already gone answers ``purged`` again. Only a buy the caller
    holds under the targeted sandbox account may be purged; any other is ``NOT_FOUND``.
    """
    with MediaBuyUoW(identity.tenant_id) as uow:
        assert uow.media_buys is not None
        if uow.media_buys.get_by_id(media_buy_id) is None:
            return {"previous_state": "purged", "current_state": "purged"}
        previous = str(held_media_buy(uow, identity, media_buy_id).status)
        uow.media_buys.delete_by_ids([media_buy_id])
    return {"previous_state": previous, "current_state": "purged"}
