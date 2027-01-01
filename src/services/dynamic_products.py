"""Dynamic product variant generation from signals agents.

This service handles:
1. Querying signals agents with buyer briefs
2. Generating product variants from signals
3. Managing variant lifecycle (creation, expiration, archival)

Architecture:
- Uses singleton SignalsAgentRegistry for all signal queries
- Registry handles multi-agent calls, auth, and MCP client management
- Deployment specified per AdCP spec (our agent_url as destination)
"""

import hashlib
import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from functools import partial

from sqlalchemy import select
from sqlalchemy.orm import attributes

from src.adapters.signal_targeting import (
    activation_key_can_target,
    merge_activation_key_targeting,
    targeting_settings_from_adapter_config,
)
from src.core.database.database_session import get_db_session
from src.core.database.models import PricingOption, Product, ProductPublisherSelection
from src.core.database.product_pricing import mapped_column_values, pricing_option_terms
from src.core.database.repositories.product import ProductRepository
from src.core.operator_errors import OperatorRefusal
from src.core.publisher_format_catalog import stored_declaration
from src.core.schemas import canonical_agent_url
from src.core.signals_agent_registry import get_signals_agent_registry

logger = logging.getLogger(__name__)


class VariantNameTooLong(ValueError):
    """The generated name exceeds the product column limit."""


async def generate_variants_for_brief(tenant_id: str, brief: str, our_agent_url: str | None = None) -> list[str]:
    """Persist variants from still-active templates. Never hold a transaction across the peer call."""
    from src.core.database.repositories.uow import ProductUoW

    with ProductUoW(tenant_id) as reader:
        assert reader.products is not None
        template_ids = reader.products.signal_template_ids()
    if not template_ids:
        return []

    try:
        signals = await get_signals_agent_registry().get_signals(brief=brief, tenant_id=tenant_id)
    except (OSError, RuntimeError):
        logger.exception("Could not fetch signals for tenant %s", tenant_id)
        return []
    if not signals:
        return []

    with ProductUoW(tenant_id) as writer:
        assert writer.products is not None
        adapter_config = writer.adapter_configs.find_by_tenant() if writer.adapter_configs else None
        targeting_key_ids, axe_include_key = targeting_settings_from_adapter_config(adapter_config)
        ids: list[str] = []
        for template in writer.products.list_dynamic_templates():
            if template.product_id not in template_ids or template.signals_agent_ids == []:
                continue
            variants = generate_variants_from_signals(
                writer.products,
                template,
                signals,
                brief,
                our_agent_url,
                targeting_key_ids=targeting_key_ids,
                axe_include_key=axe_include_key,
                max_variants=template.max_signals,
            )
            ids.extend(variant.product_id for variant in variants)
        return ids


