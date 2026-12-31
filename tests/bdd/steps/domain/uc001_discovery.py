"""Domain step definitions for UC-001 discovery: BR-RULE-002 policy, BR-RULE-005 ranking, channels filters.

Bound scenario by scenario from ``tests/bdd/test_uc001_discover_available_inventory.py``.

Both rules run on the SELLER's own AI configuration: ``ai_config`` (the column the Admin UI
writes) or the legacy ``gemini_api_key`` column. Neither rule is in AdCP 3.1.1
(advertising_policy, the ranking prompt and the 0.1 threshold are implementation-only), so
these scenarios are ungraded by any storyboard; the one wire contract they share with the
spec is the ``POLICY_VIOLATION`` code, which is in the pinned 3.1 error-code enum.

The model is scripted, never called: in-process ``ProductEnv`` stubs it, and over e2e the
live server's Gemini client reaches the compose ``scripted-llm`` origin. The seller's API
key is ``env.scripted_model_key``, which is the key the e2e origin answers; any other key is
refused there, which is what makes "ranking ran on the seller's configuration" a wire fact.

The channels partitions (``@T-UC-001-partition-channels``) grade ``filters.channels``
(``core/product-filters.json`` at the pinned 3.2.7, whose ``filters`` sellers "MUST exclude
products that do not satisfy"): a product declaring channels matches on them, one declaring
none on the tenant ad server's defaults (GH #1532). No model runs in them.

Every Then reads the WIRE (``wire_field``), never ``env.mock`` call args. The two facts with
no wire surface are graded where the call lands, inside the scripted model: which of
``rank_products_async``'s two text arguments received the seller's prompt and which the
buyer's brief (``ProductEnv.set_ranking_scores``), and whether the prohibitions the seller
saved reached the policy prompt (``ProductMixin.set_policy_blocked_if_prompt_names``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import sole_audit_row, wire_absent, wire_field, wire_product_ids
from tests.bdd.steps.domain.uc_get_products_inventory import given_tenant
from tests.bdd.steps.generic._brand_param import parse_brand_gherkin_param
from tests.bdd.steps.generic._dispatch import dispatch_request
from tests.bdd.steps.generic._table import rows as table_rows
from tests.factories import AdvertisingPolicyFactory, PrincipalFactory
from tests.factories.product import priced_product
from tests.factories.request import OMIT, REFINE_ENTRY, GetProductsRequestFactory
from tests.harness.product import scripted_ranking_reason
from tests.helpers.pinned_schema import recovery_by_code
from tests.helpers.settings_injection import KEYLESS_AI_CONFIG

#: The products the scenarios name, in catalog order. ``ProductRepository.list_all`` orders
#: by ``product_id``, so "catalog order" is a claim about production, checked as each
#: product is added. The Background seeds the first; "a second product" adds the second.
_CATALOG: tuple[tuple[str, str], ...] = (
    ("prod_a_banner", "Homepage Banner"),
    ("prod_b_video", "Preroll Video"),
)

_BRIEF = "video campaign for a sports launch"
_RANKING_PROMPT = "Prefer video inventory"
_REQUEST_BRAND = "uc001_request_brand"


#: The seeded columns the Thens compute expected values from, recorded per product.
_RECORDED_COLUMNS: tuple[str, ...] = ("delivery_type", "countries", "enforced_policies")


def _add_catalog_product(
    ctx: dict,
    product_id: str,
    name: str,
    *,
    pricing_options: Iterable[Mapping[str, Any]] = ({},),
    **columns: Any,
) -> None:
    """Create a priced product (pricing so it survives conversion) at the end of the catalog.

    Its ``PricingOption`` rows are kept in ``ctx["catalog_pricing"]`` by product id, so a Then
    grades the wire against what the Given stored rather than restating the factory's terms.
    """
    catalog: list[str] = ctx.setdefault("catalog", [])
    assert not catalog or product_id > catalog[-1], (
        f"{product_id!r} does not sort after {catalog[-1]!r}; ProductRepository.list_all orders by "
        "product_id, so a product added 'after it in catalog order' must sort after it"
    )
    product, options = priced_product(
        ctx["tenant"], product_id=product_id, name=name, pricing_options=pricing_options, **columns
    )
    ctx.setdefault("catalog_pricing", {})[product_id] = options
    catalog.append(product_id)
    # The stored values a Then's EXPECTED value is computed from, read off the row the factory
    # wrote (defaults included); the actual value is always the wire.
    ctx.setdefault("catalog_columns", {})[product_id] = {
        column: getattr(product, column) for column in _RECORDED_COLUMNS
    }


def _rewrite_catalog_product(ctx: dict, product_id: str, **columns: Any) -> None:
    """Rewrite columns of a seeded product, in the row and in the record the Thens read."""
    ctx["env"].set_product_columns(product_id, **columns)
    ctx["catalog_columns"][product_id].update(columns)


def _one_of(labels: Iterable[str]) -> str:
    """A regex alternation matching exactly *labels*, generated so it cannot drift from them."""
    return "|".join(re.escape(label) for label in labels)


# ── The seller's own AI configuration ───────────────────────────────


def _configure_seller_ai(env: Any, ai_config: dict[str, Any] | None, gemini_api_key: str | None = None) -> None:
    """Write the seller's AI configuration columns; every transport's resolver reads them."""
    env.configure_tenant_field("ai_config", ai_config)
    env.configure_tenant_field("gemini_api_key", gemini_api_key)


#: Where, and how, the seller configured AI, by the scenarios' <where> wording.
_SELLER_AI: dict[str, Callable[[Any], None]] = {
    # "gemini" rather than the canonical "google" on purpose: it is the legacy spelling
    # the Admin UI stores, and production canonicalizes it before use.
    "in ai_config": lambda env: _configure_seller_ai(
        env, {"provider": "gemini", "model": "gemini-2.0-flash", "api_key": env.scripted_model_key}
    ),
    "in the legacy gemini_api_key column": lambda env: _configure_seller_ai(env, None, env.scripted_model_key),
    "nowhere": lambda env: _configure_seller_ai(env, None),
    # What the settings page stores when the seller leaves the key blank.
    "in an ai_config row without an API key": lambda env: _configure_seller_ai(env, KEYLESS_AI_CONFIG),
    # A provider other than the platform's (Google) with a blank model: the platform's
    # default model belongs to another vendor and may not fill in, so no model resolves
    # and the factory refuses to build one.
    "in an ai_config the model factory refuses to build": lambda env: _configure_seller_ai(
        env, {"provider": "anthropic", "model": "", "api_key": env.scripted_model_key}
    ),
    # settings.temperature is bounded to [0, 2] by ModelSettings, so the stored row does
    # not validate as a TenantAIConfig.
    "in a stored ai_config that does not parse": lambda env: _configure_seller_ai(
        env, {"provider": "gemini", "api_key": env.scripted_model_key, "settings": {"temperature": 99}}
    ),
}


def _ranking_on(where: str) -> Callable[[Any], None]:
    """Ranking turned on with the seller's AI configured ``where``."""

    def _apply(env: Any) -> None:
        _SELLER_AI[where](env)
        env.set_tenant_ai_ranking(_RANKING_PROMPT)

    return _apply


