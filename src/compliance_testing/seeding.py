"""The ``seed_*`` scenarios, written through the same repositories and units of work production reads.

Semantics follow ``comply-test-controller.mdx`` § "Seeding semantics and ordering":

- a second seed with the same id and an EQUIVALENT fixture succeeds and writes nothing;
- a second seed with a DIVERGING fixture is ``INVALID_PARAMS`` naming the fields, never a
  silent merge;
- ``seed_pricing_option`` for a product that was not seeded first is ``INVALID_PARAMS``.

KNOWN CEILINGS, each a deliberate limit rather than an oversight:

- Seeded products are scoped to the storyboard that seeded them (:class:`SeedScopes`), held
  in this process. A server restart forgets the scope, so products seeded before it stay
  until a later reseed; and a storyboard that seeds nothing still sees the products the
  previous seeding storyboard left, until the next one seeds. Seeded accounts are not
  scoped: an account is found again by its natural key, so a later storyboard reuses it.
- A product fixture maps onto the columns this seller stores. Fields with no column
  (``collections``, ``signal_targeting_options``, ``demographic_targeting``, ...) are
  accepted and reported back in ``message`` as not applied, rather than refused, so the
  storyboard grades the behaviour that follows instead of stopping at seeding.
- The account natural key is (brand, operator, sandbox): ``operator_unit`` has no column, so
  a fixture whose key an existing account already holds is satisfied by that account.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from adcp.types import PricingOption as LibraryPricingOption
from adcp.types.domains.core.product_format_declaration import ProductFormatDeclaration as LibraryFormatDeclaration
from pydantic import TypeAdapter, ValidationError

from src.core.creative_agent_registry import PUBLIC_DEFAULT_AGENT_URL
from src.core.database.models import Account, PricingOption, Product, ProductPublisherSelection
from src.core.database.repositories.account import AccountRepository, NaturalKey
from src.core.database.repositories.uow import AccountUoW, ProductUoW
from src.core.format_satisfaction import FormatOptionsOutsideCommonIntersection
from src.core.helpers.brand_key import brand_key_parts
from src.core.json_validators import format_options_document
from src.core.product_conversion import convert_product_model_to_schema
from src.core.resolved_identity import AccountIdentity
from src.services.tenant_provisioning import whole_publisher_selectors

_FORMAT_OPTIONS = TypeAdapter(list[LibraryFormatDeclaration])
_PRICING_OPTION: TypeAdapter[Any] = TypeAdapter(LibraryPricingOption)

#: Product-fixture fields stored on a column, read off the fixture as given.
_PRODUCT_COLUMNS = (
    "channels",
    "creative_policy",
    "property_targeting_allowed",
    "signal_targeting_allowed",
    "is_custom",
)
#: Product-fixture fields consumed by the builder itself (not copied verbatim).
_PRODUCT_BUILT = frozenset(
    {"name", "description", "delivery_type", "format_options", "pricing_options", "publisher_properties"}
)


class ControllerFailure(Exception):
    """A scenario that cannot be honoured: one of the controller's own error codes, and why.

    Never leaves the package: the controller turns it into the ControllerError branch. A plain
    class, not a frozen dataclass: raising sets ``__traceback__``, which a frozen dataclass
    refuses.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SeedOutcome:
    created: bool
    message: str


def _diverging(stored: Mapping[str, Any], wanted: Mapping[str, Any]) -> list[str]:
    return sorted(field for field, value in wanted.items() if stored.get(field) != value)


def _refuse_divergence(kind: str, entity_id: str, fields: list[str]) -> None:
    if fields:
        raise ControllerFailure(
            "INVALID_PARAMS",
            f"{kind} {entity_id!r} already exists with a different fixture (diverging: {', '.join(fields)}); "
            "re-seeding does not merge, use a force_* scenario to change state",
        )


# --------------------------------------------------------------------------- seed scope


@dataclass
class _Scope:
    name: str | None = None
    product_ids: set[str] = field(default_factory=set)


