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
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import attributes

from src.adapters.signal_targeting import (
    activation_key_can_target,
    merge_activation_key_targeting,
    targeting_settings_from_adapter_config,
)
from src.core.database.database_session import get_db_session
from src.core.database.models import PricingOption, Product, ProductPublisherSelection
from src.core.database.repositories.product import ProductRepository
from src.core.publisher_format_catalog import stored_declaration
from src.core.schemas import canonical_agent_url
from src.core.signals_agent_registry import get_signals_agent_registry

logger = logging.getLogger(__name__)


async def generate_variants_for_brief(tenant_id: str, brief: str, our_agent_url: str | None = None) -> list[str]:
    """Generate product variants from signals agents based on buyer's brief.

    Uses the singleton SignalsAgentRegistry which handles:
    - Multi-agent queries (all configured agents for tenant)
    - MCP client management and connection pooling
    - Auth handling per agent

    Args:
        tenant_id: Tenant ID
        brief: Buyer's brief text
        our_agent_url: Our sales agent URL for deployment specification (optional)

    Returns:
        IDs of Product variants (newly created or existing), in template order.

    Rows are not returned: the UoW commits and closes before this function
    returns, and no session in this codebase sets ``expire_on_commit=False``,
    so an ORM row read after the block raises DetachedInstanceError. Callers
    re-read the variants through their own UoW while converting them (#2291).
    """
    variants = []

    # IMPORTED HERE, NOT AT MODULE LEVEL, and this is the fix rather than a style
    # choice (salesagent-uvca5). ``patch`` rebinds an attribute on a module; a
    # module-level ``from ... import ProductUoW`` holds the class object itself, so
    # a patch of ``src.core.database.repositories.uow.ProductUoW`` could not reach
    # it and whether a test's patch landed depended on whether anything earlier in
    # the process had already imported this module. Importing at call time looks the
    # name up after the patch is in place, every time. ``src/core/tools/products.py``
    # (355, 784) does the same for the same reason. Do not hoist this to module level.
    from src.core.database.repositories.uow import ProductUoW

    with ProductUoW(tenant_id) as uow:
        assert uow.products is not None  # inside the context manager the repo is bound
        templates = uow.products.list_dynamic_templates()

        if not templates:
            logger.debug(f"No dynamic product templates found for tenant {tenant_id}")
            return []

        # Check if any templates have signals agents configured
        # Note: signals_agent_ids=None means "use all agents", which counts as configured
        has_signals_agents = any(
            template.signals_agent_ids is None or template.signals_agent_ids for template in templates
        )
        if not has_signals_agents:
            logger.debug(f"No dynamic product templates with signals agents for tenant {tenant_id}")
            return []

        # Query ALL signals agents for this tenant in one call (registry handles multi-agent)
        # This is more efficient than per-agent queries
        try:
            registry = get_signals_agent_registry()

            # Collect unique countries from all dynamic templates
            # Note: signals_agent_ids=None means "use all agents"
            all_countries = set()
            for template in templates:
                if (template.signals_agent_ids is None or template.signals_agent_ids) and template.countries:
                    all_countries.update(template.countries)

            # Call async registry function
            import time

            query_start = time.time()

            countries_info = f" for countries {sorted(all_countries)}" if all_countries else ""
            logger.info(f"[TIMING] Querying signals agents with brief: {brief[:100]}...{countries_info}")

            # No deliver_to is sent: the registry's get_signals never forwarded the
            # deployment specification this used to build, so building it claimed a
            # scoping the query did not have.
            all_signals = await registry.get_signals(
                brief=brief,  # Note: Registry uses 'brief', not 'signal_spec' (TODO: update to match AdCP spec)
                tenant_id=tenant_id,
            )

            query_duration = time.time() - query_start
            logger.info(f"[TIMING] Received {len(all_signals)} total signals in {query_duration:.2f}s")

        except Exception as e:
            logger.error(f"Error querying signals agents for tenant {tenant_id}: {e}", exc_info=True)
            return []

        # The tenant's GAM key-name to key-ID mapping and AXE include key, for resolving the
        # signal activation key into the variant's booking targeting.
        adapter_config = uow.adapter_configs.find_by_tenant() if uow.adapter_configs else None
        targeting_key_ids, axe_include_key = targeting_settings_from_adapter_config(adapter_config)

        # Generate variants for each template using the signals
        for template in templates:
            # signals_agent_ids=None is the admin form's recommended "All Agents"
            # option; only an explicit empty list means no agents.
            if template.signals_agent_ids is not None and not template.signals_agent_ids:
                continue

            try:
                # Generate variants from signals. max_signals limits the variants
                # that are generated, so signals that cannot target this tenant do
                # not consume the allowance.
                template_variants = generate_variants_from_signals(
                    uow.products,
                    template,
                    all_signals,
                    brief,
                    our_agent_url,
                    targeting_key_ids=targeting_key_ids,
                    axe_include_key=axe_include_key,
                    max_variants=template.max_signals,
                )
                variants.extend(template_variants)

            except Exception as e:
                logger.error(f"Error generating variants for template {template.product_id}: {e}", exc_info=True)
                continue

        # Read the IDs before the context manager exits: commit expires the rows.
        return [variant.product_id for variant in variants]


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

            # Generate variant ID (deterministic)
            variant_id = generate_variant_id(template.product_id, activation_key)

            # Check if variant already exists. The repository scopes to its own
            # tenant, which is the tenant the templates were selected for, so this
            # is the same row the explicit tenant_id filter used to reach.
            existing = products.get_by_id_with_pricing(variant_id)

            if existing:
                # Booking reads the stored key. A live signal with the same ID cannot
                # make a keyless row bookable or earn it a slot under max_variants.
                if not activation_key_can_target(existing.activation_key, targeting_key_ids, axe_include_key):
                    continue
                existing.last_synced_at = datetime.now(UTC)
                # Extend expiration if still active
                ttl_days = template.variant_ttl_days or 30
                new_expiration = datetime.now(UTC) + timedelta(days=ttl_days)
                if not existing.expires_at or existing.expires_at < new_expiration:
                    existing.expires_at = new_expiration
                # Variants made before #2291 have no pricing options and may carry
                # no ACL of a restricted template; repair both on the existing row.
                existing = repair_variant_from_template(
                    existing,
                    template,
                    products,
                    targeting_key_ids=targeting_key_ids,
                    axe_include_key=axe_include_key,
                )
                base_config = existing.implementation_config or template.effective_implementation_config
                merged_config = merge_activation_key_targeting(
                    base_config, activation_key, targeting_key_ids, axe_include_key
                )
                if merged_config != existing.implementation_config:
                    existing.implementation_config = merged_config
                variants.append(existing)
                logger.debug(f"Updated existing variant {variant_id}")
                continue

            # Create new variant from template
            variant = create_variant_from_template(
                template,
                signal,
                activation_key,
                variant_id,
                brief,
                targeting_key_ids=targeting_key_ids,
                axe_include_key=axe_include_key,
            )

            # create() validates tenant_id and flushes; the UoW commits on exit.
            products.create(variant)
            variants.append(variant)

            logger.info(
                f"Created dynamic variant {variant_id} from template {template.product_id} "
                f"for signal {signal.get('signal_agent_segment_id')}"
            )

        except Exception as e:
            logger.error(f"Error generating variant from signal: {e}", exc_info=True)
            continue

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

    Variants made before #2291 have no pricing rows, so catalogue conversion
    refuses them, and a variant generated from a principal-restricted template
    was stored with no ``allowed_principal_ids``, so the access filter treated
    it as public. Legacy variants also carry template-only booking targeting
    while their activation key names the audience; fill that targeting too.
    Only missing values are filled: a variant that already holds its own pricing,
    its own ACL, or already targets its activation key keeps it.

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
    template_acl = template.allowed_principal_ids or []
    needs_acl = not variant.allowed_principal_ids and bool(template_acl)
    template_channels: list[str] = getattr(template, "channels", None) or []
    needs_channels = not getattr(variant, "channels", None) and bool(template_channels)
    needs_targeting, _ = _variant_targeting_needs_repair(variant, template, targeting_key_ids, axe_include_key)
    template_inventory = _template_inventory_config(template)
    needs_inventory = (
        not variant.inventory_profile_id
        and not _has_gam_inventory(variant.implementation_config)
        and _has_gam_inventory(template_inventory)
    )
    if not needs_acl and not needs_channels and variant.pricing_options and not needs_targeting and not needs_inventory:
        return variant
    locked = products.lock_for_pricing_repair(variant.product_id)
    if locked is None:
        return variant
    if needs_acl and not locked.allowed_principal_ids:
        locked.allowed_principal_ids = list(template_acl)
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
            pricing_model=option.pricing_model,
            rate=option.rate,
            currency=option.currency,
            is_fixed=option.is_fixed,
            price_guidance=option.price_guidance,
            parameters=option.parameters,
            min_spend_per_package=option.min_spend_per_package,
        )
        for option in template.pricing_options
    ]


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
    # HAZARD, named rather than counted: THIS DICT IS AN ENUMERATION, so a column missing
    # from it is missing from every variant ever generated, silently and with nothing raised.
    # The comment above it used to say "Copy ALL fields from template", which was not true of
    # the code and is the reason the canonical format arm below went unnoticed.
    #
    # It is not a hypothetical and it is not fixed by this one addition. The derivation that
    # settles it -- walk this literal's keys against ``Product.__table__.columns`` -- reports
    # eleven further omissions, and ONE OF THEM WIDENS AUTHORIZATION rather than merely losing
    # data: dropping ``allowed_principal_ids`` turns a principal restriction into visibility
    # for every principal of the tenant (measured on this function, salesagent-tq42j; a second
    # one, ``property_ids``, went with that column in revision e2af0c242a7f, since every
    # product's publishers now live in the copied ``publisher_selections``).
    #
    # The right shape is to DERIVE the copied set from the table and pin an exception set
    # naming each column a variant must not inherit, so a new column is inherited by default
    # and an exclusion is a recorded decision -- the precedent is
    # ``tests/helpers/media_buy_row_stubs.stub_package_row``. That is deliberately NOT done
    # here: it would begin propagating those two authorization columns, which is a
    # security-relevant behaviour change needing its own grading, and this change's instrument
    # grades an adapter's vendor payload. Do not add another name here without asking whether
    # the enumeration itself is what should go.
    contract = template.format_contract
    variant_data = {
        "tenant_id": template.tenant_id,
        "product_id": variant_id,
        "name": customize_name(template.name, signal, activation_key, template.variant_name_template),
        "description": customize_description(
            template.description, signal, activation_key, brief, template.variant_description_template
        ),
        # BOTH format arms, because a variant that carries neither is unservable.
        # ``core/product.json``: "Products MUST carry format_ids, format_options, or both
        # during the 3.x migration window", and a variant is a product the buyer sees in
        # ``get_products`` like any other. This copied only the deprecated arm, so a
        # canonically-authored template -- format_options set, format_ids NULL, which is the
        # shape the same sentence tells new products to author ("Do not author a new product
        # from format_ids alone") -- generated variants satisfying no branch of that anyOf.
        # Legacy templates were unaffected, which is why it went unseen (salesagent-ki6a4).
        #
        # Copied from the template's CONTRACT (``Product.format_contract``), not its own
        # columns: a template linked to an inventory profile is served the profile's
        # declarations, and the variant does not carry the link, so copying the template's
        # own arms handed the variant a contract the template never offered. A canonical
        # contract is copied as its declarations alone; its legacy projection is derived
        # from them, so storing it beside them would be a second authored catalog.
        "format_ids": None if contract.format_options else (list(contract.format_ids) or None),
        # A publisher-backed declaration is stored as its key alone, as on every product, and
        # served as the publisher's current entry (``publisher_format_catalog``).
        "format_options": [stored_declaration(d) for d in contract.format_options] if contract.format_options else None,
        "targeting_template": template.targeting_template,
        "delivery_type": template.delivery_type,
        "measurement": template.measurement,
        "creative_policy": template.creative_policy,
        "price_guidance": template.price_guidance,
        "is_custom": False,  # Variants are generated, not custom
        "countries": template.countries,
        # A template that declares channels (for example only `ctv`) restricts what the
        # variant can serve; without this copy the variant looks undeclared and the
        # get_products channel filter falls back to the adapter's default channels.
        "channels": list(template.channels) if template.channels else None,
        # The policies the template enforces hold for every variant; without them a
        # get_products required_policies filter drops the variant (core/product.json).
        "enforced_policies": template.enforced_policies,
        # The template's EFFECTIVE config, not its raw column: a template linked to an
        # inventory profile keeps its ad units/placements in the profile and the variant
        # does not carry the profile link, so the raw config would generate a variant with
        # no inventory that the GAM booking path rejects (#2291). The signal's activation
        # key is ANDed into the booking targeting, so a variant targets its own audience.
        "implementation_config": merge_activation_key_targeting(
            template.effective_implementation_config,
            activation_key,
            targeting_key_ids,
            axe_include_key,
        ),
        "publisher_selections": ProductPublisherSelection.from_selectors(
            template.tenant_id, template.stored_publisher_properties
        ),
        # The variant is served under the template's principal restriction: without
        # this copy a restricted template's variant is public to every buyer.
        "allowed_principal_ids": list(template.allowed_principal_ids) if template.allowed_principal_ids else None,
        # A product needs at least one pricing option to convert to the AdCP schema
        # (core/product.json); a variant with none failed conversion downstream (#2291).
        "pricing_options": _pricing_options_from_template(template, variant_id),
        "delivery_measurement": template.delivery_measurement,
        "product_card": template.product_card,
        "product_card_detailed": template.product_card_detailed,
        "placements": template.placements,
        "reporting_capabilities": template.reporting_capabilities,
        # Variant-specific fields
        "is_dynamic": False,  # Variant is not a template
        "is_dynamic_variant": True,
        "parent_product_id": template.product_id,
        "activation_key": activation_key,
        "signal_metadata": {
            "signal_agent_segment_id": signal.get("signal_agent_segment_id"),
            "name": signal.get("name"),
            "description": signal.get("description"),
            "data_provider": signal.get("data_provider"),
            "coverage_percentage": signal.get("coverage_percentage"),
        },
        "last_synced_at": datetime.now(UTC),
        # Expiration
        "expires_at": datetime.now(UTC) + timedelta(days=template.variant_ttl_days or 30),
    }

    return Product(**variant_data)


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
