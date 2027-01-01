"""Steps for BR-UC-GET-PRODUCTS-pricing-options: stored pricing rows on the buyer's wire.

Setup builds REAL ``PricingOption`` rows through ``PricingOptionFactory`` — the same
factory every other product fixture uses — and dispatch goes through the shared
``dispatch_request``. There is no fixture machinery here: a hand-built option dict is
what the unit tests these scenarios replace were made of, and it is how eight of the
nine pricing models came to be graded against the translator rather than against what
a buyer receives.

Assertions read ``wire_entry``/``wire_dict`` — the serialized body, not the typed
payload. The typed payload has already coerced every field to its declared type, so it
cannot show a serialization defect; the wire can.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from pytest_bdd import given, parsers, then

from tests.bdd.steps._outcome_helpers import wire_entry, wire_field
from tests.factories import PricingOptionFactory, ProductFactory

#: Gherkin spells "no value" as the bare word ``none`` — it is a table cell, not JSON.
_ABSENT = "none"


def _json_or_none(cell: str) -> Any:
    """A JSON literal from an Examples cell, or ``None`` for the bare word ``none``."""
    cell = cell.strip()
    return None if cell == _ABSENT else json.loads(cell)


def _decimal_or_none(cell: str) -> Decimal | None:
    """A stored ``rate`` from an Examples cell, or ``None`` for the bare word ``none``."""
    cell = cell.strip()
    return None if cell == _ABSENT else Decimal(cell)


def _store_option(ctx: dict, *, same_product: bool = False, **columns: Any) -> None:
    """Persist one pricing option, on a new product or the one already under test.

    ``pricing_option_id`` is deliberately NOT passed: the point of most of these
    scenarios is which id the seller assigns, so supplying one would answer the
    question the scenario asks.
    """
    if same_product and "product" in ctx:
        product = ctx["product"]
    else:
        product = ProductFactory(tenant=ctx["tenant"])
        ctx["product"] = product
    PricingOptionFactory(product=product, **columns)


def _announced_options(ctx: dict) -> list[dict[str, Any]]:
    """The ``pricing_options`` of the one product, exactly as the buyer received them."""
    product = wire_entry(ctx, "products", index=0)
    options = product.get("pricing_options")
    assert options, f"product carries no pricing_options on the wire: {product!r}"
    return options


def _the_announced_option(ctx: dict) -> dict[str, Any]:
    """The single announced option, refusing to pick one when there are several."""
    options = _announced_options(ctx)
    assert len(options) == 1, f"expected exactly one pricing option, got {len(options)}: {options!r}"
    return options[0]


# ── Given steps ─────────────────────────────────────────────────────


@given(
    parsers.parse(
        'the seller stores a fixed "{pricing_model}" pricing option at {rate} "{currency}" with parameters {parameters}'
    )
)
def given_fixed_option(ctx: dict, pricing_model: str, rate: str, currency: str, parameters: str) -> None:
    _store_option(
        ctx,
        pricing_model=pricing_model,
        currency=currency,
        is_fixed=True,
        rate=_decimal_or_none(rate),
        price_guidance=None,
        parameters=_json_or_none(parameters),
    )


@given(
    parsers.parse(
        'the seller stores an auction "{pricing_model}" pricing option with guidance {guidance} in "{currency}"'
    )
)
def given_auction_option(ctx: dict, pricing_model: str, guidance: str, currency: str) -> None:
    _store_option(
        ctx,
        pricing_model=pricing_model,
        currency=currency,
        is_fixed=False,
        rate=None,
        price_guidance=_json_or_none(guidance),
        parameters=None,
    )


@given(
    parsers.parse(
        'the seller stores an auction "{pricing_model}" pricing option with guidance {guidance} '
        'in "{currency}" on the same product'
    )
)
def given_auction_option_same_product(ctx: dict, pricing_model: str, guidance: str, currency: str) -> None:
    _store_option(
        ctx,
        same_product=True,
        pricing_model=pricing_model,
        currency=currency,
        is_fixed=False,
        rate=None,
        price_guidance=_json_or_none(guidance),
        parameters=None,
    )


# ── Then steps ──────────────────────────────────────────────────────


@then(parsers.parse("the buyer receives the pricing option {announced}"))
def then_announced_option_equals(ctx: dict, announced: str) -> None:
    """The WHOLE announced option, compared by value.

    Whole-object equality rather than field-by-field: a field the seller adds that the
    option's schema does not declare is exactly as much of a defect as a field it drops,
    and only equality catches both.
    """
    assert _the_announced_option(ctx) == json.loads(announced)


@then(parsers.parse('the announced pricing option "{field}" is "{expected}"'))
def then_announced_field(ctx: dict, field: str, expected: str) -> None:
    assert _the_announced_option(ctx)[field] == expected


@then(parsers.parse("the announced pricing option ids are {expected}"))
def then_announced_ids(ctx: dict, expected: str) -> None:
    assert sorted(option["pricing_option_id"] for option in _announced_options(ctx)) == json.loads(expected)


# ── Dynamic variant pricing ──────────────────────────────────────────


def _store_dynamic_template(
    ctx: dict,
    pricing_model: str,
    rate: str,
    currency: str,
    signals_agent_ids: list[str] | None,
    *,
    max_signals: int = 5,
) -> None:
    product = ProductFactory(
        tenant=ctx["tenant"],
        product_id="tmpl_dyn_1",
        is_dynamic=True,
        is_dynamic_variant=False,
        signals_agent_ids=signals_agent_ids,
        max_signals=max_signals,
    )
    PricingOptionFactory(
        product=product,
        pricing_model=pricing_model,
        currency=currency,
        is_fixed=True,
        rate=_decimal_or_none(rate),
    )


@given(
    parsers.parse(
        'the seller stores a dynamic product template with a fixed "{pricing_model}" pricing option at {rate} "{currency}"'
    )
)
def given_dynamic_template_fixed_option(ctx: dict, pricing_model: str, rate: str, currency: str) -> None:
    _store_dynamic_template(ctx, pricing_model, rate, currency, ["sig_agent_1"])


@given(
    parsers.parse(
        'the seller stores a dynamic product template for all signals agents with a fixed "{pricing_model}" pricing option at {rate} "{currency}"'
    )
)
def given_dynamic_template_all_agents_fixed_option(ctx: dict, pricing_model: str, rate: str, currency: str) -> None:
    _store_dynamic_template(ctx, pricing_model, rate, currency, None)


def _live_signal(agent_url: str, segment_id: str, key: str, value: str) -> dict:
    return {
        "signal_agent_segment_id": segment_id,
        "signal_type": "custom",
        "name": "Auto Intenders",
        "description": "Users researching vehicles",
        "data_provider": "Oracle Data Cloud",
        "coverage_percentage": 85,
        "deployments": [
            {
                "type": "agent",
                "agent_url": agent_url,
                "is_live": True,
                "activation_key": {"type": "key_value", "key": key, "value": value},
            }
        ],
    }


@given(parsers.parse('a signals agent offers a live segment "{segment_id}" with activation key "{key}" = "{value}"'))
def given_signals_agent_segment(ctx: dict, segment_id: str, key: str, value: str) -> None:
    tenant = ctx["tenant"]
    signal = _live_signal(tenant.agent_url, segment_id, key, value)
    # The generator refuses a variant whose activation key cannot be applied to
    # GAM targeting. Seed the tenant's key-name to key-ID mapping so the live
    # scenario exercises the successful generation path, not the refusal path.
    ctx["env"].set_adapter_config_columns(custom_targeting_keys={key: "12345"})
    ctx["env"].use_real_dynamic_variants([signal])


@then(
    parsers.parse('the buyer receives the dynamic variant "{variant_id}" with the pricing option "{pricing_option_id}"')
)
def then_dynamic_variant_served(ctx: dict, variant_id: str, pricing_option_id: str) -> None:
    entry = wire_entry(ctx, "products", product_id=variant_id)
    options = entry.get("pricing_options") or []
    assert options, f"variant carries no pricing_options on the wire: {entry!r}"
    assert options[0]["pricing_option_id"] == pricing_option_id
    assert options[0]["pricing_model"] == "cpm"
    assert options[0]["currency"] == "USD"
    assert options[0]["fixed_price"] == 12.5


# Deterministic IDs for axe_segment:auto_intender_123 and axe_segment:next_456.
_REFRESH_IDS = {"first": "tmpl_dyn_1__variant_79bce2c0", "second": "tmpl_dyn_1__variant_e94a3458"}


@given(parsers.parse("a single-slot template whose first variant has a {stored} activation key"))
def given_refresh_candidates(ctx: dict, stored: str) -> None:
    tenant = ctx["tenant"]
    _store_dynamic_template(ctx, "cpm", "12.50", "USD", None, max_signals=1)
    first = _live_signal(tenant.agent_url, "seg_dyn_1", "axe_segment", "auto_intender_123")
    second = _live_signal(tenant.agent_url, "seg_dyn_2", "axe_segment", "next_456")
    keys = {"missing": None, "empty": {}, "valid": first["deployments"][0]["activation_key"]}
    variant = ProductFactory(
        tenant=tenant,
        product_id=_REFRESH_IDS["first"],
        parent_product_id="tmpl_dyn_1",
        is_dynamic_variant=True,
        activation_key=keys[stored],
    )
    PricingOptionFactory(product=variant)
    PricingOptionFactory(product=ProductFactory(tenant=tenant, product_id="static_control"))
    ctx["env"].set_adapter_config_columns(custom_targeting_keys={"axe_segment": "12345"})
    ctx["env"].use_real_dynamic_variants([first, second])


@then(parsers.parse("the buyer receives only the {choice} signal variant and still sees the static product"))
def then_only_bookable_variant(ctx: dict, choice: str) -> None:
    ids = [product["product_id"] for product in wire_field(ctx, "products")]
    assert [pid for pid in ids if pid in _REFRESH_IDS.values()] == [_REFRESH_IDS[choice]]
    assert ids.count("static_control") == 1


@given(parsers.parse("a refused {case} before a bookable signal variant"))
def given_refused_dynamic_variant(ctx: dict, case: str) -> None:
    from tests.factories.product import (
        FIRST_PUBLISHER_LEADERBOARD_KEY,
        PRODUCT_LOCAL_MREC,
        TWO_PUBLISHER_PROPERTIES,
        catalog_first_publisher_leaderboard,
        store_channel_residue,
    )

    tenant = ctx["tenant"]
    signals = [_live_signal(tenant.agent_url, "seg_dyn_1", "axe_segment", "auto_intender_123")]
    if case == "long name":
        bad_signal = _live_signal(tenant.agent_url, "seg_dyn_2", "axe_segment", "next_456")
        bad_signal["name"] = "X" * 201
        signals.insert(0, bad_signal)
    elif case == "channel":
        invalid = ProductFactory(tenant=tenant, product_id="bad", dynamic_template=True)
        store_channel_residue(invalid, ["hologram"])
        # The new copy is refused and the pre-existing unpriced row cannot
        # inherit these channels, even without a matching signal.
        ProductFactory(
            tenant=tenant,
            product_id="bad__variant_legacy",
            parent_product_id="bad",
            is_dynamic_variant=True,
            activation_key={"type": "key_value", "key": "axe_segment", "value": "legacy"},
        )
    elif case == "publisher format":
        catalog_first_publisher_leaderboard(tenant)
        ProductFactory(
            tenant=tenant,
            product_id="bad",
            dynamic_template=True,
            properties=TWO_PUBLISHER_PROPERTIES,
            format_ids=None,
            format_options=[PRODUCT_LOCAL_MREC, FIRST_PUBLISHER_LEADERBOARD_KEY],
        )
    else:
        raise ValueError(case)

    _store_dynamic_template(ctx, "cpm", "12.50", "USD", None, max_signals=1)
    PricingOptionFactory(product=ProductFactory(tenant=tenant, product_id="static_control"))
    ctx["env"].set_adapter_config_columns(custom_targeting_keys={"axe_segment": "12345"})
    ctx["env"].use_real_dynamic_variants(signals)


@then("only the healthy variant and static inventory survive the refusal alongside the templates")
def then_healthy_variant(ctx: dict) -> None:
    ids = [product["product_id"] for product in wire_field(ctx, "products")]
    assert [pid for pid in ids if "__variant_" in pid] == [_REFRESH_IDS["first"]]
    assert ids.count("static_control") == 1


@given(parsers.parse("a saved variant with {pricing} pricing and {access} template access"))
def given_saved_variant(ctx: dict, pricing: str, access: str) -> None:
    tenant = ctx["tenant"]
    buyer = ctx["principal"].principal_id
    allowed = {"changed": ["another-buyer"], "open": None, "restricted": [buyer]}[access]
    ProductFactory(
        tenant=tenant,
        product_id="tmpl_dyn_1",
        dynamic_template=True,
        allowed_principal_ids=allowed,
        template_pricing__rate=Decimal("12.50"),
    )
    signal = _live_signal(tenant.agent_url, "seg_dyn_1", "axe_segment", "auto_intender_123")
    variant = ProductFactory(
        tenant=tenant,
        product_id=_REFRESH_IDS["first"],
        parent_product_id="tmpl_dyn_1",
        is_dynamic_variant=True,
        activation_key=signal["deployments"][0]["activation_key"],
        allowed_principal_ids=[buyer] if access == "changed" else ["another-buyer"],
    )
    if pricing == "negotiated":
        PricingOptionFactory(product=variant, pricing_option_id="buyer-contract", rate=Decimal("7.25"))
    PricingOptionFactory(product=ProductFactory(tenant=tenant, product_id="static_control"))
    ctx["env"].set_adapter_config_columns(custom_targeting_keys={"axe_segment": "12345"})
    ctx["env"].use_real_dynamic_variants([signal] if pricing == "negotiated" else [])


@then("the buyer sees only the static control")
def then_only_static_control(ctx: dict) -> None:
    assert [p["product_id"] for p in wire_field(ctx, "products")] == ["static_control"]


@then("the saved variant keeps only its negotiated price")
def then_negotiated_price(ctx: dict) -> None:
    rows = [p for p in wire_field(ctx, "products") if p["product_id"] == _REFRESH_IDS["first"]]
    [variant] = rows
    [option] = variant["pricing_options"]
    assert option["pricing_option_id"] == "buyer-contract"
    assert option["fixed_price"] == 7.25
