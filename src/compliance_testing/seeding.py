"""The ``seed_*`` scenarios, written through the same repositories and units of work production reads.

Semantics follow ``comply-test-controller.mdx`` § "Seeding semantics and ordering":

- a second seed with the same id and an EQUIVALENT fixture succeeds and writes nothing;
- a second seed with a DIVERGING fixture is ``INVALID_PARAMS`` naming the fields, never a
  silent merge;
- ``seed_pricing_option`` for a product that was not seeded first is ``INVALID_PARAMS``.

KNOWN CEILINGS, each a deliberate limit rather than an oversight:

- Seeded products and media buys are scoped to the storyboard that seeded them (:class:`SeedScopes`), held
  in this process. A server restart forgets the scope, so rows seeded before it stay
  until a later reseed; and a storyboard that seeds nothing still sees the rows the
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

from adcp.server import TestControllerError
from adcp.types import PricingOption as LibraryPricingOption
from adcp.types import ReportingCapabilities as LibraryReportingCapabilities
from adcp.types.domains.core.product_format_declaration import ProductFormatDeclaration as LibraryFormatDeclaration
from pydantic import TypeAdapter, ValidationError

from src.core.creative_agent_registry import PUBLIC_DEFAULT_AGENT_URL
from src.core.database.models import PricingOption, Product, ProductPublisherSelection
from src.core.database.repositories.uow import MediaBuyUoW, ProductUoW
from src.core.format_satisfaction import FormatOptionsOutsideCommonIntersection
from src.core.json_validators import format_options_document
from src.core.product_conversion import convert_product_model_to_schema, default_reporting_capabilities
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
#: The ``core/publisher-property-selector.json`` fields a product's publisher selection stores.
_SELECTOR_FIELDS = ("publisher_domain", "selection_type", "property_ids", "property_tags")
#: Product-fixture fields consumed by the builder itself (not copied verbatim).
_PRODUCT_BUILT = frozenset(
    {
        "name",
        "description",
        "delivery_type",
        "format_options",
        "pricing_options",
        "publisher_properties",
        "reporting_capabilities",
    }
)


@dataclass(frozen=True)
class SeedOutcome:
    created: bool
    message: str


def diverging(stored: Mapping[str, Any], wanted: Mapping[str, Any]) -> list[str]:
    return sorted(field for field, value in wanted.items() if stored.get(field) != value)


def refuse_divergence(kind: str, entity_id: str, fields: list[str]) -> None:
    if fields:
        raise TestControllerError(
            "INVALID_PARAMS",
            f"{kind} {entity_id!r} already exists with a different fixture (diverging: {', '.join(fields)}); "
            "re-seeding does not merge, use a force_* scenario to change state",
        )


# --------------------------------------------------------------------------- seed scope


@dataclass
class _Scope:
    name: str | None = None
    product_ids: set[str] = field(default_factory=set)
    media_buy_ids: set[str] = field(default_factory=set)


class SeedScopes:
    """Which storyboard's seeded products and media buys each tenant holds, so the next one starts clean.

    comply-test-controller.mdx scopes a seed to the session that made it; this seller's
    catalogue has no per-session visibility, so a product one storyboard seeds would otherwise
    be served to every later storyboard's ``get_products``. The scope is the storyboard, named
    by the prefix of the runner's ``context.correlation_id`` (``<storyboard>--<step>``, the
    split the runner's own seeding uses). When a seed arrives under a new scope, the products
    and media buys the controller CREATED under the previous one are deleted first. Rows the controller did
    not create, such as the tenant's own catalogue, are never touched. A seed with no
    correlation id keeps the current scope.

    In this process only: see the module's KNOWN CEILINGS.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_tenant: dict[str, _Scope] = {}

    def enter(self, tenant_id: str, name: str | None) -> None:
        """Delete the previous storyboard's media buys and products when *name* starts a new scope.

        Its own unit of work, committed before the seed that follows runs, so a seed that
        fails afterwards cannot roll the deletion back while the scope has already moved on.
        """
        with self._lock:
            scope = self._by_tenant.setdefault(tenant_id, _Scope())
            if name is None or name == scope.name:
                return
            with MediaBuyUoW(tenant_id) as buys:
                assert buys.media_buys is not None
                buys.media_buys.delete_by_ids(scope.media_buy_ids)
            with ProductUoW(tenant_id) as uow:
                assert uow.products is not None
                uow.products.delete_by_ids(scope.product_ids)
            self._by_tenant[tenant_id] = _Scope(name=name)

    def owns_product(self, tenant_id: str, product_id: str) -> bool:
        """Only a product this controller committed in this scope can receive new options."""
        with self._lock:
            scope = self._by_tenant.get(tenant_id)
            return scope is not None and product_id in scope.product_ids

    def created(self, tenant_id: str, product_id: str) -> None:
        with self._lock:
            self._by_tenant.setdefault(tenant_id, _Scope()).product_ids.add(product_id)

    def created_media_buy(self, tenant_id: str, media_buy_id: str) -> None:
        with self._lock:
            self._by_tenant.setdefault(tenant_id, _Scope()).media_buy_ids.add(media_buy_id)