def _seller_model_fails(fail: Callable[[Any], None]) -> Callable[[Any], None]:
    """Ranking on the seller's own ai_config, whose model then fails as ``fail`` sets up."""

    def _apply(env: Any) -> None:
        _ranking_on("in ai_config")(env)
        fail(env)

    return _apply


#: Why ranking cannot run, by the INV-4 Outline's <failure> wording.
_RANKING_FAILURES: dict[str, Callable[[Any], None]] = {
    "the AI ranking service fails": _seller_model_fails(lambda env: env.set_ranking_unavailable()),
    "the seller's AI provider drops the connection": _seller_model_fails(
        lambda env: env.set_ranking_connection_dropped()
    ),
    "the seller's AI provider answers a body that does not decode": _seller_model_fails(
        lambda env: env.set_ranking_body_undecodable()
    ),
    "the seller's ai_config is one the model factory refuses to build": _ranking_on(
        "in an ai_config the model factory refuses to build"
    ),
    "the seller's stored ai_config does not parse": _ranking_on("in a stored ai_config that does not parse"),
    "the seller's ai_config names a provider with no API key": _ranking_on("in an ai_config row without an API key"),
}


# ── Given steps ─────────────────────────────────────────────────────


@given("a tenant exists with at least one product in the catalog")
def given_tenant_with_a_product(ctx: dict) -> None:
    """The discovery tenant and principal, and one priced product: the scenarios' "a product"."""
    given_tenant(ctx)
    _add_catalog_product(ctx, *_CATALOG[0])


#: The three policies the Settings form offers, and ``flexible``: the partition outline's
#: stand-in for a stored value outside them. A misspelled policy cell fails at the Given.
_BRAND_POLICIES = frozenset({"public", "require_auth", "require_brand", "flexible"})


@given(parsers.parse('the tenant brand_manifest_policy is "{policy}"'))
def given_brand_policy(ctx: dict, policy: str) -> None:
    """Write the policy the row names into the column the resolver and the product tool read."""
    assert policy in _BRAND_POLICIES, policy
    ctx["env"].configure_tenant_field("brand_manifest_policy", policy)


@given(parsers.parse("the request includes brand {brand}"))
def given_discovery_brand(ctx: dict, brand: str) -> None:
    """Remember the brand the buyer will actually send."""
    ctx[_REQUEST_BRAND] = parse_brand_gherkin_param(brand)


@given("the request does NOT include a brand field")
def given_discovery_without_brand(ctx: dict) -> None:
    """Omit brand even though the request factory's baseline provides one."""
    ctx[_REQUEST_BRAND] = OMIT


#: allowed_principal_ids of the second catalog product, by the sentence that names it
#: (BR-RULE-003). "The Buyer" is the principal the Background seeded and authenticates as
#: (``given_tenant`` stores it as ``ctx["principal"]``); "an authenticated buyer" is
#: another principal of the same tenant, seeded here.
_RESTRICTIONS: dict[str, Callable[[dict], list[str] | None]] = {
    "with allowed_principal_ids null": lambda ctx: None,
    "with an empty allowed_principal_ids list": lambda ctx: [],
    "restricted to the Buyer": lambda ctx: [ctx["principal"].principal_id],
    "restricted to an authenticated buyer": lambda ctx: [PrincipalFactory(tenant=ctx["tenant"]).principal_id],
}


@given(parsers.re(rf"the catalog also contains a product (?P<restriction>{_one_of(_RESTRICTIONS)})"))
def given_restricted_catalog_product(ctx: dict, restriction: str) -> None:
    """The second, priced catalog product, with the allowed_principal_ids the sentence names.

    A restricted product makes anonymous visibility and pricing non-vacuous; a non-empty
    list is recorded as ``ctx["restricted_product_ids"]`` for the Thens that read it.
    """
    allowed_principal_ids = _RESTRICTIONS[restriction](ctx)
    product_id, name = _CATALOG[1]
    _add_catalog_product(ctx, product_id, name, allowed_principal_ids=allowed_principal_ids)
    if allowed_principal_ids:
        ctx["restricted_product_ids"] = [product_id]


@given("the catalog also contains a product with only CPA pricing")
def given_cpa_catalog_product(ctx: dict) -> None:
    """CPA requires a price, so a CPA-only offer cannot appear in anonymous discovery."""
    _add_catalog_product(
        ctx,
        "prod_c_action",
        "Action Campaign",
        pricing_options=[{"pricing_model": "cpa", "parameters": {"event_type": "qualify_lead"}}],
    )


@given(parsers.re(r"the tenant has advertising_policy (?P<state>enabled|disabled)"))
def given_advertising_policy(ctx: dict, state: str) -> None:
    """A complete saved policy with checks on or off, as the column stores it, nothing prohibited."""
    ctx["env"].configure_tenant_field("advertising_policy", AdvertisingPolicyFactory(enabled=state == "enabled"))


@given("the tenant has advertising_policy enabled with the prohibitions:")
def given_advertising_policy_prohibiting(ctx: dict, datatable: Sequence[Sequence[object]]) -> None:
    """A complete saved policy with checks on, holding each table row's entry in its list.

    The entries are remembered for the scripted policy model, which grades that each one
    reached the prompt (``set_policy_blocked_if_prompt_names``).
    """
    lists: dict[str, list[str]] = {}
    for row in table_rows(datatable):
        lists.setdefault(row["list"], []).append(row["entry"])
    ctx["env"].configure_tenant_field("advertising_policy", AdvertisingPolicyFactory(enabled=True, **lists))
    ctx["saved_prohibitions"] = [entry for entries in lists.values() for entry in entries]


def _prohibited_advertiser(env: Any) -> str:
    """The advertiser the operator prohibits on the Policy page: this scenario's own, by the env's nonce."""
    return f"blocked-{env.scripted_nonce}.example"