def generate_variants_from_signals(
    products: ProductRepository,
    template: Product,
    signals: list[dict],
    brief: str,
    our_agent_url: str | None = None,
    targeting_key_ids: dict | None = None,
    axe_include_key: str | None = None,
    max_variants: int | None = None,
) -> list[Product]:
    """Generate product variants from template and signals.

    Takes the REPOSITORY, not a session. A session parameter is what made this
    module reach a real database out of a unit test: the module-level
    ``from ... import get_db_session`` binds the function object, so patching the
    attribute on ``database_session`` could not reach it, and whether the patch
    landed depended on whether anything earlier in the process had imported this
    module (salesagent-uvca5). A repository has no such seam -- the caller's UoW
    owns the session -- and ``uow.session`` is deprecated precisely so a session
    cannot be handed down from one.

    Args:
        products: Tenant-scoped ProductRepository from the caller's ProductUoW
        template: Dynamic product template
        signals: List of signal dicts from signals agent
        brief: Buyer's brief (for variant customization)
        our_agent_url: Our sales agent URL to match deployment (optional)
        max_variants: Stop after this many variants are generated or updated (optional)

    Returns:
        List of generated/updated Product variants
    """
    variants: list[Product] = []

    for signal in signals:
        if max_variants is not None and len(variants) >= max_variants:
            break
        try:
            # Extract activation key from signal for our deployment
            activation_key = extract_activation_key(signal, our_agent_url)
            if not activation_key:
                logger.warning(
                    f"No activation key found for signal {signal.get('signal_agent_segment_id')} "
                    f"matching our deployment {our_agent_url or 'any'}"
                )
                continue
            if not activation_key_can_target(activation_key, targeting_key_ids, axe_include_key):
                logger.warning(
                    f"Signal {signal.get('signal_agent_segment_id')} has an activation key that cannot "
                    f"be applied to GAM targeting for tenant; omitting its variant"
                )
                continue

            variant_id = generate_variant_id(template.product_id, activation_key)
            build = partial(
                create_variant_from_template,
                template,
                signal,
                activation_key,
                variant_id,
                brief,
                targeting_key_ids=targeting_key_ids,
                axe_include_key=axe_include_key,
            )
            variant, created = products.get_or_create_variant(template, variant_id, build)
            if created:
                variants.append(variant)
                continue
            # The stored key is the booking key, even after a concurrent insert.
            if (
                not variant.is_dynamic_variant
                or variant.parent_product_id != template.product_id
                or not activation_key_can_target(variant.activation_key, targeting_key_ids, axe_include_key)
            ):
                continue
            variant = repair_variant_from_template(
                variant,
                template,
                products,
                targeting_key_ids=targeting_key_ids,
                axe_include_key=axe_include_key,
            )
            _refresh_lifecycle(variant, template)
            variants.append(variant)
        except (VariantNameTooLong, OperatorRefusal):
            logger.exception("Skipping refused variant of template %s", template.product_id)

    return variants


def _agent_urls_match(left: object, right: object) -> bool:
    """Compare agent URLs by the shared canonical identity rule, falling back only for malformed input."""
    if left is None or right is None:
        return False
    try:
        return canonical_agent_url(left) == canonical_agent_url(right)
    except (TypeError, ValueError):
        return str(left) == str(right)


def extract_activation_key(signal: dict, our_agent_url: str | None = None) -> dict | None:
    """Extract activation key from signal response for our deployment.

    Per AdCP spec, there should only be one deployment which matches our agent_url.
    We look for the deployment that matches our URL (or any live deployment if URL not provided).

    Args:
        signal: Signal dict from signals agent response
        our_agent_url: Our sales agent URL to match deployment (optional)

    Returns:
        Activation key dict or None if not found
    """
    # Look for activation key in deployments
    deployments = signal.get("deployments", [])

    # If we have our agent URL, find the deployment that matches it
    if our_agent_url:
        for deployment in deployments:
            destination = deployment.get("destination") or {}
            deployment_url = deployment.get("agent_url") or destination.get("agent_url")
            if _agent_urls_match(deployment_url, our_agent_url):
                # Found our deployment
                if deployment.get("is_live") and deployment.get("activation_key"):
                    activation_key = deployment["activation_key"]

                    # Validate activation key has required fields
                    key_type = activation_key.get("type")
                    if key_type == "key_value":
                        if "key" in activation_key and "value" in activation_key:
                            return activation_key
                    elif key_type == "segment_id":
                        if "segment_id" in activation_key:
                            return activation_key

    # Fallback only when we do not know our agent URL. When our URL is known, a live key
    # for a different destination must not be used as if it targeted us.
    if our_agent_url:
        return None

    for deployment in deployments:
        if deployment.get("is_live") and deployment.get("activation_key"):
            activation_key = deployment["activation_key"]

            # Validate activation key has required fields
            key_type = activation_key.get("type")
            if key_type == "key_value":
                if "key" in activation_key and "value" in activation_key:
                    return activation_key
            elif key_type == "segment_id":
                if "segment_id" in activation_key:
                    return activation_key

    return None


def generate_variant_id(template_id: str, activation_key: dict) -> str:
    """Generate deterministic variant ID from template and activation key.

    Args:
        template_id: Template product ID
        activation_key: Activation key dict

    Returns:
        Variant product ID
    """
    # Create deterministic hash from activation key
    if activation_key.get("type") == "key_value":
        hash_input = f"{activation_key['key']}:{activation_key['value']}"
    elif activation_key.get("type") == "segment_id":
        hash_input = f"segment:{activation_key['segment_id']}"
    else:
        hash_input = str(activation_key)

    hash_suffix = hashlib.md5(hash_input.encode()).hexdigest()[:8]

    return f"{template_id}__variant_{hash_suffix}"