SEED_SCOPES = SeedScopes()


# --------------------------------------------------------------------------- pricing


_CPA_EVENT_FIELDS = ("event_type", "custom_event_name", "event_source_id")


#: The scale of ``PricingOption.rate`` and ``min_spend_per_package`` (``DECIMAL(10, 2)``).
_STORED_SCALE = Decimal("0.01")


def _stored_amount(pricing_option_id: str, name: str, value: Any) -> Decimal | None:
    """*value* as the column stores it, or ``INVALID_PARAMS`` when the column would round it.

    A seed that stored a rounded amount would serve a price the fixture did not state, and
    refuse an identical re-seed as diverging.
    """
    if value is None:
        return None
    amount = Decimal(str(value))
    if amount != amount.quantize(_STORED_SCALE):
        raise TestControllerError(
            "INVALID_PARAMS",
            f"pricing option {pricing_option_id!r}: {name} {value} has more precision than this seller stores "
            "(two decimal places)",
        )
    return amount


def _pricing_row(pricing_option_id: str, fixture: Mapping[str, Any]) -> PricingOption:
    """The stored row for a wire ``PricingOption`` fixture (the inverse of ``convert_pricing_option_to_adcp``)."""
    try:
        _PRICING_OPTION.validate_python({**fixture, "pricing_option_id": pricing_option_id})
    except ValidationError as exc:
        raise TestControllerError(
            "INVALID_PARAMS", f"pricing option {pricing_option_id!r}: {exc.errors()[0]['msg']}"
        ) from exc
    pricing_model = str(fixture["pricing_model"]).lower()
    fixed = fixture.get("fixed_price")
    floor = fixture.get("floor_price")
    guidance = dict(fixture.get("price_guidance") or {})
    # Every auction option keeps its floor in the guidance (the ``check_auction_has_price_guidance``
    # constraint requires ``price_guidance.floor`` on an auction row); an auction CPV option also
    # keeps it in ``rate``, where ``convert_pricing_option_to_adcp`` reads it back as ``floor_price``.
    if floor is not None:
        guidance["floor"] = floor
    cpv_floor = pricing_model == "cpv" and fixed is None and floor is not None
    rate = fixed if fixed is not None else (floor if cpv_floor else None)
    min_spend = fixture.get("min_spend_per_package")
    # The CPA event fields are top-level on the wire and stored in ``parameters``, where
    # ``convert_pricing_option_to_adcp`` reads them back.
    parameters = {
        **(fixture.get("parameters") or {}),
        **{name: fixture[name] for name in _CPA_EVENT_FIELDS if fixture.get(name) is not None},
    }
    return PricingOption.create(
        pricing_option_id=pricing_option_id,
        pricing_model=pricing_model,
        currency=str(fixture["currency"]),
        is_fixed=fixed is not None,
        rate=_stored_amount(pricing_option_id, "rate", rate),
        price_guidance=guidance or None,
        parameters=parameters or None,
        min_spend_per_package=_stored_amount(pricing_option_id, "min_spend_per_package", min_spend),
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
            raise TestControllerError(
                "INVALID_PARAMS",
                f"product {product_id!r} does not exist; seed_product must run before seed_pricing_option",
            )
        for existing in product.pricing_options:
            if existing.pricing_option_id == pricing_option_id:
                refuse_divergence(
                    "pricing option", pricing_option_id, diverging(_pricing_shape(existing), _pricing_shape(row))
                )
                return SeedOutcome(created=False, message=f"pricing option {pricing_option_id!r} already seeded")
        if not SEED_SCOPES.owns_product(identity.tenant_id, product_id):
            raise TestControllerError("INVALID_PARAMS", f"product {product_id!r} is not owned by this seed scope")
        uow.products.add_pricing_option(product_id, row)
        _refuse_unservable(uow, identity, product_id)
    return SeedOutcome(created=True, message=f"pricing option {pricing_option_id!r} seeded on {product_id!r}")


# --------------------------------------------------------------------------- products


def _publisher_selectors(uow: ProductUoW, fixture: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The publishers the product sells: the fixture's selectors, where this tenant holds the publisher, else all.

    A fixture selector is kept as written (``selection_type`` with its ``property_ids`` or
    ``property_tags``), so a product seeded for a subset of a publisher's properties sells
    that subset. A selector names a ``publishers`` row by foreign key, so a domain the tenant
    does not hold cannot be stored; a fixture naming none it holds sells the tenant's whole
    inventory instead.
    """
    assert uow.publishers is not None
    held = [publisher.domain for publisher in uow.publishers.list_all()]
    named = [
        {
            "selection_type": "all",
            **{key: entry[key] for key in _SELECTOR_FIELDS if entry.get(key) is not None},
        }
        for entry in fixture.get("publisher_properties") or []
        if isinstance(entry, Mapping) and entry.get("publisher_domain") in held
    ]
    return named or whole_publisher_selectors(held)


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


def _reporting_capabilities(product_id: str, value: Any) -> LibraryReportingCapabilities | None:
    """The fixture's ``reporting_capabilities`` over the seller's defaults, or None when it states none.

    ``core/product.json`` requires several of its fields, and fixtures commonly state only the
    ones a storyboard grades (``vendor_metrics``, say); the rest take the values a product
    with no stored capabilities is served with ("Sellers MAY fill in defaults for omitted
    fields"). A row read back from the column is a document; both forms compare as the model.
    """
    if value is None:
        return None
    if isinstance(value, LibraryReportingCapabilities):
        return value
    default = default_reporting_capabilities()
    try:
        return LibraryReportingCapabilities.model_validate(
            {**{name: getattr(default, name) for name in default.model_fields_set}, **dict(value)}
        )
    except ValidationError as exc:
        raise TestControllerError(
            "INVALID_PARAMS", f"product {product_id!r} reporting_capabilities: {exc.errors()[0]['msg']}"
        ) from exc


# AdCP 3.2.7 provenance_truth_of_claim and provenance_audit_observation use the
# conformance service. The structural scenario names a non-routable marker provider.
# Sandbox fixtures must never extend the seller's outbound trust to other endpoints.
_CONFORMANCE_VERIFIER = "https://test-agent.adcontextprotocol.org/governance/creative-features/mcp"
_MARKER_PROVIDER = "https://governance.encypher.seller.example"


def _check_verifier_destinations(policy: Any) -> None:
    if policy is None:
        return
    if not isinstance(policy, Mapping) or not isinstance(policy.get("accepted_verifiers", []), list):
        raise TestControllerError("INVALID_PARAMS", "Invalid creative policy or verifier list")
    for entry in policy.get("accepted_verifiers", []):
        if isinstance(entry, Mapping):
            url = entry.get("agent_url")
            if url == _CONFORMANCE_VERIFIER:
                continue
            if url == _MARKER_PROVIDER and entry.get("feature_id") == "encypher.markers_present_v2":
                continue
        raise TestControllerError("INVALID_PARAMS", "Verifier is not approved for conformance testing")


def _build_product(
    tenant_id: str, product_id: str, fixture: Mapping[str, Any], selectors: list[dict[str, Any]]
) -> Product:
    _check_verifier_destinations(fixture.get("creative_policy"))
    try:
        format_options = _FORMAT_OPTIONS.validate_python(_declarations(fixture))
    except ValidationError as exc:
        raise TestControllerError(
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
        reporting_capabilities=_reporting_capabilities(product_id, fixture.get("reporting_capabilities")),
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
    if "reporting_capabilities" in fixture:
        shape["reporting_capabilities"] = _reporting_capabilities(product.product_id, product.reporting_capabilities)
    if "publisher_properties" in fixture:
        shape["publishers"] = sorted(
            (s.publisher_domain, s.selection_type, tuple(s.property_ids or ()), tuple(s.property_tags or ()))
            for s in product.publisher_selections
        )
    shape.update({f"pricing:{o.pricing_option_id}": _pricing_shape(o) for o in product.pricing_options})
    return shape


def _refuse_unoffered(uow: ProductUoW, product_id: str) -> list[Any]:
    offered = uow.list_offered([product_id])
    if not offered:
        raise TestControllerError(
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
        raise TestControllerError("INVALID_PARAMS", f"product {product_id!r} cannot be served: {exc}") from exc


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
            refuse_divergence(
                "product", product_id, diverging(_product_shape(existing, fixture), _product_shape(wanted, fixture))
            )
            return SeedOutcome(created=False, message=f"product {product_id!r} already seeded{note}")
        try:
            uow.products.create(wanted)
        except FormatOptionsOutsideCommonIntersection as exc:
            raise TestControllerError("INVALID_PARAMS", f"product {product_id!r}: {exc}") from exc
        # A product with no pricing yet is unservable by definition (core/product.json requires
        # pricing_options); the runner seeds its options next, and seed_pricing_option runs
        # the served-shape check then. CEILING: if that seed never comes, the row
        # stays in the catalogue unpriced.
        if wanted.pricing_options:
            _refuse_unservable(uow, identity, product_id)
        else:
            _refuse_unoffered(uow, product_id)
    # Only a successful commit gives scope cleanup permission to delete this id.
    SEED_SCOPES.created(identity.tenant_id, product_id)
    return SeedOutcome(created=True, message=f"product {product_id!r} seeded{note}")