@given(
    parsers.re(
        r"the operator saves the Policy page with policy checks (?P<checks>on|off) and a prohibited advertiser of its own"
    )
)
def given_operator_saves_policy_page(ctx: dict, checks: str) -> None:
    """Every field of the Policy page's form, as a browser posts it: the save is the policy's only writer."""
    form = {
        "prohibited_advertisers": _prohibited_advertiser(ctx["env"]),
        "prohibited_categories": "",
        "prohibited_tactics": "",
        "default_prohibited_categories": "",
        "default_prohibited_tactics": "",
    }
    if checks == "on":
        form["enabled"] = "on"
    ctx["env"].save_policy_page(form)


@given("the LLM blocks the brief only when the policy it is shown names that advertiser")
def given_llm_blocks_on_saved_advertiser(ctx: dict) -> None:
    """A BLOCKED verdict answers only a policy prompt that carries the advertiser the operator saved."""
    env = ctx["env"]
    env.set_policy_blocked_if_prompt_names([_prohibited_advertiser(env)])


@given(parsers.parse("the seller's AI is configured {where}"))
def given_seller_ai(ctx: dict, where: str) -> None:
    _SELLER_AI[where](ctx["env"])


@given("the LLM evaluates the brief as BLOCKED")
def given_llm_blocks_the_brief(ctx: dict) -> None:
    """The policy model returns a BLOCKED verdict if it is asked."""
    ctx["env"].set_policy_blocked("Brief violates the seller's advertising policy")


@given("the LLM evaluates the brief as ALLOWED")
def given_llm_allows_the_brief(ctx: dict) -> None:
    """The policy model returns an ALLOWED verdict if it is asked."""
    ctx["env"].set_policy_approved()


@given("the LLM evaluates the brief as BLOCKED only when the prompt names every saved prohibition")
def given_llm_blocks_on_saved_prohibitions(ctx: dict) -> None:
    """The policy model blocks the brief if its prompt names every saved prohibition, and fails otherwise."""
    ctx["env"].set_policy_blocked_if_prompt_names(ctx["saved_prohibitions"])


@given("the LLM policy service is unavailable")
def given_policy_model_unavailable(ctx: dict) -> None:
    """The policy model fails if it is asked."""
    ctx["env"].set_policy_unavailable()


@given("the platform has an AI credential of its own")
def given_platform_ai_credential(ctx: dict) -> None:
    """A Gemini key in the platform's environment, on every transport."""
    ctx["env"].set_platform_ai_credential()


@given(
    parsers.parse(
        "ranking is applied (brief provided, ranking prompt configured) with the seller's AI configured {where}"
    )
)
@given(parsers.parse("ranking is configured with the seller's AI {where}"))
def given_ranking_applied(ctx: dict, where: str) -> None:
    """The seller's ranking prompt and AI configuration; the When provides the brief."""
    _ranking_on(where)(ctx["env"])


@given(parsers.parse("ranking is configured but {failure}"))
def given_ranking_cannot_run(ctx: dict, failure: str) -> None:
    _RANKING_FAILURES[failure](ctx["env"])


def _score(ctx: dict, product_id: str, score: float) -> None:
    ctx.setdefault("relevance_scores", {})[product_id] = score
    ctx["env"].set_ranking_scores({product_id: score})


@given(parsers.parse("a product has relevance_score {score:f}"))
def given_product_score(ctx: dict, score: float) -> None:
    """Score "a product": the Background's one product, so the sentence names exactly one."""
    catalog = ctx["catalog"]
    assert len(catalog) == 1, f"'a product' is ambiguous in a catalog of {catalog}"
    _score(ctx, catalog[0], score)


@given(parsers.parse("a second product, after it in catalog order, has relevance_score {score:f}"))
def given_second_product_score(ctx: dict, score: float) -> None:
    product_id, name = _CATALOG[1]
    _add_catalog_product(ctx, product_id, name)
    _score(ctx, product_id, score)


@given(parsers.parse('the catalog also holds "{product_id}" declaring the channel {channel}'))
def given_product_declaring_a_channel(ctx: dict, product_id: str, channel: str) -> None:
    """A priced product after the Background's one, its channel written through the column's rule."""
    _add_catalog_product(ctx, product_id, f"{channel} inventory", channels=[channel])


# ── Core discovery and filters (#2822 PR 1) ─────────────────────────


@given("the tenant has an advertising_policy configured")
def given_advertising_policy_configured(ctx: dict) -> None:
    """A saved policy with checks on, run on the seller's own AI, whose model allows the brief.

    The policy prohibits an advertiser named for this scenario, so the policy prompt carries
    the env's nonce whatever brief the request sends; over e2e the scripted verdict answers
    only a prompt that carries it.
    """
    env = ctx["env"]
    _SELLER_AI["in ai_config"](env)
    env.configure_tenant_field(
        "advertising_policy",
        AdvertisingPolicyFactory(enabled=True, prohibited_advertisers=[_prohibited_advertiser(env)]),
    )
    env.set_policy_approved()


#: A reporting_capabilities document stored on the row, so the product does not take the
#: default the conversion supplies for a NULL column.
_STORED_REPORTING_CAPABILITIES = {
    "available_reporting_frequencies": ["hourly", "daily"],
    "expected_delay_minutes": 60,
    "timezone": "UTC",
    "supports_webhooks": False,
    "available_metrics": ["impressions", "clicks"],
    "date_range_support": "date_range",
}


@given(
    "the product catalog contains products with valid schema "
    "(format_ids, publisher_properties, pricing_options, reporting_capabilities)"
)
def given_catalog_with_valid_products(ctx: dict) -> None:
    """A second complete product after the Background's, its reporting_capabilities stored."""
    product_id, name = _CATALOG[1]
    _add_catalog_product(ctx, product_id, name, reporting_capabilities=_STORED_REPORTING_CAPABILITIES)


@given("the seller's AI ranks the catalog in reverse catalog order")
def given_ranking_reverses_the_catalog(ctx: dict) -> None:
    """Ranking on the seller's own AI, scoring each later product above the one before it.

    Every score clears the 0.1 threshold, so a ranked response is the reversed catalog and an
    unranked one is the catalog, and the two differ only if the catalog holds two products.
    """
    catalog = ctx["catalog"]
    assert len(catalog) >= 2, f"reverse order is catalog order for a catalog of {catalog}"
    _ranking_on("in ai_config")(ctx["env"])
    for position, product_id in enumerate(catalog):
        _score(ctx, product_id, round(0.2 + 0.1 * position, 2))