_INVENTORY_CONFIG_KEYS = ("targeted_ad_unit_ids", "targeted_placement_ids", "include_descendants")


def _has_gam_inventory(config: dict | None) -> bool:
    if not config:
        return False
    return bool(config.get("targeted_ad_unit_ids") or config.get("targeted_placement_ids"))


def _template_inventory_config(template: Product) -> dict:
    effective = template.effective_implementation_config
    return {key: effective[key] for key in _INVENTORY_CONFIG_KEYS if key in effective}


def _variant_targeting_needs_repair(
    variant: Product,
    template: Product,
    targeting_key_ids: dict | None,
    axe_include_key: str | None,
) -> tuple[bool, dict | None]:
    """Whether *variant* needs its signal targeting merged, and the merged config."""
    activation_key = variant.activation_key
    if not activation_key_can_target(activation_key, targeting_key_ids, axe_include_key):
        return False, None
    base_config = variant.implementation_config or template.effective_implementation_config
    merged = merge_activation_key_targeting(base_config, activation_key, targeting_key_ids, axe_include_key)
    return merged != (variant.implementation_config or {}), merged


def repair_variant_from_template(
    variant: Product,
    template: Product,
    products: ProductRepository,
    *,
    targeting_key_ids: dict | None = None,
    axe_include_key: str | None = None,
) -> Product:
    """Fill in the template data a legacy variant was stored without (#2291).

    Preserve negotiated pricing and seller inventory. Visibility follows the
    current template when the catalogue is read, even without fresh signals.

    Calls that find something to fill re-read the variant under a row lock
    (``ProductRepository.lock_for_pricing_repair``) before writing, so two app
    instances repairing the same legacy variant cannot both insert the same
    pricing rows and trip ``uq_pricing_options_option_id``. The variant must be
    read with ``pricing_options`` loaded (``get_by_id_with_pricing`` or
    ``list_for_offer``); the returned row is the one carrying the repair.

    A variant whose activation key cannot be resolved through the tenant's key
    mapping is left unchanged; callers must not offer it (the catalogue read
    filters it out before conversion).
    """
    if variant.activation_key and not activation_key_can_target(
        variant.activation_key, targeting_key_ids, axe_include_key
    ):
        return variant
    template_channels: list[str] = getattr(template, "channels", None) or []
    needs_channels = not getattr(variant, "channels", None) and bool(template_channels)
    needs_targeting, _ = _variant_targeting_needs_repair(variant, template, targeting_key_ids, axe_include_key)
    template_inventory = _template_inventory_config(template)
    needs_inventory = (
        not variant.inventory_profile_id
        and not _has_gam_inventory(variant.implementation_config)
        and _has_gam_inventory(template_inventory)
    )
    if not needs_channels and variant.pricing_options and not needs_targeting and not needs_inventory:
        return variant
    locked = products.lock_for_pricing_repair(variant.product_id)
    if locked is None:
        return variant
    if needs_channels and not getattr(locked, "channels", None):
        locked.channels = list(template_channels)
    if (
        not locked.inventory_profile_id
        and not _has_gam_inventory(locked.implementation_config)
        and _has_gam_inventory(template_inventory)
    ):
        locked.implementation_config = {**(locked.implementation_config or {}), **template_inventory}
    if not locked.pricing_options:
        locked.pricing_options = _pricing_options_from_template(template, locked.product_id)
    if locked.activation_key:
        base_config = locked.implementation_config or template.effective_implementation_config
        merged = merge_activation_key_targeting(base_config, locked.activation_key, targeting_key_ids, axe_include_key)
        if merged != (locked.implementation_config or {}):
            locked.implementation_config = merged
    return locked


def _pricing_options_from_template(template: Product, variant_id: str) -> list[PricingOption]:
    """New PricingOption rows copying *template*'s pricing options onto *variant_id* (#2291)."""
    return [
        PricingOption.create(
            tenant_id=template.tenant_id,
            product_id=variant_id,
            pricing_option_id=option.pricing_option_id,
            **pricing_option_terms(option),
        )
        for option in template.pricing_options
    ]


