"""Pure native GAM buy decisions and explicit execution-time materialization.

RFC #2529 §§3–5 owns this internal interface (ungraded upstream). Flight intent
never reads a clock. Google v202602 LineItem defines the writable payload fields;
status/effectiveAppliedLabels are read-only, so pause is an execution intent.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal
from itertools import chain
from typing import Any, Literal, NotRequired, TypedDict
from urllib.parse import quote

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator

from src.adapters.gam.connection_config import GAMConnectionConfig
from src.adapters.gam.creative_plan import plan_or_refuse
from src.adapters.gam.managers.orders import (
    GamCreativePlaceholder,
    GAMFrequencyCap,
    GAMOrdersManager,
    GAMProductSettings,
    _fit_to_creatives,
    _format_template_placeholder,
    _gam_id,
    _gam_placeholder,
    _naming_native_template,
    frequency_cap_payload,
    inventory_targeting,
    product_line_item_settings,
    refuse_skip_offset,
    refuse_video_max_duration,
    request_platform_targeting,
)
from src.adapters.gam.managers.targeting import REFUSED_TARGETING_FIELDS as _SHARED_REFUSED_TARGETING_FIELDS
from src.adapters.gam.managers.targeting import (
    GAMTargetingManager,
    _gam_dma_codes,
    _location_ids,
    media_type_environment,
)
from src.adapters.gam.pricing_compatibility import GAMCostType, LineItemPlan, LineItemType, PricingCompatibility
from src.adapters.gam.utils.formatters import format_datetime_for_gam
from src.adapters.gam.utils.naming import truncate_name_with_suffix
from src.adapters.gam_implementation_config_schema import GAMProductConfig, NamedCustomTargetingValue
from src.adapters.naming import OrderNameIntent, order_name_intent
from src.core.adapter_types import BuyToPlace, PackageToPlace, Plan, PlanRefusal
from src.core.errors.codes import ErrorCode, ErrorCodeT
from src.core.errors.details import CapabilityRefusalDetails, ErrorProblem
from src.core.exceptions import (
    AdCPCapabilityNotSupportedError,
    AdCPConfigurationError,
    AdCPSalesAgentError,
    AdCPValidationError,
)
from src.core.schemas._base import Targeting
from src.core.utils import naming
from src.core.utils.frequency_cap import suppress_cooldown_minutes
from src.services.gam_product_config_service import declared_gam_slots, product_gam_slots
from src.services.targeting_capabilities import extract_simple_values


class GAMOrderPayload(TypedDict):
    name: str
    traffickerId: int
    poNumber: NotRequired[str]
    appliedTeamIds: NotRequired[list[int]]


class GAMLineItemPayload(GAMProductSettings):
    name: str
    externalId: str
    targeting: dict[str, Any]
    creativePlaceholders: list[GamCreativePlaceholder]
    lineItemType: LineItemType
    priority: int
    deliveryRateType: str


class _GAMValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GAMFlightIntent(_GAMValue):
    start_time: AwareDatetime | Literal["asap"]
    end_time: AwareDatetime
    time_zone: str
    day_count_rule: Literal["ceil_remaining_duration_days_min_one"] = "ceil_remaining_duration_days_min_one"

    @field_validator("start_time", "end_time")
    @classmethod
    def utc_instants(cls, value: datetime | Literal["asap"]) -> datetime | Literal["asap"]:
        return value if isinstance(value, str) else value.astimezone(UTC)


class GAMPriceGoalIntent(_GAMValue):
    budget: Decimal
    unit_cost: Decimal
    volume: int
    currency: str
    cost_type: GAMCostType
    goal_type: str
    unit_type: str

    @field_validator("budget", "unit_cost")
    @classmethod
    def exact_amount(cls, value: Decimal) -> Decimal:
        # Explicit precision preserves every coefficient, independent of ambient context.
        return value.normalize(Context(prec=len(value.as_tuple().digits)))


class GAMLineItemSpec(_GAMValue):
    package_id: str
    line_item: GAMLineItemPayload
    flight: GAMFlightIntent
    price_goal: GAMPriceGoalIntent
    paused: bool
    line_name_template: str
    line_name_context: dict[str, Any]


class GAMBuyPlan(Plan):
    media_buy_id: str
    connection_id: str
    network_code: str
    advertiser_id: str  # Exact account binding; only the live executor converts vendor IDs.
    order: GAMOrderPayload
    line_items: tuple[GAMLineItemSpec, ...]
    naming: OrderNameIntent

    @property
    def ownership_tag(self) -> str:
        return _ownership_tag(self.connection_id, self.media_buy_id)


def _ownership_tag(connection_id: str, media_buy_id: str) -> str:
    return f"[adcp:{quote(connection_id, safe='')}:{quote(media_buy_id, safe='')}]"


PACING = {"even": "EVENLY", "asap": "AS_FAST_AS_POSSIBLE", "front_loaded": "FRONTLOADED"}
_GEO_FIELDS = (
    "geo_countries",
    "geo_countries_exclude",
    "geo_regions",
    "geo_regions_exclude",
    "geo_metros",
    "geo_metros_exclude",
)


def _problem(
    field: str,
    *,
    code: ErrorCodeT = ErrorCode.UNSUPPORTED_FEATURE,
    rejected: str | list[str] | None = None,
    accepted: list[str] | None = None,
) -> ErrorProblem:
    return ErrorProblem(code=code, field=field, rejected_value=rejected, accepted_values=accepted)


def _from_error(error: AdCPSalesAgentError[Any], field: str) -> ErrorProblem:
    details = error.details
    return _problem(
        error.field or (details.capability if isinstance(details, CapabilityRefusalDetails) else None) or field,
        code=error.error_code,
        rejected=details.rejected_value if isinstance(details, CapabilityRefusalDetails) else None,
        accepted=details.accepted_values if isinstance(details, CapabilityRefusalDetails) else None,
    )


def _geo_check(field: str, overlay: Targeting, manager: GAMTargetingManager, config: GAMConnectionConfig) -> None:
    values = getattr(overlay, field)
    if "countries" in field:
        ids = manager.geo_country_map
    elif "regions" in field:
        ids = manager.geo_region_map
    else:
        ids = manager.geo_metro_map
    codes = _gam_dma_codes(values) if "metros" in field else extract_simple_values(values)
    _location_ids(field, codes, ids)


def _custom_check(field: str, overlay: Targeting, manager: GAMTargetingManager, config: GAMConnectionConfig) -> None:
    # Validate the shared GAM/key-values containers before inspecting their keys.
    manager._buyer_custom_targeting(overlay)
    if field == "custom":
        custom = overlay.custom or {}
        if set(custom) - {"gam"} or set(custom.get("gam", {})) - {"key_values"}:
            raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(capability="custom"))


def _media_check(field: str, overlay: Targeting, manager: GAMTargetingManager, config: GAMConnectionConfig) -> None:
    try:
        media_type_environment(overlay)
    except AdCPCapabilityNotSupportedError as error:
        raise AdCPCapabilityNotSupportedError(field=field, details=error.details) from error


def _cap_check(field: str, overlay: Targeting, manager: GAMTargetingManager, config: GAMConnectionConfig) -> None:
    buyer_frequency_caps(overlay)


# This table is the translator's declaration; capabilities consume its keys.
TARGETING_HANDLERS: dict[str, Callable[[str, Targeting, GAMTargetingManager, GAMConnectionConfig], None]] = {
    **dict.fromkeys(_GEO_FIELDS, _geo_check),
    **dict.fromkeys(("custom", "axe_include_segment", "axe_exclude_segment"), _custom_check),
    "media_type_any_of": _media_check,
    "frequency_cap": _cap_check,
}
REFUSED_TARGETING_FIELDS = _SHARED_REFUSED_TARGETING_FIELDS | frozenset(
    {
        "device_type_none_of",
        "os_none_of",
        "browser_none_of",
        "content_cat_none_of",
        "keywords_none_of",
        "audiences_none_of",
        "media_type_none_of",
        "connection_type_any_of",
        "connection_type_none_of",
        "geo_places",
        "geo_places_exclude",
        "daypart_targets",
        "audience_include",
        "audience_exclude",
        "signal_targeting_groups",
        "signal_targeting",
        "demographics",
        "property_list",
        "property_list_exclude",
        "collection_list",
        "collection_list_exclude",
        "placement_selection",
        "collection_selection",
        "age_restriction",
        "device_platform_exclude",
        "device_type",
        "device_type_exclude",
        "browser",
        "browser_exclude",
        "store_catchments",
        "geo_proximity",
        "language",
        "keyword_targets",
        "negative_keywords",
    }
)
if set(Targeting.model_fields) != set(TARGETING_HANDLERS) | REFUSED_TARGETING_FIELDS:
    raise RuntimeError("GAM targeting handlers/refusals must cover the pinned overlay")


def buyer_frequency_caps(overlay: Targeting | None) -> list[GAMFrequencyCap]:
    cap = overlay.frequency_cap if overlay else None
    if cap is None:
        return []
    if cap.per is not None or cap.max_impressions is not None or cap.window is not None:
        # Reach-unit/window counting needs its own observed vendor contract; never omit it.
        raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(capability="frequency_cap"))
    minutes = suppress_cooldown_minutes(cap)
    if minutes is None or minutes <= 0 or not minutes.is_integer():
        raise AdCPCapabilityNotSupportedError(details=CapabilityRefusalDetails(capability="frequency_cap"))
    for unit, divisor in (("DAY", 1440), ("HOUR", 60), ("MINUTE", 1)):
        if int(minutes) % divisor == 0:
            return [frequency_cap_payload(1, int(minutes) // divisor, unit)]
    raise AssertionError("positive integral minutes always fit MINUTE")


def _catalog_value(config: GAMConnectionConfig, key_id: str, name: str) -> int | NamedCustomTargetingValue:
    value = config.custom_targeting_value_ids.get(key_id, {}).get(name)
    if value is None:
        return NamedCustomTargetingValue(key_id=int(key_id), name=name)
    return _gam_id(value, "custom_targeting_value_ids")


def _targeting(
    package: PackageToPlace[GAMProductConfig], config: GAMConnectionConfig, manager: GAMTargetingManager
) -> tuple[dict[str, Any], list[ErrorProblem]]:
    overlay = package.targeting_overlay
    problems: list[ErrorProblem] = []
    if overlay:
        for field in Targeting.model_fields:
            value = getattr(overlay, field)
            if value is None or value in ([], {}):
                continue
            handler = TARGETING_HANDLERS.get(field)
            if handler is None:
                rejected = (
                    value
                    if isinstance(value, str) or isinstance(value, list) and all(isinstance(v, str) for v in value)
                    else None
                )
                problems.append(_problem(field, rejected=rejected))
                continue
            try:
                handler(field, overlay, manager, config)
            except AdCPSalesAgentError as error:
                problems.append(_from_error(error, field))
    if problems:
        return {}, problems
    try:
        return manager.build_targeting(
            overlay,
            package.product_config.custom_targeting_keys,
            resolve_value=lambda key, name: _catalog_value(config, key, name),
        ), []
    except AdCPSalesAgentError as error:
        return {}, [_from_error(error, "targeting_overlay")]


def _format_override_slots(package: PackageToPlace[GAMProductConfig]) -> list[GamCreativePlaceholder]:
    overrides = package.product_config.format_overrides
    templates = {
        ref.id: _format_template_placeholder(overrides[ref.id].get("platform_config"))
        for ref in package.format_ids
        if ref.id in overrides
    }
    if not any(templates.values()):
        return []
    slots: list[GamCreativePlaceholder] = []
    for reference in package.format_ids:
        template = templates.get(reference.id)
        selected = (
            [template]
            if template is not None
            else [_gam_placeholder(slot) for slot in product_gam_slots([reference], None)]
        )
        for placeholder in selected:
            if placeholder not in slots:
                slots.append(placeholder)
    return slots


def _placeholders(package: PackageToPlace[GAMProductConfig]) -> list[GamCreativePlaceholder]:
    config = package.product_config
    GAMOrdersManager._refuse_unsupported_declared_families(
        package, {"supported_format_types": list(config.supported_format_types)}, lambda message: None
    )
    placeholders = [_gam_placeholder(slot) for slot in declared_gam_slots(package.formats_to_provide)]
    if not placeholders:
        placeholders = _format_override_slots(package)
    if not placeholders:
        placeholders = [
            _gam_placeholder(
                {
                    "width": p.width,
                    "height": p.height,
                    "expected_creative_count": p.expected_creative_count,
                    "is_native": p.is_native,
                }
            )
            for p in config.creative_placeholders
        ]
    selected_slots = _fit_to_creatives(
        _naming_native_template(placeholders, config.native_style_id),
        package.creatives,
        lambda message: None,
    )
    names = dict.fromkeys(rule.targeting_name for rule in config.placement_targeting)
    named: list[GamCreativePlaceholder] = [{**slot, "targetingName": name} for name in names for slot in selected_slots]
    return selected_slots + named


def _order(buy: BuyToPlace[GAMProductConfig], config: GAMConnectionConfig, intent: OrderNameIntent) -> GAMOrderPayload:
    tag = _ownership_tag(buy.connection_id, buy.media_buy_id)
    if len(tag) >= 255:
        raise AdCPConfigurationError(field="media_buy_id")
    payload: GAMOrderPayload = {
        "name": truncate_name_with_suffix(f"{intent.preview()} {tag}", 255),
        "traffickerId": _gam_id(config.trafficker_id or "", "trafficker_id"),
    }
    if buy.po_number is not None:
        payload["poNumber"] = buy.po_number
    if config.applied_team_ids:
        payload["appliedTeamIds"] = [_gam_id(value, "applied_team_ids") for value in config.applied_team_ids]
    return payload


def _settings(config: GAMProductConfig, environment: str) -> GAMProductSettings:
    refuse_skip_offset(config.skip_offset)
    refuse_video_max_duration(environment, config.video_max_duration)
    return product_line_item_settings(
        creative_rotation_type=config.creative_rotation_type,
        environment_type=environment,
        frequency_caps=[
            frequency_cap_payload(cap.max_impressions, cap.time_range, cap.time_unit) for cap in config.frequency_caps
        ],
        labels=[_gam_id(value, "competitive_exclusion_labels") for value in config.competitive_exclusion_labels],
        discount=config.discount_value,
        discount_type=config.discount_type,
        companion_delivery_option=config.companion_delivery_option,
        video_max_duration=config.video_max_duration,
        allow_overbook=config.allow_overbook,
        skip_inventory_check=config.skip_inventory_check,
        disable_viewability_avg_revenue_optimization=config.disable_viewability_avg_revenue_optimization,
        creative_targetings=[(rule.targeting_name, rule.targeting) for rule in config.placement_targeting],
    )


def _line_item(
    package: PackageToPlace[GAMProductConfig],
    buy: BuyToPlace[GAMProductConfig],
    config: GAMConnectionConfig,
    manager: GAMTargetingManager,
    order_name: str,
    index: int,
) -> tuple[GAMLineItemSpec | None, list[ErrorProblem]]:
    if not package.product_config.targeted_ad_unit_ids and not package.product_config.targeted_placement_ids:
        return None, [
            ErrorProblem(
                code=ErrorCode.PRODUCT_UNAVAILABLE,
                field="product_id",
                subject_type="product",
                subject_id=package.product_id,
                package_id=package.package_id,
            )
        ]
    targeting, problems = _targeting(package, config, manager)
    if problems:
        return None, problems
    product = package.product_config
    # The configured delivery rate is the seller's default, not a refusal of
    # an explicit supported buyer preference. Keep absence distinct in core.
    pacing = PACING[package.pacing.value] if package.pacing is not None else product.delivery_rate_type or "EVENLY"
    if len(package.package_id) > 255:
        return None, [_problem("package_id", code=ErrorCode.CONFIGURATION_ERROR)]
    selected = PricingCompatibility.plan_line_item(
        package.pricing.option.pricing_model,
        is_guaranteed=package.delivery_type.value == "guaranteed",
        implementation_config={
            "line_item_type": product.line_item_type,
            "primary_goal_type": product.primary_goal_type,
            "primary_goal_unit_type": product.primary_goal_unit_type,
        },
        product_id=package.product_id,
    )
    cost_type = PricingCompatibility.get_gam_cost_type(package.pricing.option.pricing_model)
    placeholders = _placeholders(package)
    creative_problems = [
        result
        for creative in package.creatives
        if isinstance(result := plan_or_refuse(creative, placeholders, package.package_id), ErrorProblem)
    ]
    if creative_problems:
        return None, creative_problems
    context = naming.build_line_item_name_context(
        order_name=order_name, product_name=package.product_id, package_name=package.name, package_index=index
    )
    settings = _settings(product, targeting.pop("_media_type_environment", product.environment_type))
    payload: GAMLineItemPayload = {
        **settings,
        "name": truncate_name_with_suffix(
            naming.apply_naming_template(config.line_item_name_template or "{product_name}", context),
            255,
        ),
        "externalId": package.package_id,
        "targeting": {**targeting, **request_platform_targeting(settings["environmentType"])},
        "creativePlaceholders": placeholders,
        "lineItemType": selected.line_item_type,
        "priority": selected.priority,
        "deliveryRateType": pacing,
    }
    payload["targeting"]["inventoryTargeting"] = inventory_targeting(
        targeted_ad_unit_ids=product.targeted_ad_unit_ids,
        excluded_ad_unit_ids=product.excluded_ad_unit_ids,
        targeted_placement_ids=product.targeted_placement_ids,
        include_descendants=product.include_descendants,
    )
    buyer_caps = buyer_frequency_caps(package.targeting_overlay)
    if buyer_caps:
        payload["frequencyCaps"] = [*payload.get("frequencyCaps", []), *buyer_caps]
    return GAMLineItemSpec(
        package_id=package.package_id,
        line_item=payload,
        flight=GAMFlightIntent(
            start_time=buy.start_time, end_time=buy.end_time, time_zone=config.network_time_zone or ""
        ),
        price_goal=GAMPriceGoalIntent(
            budget=package.budget,
            unit_cost=package.unit_cost,
            volume=package.volume,
            currency=buy.currency,
            cost_type=cost_type,
            goal_type=selected.goal_type,
            unit_type=selected.unit_type,
        ),
        paused=package.paused,
        line_name_template=config.line_item_name_template or "{product_name}",
        line_name_context=context,
    ), []


def _catalog_problems(config: GAMConnectionConfig) -> list[ErrorProblem]:
    """Malformed seller IDs are configuration facts, before parsing buyer AXE names."""
    problems: list[ErrorProblem] = []
    value_catalog_ids = chain(
        config.custom_targeting_value_ids,
        chain.from_iterable(values.values() for values in config.custom_targeting_value_ids.values()),
    )
    for field, values in (
        ("custom_targeting_keys", config.custom_targeting_keys.values()),
        ("custom_targeting_value_ids", value_catalog_ids),
    ):
        try:
            for value in values:
                _gam_id(value, field)
        except AdCPConfigurationError as error:
            problems.append(_from_error(error, field))
    return problems


def plan_gam_buy(
    buy: BuyToPlace[GAMProductConfig], config: GAMConnectionConfig, manager: GAMTargetingManager
) -> GAMBuyPlan | PlanRefusal:
    problems = [
        _problem(field, code=ErrorCode.CONFIGURATION_ERROR)
        for field in ("network_code", "network_time_zone", "trafficker_id", "network_currency_code")
        if not getattr(config, field)
    ]
    if config.network_currency_code is not None:
        currencies = [config.network_currency_code, *config.secondary_currency_codes]
        if buy.currency not in currencies:
            problems.append(_problem("currency", rejected=buy.currency, accepted=currencies))
    if not buy.advertiser_id:
        problems.append(_problem("advertiser_id", code=ErrorCode.CONFIGURATION_ERROR))
    problems.extend(_catalog_problems(config))
    if problems:
        return PlanRefusal(problems=tuple(problems))
    try:
        intent = order_name_intent(buy, config.order_name_template)
        order = _order(buy, config, intent)
    except AdCPSalesAgentError as error:
        return PlanRefusal(problems=(_from_error(error, "connection_config"),))
    items: list[GAMLineItemSpec] = []
    for index, package in enumerate(buy.packages, start=1):
        try:
            item, refused = _line_item(package, buy, config, manager, order["name"], index)
        except AdCPSalesAgentError as error:
            item, refused = None, [_from_error(error, "product_config")]
        for problem in refused:
            if problem.subject_type is None:
                problem.subject_type, problem.subject_id = "package", package.package_id
            problem.package_id = package.package_id
        problems.extend(refused)
        if item is not None:
            items.append(item)
    if problems:
        return PlanRefusal(problems=tuple(problems))
    return GAMBuyPlan(
        media_buy_id=buy.media_buy_id,
        connection_id=buy.connection_id,
        network_code=config.network_code or "",
        advertiser_id=buy.advertiser_id,
        order=order,
        line_items=tuple(items),
        naming=intent,
    )


def materialize_line_item(spec: GAMLineItemSpec, *, order_id: str, now: datetime) -> dict[str, Any]:
    """Evaluate only approved intent and bind a real vendor order; never mutate it."""
    flight, pricing = spec.flight, spec.price_goal
    # GAM DateTime and its readback contain whole seconds. A discarded fraction
    # at either end cannot add a billable day when the placement is created or retried.
    instant = now.astimezone(UTC).replace(microsecond=0)
    start = instant if flight.start_time == "asap" else max(flight.start_time.replace(microsecond=0), instant)
    end = flight.end_time.replace(microsecond=0)
    if end <= start:
        raise AdCPValidationError(field="end_time")
    days, remainder = divmod(end - start, timedelta(days=1))
    flight_days = max(days + bool(remainder), 1)
    numerator, denominator = pricing.unit_cost.as_integer_ratio()
    if pricing.cost_type == "CPD":
        denominator *= flight_days
    payload: dict[str, Any] = copy.deepcopy(dict(spec.line_item))
    selected = LineItemPlan(payload["lineItemType"], payload["priority"], pricing.goal_type, pricing.unit_type)
    payload.update(
        {
            "orderId": int(order_id),
            "costType": pricing.cost_type,
            "costPerUnit": {"currencyCode": pricing.currency, "microAmount": numerator * 1_000_000 // denominator},
            "primaryGoal": {
                "goalType": pricing.goal_type,
                "unitType": pricing.unit_type,
                "units": PricingCompatibility.goal_units(
                    selected, lifetime_units=pricing.volume, flight_days=flight_days
                ),
            },
            "endDateTime": format_datetime_for_gam(end, flight.time_zone),
        }
    )
    if start == instant:
        payload["startDateTimeType"] = "IMMEDIATELY"
    else:
        payload["startDateTime"] = format_datetime_for_gam(start, flight.time_zone)
    return payload
