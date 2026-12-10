"""UC-010 step definitions: get_adcp_capabilities discovery (batch 1).

Batch 1 covers the envelope + account families (#1592 / #1825):
main flow, auth policy, no-tenant minimal, account.* outlines, protocols
filter, context echo, and version negotiation. Batches 2-3 (media_buy
families, long tail) land behind the conftest wired-tags gate.

Wire-assert philosophy (tests/CLAUDE.md § wire_response): Then steps grade
the SERIALIZED wire (``ctx["wire_response"]``) via dotted-path resolution,
not the coerced typed payload. Absent means the key is NOT on the wire —
a JSON null would be schema-invalid for these optional-object fields and
is deliberately not treated as absent.

Givens describing tenant-config surface production does not have yet record
intent in ``ctx["capabilities_config"]``; those scenarios xfail at the Then
— the correct red for the S1/S2/S3 slices (do NOT invent config columns here).
"""

from __future__ import annotations

import json
import re
from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import (
    WIRE_MISSING,
    payload_or_none,
    require_payload,
    wire_absent,
    wire_absent_or_false,
    wire_dict,
    wire_field,
    wire_lookup,
)
from tests.bdd.steps.domain.uc006_sync_creatives import _CREATIVE_APPROVAL_MODES
from tests.bdd.steps.generic._dispatch import dispatch_request
from tests.bdd.steps.generic._table import bracket_list, comma_list
from tests.factories import AdvertisingPolicyFactory
from tests.harness.capabilities import DERIVE_IDENTITY, OMIT_IDENTITY, IdentityMode
from tests.helpers import pinned_schema
from tests.helpers.adcp_pin import EXPECTED_SPEC_VERSION

#: The pinned schema the capabilities Thens read their value sets and patterns from.
_CAPABILITIES_RESPONSE = "protocol/get-adcp-capabilities-response.json"


def _pinned_node(ref: str, *path: str) -> Any:
    """The node at *path* inside the pinned schema *ref* (the installed SDK's tree).

    A value set or pattern a Then grades against is READ from the pin, never restated in a
    scenario or a constant: a quoted copy describes the bundle it was copied from and keeps
    grading that bundle after the pin moves (a nine-value pricing-model list and a nine-value
    TMP surface list outlived the enums they were copied from).
    """
    node: Any = pinned_schema.load_canonicalized(ref)
    for key in path:
        node = node[key]
    return node


def _pinned_items_enum(ref: str, *path: str) -> frozenset[str]:
    """The closed set an array property's items admit, inline ``enum`` or a ``$ref``'d enum file."""
    items = _pinned_node(ref, *path, "items")
    if "$ref" in items:
        return frozenset(_pinned_node(items["$ref"], "enum"))
    return frozenset(items["enum"])


def _assert_release_precision(values: list[str], ref: str, *pattern_path: str) -> None:
    """Every value matches the release-precision pattern the pinned schema *ref* declares."""
    pattern = _pinned_node(ref, *pattern_path, "pattern")
    bad = [value for value in values if not re.fullmatch(pattern, value)]
    assert not bad, f"{bad!r} not release-precision per {ref} {'/'.join(pattern_path)}/pattern {pattern!r}"


#: 3.1.1 billing-party enum (dist/schemas/3.1.1/enums/billing-party.json).
BILLING_PARTY_ENUM = {"operator", "agent", "advertiser"}

#: 3.1.1 reporting delivery methods enum
#: (get-adcp-capabilities-response.json#/properties/media_buy/properties/reporting_delivery_methods).
REPORTING_DELIVERY_ENUM = {"webhook", "offline"}

#: 3.1.1 webhook-signing algorithm enum — the closed set the adcp/webhook-signing/v1 profile
#: permits (get-adcp-capabilities-response.json#/properties/webhook_signing/properties/algorithms/items/enum;
#: minItems 1, uniqueItems). Other values are reserved and MUST NOT be emitted under v1.
WEBHOOK_SIGNING_ALGORITHM_ENUM = {"ed25519", "ecdsa-p256-sha256"}

#: 3.1.1 media channels enum, in schema order — the 20 canonical values
#: (dist/schemas/3.1.1/enums/channels.json#/enum). primary_channels items $ref
#: this enum; there is no minItems/uniqueItems constraint, so the graded contract
#: is set-equality against these 20 values.
CHANNELS_ENUM = [
    "display",
    "olv",
    "social",
    "search",
    "ctv",
    "linear_tv",
    "radio",
    "streaming_audio",
    "podcast",
    "dooh",
    "ooh",
    "print",
    "cinema",
    "email",
    "gaming",
    "retail_media",
    "influencer",
    "affiliate",
    "product_placement",
    "sponsored_intelligence",
]

# ── Wire helpers ─────────────────────────────────────────────────────


def _config(ctx: dict) -> dict:
    """Declared tenant-capability intent recorded by Given steps."""
    return ctx.setdefault("capabilities_config", {})


def _quoted_list(text: str) -> list[str]:
    """Parse '"a", "b"' / 'display, social' step fragments into a list."""
    return re.findall(r'"([^"]*)"', text) or comma_list(text)


def _assert_schema_valid(ctx: dict) -> None:
    """Re-validate the serialized wire body through the pinned GetAdcpCapabilitiesResponse
    model (generated from get-adcp-capabilities-response.json) — a response that dropped a
    required field or carried an out-of-constraint value raises ValidationError here."""
    from adcp.types import GetAdcpCapabilitiesResponse

    GetAdcpCapabilitiesResponse.model_validate(wire_dict(ctx))


def _assert_wire_paths_present(ctx: dict, *paths: str) -> None:
    """Grade that every dotted *path* is on the success wire, present AND non-null.

    The one implementation of the "these blocks must be on the wire" verdict —
    three copies of the same loop lived in this module. wire_field carries the dual
    assert, and its loud guard reports the RECORDED ERROR when the dispatch failed,
    so this is a verdict on every path: a Then delegating here can never return
    having graded nothing.
    """
    for path in paths:
        wire_field(ctx, path)


def _assert_satisfy_row(ctx: dict, table: dict[str, Any], row: str, *, kind: str) -> None:
    """Run the wired assertion for one ``... should satisfy <row>`` outline column.

    Sole dispatcher behind :func:`then_targeting_satisfies` and
    :func:`then_response_satisfies`, whose bodies were byte-identical over two
    different tables. Every path here ends in a verdict: a wired row EXECUTES its
    assertion, and a lookup miss RAISES — an unwired Examples row is a wiring
    defect, never a quiet pass.
    """
    key = row.strip()
    assertion = table.get(key)
    if assertion is None:
        raise NotImplementedError(f"UC-010 {kind} row not wired: {key!r} (#1592)")
    assertion(ctx)


def _assert_capabilities_success(ctx: dict) -> None:
    """A valid (possibly degraded) capabilities response: no recorded error, no wire error
    envelope, and the top-level required blocks (adcp, supported_protocols) on the wire
    (get-adcp-capabilities-response.json#/required = [adcp, supported_protocols])."""
    # No hand-rolled "did it error?" check: wire_field reads through _wire_body,
    # which already raises "expected a success response, got error: ..." naming the
    # error — one primitive per envelope region.
    _assert_wire_paths_present(ctx, "adcp", "supported_protocols")


def _assert_capabilities_config_error(ctx: dict, *, block: str | None = None) -> None:
    """A seller-side config rejection: the builder refused to emit a conformant response and
    surfaced CONFIGURATION_ERROR (recovery terminal — a deployment fault the buyer cannot fix
    and MUST NOT auto-retry; enums/error-code.json#/enumMetadata/CONFIGURATION_ERROR).
    The code and its recovery ARE the contract; the sentence is derived from the code through
    CODE_TABLE, so asserting both would check the table against itself.

    ``block`` pins WHICH declaration the builder refused, and it is graded on
    ``errors[0].field``, not on the message (#1291 D1). That is not a softening of the
    obligation but the only channel that still carries it: ``AdCPSalesAgentError`` has no
    ``message=``, so every CONFIGURATION_ERROR reaches the buyer with the SAME CODE_TABLE
    sentence, while ``CapabilityDeclarations._reject`` raises
    ``field="capability_declarations.<block>.<member>"``. Without the pin any
    CONFIGURATION_ERROR satisfies the row — including the unbacked-block and pydantic
    extra-field refusals that fire before the rule under test is ever evaluated — so a
    graduation could be bought by the WRONG refusal.
    """
    ctx["result"].assert_wire_error("CONFIGURATION_ERROR", recovery="terminal")
    if block is None:
        return
    field = (ctx["result"].wire_error_object() or {}).get("field")
    assert isinstance(field, str) and block in field, (
        f"the CONFIGURATION_ERROR does not name {block!r} in errors[0].field, so it is not "
        f"the refusal this row grades: {field!r}"
    )


# ── Givens: tenant / adapter / DB state ──────────────────────────────


@given("the tenant has full capabilities configured")
@given("the tenant uses the mock adapter with full capabilities configured")
def given_full_capabilities(ctx: dict) -> None:
    """Declare the full-capability tenant.

    Most of "full capabilities" has no production capability-config surface yet —
    that part records intent, and the value asserts xfail until S1/S3 land. The one
    part that IS real is the adapter's pricing-model set: production derives
    media_buy.supported_pricing_models from adapter.get_supported_pricing_models(),
    so "the tenant uses the mock adapter with full capabilities configured" is
    realized by having the adapter report the mock adapter's own set (@T-UC-010-pricing
    grades it). The env's default adapter reports NO pricing models, because absence
    is what production emits when nothing is determined — it is a declared state here,
    never a harness default.
    """
    _config(ctx)["full"] = True
    ctx["env"].set_supported_pricing_models()


@given("the tenant supports audience targeting")
def given_supports_audience_targeting(ctx: dict) -> None:
    """Declare audience-targeting support. Production does not emit the
    media_buy.audience_targeting block yet (#1855) — records intent; the
    value asserts xfail until the block lands."""
    _config(ctx)["audience_targeting"] = True


@given("the tenant supports conversion tracking")
def given_supports_conversion_tracking(ctx: dict) -> None:
    """Declare conversion-tracking support. Production does not emit the
    media_buy.conversion_tracking block yet (#1855) — records intent; the
    presence/value asserts xfail until the block lands."""
    _config(ctx)["conversion_tracking"] = True


@given("the adapter is unavailable")
@given("a tenant is resolvable but adapter is unavailable")
def given_adapter_unavailable(ctx: dict) -> None:
    """Adapter factory raises — production has no channel evidence and omits primary_channels.

    Owns both spellings. The "a tenant is resolvable but ..." one was a second
    function with the same body plus a ``has_tenant`` flag no step read; tenant
    resolvability is the env's default, so the two sentences name the same state.

    A real publisher partner is seeded (salesagent-piyo) so media_buy.portfolio stays
    populated: portfolio is now omitted entirely, never fabricated, when no real
    publisher domain exists, and the degradation rows bound to this Given grade the
    adapter failure's CHANNEL degradation — publisher-domain resolution is the db_fail
    and adapter_and_db_fail rows' concern, and they assert the omission directly.
    """
    ctx["env"].make_adapter_unavailable()
    _hold_publishers(ctx, ["degradation-fixture.com"], authorizing=True)


@given("the database query fails")
@given("a tenant is resolvable but database query fails")
def given_database_query_fails(ctx: dict) -> None:
    """Publisher-partner DB read fails — production has no real publisher domain to
    report, so media_buy.portfolio is omitted entirely rather than fabricated.

    Owns both spellings for the same reason ``given_adapter_unavailable`` does; the
    "a tenant is resolvable but ..." one carried only an unread ``has_tenant`` flag.
    """
    ctx["env"].break_tenant_config_db()


@given(parsers.parse("the tenant offers products in channels {channels}"))
def given_portfolio_channels(ctx: dict, channels: str) -> None:
    """Seed the catalog whose channels the portfolio summarizes.

    Was "the tenant has an adapter with channels ...", which named the wrong
    source: 3.1.1 calls the field "Primary advertising channels in this PORTFOLIO"
    (get-adcp-capabilities-response.json#/properties/media_buy/properties/portfolio/
    properties/primary_channels), the portfolio is the product catalog, and
    ``Product.channels`` is the per-tenant column ``get_products`` already filters
    on. An adapter's ``default_channels`` is a per-adapter-TYPE class constant and
    can only be the fallback for a seller with no catalog.
    """
    ctx["env"].set_portfolio_channels(_quoted_list(channels))


def _hold_publishers(ctx: dict, domains: list[str], *, authorizing: bool) -> None:
    """One publisher per domain: its stored adagents.json authorizing this seller, or never fetched.

    Only a publisher whose stored file authorizes the seller is one it may name in
    ``portfolio.publisher_domains``. The document is stored through the ingest service's
    apply half (``tests.factories.publisher.authorize_publishers``), the one way a property
    becomes authorized.
    """
    from tests.factories.publisher import PublisherFactory, authorize_publishers

    for domain in domains:
        address = ctx["env"].publisher_address(domain)
        if authorizing:
            authorize_publishers(ctx["tenant"], address)
        else:
            PublisherFactory(tenant=ctx["tenant"], domain=address)


@given(parsers.re(r"the tenant has (?P<state>verified|unverified) publisher partnerships with domains (?P<domains>.+)"))
def given_publisher_partnerships(ctx: dict, state: str, domains: str) -> None:
    """``verified``: the publisher's stored adagents.json authorizes this seller; ``unverified``: never fetched."""
    _hold_publishers(ctx, _quoted_list(domains), authorizing=state == "verified")


@given(
    parsers.re(
        r'the tenant holds an authorized property on (?:"(?P<domain>[^"]+)"|(?P<own_host>its own host)) '
        r'with verification status "(?P<status>[a-z]+)"'
    )
)
def given_authorized_property(ctx: dict, domain: str | None, own_host: str | None, status: str) -> None:
    """The publisher at *domain* (or the tenant's own host) in one of three states.

    ``verified``: its stored adagents.json authorizes this seller for a property;
    ``pending``: held but never fetched; ``failed``: its last fetch failed and nothing is
    stored. Properties come only from a publisher's file, so these are the states a
    publisher's authorization can be in.
    """
    from tests.factories.publisher import PublisherFactory, authorize_publishers

    publisher_domain = ctx["tenant"].virtual_host_name if own_host else domain
    assert publisher_domain is not None
    if status == "verified":
        authorize_publishers(ctx["tenant"], publisher_domain)
    elif status == "pending":
        PublisherFactory(tenant=ctx["tenant"], domain=publisher_domain)
    elif status == "failed":
        PublisherFactory(
            tenant=ctx["tenant"],
            domain=publisher_domain,
            fetch_status="not_found",
            fetch_error="adagents.json not found for this domain",
        )
    else:
        raise AssertionError(f"no publisher state {status!r}")


@given(parsers.parse("the stored adagents.json of the tenant's own host was last fetched {hours:d} hours ago"))
def given_own_host_document_aged(ctx: dict, hours: int) -> None:
    """Move the last successful fetch of the tenant's own-host publisher back *hours* (the harness clock)."""
    from datetime import UTC, datetime, timedelta

    from src.core.database.models import Publisher

    session = ctx["env"].get_session()
    publisher = session.get(Publisher, (ctx["tenant"].tenant_id, ctx["tenant"].virtual_host_name))
    assert publisher is not None and publisher.fetched_at is not None, "the tenant holds no stored own-host document"
    publisher.fetched_at = datetime.now(UTC) - timedelta(hours=hours)
    session.commit()


@given("the adapter provides targeting capabilities including geo")
def given_adapter_geo_targeting(ctx: dict) -> None:
    ctx["env"].set_targeting_capabilities(geo_countries=True, geo_regions=True, nielsen_dma=True)


@given("the tenant offers products spanning all 20 channels enum values")
def given_catalog_spans_all_canonical_channels(ctx: dict) -> None:
    """Seed a catalog covering every 3.1.1 channels enum value (channels.json#/enum).
    Production unions each product's channels and maps them through CHANNEL_MAPPING
    onto primary_channels, so this grades the mapping's completeness over a real
    catalog -- 20 products, one channel each, which is also what exercises the union."""
    ctx["env"].set_portfolio_channels(list(CHANNELS_ENUM))


@given("the adapter resolves but enumerating its channels fails")
def given_adapter_channel_enumeration_fails(ctx: dict) -> None:
    """Adapter class resolves; reading default_channels raises."""
    ctx["env"].make_adapter_channel_enumeration_fail()


@given(parsers.parse("the adapter is in {adapter_state} state"))
def given_adapter_state(ctx: dict, adapter_state: str) -> None:
    """available → default happy adapter (channels + full targeting);
    unavailable → the adapter factory raises, so production omits primary_channels
    (unknown scope) and drops adapter-derived media_buy sections."""
    if adapter_state == "unavailable":
        ctx["env"].make_adapter_unavailable()
    elif adapter_state != "available":
        raise ValueError(f"unknown adapter_state: {adapter_state!r}")


@given(parsers.parse("the tenant has {capability} configured as {capability_state}"))
def given_capability_configured(ctx: dict, capability: str, capability_state: str) -> None:
    """Record tenant-config capability intent (audience targeting / conversion
    tracking, enabled|disabled). Production has no capability-config surface yet
    (#1592) — this records intent; the media_buy.<section> block is not emitted,
    so the 'present' rows xfail at the Then."""
    if capability_state not in ("enabled", "disabled"):
        raise ValueError(f"unknown capability_state: {capability_state!r}")
    key = capability.strip().replace(" ", "_")
    _config(ctx)[key] = capability_state == "enabled"


@given("the adapter provides full targeting capabilities")
def given_adapter_full_targeting(ctx: dict) -> None:
    """Seed the adapter with every TargetingCapabilities boolean dimension True.
    Production maps geo_countries/geo_regions/geo_metros/geo_postal_areas off this;
    the richer dimensions (age_restriction, language, keyword_targets,
    negative_keywords, geo_proximity) have NO adapter surface and are never built."""
    from dataclasses import fields as _dc_fields

    from src.adapters.base import TargetingCapabilities

    ctx["env"].set_targeting_capabilities(**{f.name: True for f in _dc_fields(TargetingCapabilities)})


@given("the seller's ad server is Google Ad Manager")
def given_seller_ad_server_is_gam(ctx: dict) -> None:
    """The tenant's adapter is Google Ad Manager, resolved by production from its AdapterConfig row."""
    ctx["env"].use_gam_adapter_class()