@given("no products match the specified filters and brief")
def given_no_product_matches_the_brief(ctx: dict) -> None:
    """The seller's AI scores every catalog product below the 0.1 relevance threshold."""
    _ranking_on("in ai_config")(ctx["env"])
    for product_id in ctx["catalog"]:
        _score(ctx, product_id, 0.05)


#: Products after the Background's, by delivery type and the countries they are sold in.
_DELIVERY_AND_COUNTRY_PRODUCTS: tuple[tuple[str, str, str, list[str]], ...] = (
    ("prod_d_us_guaranteed", "US Guaranteed Display", "guaranteed", ["US"]),
    ("prod_e_gb_guaranteed", "GB Guaranteed Display", "guaranteed", ["GB"]),
    ("prod_f_us_auction", "US Auction Display", "non_guaranteed", ["US"]),
)


def _add_delivery_and_country_product(ctx: dict, product_id: str) -> None:
    (row,) = [row for row in _DELIVERY_AND_COUNTRY_PRODUCTS if row[0] == product_id]
    _, name, delivery_type, countries = row
    _add_catalog_product(ctx, product_id, name, delivery_type=delivery_type, countries=countries)


@given("the catalog also holds a guaranteed US product, a guaranteed GB product and a non-guaranteed US product")
def given_products_by_delivery_type_and_country(ctx: dict) -> None:
    """One product each filter keeps, and one each of delivery_type and countries excludes."""
    for product_id, *_ in _DELIVERY_AND_COUNTRY_PRODUCTS:
        _add_delivery_and_country_product(ctx, product_id)


@given("inventory exists but every candidate is excluded by a filter")
def given_every_candidate_filtered_out(ctx: dict) -> None:
    """The Background's guaranteed product is sold only in GB, and the only US product is non-guaranteed.

    A request filtering on guaranteed US inventory then loses each candidate to one filter.
    """
    (background,) = ctx["catalog"]
    _rewrite_catalog_product(ctx, background, countries=["GB"])
    _add_delivery_and_country_product(ctx, "prod_f_us_auction")


@given(
    parsers.parse(
        'the catalog also holds a product enforcing "{first}" and "{second}" and a product enforcing only "{only}"'
    )
)
def given_products_enforcing_policies(ctx: dict, first: str, second: str, only: str) -> None:
    """Two products declaring enforced registry policies, after the Background's, which declares none."""
    _add_catalog_product(ctx, "prod_g_both_policies", "Fully Compliant Display", enforced_policies=[first, second])
    _add_catalog_product(ctx, "prod_h_one_policy", "Partly Compliant Display", enforced_policies=[only])


# ── When steps ──────────────────────────────────────────────────────


@when("the Buyer Agent sends a valid get_products request")
def when_get_products_valid_request(ctx: dict) -> None:
    """Dispatch a valid brief request with exactly the brand presence the Given names."""
    brand = ctx.get(_REQUEST_BRAND, OMIT)
    request = GetProductsRequestFactory.payload(brief=ctx["env"].scripted_brief(_BRIEF), brand=brand)
    if brand is OMIT:
        assert "brand" not in request, request
    else:
        assert request["brand"] == brand, request
    dispatch_request(ctx, **request)


@when("the system applies AI ranking")
@when("the Buyer Agent sends a get_products request with a brief")
@when("the Buyer Agent sends a get_products request with a brief and no buying_mode")
@when("the Buyer Agent sends a get_products request with a non-compliant brief")
@when("the Buyer Agent sends a get_products request with any brief content")
@when("the Buyer Agent sends a get_products request with a compliant brief")
def when_get_products_with_brief(ctx: dict) -> None:
    """Dispatch get_products with a brief, and no ``buying_mode``, through the current transport.

    One brief for every wording: whether it is "non-compliant" or "compliant" is the
    scripted policy model's verdict (a Given), not a property of the text. It carries the
    env's nonce (``scripted_brief``), which is what the scripted verdict answers to over e2e.

    No wording sends a mode, so the absence is checked on the request sent: the factory
    baseline defaults ``buying_mode`` to "brief", and a request built from it would grade
    brief mode where inv-079 grades the mode-less default.
    """
    request = {"brief": ctx["env"].scripted_brief(_BRIEF)}
    assert "buying_mode" not in request, f"a brief-only request must send no buying_mode: {request!r}"
    dispatch_request(ctx, **request)


@when(parsers.parse("the Buyer Agent sends a get_products request in {buying_mode} buying mode"))
def when_get_products_in_buying_mode(ctx: dict, buying_mode: str) -> None:
    """Dispatch get_products in the named buying mode through the current transport."""
    request = _BUYING_MODE_PAYLOADS[f"{buying_mode}_mode"].copy()
    if buying_mode == "brief":
        request["brief"] = ctx["env"].scripted_brief(_BRIEF)
    dispatch_request(ctx, **request)


# ── Catalog-driven discovery (#2710 item 8) ─────────────────────────
#
# This seller does not match catalogs (#2710 D3). get_products.mdx at the pinned 3.2.7
# allows that: catalog_applied is "Absent or `false` if no catalog was provided or the
# seller does not support catalog matching". Ungraded by any storyboard.


@when("the Buyer Agent sends a get_products request with:")
def when_get_products_with_table(ctx: dict, datatable: list) -> None:
    """Dispatch get_products with the field/value rows of the step's data table.

    Rows go through the shared table parser (``strict=True``, so a malformed row fails)
    and each value through the shared cell parser: JSON when it parses, the text otherwise.
    """
    table = table_rows(datatable)
    assert table and set(table[0]) == {"field", "value"}, f"expected a field/value table, got {datatable[0]}"
    request = {row["field"].strip(): parse_brand_gherkin_param(row["value"].strip()) for row in table}
    if request.get("pagination", {}).get("cursor") == "<opaque_cursor>":
        request["pagination"]["cursor"] = wire_field(ctx, "pagination.cursor")
    # What the buyer asked for, which a Then compares the wire against (required_policies).
    ctx["get_products_request"] = request
    dispatch_request(ctx, **request)


@when(parsers.parse("the Buyer Agent sends a get_products request with channels filter {partition}"))
def when_get_products_with_channels_filter(ctx: dict, partition: str) -> None:
    """Dispatch get_products filtering on one channel, on none, or on a list the schema refuses."""
    brief = ctx["env"].scripted_brief(_BRIEF)
    if partition == "not_provided":
        dispatch_request(ctx, brief=brief)
    elif partition == "empty_array":
        dispatch_request(ctx, brief=brief, filters={"channels": []})
    elif partition == "unknown_channel":
        # In no version of enums/channels.json.
        dispatch_request(ctx, brief=brief, filters={"channels": ["hologram"]})
    else:
        dispatch_request(ctx, brief=brief, filters={"channels": [partition]})