# Identity, lifecycle, access and the effective profile data are handled explicitly.
_VARIANT_OWNED_COLUMNS = frozenset(
    {
        "tenant_id",
        "product_id",
        "format_ids",
        "format_options",
        "inventory_profile_id",
        "implementation_config",
        "name",
        "description",
        "allowed_principal_ids",
        "is_custom",
        "is_dynamic",
        "is_dynamic_variant",
        "parent_product_id",
        "activation_key",
        "signal_metadata",
        "last_synced_at",
        "expires_at",
        "archived_at",
        "created_at",
        "updated_at",
        "signals_agent_ids",
        "max_signals",
        "variant_ttl_days",
        "variant_name_template",
        "variant_description_template",
    }
)


def create_variant_from_template(
    template: Product,
    signal: dict,
    activation_key: dict,
    variant_id: str,
    brief: str,
    *,
    targeting_key_ids: dict | None = None,
    axe_include_key: str | None = None,
) -> Product:
    """Create a new product variant from template.

    Args:
        template: Dynamic product template
        signal: Signal dict from signals agent
        activation_key: Activation key for targeting
        variant_id: Generated variant ID
        brief: Buyer's brief (for customization)

    Returns:
        New Product variant
    """
    name = customize_name(template.name, signal, activation_key, template.variant_name_template)
    limit = Product.name.property.columns[0].type.length
    if len(name) > limit:
        raise VariantNameTooLong(f"Generated name exceeds {limit} characters")

    # Keep the effective profile snapshot used for GAM booking, including
    # its publisher selectors. A variant does not retain a live profile link.
    contract = template.format_contract
    variant = Product(
        **mapped_column_values(template, _VARIANT_OWNED_COLUMNS),
        tenant_id=template.tenant_id,
        product_id=variant_id,
        name=name,
        description=customize_description(
            template.description, signal, activation_key, brief, template.variant_description_template
        ),
        format_ids=None if contract.format_options else deepcopy(list(contract.format_ids) or None),
        format_options=[stored_declaration(d) for d in contract.format_options] if contract.format_options else None,
        implementation_config=merge_activation_key_targeting(
            template.effective_implementation_config,
            activation_key,
            targeting_key_ids,
            axe_include_key,
        ),
        publisher_selections=ProductPublisherSelection.from_selectors(
            template.tenant_id, template.stored_publisher_properties
        ),
        pricing_options=_pricing_options_from_template(template, variant_id),
        is_custom=False,
        is_dynamic=False,
        is_dynamic_variant=True,
        parent_product_id=template.product_id,
        activation_key=deepcopy(activation_key),
        signal_metadata={
            key: deepcopy(signal.get(key))
            for key in (
                "signal_agent_segment_id",
                "name",
                "description",
                "data_provider",
                "coverage_percentage",
            )
        },
    )
    _refresh_lifecycle(variant, template)
    return variant


def _refresh_lifecycle(variant: Product, template: Product) -> None:
    now = datetime.now(UTC)
    variant.last_synced_at = now
    expires_at = now + timedelta(days=template.variant_ttl_days or 30)
    if not variant.expires_at or variant.expires_at < expires_at:
        variant.expires_at = expires_at