@given(parsers.parse("the adapter provides targeting as {config}"))
def given_adapter_targeting_config(ctx: dict, config: str) -> None:
    """Realize an outline-row adapter targeting config (targeting-partitions).

    Only the TargetingCapabilities boolean dimensions have an adapter surface, so
    dotted/native tokens (age_restriction.supported, geo_postal_areas US=[...],
    keyword_targets.*, geo_proximity.*) are recorded as intent — production has no
    way to emit them, which is exactly why those rows are production gaps."""
    from dataclasses import fields as _dc_fields

    from src.adapters.base import TargetingCapabilities

    if "adapter unavailable" in config:
        ctx["env"].make_adapter_unavailable()
        return
    known = {f.name for f in _dc_fields(TargetingCapabilities)}
    if "all dimensions reported" in config:
        ctx["env"].set_targeting_capabilities(**dict.fromkeys(known, True))
        return
    # Default geo_countries/geo_regions on; every nested dimension off unless the
    # row explicitly sets it (so "no nested sub-properties" yields metros/postal absent).
    dims = dict.fromkeys(known, False)
    dims["geo_countries"] = True
    dims["geo_regions"] = True
    for match in re.finditer(r"([a-z_]+(?:\.[a-z_]+)?)\s*=\s*(true|false)", config):
        field = match.group(1).split(".")[-1]
        if field in known:
            dims[field] = match.group(2) == "true"
    # Native postal tokens (e.g. 'US=["zip"]', 'DE=["plz"]') -- the R4 native-map
    # scenario rows spell postal dimensions by (country, system), not by field
    # name; translate via the SAME table production uses (single source, DRY).
    from src.services.seller_capabilities import _POSTAL_AREA_TABLE

    postal_field_by_country_system = {(c, s): field for field, (c, s) in _POSTAL_AREA_TABLE.items()}
    for match in re.finditer(r'([A-Z]{2})=\["([a-z_]+)"\]', config):
        field = postal_field_by_country_system.get((match.group(1), match.group(2)))
        if field:
            dims[field] = True
    ctx["env"].set_targeting_capabilities(**dims)


@given("a tenant is resolvable and adapter and DB are available with all features")
def given_full_degradation_baseline(ctx: dict) -> None:
    """full_response degradation row: happy path (default env — adapter + DB up)."""
    _config(ctx)["full"] = True


@given("a tenant is resolvable but both adapter and DB fail")
def given_tenant_adapter_and_db_fail(ctx: dict) -> None:
    """adapter_and_db_fail row: both degrade — [display] channels and no portfolio."""
    ctx["env"].make_adapter_unavailable()
    ctx["env"].break_tenant_config_db()


@given("a tenant is resolvable but no auth principal available")
def given_tenant_no_principal(ctx: dict) -> None:
    """no_principal row: tenant resolves, caller presents no token (anonymous).
    Per INV-4 the adapter is tenant-only/principal-free, so adapter-derived channels
    are NOT degraded by the missing principal — the [display] expectation is the gap.

    The same state ``the Buyer has no authentication credentials`` establishes, so it is
    that step's body, not a second copy of it."""
    from tests.bdd.steps.generic.given_auth import given_buyer_no_auth

    given_buyer_no_auth(ctx)


@given(
    parsers.re(
        r"a tenant is resolvable but adapter unavailable or "
        r"(?P<capability>audience targeting|conversion tracking) disabled$"
    )
)
def given_tenant_section_absent(ctx: dict, capability: str) -> None:
    """audience_targeting_absent / conversion_tracking_absent rows: model the
    'adapter unavailable' leg (the capabilities builder never emits these blocks
    regardless, so they are absent on the wire)."""
    ctx["env"].make_adapter_unavailable()
    _config(ctx)[capability.replace(" ", "_")] = False


@given("a tenant is resolvable but creative not in supported_protocols")
def given_tenant_creative_absent(ctx: dict) -> None:
    """creative_absent row: production advertises only the media_buy protocol, so
    the creative section is never emitted."""
    _config(ctx)["supported_protocols"] = ["media_buy"]


@given("the system has known state before the request")
def given_state_snapshot(ctx: dict) -> None:
    ctx["state_snapshot"] = _db_state_snapshot(ctx["env"])


def _db_state_snapshot(env: Any) -> dict[str, int]:
    """Row counts of the mutable tables a capabilities call could touch."""
    from src.core.database.models import MediaBuy, Principal, Publisher, Tenant

    env._commit_factory_data()
    return {model.__tablename__: len(env.query(model)) for model in (Tenant, Principal, Publisher, MediaBuy)}


# ── Givens: auth state ───────────────────────────────────────────────


@given(parsers.re(r"the Buyer has (?P<token_state>no|valid|invalid) authentication$"))
def given_token_state(ctx: dict, token_state: str) -> None:
    ctx["token_state"] = token_state


@given("the Buyer has an invalid authentication token")
def given_invalid_token(ctx: dict) -> None:
    ctx["token_state"] = "invalid"


def _credential_for_token_state(ctx: dict) -> Any:
    """Map the declared token_state onto the credential the dispatch presents.

    - no      → nothing presented, tenant still addressed (tenant Given holds)
    - valid   → env default (the principal row's token)
    - invalid → a token matching no Principal row; the real chain refuses it with
                AUTH_INVALID on every transport alike (presented, not verified)
    """
    from tests.harness._base import INVALID_TOKEN

    env = ctx["env"]
    state = ctx.get("token_state", "valid")
    if state == "no":
        return env.credential(token=None)
    if state == "invalid":
        return env.credential(token=INVALID_TOKEN)
    return _DEFAULT


_DEFAULT = object()


# ── Givens: account-family tenant config ─────────────────────────────


@given(parsers.parse("the tenant is configured with require_operator_auth {configured}"))
def given_require_operator_auth(ctx: dict, configured: str) -> None:
    _config(ctx)["require_operator_auth"] = configured  # true|false|omitted (intent only)


@given(parsers.parse("the tenant is configured with require_operator_auth true and OAuth support {oauth_state}"))
def given_oauth_support(ctx: dict, oauth_state: str) -> None:
    _config(ctx)["require_operator_auth"] = "true"
    match = re.search(r"enabled at (\S+)", oauth_state)
    _config(ctx)["authorization_endpoint"] = match.group(1) if match else None


@given(parsers.parse("the tenant is configured with required_for_products {configured}"))
def given_required_for_products(ctx: dict, configured: str) -> None:
    _config(ctx)["required_for_products"] = configured


@given(parsers.parse("the tenant billing policy is configured as {billing_config}"))
def given_billing_policy(ctx: dict, billing_config: str) -> None:
    """REAL config: tenants.supported_billing exists (#1521 lineage) — write it."""
    billing = _quoted_list(billing_config)
    ctx["env"].configure_tenant_field("supported_billing", billing)
    _config(ctx)["supported_billing"] = billing


@given("the tenant does not expose the get_account_financials task")
def given_no_account_financials(ctx: dict) -> None:
    _config(ctx)["account_financials"] = False


@given("a tenant is resolvable with partial account config")
def given_partial_account_config(ctx: dict) -> None:
    _config(ctx)["partial_account"] = True


@given("a tenant is resolvable with an explicitly empty billing policy")
def given_empty_billing_policy(ctx: dict) -> None:
    """empty_billing_policy row: REAL config, written through the same column the
    "the tenant billing policy is configured as ..." Given writes.

    ``tenants.supported_billing = []`` is the explicitly-configured empty set,
    which ``resolve_supported_billing`` (src/core/billing_policy.py) preserves
    as-is -- only ``None`` means "unconfigured, supports the full enum". So this
    is the one tenant shape for which NO schema-legal account block exists
    (supported_billing is required on the block AND minItems 1), and the block
    must be omitted whole.
    """
    ctx["env"].configure_tenant_field("supported_billing", [])
    _config(ctx)["supported_billing"] = []


@given(parsers.parse("the tenant capabilities are configured as {capability_config}"))
def given_capability_config(ctx: dict, capability_config: str) -> None:
    """Outline-row config declaration (features-partitions). Records the raw
    row text; the row→assertion table in the satisfy-Then grades it.

    ``sandbox={true,false}`` is the one token in this outline with a REAL
    tenant-config surface (Tenant.account_sandbox) rather than a pure Then-side
    echo -- write it through configure_tenant_field so the sandbox_disabled row
    isn't silently graded against the untouched DB default (#1721 M4; was the
    same missing-Given-side-write class of gap as T-UC-010-main's).
    """
    _config(ctx)["row"] = capability_config
    match = re.search(r"\bsandbox=(true|false)\b", capability_config)
    if match:
        ctx["env"].configure_tenant_field("account_sandbox", match.group(1) == "true")


# ── Givens: creative_approval_mode (real config: tenant.approval_mode) ─────


@given(parsers.parse("the tenant creative approval mode is configured as {configured}"))
def given_creative_approval_mode(ctx: dict, configured: str) -> None:
    """Write the tenant's creative-review setting, ``tenant.approval_mode``.

    The same column sync_creatives routes review on (``_apply_approval_mode``), which is
    what media_buy.creative_approval_mode advertises, so this row grades the signal against
    the setting the UC-006 approval scenarios grade the behaviour of. The cell is the stored
    value itself: ``auto-approve``, ``require-human`` or ``ai-powered``.
    """
    configured = configured.strip()
    assert configured in _CREATIVE_APPROVAL_MODES, (
        f"unknown tenant approval_mode {configured!r}; the column holds one of {_CREATIVE_APPROVAL_MODES}"
    )
    ctx["env"].configure_tenant_field("approval_mode", configured)


# ── Givens: version negotiation ──────────────────────────────────────


@given(parsers.parse("the seller speaks adcp release-precision versions {versions}"))
def given_seller_versions(ctx: dict, versions: str) -> None:
    versions_list = _quoted_list(versions)
    _config(ctx)["supported_versions"] = versions_list
    ctx["env"].set_supported_versions(versions_list)


@given(parsers.parse('the seller\'s build_version is "{build_version}"'))
def given_seller_build_version(ctx: dict, build_version: str) -> None:
    _config(ctx)["build_version"] = build_version
    ctx["env"].set_build_version(build_version)


# ── When cluster ─────────────────────────────────────────────────────


def _call_capabilities(ctx: dict, **kwargs: Any) -> None:
    """Single funnel for every capabilities dispatch (DRY).

    ``ctx["credential"]`` (the no-auth and no-tenant Givens) is honored by
    ``dispatch_request`` itself. This funnel appends each dispatch's typed payload to
    ctx["response_history"] for dual-call comparisons. The payload comes from
    payload_or_none, which reads THIS dispatch's TransportResult: it is None exactly
    when the dispatch errored (or never happened), which is the distinction the
    dual-call Then grades.
    """
    dispatch_request(ctx, **kwargs)
    # payload_or_none: the history records BOTH outcomes, so a dispatch that
    # errored must contribute an (None, error) tuple rather than raise here —
    # then_dual_call_identity is the step that grades presence.
    ctx.setdefault("response_history", []).append((payload_or_none(ctx), ctx.get("error")))


@when("the Buyer Agent calls get_adcp_capabilities")
@when("the Buyer Agent calls get_adcp_capabilities without context")
@when("the Buyer Agent calls get_adcp_capabilities authenticated with a valid principal_id")
def when_call_capabilities(ctx: dict) -> None:
    """Plain dispatch aliases: no-context and valid-principal are the default
    call shape (the env default identity IS the valid principal)."""
    _call_capabilities(ctx)


@when(parsers.parse("the Buyer Agent calls get_adcp_capabilities with protocols filter {protocols}"))
def when_call_with_protocols(ctx: dict, protocols: str) -> None:
    _call_capabilities(ctx, protocols=json.loads(protocols))


@when(parsers.parse("the Buyer Agent calls get_adcp_capabilities with context {context}"))
def when_call_with_context(ctx: dict, context: str) -> None:
    request_context = json.loads(context)
    _call_capabilities(ctx, context=request_context)


@when(parsers.parse("the Buyer Agent calls get_adcp_capabilities with ext {ext}"))
def when_call_with_ext(ctx: dict, ext: str) -> None:
    """Send a vendor-namespaced request ``ext`` object.

    get-adcp-capabilities-request.json (3.1.1) declares ``ext`` as core/ext.json —
    an always-optional, vendor-namespaced extension object — on a request whose
    schema is ``additionalProperties: true``. Dispatching it through the ordinary
    ``_call_capabilities`` funnel means each transport carries it the way that
    transport carries any other request field, so a transport that cannot express
    ``ext`` at all surfaces here as a wire rejection rather than a silent drop.
    """
    _call_capabilities(ctx, ext=json.loads(ext))


@when(parsers.parse('the Buyer Agent calls get_adcp_capabilities with adcp_version "{version}"'))
def when_call_with_adcp_version(ctx: dict, version: str) -> None:
    _call_capabilities(ctx, adcp_version=version)


@when(parsers.parse("the Buyer Agent calls get_adcp_capabilities with adcp_major_version {major:d}"))
def when_call_with_major_version(ctx: dict, major: int) -> None:
    _call_capabilities(ctx, adcp_major_version=major)


@when("the Buyer Agent calls get_adcp_capabilities without authentication")
def when_call_unauthenticated(ctx: dict) -> None:
    _call_capabilities(ctx, credential=ctx["env"].credential(token=None))


@when("the Buyer Agent invokes get_adcp_capabilities")
def when_invoke_capabilities(ctx: dict) -> None:
    """Auth-outline dispatch. Names NO transport, deliberately.

    It must not match ``... via (MCP|A2A|REST)`` and assign ``ctx["transport"]`` from the
    outline's own column: that overrides the pytest-level parametrization, and with the
    transport supplied as DATA the Examples table can grade A2A differently from MCP and
    REST. With no column, the transport comes from the shared parametrization, so one row
    runs on every transport and a per-transport answer is unwritable here.
    """
    credential = _credential_for_token_state(ctx)
    if credential is _DEFAULT:
        _call_capabilities(ctx)
    else:
        _call_capabilities(ctx, credential=credential)


# ── Thens: adcp envelope ─────────────────────────────────────────────


@then("the response should include adcp.major_versions containing 3")
def then_major_versions(ctx: dict) -> None:
    assert 3 in wire_field(ctx, "adcp.major_versions")


@then(
    "adcp.idempotency.supported should be exactly true or false, and when false "
    "replay_ttl_seconds and in_flight_max_seconds should be absent"
)
def then_idempotency_discriminator(ctx: dict) -> None:
    """oneOf discriminator invariant (get-adcp-capabilities-response.json
    #/properties/adcp/properties/idempotency/oneOf): supported is the boolean
    discriminator; on the IdempotencyUnsupported branch (supported=false) the
    schema's `not.anyOf` forbids replay_ttl_seconds and in_flight_max_seconds —
    they "have no meaning without replay support"."""
    idempotency = wire_dict(ctx, "adcp.idempotency")
    supported = idempotency.get("supported")
    assert isinstance(supported, bool), f"idempotency.supported not a boolean: {supported!r}"
    if supported is False:
        for forbidden in ("replay_ttl_seconds", "in_flight_max_seconds"):
            assert forbidden not in idempotency, (
                f"IdempotencyUnsupported (supported=false) must omit {forbidden}: {idempotency!r}"
            )


@then("adcp.idempotency should be present in the response")
def then_idempotency_present(ctx: dict) -> None:
    """adcp.idempotency is REQUIRED (get-adcp-capabilities-response.json
    #/properties/adcp/required includes idempotency; "Clients MUST NOT assume a
    default"). wire_dict pins present AND non-null AND a JSON object."""
    wire_dict(ctx, "adcp.idempotency")


@then(parsers.parse("adcp.idempotency.supported should equal {supported}"))
def then_idempotency_supported_equals(ctx: dict, supported: str) -> None:
    """oneOf discriminator: supported is the const true/false branch selector
    (get-adcp-capabilities-response.json#/properties/adcp/properties/idempotency/oneOf)."""
    expected = {"true": True, "false": False}[supported.strip()]
    value = wire_field(ctx, "adcp.idempotency.supported")
    assert value is expected, f"idempotency.supported expected {expected!r}, got {value!r}"


def _parse_expected_fields(text: str) -> list[tuple[str, str, str | None]]:
    """Parse an 'expected_fields' column fragment into (field, verb, value) triples.

    Supports 'X equals N[, Y equals M, ...]' (comma-joined 'field equals value'
    clauses -- value may be an int or 'true'/'false'), and
    'X absent and Y absent' (space-'and'-joined 'field absent' clauses).
    """
    text = text.strip()
    if " absent" in text:
        return [(clause.replace(" absent", "").strip(), "absent", None) for clause in text.split(" and ")]
    triples = []
    for clause in text.split(","):
        clause = clause.strip()
        if " equals " in clause:
            field, _, value = clause.partition(" equals ")
        else:
            # Bare 'field value' form (e.g. 'account_id_is_opaque true').
            field, _, value = clause.rpartition(" ")
        triples.append((field.strip(), "equals", value.strip()))
    return triples


@then(parsers.parse("adcp.idempotency should satisfy {expected_fields}"))
def then_idempotency_satisfies(ctx: dict, expected_fields: str) -> None:
    """Grades the idempotency-supported outline's per-row field expectations --
    either declared fields echoed exactly (IdempotencySupported branch) or the
    schema's not.anyOf-forbidden fields genuinely absent (IdempotencyUnsupported
    branch)."""
    idempotency = wire_dict(ctx, "adcp.idempotency")
    for field, verb, raw_value in _parse_expected_fields(expected_fields):
        if verb == "absent":
            assert field not in idempotency, f"expected {field!r} absent, but present: {idempotency[field]!r}"
            continue
        actual = idempotency.get(field)
        if raw_value in ("true", "false"):
            expected: bool | int = raw_value == "true"
        else:
            expected = int(raw_value)
        assert actual == expected, f"idempotency.{field} expected {expected!r}, got {actual!r}"