class SeedScopes:
    """Which storyboard's seeded products each tenant's catalogue holds, so the next one starts clean.

    comply-test-controller.mdx scopes a seed to the session that made it; this seller's
    catalogue has no per-session visibility, so a product one storyboard seeds would otherwise
    be served to every later storyboard's ``get_products``. The scope is the storyboard, named
    by the prefix of the runner's ``context.correlation_id`` (``<storyboard>--<step>``, the
    split the runner's own seeding uses). When a seed arrives under a new scope, the products
    the controller CREATED under the previous one are deleted first. Rows the controller did
    not create, such as the tenant's own catalogue, are never touched. A seed with no
    correlation id keeps the current scope.

    In this process only: see the module's KNOWN CEILINGS.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_tenant: dict[str, _Scope] = {}

    def enter(self, tenant_id: str, name: str | None) -> None:
        """Delete the previous storyboard's products when *name* starts a new scope.

        Its own unit of work, committed before the seed that follows runs, so a seed that
        fails afterwards cannot roll the deletion back while the scope has already moved on.
        """
        with self._lock:
            scope = self._by_tenant.setdefault(tenant_id, _Scope())
            if name is None or name == scope.name:
                return
            with ProductUoW(tenant_id) as uow:
                assert uow.products is not None
                uow.products.delete_by_ids(scope.product_ids)
            self._by_tenant[tenant_id] = _Scope(name=name)

    def created(self, tenant_id: str, product_id: str) -> None:
        with self._lock:
            self._by_tenant.setdefault(tenant_id, _Scope()).product_ids.add(product_id)


SEED_SCOPES = SeedScopes()


# --------------------------------------------------------------------------- accounts


def _account_shape(account: Account) -> dict[str, Any]:
    return {
        "brand_domain": brand_key_parts(account.brand)[0],
        "operator": account.operator,
        "sandbox": bool(account.sandbox),
        "status": account.status,
        "billing": account.billing,
    }


def _wanted_account_shape(fixture: Mapping[str, Any]) -> dict[str, Any]:
    brand: Mapping[str, Any] = fixture.get("brand") or {}
    wanted: dict[str, Any] = {
        "brand_domain": brand.get("domain"),
        "operator": fixture.get("operator"),
        "sandbox": bool(fixture.get("sandbox", False)),
        "status": fixture.get("status", "active"),
    }
    if fixture.get("billing") is not None:
        wanted["billing"] = fixture["billing"]
    return wanted


def seed_account(identity: AccountIdentity, account_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *account_id* from *fixture* and grant the caller access, or confirm an equivalent one.

    A persisted account that is NOT sandbox is never written to: a diverging fixture for it
    is ``FORBIDDEN`` ("Production account referenced from a sandbox connection").
    """
    wanted = _wanted_account_shape(fixture)
    if not wanted["brand_domain"] or not wanted["operator"]:
        raise ControllerFailure("INVALID_PARAMS", "seed_account fixture requires brand.domain and operator")
    principal_id = identity.principal.principal_id
    with AccountUoW(identity.tenant_id) as uow:
        assert uow.accounts is not None
        repo = uow.accounts
        existing = repo.get_by_id(account_id) or repo.get_by_natural_key(
            NaturalKey.from_parts(
                wanted["brand_domain"],
                (fixture.get("brand") or {}).get("brand_id"),
                wanted["operator"],
                wanted["sandbox"],
            )
        )
        if existing is not None:
            stored = _account_shape(existing)
            # A pre-provisioned row with no billing recorded holds no opinion to diverge from.
            fields = [f for f in _diverging(stored, wanted) if not (f == "billing" and stored["billing"] is None)]
            if fields and not existing.sandbox:
                raise ControllerFailure(
                    "FORBIDDEN",
                    f"account {existing.account_id!r} is not a sandbox account; the controller will not change it",
                )
            _refuse_divergence("account", account_id, fields)
            if not repo.has_access(principal_id, existing.account_id):
                repo.grant_access(principal_id, existing.account_id)
            alias = "" if existing.account_id == account_id else f" (held by {existing.account_id!r}, same natural key)"
            return SeedOutcome(created=False, message=f"account {account_id!r} already seeded{alias}")

        brand = fixture.get("brand") or {}
        created_fields: dict[str, object] = {"sandbox": wanted["sandbox"]}
        if "billing" in wanted:
            created_fields["billing"] = wanted["billing"]
        repo.create(
            AccountRepository.build_row(
                tenant_id=identity.tenant_id,
                account_id=account_id,
                name=f"{wanted['brand_domain']} via {wanted['operator']} (seeded)",
                status=wanted["status"],
                brand_domain=wanted["brand_domain"],
                brand_id=brand.get("brand_id"),
                operator=wanted["operator"],
                principal_id=principal_id,
                created_fields=created_fields,
            )
        )
        repo.grant_access(principal_id, account_id)
    return SeedOutcome(created=True, message=f"account {account_id!r} seeded")


# --------------------------------------------------------------------------- pricing