# ── Then steps ──────────────────────────────────────────────────────


@then(parsers.parse("the discovery result should be {outcome}"))
@then(parsers.parse("the filter result should be {outcome}"))
def then_filter_result(ctx: dict, outcome: str) -> None:
    """products[] is exactly the products the row names, or the request is refused as it says.

    ``products a, b`` and ``no products`` read products[], whose order is not graded;
    ``error CODE`` with optional ``naming FIELD`` grades the wire code and pinned recovery,
    the field when named, and a corrective suggestion for access-policy refusals.
    """
    if outcome.startswith("error "):
        code, _, field = outcome.removeprefix("error ").partition(" naming ")
        ctx["result"].assert_wire_error(
            code,
            recovery=recovery_by_code()[code],
            field=field or None,
            require_suggestion=code in {"AUTH_MISSING", "PERMISSION_DENIED"},
        )
    else:
        assert outcome == "no products" or outcome.startswith("products "), f"no grading for {outcome!r}"
        expected = [] if outcome == "no products" else outcome.removeprefix("products ").split(", ")
        actual = wire_product_ids(ctx)
        assert sorted(actual) == sorted(expected), f"Expected products {expected}, got {actual}"


@then("the product should be excluded from results")
def then_product_excluded(ctx: dict) -> None:
    """The scored product is dropped, and nothing else is: products[] is the catalog without it."""
    (excluded,) = ctx["relevance_scores"]
    expected = [product_id for product_id in ctx["catalog"] if product_id != excluded]
    actual = wire_product_ids(ctx)
    assert actual == expected, f"Expected products[] {expected} ({excluded!r} excluded), got {actual}"


@then("the product should be included in results sorted by score descending")
@then("the products should be ordered by relevance_score descending")
def then_products_sorted_by_score(ctx: dict) -> None:
    """products[] is every scored product, highest score first.

    Every product the scenario scores is at or above the threshold, so all of them are
    expected. The scores must order the products differently from the catalog, or this
    passes whether or not ranking ran.
    """
    scores: dict[str, float] = ctx["relevance_scores"]
    expected = sorted(scores, key=scores.__getitem__, reverse=True)
    assert expected != ctx["catalog"], f"score order {expected} equals catalog order, so ranking is not observable"
    actual = wire_product_ids(ctx)
    assert actual == expected, f"Expected products[] sorted by score {expected}, got {actual}"


def _wire_and_seeded_pricing(ctx: dict) -> list[tuple[list[dict[str, Any]], list[Any]]]:
    """Each returned product's wire ``pricing_options`` beside the rows its Given seeded.

    The result must be nonempty, or "every product" holds vacuously. Which products are
    returned is graded by the scenarios' own discovery Thens.
    """
    products = wire_field(ctx, "products")
    assert products, "Expected a nonempty products[], so the pricing of every product is observable"
    seeded: dict[str, list[Any]] = ctx["catalog_pricing"]
    return [(product["pricing_options"], seeded[product["product_id"]]) for product in products]


@then("every product should have pricing options without price values")
def then_anonymous_pricing_suppressed(ctx: dict) -> None:
    """A nonempty public result retains each seeded option's metadata and exposes no price values."""
    pairs = _wire_and_seeded_pricing(ctx)
    actual = [wire for wire, _ in pairs]
    expected = [
        [
            {
                "pricing_option_id": option.pricing_option_id,
                "pricing_model": option.pricing_model,
                "currency": option.currency,
                "max_bid": False,
            }
            for option in seeded
        ]
        for _, seeded in pairs
    ]
    assert actual == expected, f"Expected pricing options without prices {expected}, got {actual}"


@then("every product should retain its full pricing_options")
def then_pricing_retained(ctx: dict) -> None:
    """An authenticated caller gets each seeded option with its price (BR-RULE-004 INV-2).

    get_products.mdx "Authentication Behavior" at the pinned 3.2.7: credentials bring full
    pricing, so ``fixed_price`` is the stored rate. The anonymous half above grades the same
    rows with the price withheld.
    """
    pairs = _wire_and_seeded_pricing(ctx)
    actual = [[(option["pricing_option_id"], option.get("fixed_price")) for option in wire] for wire, _ in pairs]
    expected = [[(option.pricing_option_id, float(option.rate)) for option in seeded] for _, seeded in pairs]
    assert actual == expected, f"Expected pricing options {expected}, got {actual}"


@then("no products with allowed_principal_ids restrictions should be visible")
def then_anonymous_products_unrestricted(ctx: dict) -> None:
    """None of the deliberately seeded private products reaches the anonymous buyer."""
    assert set(wire_product_ids(ctx)).isdisjoint(ctx["restricted_product_ids"])


@then("the request should proceed to product discovery")
@then("the products should NOT be ranked by relevance (catalog order)")
@then("products should be returned unranked with no threshold applied")
@then("the request should proceed to product discovery without policy check")
@then("the request should proceed with full product catalog")
@then("the products should be the catalog, unfiltered by the buyer's catalog")
def then_full_catalog_in_catalog_order(ctx: dict) -> None:
    """products[] is the whole catalog, in catalog order: nothing ranked, filtered or blocked."""
    expected = ctx["catalog"]
    actual = wire_product_ids(ctx)
    assert actual == expected, f"Expected the catalog {expected} in catalog order, got {actual}"


def _wire_products(ctx: dict) -> list[dict]:
    """products[] off the wire, refusing an empty list: an "every product" Then over none grades nothing."""
    products = wire_field(ctx, "products")
    assert products, "products[] is empty, so a Then about every product would pass vacuously"
    return products


@then(
    "each product should have product_id, name, format_ids, publisher_properties, pricing_options, "
    "and reporting_capabilities"
)
def then_products_carry_core_fields(ctx: dict) -> None:
    """Each named member is on every product the buyer received, with a value."""
    fields = ("product_id", "name", "format_ids", "publisher_properties", "pricing_options", "reporting_capabilities")
    for product in _wire_products(ctx):
        missing = [field for field in fields if not product.get(field)]
        assert not missing, f"product {product.get('product_id')!r} lacks {missing} on the wire"