def _wire_int(value: object, field: str) -> int:
    """Coerce a wire numeric value to int, tolerating A2A's protobuf Struct
    encoding (NumberValue is always double -- an integer round-trips as an
    integral float, e.g. 86400.0, on that transport only)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AssertionError(f"{field} not a number: {value!r}")
    if isinstance(value, float) and not value.is_integer():
        raise AssertionError(f"{field} not an integral value: {value!r}")
    return int(value)


@then("adcp.idempotency.in_flight_max_seconds should be less than or equal to adcp.idempotency.replay_ttl_seconds")
def then_idempotency_in_flight_bound(ctx: dict) -> None:
    """Cross-field rule the JSON Schema cannot express (test-layer-enforced):
    in_flight_max_seconds MUST be no greater than replay_ttl_seconds."""
    idempotency = wire_dict(ctx, "adcp.idempotency")
    in_flight = _wire_int(idempotency.get("in_flight_max_seconds"), "in_flight_max_seconds")
    ttl = _wire_int(idempotency.get("replay_ttl_seconds"), "replay_ttl_seconds")
    assert in_flight <= ttl, f"in_flight_max_seconds {in_flight!r} exceeds replay_ttl_seconds {ttl!r}"


@then("adcp.idempotency.replay_ttl_seconds should be an integer between 3600 and 604800")
def then_idempotency_ttl_range(ctx: dict) -> None:
    """IdempotencySupported requires replay_ttl_seconds, integer in [3600, 604800]."""
    ttl = wire_field(ctx, "adcp.idempotency.replay_ttl_seconds")
    assert isinstance(ttl, int) and not isinstance(ttl, bool), f"replay_ttl_seconds not an integer: {ttl!r}"
    assert 3600 <= ttl <= 604800, f"replay_ttl_seconds {ttl!r} outside [3600, 604800]"


@then("the response should include adcp.supported_versions as a non-empty array")
def then_supported_versions_nonempty(ctx: dict) -> None:
    versions = wire_field(ctx, "adcp.supported_versions")
    assert isinstance(versions, list) and versions, f"adcp.supported_versions not a non-empty array: {versions!r}"


@then("each value in adcp.supported_versions should be a release-precision version")
def then_supported_versions_pattern(ctx: dict) -> None:
    _assert_release_precision(
        wire_field(ctx, "adcp.supported_versions"),
        _CAPABILITIES_RESPONSE,
        "properties",
        "adcp",
        "properties",
        "supported_versions",
        "items",
    )


@then("the response envelope should echo the release the seller served")
def then_envelope_echoes_adcp_version(ctx: dict) -> None:
    """The ENVELOPE root, not the ``adcp`` body block — two different obligations.

    ``adcp.supported_versions`` above is what the seller SPEAKS; this is what it SERVED, and
    ``version-negotiation.yaml`` rides both on the one ``get_adcp_capabilities`` call.
    Read through ``wire_field`` off the real body, because no response model declares the
    field: it is stamped by the response seam, so reading a typed payload would grade nothing.

    DERIVED from the pin, not a literal in the scenario. The expected release was spelled
    ``"3.1"`` with the rationale that "a version bump SHOULD redden this scenario" -- and the
    bump did redden it, three times, as a capabilities-behaviour failure rather than as the
    pin move it was. That tripwire is redundant: ``tests/unit/test_adcp_spec_version.py``
    already fails on pin drift, specifically and by name, and additionally cross-checks the
    version sentence in CLAUDE.md. A second, vaguer alarm detects nothing the first does not.

    What keeps this an assertion rather than a tautology is that the two sides come from
    INDEPENDENT places. ``EXPECTED_SPEC_VERSION`` is hand-authored in
    ``tests/helpers/adcp_pin.py`` (which exists to be shared across suites without a
    cross-test-module import) and guarded against SDK drift by its own test; the actual value
    is whatever the boundary stamped, from ``SERVED_ADCP_VERSION`` off
    ``adcp.get_adcp_spec_version()`` at runtime. So this still fails if production stops
    truncating to MAJOR.MINOR, stamps the ADVERTISED version instead of the served one, or
    drops the stamp entirely -- the regressions the named-field assertion exists for. It is
    the version LITERAL that was carrying no information, not the check.

    The release-precision assertion beside this one is the other graded check
    (``envelope_field_pattern``), and it reads its pattern from the pin rather than a literal.
    """
    expected = ".".join(EXPECTED_SPEC_VERSION.split(".")[:2])
    echoed = wire_field(ctx, "adcp_version")
    assert echoed == expected, (
        f"envelope echoed adcp_version={echoed!r}, expected {expected!r} — the seller must echo "
        "the release it actually served, which is the MAJOR.MINOR of the pinned spec version "
        f"{EXPECTED_SPEC_VERSION!r} (version-negotiation.yaml, envelope_field_present)"
    )


@then("the response envelope adcp_version should be a release-precision version")
def then_envelope_adcp_version_pattern(ctx: dict) -> None:
    """Release precision, which is a separate graded check from presence.

    version-negotiation.yaml's ``envelope_field_pattern`` names the same pattern
    ``core/version-envelope.json`` declares for ``adcp_version``, which the response schema
    composes through its ``allOf``; the schema is the copy the installed SDK carries.
    """
    _assert_release_precision(
        [wire_field(ctx, "adcp_version")], "core/version-envelope.json", "properties", "adcp_version"
    )


@then(parsers.parse('the response should include supported_protocols containing "{protocol}"'))
def then_supported_protocols_contains(ctx: dict, protocol: str) -> None:
    assert protocol in wire_field(ctx, "supported_protocols")


@then(parsers.parse('supported_protocols should not contain "{protocol}"'))
def then_supported_protocols_lacks(ctx: dict, protocol: str) -> None:
    """The seller does not claim *protocol*. supported_protocols is schema-required, so
    ``wire_field`` refuses a response that omits it rather than reading absence as a
    negative claim."""
    protocols = wire_field(ctx, "supported_protocols")
    assert protocol not in protocols, f"supported_protocols claims {protocol!r}: {protocols!r}"


@then("each value in supported_protocols should be a member of the pinned supported_protocols enum")
def then_supported_protocols_in_enum(ctx: dict) -> None:
    allowed = _pinned_items_enum(_CAPABILITIES_RESPONSE, "properties", "supported_protocols")
    protocols = wire_field(ctx, "supported_protocols")
    invalid = set(protocols) - allowed
    assert not invalid, f"supported_protocols carries non-enum values {sorted(invalid)}; pinned enum {sorted(allowed)}"


@then("last_updated should be an RFC 3339 date-time string")
@then("last_updated should parse as an RFC 3339 date-time value")
def then_last_updated_valid(ctx: dict) -> None:
    """Format pinned to the schema keyword (last_updated: format date-time).
    The value must be a string that parses as an RFC 3339 / JSON-Schema
    date-time (e.g. "2025-10-14T14:25:30Z")."""
    from datetime import datetime

    raw = wire_field(ctx, "last_updated")
    assert isinstance(raw, str), f"last_updated not a string: {raw!r}"
    datetime.fromisoformat(raw.replace("Z", "+00:00"))  # raises on malformed


# ── Thens: account block ─────────────────────────────────────────────


def _assert_billing_party_array(value: Any) -> None:
    assert isinstance(value, list) and value, f"supported_billing not a non-empty array: {value!r}"
    assert set(value) <= BILLING_PARTY_ENUM, f"supported_billing carries non-enum values: {value!r}"


@then("account.supported_billing should be a non-empty array")
def then_supported_billing_nonempty(ctx: dict) -> None:
    value = wire_field(ctx, "account.supported_billing")
    assert isinstance(value, list) and value, f"supported_billing not a non-empty array: {value!r}"


@then(parsers.parse("account.supported_billing should equal {expected_set}"))
def then_supported_billing_equals(ctx: dict, expected_set: str) -> None:
    expected = bracket_list(expected_set)
    value = wire_field(ctx, "account.supported_billing")
    assert sorted(value) == sorted(expected), f"supported_billing {value!r} != {expected!r}"


@then('each supported_billing value should be one of "operator", "agent", "advertiser"')
def then_supported_billing_enum(ctx: dict) -> None:
    _assert_billing_party_array(wire_field(ctx, "account.supported_billing"))


@then(parsers.parse("account.sandbox should equal {expected}"))
def then_account_sandbox_equals(ctx: dict, expected: str) -> None:
    """account.sandbox is a boolean (default false). Pinned to the exact
    scenario value — no silent-skip on missing config."""
    value = wire_field(ctx, "account.sandbox")
    want = json.loads(expected)
    assert value is want, f"account.sandbox expected {want!r}, got {value!r}"


# boundary_point -> Tenant.account_sandbox value to configure, or None to
# deliberately leave the column at its DB default (True, models.py:82) --
# the "absent" row's premise. Shared by @T-UC-010-v31-account-sandbox and
# T-UC-010-main's explicit-production row (#1721 M4).
_SANDBOX_BOUNDARY_CONFIG: dict[str, bool | None] = {
    "sandbox: true in response (sandbox account)": True,
    "sandbox absent in response (production account)": None,
    "sandbox: false in response (explicit production)": False,
}


@given(parsers.parse("the tenant account is configured for {boundary_point}"))
def given_tenant_account_sandbox_boundary(ctx: dict, boundary_point: str) -> None:
    """Configure Tenant.account_sandbox per the account.sandbox boundary table."""
    if boundary_point not in _SANDBOX_BOUNDARY_CONFIG:
        raise ValueError(f"unknown account-sandbox boundary_point: {boundary_point!r}")
    value = _SANDBOX_BOUNDARY_CONFIG[boundary_point]
    if value is not None:
        ctx["env"].configure_tenant_field("account_sandbox", value)


@then(parsers.parse("the capabilities response should be schema-valid and account.sandbox should be {expected_value}"))
def then_account_sandbox_boundary(ctx: dict, expected_value: str) -> None:
    """Schema-valid is implicit in a successful dispatch (a schema violation
    would already have failed at construction/serialization); the boundary
    grades account.sandbox's exact value per the row."""
    _expect_flag(ctx, "account.sandbox", expected_value.removesuffix(" (buyer-default false)"))


def _expect_flag(ctx: dict, path: str, expected: str) -> None:
    """Grade an outline <expected> column: 'equal to true/false' | 'absent' |
    'absent or false' | 'equal to "..." as a URI'."""
    value = wire_lookup(ctx, path)
    if expected == "absent":
        wire_absent(ctx, path)
    elif expected == "absent or false":
        wire_absent_or_false(ctx, path)
    elif expected in ("equal to true", "equal to false"):
        assert value is (expected == "equal to true"), f"{path} expected {expected}, got {value!r}"
    else:
        match = re.match(r'equal to "([^"]+)"', expected)
        assert match, f"unrecognized expected column: {expected!r}"
        assert value == match.group(1), f"{path} expected {match.group(1)!r}, got {value!r}"


@then(parsers.parse("account.require_operator_auth should be {expected}"))
def then_require_operator_auth(ctx: dict, expected: str) -> None:
    _expect_flag(ctx, "account.require_operator_auth", expected)


@then(parsers.parse("account.authorization_endpoint should be {expected}"))
def then_authorization_endpoint(ctx: dict, expected: str) -> None:
    _expect_flag(ctx, "account.authorization_endpoint", expected.removesuffix(" as a URI"))


@then(parsers.parse("account.required_for_products should be {expected}"))
def then_required_for_products(ctx: dict, expected: str) -> None:
    _expect_flag(ctx, "account.required_for_products", expected)


@then("account.account_financials should be absent or false")
def then_account_financials(ctx: dict) -> None:
    _expect_flag(ctx, "account.account_financials", "absent or false")


@then("the account section should be present with a non-empty supported_billing")
def then_account_present_with_billing(ctx: dict) -> None:
    account = wire_field(ctx, "account")
    assert isinstance(account, dict), f"account not an object: {account!r}"
    _assert_billing_party_array(account.get("supported_billing"))


@then(
    parsers.re(
        r"the account section should be (?P<state>absent|present"
        r"|present with supported_billing only and no optional fields)$"
    )
)
def then_account_state(ctx: dict, state: str) -> None:
    if state == "absent":
        wire_absent(ctx, "account")
        return
    account = wire_field(ctx, "account")
    _assert_billing_party_array(account.get("supported_billing"))
    if state.startswith("present with supported_billing only"):
        extras = set(account) - {"supported_billing"}
        assert not extras, f"degraded account block carries optional fields: {sorted(extras)}"


@then("a present account section should include supported_billing as a non-empty array of billing-party enum values")
def then_present_account_billing(ctx: dict) -> None:
    account = wire_lookup(ctx, "account")
    if account is WIRE_MISSING:
        return  # conditional Then: only grades a present block
    _assert_billing_party_array(account.get("supported_billing"))


# ── Thens: media_buy block (batch-1 subset) ──────────────────────────

_FEATURE_FLAGS = (
    "inline_creative_management",
    "property_list_filtering",
    "catalog_management",
    "committed_metrics_supported",
)


@then(parsers.parse("media_buy.features should have boolean flags {flags}"))
def then_features_boolean_flags(ctx: dict, flags: str) -> None:
    """media-buy-features.json: 4 named flags, all boolean, additionalProperties
    boolean. The per-flag VALUE is a production choice (spec-silent), so the
    graded contract is the shape: every one of the 4 named flags this scenario
    names is ACTUALLY EMITTED as a boolean key on the wire (not merely typed
    correctly if present -- salesagent-y9ld R3: a presence-only check here
    would silently pass with committed_metrics_supported omitted from the
    response, the exact regression this Then exists to catch), and every
    other property on the object (named or additional) is also a boolean."""
    features = wire_field(ctx, "media_buy.features")
    assert isinstance(features, dict), f"media_buy.features not an object: {features!r}"
    named = [name.strip() for name in re.split(r",|\band\b", flags) if name.strip()]
    assert set(named) == set(_FEATURE_FLAGS), f"scenario names unexpected feature flags: {named!r}"
    missing = set(named) - set(features)
    assert not missing, f"media_buy.features missing named flags {sorted(missing)}: {features!r}"
    for key, value in features.items():
        assert isinstance(value, bool), f"features.{key} not a boolean: {value!r}"


@then(parsers.parse("media_buy.features.{flag} should equal {expected}"))
def then_feature_flag_equals(ctx: dict, flag: str, expected: str) -> None:
    """Exact value of one media-buy-features.json flag on the wire.

    The shape Then above deliberately leaves the value ungraded because the value is a
    production choice; a scenario that names a value does so because the flag is a
    commitment ("If a seller declares a feature as true, they MUST honor requests using
    that feature") and the scenario pairs it with the behaviour it promises."""
    _assert_wire_equals(ctx, f"media_buy.features.{flag}", expected)


@then("media_buy.supported_pricing_models should be a non-empty unique array of pricing-model enum values")
def then_pricing_models_shape(ctx: dict) -> None:
    """supported_pricing_models: minItems 1, uniqueItems, items ∈ pricing-model enum.
    The exact SET is config-derived (spec: "products may support a subset") — a
    production config surface (#1592), so only the spec-pinned shape is graded here."""
    models = wire_field(ctx, "media_buy.supported_pricing_models")
    assert isinstance(models, list) and models, f"supported_pricing_models not a non-empty array: {models!r}"
    assert len(models) == len(set(models)), f"supported_pricing_models has duplicates: {models!r}"
    allowed = _pinned_items_enum(
        _CAPABILITIES_RESPONSE, "properties", "media_buy", "properties", "supported_pricing_models"
    )
    invalid = set(models) - allowed
    assert not invalid, (
        f"supported_pricing_models carries non-enum values {sorted(invalid)}; pinned enum {sorted(allowed)}"
    )


@then("media_buy.supported_pricing_models should contain no duplicates")
def then_pricing_models_no_duplicates(ctx: dict) -> None:
    models = wire_field(ctx, "media_buy.supported_pricing_models")
    assert len(models) == len(set(models)), f"supported_pricing_models has duplicates: {models!r}"


@then(parsers.parse("media_buy.reporting_delivery_methods should be a non-empty unique subset of {allowed}"))
def then_reporting_methods_subset(ctx: dict, allowed: str) -> None:
    """reporting_delivery_methods: minItems 1, uniqueItems, items ∈ {webhook, offline}.
    The exact SET is a seller config choice (spec-silent on value) — only the
    spec-pinned shape/enum is graded (#1592 for the emission itself)."""
    allowed_set = set(_quoted_list(allowed))
    assert allowed_set <= REPORTING_DELIVERY_ENUM, f"scenario allows non-enum reporting methods: {allowed_set!r}"
    methods = wire_field(ctx, "media_buy.reporting_delivery_methods")
    assert isinstance(methods, list) and methods, f"reporting_delivery_methods not a non-empty array: {methods!r}"
    assert len(methods) == len(set(methods)), f"reporting_delivery_methods has duplicates: {methods!r}"
    invalid = set(methods) - allowed_set
    assert not invalid, f"reporting_delivery_methods carries values outside {sorted(allowed_set)}: {sorted(invalid)}"


# `media_buy.execution.targeting should include geo_countries and geo_regions as booleans`
# bound here and occurs in no feature. The targeting block is still graded, by the
# `media_buy.execution.targeting` reads in the outline Thens above.


def _assert_wire_equals(ctx: dict, path: str, expected: str) -> None:
    """Exact-equality oracle on a dotted success-path wire field.

    Shared by every "<block>.<field> should equal <json>" Then (targeting,
    audience_targeting, conversion_tracking, creative) — one loud-guarded
    dual-assert read (wire_field) plus a JSON-parsed exact compare, so the four
    step families do not each hand-roll the same three lines (DRY)."""
    actual = wire_field(ctx, path)
    want = json.loads(expected)
    assert actual == want, f"{path} expected {want!r}, got {actual!r}"


@then(parsers.parse("media_buy.execution.targeting.{field} should equal {expected}"))
def then_targeting_field_equals(ctx: dict, field: str, expected: str) -> None:
    """Exact value on a targeting sub-field (e.g. geo_countries should equal true).
    targeting.<field> types are booleans/objects per the response schema."""
    _assert_wire_equals(ctx, f"media_buy.execution.targeting.{field}", expected)


@then(
    parsers.re(
        r'media_buy\.execution\.targeting\.geo_postal_areas should be a country-keyed map where (?P<country>[A-Z]{2}) contains "(?P<token>[a-z_]+)"$'
    )
)
def then_geo_postal_native_map(ctx: dict, country: str, token: str) -> None:
    """geo_postal_areas is the NATIVE country-keyed map (postal-area-support.json:
    named country props US/GB/CA/... plus additionalProperties = array items enum
    [postal_code, custom]) — NOT the deprecated country-fused boolean aliases
    (us_zip/de_plz, marked deprecated: true). Grades the native shape: the given
    country key maps to an array containing the given item."""
    postal = wire_field(ctx, "media_buy.execution.targeting.geo_postal_areas")
    assert isinstance(postal, dict), f"geo_postal_areas not an object: {postal!r}"
    assert country in postal, f"geo_postal_areas has no native country key {country!r}: {sorted(postal)}"
    assert token in postal[country], f"geo_postal_areas.{country} does not contain {token!r}: {postal[country]!r}"


@then(parsers.parse("media_buy.execution.targeting should not contain {names}"))
def then_targeting_absent_keys(ctx: dict, names: str) -> None:
    """Removed-in-3.1 dimensions: device_platform / device_type ("implied by
    media_buy support") and audience_include / audience_exclude (moved to the
    presence of media_buy.audience_targeting) MUST NOT appear on targeting."""
    targeting = wire_field(ctx, "media_buy.execution.targeting")
    forbidden = [name.strip() for name in re.split(r",|\bor\b|\band\b", names) if name.strip()]
    present = [name for name in forbidden if name in targeting]
    assert not present, f"targeting carries removed dimensions {present}: {sorted(targeting)}"


@then(parsers.parse("media_buy.audience_targeting.{field} should equal {expected}"))
def then_audience_field_equals(ctx: dict, field: str, expected: str) -> None:
    """Exact value on an audience_targeting sub-field. Required members
    (supported_identifier_types, minimum_audience_size) plus the optional
    members are each pinned to the scenario fixture value."""
    _assert_wire_equals(ctx, f"media_buy.audience_targeting.{field}", expected)


@then(parsers.parse("media_buy.{section} should be present"))
def then_media_buy_section_present(ctx: dict, section: str) -> None:
    """3.1.1 presence-indicates-support model: content_standards /
    conversion_tracking / audience_targeting are objects whose PRESENCE is the
    support signal (the equivalent features.* flags were removed in 3.0). wire_dict
    pins the dual assert — present AND non-null AND a JSON object. Covers each
    presence-object under media_buy with one grounded helper (DRY)."""
    wire_dict(ctx, f"media_buy.{section}")