def _pricing_row(pricing_option_id: str, fixture: Mapping[str, Any]) -> PricingOption:
    """The stored row for a wire ``PricingOption`` fixture (the inverse of ``convert_pricing_option_to_adcp``)."""
    try:
        _PRICING_OPTION.validate_python({**fixture, "pricing_option_id": pricing_option_id})
    except ValidationError as exc:
        raise ControllerFailure(
            "INVALID_PARAMS", f"pricing option {pricing_option_id!r}: {exc.errors()[0]['msg']}"
        ) from exc
    fixed = fixture.get("fixed_price")
    guidance = dict(fixture.get("price_guidance") or {})
    if fixture.get("floor_price") is not None:
        guidance["floor"] = fixture["floor_price"]
    min_spend = fixture.get("min_spend_per_package")
    return PricingOption.create(
        pricing_option_id=pricing_option_id,
        pricing_model=str(fixture["pricing_model"]).lower(),
        currency=str(fixture["currency"]),
        is_fixed=fixed is not None,
        rate=Decimal(str(fixed)) if fixed is not None else None,
        price_guidance=guidance or None,
        parameters=fixture.get("parameters"),
        min_spend_per_package=Decimal(str(min_spend)) if min_spend is not None else None,
    )


def _pricing_shape(option: PricingOption) -> dict[str, Any]:
    return {
        "pricing_model": option.pricing_model,
        "currency": option.currency,
        "is_fixed": option.is_fixed,
        "rate": Decimal(str(option.rate)) if option.rate is not None else None,
        "price_guidance": option.price_guidance,
        "parameters": option.parameters,
        "min_spend_per_package": (
            Decimal(str(option.min_spend_per_package)) if option.min_spend_per_package is not None else None
        ),
    }


def seed_pricing_option(
    identity: AccountIdentity, product_id: str, pricing_option_id: str, fixture: Mapping[str, Any]
) -> SeedOutcome:
    """Add *pricing_option_id* to an already-seeded *product_id*, or confirm an equivalent one."""
    row = _pricing_row(pricing_option_id, fixture)
    with ProductUoW(identity.tenant_id) as uow:
        assert uow.products is not None
        product = uow.products.get_by_id_with_pricing(product_id)
        if product is None:
            raise ControllerFailure(
                "INVALID_PARAMS",
                f"product {product_id!r} does not exist; seed_product must run before seed_pricing_option",
            )
        for existing in product.pricing_options:
            if existing.pricing_option_id == pricing_option_id:
                _refuse_divergence(
                    "pricing option", pricing_option_id, _diverging(_pricing_shape(existing), _pricing_shape(row))
                )
                return SeedOutcome(created=False, message=f"pricing option {pricing_option_id!r} already seeded")
        uow.products.add_pricing_option(product_id, row)
        _refuse_unservable(uow, identity, product_id)
    return SeedOutcome(created=True, message=f"pricing option {pricing_option_id!r} seeded on {product_id!r}")


# --------------------------------------------------------------------------- products


def _publisher_selectors(uow: ProductUoW, fixture: Mapping[str, Any]) -> list[dict[str, str]]:
    """The publishers the product sells: the fixture's, where this tenant holds them, else all of them.

    A selector names a ``publishers`` row by foreign key, so a domain the tenant does not
    hold cannot be stored; such a fixture sells the tenant's whole inventory instead.
    """
    assert uow.publishers is not None
    held = [publisher.domain for publisher in uow.publishers.list_all()]
    named = [
        str(entry["publisher_domain"])
        for entry in fixture.get("publisher_properties") or []
        if isinstance(entry, Mapping) and entry.get("publisher_domain") in held
    ]
    return whole_publisher_selectors(named or held)


#: The declaration a fixture without ``format_options`` gets ("Sellers MAY fill in defaults for
#: omitted fields"): the reference formats the storyboard tenant's own catalogue already sells,
#: video for video channels and the display MREC otherwise. A fixture's legacy ``format_ids``
#: are not stored: this seller derives them from the declarations (RFC 002).
_VIDEO_CHANNELS = frozenset({"olv", "ctv"})
_DEFAULT_DECLARATIONS = {
    True: {
        "format_kind": "video_hosted",
        "params": {"duration_ms_exact": 30000},
        "v1_format_ref": [{"agent_url": PUBLIC_DEFAULT_AGENT_URL, "id": "video_standard_30s"}],
    },
    False: {
        "format_kind": "image",
        "params": {"width": 300, "height": 250},
        "v1_format_ref": [{"agent_url": PUBLIC_DEFAULT_AGENT_URL, "id": "display_300x250_image"}],
    },
}


def _declarations(fixture: Mapping[str, Any]) -> list[Any]:
    if fixture.get("format_options"):
        return list(fixture["format_options"])
    return [_DEFAULT_DECLARATIONS[bool(_VIDEO_CHANNELS & set(fixture.get("channels") or ()))]]