@then("each product should include brief_relevance explanation")
def then_products_explain_relevance(ctx: dict) -> None:
    """Each product carries the reason the seller's ranker gave for it (core/product.json brief_relevance)."""
    actual = {product["product_id"]: product.get("brief_relevance") for product in _wire_products(ctx)}
    expected = {product_id: scripted_ranking_reason(product_id) for product_id in actual}
    assert actual == expected, f"Expected brief_relevance {expected}, got {actual}"


@then("the products should NOT include brief_relevance field")
def then_products_without_relevance(ctx: dict) -> None:
    """No product the buyer received carries brief_relevance."""
    carrying = [product["product_id"] for product in _wire_products(ctx) if "brief_relevance" in product]
    assert not carrying, f"products {carrying} carry brief_relevance on the wire"


@then(parsers.parse('the response "{field}" array should be empty'))
def then_wire_array_empty(ctx: dict, field: str) -> None:
    """The member is on the wire as an empty array: an empty result is a completed success."""
    assert wire_field(ctx, field) == [], f"Expected {field}[] to be empty, got {wire_field(ctx, field)}"


@then(parsers.parse('every product should match the delivery_type "{delivery_type}"'))
def then_products_match_delivery_type(ctx: dict, delivery_type: str) -> None:
    """Every product the buyer received has the requested delivery_type, and one of another type existed."""
    seeded = ctx["catalog_columns"]
    assert any(columns["delivery_type"] != delivery_type for columns in seeded.values()), (
        f"the catalog holds no product other than {delivery_type!r}, so the filter excludes nothing"
    )
    actual = {product["product_id"]: product["delivery_type"] for product in _wire_products(ctx)}
    assert set(actual.values()) == {delivery_type}, f"Expected only {delivery_type!r} products, got {actual}"


@then(parsers.parse("every product should have countries overlapping with {countries}"))
def then_products_cover_countries(ctx: dict, countries: str) -> None:
    """Every product returned is sold in a requested country, or declares no countries (sold everywhere).

    core/product.json carries no countries member, so coverage is read off the seeded product
    each returned product_id names.
    """
    requested = set(parse_brand_gherkin_param(countries))
    seeded = ctx["catalog_columns"]
    outside = [
        product_id
        for product_id in wire_product_ids(ctx)
        if seeded[product_id]["countries"] and not requested & set(seeded[product_id]["countries"])
    ]
    assert _wire_products(ctx) and not outside, f"products {outside} are not sold in {sorted(requested)}"


@then("products with other delivery types should not be excluded from the response")
def then_other_delivery_types_kept(ctx: dict) -> None:
    """Every catalog product of a delivery type the buyer did not prefer is still in products[]."""
    preferred = set(ctx["get_products_request"]["preferred_delivery_types"])
    others = [
        product_id
        for product_id, columns in ctx["catalog_columns"].items()
        if columns["delivery_type"] not in preferred
    ]
    assert others != [], f"the catalog holds only {sorted(preferred)} products, so nothing could be excluded"
    actual = wire_product_ids(ctx)
    assert set(others) <= set(actual), f"products {sorted(set(others) - set(actual))} were excluded: got {actual}"


@then("every returned product should comply with each requested registry policy id")
def then_products_enforce_required_policies(ctx: dict) -> None:
    """products[] is exactly the catalog products enforcing every requested policy, each saying so on the wire."""
    required = set(ctx["get_products_request"]["required_policies"])
    expected = sorted(
        product_id
        for product_id, columns in ctx["catalog_columns"].items()
        if required <= set(columns["enforced_policies"] or ())
    )
    actual = {product["product_id"]: set(product.get("enforced_policies") or ()) for product in _wire_products(ctx)}
    assert sorted(actual) == expected, f"Expected products {expected}, got {sorted(actual)}"
    lacking = {
        product_id: sorted(required - enforced) for product_id, enforced in actual.items() if required - enforced
    }
    assert not lacking, f"products enforce too few of {sorted(required)} on the wire: {lacking}"


# ── NFR-003: the audit trail a get_products call leaves (#2710) ─────
#
# Audit logging is implementation-only: no AdCP obligation and no storyboard grades it.
# The rows are read from ``audit_logs`` (``env.get_audit_logs``), which is the audit
# authority on every transport, e2e_rest included. Each scenario starts with that table
# empty for its tenant, and the Givens write through factories, which audit nothing, so
# every row read here came from the request under test.


@then("the request should be logged with timestamp, principal_id, and request parameters")
def then_request_audited(ctx: dict) -> None:
    """The get_products row: when, who, and the summary of what was asked (brief, no filters, no brand)."""
    details = sole_audit_row(ctx, "get_products").details or {}
    expected = {
        "brief_length": len(ctx["env"].scripted_brief(_BRIEF)),
        "has_filters": False,
        "has_brand": False,
    }
    actual = {key: details.get(key) for key in expected}
    assert actual == expected, f"Expected request summary {expected} in the audit row, got {details}"


@then("the response should be logged with status and product count")
def then_response_audited(ctx: dict) -> None:
    """The get_products row records success and the number of products the buyer received."""
    row = sole_audit_row(ctx, "get_products")
    assert row.success is True, f"Expected the get_products audit row to record success, got {row.success!r}"
    received = len(wire_product_ids(ctx))
    logged = (row.details or {}).get("product_count")
    assert logged == received, f"Audit row logs product_count={logged!r}; the buyer received {received} products"


@then("policy check results should be logged (operation: policy_check)")
def then_policy_check_audited(ctx: dict) -> None:
    """The policy_check row records the ALLOWED verdict the seller's policy model gave this brief."""
    row = sole_audit_row(ctx, "policy_check")
    details = row.details or {}
    assert row.success is True, f"Expected the policy_check audit row to record success, got {row.success!r}"
    assert details.get("policy_status") == "allowed", f"Expected policy_status 'allowed', got {details}"
    assert details.get("brief") == ctx["env"].scripted_brief(_BRIEF), f"policy_check row logs another brief: {details}"


# ── BR-RULE-084: a catalog needs a brand ────────────────────────────
#
# ``dependencies: {"catalog": ["brand"]}`` in media-buy/get-products-request.json at the
# pinned 3.2.7, enforced by ``GetProductsRequest._SCHEMA_DEPENDENCIES``. The seller does no
# catalog matching, so a catalog with its brand is simply accepted. Graded by the shared
# outcome Thens (``the request should proceed normally``, ``the result should be``).

_CATALOG_REF = {"type": "product", "catalog_id": "gmc-primary"}
_BRAND_REF = {"domain": "acme.com"}