@then(
    parsers.re(
        r"the media_buy\.(?P<section>audience_targeting|conversion_tracking) "
        r"section should be (?P<state>absent|present)$"
    )
)
def then_media_buy_section_state(ctx: dict, section: str, state: str) -> None:
    """Adapter-dependence of the audience_targeting / conversion_tracking blocks
    (production choice; the spec is silent on WHY a section is present). 'present'
    pins the dual assert (non-null JSON object); 'absent' pins wire-key absence —
    a JSON null would be schema-invalid for these optional-object fields, so it is
    NOT treated as absent.

    Every row of @T-UC-010-degradation-sections REQUIRES a completed dispatch — the
    adapter/capability state under test changes which SECTIONS are emitted, never
    whether a response is emitted — so require_payload takes the verdict on the
    errored path up front, naming the recorded error, instead of leaving the branch
    below to decide nothing."""
    require_payload(ctx)
    path = f"media_buy.{section}"
    if state == "absent":
        wire_absent(ctx, path)
    else:
        wire_dict(ctx, path)


@then("a present audience_targeting section should include supported_identifier_types and minimum_audience_size")
def then_present_audience_required_members(ctx: dict) -> None:
    """Conditional required-member grade: audience_targeting.required =
    [supported_identifier_types, minimum_audience_size]
    (get-adcp-capabilities-response.json#/properties/media_buy/properties/audience_targeting/required).
    Only grades a present block (mirrors then_present_account_billing)."""
    section = wire_lookup(ctx, "media_buy.audience_targeting")
    if section is WIRE_MISSING:
        return  # conditional Then: only grades a present block
    assert isinstance(section, dict), f"audience_targeting not an object: {section!r}"
    for member in ("supported_identifier_types", "minimum_audience_size"):
        assert member in section, f"present audience_targeting missing required member {member!r}: {section}"


@then(parsers.parse("media_buy.conversion_tracking.{field} should equal {expected}"))
def then_conversion_field_equals(ctx: dict, field: str, expected: str) -> None:
    """Exact value on a conversion_tracking sub-field. The block has no required
    members; each declared sub-field is pinned to its scenario fixture value —
    items drawn from the pinned event-type / uid-type / action-source enums,
    attribution_windows items are window objects with a required post_click array."""
    _assert_wire_equals(ctx, f"media_buy.conversion_tracking.{field}", expected)


@then(parsers.parse("the response should include media_buy.portfolio with publisher_domains {domains}"))
def then_portfolio_domains(ctx: dict, domains: str) -> None:
    actual = wire_field(ctx, "media_buy.portfolio.publisher_domains")
    assert sorted(actual) == sorted(_quoted_list(domains)), f"publisher_domains {actual!r} != {domains}"


@then(parsers.parse("the response should include media_buy.portfolio with primary_channels {channels}"))
def then_portfolio_channels(ctx: dict, channels: str) -> None:
    actual = wire_field(ctx, "media_buy.portfolio.primary_channels")
    assert sorted(actual) == sorted(_quoted_list(channels)), f"primary_channels {actual!r} != {channels}"


@then("the response should include media_buy.supported_pricing_models")
def then_supported_pricing_models_present(ctx: dict) -> None:
    """supported_pricing_models survived, i.e. the degradation did NOT cascade.

    Presence, not values, is the claim here on purpose: the point is that this
    section is EMITTED AT ALL when a sibling adapter-derived section failed. Its
    values are graded by T-UC-010-pricing.
    """
    models = wire_field(ctx, "media_buy.supported_pricing_models")
    assert isinstance(models, list) and models, (
        "media_buy.supported_pricing_models is absent or empty after an unrelated "
        f"adapter-derived section degraded — the failure cascaded: {models!r}"
    )


@then("primary_channels should equal the channels enum's 20 canonical values")
def then_primary_channels_all_canonical(ctx: dict) -> None:
    """Every 3.1.1 channels enum value round-trips onto primary_channels.
    primary_channels items $ref channels.json#/enum (20 values, no minItems/
    uniqueItems) — so the graded contract is set-equality against all 20.

    What is graded is CHANNEL_MAPPING's completeness, not a claim that a seller
    must offer all 20 channels: the Given fixes the adapter's reported set to
    every enum value, and each one must survive the mapping. A seller declaring a
    subset is conformant, and other scenarios grade those subsets."""
    actual = wire_field(ctx, "media_buy.portfolio.primary_channels")
    assert sorted(actual) == sorted(CHANNELS_ENUM), (
        f"primary_channels is not the full 20-value channels enum: "
        f"missing {sorted(set(CHANNELS_ENUM) - set(actual))}, extra {sorted(set(actual) - set(CHANNELS_ENUM))}"
    )


@then("the wire response should not contain a media_buy key")
def then_no_media_buy(ctx: dict) -> None:
    """Absence asserted as wire-key absence — top-level required is
    [adcp, supported_protocols], so media_buy is optional and a minimal response
    omits the key entirely (there is no `media_buy.details` wire key)."""
    wire_absent(ctx, "media_buy")


@then(parsers.parse("media_buy.creative_approval_mode should be {expected}"))
def then_creative_approval_mode(ctx: dict, expected: str) -> None:
    """NEW at 3.1.1: closed enum [auto_approve, require_human], absence =
    legacy-unspecified (not an auto-approve claim) — salesagent-y9ld R7.
    "absent" grades the omission itself; "equal to \"<value>\"" grades an
    exact enum match."""
    expected = expected.strip()
    if expected == "absent":
        wire_absent(ctx, "media_buy.creative_approval_mode")
        return
    match = re.fullmatch(r'equal to "([^"]+)"', expected)
    assert match, f"unrecognized expected clause for creative_approval_mode: {expected!r}"
    actual = wire_field(ctx, "media_buy.creative_approval_mode")
    assert actual == match.group(1), f"media_buy.creative_approval_mode expected {match.group(1)!r}, got {actual!r}"


@then("the wire response should not contain an adcp_error field")
def then_no_adcp_error(ctx: dict) -> None:
    """A successful (degraded-but-valid) response carries no envelope error signal:
    protocol-envelope adcp_error is the transport-level error field for FATAL task
    failures only, so it is absent on a non-failure."""
    wire_absent(ctx, "adcp_error")


@then("the response should pass schema validation for get-adcp-capabilities-response")
def then_schema_valid(ctx: dict) -> None:
    """Storyboard response_schema check: the serialized wire MUST conform to
    get-adcp-capabilities-response.json. Re-validate the actual wire body through
    the pinned GetAdcpCapabilitiesResponse model (generated from that schema) — a
    degraded response that dropped a required field or emitted an out-of-constraint
    value raises ValidationError here, so the assertion is non-vacuous."""
    _assert_schema_valid(ctx)


@then(parsers.re(r"the response should NOT include the (?P<section>account|creative) section$"))
def then_section_absent(ctx: dict, section: str) -> None:
    """The top-level block is absent from the wire body. ``wire_absent`` refuses a
    present key, a JSON null included, and an errored dispatch, so the assert cannot
    pass on a response that never arrived."""
    wire_absent(ctx, section)


# ── Thens: read-only invariant ───────────────────────────────────────


@then("the row counts of tenants, principals, publisher_partners and media_buys should equal their pre-request values")
def then_state_unchanged(ctx: dict) -> None:
    """Read-only invariant with a concrete observable set: the four mutable
    tables a capabilities call could touch (tenants, principals,
    publisher_partners, media_buys) — snapshotted by _db_state_snapshot."""
    before = ctx["state_snapshot"]
    after = _db_state_snapshot(ctx["env"])
    assert after == before, f"state changed by a read-only call: before={before} after={after}"


# ── Thens: auth outline ──────────────────────────────────────────────


@then(parsers.re(r"the response should be (?P<outcome>success|AUTH_INVALID)$"))
def then_auth_outcome(ctx: dict, outcome: str) -> None:
    if outcome == "success":
        # A success outcome is a non-error completed discovery envelope: no wire
        # error envelope was produced (credential accepted, or none presented) and the
        # spec-required top-level blocks are on the wire (top-level required is
        # [adcp, supported_protocols]). The fuller section shape is graded by the
        # companion "a success outcome should carry ..." Then.
        # wire_field's loud guard reports the error itself (see _assert_capabilities_success).
        _assert_capabilities_success(ctx)
        return
    ctx["result"].assert_wire_error("AUTH_INVALID", recovery="terminal")


@then(
    "a success outcome should carry adcp.major_versions, adcp.idempotency, supported_protocols and the media_buy section"
)
def then_success_carries_sections(ctx: dict) -> None:
    """Both branches of the @T-UC-010-auth outline get a verdict.

    The step's claim is conditional on a success outcome, but the outline it is
    bound to also carries ONE error row — invalid token over A2A — and this step
    runs on it too. That row is graded as the auth rejection the outline pins
    (AUTH_INVALID / recovery terminal, enums/error-code.json), not skipped: a
    silent return here would have reported "verified" for a dispatch that never
    produced a response at all.
    """
    if payload_or_none(ctx) is None:
        ctx["result"].assert_wire_error("AUTH_INVALID", recovery="terminal")
    else:
        _assert_wire_paths_present(ctx, "adcp.major_versions", "adcp.idempotency", "supported_protocols", "media_buy")


@then("both responses should contain identical capabilities data ignoring last_updated and context")
def then_dual_call_identity(ctx: dict) -> None:
    history = ctx.get("response_history", [])
    assert len(history) == 2, f"expected exactly 2 dispatches, saw {len(history)}"
    dumps = []
    for response, error in history:
        assert response is not None, f"one of the dual calls errored: {error!r}"
        data = response.model_dump(mode="json")
        for volatile in ("last_updated", "context", "context_id", "timestamp"):
            data.pop(volatile, None)
        dumps.append(data)
    assert dumps[0] == dumps[1], f"auth state changed response data: {dumps[0]} != {dumps[1]}"


@then(
    parsers.re(
        r"the response should include the (?P<section>media_buy|signals|governance|sponsored_intelligence|creative) section$"
    )
)
def then_section_present(ctx: dict, section: str) -> None:
    wire_field(ctx, section)


@then("the response should include adcp, supported_protocols and account as protocol-invariant blocks")
def then_protocol_invariant_blocks(ctx: dict) -> None:
    for path in ("adcp", "supported_protocols", "account"):
        wire_field(ctx, path)


@then("the response should NOT include the signals, governance, sponsored_intelligence or creative sections")
def then_unrequested_sections_absent(ctx: dict) -> None:
    for section in ("signals", "governance", "sponsored_intelligence", "creative"):
        wire_absent(ctx, section)


# ── Thens: context echo (ext-e) ──────────────────────────────────────


@then(parsers.parse("the response context should equal {expected}"))
def then_context_equals(ctx: dict, expected: str) -> None:
    actual = wire_field(ctx, "context")
    assert actual == json.loads(expected), f"context echo mismatch: {actual!r} != {expected}"


@then("the wire response should not contain a context field")
def then_wire_no_context(ctx: dict) -> None:
    wire_absent(ctx, "context")


@then("the wire response context should equal {}")
def then_wire_context_empty(ctx: dict) -> None:
    actual = wire_field(ctx, "context")
    assert actual == {}, f"wire context expected {{}}, got {actual!r}"


# ── Thens: version negotiation error details ─────────────────────────


@then("the error details should carry supported_versions as a non-empty array")
def then_details_supported_versions(ctx: dict) -> None:
    """Sole owner of this sentence: details.supported_versions is a REQUIRED, minItems-1 array.

    Graded off the WIRE error envelope, never a reconstructed exception (Error
    Verification Policy, tests/CLAUDE.md). The code is asserted before the block is read
    — ``wire_error_details`` TAKES the expected code — otherwise this grades the details
    of whatever envelope happened to be captured.

    ``isinstance(list) and versions`` is the whole obligation and both halves are
    load-bearing: an OMITTED key yields ``None`` (fails the isinstance half) and an
    EMPTY array fails the truthiness half.

    "carry", not "include": the generic ``the error details should include {key} {value}``
    parser used to match this sentence too (key=supported_versions, value="as a non-empty
    array"), and pytest-bdd would then hand the scenario one of the two bodies with the
    other dead. It is now typed ``{key:w} {value:S}`` so this exact-text step is the
    sentence's single meaning
    (``tests/unit/test_architecture_bdd_no_shadowed_steps.py``, GH #1941).

    @source repo=adcp ref=v3.2.7 path=static/schemas/source/error-details/version-unsupported.json
        pointer=/required  (supported_versions REQUIRED, minItems 1)
    """
    versions = ctx["result"].wire_error_details("VERSION_UNSUPPORTED").get("supported_versions")
    assert isinstance(versions, list) and versions, f"details.supported_versions not a non-empty array: {versions!r}"


@then("each error details supported_versions entry should be a release-precision version")
def then_details_versions_pattern(ctx: dict) -> None:
    _assert_release_precision(
        ctx["result"].wire_error_details("VERSION_UNSUPPORTED")["supported_versions"],
        "error-details/version-unsupported.json",
        "properties",
        "supported_versions",
        "items",
    )


@then(parsers.parse('the error details should include supported_versions containing "{v1}" and "{v2}"'))
def then_details_versions_containing(ctx: dict, v1: str, v2: str) -> None:
    versions = ctx["result"].wire_error_details("VERSION_UNSUPPORTED").get("supported_versions", [])
    assert v1 in versions and v2 in versions, f"details.supported_versions {versions!r} missing {v1!r}/{v2!r}"


@then(parsers.parse('the error details should include build_version equal to "{build_version}"'))
def then_details_build_version(ctx: dict, build_version: str) -> None:
    ctx["result"].assert_wire_error("VERSION_UNSUPPORTED", details={"build_version": build_version})


# ── Thens: targeting outline row→assertion dispatch (targeting-partitions) ──

#: The 9 canonical targeting property names
#: (get-adcp-capabilities-response.json#/.../targeting/properties).
_NINE_TARGETING_KEYS = {
    "geo_countries",
    "geo_regions",
    "geo_metros",
    "geo_postal_areas",
    "age_restriction",
    "language",
    "keyword_targets",
    "negative_keywords",
    "geo_proximity",
}

_TARGETING_PREFIX = "media_buy.execution.targeting"


def _tp_full_adapter(ctx: dict) -> None:
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    assert set(targeting) == _NINE_TARGETING_KEYS, f"targeting keys != 9 canonical: {sorted(targeting)}"
    assert targeting["geo_countries"] is True and targeting["geo_regions"] is True, (
        f"geo flags not both true: {targeting!r}"
    )


def _tp_defaults(ctx: dict) -> None:
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    assert targeting == {"geo_countries": True, "geo_regions": True}, f"targeting != production default: {targeting!r}"


def _tp_partial(ctx: dict) -> None:
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    assert targeting.get("geo_countries") is True, f"geo_countries not true: {targeting!r}"
    assert targeting.get("geo_regions") is False, f"geo_regions not false: {targeting!r}"
    assert targeting.get("age_restriction", {}).get("supported") is True, (
        f"age_restriction.supported not true: {targeting!r}"
    )
    stray = {"geo_metros", "geo_postal_areas"} & set(targeting)
    assert not stray, f"partial config leaked geo keys {sorted(stray)}: {sorted(targeting)}"


def _tp_nested_populated(ctx: dict) -> None:
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    assert targeting.get("geo_metros") == {"nielsen_dma": True}, (
        f"geo_metros != {{nielsen_dma: true}}: {targeting.get('geo_metros')!r}"
    )
    postal = targeting.get("geo_postal_areas") or {}
    assert "US" in postal and "zip" in postal["US"], f"geo_postal_areas US containing zip not present: {postal!r}"


def _tp_nested_absent(ctx: dict) -> None:
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    stray = {"geo_metros", "geo_postal_areas"} & set(targeting)
    assert not stray, f"geo_metros/geo_postal_areas should be absent: {sorted(targeting)}"


def _tp_keyword(ctx: dict) -> None:
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    assert targeting.get("keyword_targets", {}).get("supported_match_types") == ["broad", "phrase", "exact"], (
        f"keyword_targets match types wrong: {targeting.get('keyword_targets')!r}"
    )
    assert targeting.get("negative_keywords", {}).get("supported_match_types") == ["exact"], (
        f"negative_keywords match types wrong: {targeting.get('negative_keywords')!r}"
    )


def _tp_postal_legacy(ctx: dict) -> None:
    postal = wire_field(ctx, f"{_TARGETING_PREFIX}.geo_postal_areas")
    assert isinstance(postal, dict) and "DE" in postal and "plz" in postal["DE"], (
        f"native DE containing plz not present: {postal!r}"
    )


#: Targeting outline expected-column → assertion. Rows production satisfies
#: (adapter_unavailable_defaults, nested_absent) pass; the rest execute the real
#: assertion and fail on dimensions the builder never emits (#1592 gaps, marked
#: strict via conftest _SELECTIVE_XFAIL).
_TARGETING_SATISFY: dict[str, Any] = {
    "targeting has exactly the keys geo_countries, geo_regions, geo_metros, geo_postal_areas, "
    "age_restriction, language, keyword_targets, negative_keywords and geo_proximity with "
    "geo_countries true and geo_regions true": _tp_full_adapter,
    "targeting equals exactly {geo_countries: true, geo_regions: true}": _tp_defaults,
    "geo_countries true, geo_regions false, age_restriction.supported true, no other geo keys": _tp_partial,
    'geo_metros equals {nielsen_dma: true} and geo_postal_areas has US containing "zip"': _tp_nested_populated,
    "geo_metros and geo_postal_areas absent from targeting": _tp_nested_absent,
    "age_restriction equals {supported: true, verification_methods: [id_document]}": lambda ctx: _assert_wire_equals(
        ctx, f"{_TARGETING_PREFIX}.age_restriction", '{"supported": true, "verification_methods": ["id_document"]}'
    ),
    "keyword_targets match types equal [broad, phrase, exact] and negative_keywords match types equal [exact]": _tp_keyword,
    "geo_proximity equals {radius: true, travel_time: true, geometry: false, transport_modes: [driving, walking]}": lambda ctx: (
        _assert_wire_equals(
            ctx,
            f"{_TARGETING_PREFIX}.geo_proximity",
            '{"radius": true, "travel_time": true, "geometry": false, "transport_modes": ["driving", "walking"]}',
        )
    ),
    "geo_postal_areas equals {DE: [plz], CH: [plz], AT: [plz]}": lambda ctx: _assert_wire_equals(
        ctx, f"{_TARGETING_PREFIX}.geo_postal_areas", '{"DE": ["plz"], "CH": ["plz"], "AT": ["plz"]}'
    ),
    'geo_postal_areas has native DE containing "plz" and MAY carry the deprecated de_plz alias': _tp_postal_legacy,
}


