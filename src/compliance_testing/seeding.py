"""The ``seed_*`` scenarios, written through the same repositories and units of work production reads.

Semantics follow ``comply-test-controller.mdx`` § "Seeding semantics and ordering":

- a second seed with the same id and an EQUIVALENT fixture succeeds and writes nothing;
- a second seed with a DIVERGING fixture is ``INVALID_PARAMS`` naming the fields, never a
  silent merge;
- ``seed_pricing_option`` for a product that was not seeded first is ``INVALID_PARAMS``.

KNOWN CEILINGS, each a deliberate limit rather than an oversight:

- Seed ownership and the accepted fixture are committed with the product. Only sandbox
  calls by its principal can see it. Correlation IDs carry no lifecycle authority.
- A product fixture maps onto the columns this seller stores. Fields with no column
  (``collections``, ``signal_targeting_options``, ``demographic_targeting``, ...) are
  accepted and reported back in ``message`` as not applied, rather than refused, so the
  storyboard grades the behaviour that follows instead of stopping at seeding.
- The account natural key is (brand, operator, sandbox): ``operator_unit`` has no column, so
  a fixture whose key an existing account already holds is satisfied by that account.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from adcp.server import TestControllerError
from adcp.types import PricingOption as LibraryPricingOption
from adcp.types import ReportingCapabilities as LibraryReportingCapabilities
from adcp.types.domains.core.product import Product as LibraryProduct
from adcp.types.domains.core.product_format_declaration import ProductFormatDeclaration as LibraryFormatDeclaration
from pydantic import BaseModel, TypeAdapter, ValidationError

from src.core.creative_agent_registry import PUBLIC_DEFAULT_AGENT_URL
from src.core.database.models import PricingOption, Product
from src.core.database.repositories.uow import ProductUoW
from src.core.format_satisfaction import FormatOptionsOutsideCommonIntersection
from src.core.json_validators import validate_json_schema
from src.core.product_conversion import convert_product_model_to_schema, default_reporting_capabilities
from src.core.resolved_identity import AccountIdentity
from src.services.tenant_provisioning import build_seed_product, whole_publisher_selectors

_FORMAT_OPTIONS = TypeAdapter(list[LibraryFormatDeclaration])
_PRICING_OPTION: TypeAdapter[Any] = TypeAdapter(LibraryPricingOption)

#: Product-fixture fields stored on a column, read off the fixture as given.
_PRODUCT_COLUMNS = (
    "channels",
    "creative_policy",
    "property_targeting_allowed",
    "collections",
    "collection_targeting_allowed",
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


@contextmanager
def validate_fixture(label: str) -> Iterator[None]:
    """Translate SDK validation failures at the scenario boundary."""
    try:
        yield
    except ValidationError as exc:
        raise TestControllerError("INVALID_PARAMS", f"{label}: {exc.errors()[0]['msg']}") from exc


def validate_id(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 100:
        raise TestControllerError("INVALID_PARAMS", f"{field} must be a nonempty string of at most 100 characters")


def validate_fields(model: type[BaseModel], fixture: Mapping[str, Any], fields: tuple[str, ...]) -> None:
    """Apply the pinned field types to a partial fixture before writing even an unpriced row."""
    if not isinstance(fixture, Mapping):
        raise TestControllerError("INVALID_PARAMS", "fixture must be an object")
    for name in fields:
        if name in fixture:
            with validate_fixture(name):
                TypeAdapter(model.model_fields[name].rebuild_annotation()).validate_python(fixture[name])


def fixture_changes(stored: Mapping[str, Any], wanted: Mapping[str, Any]) -> list[str]:
    """Report extra, missing and changed keys, including fields with no mapped column."""
    return sorted(
        key
        for key in stored.keys() | wanted.keys()
        if key not in stored or key not in wanted or stored[key] != wanted[key]
    )


def diverging(stored: Mapping[str, Any], wanted: Mapping[str, Any]) -> list[str]:
    return sorted(field for field, value in wanted.items() if stored.get(field) != value)


def refuse_divergence(kind: str, entity_id: str, fields: list[str]) -> None:
    if fields:
        raise TestControllerError(
            "INVALID_PARAMS",
            f"{kind} {entity_id!r} already exists with a different fixture (diverging: {', '.join(fields)}); "
            "re-seeding does not merge, use a force_* scenario to change state",
        )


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
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise TestControllerError("INVALID_PARAMS", f"Invalid {name}") from exc
    if not amount.is_finite() or abs(amount) >= 100_000_000:
        raise TestControllerError("INVALID_PARAMS", f"{name} exceeds the stored amount range")
    if amount != amount.quantize(_STORED_SCALE):
        raise TestControllerError(
            "INVALID_PARAMS",
            f"pricing option {pricing_option_id!r}: {name} {value} has more precision than this seller stores "
            "(two decimal places)",
        )
    return amount


def _pricing_row(pricing_option_id: str, fixture: Mapping[str, Any]) -> PricingOption:
    """The stored row for a wire ``PricingOption`` fixture (the inverse of ``convert_pricing_option_to_adcp``)."""
    validate_id(pricing_option_id, "pricing_option_id")
    if not isinstance(fixture, Mapping):
        raise TestControllerError("INVALID_PARAMS", "pricing option must be an object")
    with validate_fixture(f"pricing option {pricing_option_id!r}"):
        _PRICING_OPTION.validate_python({**fixture, "pricing_option_id": pricing_option_id})
    pricing_model = str(fixture["pricing_model"]).lower()
    fixed = fixture.get("fixed_price")
    floor = fixture.get("floor_price")
    if fixed is None and floor is None:
        raise TestControllerError("INVALID_PARAMS", "An auction pricing option requires floor_price")
    for field in ("price_guidance", "parameters"):
        if fixture.get(field) is not None and not isinstance(fixture[field], Mapping):
            raise TestControllerError("INVALID_PARAMS", f"{field} must be an object")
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
    row = PricingOption.create(
        pricing_option_id=pricing_option_id,
        pricing_model=pricing_model,
        currency=str(fixture["currency"]),
        is_fixed=fixed is not None,
        rate=_stored_amount(pricing_option_id, "rate", rate),
        price_guidance=guidance or None,
        parameters=parameters or None,
        min_spend_per_package=_stored_amount(pricing_option_id, "min_spend_per_package", min_spend),
    )

    # Inline fixtures carry the selector inside the object, standalone calls carry it outside.
    row.seed_fixture = {key: value for key, value in fixture.items() if key != "pricing_option_id"}
    return row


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
    validate_id(product_id, "product_id")
    row = _pricing_row(pricing_option_id, fixture)
    with ProductUoW(identity.tenant_id) as uow:
        assert uow.products is not None
        uow.products.lock_seed("product", product_id)
        product = uow.products.get_by_id_with_pricing(product_id)
        if product is None:
            raise TestControllerError(
                "INVALID_PARAMS",
                f"product {product_id!r} does not exist; seed_product must run before seed_pricing_option",
            )
        if product.seed_principal_id is None:
            raise TestControllerError("INVALID_PARAMS", "seed_product must create the product before pricing")
        if (product.seed_principal_id, product.seed_account_id) != (identity.principal_id, identity.account.account_id):
            raise TestControllerError("NOT_FOUND", "seeded product not found")
        for existing in product.pricing_options:
            if existing.pricing_option_id == pricing_option_id:
                changed = diverging(_pricing_shape(existing), _pricing_shape(row))
                if existing.seed_fixture is not None:
                    changed.extend(fixture_changes(existing.seed_fixture, row.seed_fixture or {}))
                refuse_divergence("pricing option", pricing_option_id, sorted(set(changed)))
                return SeedOutcome(created=False, message=f"pricing option {pricing_option_id!r} already seeded")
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


def _reporting_capabilities(product_id: str, value: Any) -> dict[str, Any] | None:
    """The fixture's ``reporting_capabilities`` over the seller's defaults, or None when it states none.

    ``core/product.json`` requires several of its fields, and fixtures commonly state only the
    ones a storyboard grades (``vendor_metrics``, say); the rest take the values a product
    with no stored capabilities is served with ("Sellers MAY fill in defaults for omitted
    fields"). Store the validated document in the same shape the JSON column returns.
    """
    if value is None:
        return None
    default = default_reporting_capabilities()
    with validate_fixture(f"product {product_id!r} reporting_capabilities"):
        return validate_json_schema(
            {**{name: getattr(default, name) for name in default.model_fields_set}, **dict(value)},
            LibraryReportingCapabilities,
        )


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
    with validate_fixture(f"product {product_id!r} format_options"):
        format_options = _FORMAT_OPTIONS.validate_python(_declarations(fixture))
    pricing = []
    ids = set()
    options = fixture.get("pricing_options", [])
    if not isinstance(options, list):
        raise TestControllerError("INVALID_PARAMS", "pricing_options must be an array")
    for option in options:
        if not isinstance(option, Mapping):
            raise TestControllerError("INVALID_PARAMS", "Each pricing option must be an object")
        option_id = option.get("pricing_option_id", "")
        validate_id(option_id, "pricing_option_id")
        if option_id in ids:
            raise TestControllerError("INVALID_PARAMS", "Duplicate pricing_option_id")
        ids.add(option_id)
        pricing.append(_pricing_row(option_id, option))
    product = build_seed_product(
        tenant_id=tenant_id,
        product_id=product_id,
        name=fixture.get("name") or product_id,
        description=fixture.get("description") or f"Seeded compliance fixture {product_id}",
        format_options=format_options,
        targeting_template={},
        delivery_type=fixture.get("delivery_type") or "non_guaranteed",
        creative_policy=fixture.get("creative_policy"),
        publisher_selectors=selectors,
        pricing_options=pricing,
    )
    product.reporting_capabilities = _reporting_capabilities(product_id, fixture.get("reporting_capabilities"))
    for column in _PRODUCT_COLUMNS:
        if column in fixture and column != "creative_policy":
            setattr(product, column, fixture[column])
    return product


def _refuse_unoffered(uow: ProductUoW, product: Product) -> None:
    """Validate publisher authorization independently of whether pricing has arrived."""
    assert uow.publishers is not None
    catalog = uow.publishers.catalog(datetime.now(UTC))
    if not product.resolve_publisher_properties(catalog.refs):
        raise TestControllerError(
            "INVALID_PARAMS",
            f"product {product.product_id!r} would not be offered: no publisher of this tenant authorizes it",
        )


def _refuse_unservable(uow: ProductUoW, identity: AccountIdentity, product_id: str) -> None:
    """Refuse a seed ``get_products`` could not serve, before it commits.

    "The controller MUST make the seeded product discoverable via ``get_products``", and a
    row the read path cannot convert would fail every later ``get_products`` in the tenant,
    so the seed is checked through the same read and conversion production uses.
    """
    offered = uow.list_offered([product_id], sandbox_principal_id=identity.principal_id)
    if not offered:
        raise TestControllerError("INVALID_PARAMS", f"product {product_id!r} would not be offered")
    try:
        convert_product_model_to_schema(
            offered[0].product, identity.tenant.ad_server, publisher_properties=offered[0].publisher_properties
        )
    except (ValueError, ValidationError) as exc:
        raise TestControllerError("INVALID_PARAMS", f"product {product_id!r} cannot be served: {exc}") from exc


def seed_product(identity: AccountIdentity, product_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *product_id* from *fixture*, or confirm an equivalent one."""
    validate_id(product_id, "product_id")
    validate_fields(
        LibraryProduct,
        fixture,
        (
            "delivery_type",
            "channels",
            "name",
            "description",
            "creative_policy",
            "is_custom",
            "property_targeting_allowed",
            "collections",
            "collection_targeting_allowed",
            "signal_targeting_allowed",
        ),
    )
    if "collections" in fixture and (
        not fixture["collections"] or any(not entry.get("collection_ids") for entry in fixture["collections"])
    ):
        raise TestControllerError("INVALID_PARAMS", "collections require concrete collection_ids")
    if len(fixture.get("name") or "") > 200:
        raise TestControllerError("INVALID_PARAMS", "Product name exceeds 200 characters")
    if "reporting_capabilities" in fixture and not isinstance(fixture["reporting_capabilities"], Mapping):
        raise TestControllerError("INVALID_PARAMS", "reporting_capabilities must be an object")
    if "publisher_properties" in fixture and not isinstance(fixture["publisher_properties"], list):
        raise TestControllerError("INVALID_PARAMS", "publisher_properties must be an array")
    unapplied = sorted(set(fixture) - _PRODUCT_BUILT - set(_PRODUCT_COLUMNS))
    note = f"; fields not applied (no column): {', '.join(unapplied)}" if unapplied else ""
    with ProductUoW(identity.tenant_id) as uow:
        assert uow.products is not None
        uow.products.lock_seed("product", product_id)
        existing = uow.products.get_by_id_with_pricing(product_id)
        if existing is not None:
            if (existing.seed_principal_id, existing.seed_account_id) != (
                identity.principal_id,
                identity.account.account_id,
            ):
                raise TestControllerError("NOT_FOUND", "seeded product not found")
            refuse_divergence("product", product_id, fixture_changes(existing.seed_fixture or {}, fixture))
            return SeedOutcome(created=False, message=f"product {product_id!r} already seeded{note}")
        wanted = _build_product(identity.tenant_id, product_id, fixture, _publisher_selectors(uow, fixture))
        wanted.seed_principal_id = identity.principal_id
        wanted.seed_account_id = identity.account.account_id
        wanted.seed_fixture = dict(fixture)
        try:
            uow.products.create(wanted)
        except FormatOptionsOutsideCommonIntersection as exc:
            raise TestControllerError("INVALID_PARAMS", f"product {product_id!r}: {exc}") from exc
        _refuse_unoffered(uow, wanted)
        if wanted.pricing_options:
            _refuse_unservable(uow, identity, product_id)
    return SeedOutcome(created=True, message=f"product {product_id!r} seeded{note}")