#: The catalog and brand each partition sends, each payload written once.
_CATALOG_BRAND_PARTITIONS: dict[str, dict[str, Any]] = {
    "catalog_with_brand": {"catalog": _CATALOG_REF, "brand": _BRAND_REF},
    "catalog_with_full_brand_ref": {"catalog": _CATALOG_REF, "brand": {**_BRAND_REF, "brand_id": "acme_outdoor"}},
    "catalog_without_brand": {"catalog": _CATALOG_REF},
    "no_catalog_with_brand": {"brand": _BRAND_REF},
    "no_catalog_no_brand": {},
}

#: The invariant scenarios' wordings, onto the partition each sends.
_CATALOG_BRAND_INVARIANTS = {
    "with catalog and brand": "catalog_with_brand",
    "with catalog but no brand": "catalog_without_brand",
    "without catalog": "no_catalog_no_brand",
}

#: The boundary outline's labels, onto the partition each sends (the pattern of
#: ``generic/when_request.py``'s boundary steps). The step claims exactly these labels of
#: the ``at boundary <boundary_point>`` sentence other UC-001 outlines share, so a label
#: it does not own is reported by pytest-bdd as a missing step, not raised as a KeyError.
_CATALOG_BRAND_BOUNDARIES = {
    "catalog present + brand present (both provided)": "catalog_with_brand",
    "catalog absent + brand absent (neither provided)": "no_catalog_no_brand",
    "catalog absent + brand present (brand alone)": "no_catalog_with_brand",
    "catalog present + brand absent (dependency violation)": "catalog_without_brand",
    "catalog present + brand with domain only (minimal brand-ref)": "catalog_with_brand",
    "catalog present + brand with domain and brand_id (full brand-ref)": "catalog_with_full_brand_ref",
}


def _send_catalog_brand(ctx: dict, partition: str) -> None:
    """Dispatch get_products with a brief and the catalog and brand *partition* names."""
    dispatch_request(ctx, brief=ctx["env"].scripted_brief(_BRIEF), **_CATALOG_BRAND_PARTITIONS[partition])


@when(parsers.re(rf"the Buyer Agent sends a get_products request (?P<wording>{_one_of(_CATALOG_BRAND_INVARIANTS)})"))
def when_get_products_catalog_brand_invariant(ctx: dict, wording: str) -> None:
    """The BR-RULE-084 invariant scenarios."""
    _send_catalog_brand(ctx, _CATALOG_BRAND_INVARIANTS[wording])


@when(
    parsers.re(
        rf"the Buyer Agent sends a get_products request with (?P<partition>{_one_of(_CATALOG_BRAND_PARTITIONS)})"
        r" field combination"
    )
)
def when_get_products_catalog_brand_partition(ctx: dict, partition: str) -> None:
    """The catalog/brand partition outline: the row names its partition."""
    _send_catalog_brand(ctx, partition)


@when(
    parsers.re(
        rf"the Buyer Agent sends a get_products request at boundary (?P<boundary_point>{_one_of(_CATALOG_BRAND_BOUNDARIES)})"
    )
)
def when_get_products_catalog_brand_boundary(ctx: dict, boundary_point: str) -> None:
    """The catalog/brand boundary outline: each label maps onto a partition."""
    _send_catalog_brand(ctx, _CATALOG_BRAND_BOUNDARIES[boundary_point])


# ── BR-RULE-079: buying_mode ────────────────────────────────────────
#
# get-products-request.json at the pinned 3.2.7 types ``buying_mode`` as the enum brief /
# wholesale / refine. A request without it keeps the pre-v3 default to brief (#2710 D1).
# Each token owns its complete request, including deliberate omissions of brand or brief.

_BRAND = {"brand": _BRAND_REF}


#: Whole request payloads, declared once per partition token. An absent key stays absent;
#: None is an explicit JSON null on every transport.
_BUYING_MODE_PAYLOADS: dict[str, dict[str, Any]] = {
    "brief_mode": {**_BRAND, "buying_mode": "brief", "brief": _BRIEF},
    "wholesale_mode": {**_BRAND, "buying_mode": "wholesale"},
    "refine_mode": {**_BRAND, "buying_mode": "refine", "refine": [REFINE_ENTRY]},
    "refine_mode_without_search_criterion": {"buying_mode": "refine", "refine": [REFINE_ENTRY]},
    "pre_v3_default": {**_BRAND, "brief": _BRIEF},
    "pre_v3_default_with_refine": {**_BRAND, "refine": [REFINE_ENTRY]},
    "unknown_value": {**_BRAND, "buying_mode": "auction", "brief": _BRIEF},
    "brief_mode_missing_brief": {**_BRAND, "buying_mode": "brief"},
    "brief_mode_with_refine": {**_BRAND, "buying_mode": "brief", "brief": _BRIEF, "refine": [REFINE_ENTRY]},
    "wholesale_with_brief": {**_BRAND, "buying_mode": "wholesale", "brief": _BRIEF},
    "wholesale_with_null_brief": {**_BRAND, "buying_mode": "wholesale", "brief": None},
    "wholesale_with_refine": {**_BRAND, "buying_mode": "wholesale", "refine": [REFINE_ENTRY]},
    "refine_mode_missing_refine": {**_BRAND, "buying_mode": "refine"},
    "refine_mode_with_brief_missing_refine": {**_BRAND, "buying_mode": "refine", "brief": _BRIEF},
    "brief_mode_with_feed_version": {
        **_BRAND,
        "buying_mode": "brief",
        "brief": _BRIEF,
        "if_wholesale_feed_version": "feed-v1",
    },
    "refine_mode_empty_refine": {**_BRAND, "buying_mode": "refine", "refine": []},
    "refine_mode_with_brief": {**_BRAND, "buying_mode": "refine", "brief": _BRIEF, "refine": [REFINE_ENTRY]},
    "brief_mode_with_pricing_version": {
        **_BRAND,
        "buying_mode": "brief",
        "brief": _BRIEF,
        "if_pricing_version": "pricing-v1",
    },
    "pre_v3_default_with_feed_version": {**_BRAND, "if_wholesale_feed_version": "feed-v1"},
    "wholesale_with_brief_and_catalog_without_brand": {
        "buying_mode": "wholesale",
        "brief": _BRIEF,
        "catalog": _CATALOG_REF,
    },
    "brief_without_brief_with_catalog_without_brand": {"buying_mode": "brief", "catalog": _CATALOG_REF},
}