@then(parsers.parse("media_buy.execution.targeting should satisfy {expected_targeting}"))
def then_targeting_satisfies(ctx: dict, expected_targeting: str) -> None:
    """Dispatch one targeting Examples row to its wired assertion (see _assert_satisfy_row)."""
    _assert_satisfy_row(ctx, _TARGETING_SATISFY, expected_targeting, kind="targeting assertion")


# ── Thens: degradation + features-partitions outline dispatch ────────


def _deg_full_response(ctx: dict) -> None:
    wire = wire_dict(ctx)
    for key in ("adcp", "supported_protocols", "account", "media_buy", "last_updated"):
        assert key in wire, f"full_response missing top-level {key!r}: {sorted(wire)}"
    billing = wire["account"].get("supported_billing")
    assert isinstance(billing, list) and billing, f"account.supported_billing not non-empty: {billing!r}"
    assert isinstance(wire["adcp"].get("idempotency"), dict), f"adcp.idempotency absent: {wire['adcp']!r}"


def _deg_no_tenant(ctx: dict) -> None:
    wire = wire_dict(ctx)
    assert set(wire) <= {"adcp", "supported_protocols"}, f"no_tenant top-level not minimal: {sorted(wire)}"
    adcp = wire["adcp"]
    for key in ("major_versions", "supported_versions", "idempotency"):
        assert key in adcp, f"no_tenant adcp missing {key!r}: {sorted(adcp)}"


def _deg_adapter_unavailable(ctx: dict) -> None:
    # No adapter means no evidence of any channel, so the scope is unknown and the array
    # is omitted -- never a guessed [display], which buyers would read as an exhaustive
    # display-only allowlist (portfolio.primary_channels: "Omission means channel scope is
    # unknown"). The portfolio itself stays: its publisher partnership is real.
    _grade_array_or_absent(ctx, "media_buy.portfolio.primary_channels", "absent")
    targeting = wire_field(ctx, _TARGETING_PREFIX)
    assert targeting == {"geo_countries": True, "geo_regions": True}, (
        f"targeting not the degraded default: {targeting!r}"
    )
    for path in (
        "media_buy.reporting_delivery_methods",
        "media_buy.audience_targeting",
        "media_buy.conversion_tracking",
    ):
        wire_absent(ctx, path)


def _deg_adapter_and_db_fail(ctx: dict) -> None:
    for path in ("media_buy.portfolio", "media_buy.audience_targeting", "media_buy.conversion_tracking"):
        wire_absent(ctx, path)


def _deg_account_degraded(ctx: dict) -> None:
    account = wire_field(ctx, "account")
    billing = account.get("supported_billing")
    assert isinstance(billing, list) and billing, f"degraded account.supported_billing not non-empty: {billing!r}"
    extras = set(account) - {"supported_billing"}
    assert not extras, f"degraded account carries optional fields: {sorted(extras)}"


# Row-text → assertion closure (features-partitions account.sandbox + degradation rows).
# Rows production satisfies pass; production-gap rows execute the real assertion and
# fail (strict per-row xfail in conftest _SELECTIVE_XFAIL).
_SATISFY_TABLE: dict[str, Any] = {
    "account.sandbox is true": lambda ctx: _expect_flag(ctx, "account.sandbox", "equal to true"),
    "account.sandbox is false": lambda ctx: _expect_flag(ctx, "account.sandbox", "equal to false"),
    "top-level keys include adcp, supported_protocols, account, media_buy and last_updated "
    "with account.supported_billing non-empty and adcp.idempotency present": _deg_full_response,
    "only adcp and supported_protocols at top level, with adcp carrying major_versions, "
    "supported_versions and idempotency": _deg_no_tenant,
    "primary_channels absent and targeting equals exactly {geo_countries: true, "
    "geo_regions: true} with no reporting_delivery_methods, audience_targeting or conversion_tracking": _deg_adapter_unavailable,
    "media_buy.portfolio is omitted (no real publisher domain, never fabricated)": lambda ctx: wire_absent(
        ctx, "media_buy.portfolio"
    ),
    "media_buy.portfolio is omitted (no real publisher domain, never fabricated), "
    "adapter-dependent sections absent": _deg_adapter_and_db_fail,
    "account present with non-empty supported_billing and no optional account fields": _deg_account_degraded,
    "media_buy.audience_targeting absent": lambda ctx: wire_absent(ctx, "media_buy.audience_targeting"),
    "media_buy.conversion_tracking absent": lambda ctx: wire_absent(ctx, "media_buy.conversion_tracking"),
    "creative section absent": lambda ctx: wire_absent(ctx, "creative"),
}


@then(parsers.parse("the response should satisfy {expected_assertion}"))
def then_response_satisfies(ctx: dict, expected_assertion: str) -> None:
    """Dispatch one degradation/features Examples row to its wired assertion (see _assert_satisfy_row)."""
    _assert_satisfy_row(ctx, _SATISFY_TABLE, expected_assertion, kind="assertion")


# ══════════════════════════════════════════════════════════════════════════
# Batch 5 (salesagent-scgh): v3.1.1 signing / brand / reporting / measurement
#
# reporting_delivery_methods, offline_delivery_protocols, webhook_signing, the
# brand block, the identity signing posture and the measurement block are NOT
# built by the capabilities builder (src/core/tools/capabilities.py emits only
# adcp / supported_protocols / specialisms / media_buy{features,execution}).
# The Givens record declared intent; the Thens grade the exact v3.1.1-pinned
# shape on the wire. Rows production already satisfies (polling-only absence,
# the no-emission webhook row, the valid identity row) PASS; the rest execute
# the real assertion and fail on the unemitted block — strict per-row/per-tag
# xfail in conftest (_SELECTIVE_XFAIL / _XFAIL_TAGS), never a dormant skip.
# ══════════════════════════════════════════════════════════════════════════


#: 3.1.1 cloud-storage-protocol enum (enums/cloud-storage-protocol.json).
CLOUD_STORAGE_PROTOCOL_ENUM = {"s3", "gcs", "azure_blob"}

#: 3.1.1 vendor-metric-id constraints (core/vendor-metric-id.json).
_VENDOR_METRIC_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _grade_array_or_absent(ctx: dict, path: str, expected: str) -> None:
    """Grade an outline <expected> column of the form 'absent' | 'equal to [a, b]'
    against a success-path array field on the wire."""
    expected = expected.strip()
    if expected == "absent":
        # The parent object must be ON the wire: a field is trivially absent from a
        # section that was never emitted, and that pass would grade nothing.
        wire_dict(ctx, path.rpartition(".")[0])
        wire_absent(ctx, path)
        return
    match = re.fullmatch(r"equal to (\[[^\]]*\])", expected)
    assert match, f"unrecognized array expected column: {expected!r}"
    want = bracket_list(match.group(1))
    actual = wire_field(ctx, path)
    assert actual == want, f"{path} expected {want!r}, got {actual!r}"


# ── Givens: declared-intent recorders (production has no config surface) ──


@given('"brand" is in supported_protocols')
def given_brand_in_supported_protocols(ctx: dict) -> None:
    """Declare the brand protocol. Production advertises only media_buy, so the
    brand top-level block is never emitted (#1724 — the brand family is re-homed
    entirely, not partially delivered) — records intent."""
    _config(ctx).setdefault("supported_protocols", []).append("brand")


@given('"measurement" is in supported_protocols')
def given_measurement_in_supported_protocols(ctx: dict) -> None:
    """Declare the measurement protocol on the tenant's capability declaration
    store (batch B1, salesagent-3xmz — a REAL tenant-config write, not a ctx
    record-intent dict, so the Given runs identically on a2a/mcp/rest/e2e_rest).

    ``measurement`` is a protocol CLAIM, not a replacement: the seller keeps
    everything it already advertises and adds this one, so the emitted list is
    the union of the defaults and the declaration.
    """
    env = ctx["env"]
    env.declare_capabilities(supported_protocols=["measurement"])


@given(
    "the tenant declares brand.rights=true right_types=[talent, music] "
    'available_uses=[likeness, sync] generation_providers=["openai"]'
)
def given_brand_posture(ctx: dict) -> None:
    """Declare a concrete brand posture (rights/right_types/available_uses/
    generation_providers). Records intent; the capabilities builder does not emit
    the brand block (#1724) so the value Thens xfail."""
    _config(ctx)["brand"] = {
        "rights": True,
        "right_types": ["talent", "music"],
        "available_uses": ["likeness", "sync"],
        "generation_providers": ["openai"],
    }


#: The algorithm minted wherever a row needs webhook_signing.supported to DERIVE true.
#: webhook_signing is derived platform state, so "the seller emits signed webhooks" is
#: realized by holding a key this deployment can open on a trust root it can publish —
#: never by declaring the block, which production refuses outright.
_WEBHOOK_SIGNING_ALG = "ed25519"


def _realize_webhook_signing(
    ctx: dict,
    *,
    keyed_alg: str | None = _WEBHOOK_SIGNING_ALG,
    reporting_methods: list[str] | None = None,
) -> None:
    """Realize a webhook-signing state: the key it derives from, and any trigger declared.

    One helper for all three outlines that need it, because the two halves are not
    separable — ``must_equal_when`` grades the declared trigger against the DERIVED
    webhook_signing value. Keyed is the default because that is what an honest webhook
    emitter looks like; ``keyed_alg=None`` alongside a trigger is the deliberate violation
    rule (d) exists to reject, and is the only way to reach that rejection.
    """
    ctx["env"].declare_signing(keyed_alg=keyed_alg)
    if reporting_methods:
        ctx["env"].declare_capabilities(reporting_delivery_methods=reporting_methods)


@given(parsers.parse("the tenant declares reporting delivery methods {methods} with offline protocols {protocols}"))
def given_reporting_delivery_methods(ctx: dict, methods: str, protocols: str) -> None:
    """Declare push-based reporting delivery, where this deployment backs it.

    ``[webhook]`` is real and is declared as real state. ``offline`` is not: production
    refuses a method list containing it and carries no ``offline_delivery_protocols`` field
    at all, because no bucket report delivery exists (#1729). Those rows therefore declare
    NOTHING — realizing them would mean grading the unbacked-block refusal, which is a
    different rule from the one this outline is about.
    """
    declared_methods = None if methods.strip() == "omitted" else bracket_list(methods)
    declared_protocols = None if protocols.strip() == "omitted" else bracket_list(protocols)
    if not declared_methods:
        return  # baseline polling: declaring nothing IS the state under test
    if declared_protocols or "offline" in declared_methods:
        return  # unbacked offline delivery — see the tag's entry in _SELECTIVE_XFAIL
    _realize_webhook_signing(ctx, reporting_methods=declared_methods)


#: mutating-webhook emission labels -> the declaration blocks that make the trigger real.
#: All four labels are listed so a label that drifts from the feature fails loudly here
#: instead of silently realizing nothing and grading a tenant that declared nothing.
#:
#: ``None`` marks a trigger this deployment cannot declare at all: content_standards and
#: wholesale_feed_webhooks are in production's ``_UNBACKED_BLOCKS`` (#1855 / #1867), and
#: declaring either is refused NAMING THAT BLOCK — so realizing them would grade the row by
#: the wrong refusal. With no trigger and no key, webhook_signing.supported is false and the
#: row fails on the honest reading its selective-xfail entry records.
_WEBHOOK_EMISSION_STATES: dict[str, dict[str, Any] | None] = {
    "media_buy.reporting_delivery_methods=[webhook]": {"reporting_delivery_methods": ["webhook"]},
    "media_buy.content_standards.supports_webhook_delivery=true": None,
    "wholesale_feed_webhooks.supported=true": None,
    "no mutating-webhook emission": {},
}


@given(
    parsers.re(
        r"the tenant declares (?P<emission_state>(?:media_buy\.|wholesale_feed_webhooks\.).+|no mutating-webhook emission)$"
    )
)
def given_webhook_emission_state(ctx: dict, emission_state: str) -> None:
    """Realize a mutating-webhook emission posture (or its absence) as real tenant state.

    The declared trigger and the key are one act: rule (d) checks the declaration against
    the DERIVED webhook_signing value, so declaring webhook report delivery on a keyless
    tenant is REJECTED rather than resolved — the scenario would grade a refusal instead of
    the invariant it names.
    """
    emission_state = emission_state.strip()
    assert emission_state in _WEBHOOK_EMISSION_STATES, f"unmapped webhook emission state: {emission_state!r}"
    blocks = _WEBHOOK_EMISSION_STATES[emission_state]
    if blocks is None:
        return  # undeclarable trigger — see the tag's entry in _SELECTIVE_XFAIL
    if not blocks:
        return  # the no-emission row: declaring nothing IS the state under test
    _realize_webhook_signing(ctx, reporting_methods=blocks["reporting_delivery_methods"])


#: The identity-block states the two identity outlines grade, in each outline's own
#: vocabulary — the ONE axis they vary. ``identity-required-when-signing`` names the state
#: in its ``<identity_state>`` column, ``identity.brand_json_url boundary`` inside its
#: ``<boundary_point>`` label; they are the same three states, so they share one table
#: rather than two step bodies that drift apart.
#:
#: OMIT vs ``{}`` is not a distinction without a difference: the pinned identity block's
#: own description says an agent declaring a signing posture with an EMPTY identity must
#: be rejected as missing ``brand_json_url``, so ``{}`` has to be declarable to be graded.
_IDENTITY_STATES: dict[str, dict[str, Any] | IdentityMode] = {
    "absent": OMIT_IDENTITY,
    "url absent": OMIT_IDENTITY,
    "empty object": {},
    "identity: {}": {},
    "url present": DERIVE_IDENTITY,
}

#: The posture the boundary outline describes only as "request_signing.supported_for
#: non-empty". ONE operation, and deliberately NOT ``get_adcp_capabilities``: a bucket
#: covering the operation under test would have the verifier reject the very request the
#: scenario is about, grading a signature refusal instead of the identity rule.
_TRUST_ROOT_POSTURE: dict[str, Any] = {"supported": True, "supported_for": ["create_media_buy"]}

#: ``identity.brand_json_url boundary`` rows: leading partition token -> the posture and
#: identity state that realize the label's prose.
_IDENTITY_BOUNDARY_ROWS: dict[str, tuple[dict[str, Any] | None, str]] = {
    "no_posture": (None, "absent"),
    "posture_url_present": (_TRUST_ROOT_POSTURE, "url present"),
    "posture_url_absent": (_TRUST_ROOT_POSTURE, "url absent"),
    "posture_identity_empty": (_TRUST_ROOT_POSTURE, "identity: {}"),
}


def _declare_signing_identity(ctx: dict, posture: dict[str, Any] | None, identity_state: str) -> None:
    """Realize one (signing posture, identity state) pair as real tenant state.

    The whole point of the two outlines is that the trust-root pointer can be MISSING, so
    the state has to reach the declaration store — a Given that only recorded which state
    it meant could never make production reject anything.
    """
    state = _IDENTITY_STATES.get(identity_state)
    assert state is not None, f"unmapped identity state: {identity_state!r}"
    ctx["env"].declare_signing(request_signing=posture, identity=state)


@given(parsers.parse("the tenant declares {signing_posture} with identity block {identity_state}"))
def given_signing_posture_with_identity(ctx: dict, signing_posture: str, identity_state: str) -> None:
    """Declare a signing posture together with the identity-block state it is paired with.

    The posture is parsed from the row's OWN ``request_signing.<bucket>=[...]`` fragment
    rather than taken from a table, so the declaration that reaches the wire is the one the
    row wrote; ``no signing posture`` declares none at all, which is what makes its valid
    row grade the baseline response instead of a refusal.
    """
    signing_posture = signing_posture.strip()
    posture = None if signing_posture == "no signing posture" else _parse_request_signing_buckets(signing_posture)
    _declare_signing_identity(ctx, posture, identity_state.strip())


@given(parsers.parse('the tenant declares measurement.metrics with metric_id "{metric_id}"'))
def given_measurement_metric(ctx: dict, metric_id: str) -> None:
    """Declare the tenant's measurement metric catalog (batch B1, salesagent-3xmz).

    ``metric_id`` is the only required field of a metrics entry
    (get-adcp-capabilities-response.json#/properties/measurement/properties/
    metrics/items, required ["metric_id"]), so a one-metric catalog is the
    minimal conformant declaration — the seller's own vocabulary, a business
    fact the response echoes.
    """
    env = ctx["env"]
    env.declare_capabilities(measurement={"metrics": [{"metric_id": metric_id}]})


@given(parsers.parse("the tenant declares specialisms {specialisms} with supported_protocols {protocols}"))
def given_declares_specialisms_and_protocols(ctx: dict, specialisms: str, protocols: str) -> None:
    """Declare both halves of a specialism claim (local-uc010-declaration-backing).

    Backing rules are evaluated on the READ path, so an UNBACKED declaration
    persists here and surfaces as CONFIGURATION_ERROR at the
    ``get_adcp_capabilities`` call — the graded observable — rather than blowing
    up inside this Given where no wire assertion could see it.
    """
    ctx["env"].declare_capabilities(
        specialisms=_quoted_list(specialisms),
        supported_protocols=_quoted_list(protocols),
    )


@given(parsers.parse("the tenant declares specialisms {specialisms} without declaring its parent protocol"))
def given_declares_orphaned_specialism(ctx: dict, specialisms: str) -> None:
    """Declare a specialism but NOT its parent protocol — the roll-up boundary.

    Distinct from the unbacked case: the specialism itself IS backed, so only the
    roll-up rule ("the runner rejects a specialism claim whose parent protocol is
    missing", #/properties/specialisms) can catch it.
    """
    ctx["env"].declare_capabilities(specialisms=_quoted_list(specialisms))


@given(parsers.parse("the tenant declares supported_protocols {protocols}"))
def given_declares_protocols(ctx: dict, protocols: str) -> None:
    """Declare protocol claims alone, with no specialism, to grade the protocol
    backing rule in isolation from the specialism rules."""
    ctx["env"].declare_capabilities(supported_protocols=_quoted_list(protocols))


# metric_id is required on every metrics entry, but the accreditation outline does
# not vary it — it varies only the accreditation fields. Pinning one id here keeps
# the Examples table about the thing under test.
_ACCREDITED_METRIC_ID = "viewable_impressions"


def _parse_accreditation_fixture(raw: str) -> dict[str, str]:
    """Parse a ``k=v k=v`` accreditation fixture into the declared field map.

    ONE parser shared by the Given that declares it and the Then that asserts on
    it — if the two parsed independently they could drift, and the Then would be
    grading its own copy of the fixture rather than the round-trip.
    """
    fields: dict[str, str] = {}
    for token in raw.strip().split():
        key, _, value = token.partition("=")
        assert value, f"malformed accreditation fixture token {token!r} in {raw!r}"
        fields[key] = value
    assert "accrediting_body" in fields, f"accrediting_body is required by the schema, missing in {raw!r}"
    return fields


