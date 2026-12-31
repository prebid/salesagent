"""Targeting-aware discovery and acceptance of the resulting offer."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from adcp.types.domains.core.delivery_forecast import DeliveryForecast
from adcp.types.domains.core.targeting import TargetingOverlay
from adcp.types.domains.core.targeting_overlay_support import TargetingOverlaySupport
from adcp.types.domains.media_buy.get_products_targeting_resolution import ProductDiscoveryTargetingResolution

from src.adapters import get_adapter_class
from src.core.database.models import ConfiguredOffer
from src.core.database.models import Product as ProductRow
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.database.repositories.product import overlay_fields, price_terms
from src.core.database.repositories.uow import ProductUoW
from src.core.exceptions import AdCPProductExpiredError, AdCPProductUnavailableError, AdCPValidationError
from src.core.helpers.adapter_helpers import adapter_context_of, get_adapter_class_for_tenant
from src.core.product_conversion import convert_pricing_option_to_adcp
from src.core.resolved_identity import AccountIdentity, PublicIdentity
from src.core.schemas import CreateMediaBuyRequest, GetProductsRequest, Product
from src.core.schemas._base import TargetingInput

_COUNTRIES = {"united states": "US", "usa": "US", "canada": "CA", "united kingdom": "GB", "uk": "GB"}
_COUNTRY = re.compile(
    r"\b(?:deliver\s+)?only\s+in\s+(?:the\s+)?(united states|united kingdom|canada|usa|uk|us|ca|gb|(?-i:[A-Z]{2}))\b"
    r"|\b(US|CA|GB|UK)[ -]only\b",
    re.I,
)
_AGE = re.compile(r"\bonly\s+(?:to\s+)?(?:people\s+)?ages?\s+(\d{1,3})\s*(?:through|to|[-–])\s*(\d{1,3})\b", re.I)


def _hard_requirements(brief: str) -> dict[str, Any]:
    """Recognize explicit restrictions. A mere mention of a market or audience is insufficient."""
    targets: dict[str, Any] = {}
    for match in _COUNTRY.finditer(brief):
        if re.search(r"\bnot\s+$", brief[: match.start()], re.I):
            continue
        name = match[1] or match[2]
        country = _COUNTRIES.get(name.lower(), name.upper())
        if targets.setdefault("geo_countries", [country]) != [country]:
            raise AdCPValidationError(field="brief")
    for match in _AGE.finditer(brief):
        low, high = map(int, match.groups())
        value = {"age": {"min": low, "max": high, "include_unknown": False}}
        if low > high or high > 150 or targets.setdefault("demographics", value) != value:
            raise AdCPValidationError(field="brief")
    return targets


def _supported(targets: dict[str, Any], dimensions: frozenset[str]) -> bool:
    if not targets.keys() <= dimensions:
        return False
    demo = targets.get("demographics")
    if demo is None:
        return True
    return (
        isinstance(demo, dict)
        and set(demo) == {"age"}
        and isinstance(demo["age"], dict)
        and set(demo["age"]) <= {"min", "max", "include_unknown"}
    )


def _covered(product: Product | ProductRow, targets: dict[str, Any]) -> bool:
    countries = targets.get("geo_countries", [])
    return not product.countries or set(countries).issubset(product.countries)


def _forecast(product: Product, targets: dict[str, Any], expiry: datetime) -> DeliveryForecast:
    """Mock inventory assumes a million impressions per market, uniformly across ages 0 through 100."""
    markets = targets.get("geo_countries") or product.countries or ["worldwide"]
    age = targets.get("demographics", {}).get("age", {})
    low = age.get("min") or 0
    upper = age.get("max")
    if upper is not None and low > upper:
        raise AdCPValidationError(field="targeting_overlay.demographics.age")
    high = min(upper, 100) if upper is not None else 100
    available = round(1_000_000 * len(markets) * max(0, high - low + 1) / 101)
    return DeliveryForecast.model_validate(
        {
            "method": "modeled",
            "forecast_range_unit": "availability",
            "currency": product.pricing_options[0].currency,
            "points": [{"metrics": {"impressions": {"mid": available}}}],
            "valid_until": expiry,
        }
    )


def configure_products(
    req: GetProductsRequest, identity: PublicIdentity, products: list[Product]
) -> tuple[list[Product], ProductDiscoveryTargetingResolution | None]:
    inferred = _hard_requirements(req.brief or "")
    explicit = overlay_fields(req.targeting_overlay) if req.targeting_overlay else {}
    explicit = {k: v for k, v in explicit.items() if v is not None}
    for name in explicit.keys() & inferred.keys():
        if inferred.pop(name) != explicit[name]:
            raise AdCPValidationError(field="brief")
    targets = {**inferred, **explicit}
    requirements = req.required_overlay_support
    if not targets and not requirements and not req.required_media_buy_support:
        return products, None

    supported = get_adapter_class_for_tenant(identity.tenant).configured_targeting
    requested = set(requirements.model_fields_set) if requirements else set()
    # No adapter offers aggregate buy-level controls. Missing dimensions cannot match.
    if req.required_media_buy_support or not requested <= supported or not _supported(targets, supported):
        return [], None
    declaration = TargetingOverlaySupport.model_validate(
        {key: {"age": True} if key == "demographics" else True for key in supported}
    )
    scope = identity.replay_scope()
    if not scope:
        return [], None
    tenant_id, principal_id, account_id = scope
    expiry = datetime.now(UTC) + timedelta(hours=1)
    configured = []
    rows = []
    # Use the same bookable source terms at issuance and acceptance. Dynamic guidance
    # may have enriched the discovery DTO or even added a synthetic auction option.
    with ProductUoW(tenant_id) as catalog:
        assert catalog.products is not None
        bookable = {
            row.product_id: [convert_pricing_option_to_adcp(option) for option in row.pricing_options]
            for row in catalog.products.list_by_ids([p.product_id for p in products])
        }
    for product in products:
        if not _covered(product, targets) or product.is_custom or not bookable.get(product.product_id):
            continue
        product = product.model_copy(update={"pricing_options": bookable[product.product_id]})
        offer_id = f"offer_{uuid4().hex}"
        rows.append(
            ConfiguredOffer(
                tenant_id=tenant_id,
                offer_id=offer_id,
                principal_id=principal_id,
                account_id=account_id,
                product_id=product.product_id,
                targeting=targets,
                prices=price_terms(product.pricing_options),
                expires_at=expiry,
            )
        )
        configured.append(
            product.model_copy(
                update={
                    "product_id": offer_id,
                    "is_custom": True,
                    "expires_at": expiry,
                    "overlay_support": declaration,
                    "forecast": _forecast(product, targets, expiry),
                }
            )
        )
    if rows:
        with ProductUoW(tenant_id) as uow:
            assert uow.products is not None
            uow.products.issue_offers(rows)
    resolution = (
        ProductDiscoveryTargetingResolution(brief_targeting=TargetingOverlay.model_validate(inferred))
        if inferred
        else None
    )
    return configured, resolution


def booking_dimensions(identity: AccountIdentity, configs: AdapterConfigRepository | None) -> frozenset[str]:
    """Resolve the capability in the existing write transaction, preserving any revision lock."""
    assert configs is not None
    selected = adapter_context_of(identity.tenant, configs.find_by_tenant())
    return get_adapter_class(selected.adapter_type).configured_targeting


def accept_offers(
    req: CreateMediaBuyRequest,
    identity: AccountIdentity,
    offers: dict[str, ConfiguredOffer],
    products: dict[str, ProductRow],
    configs: AdapterConfigRepository | None,
) -> CreateMediaBuyRequest:
    """Recheck current authorization and prices. Preserve omission versus explicit null."""
    if not offers:
        return req
    dimensions = booking_dimensions(identity, configs)
    packages = []
    for index, package in enumerate(req.packages or []):
        offer = offers.get(package.product_id)
        if not offer:
            packages.append(package)
            continue
        field = f"packages[{index}].product_id"
        if offer.expires_at <= datetime.now(UTC):
            raise AdCPProductExpiredError(field=field)
        source = products.get(offer.product_id)
        if not source or (source.allowed_principal_ids and identity.principal_id not in source.allowed_principal_ids):
            raise AdCPProductUnavailableError(field=field)
        prices = price_terms([convert_pricing_option_to_adcp(option) for option in source.pricing_options])
        if prices != offer.prices:
            raise AdCPProductUnavailableError(field=field)
        patch = overlay_fields(package.targeting_overlay) if package.targeting_overlay else {}
        targets = {k: v for k, v in {**offer.targeting, **patch}.items() if v is not None}
        if not _supported(targets, dimensions) or not _covered(source, targets):
            raise AdCPProductUnavailableError(field=field)
        products[offer.offer_id] = source
        packages.append(package.model_copy(update={"targeting_overlay": TargetingInput.model_validate(targets)}))
    return req.model_copy(update={"packages": packages})