#: Ext-d and boundary wordings mapped to the token of the exact request they send.
_BUYING_MODE_ROWS: dict[str, str] = {
    "buying_mode='refine' without brief, brand or filters": "refine_mode_without_search_criterion",
    "buying_mode=brief, no brief field": "brief_mode_missing_brief",
    "buying_mode=wholesale, brief present": "wholesale_with_brief",
    "buying_mode=wholesale, brief null": "wholesale_with_null_brief",
    "buying_mode=wholesale, refine present": "wholesale_with_refine",
    "buying_mode=refine, brief present, no refine array": "refine_mode_with_brief_missing_refine",
    "buying_mode=brief, brief present, if_wholesale_feed_version present": "brief_mode_with_feed_version",
    "buying_mode=refine, no refine array": "refine_mode_missing_refine",
    "buying_mode=refine, brief present, refine present": "refine_mode_with_brief",
    "buying_mode=brief, brief present, refine present": "brief_mode_with_refine",
    "buying_mode='brief' with brief present (valid brief mode)": "brief_mode",
    "buying_mode='wholesale' with no brief, no refine (valid wholesale mode)": "wholesale_mode",
    "buying_mode='refine' with refine=[1 entry] (valid refine mode, minItems boundary)": "refine_mode",
    "buying_mode absent, pre-v3 client (defaulted to brief)": "pre_v3_default",
    "buying_mode='auction' (unknown enum value)": "unknown_value",
    "buying_mode='brief', brief absent (required companion missing)": "brief_mode_missing_brief",
    "buying_mode='brief', refine present (prohibited companion present)": "brief_mode_with_refine",
    "buying_mode='wholesale', brief present (prohibited companion present)": "wholesale_with_brief",
    "buying_mode='wholesale', refine present (prohibited companion present)": "wholesale_with_refine",
    "buying_mode='refine', refine absent (required companion missing)": "refine_mode_missing_refine",
    "buying_mode='refine', refine=[] (minItems:1 boundary violation)": "refine_mode_empty_refine",
    "buying_mode='refine', brief present (prohibited companion present)": "refine_mode_with_brief",
    "buying_mode=brief, brief present, if_pricing_version present": "brief_mode_with_pricing_version",
    "buying_mode absent, refine present": "pre_v3_default_with_refine",
    "buying_mode absent, if_wholesale_feed_version present": "pre_v3_default_with_feed_version",
    "buying_mode=wholesale, brief present, catalog present, no brand": "wholesale_with_brief_and_catalog_without_brand",
    "buying_mode=brief, no brief field, catalog present, no brand": "brief_without_brief_with_catalog_without_brand",
}


_PARTITION_WORDING = "buying_mode configuration "


@when(parsers.re(r"the Buyer Agent sends a get_products request (?:with |at boundary )(?P<row>buying_mode.+)$"))
def when_get_products_buying_mode(ctx: dict, row: str) -> None:
    """Dispatch exactly the payload named by the partition, boundary or companion row."""
    token = row.removeprefix(_PARTITION_WORDING) if row.startswith(_PARTITION_WORDING) else _BUYING_MODE_ROWS[row]
    request = _BUYING_MODE_PAYLOADS[token]
    if token == "refine_mode_without_search_criterion":
        assert not {"brief", "brand", "filters"} & request.keys(), request
    dispatch_request(ctx, **request)


@given("the product catalog contains more products than the requested page size")
def given_two_product_pages(ctx: dict) -> None:
    """The Background supplies one product. Add ten for the feature's ten-row page."""
    for index in range(10):
        _add_catalog_product(ctx, f"prod_page_{index}", f"Display slot {index}")


@given("a previous get_products response included a pagination cursor")
@given("a previous get_products response indicated more results")
def given_product_cursor(ctx: dict) -> None:
    given_two_product_pages(ctx)
    dispatch_request(ctx, buying_mode="brief", brief="Display ads", pagination={"max_results": 10})
    assert wire_product_ids(ctx) == ctx["catalog"][:10]
    assert wire_field(ctx, "pagination.has_more") is True
    assert wire_field(ctx, "pagination.cursor")


@when("the Buyer Agent sends a get_products request with the cursor for the last page")
def when_fetch_last_product_page(ctx: dict) -> None:
    pagination = {"cursor": wire_field(ctx, "pagination.cursor"), "max_results": 10}
    dispatch_request(ctx, buying_mode="brief", brief="Display ads", pagination=pagination)


@then(parsers.parse("the response should contain at most {limit:d} products"))
def then_first_product_page(ctx: dict, limit: int) -> None:
    assert wire_product_ids(ctx) == ctx["catalog"][:limit]


@then("the response should contain the next page of products")
def then_next_product_page(ctx: dict) -> None:
    assert wire_product_ids(ctx) == ctx["catalog"][10:]


@then('the response pagination should have "has_more" as true')
def then_more_products(ctx: dict) -> None:
    assert wire_field(ctx, "pagination.has_more") is True


@then('the response pagination should include a "cursor" value')
def then_product_cursor(ctx: dict) -> None:
    assert wire_field(ctx, "pagination.cursor")


@then("the pagination should indicate whether more results exist")
@then('the response pagination should have "has_more" as false')
def then_last_product_page(ctx: dict) -> None:
    assert wire_product_ids(ctx) == ctx["catalog"][10:]
    assert wire_field(ctx, "pagination.has_more") is False


@then('the response pagination should NOT include a "cursor" value')
def then_no_product_cursor(ctx: dict) -> None:
    wire_absent(ctx, "pagination.cursor")


@given("the Buyer received the highest ranked product on page one")
def given_ranked_product_cursor(ctx: dict) -> None:
    dispatch_request(ctx, buying_mode="brief", brief="Display ads", pagination={"max_results": 1})
    assert wire_product_ids(ctx) == ctx["catalog"][1:]
    assert wire_field(ctx, "pagination.cursor")


@given("the seller revoked access to the second-ranked product")
def given_product_access_revoked(ctx: dict) -> None:
    ctx["env"].set_product_columns(ctx["catalog"][0], allowed_principal_ids=["another-buyer"])


@given(parsers.re(r"the ranking model (?P<change>reverses scores|is unavailable)"))
def given_ranking_change(ctx: dict, change: str) -> None:
    lower, higher = ctx["catalog"]
    if change == "is unavailable":
        ctx["env"].set_ranking_unavailable()
    else:
        ctx["env"].set_ranking_scores({lower: 0.9, higher: 0.5})


@then("the Buyer receives only the original second-ranked product")
def then_second_ranked_product(ctx: dict) -> None:
    assert wire_product_ids(ctx) == ctx["catalog"][:1]
    assert wire_field(ctx, "pagination.has_more") is False
    assert wire_field(ctx, "pagination.total_count") == 2