@given(parsers.parse("the tenant declares a measurement metric with accreditation {accreditation}"))
def given_measurement_metric_accreditation(ctx: dict, accreditation: str) -> None:
    """Declare a one-metric catalog carrying one third-party accreditation.

    accreditations[] items: ``accrediting_body`` required (open string), optional
    ``certification_id`` / ``valid_until`` (date) / ``evidence_url`` (uri), with
    ``additionalProperties: false``
    (get-adcp-capabilities-response.json#/properties/measurement/properties/
    metrics/items/properties/accreditations). Only the declared keys are sent, so
    the exact-field-set Then can prove absent keys stay absent.
    """
    env = ctx["env"]
    env.declare_capabilities(
        measurement={
            "metrics": [
                {
                    "metric_id": _ACCREDITED_METRIC_ID,
                    "accreditations": [_parse_accreditation_fixture(accreditation)],
                }
            ]
        }
    )


# ── Thens: reporting_delivery_methods outline ────────────────────────────


@then(
    parsers.re(
        r"(?P<path>media_buy\.(?:reporting_delivery_methods|portfolio\.primary_channels)) should be "
        r"(?P<expected>absent|equal to \[[^\]]*\])$"
    )
)
def then_array_value(ctx: dict, path: str, expected: str) -> None:
    """An optional array graded as absent or exactly the expected items.

    reporting_delivery_methods: absent (baseline polling only) or exactly the declared push
    methods. portfolio.primary_channels: absent when the seller has no evidence of any AdCP
    channel (the pin's "Omission means channel scope is unknown"), else exactly the mapped
    channels in enum order.
    """
    _grade_array_or_absent(ctx, path, expected)


@then(parsers.re(r"media_buy\.offline_delivery_protocols should be (?P<expected>absent|equal to \[[^\]]*\])$"))
def then_offline_protocols_value(ctx: dict, expected: str) -> None:
    """offline_delivery_protocols: absent unless reporting includes 'offline', then
    exactly the declared protocols (items ∈ cloud-storage-protocol enum)."""
    _grade_array_or_absent(ctx, "media_buy.offline_delivery_protocols", expected)
    value = wire_lookup(ctx, "media_buy.offline_delivery_protocols")
    if value is not WIRE_MISSING:
        invalid = set(value) - CLOUD_STORAGE_PROTOCOL_ENUM
        assert not invalid, f"offline_delivery_protocols carries non-enum values: {sorted(invalid)}"


@then(parsers.re(r"webhook_signing\.supported should be (?P<expected>.+)$"))
def then_webhook_signing_supported(ctx: dict, expected: str) -> None:
    """webhook_signing.supported conditional invariant (must_equal_when): when the
    seller advertises mutating-webhook emission it MUST equal true; when no trigger
    fires it may be true, false, or absent (honest tautology — no cross-field
    constraint). 'equal to true/false' grades the exact value; anything else is the
    no-trigger row (present→boolean or absent).

    The absent arm is graded too (#1802): ``supported`` is a REQUIRED member of
    the webhook_signing object (v3.1.1 get-adcp-capabilities-response.json
    #/properties/webhook_signing/required — the same reading
    ``then_webhook_signing_bounds`` states as "supported (required)"), so the only
    spec-legal way for it to be missing is for the WHOLE block to be missing. A
    present block that omits it is a schema violation, and this arm used to
    return having verified nothing at all.
    """
    expected = expected.strip()
    path = "webhook_signing.supported"
    if expected in ("equal to true", "equal to false"):
        actual = wire_field(ctx, path)
        assert actual is (expected == "equal to true"), f"{path} expected {expected}, got {actual!r}"
        return
    # The no-trigger row ("true or false (both schema-valid)"): no cross-field constraint
    # fires, so the admissible wire states are a boolean OR — webhook_signing being optional
    # at top level — no block at all. Graded as ONE tri-state verdict, so the absent case is
    # an asserted outcome rather than an unasserted `if` with no else.
    value = wire_lookup(ctx, path)
    if value is WIRE_MISSING:
        block = wire_lookup(ctx, "webhook_signing")
        assert block is WIRE_MISSING, (
            f"{path} is absent but the webhook_signing block is present — supported is a "
            f"required member, so omitting it is schema-invalid: {block!r}"
        )
    else:
        assert isinstance(value, bool), f"{path} present but not a boolean: {value!r}"


# ── Thens: brand block ───────────────────────────────────────────────────


@then("the response should include brand section")
def then_brand_section_present(ctx: dict) -> None:
    """brand top-level block is present only when 'brand' is in supported_protocols.
    wire_dict pins present AND non-null AND a JSON object."""
    wire_dict(ctx, "brand")


@then(parsers.parse("brand.{field} should equal {expected}"))
def then_brand_field_equals(ctx: dict, field: str, expected: str) -> None:
    """Exact-echo a declared brand sub-field: rights (boolean), right_types /
    available_uses (arrays of right-type / right-use enum members),
    generation_providers (array of open strings)."""
    _assert_wire_equals(ctx, f"brand.{field}", expected)


# ── Thens: identity required_when verdict ────────────────────────────────


@then(parsers.parse("the seller capabilities builder should treat the configuration as {verdict}"))
def then_signing_declaration_verdict(ctx: dict, verdict: str) -> None:
    """A declaration this seller cannot emit conformantly MUST be rejected, not emitted.

    Two outlines share this Then, because they grade the same observable over two different
    rules of the signing family. identity-required-when-signing: a posture declared with an
    absent or empty ``identity`` cannot produce a conformant response
    (``brand_json_url``'s ``required_when``). request-signing-legacy-digest: a
    ``covers_content_digest`` of ``either`` or ``forbidden`` is a 3.0/3.1 posture that "MUST
    NOT be advertised as a 3.2 signing posture", whatever ``supported`` says. Either way the refusal
    is a CONFIGURATION_ERROR (seller-side deployment fault, recovery terminal), and a
    no-posture config emits a valid success response (adcp + supported_protocols, no
    adcp_error).

    The FIELD the refusal names is read out of the verdict column rather than hardcoded, so
    each row pins its own rule's field instead of the step pinning one outline's. It is part
    of the scenario's recorded observable and graded on ``errors[0].field``, because
    CODE_TABLE owns the sentence and every CONFIGURATION_ERROR therefore reaches the buyer
    with the same text, while ``CapabilityDeclarations._reject`` raises
    ``field="capability_declarations.<the rule's field>"``. Without the pin, an un-pinned
    CONFIGURATION_ERROR is also satisfied by a refusal that fired for a DIFFERENT reason —
    the block-level unbacked refusal, or the sibling signing rule — which is the wrong
    rejection wearing the right code. The dotted shape is required of the column for that
    reason: a row that named no field would silently grade nothing but the code."""
    verdict = verdict.strip()
    if verdict.startswith("rejected"):
        field = verdict.rsplit(maxsplit=1)[-1]
        assert "." in field, (
            f"the verdict column must END with the dotted field the refusal names, so the row "
            f"pins its own rule rather than any CONFIGURATION_ERROR: {verdict!r}"
        )
        _assert_capabilities_config_error(ctx, block=field)
        return
    assert verdict == "a valid capabilities response", f"unrecognized verdict column: {verdict!r}"
    _assert_capabilities_success(ctx)


# ── Thens: measurement block ─────────────────────────────────────────────


@then("the response should include measurement section")
def then_measurement_section_present(ctx: dict) -> None:
    """measurement (x-status experimental) block present. wire_dict pins present
    AND non-null AND a JSON object."""
    wire_dict(ctx, "measurement")


@then("measurement.metrics should be a non-empty array")
def then_measurement_metrics_nonempty(ctx: dict) -> None:
    """metrics: minItems 1 (measurement requires at least one computed metric)."""
    metrics = wire_field(ctx, "measurement.metrics")
    assert isinstance(metrics, list) and metrics, f"measurement.metrics not a non-empty array: {metrics!r}"


@then(parsers.parse('each metrics entry\'s metric_id should match pattern "{pattern}" with length 1..64'))
def then_measurement_metric_id_shape(ctx: dict, pattern: str) -> None:
    """Every metrics[].metric_id is a vendor-metric-id: pattern ^[a-z][a-z0-9_]*$,
    minLength 1, maxLength 64 (core/vendor-metric-id.json)."""
    assert pattern == "^[a-z][a-z0-9_]*$", f"scenario pattern drifted from vendor-metric-id.json: {pattern!r}"
    metrics = wire_field(ctx, "measurement.metrics")
    for entry in metrics:
        metric_id = entry.get("metric_id")
        assert isinstance(metric_id, str) and _VENDOR_METRIC_ID_RE.match(metric_id), (
            f"metric_id does not match {pattern}: {metric_id!r}"
        )
        assert 1 <= len(metric_id) <= 64, f"metric_id length outside 1..64: {metric_id!r}"


@then(parsers.parse('a metrics entry should carry metric_id "{metric_id}"'))
def then_measurement_metric_present(ctx: dict, metric_id: str) -> None:
    """The declared metric_id round-trips: some metrics entry carries it exactly."""
    metrics = wire_field(ctx, "measurement.metrics")
    ids = [entry.get("metric_id") for entry in metrics]
    assert metric_id in ids, f"no metrics entry carries metric_id {metric_id!r}: {ids!r}"


@then(parsers.parse("the metric accreditation should equal the declared {accreditation} fields exactly"))
def then_measurement_accreditation_exact(ctx: dict, accreditation: str) -> None:
    """The declared accreditation round-trips with EXACTLY the declared field set.

    Exact-set equality, not a subset check: the scenario says "exactly", and
    ``Accreditation`` is ``additionalProperties: false``, so a key the operator did
    not declare appearing on the wire is a defect just as much as a declared key
    going missing. A "may include" style assert would pass on both.

    Compares SERIALIZED values — ``valid_until`` is a ``date`` and ``evidence_url``
    an ``AnyUrl`` in the model, so the wire carries ``"2027-01-01"`` /
    ``"https://abc.org/listing"``. Asserting against the coerced Python objects
    would grade the harness's deserialization instead of the buyer's bytes.
    """
    expected = _parse_accreditation_fixture(accreditation)
    metrics = wire_field(ctx, "measurement.metrics")
    entry = next((m for m in metrics if m.get("metric_id") == _ACCREDITED_METRIC_ID), None)
    assert entry is not None, f"no metrics entry with metric_id {_ACCREDITED_METRIC_ID!r}: {metrics!r}"

    accreditations = entry.get("accreditations")
    assert isinstance(accreditations, list) and len(accreditations) == 1, (
        f"expected exactly one accreditation on {_ACCREDITED_METRIC_ID}, got {accreditations!r}"
    )
    actual = {key: value for key, value in accreditations[0].items() if value is not None}
    assert actual == expected, f"accreditation field set differs — expected {expected!r}, wire carried {actual!r}"


@then(parsers.parse('experimental_features should contain "{feature}"'))
def then_experimental_features_contains(ctx: dict, feature: str) -> None:
    """Agents implementing measurement MUST list measurement.core in
    experimental_features (measurement block + supported_protocols descriptions)."""
    features = wire_field(ctx, "experimental_features")
    assert feature in features, f"experimental_features does not contain {feature!r}: {features!r}"


# ══════════════════════════════════════════════════════════════════════════
# Batch 6 (salesagent-e4ad): compliance_testing / specialisms / advisory errors
#
# The capabilities builder never emits the compliance_testing block (#1724), so its
# Given records intent and the scenario xfails at the first Then. specialisms and
# supported_protocols are declaration-driven: the specialisms scenario declares
# through ``the tenant declares specialisms ... with supported_protocols ...``
# (a real tenant write) and grades the emitted union on the wire.
# ══════════════════════════════════════════════════════════════════════════


# ── Givens: declared-intent recorders (production has no config surface) ──


@given("the tenant declares the compliance-testing scenarios it implements")
def given_compliance_scenarios(ctx: dict) -> None:
    """Declare compliance_testing support. Production emits no compliance_testing
    block (#1592) — records intent; the scenario xfails at the first Then."""
    _config(ctx)["compliance_testing"] = True


@given("the seller surfaces an advisory warning during discovery")
def given_advisory_warning(ctx: dict) -> None:
    """Make a real discovery degradation happen (batch B5, salesagent-3xmz).

    Realized through the EXISTING ``make_adapter_unavailable`` rather than a new
    "declare a warning" store field: a warning is a real CONDITION, not a
    declarable business fact, and letting config assert one would be exactly the
    fabrication the STRICT policy forbids. It also needs no new escape hatch —
    ``make_adapter_unavailable`` is already ``@realize_e2e``-backed via
    ``AdapterConfig.config_json["test_behavior"]["unavailable"]``, so the e2e pin
    does not grow.

    The unavailable adapter makes the adapter-channels lookup RAISE, landing in
    the except handler that records the advisory — the except path is the only
    one that advises (see ``_record_degradation``).
    """
    ctx["env"].make_adapter_unavailable()


# ── Thens: compliance_testing block ──────────────────────────────────────


@then("compliance_testing.scenarios should be a non-empty array of strings")
def then_compliance_scenarios_nonempty(ctx: dict) -> None:
    """compliance_testing.scenarios: minItems 1, items type string, OPEN (no enum)
    (get-adcp-capabilities-response.json#/properties/compliance_testing/properties/scenarios)."""
    scenarios = wire_field(ctx, "compliance_testing.scenarios")
    assert isinstance(scenarios, list) and scenarios, (
        f"compliance_testing.scenarios not a non-empty array: {scenarios!r}"
    )
    for entry in scenarios:
        assert isinstance(entry, str) and entry, (
            f"compliance_testing.scenarios carries a non-string/empty entry: {entry!r}"
        )


@then(parsers.parse('compliance_testing.scenarios should NOT contain "{value}"'))
def then_compliance_scenarios_excludes(ctx: dict, value: str) -> None:
    """list_scenarios is excluded from the advertised set — it is a discovery
    operation, not a test capability (schema description)."""
    scenarios = wire_field(ctx, "compliance_testing.scenarios")
    assert value not in scenarios, f"compliance_testing.scenarios must exclude {value!r}: {scenarios!r}"


def _controller_list_scenarios(ctx: dict) -> set[str] | None:
    """Scenario ids the seller's comply_test_controller returns for
    scenario:'list_scenarios' — the schema's named runtime source of truth. This
    seller exposes NO comply_test_controller in production (#1592), so there is no
    reference set to cross-check against; returns None (REPORTED, salesagent-e4ad)."""
    return None


@then(
    "each canonical controller scenario in compliance_testing.scenarios should be returned "
    "by the seller's comply_test_controller list_scenarios call"
)
def then_compliance_scenarios_subset(ctx: dict) -> None:
    """Consistency with the runtime source of truth, for CANONICAL scenario names only.

    The capabilities schema lets ``scenarios`` "also include implementation-specific
    scenarios", while comply-test-controller.mdx requires ``list_scenarios`` to answer only
    with canonical names, so an implementation-specific entry has no runtime counterpart and
    a subset relation over every value would fail a conformant seller. The canonical names
    are the scenario consts ``compliance/comply-test-controller-request.json`` binds params to
    in its ``allOf`` conditionals (that schema's ``scenario`` itself is an open string).

    This seller exposes no comply_test_controller (#1724), so the reference set is
    unavailable and the scenario strict-xfails earlier, on the unemitted block.
    """
    canonical = {
        branch["if"]["properties"]["scenario"]["const"]
        for branch in _pinned_node("compliance/comply-test-controller-request.json", "allOf")
        if "const" in branch.get("if", {}).get("properties", {}).get("scenario", {})
    }
    advertised = set(wire_field(ctx, "compliance_testing.scenarios")) & canonical
    controller_scenarios = _controller_list_scenarios(ctx)
    assert controller_scenarios is not None, (
        "seller exposes no comply_test_controller list_scenarios to cross-check the "
        "advertised compliance_testing.scenarios against (production gap #1724)"
    )
    extra = advertised - controller_scenarios
    assert not extra, (
        f"compliance_testing.scenarios advertises canonical ids the controller does not return: {sorted(extra)}"
    )


# ── Thens: specialisms ───────────────────────────────────────────────────


@then(parsers.parse("specialisms should equal {expected}"))
def then_specialisms_equal(ctx: dict, expected: str) -> None:
    """specialisms echoes the declared kebab-case claims exactly (items $ref
    enums/specialism.json, uniqueItems). Order-independent set equality against the
    scenario fixture."""
    want = _quoted_list(expected)
    actual = wire_field(ctx, "specialisms")
    assert sorted(actual) == sorted(want), f"specialisms {actual!r} != {want!r}"


@then(parsers.parse("supported_protocols should equal {expected}"))
def then_supported_protocols_equal(ctx: dict, expected: str) -> None:
    """supported_protocols is the UNION of the platform baseline and the tenant's
    declaration — exact set equality, so a REPLACING semantics (which would drop
    media_buy and orphan the unconditional sales-non-guaranteed specialism) fails
    here rather than only surfacing as a runner rejection downstream."""
    want = _quoted_list(expected)
    actual = wire_field(ctx, "supported_protocols")
    assert sorted(actual) == sorted(want), f"supported_protocols {actual!r} != {want!r}"


# ── Thens: STRICT declaration-backing rejections (local-uc010-declaration-backing) ──


@then("the capability declaration should be rejected as terminal misconfiguration")
def then_declaration_rejected(ctx: dict) -> None:
    """An unbacked declaration is a DEPLOYMENT fault, not a buyer error.

    CONFIGURATION_ERROR with recovery ``terminal`` (enums/error-code.json): the
    buyer can do nothing about it and must not retry — only the operator can fix
    the tenant config. Asserted on the WIRE envelope via the canonical helper, so
    the recovery value is pinned from the AdCP enum rather than restated here.
    """
    ctx["result"].assert_wire_error("CONFIGURATION_ERROR", recovery="terminal")


@then(parsers.parse('the rejection should name capability "{capability}" and rejected value "{value}"'))
def then_rejection_names(ctx: dict, capability: str, value: str) -> None:
    """The rejection identifies WHICH claim was unbacked, structurally.

    An operator who declared several blocks needs to know which one to remove; a
    bare CONFIGURATION_ERROR would make them bisect their own config. Production
    puts that identity in ``ConfigurationDetails`` — ``capability`` names the
    declaration axis and ``rejected_value`` the value refused
    (``src/core/schemas/capability_declarations.py`` ``_reject_unbacked``) — so
    the assertion reads the structured pair at the protocol position
    ``errors[0].details`` rather than substring-matching a message that
    ``core/error.json`` leaves a free string the seller may reword.

    Spec: core/error.json#/properties/details is an OPEN object, so the subset
    check ``assert_wire_error(details=...)`` performs is the sanctioned oracle;
    CONFIGURATION_ERROR/terminal comes from enums/error-code.json via CODE_TABLE
    and is re-asserted here because a rejection naming the right value under the
    wrong code is still the wrong rejection.
    """
    ctx["result"].assert_wire_error(
        "CONFIGURATION_ERROR",
        recovery="terminal",
        details={"capability": capability, "rejected_value": [value]},
    )