def customize_name(
    template_name: str, signal: dict, activation_key: dict, variant_name_template: str | None = None
) -> str:
    """Customize product name for variant using template string or default pattern.

    Args:
        template_name: Base product name
        signal: Signal dict
        activation_key: Activation key
        variant_name_template: Optional template string with macros (e.g., "{{name}} - {{signal.name}}")

    Returns:
        Customized name

    Available macros:
        {{name}} - Product name
        {{signal.name}} - Signal name
        {{signal.description}} - Signal description
        {{activation_key.key}} - Activation key name (for key_value type)
        {{activation_key.value}} - Activation key value (for key_value type)
        {{activation_key.segment_id}} - Segment ID (for segment_id type)
    """
    # If custom template provided, use it
    if variant_name_template:
        # Build macro context
        context = {
            "name": template_name,
            "signal": {
                "name": signal.get("name", ""),
                "description": signal.get("description", ""),
                "data_provider": signal.get("data_provider", ""),
                "coverage_percentage": signal.get("coverage_percentage", ""),
            },
            "activation_key": {
                "key": activation_key.get("key", ""),
                "value": activation_key.get("value", ""),
                "segment_id": activation_key.get("segment_id", ""),
            },
        }

        # Simple macro substitution (supports {{field}} and {{object.field}})
        result = variant_name_template
        for key, value in context.items():
            if isinstance(value, dict):
                # Handle nested access like {{signal.name}}
                for subkey, subvalue in value.items():
                    result = result.replace(f"{{{{{key}.{subkey}}}}}", str(subvalue))
            else:
                # Handle simple access like {{name}}
                result = result.replace(f"{{{{{key}}}}}", str(value))

        return result

    # Default pattern: append signal name
    signal_name = signal.get("name", "")

    if signal_name:
        return f"{template_name} - {signal_name}"

    # Fallback: use activation key
    if activation_key.get("type") == "key_value":
        return f"{template_name} - {activation_key['key']}={activation_key['value']}"
    elif activation_key.get("type") == "segment_id":
        return f"{template_name} - Segment {activation_key['segment_id']}"

    return template_name


def customize_description(
    template_description: str | None,
    signal: dict,
    activation_key: dict,
    brief: str,
    variant_description_template: str | None = None,
) -> str | None:
    """Customize product description for variant using template string or default pattern.

    Args:
        template_description: Base product description
        signal: Signal dict
        activation_key: Activation key
        brief: Buyer's brief
        variant_description_template: Optional template string with macros

    Returns:
        Customized description

    Available macros:
        {{description}} - Product description
        {{signal.name}} - Signal name
        {{signal.description}} - Signal description
        {{signal.data_provider}} - Signal data provider
        {{signal.coverage_percentage}} - Signal coverage percentage
        {{activation_key.key}} - Activation key name (for key_value type)
        {{activation_key.value}} - Activation key value (for key_value type)
    """
    # If custom template provided, use it
    if variant_description_template:
        # Build macro context
        context = {
            "description": template_description or "",
            "signal": {
                "name": signal.get("name", ""),
                "description": signal.get("description", ""),
                "data_provider": signal.get("data_provider", ""),
                "coverage_percentage": signal.get("coverage_percentage", ""),
            },
            "activation_key": {
                "key": activation_key.get("key", ""),
                "value": activation_key.get("value", ""),
                "segment_id": activation_key.get("segment_id", ""),
            },
        }

        # Simple macro substitution (supports {{field}} and {{object.field}})
        result = variant_description_template
        for key, value in context.items():
            if isinstance(value, dict):
                # Handle nested access like {{signal.name}}
                for subkey, subvalue in value.items():
                    result = result.replace(f"{{{{{key}.{subkey}}}}}", str(subvalue))
            else:
                # Handle simple access like {{description}}
                result = result.replace(f"{{{{{key}}}}}", str(value))

        return result if result else None

    # Default pattern: append signal description to product description
    if not template_description:
        # Generate description from signal if template has none
        signal_desc = signal.get("description", "")
        if signal_desc:
            return signal_desc
        return None

    # Append signal description to product description
    # Buyers see this as integrated targeting, not a separate "signal"
    signal_desc = signal.get("description", "")
    if signal_desc:
        return f"{template_description}\n\n{signal_desc}"

    return template_description


def archive_expired_variants(tenant_id: str | None = None) -> int:
    """Archive expired dynamic product variants.

    Args:
        tenant_id: Optional tenant ID to limit archival

    Returns:
        Number of variants archived
    """
    archived_count = 0

    with get_db_session() as session:
        # Find expired variants
        stmt = select(Product).filter(
            Product.is_dynamic_variant, Product.archived_at.is_(None), Product.expires_at < datetime.now(UTC)
        )

        if tenant_id:
            stmt = stmt.filter_by(tenant_id=tenant_id)

        expired_variants = session.scalars(stmt).all()

        for variant in expired_variants:
            variant.archived_at = datetime.now(UTC)
            attributes.flag_modified(variant, "archived_at")
            archived_count += 1
            logger.info(f"Archived expired variant {variant.product_id}")

        session.commit()

    return archived_count