def _build_product(
    tenant_id: str, product_id: str, fixture: Mapping[str, Any], selectors: list[dict[str, str]]
) -> Product:
    try:
        format_options = _FORMAT_OPTIONS.validate_python(_declarations(fixture))
    except ValidationError as exc:
        raise ControllerFailure(
            "INVALID_PARAMS", f"product {product_id!r} format_options: {exc.errors()[0]['msg']}"
        ) from exc
    pricing = [
        _pricing_row(str(option.get("pricing_option_id") or ""), option)
        for option in fixture.get("pricing_options") or []
    ]
    return Product(
        tenant_id=tenant_id,
        product_id=product_id,
        name=fixture.get("name") or product_id,
        description=fixture.get("description") or f"Seeded compliance fixture {product_id}",
        format_options=format_options_document(format_options),
        targeting_template={},
        delivery_type=fixture.get("delivery_type") or "non_guaranteed",
        measurement=None,
        price_guidance=None,
        countries=None,
        implementation_config=None,
        publisher_selections=ProductPublisherSelection.from_selectors(tenant_id, selectors),
        pricing_options=pricing,
        **{column: fixture[column] for column in _PRODUCT_COLUMNS if column in fixture},
    )


def _product_shape(product: Product, fixture: Mapping[str, Any]) -> dict[str, Any]:
    """The fields *fixture* states, read off *product*: a column the fixture omits is the
    seller's default and cannot diverge from it."""
    shape: dict[str, Any] = {
        "name": product.name,
        "description": product.description,
        "delivery_type": product.delivery_type,
        "format_options": product.format_options,
    }
    shape.update({column: getattr(product, column) for column in _PRODUCT_COLUMNS if column in fixture})
    shape.update({f"pricing:{o.pricing_option_id}": _pricing_shape(o) for o in product.pricing_options})
    return shape


def _refuse_unoffered(uow: ProductUoW, product_id: str) -> list[Any]:
    offered = uow.list_offered([product_id])
    if not offered:
        raise ControllerFailure(
            "INVALID_PARAMS", f"product {product_id!r} would not be offered: no publisher of this tenant authorizes it"
        )
    return offered


def _refuse_unservable(uow: ProductUoW, identity: AccountIdentity, product_id: str) -> None:
    """Refuse a seed ``get_products`` could not serve, before it commits.

    "The controller MUST make the seeded product discoverable via ``get_products``", and a
    row the read path cannot convert would fail every later ``get_products`` in the tenant,
    so the seed is checked through the same read and conversion production uses.
    """
    offered = _refuse_unoffered(uow, product_id)
    try:
        convert_product_model_to_schema(
            offered[0].product, identity.tenant.ad_server, publisher_properties=offered[0].publisher_properties
        )
    except (ValueError, ValidationError) as exc:
        raise ControllerFailure("INVALID_PARAMS", f"product {product_id!r} cannot be served: {exc}") from exc


def seed_product(identity: AccountIdentity, product_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *product_id* from *fixture*, or confirm an equivalent one."""
    unapplied = sorted(set(fixture) - _PRODUCT_BUILT - set(_PRODUCT_COLUMNS))
    note = f"; fields not applied (no column): {', '.join(unapplied)}" if unapplied else ""
    with ProductUoW(identity.tenant_id) as uow:
        assert uow.products is not None
        wanted = _build_product(identity.tenant_id, product_id, fixture, _publisher_selectors(uow, fixture))
        existing = uow.products.get_by_id_with_pricing(product_id)
        if existing is not None:
            # Compared on the fixture's fields only: options added later through
            # seed_pricing_option are not part of this fixture.
            _refuse_divergence(
                "product", product_id, _diverging(_product_shape(existing, fixture), _product_shape(wanted, fixture))
            )
            return SeedOutcome(created=False, message=f"product {product_id!r} already seeded{note}")
        try:
            uow.products.create(wanted)
        except FormatOptionsOutsideCommonIntersection as exc:
            raise ControllerFailure("INVALID_PARAMS", f"product {product_id!r}: {exc}") from exc
        SEED_SCOPES.created(identity.tenant_id, product_id)
        # A product with no pricing yet is unservable by definition (core/product.json requires
        # pricing_options); the runner seeds its options next, and seed_pricing_option runs
        # the served-shape check then. CEILING: if that seed never comes, the row
        # stays in the catalogue unpriced.
        if wanted.pricing_options:
            _refuse_unservable(uow, identity, product_id)
        else:
            _refuse_unoffered(uow, product_id)
    return SeedOutcome(created=True, message=f"product {product_id!r} seeded{note}")