@then("each specialism should be a member of the pinned specialism enum")
def then_specialisms_enum(ctx: dict) -> None:
    """Every specialisms entry is a member of the closed kebab-case enum the pinned
    capabilities response's ``specialisms.items`` names (enums/specialism.json#/enum)."""
    actual = wire_field(ctx, "specialisms")
    allowed = _pinned_items_enum(_CAPABILITIES_RESPONSE, "properties", "specialisms")
    invalid = set(actual) - allowed
    assert not invalid, f"specialisms carries non-enum values {sorted(invalid)}; pinned enum {sorted(allowed)}"


@then(
    parsers.re(r'specialism "(?P<specialism>[a-z-]+)" should roll up to "(?P<protocol>[a-z_]+)" in supported_protocols')
)
def then_specialism_rollup(ctx: dict, specialism: str, protocol: str) -> None:
    """Roll-up invariant (specialisms description): "Each specialism rolls up to one
    of the protocols in supported_protocols — the runner rejects a specialism claim
    whose parent protocol is missing". Graded on the wire: the claimed specialism is
    present in specialisms AND its declared parent protocol is present in
    supported_protocols."""
    specialisms = wire_field(ctx, "specialisms")
    protocols = wire_field(ctx, "supported_protocols")
    assert specialism in specialisms, f"specialism {specialism!r} not advertised in specialisms: {specialisms!r}"
    assert protocol in protocols, (
        f"specialism {specialism!r} rolls up to {protocol!r}, absent from supported_protocols: {protocols!r}"
    )


# ── Thens: advisory errors[] ─────────────────────────────────────────────


@then("the response should include errors as an array of error objects")
def then_errors_array(ctx: dict) -> None:
    """Top-level errors is an optional array of core/error.json objects
    (get-adcp-capabilities-response.json#/properties/errors)."""
    errors = wire_field(ctx, "errors")
    assert isinstance(errors, list) and errors, f"errors not a non-empty array: {errors!r}"
    for entry in errors:
        assert isinstance(entry, dict), f"errors entry not an object: {entry!r}"


@then(parsers.parse('the response should carry one SERVICE_UNAVAILABLE advisory for capability "{capability}"'))
def then_one_degradation_advisory(ctx: dict, capability: str) -> None:
    """A degraded discovery lookup is reported once, by the capability it names, on a success
    response (get-adcp-capabilities-response.json#/properties/errors, core/error.json)."""
    errors = wire_field(ctx, "errors")
    assert len(errors) == 1, f"expected one advisory, got {errors!r}"
    assert errors[0]["code"] == "SERVICE_UNAVAILABLE", f"advisory carries the wrong code: {errors[0]!r}"
    assert errors[0]["details"] == {"capability": capability}, f"advisory names the wrong capability: {errors[0]!r}"


@then("each errors entry should carry code and message")
def then_errors_code_and_message(ctx: dict) -> None:
    """core/error.json#/required = [code, message] — every entry carries both as
    non-empty strings."""
    errors = wire_field(ctx, "errors")
    for entry in errors:
        for member in ("code", "message"):
            value = entry.get(member)
            assert isinstance(value, str) and value, f"errors entry missing non-empty {member!r}: {entry!r}"


@then('the response envelope status should equal "completed" and the envelope should not carry adcp_error')
def then_success_envelope_no_adcp_error(ctx: dict) -> None:
    """Advisory errors do not fail discovery: the synchronous read-only metadata
    call MUST emit envelope status "completed" and the envelope MUST NOT carry
    adcp_error for a non-failure (protocol-envelope.json#/properties/status,
    #/properties/adcp_error — "the envelope MUST NOT carry adcp_error for non-
    failures"). For this status-less payload, "completed" is proven by no recorded
    error and no wire error envelope; the top-level required blocks stay on the wire."""
    # wire_absent/wire_field read through _wire_body, which raises naming the error
    # if this scenario errored — no separate hand-rolled envelope check needed.
    wire_absent(ctx, "adcp_error")
    for path in ("adcp", "supported_protocols"):
        wire_field(ctx, path)


# ══════════════════════════════════════════════════════════════════════════
# Batch 7 (salesagent-jd6a): bounds / monotonicity boundary outlines
#
# the request_signing subset relation, adcp.idempotency replay_ttl_seconds
# bounds, VERSION_UNSUPPORTED details supported_versions bound, and the
# identity.brand_json_url required_when rule. Each <expected> column drives a
# concrete graded observable — a schema-valid success whose emitted block satisfies
# the pinned relation/bound, or a seller-side CONFIGURATION_ERROR rejection — never
# a vague valid/invalid word. Idempotency posture derivation and version negotiation
# are now implemented; request_signing/webhook_signing/identity remain undeclarable —
# the declaration store deliberately carries no field for these postures under the
# STRICT capability policy (#1291); the Givens record declared intent and the graded
# rows strict-xfail on the undeclarable block (tag-level for the all-fail outlines;
# selective for the identity outline whose no-rejection valid rows pass).
# ══════════════════════════════════════════════════════════════════════════


# ── Givens: declared-intent recorders (production has no config surface) ──


#: monotonicity boundary rows -> the concrete declaration they name. The narrowing bucket
#: (``supported_for``) is ALWAYS written explicitly,
#: because the rule keys on ``model_fields_set``: an absent superset means "wherever a
#: signature appears" and is skipped, so a row that omitted it would not reject at all and
#: would grade nothing while looking like it graded the subset rule.
#:
#: No bucket names ``get_adcp_capabilities``. With a declared ``supported_for`` that omits
#: it, ``_bucket_for`` puts the operation under test in the ``none`` bucket — otherwise the
#: verifier would reject the very request the scenario is about, and the row would grade a
#: signature refusal instead of the relation.
_MONOTONICITY_BOUNDARY_POSTURES: dict[str, dict[str, Any]] = {
    "required_for = supported_for (full subset, equal sets)": {
        "supported": True,
        "supported_for": ["create_media_buy"],
        "required_for": ["create_media_buy"],
    },
    "required_for adds one operation not in supported_for": {
        "supported": True,
        "supported_for": ["create_media_buy"],
        "required_for": ["create_media_buy", "update_media_buy"],
    },
}


@given(parsers.parse("the tenant declares request_signing posture sets for {boundary_point}"))
def given_request_signing_posture_sets(ctx: dict, boundary_point: str) -> None:
    """Declare the concrete request_signing posture one boundary label names.

    Real state, not recorded intent: the invalid rows grade the builder REJECTING a
    relation-violating posture, which only exists to be rejected if it was actually
    declared. ``declare_signing`` also attaches the derived ``brand_json_url`` a
    bucket-naming posture obliges, so an invalid row is rejected by the relation rule it
    names rather than by the identity rule (which production evaluates second).
    """
    boundary_point = boundary_point.strip()
    posture = _MONOTONICITY_BOUNDARY_POSTURES.get(boundary_point)
    assert posture is not None, f"unmapped request_signing boundary_point: {boundary_point!r}"
    ctx["env"].declare_signing(request_signing=posture)


#: idempotency-ttl boundary rows → the concrete declared posture they name.
#: replay_ttl_seconds minimum 3600, maximum 604800 (schema); in_flight_max_seconds
#: MUST be ≤ replay_ttl_seconds (test-layer cross-field rule). 86400 is a valid
#: mid-range replay window used for the in_flight rows.
_IDEMPOTENCY_BOUNDARY_POSTURES: dict[str, dict[str, Any]] = {
    "replay_ttl_seconds = 3599 (below min)": {"supported": True, "replay_ttl_seconds": 3599},
    "replay_ttl_seconds = 604800 (max, 7d)": {"supported": True, "replay_ttl_seconds": 604800},
    "replay_ttl_seconds = 604801 (above max)": {"supported": True, "replay_ttl_seconds": 604801},
    "in_flight_max_seconds == replay_ttl_seconds": {
        "supported": True,
        "replay_ttl_seconds": 86400,
        "in_flight_max_seconds": 86400,
    },
    "in_flight_max_seconds > replay_ttl_seconds": {
        "supported": True,
        "replay_ttl_seconds": 86400,
        "in_flight_max_seconds": 86401,
    },
}


@given(parsers.parse("the tenant declares idempotency posture at {boundary_point}"))
def given_idempotency_posture(ctx: dict, boundary_point: str) -> None:
    """Declare a concrete idempotency posture for the replay_ttl_seconds boundary."""
    boundary_point = boundary_point.strip()
    posture = _IDEMPOTENCY_BOUNDARY_POSTURES.get(boundary_point)
    assert posture is not None, f"unmapped idempotency boundary_point: {boundary_point!r}"
    _config(ctx)["idempotency"] = posture
    ctx["env"].set_idempotency_posture(**posture)


def _parse_idempotency_posture(text: str) -> dict[str, Any]:
    """Parse a free-form 'key=value key=value ...' posture fragment
    (e.g. 'supported=true replay_ttl_seconds=3600 in_flight_max_seconds=300
    account_id_is_opaque=true') into an IdempotencyPosture kwargs dict."""
    posture: dict[str, Any] = {}
    for token in text.strip().split():
        key, _, raw_value = token.partition("=")
        if raw_value in ("true", "false"):
            posture[key] = raw_value == "true"
        else:
            posture[key] = int(raw_value)
    assert "supported" in posture, f"posture fragment {text!r} missing required 'supported=' token"
    return posture


@given(parsers.re(r"the tenant declares idempotency posture (?P<posture>supported=.+)$"))
def given_idempotency_posture_freeform(ctx: dict, posture: str) -> None:
    """Declare a free-form idempotency posture (idempotency-supported /
    idempotency-in-flight-bound scenario outlines) -- distinct from the
    fixed-label {boundary_point} form above, which the ttl-bounds outline uses."""
    parsed = _parse_idempotency_posture(posture)
    _config(ctx)["idempotency"] = parsed
    ctx["env"].set_idempotency_posture(**parsed)


@given(parsers.parse("the seller's error-details builder is configured for {boundary_point}"))
def given_error_details_builder(ctx: dict, boundary_point: str) -> None:
    """Declare a (malformed) VERSION_UNSUPPORTED details configuration — empty
    supported_versions array or omitted. Records intent; version negotiation is
    now implemented (src/core/version_negotiation.py) and grades this boundary
    directly, so this Given only seeds the declared boundary_point value."""
    _config(ctx)["version_unsupported_details"] = boundary_point.strip()


@given(parsers.parse("the tenant identity and signing posture are configured for {boundary_point}"))
def given_identity_signing_posture(ctx: dict, boundary_point: str) -> None:
    """Realize one ``identity.brand_json_url`` boundary label as real tenant state.

    The label carries the partition name first (``posture_url_absent …``), so the leading
    token selects the row; the prose after it is the same state described for a reader.
    Shares :data:`_IDENTITY_STATES` and :func:`_declare_signing_identity` with the
    ``identity-required-when-signing`` outline, which grades the same production rule from
    the other angle.
    """
    partition = boundary_point.strip().split()[0]
    row = _IDENTITY_BOUNDARY_ROWS.get(partition)
    assert row is not None, f"unmapped identity boundary_point: {boundary_point!r}"
    posture, identity_state = row
    _declare_signing_identity(ctx, posture, identity_state)


# ── Thens: the request_signing subset relation ───────────────────────────


def _assert_request_signing_relations(ctx: dict) -> None:
    """The emitted posture MUST satisfy the x-adcp-validation relation it can carry:
    ``required_for`` ⊆ ``supported_for``, over the two buckets this seller implements."""
    posture = wire_dict(ctx, "request_signing")
    supported = set(posture.get("supported_for") or [])
    required = set(posture.get("required_for") or [])
    assert required <= supported, f"required_for {sorted(required)} ⊄ supported_for {sorted(supported)}"


@then(parsers.parse("request_signing should hold the subset relation for a {expected} posture"))
def then_request_signing_relations(ctx: dict, expected: str) -> None:
    """valid → schema-valid success whose request_signing satisfies the subset relation;
    invalid → the builder rejects the relation-violating config with
    CONFIGURATION_ERROR (recovery terminal) rather than emitting the violating posture.

    The invalid branch names ``request_signing`` in ``errors[0].field`` (#1291 D1). Without
    it any CONFIGURATION_ERROR satisfied the row — including the unbacked-block and pydantic
    extra-field rejections that fire before the relation is ever evaluated — so a
    graduation could be bought by the WRONG refusal instead of the rule under test. The
    pin moved from the message to the field because CODE_TABLE now owns the sentence; see
    ``_assert_capabilities_config_error``.
    """
    expected = expected.strip()
    if expected == "invalid":
        _assert_capabilities_config_error(ctx, block="request_signing")
        return
    assert expected == "valid", f"unrecognized expected column: {expected!r}"
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    _assert_request_signing_relations(ctx)


# ── Thens: adcp.idempotency replay_ttl_seconds bounds ────────────────────


@then(parsers.parse("adcp.idempotency should echo a {expected} posture within the replay_ttl_seconds bounds"))
def then_idempotency_bounds(ctx: dict, expected: str) -> None:
    """valid → adcp.idempotency echoes the declared posture exactly and passes schema
    validation (replay_ttl_seconds ∈ [3600, 604800]; when in_flight_max_seconds is declared it
    is present, equal, and ≤ replay_ttl_seconds); invalid → the builder rejects the
    out-of-bounds / cross-field-violating posture with CONFIGURATION_ERROR (recovery terminal)
    and never emits it."""
    expected = expected.strip()
    if expected == "invalid":
        _assert_capabilities_config_error(ctx)
        return
    assert expected == "valid", f"unrecognized expected column: {expected!r}"
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    declared = _config(ctx).get("idempotency") or {}
    idempotency = wire_dict(ctx, "adcp.idempotency")
    ttl = _wire_int(idempotency.get("replay_ttl_seconds"), "replay_ttl_seconds")
    assert 3600 <= ttl <= 604800, f"replay_ttl_seconds {ttl!r} outside the schema bounds 3600..604800"
    assert ttl == declared.get("replay_ttl_seconds"), (
        f"replay_ttl_seconds {ttl!r} does not echo the declared {declared.get('replay_ttl_seconds')!r}"
    )
    if "in_flight_max_seconds" in declared:
        in_flight = _wire_int(idempotency.get("in_flight_max_seconds"), "in_flight_max_seconds")
        assert in_flight == declared["in_flight_max_seconds"], (
            f"in_flight_max_seconds {in_flight!r} does not echo the declared {declared['in_flight_max_seconds']!r}"
        )
        assert in_flight <= ttl, (
            f"in_flight_max_seconds {in_flight!r} exceeds replay_ttl_seconds {ttl!r} (cross-field rule)"
        )


# ── Thens: VERSION_UNSUPPORTED details supported_versions bound ───────────


@then(
    'the emitted VERSION_UNSUPPORTED details must carry supported_versions equal to ["3.0", "3.1"], '
    "never empty or omitted"
)
def then_version_details_supported_versions(ctx: dict) -> None:
    """When the (Recommended) version-unsupported details block is emitted it MUST carry a
    non-empty supported_versions (version-unsupported.json#/required = [supported_versions],
    minItems 1) — here exactly the release-precision versions the seller speaks, ["3.0", "3.1"].
    An empty array or omitted field is a conformance violation."""
    versions = ctx["result"].wire_error_details("VERSION_UNSUPPORTED", recovery="correctable").get("supported_versions")
    assert isinstance(versions, list) and versions, (
        f"details.supported_versions is empty or omitted (required, minItems 1): {versions!r}"
    )
    assert versions == ["3.0", "3.1"], f"details.supported_versions {versions!r} != ['3.0', '3.1']"


# ── Thens: identity.brand_json_url required_when rule ─────────────────────


@then(parsers.parse("identity.brand_json_url should be graded {expected} against its required_when rule"))
def then_brand_json_url_bounds(ctx: dict, expected: str) -> None:
    """valid → a schema-valid success and, when identity.brand_json_url is emitted, it matches
    format uri / pattern "^https://"; invalid → the builder rejects the signing-posture-without-
    brand_json_url config with CONFIGURATION_ERROR (recovery terminal) naming brand_json_url.

    The naming is pinned on ``errors[0].field`` for the same reason as
    ``then_identity_signing_verdict``: this outline grades rules (e)/(f-pattern) of
    ``_validate_identity_relations``, and both raise with
    ``field="capability_declarations.identity.brand_json_url"``, while every
    CONFIGURATION_ERROR carries the one CODE_TABLE sentence."""
    expected = expected.strip()
    if expected == "invalid":
        _assert_capabilities_config_error(ctx, block="brand_json_url")
        return
    assert expected == "valid", f"unrecognized expected column: {expected!r}"
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    url = wire_lookup(ctx, "identity.brand_json_url")
    if url is not WIRE_MISSING:
        assert isinstance(url, str) and url.startswith("https://"), (
            f'identity.brand_json_url must match pattern "^https://": {url!r}'
        )


# ── Thens: webhook_signing must_equal_when + algorithm-enum bounds ────────


#: webhook_signing boundary labels -> the PLATFORM state that realizes them.
#:
#: ``webhook_signing`` is derived, so none of these is a declaration of the block: a keyed
#: tenant on a publishable trust root derives ``supported: true`` and takes ``algorithms``
#: from the ACTIVE key's own alg, and a keyless one derives false. ``keyed_alg=None`` with
#: a trigger declared is therefore the honest realization of "the seller advertises webhook
#: delivery but this deployment derives supported=false", which is the rejection rule (d)
#: exists for.
#:
#: ``None`` marks a label this deployment cannot realize AT ALL, and each is parked with its
#: own reason in ``_SELECTIVE_XFAIL``: the two content-standards / wholesale-feed triggers
#: are unbacked blocks (#1855 / #1867) whose declaration is refused naming THAT block, and
#: an off-profile algorithm is refused at MINT time (``narrow_alg``), so it can never exist
#: in the store to be rejected on the read path.
_WEBHOOK_SIGNING_BOUNDARIES: dict[str, tuple[str | None, list[str] | None] | None] = {
    "reporting_delivery_methods=['webhook'], supported=true": (_WEBHOOK_SIGNING_ALG, ["webhook"]),
    "reporting_delivery_methods=['webhook'], supported=false": (None, ["webhook"]),
    "algorithms=['ed25519']": ("ed25519", None),
    "algorithms=['ecdsa-p256-sha256']": ("ecdsa-p256-sha256", None),
    "supports_webhook_delivery=true, supported=true": None,
    "supports_webhook_delivery=true, supported absent": None,
    "wholesale_feed_webhooks.supported=true, supported=true": None,
    "algorithms=['rsa-pss-sha512']": None,
}


@given(parsers.parse("the tenant declares webhook_signing posture described as {boundary_point}"))
def given_webhook_signing_boundary(ctx: dict, boundary_point: str) -> None:
    """Realize one webhook_signing boundary as key material plus, where the row names a
    trigger, the declaration that obliges a signed webhook.

    The keyless-with-trigger row is the load-bearing one: it is the only way to reach rule
    (d)'s rejection, because a tenant that HAS a key derives supported=true and satisfies
    the invariant instead of violating it.
    """
    boundary_point = boundary_point.strip()
    assert boundary_point in _WEBHOOK_SIGNING_BOUNDARIES, f"unmapped webhook_signing boundary: {boundary_point!r}"
    state = _WEBHOOK_SIGNING_BOUNDARIES[boundary_point]
    if state is None:
        return  # unrealizable here — see the tag's entry in _SELECTIVE_XFAIL
    keyed_alg, reporting_methods = state
    _realize_webhook_signing(ctx, keyed_alg=keyed_alg, reporting_methods=reporting_methods)


