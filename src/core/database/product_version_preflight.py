"""Read-only preflight for the product-version migration on its predecessor schema."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Connection, text

from src.core.adapter_product import PublishedOffer, product_config_for
from src.core.exceptions import AdCPSalesAgentError


class BookingEvidence(BaseModel):
    tenant_id: str
    media_buy_id: str
    package_id: str
    source: str = Field(min_length=1, pattern=r"\S")
    terms: PublishedOffer


def _index_evidence(evidence: list[object], errors: list[str]) -> dict[tuple[str, str, str], BookingEvidence]:
    packages = {}
    for index, raw in enumerate(evidence):
        try:
            item = BookingEvidence.model_validate(raw)
        except ValidationError as exc:
            fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
            errors.append(f"evidence row {index}: missing or invalid {fields}")
            continue
        key = (item.tenant_id, item.media_buy_id, item.package_id)
        if key in packages:
            errors.append(f"{key}: conflicting booking evidence")
        packages[key] = item
    return packages


def _matches_purchase(item: BookingEvidence, held: Mapping[str, Any], placed: list[str]) -> bool:
    offer = item.terms
    required = {"name", "delivery_type", "property_targeting_allowed", "format_ids", "format_options", "placements"}
    product_id = held.get("product_id")
    recorded_owner = held.get("connection_id")
    if (
        not required.issubset(offer.product)
        or offer.product.get("tenant_id") != item.tenant_id
        or not product_id
        or offer.product.get("product_id") != product_id
        or not offer.connections
        or (
            recorded_owner is not None
            and (not isinstance(recorded_owner, str) or recorded_owner not in offer.connections)
        )
        or not set(placed).issubset(offer.connections)
    ):
        return False

    price = held.get("pricing_info") or {}
    if not isinstance(price, Mapping):
        return False
    fields = {"pricing_model", "currency", "is_fixed", "rate"}
    selected = held.get("pricing_option_id")
    for option in offer.pricing_options:
        if (
            option.get("tenant_id") != item.tenant_id
            or option.get("product_id") != product_id
            or not fields.union({"pricing_option_id"}).issubset(option)
        ):
            return False
    return any(
        (selected is None or option["pricing_option_id"] == selected)
        and all(option[field] == price[field] for field in fields.intersection(price))
        for option in offer.pricing_options
    )


def _mapping_error(
    adapter: str | None, owner: str, document: dict[str, Any], published_adapter: str | None = None
) -> str | None:
    if adapter is None:
        return f"unknown connection {owner}"
    try:
        product_config_for(adapter, document, published_adapter=published_adapter)
    except (AdCPSalesAgentError, ValidationError, ValueError) as exc:
        return f"{owner} rejected its product document ({type(exc).__name__})"
    return None


def _placement_source_errors(bind: Connection, adapters: dict[tuple[str, str], str]) -> list[str]:
    """Validate the stored catalog mappings and require package attribution for each order receipt."""
    errors: list[str] = []
    for tenant, product, owner, document in bind.execute(
        text("SELECT tenant_id,product_id,connection_id,config_document FROM product_connections ORDER BY 1,2,3")
    ):
        if error := _mapping_error(adapters.get((tenant, owner)), owner, document):
            errors.append(f"current product {(tenant, product)}: {error}")

    orphan_orders = bind.execute(
        text("""
            SELECT b.tenant_id, b.media_buy_id, b.connection_id FROM media_buy_placements b
            WHERE NOT EXISTS (SELECT 1 FROM package_placements p
                              WHERE (p.media_buy_id,p.connection_id)=(b.media_buy_id,b.connection_id))
            ORDER BY 1,2,3
        """)
    )
    errors.extend(f"{tuple(row)}: order placement has no historical package attribution" for row in orphan_orders)

    return errors


def historical_bindings(bind: Connection, evidence: list[object]) -> list[BookingEvidence]:
    """Collect all missing/conflicting evidence before installing any schema or updating data."""
    errors: list[str] = []
    packages = _index_evidence(evidence, errors)

    adapters = {
        (tenant, connection): adapter
        for tenant, connection, adapter in bind.execute(
            text("SELECT tenant_id, connection_id, adapter_type FROM ad_server_connections")
        )
    }

    errors.extend(_placement_source_errors(bind, adapters))

    accepted = []
    for tenant, buy, package, config, placed in bind.execute(
        text("""
            SELECT b.tenant_id, p.media_buy_id, p.package_id, p.package_config,
                   ARRAY(SELECT pp.connection_id FROM package_placements pp
                         WHERE (pp.media_buy_id,pp.package_id)=(p.media_buy_id,p.package_id))
            FROM media_packages p JOIN media_buys b USING (media_buy_id) ORDER BY 1,2,3
        """)
    ):
        key = (tenant, buy, package)
        item = packages.pop(key, None)
        product_id = config.get("product_id") if isinstance(config, Mapping) else None
        if not isinstance(product_id, str) or not product_id.strip():
            errors.append(f"{key}: missing or malformed explicit product attribution")
            continue
        if item is None:
            errors.append(f"{key}: no booking-time evidence for terms and connection mappings")
            continue
        if not isinstance(config, Mapping) or not _matches_purchase(item, config, placed):
            errors.append(f"{key}: incomplete or inconsistent booking-time terms, prices or placement owner")
            continue
        for owner, mapping in item.terms.connections.items():
            if error := _mapping_error(adapters.get((tenant, owner)), owner, mapping.document, mapping.adapter_key):
                errors.append(f"{key}: {error}")
        accepted.append(item)
    errors.extend(f"{key}: no matching historical package" for key in packages)
    if errors:
        raise RuntimeError("Product version preflight failed:\n" + "\n".join(errors))
    return accepted