def _assert_webhook_signing_must_equal_when(ctx: dict, webhook_signing: dict) -> None:
    """must_equal_when (webhook_signing.supported/x-adcp-validation): when ANY mutating-webhook
    trigger is present on the wire — media_buy.reporting_delivery_methods contains "webhook",
    media_buy.content_standards.supports_webhook_delivery is true, or
    wholesale_feed_webhooks.supported is true — webhook_signing.supported MUST be true."""
    reporting = wire_lookup(ctx, "media_buy.reporting_delivery_methods")
    triggers = (
        isinstance(reporting, list) and "webhook" in reporting,
        wire_lookup(ctx, "media_buy.content_standards.supports_webhook_delivery") is True,
        wire_lookup(ctx, "wholesale_feed_webhooks.supported") is True,
    )
    if any(triggers):
        assert webhook_signing.get("supported") is True, (
            "must_equal_when: a mutating-webhook trigger is present on the wire but "
            f"webhook_signing.supported != true: {webhook_signing.get('supported')!r}"
        )


@then(parsers.parse("webhook_signing should be graded {expected} against its must_equal_when and algorithm-enum rules"))
def then_webhook_signing_bounds(ctx: dict, expected: str) -> None:
    """valid → a schema-valid success whose webhook_signing echoes the declared posture:
    supported is a boolean and true whenever a mutating-webhook trigger fires (must_equal_when),
    and algorithms — when present — is a non-empty, unique array drawn from the closed enum
    {ed25519, ecdsa-p256-sha256}. invalid → the builder rejects the posture (must_equal_when
    fired with supported != true, or an algorithm outside the closed enum) with
    CONFIGURATION_ERROR (recovery terminal) rather than emitting a non-conformant block.

    The invalid branch names ``webhook_signing`` in ``errors[0].field`` (#1291 D1) for the
    same reason as ``then_request_signing_relations``: an un-named CONFIGURATION_ERROR is
    equally satisfied by the refusal of a block the row never meant to test.
    """
    expected = expected.strip()
    if expected == "invalid":
        _assert_capabilities_config_error(ctx, block="webhook_signing")
        return
    assert expected == "valid", f"unrecognized expected column: {expected!r}"
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    webhook_signing = wire_dict(ctx, "webhook_signing")
    supported = webhook_signing.get("supported")
    assert supported is True or supported is False, f"webhook_signing.supported (required) not a boolean: {supported!r}"
    algorithms = webhook_signing.get("algorithms")
    if algorithms is not None:
        assert isinstance(algorithms, list) and algorithms, (
            f"webhook_signing.algorithms present but not a non-empty array (minItems 1): {algorithms!r}"
        )
        assert len(algorithms) == len(set(algorithms)), (
            f"webhook_signing.algorithms violates uniqueItems: {algorithms!r}"
        )
        invalid = set(algorithms) - WEBHOOK_SIGNING_ALGORITHM_ENUM
        assert not invalid, (
            f"webhook_signing.algorithms carries values outside the closed enum "
            f"{sorted(WEBHOOK_SIGNING_ALGORITHM_ENUM)}: {sorted(invalid)}"
        )
    _assert_webhook_signing_must_equal_when(ctx, webhook_signing)


# ══════════════════════════════════════════════════════════════════════════
# Batch 11 (salesagent-3xmz): trusted_match TMP surfaces
#
# The declaration is a REAL tenant-config write through the env
# (CapabilitiesEnv.declare_capabilities -> configure_tenant_field), not a ctx
# record-intent dict: the same Given runs identically on a2a/mcp/rest/e2e_rest
# because production resolves the tenant itself on every transport.
# ══════════════════════════════════════════════════════════════════════════


@given(parsers.parse("the tenant declares trusted_match surfaces {surfaces}"))
def given_trusted_match_surfaces(ctx: dict, surfaces: str) -> None:
    """Declare the seller's deployed TMP surfaces on the tenant's capability
    declaration store. Presence of the trusted_match object is itself the signal
    that TMP infrastructure is deployed, so the declared surface list is the
    seller-configured fact the response echoes."""
    env = ctx["env"]
    env.declare_capabilities(trusted_match={"surfaces": bracket_list(surfaces)})


@then(parsers.parse("media_buy.execution.trusted_match.surfaces should equal {expected}"))
def then_trusted_match_surfaces_equal(ctx: dict, expected: str) -> None:
    """Exact echo of the declared TMP surfaces, in declaration order, on the wire."""
    want = bracket_list(expected)
    actual = wire_field(ctx, "media_buy.execution.trusted_match.surfaces")
    assert actual == want, f"media_buy.execution.trusted_match.surfaces expected {want!r}, got {actual!r}"


@then("each trusted_match surface should be a member of the pinned surfaces enum")
def then_trusted_match_surfaces_in_enum(ctx: dict) -> None:
    """surfaces items are drawn from the closed set the pinned schema gives them
    (``trusted_match.surfaces.items`` ``$ref``s ``enums/property-type.json``)."""
    allowed = _pinned_items_enum(
        _CAPABILITIES_RESPONSE,
        "properties",
        "media_buy",
        "properties",
        "execution",
        "properties",
        "trusted_match",
        "properties",
        "surfaces",
    )
    surfaces = wire_field(ctx, "media_buy.execution.trusted_match.surfaces")
    invalid = set(surfaces) - allowed
    assert not invalid, (
        f"trusted_match.surfaces carries non-enum values {sorted(invalid)}; pinned enum {sorted(allowed)}"
    )


# ══════════════════════════════════════════════════════════════════════════
# D1 (#1291): the signing family reaches the wire, so its MAIN-FLOW scenarios
# stop being dormant.
#
# Every Given here is a REAL state change through the shared env
# (CapabilitiesEnv.declare_signing), so the same scenario runs identically on
# a2a/mcp/rest: production resolves the tenant itself on every transport. None
# of them records intent in ctx, and none of them is transport-aware.
#
# `request_signing` is DECLARED (a tenant posture); `webhook_signing` is
# DERIVED from key material plus trust-root publishability and `_DERIVED_BLOCKS`
# refuses a declaration of it — so the webhook Givens MINT A KEY instead of
# declaring a block. That asymmetry is the Core Invariant of the family, not an
# implementation detail of these steps.
# ══════════════════════════════════════════════════════════════════════════


def _parse_declared_list(token: str) -> list[str]:
    """A Gherkin ``[...]`` fragment as bare names, quoted or not.

    The feature writes operation buckets QUOTED (``supported_for=["create_media_buy"]``)
    and algorithm sets BARE (``algorithms=[ed25519]``), and both have to arrive as the
    plain strings the schema carries — ``'"create_media_buy"'`` would be declared verbatim
    and then never match an operation name on the wire.
    """
    return [item.strip('"') for item in bracket_list(token)]


def _parse_posture_fragment(text: str) -> dict[str, Any]:
    """Parse a ``key=value`` posture fragment into declaration kwargs.

    Handles the three value shapes the feature's ``<posture>`` columns use:
    booleans (``supported=true``), bare strings (``covers_content_digest=either``)
    and bracketed lists (``algorithms=[ed25519]``). Deliberately strict — an
    unparsed token would silently drop a field the row exists to grade.
    """
    posture: dict[str, Any] = {}
    for key, raw in re.findall(r"(\w+)=(\[[^\]]*\]|\S+)", text.strip()):
        if raw in ("true", "false"):
            posture[key] = raw == "true"
        elif raw.startswith("["):
            posture[key] = _parse_declared_list(raw)
        else:
            posture[key] = raw
    assert posture, f"posture fragment {text!r} parsed to nothing"
    return posture


@given(parsers.re(r"the tenant declares request_signing posture (?P<posture>supported=.+)$"))
def given_request_signing_posture(ctx: dict, posture: str) -> None:
    """Store a real ``request_signing`` declaration on the tenant.

    The whole block is the tenant's to declare since #1291 D1, and the field type IS
    ``RequestSigningPosture`` — the same object the verifier enforces — so what reaches
    the wire and what the middleware applies cannot be two different readings of this
    row.
    """
    ctx["env"].declare_signing(request_signing=_parse_posture_fragment(posture))


def _parse_request_signing_buckets(fragment: str) -> dict[str, Any]:
    """A ``request_signing.<bucket>=[...]`` fragment as a declaration.

    Shared by the bucket-set Given below and the identity outline's Given, which writes
    the same fragment shape in its ``<signing_posture>`` column — one parser, so a row
    that names a bucket declares exactly the buckets it names in both outlines.
    """
    declaration: dict[str, Any] = {"supported": True}
    for field, raw_list in re.findall(r"(?:request_signing\.)?(\w+)=(\[[^\]]*\])", fragment):
        declaration[field] = _parse_declared_list(raw_list)
    assert len(declaration) > 1, f"no request_signing buckets parsed from {fragment!r}"
    return declaration


@given(parsers.re(r"the tenant declares (?P<fragment>request_signing\.\w+=\[.+)$"))
def given_request_signing_buckets(ctx: dict, fragment: str) -> None:
    """Store a ``request_signing`` declaration written as ``request_signing.<bucket>=[...]``.

    One step for every bucket-set Given in the feature rather than one per scenario:
    those Givens differ only in WHICH buckets they name and with what, and a step per
    literal sentence is the duplication the BDD guards flag.

    ``supported`` is forced true because a bucket-naming posture with ``supported: false``
    enforces nothing — every operation resolves to the ``none`` bucket — so the scenario
    would grade an inert declaration.

    The ``request_signing.`` prefix is OPTIONAL per bucket, because the feature writes it
    on the first bucket only (``request_signing.supported_for=[…] required_for=[…]``). A
    prefix-requiring pattern silently kept just the first bucket and the declaration
    reached the wire with an empty ``required_for`` — caught by the
    grades-nothing guards in the Thens below, which is what they are for.
    """
    ctx["env"].declare_signing(request_signing=_parse_request_signing_buckets(fragment))


@given(parsers.re(r"the tenant declares webhook_signing posture (?P<posture>supported=.+)$"))
def given_webhook_signing_posture(ctx: dict, posture: str) -> None:
    """Realize a ``webhook_signing`` posture as PLATFORM state, never as a declaration.

    ``webhook_signing`` is derived (``_DERIVED_BLOCKS``): ``supported`` from an active key
    this deployment can open AND a trust root it can publish, ``algorithms`` from the
    ACTIVE key row's own ``alg``, ``profile`` from the SDK tag the signer emits. So
    ``supported=true algorithms=[ed25519]`` is realized by MINTING an ed25519 key on a
    publishable host, and ``supported=false`` by leaving the tenant keyless — which is
    what makes the emitted block gradable against what the sender would actually do.

    ``legacy_hmac_fallback`` needs no realization: it describes the legacy arm's
    reachability in ``webhook_sender_factory``, which is unconditional and independent of
    our key material.
    """
    parsed = _parse_posture_fragment(posture)
    algorithms = parsed.get("algorithms") or []
    assert parsed.get("supported") is not True or algorithms, (
        f"a supported=true webhook_signing row must name the algorithm to mint a key of: {posture!r}"
    )
    ctx["env"].declare_signing(keyed_alg=algorithms[0] if parsed.get("supported") else None)


# ── Thens: the emitted request_signing block ──────────────────────────────


def _request_signing_bucket(ctx: dict, field: str) -> set[str]:
    """One emitted ``request_signing`` bucket as a set, absent -> empty."""
    value = wire_lookup(ctx, f"request_signing.{field}")
    return set() if value is WIRE_MISSING or value is None else set(value)


@then(parsers.parse("request_signing.supported should equal {expected}"))
def then_request_signing_supported(ctx: dict, expected: str) -> None:
    """The emitted ``supported`` echoes the declared one exactly."""
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    actual = wire_field(ctx, "request_signing.supported")
    assert actual is (expected.strip() == "true"), (
        f"request_signing.supported on the wire is {actual!r}, declared {expected.strip()!r}"
    )


@then(parsers.parse("request_signing.covers_content_digest should be {expected}"))
def then_covers_content_digest(ctx: dict, expected: str) -> None:
    """``covers_content_digest`` is the rule a buyer's Content-Digest is graded against.

    Two ``<expected_digest>`` shapes in the outline: the ``supported=true`` rows demand an
    EXACT ``required``, while the ``supported=false`` row also allows absence — a seller that
    verifies nothing has no digest policy to state. A PRESENT value is still only
    ``required`` there: the field's description says ``either`` and ``forbidden`` "MUST NOT
    be advertised as a 3.2 signing posture", with no exception for an unsupported one.
    """
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    expected = expected.strip()
    actual = wire_lookup(ctx, "request_signing.covers_content_digest")

    if expected.startswith("equal to"):
        wanted = _quoted_list(expected)[0]
        assert actual == wanted, f"request_signing.covers_content_digest is {actual!r}, expected {wanted!r}"
        return

    allowed = set(_quoted_list(expected))
    assert allowed, f"unparsed expected_digest column: {expected!r}"
    assert actual is WIRE_MISSING or actual in allowed, (
        f"request_signing.covers_content_digest is {actual!r}, which is neither absent nor one of {sorted(allowed)}"
    )


@then(parsers.parse("request_signing.{subset_field} should be a subset of request_signing.{superset_field}"))
def then_request_signing_bucket_subset(ctx: dict, subset_field: str, superset_field: str) -> None:
    """``x-adcp-validation.subset_of`` on the EMITTED buckets.

    Parametrized on the pair of bucket names rather than written per relation, so the
    assertion states which buckets it read.
    """
    _assert_capabilities_success(ctx)
    subset = _request_signing_bucket(ctx, subset_field)
    superset = _request_signing_bucket(ctx, superset_field)
    assert subset, f"request_signing.{subset_field} is empty, so the subset relation grades nothing"
    extra = sorted(subset - superset)
    assert not extra, (
        f"request_signing.{subset_field} names {extra}, which request_signing.{superset_field} "
        f"({sorted(superset)}) does not: an operation cannot be required without being supported"
    )


# ── Thens: the emitted webhook_signing block ──────────────────────────────


@then(parsers.parse("webhook_signing.supported should equal {expected}"))
def then_webhook_signing_supported_equals(ctx: dict, expected: str) -> None:
    """The emitted ``supported`` equals what this tenant's platform state backs.

    Distinct from ``then_webhook_signing_supported`` above, which grades the
    ``should be <equal to true | true or false>`` phrasing of the ``must_equal_when``
    outline. Same field, two different obligations: this one is an exact equality against
    the platform state the Given built, that one is a conditional invariant.

    Not an echo of a declaration — there is none. security.mdx @ v3.1.1 reserves ``false``
    for the posture of EMITTING UNSIGNED webhooks, so the value has to follow the key
    material and the trust root, which is what the Given put in place.
    """
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    actual = wire_field(ctx, "webhook_signing.supported")
    assert actual is (expected.strip() == "true"), (
        f"webhook_signing.supported on the wire is {actual!r}, expected {expected.strip()!r}"
    )


def _assert_webhook_extra(ctx: dict, block: dict, clause: str) -> None:
    """Grade ONE ``<expected_extras>`` clause against the emitted block."""
    clause = clause.strip()
    if clause.endswith("absent"):
        field = clause.rsplit(" ", 1)[0].strip()
        assert field not in block, (
            f"webhook_signing.{field} is present ({block[field]!r}) but this posture does not sign, "
            "so it names a Signature-Input header that never goes out"
        )
        return

    field, _, wanted = clause.partition(" equals ")
    field, wanted = field.strip(), wanted.strip()
    if wanted in ("true", "false"):
        expected: Any = wanted == "true"
    elif wanted.startswith("["):
        expected = bracket_list(wanted)
    else:
        expected = _quoted_list(wanted)[0]
    assert block.get(field) == expected, f"webhook_signing.{field} is {block.get(field)!r}, expected {expected!r}"


@then(parsers.parse("webhook_signing should satisfy {expected_extras}"))
def then_webhook_signing_extras(ctx: dict, expected_extras: str) -> None:
    """Grade the row's ``profile`` / ``algorithms`` / ``legacy_hmac_fallback`` expectations.

    ``profile`` MUST match the ``tag=`` the signer emits, and ``algorithms`` is the set we
    WILL sign with (derived from the ACTIVE key row, never the ALLOWED set) — so both are
    exact value comparisons. The ``supported=false`` row asserts BOTH are ABSENT: with no
    ``Signature-Input`` on the wire there is no ``tag=`` to match and no algorithm we would
    use, so declaring either would be a claim about a header we promise not to send.
    """
    _assert_capabilities_success(ctx)
    _assert_schema_valid(ctx)
    block = wire_dict(ctx, "webhook_signing")
    for clause in expected_extras.split(" and "):
        _assert_webhook_extra(ctx, block, clause)


@given(parsers.parse('the tenant declares an advertising policy described as "{description}"'))
def given_advertising_policy_described(ctx: dict, description: str) -> None:
    """Seed the tenant's advertising policy, the way an operator sets it.

    ``configure_tenant_field`` is a real write to the ``tenants`` row and to the
    in-memory overrides, so the in-process transports and the live server read the
    same seeded state -- no test-only seam, and nothing for e2e to declare
    unsupported.
    """
    ctx["env"].configure_tenant_field("advertising_policy", AdvertisingPolicyFactory(description=description))


@given("the tenant declares no advertising policy")
def given_no_advertising_policy(ctx: dict) -> None:
    """The column holds nothing. Stated rather than left to the env's default, so the
    scenario grades an absent policy instead of whatever the harness happens to seed."""
    ctx["env"].configure_tenant_field("advertising_policy", None)


@given("the tenant declares an advertising policy with no description")
def given_advertising_policy_without_description(ctx: dict) -> None:
    """A complete policy whose description is null -- the boundary between "no policy"
    and "a policy that says nothing"."""
    ctx["env"].configure_tenant_field("advertising_policy", AdvertisingPolicyFactory(description=None))


@then(parsers.parse('media_buy.portfolio.advertising_policies should equal "{expected}"'))
def then_advertising_policies_equals(ctx: dict, expected: str) -> None:
    actual = wire_field(ctx, "media_buy.portfolio.advertising_policies")
    assert actual == expected, f"advertising_policies {actual!r} != {expected!r}"


@then(parsers.parse("media_buy.execution.creative_specs.macro_resolution_capabilities should equal {expected}"))
def then_declared_macro_ceiling(ctx: dict, expected: str) -> None:
    """Grade the actual backed seller ceiling on the ordinary wire field."""
    _assert_wire_equals(ctx, "media_buy.execution.creative_specs.macro_resolution_capabilities", expected)
