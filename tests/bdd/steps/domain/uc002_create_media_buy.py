"""BDD step definitions for UC-002: Create Media Buy — account resolution scenarios.

Focuses on account resolution error paths (ext-r, ext-s, ext-t, BR-RULE-080)
and partition/boundary scenarios for account_ref.

Steps dispatch a full create_media_buy through the wire transport
(MediaBuyCreateEnv); production resolves the account at the transport boundary
and emits the outcome on the wire (#1417).

"""

from __future__ import annotations

import time
import uuid
from functools import lru_cache
from typing import Any
from unittest.mock import ANY

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._harness_db import db_session as _db_session
from tests.bdd.steps._outcome_helpers import (
    _get_response_field,
    payload_or_none,
    require_payload,
    wire_entry,
    wire_field,
)
from tests.bdd.steps.domain._unapplied_members import CREATE_PACKAGE_MEMBERS, CREATE_REQUEST_MEMBERS, OVERLAY_DIMENSIONS
from tests.bdd.steps.domain.uc002_task_query import assert_task_query_outcome, is_task_query_outcome
from tests.bdd.steps.domain.uc002_v31_request import (
    assert_governance_skipped_outcome,
    assert_sandbox_outcome,
    is_governance_skipped_outcome,
    is_sandbox_outcome,
)
from tests.bdd.steps.generic._account_resolution import ensure_tenant_principal
from tests.bdd.steps.generic._create_request import build_create_request_kwargs, pricing_option_id
from tests.factories.account import AccountFactory, AgentAccountAccessFactory
from tests.factories.mint import mint
from tests.harness.create_request import build_request_packages
from tests.helpers.account_seeding import seed_natural_key_matches

# ═══════════════════════════════════════════════════════════════════════
# GIVEN steps — request setup and account state
# ═══════════════════════════════════════════════════════════════════════


def _attach_account_to_full_request(ctx: dict) -> None:
    """Build a complete, valid create request carrying the account reference.

    Account-not-found scenarios dispatch through the full create flow
    (dispatch_mode="create") so production account resolution runs at the
    transport boundary. The request must be otherwise valid — reuse the shared
    base-request defaults and inject the account so the only failure surfaced is
    ACCOUNT_NOT_FOUND, not a missing-field ValidationError.
    """
    from tests.bdd.steps.generic.given_media_buy import _ensure_request_defaults

    kwargs = _ensure_request_defaults(ctx)
    kwargs["account"] = ctx["account_ref"]
    ctx["dispatch_mode"] = "create"


def _attach_raw_account_shape(ctx: dict, account_value: Any | None) -> None:
    """Build a complete, valid create request carrying a MALFORMED account SHAPE.

    Schema-shape cases (account field absent, or a oneOf-both dict carrying both
    account_id AND brand+operator) cannot be expressed as a typed
    ``CreateMediaBuyRequest`` — Pydantic rejects them at construction in test
    code, so they could never reach the production transport boundary that way.
    Instead we stash the raw flat kwargs (``request_kwargs`` minus a typed
    account, plus the raw ``account_value`` verbatim) and dispatch them as a RAW
    body (``dispatch_mode="create_raw"``). Production's route + Pydantic then
    builds the request and rejects it: an ABSENT account is INVALID_REQUEST naming
    ``account`` (create-media-buy-request.json /required lists it — this used to say
    "account omitted is valid, account is optional", which was the deviation
    salesagent-prkv.68 removed), and the oneOf-both shape is a VALIDATION_ERROR.
    """
    from tests.bdd.steps.generic.given_media_buy import _ensure_request_defaults
    from tests.harness.media_buy_create import OMIT_ACCOUNT

    kwargs = _ensure_request_defaults(ctx)
    # The SENTINEL, not a pop: the harness defaults a seeded account into any request that
    # does not name one, so popping would hand this scenario an account and it would stop
    # grading the absence it exists for.
    kwargs["account"] = OMIT_ACCOUNT if account_value is None else account_value
    ctx["dispatch_mode"] = "create_raw"


@given(parsers.parse('a valid create_media_buy request with account_id "{account_id}"'))
@given(parsers.parse('a valid create_media_buy request with account "{account_id}"'))
def given_request_with_account_id(ctx: dict, account_id: str) -> None:
    """Set up a full create_media_buy request referencing an explicit account_id.

    The short form ("with account") used to be a separate step that stashed the reference
    and built NO request, so a scenario whose When dispatches ``request_kwargs`` sent an
    empty body and was answered INVALID_REQUEST before reaching anything it grades
    (@T-UC-002-v31-submitted-envelope-shape on the box). Both sentences mean one request.
    """
    from adcp.types import AccountReferenceById

    ctx["account_ref"] = AccountReferenceById(account_id=account_id)
    ctx["request_account_id"] = account_id
    _attach_account_to_full_request(ctx)


@given(parsers.parse('a valid create_media_buy request with account natural key brand "{brand}" operator "{operator}"'))
def given_request_with_natural_key(ctx: dict, brand: str, operator: str) -> None:
    """Set up a create_media_buy request referencing a natural key (brand + operator)."""
    from adcp.types import AccountReferenceByNaturalKey, BrandReference

    ctx["account_ref"] = AccountReferenceByNaturalKey(brand=BrandReference(domain=brand), operator=operator)
    ctx["request_brand"] = brand
    ctx["request_operator"] = operator
    _attach_account_to_full_request(ctx)


@given("a create_media_buy request without account field")
def given_request_without_account(ctx: dict) -> None:
    """Set up an otherwise complete create_media_buy request with no account field.

    The complete request is what makes the refusal the missing-account one: setting only
    ``account_ref`` sent no brand, dates or packages, and the harness defaulted an account
    in, so the INVALID_REQUEST it drew named some other field.
    """
    ctx["account_ref"] = None
    _attach_raw_account_shape(ctx, None)


@given("a valid create_media_buy request with creative assignments")
def given_request_with_creative_assignments(ctx: dict) -> None:
    """Set up a create_media_buy request with creative assignments (account is implicit)."""
    ctx.setdefault("account_ref", None)


@given("a valid create_media_buy request")
def given_valid_request(ctx: dict) -> None:
    """Set up a generic valid create_media_buy request (account populated separately).

    Populates ctx['request_kwargs'] with the shared valid defaults so the step
    text's claim ("a VALID request") holds for full-create dispatch — without
    this, dispatch fails request validation before ever reaching the gate the
    scenario targets (e.g. the transport auth gates, #1417).
    """
    from tests.bdd.steps.generic.given_media_buy import _ensure_request_defaults

    ctx.setdefault("account_ref", None)
    _ensure_request_defaults(ctx)


@given("the account_id does not exist in the seller's account store")
def given_account_id_not_found(ctx: dict) -> None:
    """Precondition: the referenced account is absent from the store.

    No account row is seeded for this account_ref, so the full create dispatch
    surfaces ACCOUNT_NOT_FOUND when production resolves the account at the
    transport boundary. Assert the request carries the account reference so the
    resolution path is actually exercised (a prior version built a partial
    request via call_impl and crashed with a ValidationError — see #1417).
    """
    assert ctx.get("account_ref") is not None, "account_ref must be set by the request Given step"
    assert ctx.get("request_kwargs", {}).get("account") is not None, (
        "request_kwargs must carry the account reference for the create dispatch"
    )


@given("no account matches the brand + operator combination")
def given_natural_key_not_found(ctx: dict) -> None:
    """Precondition: no account matches the natural key (none seeded).

    The full create dispatch surfaces ACCOUNT_NOT_FOUND when production resolves
    the brand+operator natural key. Assert the request carries the account
    reference so the resolution path is exercised (see #1417).
    """
    assert ctx.get("account_ref") is not None, "account_ref must be set by the request Given step"
    assert ctx.get("request_kwargs", {}).get("account") is not None, (
        "request_kwargs must carry the account reference for the create dispatch"
    )


@given(parsers.parse('the account "{account_id}" exists but requires setup (billing not configured)'))
def given_account_needs_setup(ctx: dict, account_id: str) -> None:
    """Create account with pending_approval status (setup not complete)."""
    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant, principal = ctx["tenant"], ctx["principal"]
    account = AccountFactory(
        tenant=tenant,
        account_id=account_id,
        status="pending_approval",
        brand={"domain": "setup-needed.com"},
        operator="setup-needed.com",
    )
    AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)


@given(parsers.parse("the natural key matches {count:d} accounts"))
def given_multiple_matches(ctx: dict, count: int) -> None:
    """Create multiple accounts matching the same natural key."""
    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant = ctx["tenant"]
    principal = ctx["principal"]

    brand = ctx.get("request_brand", "multi-brand.com")
    operator = ctx.get("request_operator", "agency.com")

    seed_natural_key_matches(
        tenant,
        count=count,
        brand_domain=brand,
        operator=operator,
        owner_for_index=lambda _i: principal,
        account_id_prefix="acc-multi",
    )


@given(parsers.parse("the natural key matches {total:d} accounts but the agent can access {accessible:d}"))
def given_natural_key_partial_access(ctx: dict, total: int, accessible: int) -> None:
    """Create ``total`` active accounts matching the request natural key, granting the
    requesting agent access to only ``accessible`` of them (the rest are accessible to a
    different agent). Exercises access-scoped natural-key ambiguity (#1417):
    the inaccessible matches must not drive ambiguity nor leak into the disclosed count.
    """
    from tests.factories.principal import PrincipalFactory

    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant = ctx["tenant"]
    principal = ctx["principal"]

    brand = ctx.get("request_brand", "multi-brand.com")
    operator = ctx.get("request_operator", "agency.com")
    other_principal = PrincipalFactory(tenant=tenant)

    accounts = seed_natural_key_matches(
        tenant,
        count=total,
        brand_domain=brand,
        operator=operator,
        owner_for_index=lambda i: principal if i < accessible else other_principal,
        account_id_prefix="acc-scope",
    )
    accessible_ids: list[str] = [a.account_id for a in accounts[:accessible]]
    # Record the accessible account id(s) so a Then step can pin the resolved
    # account to the one the agent can actually access (#1417).
    ctx["accessible_account_ids"] = accessible_ids


@given("the Buyer Agent's token resolves no principal")
def given_unauthenticated_principal(ctx: dict) -> None:
    """Present no token while still addressing the tenant.

    This is the exact shape an unauthenticated caller presents: the tenant resolves
    from the request's tenant header and no principal resolves from the absent token.
    The real resolver answers it on every wire transport alike. See #1417.
    """
    ctx["credential"] = ctx["env"].credential(token=None)


@given(parsers.parse('the account "{account_id}" exists and is active'))
def given_account_exists_active(ctx: dict, account_id: str) -> None:
    """Create an active account with agent access."""
    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant = ctx["tenant"]
    principal = ctx["principal"]

    account = AccountFactory(
        tenant=tenant,
        account_id=account_id,
        status="active",
        brand={"domain": f"{account_id}.com"},
        operator=f"{account_id}.com",
    )
    AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)


@given("the account exists and is active")
def given_account_active(ctx: dict) -> None:
    """Create an active account for the current request context."""
    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant = ctx["tenant"]
    principal = ctx["principal"]

    account_id = ctx.get("request_account_id", "acc-001")
    account = AccountFactory(
        tenant=tenant,
        account_id=account_id,
        status="active",
        brand={"domain": f"{account_id}.com"},
        operator=f"{account_id}.com",
    )
    AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)


@given(parsers.parse("a create_media_buy request with account configuration {partition}"))
def given_request_with_partition(ctx: dict, partition: str) -> None:
    """Set up request based on partition name (for Scenario Outline tables)."""
    from adcp.types import AccountReferenceById, AccountReferenceByNaturalKey, BrandReference

    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant = ctx["tenant"]
    principal = ctx["principal"]

    if partition == "explicit_account_id":
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-explicit",
            status="active",
            brand={"domain": "explicit.com"},
            operator="explicit.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-explicit")

    elif partition == "natural_key_unambiguous":
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-natkey",
            status="active",
            brand={"domain": "natkey.com"},
            operator="natkey.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="natkey.com"), operator="natkey.com"
        )

    elif partition == "missing_account":
        # Schema-shape case: dispatch the create with NO account field at all.
        # account is REQUIRED on CreateMediaBuyRequest (create-media-buy-request.json
        # /required), so production refuses it with INVALID_REQUEST naming account.
        # This said the opposite, citing a #1417 empirical trace: production DID accept it,
        # and the scenario was reconciled to that rather than to the spec. The deviation is
        # gone (salesagent-prkv.68), so the scenario grades the refusal again.
        _attach_raw_account_shape(ctx, None)
        return

    elif partition == "invalid_oneOf_both":
        # Schema-shape case: dispatch a raw account carrying BOTH account_id AND
        # brand+operator. Pydantic's AccountReference oneOf rejects it at the
        # transport boundary → VALIDATION_ERROR on the wire.
        _attach_raw_account_shape(ctx, {"account_id": "acc_001", "brand": {"domain": "x.com"}, "operator": "x.com"})
        return

    elif partition == "explicit_not_found":
        ctx["account_ref"] = AccountReferenceById(account_id="acc-not-found")

    elif partition == "natural_key_not_found":
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="unknown.com"), operator="unknown.com"
        )

    elif partition == "natural_key_ambiguous":
        # The requesting agent is granted access to all three so the ambiguity is
        # genuine FOR THIS AGENT — natural-key resolution is access-scoped (#1417).
        seed_natural_key_matches(
            tenant,
            count=3,
            brand_domain="ambiguous.com",
            operator="ambiguous.com",
            owner_for_index=lambda _i: principal,
            account_id_prefix="acc-amb",
        )
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="ambiguous.com"), operator="ambiguous.com"
        )

    elif partition == "account_setup_required":
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-setup",
            status="pending_approval",
            brand={"domain": "setup.com"},
            operator="setup.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-setup")

    elif partition == "account_payment_required":
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-payment",
            status="payment_required",
            brand={"domain": "payment.com"},
            operator="payment.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-payment")

    elif partition == "account_suspended":
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-suspended",
            status="suspended",
            brand={"domain": "suspended.com"},
            operator="suspended.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-suspended")

    elif partition == "natural_key_sandbox":
        # v3.1: sandbox natural-key resolution — an active sandbox account is
        # matched by brand+operator+sandbox=true (Account.sandbox column,
        # AccountRepository.get_by_natural_key(sandbox=...)).
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-sandbox",
            status="active",
            brand={"domain": "sandbox.com"},
            operator="sandbox.com",
            sandbox=True,
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="sandbox.com"), operator="sandbox.com", sandbox=True
        )

    else:
        raise ValueError(f"Unknown account partition: {partition}")

    # Valid-shape cases (resolution succeeds OR resolution fails with an account
    # error): dispatch a full, valid create_media_buy carrying the typed account
    # reference so production resolves it at the transport boundary and emits the
    # outcome on the wire.
    _attach_account_to_full_request(ctx)


@given(parsers.parse("a create_media_buy request with account: {config}"))
def given_request_with_boundary_config(ctx: dict, config: str) -> None:
    """Set up request based on boundary config string."""
    from adcp.types import AccountReferenceById, AccountReferenceByNaturalKey, BrandReference

    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    tenant = ctx["tenant"]
    principal = ctx["principal"]

    if config.startswith("acc-") and "active" in config:
        account_id = config.split()[0]
        account = AccountFactory(
            tenant=tenant,
            account_id=account_id,
            status="active",
            brand={"domain": f"{account_id}.com"},
            operator=f"{account_id}.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id=account_id)

    elif config.startswith("acc-") and "not-found" in config:
        account_id = config.split()[0]
        ctx["account_ref"] = AccountReferenceById(account_id=account_id)

    elif config.startswith("brand+op") and "single match" in config:
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-brand-single",
            status="active",
            brand={"domain": "single.com"},
            operator="single.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="single.com"), operator="single.com"
        )

    elif config.startswith("brand+op") and "no match" in config:
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="nomatch.com"), operator="nomatch.com"
        )

    elif config.startswith("brand+op") and "multi match" in config:
        # Access-scoped ambiguity (#1417): the agent is granted access to both,
        # so the two matches are genuinely ambiguous for it.
        seed_natural_key_matches(
            tenant,
            count=2,
            brand_domain="multi.com",
            operator="multi.com",
            owner_for_index=lambda _i: principal,
            account_id_prefix="acc-multi",
        )
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="multi.com"), operator="multi.com"
        )

    elif "setup-needed" in config:
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-setup",
            status="pending_approval",
            brand={"domain": "setup.com"},
            operator="setup.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-setup")

    elif "payment-due" in config:
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-payment",
            status="payment_required",
            brand={"domain": "payment.com"},
            operator="payment.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-payment")

    elif "suspended" in config:
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-suspended",
            status="suspended",
            brand={"domain": "suspended.com"},
            operator="suspended.com",
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceById(account_id="acc-suspended")

    elif "no account" in config:
        # Schema-shape case: account field omitted entirely. account is REQUIRED on
        # CreateMediaBuyRequest, so production refuses it — see the missing_account
        # partition above for why this comment used to claim the opposite.
        _attach_raw_account_shape(ctx, None)
        return

    elif "both fields" in config:
        # Schema-shape case: raw account with BOTH account_id and brand+operator.
        # Pydantic oneOf rejects at the boundary → VALIDATION_ERROR on the wire.
        _attach_raw_account_shape(ctx, {"account_id": "acc_001", "brand": {"domain": "x.com"}, "operator": "x.com"})
        return

    elif config.startswith("brand+op") and "sandbox" in config:
        # v3.1: sandbox natural-key resolution — an active sandbox account is
        # matched by brand+operator+sandbox=true.
        account = AccountFactory(
            tenant=tenant,
            account_id="acc-brand-sandbox",
            status="active",
            brand={"domain": "sandboxbo.com"},
            operator="sandboxbo.com",
            sandbox=True,
        )
        AgentAccountAccessFactory(tenant_id=tenant.tenant_id, principal=principal, account=account)
        ctx["account_ref"] = AccountReferenceByNaturalKey(
            brand=BrandReference(domain="sandboxbo.com"), operator="sandboxbo.com", sandbox=True
        )

    else:
        raise ValueError(f"Unknown boundary config: {config}")

    # Valid-shape cases: dispatch a full, valid create_media_buy carrying the
    # typed account reference so production resolves it on the wire.
    _attach_account_to_full_request(ctx)


# ═══════════════════════════════════════════════════════════════════════
# GIVEN steps — malformed-package error scenarios (#1417)
#
# Each step mutates the first package of the shared create request to introduce
# the malformed condition the scenario describes, then routes the request
# through the RAW wire dispatch (dispatch_mode="create_raw") so the malformed
# body reaches production's real Pydantic + business-logic boundary. The
# scenarios are all CURRENT production gaps (the fields are accepted by
# PackageRequest's extra="allow" but never validated, or the dead-code
# validator is never called) and carry strict xfail markers in conftest; these
# steps make them wire-ready so each flips to a real pass the moment production
# implements the validation. See the gh8p.13 production-gap beads.
# ═══════════════════════════════════════════════════════════════════════


def _first_package(ctx: dict) -> dict:
    """Return the first package dict of the shared create request (raw-dispatched)."""
    from tests.bdd.steps.generic.given_media_buy import _ensure_request_defaults

    kwargs = _ensure_request_defaults(ctx)
    packages = kwargs.get("packages")
    assert packages, "request has no packages to mutate"
    ctx["dispatch_mode"] = "create_raw"
    return packages[0]


@given(parsers.parse('a package has optimization_goal with kind "metric" and metric "{metric}" not in supported set'))
def given_package_optimization_unsupported_metric(ctx: dict, metric: str) -> None:
    """Attach the metric-kind optimization goal the sentence names, on a product declaring none.

    The goal is the one the partition outline's ``unsupported_metric`` row sends, built by
    the same helpers. It used to be ``{"metric": metric, "weight": 1.0}``: no ``kind``, which
    core/optimization-goal.json requires as the discriminator, and a ``weight`` it does not
    declare. The INVALID_REQUEST that malformed goal earned was a schema refusal of the
    fixture, not an answer about the metric. No seeded product declares
    ``metric_optimization``, so the metric is outside every supported set and the pin owes
    TERMS_REJECTED (optimization-reporting.mdx, "Required coherence between layers", rule 1).
    Production accepts the goal today: prebid/salesagent#2479.
    """
    from tests.bdd.steps.generic.given_media_buy import _metric_goal, _set_optimization_goals

    _set_optimization_goals(ctx, [_metric_goal(metric)])


@given(parsers.parse('a package has optimization_goal with kind "event" and unregistered event_source_id'))
def given_package_optimization_unregistered_event(ctx: dict) -> None:
    """Attach an optimization_goal referencing an unregistered event_source_id.

    Production gap: no event_source validation exists (ext-u-event wants a
    'not registered' error + sync_event_sources suggestion).
    """
    pkg = _first_package(ctx)
    pkg["optimization_goals"] = [{"event_source_id": "evt-unregistered", "weight": 1.0}]


@given(parsers.parse('a package format_id is a plain string "{format_id}" instead of a FormatId object'))
def given_package_format_id_plain_string(ctx: dict, format_id: str) -> None:
    """Set a package format_id to a bare string instead of a FormatId object.

    Production behaviour: Pydantic rejects the plain string with a generic
    VALIDATION_ERROR ('Input should be a valid dictionary or instance of
    FormatReferenceStructuredObject'). ext-h wants the message to name
    'FormatId' with a suggestion (the structured validator is dead code).
    """
    pkg = _first_package(ctx)
    pkg["format_ids"] = [format_id]


@given(parsers.parse("a package format_id references an unregistered agent_url"))
def given_package_format_id_unregistered_agent(ctx: dict) -> None:
    """Set a well-formed FormatId whose agent_url is not a registered creative agent.

    The seeded product declares only legacy ``format_ids`` at the reference agent, so
    this reference satisfies none of them and the package selector gate refuses it
    UNSUPPORTED_FEATURE (``media-buy/package-request.json`` @ 3.2.7, "Format selector
    contract (normative)").
    """
    pkg = _first_package(ctx)
    pkg["format_ids"] = [{"agent_url": "https://unregistered-agent.example.com", "id": "banner_300x250"}]


@given("a package requests a valid format followed by an unknown format on the registered default agent")
def given_package_unknown_format(ctx: dict) -> None:
    """A served format the product declares, then an id the reference agent does not serve."""
    from tests.factories import FormatIdFactory

    pkg = _first_package(ctx)
    pkg["format_ids"] = [
        FormatIdFactory(agent_url="https://creative.adcontextprotocol.org", id=format_id).model_dump(mode="json")
        for format_id in ("display_300x250_image", "missing-format-1933")
    ]


@given(parsers.parse('the package requests format "{format_id}" from "{agent_url}" supported by its product'))
def given_package_known_format(ctx: dict, format_id: str, agent_url: str) -> None:
    """The package names one reference, and the product declares exactly that reference."""
    from tests.factories import FormatIdFactory

    pkg = _first_package(ctx)
    pkg["format_ids"] = [FormatIdFactory(agent_url=agent_url, id=format_id).model_dump(mode="json")]
    ctx["env"].set_product_format_ids(ctx["default_product"].product_id, pkg["format_ids"])


@given(parsers.parse('the request sets its "{member}" member'))
def given_request_sets_member(ctx: dict, member: str) -> None:
    """Set a valid value of a top-level field this seller does not apply."""
    _first_package(ctx)
    ctx["request_kwargs"][member] = CREATE_REQUEST_MEMBERS[member]


@given(parsers.parse('the request names the media buy "{name}"'))
def given_request_names_buy(ctx: dict, name: str) -> None:
    """The display label the buyer chose."""
    _first_package(ctx)
    ctx["request_kwargs"]["name"] = name


@then(parsers.parse('the created media buy\'s name on the wire is "{name}"'))
@then(parsers.parse('the updated media buy\'s name on the wire is "{name}"'))
def then_created_buy_name(ctx: dict, name: str) -> None:
    """The create or update success response carries the stored label."""
    assert wire_field(ctx, "name") == name


@then(parsers.parse('the read media buy\'s name on the wire is "{name}"'))
def then_read_buy_name(ctx: dict, name: str) -> None:
    """The get_media_buys read echoes the label unchanged."""
    assert wire_field(ctx, "media_buys")[0]["name"] == name


@then("the read media buy carries no name on the wire")
def then_read_buy_no_name(ctx: dict) -> None:
    """A buy the buyer did not name reports none, rather than a generated order name."""
    assert "name" not in wire_field(ctx, "media_buys")[0]


@given("the request asks for a seller-optimized budget allocation")
def given_request_seller_optimized(ctx: dict) -> None:
    """The shape the seller_optimized_budget storyboard sends: a shared total and goals."""
    _first_package(ctx)
    ctx["request_kwargs"]["total_budget"] = {"amount": _first_package(ctx)["budget"], "currency": "USD"}
    ctx["request_kwargs"]["budget_allocation"] = {
        "mode": "seller_optimized",
        "optimization_goals": [{"kind": "metric", "metric": "clicks", "priority": 1}],
    }


@given("the request asks for a fixed budget allocation")
def given_request_fixed_allocation(ctx: dict) -> None:
    """Fixed is what omitting the field means, so sending it asks for what the seller does."""
    _first_package(ctx)
    ctx["request_kwargs"]["budget_allocation"] = {"mode": "fixed"}


@given(parsers.parse('the package sets its "{member}" member'))
def given_package_sets_member(ctx: dict, member: str) -> None:
    """Set a valid value of a package field this seller does not apply."""
    _first_package(ctx)[member] = CREATE_PACKAGE_MEMBERS[member]


@given(parsers.parse('the package overlay sets its "{dimension}" dimension'))
def given_package_overlay_dimension(ctx: dict, dimension: str) -> None:
    """Set a valid value of one overlay dimension."""
    _first_package(ctx)["targeting_overlay"] = {dimension: OVERLAY_DIMENSIONS[dimension]}


@given("the package carries both bidding and bid_price")
def given_package_ambiguous_bidding(ctx: dict) -> None:
    """The pair the pin's root ``not`` forbids."""
    package = _first_package(ctx)
    package["bidding"] = {"automatic": True}
    package["bid_price"] = 6.0


@then("the buyer is refused AMBIGUOUS_BIDDING_POLICY naming the package itself")
def then_refused_ambiguous_bidding(ctx: dict) -> None:
    """Neither member alone is at fault, so ``field`` is the package object."""
    ctx["result"].assert_wire_error("AMBIGUOUS_BIDDING_POLICY", field="packages[0]")


@given("the package proposes performance standards")
def given_package_performance_standards(ctx: dict) -> None:
    """One well-formed proposed standard (core/performance-standard.json)."""
    _first_package(ctx)["performance_standards"] = [
        {"metric": "viewability", "threshold": 0.7, "vendor": {"domain": "verifier.example"}}
    ]


@then(parsers.re(r'the buyer is refused (?P<code>[A-Z_]+) naming the request member "(?P<member>[\w.]+)"'))
def then_refused_naming_request_member(ctx: dict, code: str, member: str) -> None:
    """The code, its pinned recovery and the field, on the wire."""
    ctx["result"].assert_wire_error(code, field=member)


@then(parsers.re(r'the buyer is refused (?P<code>[A-Z_]+) naming the package member "(?P<member>[\w.]+)"'))
def then_refused_naming_package_member(ctx: dict, code: str, member: str) -> None:
    """The code, its pinned recovery and the indexed field, on the wire."""
    ctx["result"].assert_wire_error(code, field=f"packages[0].{member}")


@then("the format selection creates a completed media buy")
def then_format_selection_creates_buy(ctx: dict) -> None:
    assert wire_field(ctx, "status") == "completed"
    media_buy_id = wire_field(ctx, "media_buy_id")
    assert isinstance(media_buy_id, str) and media_buy_id
    assert len(wire_field(ctx, "packages")) == 1


@given(parsers.parse('a package has two catalogs both with type "{catalog_type}"'))
def given_package_duplicate_catalog_types(ctx: dict, catalog_type: str) -> None:
    """Attach two catalogs of the same type to one package.

    Production gap: create_media_buy never reads request catalogs; the duplicate
    type is silently accepted (ext-v wants INVALID_REQUEST 'duplicate catalog type').
    """
    pkg = _first_package(ctx)
    pkg["catalogs"] = [
        {"type": catalog_type, "ids": ["cat-a"]},
        {"type": catalog_type, "ids": ["cat-b"]},
    ]


@given(parsers.parse('a package references catalog_id "{catalog_id}" not found in synced catalogs'))
def given_package_catalog_not_found(ctx: dict, catalog_id: str) -> None:
    """Reference a catalog_id that was never synced for the tenant.

    Production gap: no catalog_id existence validation (ext-v-notfound wants
    INVALID_REQUEST 'not found' + sync_catalogs suggestion).
    """
    pkg = _first_package(ctx)
    pkg["catalogs"] = [{"type": "product", "ids": [catalog_id]}]


@given(parsers.parse("the request uses a natural-key account reference with brand and operator and sandbox true"))
def given_request_natural_key_sandbox(ctx: dict) -> None:
    """Attach a natural-key (brand+operator+sandbox:true) account reference.

    BR-RULE-209 INV-8 wants this to resolve to a sandbox account WITHOUT prior
    sync_accounts provisioning and echo sandbox=true on the response.

    Production gap: _resolve_by_natural_key (account_helpers.py:110) requires the
    account to already exist (raises ACCOUNT_NOT_FOUND otherwise — there is no
    sandbox auto-provisioning), and CreateMediaBuyResult exposes no ``sandbox``
    field. So with no prior provisioning the create fails ACCOUNT_NOT_FOUND and
    the sandbox echo cannot be asserted. Wire-ready: dispatch a full create
    carrying the natural-key reference so production resolves it at the boundary.
    """
    from adcp.types import AccountReferenceByNaturalKey, BrandReference

    ctx["account_ref"] = AccountReferenceByNaturalKey(
        brand=BrandReference(domain="sandbox-brand.com"),
        operator="sandbox-brand.com",
        sandbox=True,
    )
    _attach_account_to_full_request(ctx)


# ═══════════════════════════════════════════════════════════════════════
# WHEN steps — send request
# ═══════════════════════════════════════════════════════════════════════


@when("the Buyer Agent sends the create_media_buy request")
@when("the Buyer Agent sends create_media_buy with the unworkable measurement_terms")
def when_send_create_media_buy(ctx: dict) -> None:
    """Send the create_media_buy request and record how long the answer took.

    ``ctx["create_response_seconds"]`` is the wall time from dispatch to the recorded
    result, on the scenario's transport; NFR-004 grades it.
    """
    started = time.perf_counter()
    _send_create_media_buy(ctx)
    ctx["create_response_seconds"] = time.perf_counter() - started


def _send_create_media_buy(ctx: dict) -> None:
    """Send the create_media_buy request and capture the result or error.

    Four dispatch modes share this step text — every one routes a full
    ``create_media_buy`` through the parametrized wire transport (a2a/mcp/rest):

    - v3.1 idempotency scenarios (``ctx["idempotency_create"]``) dispatch flat
      ``request_kwargs`` so the production idempotency replay path runs end-to-end.
    - Manual-approval scenarios (``ctx["uc002_full_create"]``, PR #1567) dispatch
      the harness-seeded base request with a fresh idempotency key, carrying the
      Given-step account reference, so the submitted-envelope path runs end-to-end.
    - ``dispatch_mode == "create"`` builds a typed ``CreateMediaBuyRequest`` from
      ctx["request_kwargs"] (carrying a typed ``account`` for account-resolution
      and budget/pricing scenarios) and dispatches it. Production resolves the
      account at the transport boundary and emits the outcome on the wire.
    - ``dispatch_mode == "create_raw"`` dispatches ctx["request_kwargs"] as a RAW
      flat body (no typed construction) so a malformed account SHAPE (absent
      field, or a oneOf-both dict) reaches the production Pydantic boundary, which
      either accepts it (account is optional) or rejects it on the wire.
    """
    if ctx.get("idempotency_create"):
        from tests.bdd.steps.generic._dispatch import dispatch_request

        dispatch_request(ctx, **ctx["request_kwargs"])
        return

    if ctx.get("uc002_full_create"):
        # Manual-approval wiring (PR #1567 round-2 item 2): dispatch a FULL create
        # through the parametrized transport against the harness-seeded
        # product, carrying the Given-step account reference so boundary
        # account resolution runs too.
        from tests.bdd.steps.generic._dispatch import dispatch_request

        kwargs = _build_idempotency_request_kwargs(ctx)
        kwargs["idempotency_key"] = mint(f"uc002-manual-{uuid.uuid4().hex}")
        account_ref = ctx.get("account_ref")
        if account_ref is not None:
            kwargs["account"] = account_ref.model_dump(mode="json", exclude_none=True)
        dispatch_request(ctx, **kwargs)
        return

    if ctx.get("dispatch_mode") == "create_raw":
        _dispatch_raw_create(ctx)
    else:
        _dispatch_full_create(ctx)


def _dispatch_full_create(ctx: dict) -> None:
    """Build a typed CreateMediaBuyRequest from ctx['request_kwargs'] and dispatch."""

    from tests.bdd.steps.generic._dispatch import dispatch_request

    # Dispatch the RAW flat bag; the TRANSPORT validates. Constructing the request here and
    # catching its ValidationError meant a schema-invalid payload never crossed a transport:
    # the scenario then graded the harness's own exception -- keys ['code','message'], no
    # suggestion -- rather than the wire envelope production emits. A test routed that way
    # cannot fail when the server stops rejecting the payload, because it never asked one.
    kwargs = ctx.get("request_kwargs", {})

    # No-auth scenarios (#1417) stash a token-less credential so the resolver's refusal
    # is exercised on the wire. dispatch_request reads ctx["credential"] itself.
    dispatch_request(ctx, **kwargs)


def _dispatch_raw_create(ctx: dict) -> None:
    """Dispatch ctx['request_kwargs'] as a RAW flat body (no typed construction).

    Schema-shape cases carry a malformed ``account`` shape that a typed
    ``CreateMediaBuyRequest`` would reject in test code before reaching the wire.
    Dispatching the flat kwargs sends them through the real route + production
    Pydantic, so the boundary itself accepts or rejects the shape.
    """
    from tests.bdd.steps.generic._dispatch import dispatch_request

    dispatch_request(ctx, **ctx.get("request_kwargs", {}))


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — account-specific assertions
# ═══════════════════════════════════════════════════════════════════════


@then(parsers.parse('the error should include "details" with setup instructions'))
def then_error_has_setup_details(ctx: dict) -> None:
    """Assert the WIRE error object carries setup instructions in details.

    Reads errors[0].details from the envelope the buyer received rather than a
    reconstructed exception (salesagent-3dawm.18).
    """
    result = ctx["result"]
    error_object = result.wire_error_object()
    assert error_object is not None, (
        "expected a wire rejection carrying setup details, but no wire error envelope was captured"
    )
    details = error_object.get("details")
    assert details, f"Expected details on the wire error object: {error_object}"
    details_str = str(details).lower()
    assert "setup" in details_str or "billing" in details_str or "configure" in details_str, (
        f"Expected setup instructions in details: {details}"
    )


@then(parsers.parse("the result should be {outcome}"))
def then_result_should_be(ctx: dict, outcome: str) -> None:
    """Assert outcome of a partition/boundary scenario.

    Branches by outcome family and asserts the appropriate production behavior:
    - Account resolution: resolved_account_id matches request
    - Validation passes/skips: request proceeded past the named validation stage
    - Workflow outcomes: correct approval path was taken
    - Persistence outcomes: DB state matches the expected persistence behavior
    - Task list outcomes: graded by uc002_task_query against the seeded tasks
    - Error outcomes: AdCPSalesAgentError with matching code and recovery; an error row
      ending "no records persisted" also proves the rejected update stored nothing
    - Update outcomes (UC-003): graded by ``uc003_update_media_buy.assert_update_outcome``
    - Unknown: raises ValueError so unmapped rows are caught immediately
    """
    from tests.bdd.steps.domain.uc003_update_media_buy import (
        assert_update_not_persisted,
        assert_update_outcome,
        is_update_outcome,
    )

    if outcome == "success":
        # Bare success outcome (e.g. UC-003 targeting-overlay "Valid partitions"):
        # the operation proceeded without error and produced a response.
        assert "error" not in ctx, f"Expected success but got error: {ctx.get('error')}"
        assert payload_or_none(ctx) is not None, "Expected a response for success outcome but ctx['response'] is None"
    elif outcome.startswith("account resolution succeeds"):
        _assert_account_resolution_succeeds(ctx)
    elif is_sandbox_outcome(outcome):
        assert_sandbox_outcome(ctx, outcome)
    elif is_governance_skipped_outcome(outcome):
        assert_governance_skipped_outcome(ctx)
    elif outcome.startswith("error"):
        _assert_error_outcome(ctx, outcome)
        if outcome.endswith("no records persisted"):
            assert_update_not_persisted(ctx)
    elif is_update_outcome(outcome):
        assert_update_outcome(ctx, outcome)
    elif _is_pipeline_routing_outcome(outcome):
        _assert_pipeline_routing(ctx, outcome)
    elif _is_validation_pass_outcome(outcome):
        _assert_validation_pass(ctx, outcome)
    elif _is_workflow_outcome(outcome):
        _assert_workflow_outcome(ctx, outcome)
    elif _is_persistence_outcome(outcome):
        _assert_persistence_outcome(ctx, outcome)
    elif is_task_query_outcome(outcome):
        assert_task_query_outcome(ctx, outcome)
    else:
        raise ValueError(f"Unknown outcome: {outcome!r}")


@then("the resolved account is the one the agent can access")
def then_resolved_account_is_accessible(ctx: dict) -> None:
    """Pin the resolved account to the accessible one (#1417).

    A bare 'success' assertion proves the create did not error, but not that the
    ACCESS-SCOPED resolution actually returned the account the agent can access
    (rather than, say, an inaccessible sibling matching the same natural key).
    The created MediaBuy persists identity.account_id, so assert its account_id
    equals the single accessible account seeded by given_natural_key_partial_access.
    """
    from src.core.database.repositories.media_buy import MediaBuyRepository

    accessible = ctx.get("accessible_account_ids")
    assert accessible, "given_natural_key_partial_access must record ctx['accessible_account_ids']"

    resp = require_payload(ctx)
    media_buy_id = _get_response_field(resp, "media_buy_id")
    assert media_buy_id, f"Expected a media_buy_id in the create response, got: {resp!r}"

    env = ctx["env"]
    tenant = ctx["tenant"]
    env._commit_factory_data()
    mb = MediaBuyRepository(env._session, tenant.tenant_id).get_by_id(media_buy_id)
    assert mb is not None, f"Media buy {media_buy_id!r} not found in DB"
    assert mb.account_id == accessible[0], (
        f"Access-scoped resolution should return the accessible account {accessible[0]!r}, "
        f"but the created media buy resolved to account_id={mb.account_id!r}"
    )


def _assert_account_resolution_succeeds(ctx: dict) -> None:
    """Assert the create_media_buy succeeded — proving production resolved the account.

    Account resolution now runs inside a full create_media_buy on the wire
    (#1417): a successful create proves the account reference resolved
    at the transport boundary, because an unresolved/invalid account would have
    raised before the buy was created. Assert the wire success response carries a
    ``media_buy_id`` rather than inspecting a bare resolved-account string (which
    no longer exists on this path).
    """
    assert "error" not in ctx, f"Expected account resolution to succeed but got error: {ctx.get('error')}"
    resp = require_payload(ctx)

    from tests.bdd.steps._outcome_helpers import _get_response_field

    media_buy_id = _get_response_field(resp, "media_buy_id")
    assert media_buy_id, (
        f"Expected the create to succeed with a media_buy_id (account resolved), got response: {resp!r}"
    )


# -- Outcome family classifiers -----------------------------------------------


def _is_pipeline_routing_outcome(outcome: str) -> bool:
    """Check if outcome is a pipeline routing result (UC-001 buying_mode)."""
    return outcome.startswith("request proceeds to") or outcome.startswith("request defaults to")


def _is_validation_pass_outcome(outcome: str) -> bool:
    """Check if outcome is a validation-pass or validation-skipped result."""
    _VALIDATION_SUFFIXES = (
        "validation passes",
        "check skipped",
        "passes",
        "time resolves to now",
        "time accepted",
        "time treated as UTC",
    )
    return any(outcome.endswith(suffix) for suffix in _VALIDATION_SUFFIXES)


def _is_workflow_outcome(outcome: str) -> bool:
    """Check if outcome is a workflow path result."""
    return outcome in ("auto-approved path taken", "manual approval required")


def _is_persistence_outcome(outcome: str) -> bool:
    """Check if outcome is a persistence timing result."""
    return outcome in (
        "all records persisted after adapter success",
        "records persisted in pending state",
        "no records persisted after adapter failure",
    )


# -- Validation domain extraction ----------------------------------------------


def _extract_validation_domain(outcome: str) -> str:
    """Extract the validation domain name from an outcome string.

    Examples:
        "budget validation passes" -> "budget"
        "minimum spend passes" -> "minimum spend"
        "start time resolves to now" -> "start time"
    """
    for suffix in (
        " validation passes",
        " check skipped",
        " passes",
        " resolves to now",
        " accepted",
        " treated as UTC",
    ):
        if outcome.endswith(suffix):
            return outcome[: -len(suffix)]
    return outcome


def _extract_pipeline_name(outcome: str) -> str:
    """Extract the pipeline name from a routing outcome.

    "request proceeds to brief pipeline" -> "brief"
    "request defaults to brief pipeline" -> "brief"
    """
    for prefix in ("request proceeds to ", "request defaults to "):
        if outcome.startswith(prefix):
            remainder = outcome[len(prefix) :]
            if remainder.endswith(" pipeline"):
                return remainder[: -len(" pipeline")]
            return remainder
    return outcome


# -- Outcome family assertions -------------------------------------------------


def _assert_validation_pass(ctx: dict, outcome: str) -> None:
    """Assert a named validation stage passed -- request proceeded without error.

    Asserts:
    1. No error was raised (the validation stage did not reject the request)
    2. A response is present and well-formed
    3. For account-resolution scenarios: the resolved account_id matches the
       account set up by the Given step (not just any non-empty string)
    4. For full create scenarios: the response has a media_buy_id (success)
    """
    domain = _extract_validation_domain(outcome)
    # The ENVELOPE, not just str(error). ``ctx["error"]`` is the carrier the transport raised,
    # and on a wire transport its repr is "wire error VALIDATION_ERROR" and nothing more -- no
    # field, no details, no issues. A row of this outline failed on e2e_rest and passed on the
    # other three, and that message named the code while withholding every value that would
    # say WHICH validation, so the cause could not be read off a CI log at all.
    assert "error" not in ctx, (
        f"Expected '{domain}' validation to pass but got error: {ctx.get('error')}\n"
        f"wire envelope: {ctx.get('wire_error_envelope')}"
    )
    resp = require_payload(ctx)
    if isinstance(resp, str):
        assert len(resp) > 0, f"Expected non-empty account_id for '{domain}' validation pass, got empty string"
        # Verify the resolved account_id matches the Given step's account_ref
        account_ref = ctx.get("account_ref")
        if account_ref is not None:
            # adcp 9: AccountReference IS the two-arm union, so the ref is the variant.
            if hasattr(account_ref, "account_id"):
                assert resp == account_ref.account_id, (
                    f"Resolved account_id '{resp}' does not match requested "
                    f"account_id '{account_ref.account_id}' for '{domain}' validation"
                )
    else:
        from tests.bdd.steps._outcome_helpers import _get_response_field

        media_buy_id = _get_response_field(resp, "media_buy_id")
        assert media_buy_id is not None, (
            f"Expected media_buy_id in response for '{domain}' validation pass, "
            f"got {type(resp).__name__} without media_buy_id"
        )
    if outcome.endswith(" resolves to now"):
        # The row claims the literal 'asap' was resolved, which a buy id alone does not
        # show: a seller that stored the literal or any other instant answered the same.
        # The stored start must be the moment the seller took the buy, as INV-4 grades.
        from tests.bdd.steps.domain.uc002_invariants import then_start_time_resolved

        then_start_time_resolved(ctx)
    elif outcome == "start time accepted":
        # Likewise for a concrete start: the seller must have taken the instant it was sent.
        from tests.bdd.steps.domain.uc002_invariants import assert_start_time_stored_as_requested

        assert_start_time_stored_as_requested(ctx)
    if domain in _ECHOED_PACKAGE_FIELDS:
        _assert_package_echoes_request_field(ctx, *_ECHOED_PACKAGE_FIELDS[domain])


#: The package field a passing row of this validation domain claims the seller took, with
#: its empty value. core/package.json carries all three on the confirmed package:
#: ``catalogs`` "Echoed from the create_media_buy request", ``optimization_goals``, the goals
#: "the seller optimizes delivery toward", and ``targeting_overlay`` (create_media_buy.mdx:
#: "The resulting package echoes the complete effective overlay", and "Non-null additions must
#: compile exactly or be rejected"). A media_buy_id alone passes for a seller that drops or
#: alters the field. An array sent empty or absent must come back empty; an overlay sent
#: empty or absent requests no dimension, so any effective overlay carries it.
#: @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/package.json
_ECHOED_PACKAGE_FIELDS: dict[str, tuple[str, type[list] | type[dict]]] = {
    "catalog": ("catalogs", list),
    "optimization": ("optimization_goals", list),
    "targeting": ("targeting_overlay", dict),
}


def _echo_mismatch(sent: Any, echoed: Any, path: str) -> str | None:
    """``None`` when *echoed* carries everything *sent* does; otherwise the first difference.

    Objects compare as subsets: core/catalog.json and core/optimization-goal.json are open
    (``additionalProperties: true``) and declare defaults a seller may emit, such as an
    event source's ``value_factor``. Arrays compare position by position at equal length:
    goal order is priority order, and a dropped entry is a dropped instruction.
    """
    if isinstance(sent, dict):
        if not isinstance(echoed, dict):
            return f"{path} is {echoed!r}, expected an object"
        for key, value in sent.items():
            if key not in echoed:
                return f"{path}.{key} is missing"
            if (mismatch := _echo_mismatch(value, echoed[key], f"{path}.{key}")) is not None:
                return mismatch
        return None
    if isinstance(sent, list):
        if not isinstance(echoed, list) or len(echoed) != len(sent):
            return f"{path} is {echoed!r}, expected {len(sent)} entries"
        for index, (sent_item, echoed_item) in enumerate(zip(sent, echoed, strict=True)):
            if (mismatch := _echo_mismatch(sent_item, echoed_item, f"{path}[{index}]")) is not None:
                return mismatch
        return None
    return None if sent == echoed else f"{path} is {echoed!r}, expected {sent!r}"


def _assert_package_echoes_request_field(ctx: dict, field: str, empty: type[list] | type[dict]) -> None:
    """Every confirmed package carries the *field* its requested package sent.

    One confirmed package per requested package, each located by its product_id. What was
    sent is compared to what was echoed by :func:`_echo_mismatch`, with an absent or null
    value read as *empty*: an array sent empty must come back empty, and an object sent
    empty is a subset of any echo.
    """
    sent_packages = ctx["request_kwargs"]["packages"]
    assert len(wire_field(ctx, "packages")) == len(sent_packages), (
        f"expected one confirmed package per requested package ({len(sent_packages)}), "
        f"got {wire_field(ctx, 'packages')!r}"
    )
    for sent_package in sent_packages:
        product_id = sent_package["product_id"]
        sent = sent_package.get(field) or empty()
        echoed = wire_entry(ctx, "packages", product_id=product_id).get(field) or empty()
        mismatch = _echo_mismatch(sent, echoed, f"package {product_id!r} {field}")
        assert mismatch is None, f"the confirmed package does not carry the {field} the buyer sent: {mismatch}"


def _assert_pipeline_routing(ctx: dict, outcome: str) -> None:
    """Assert the production code dispatched to the expected pipeline.

    For "request proceeds to X pipeline" or "request defaults to X pipeline",
    verifies:
    1. No error raised
    2. Response is present
    3. If the harness recorded the dispatched pipeline (ctx["dispatched_pipeline"]),
       asserts it matches the expected pipeline name
    4. For "defaults to X": the request did NOT explicitly specify a buying_mode

    When the harness does not yet expose pipeline routing, the assertion
    xfails rather than silently passing on a no-error check.
    """
    import pytest

    expected_pipeline = _extract_pipeline_name(outcome)
    is_default = outcome.startswith("request defaults to")

    assert "error" not in ctx, (
        f"Expected request to route to '{expected_pipeline}' pipeline but got error: {ctx.get('error')}"
    )
    require_payload(ctx)
    # UNCONDITIONAL xfail, because the guard it replaces always fired: this read
    # ctx["dispatched_pipeline"], xfailed when it was None, and no step in
    # tests/bdd has ever written it -- so the equality assert below it, and the
    # ctx["explicit_buying_mode"] check under `is_default`, were unreachable.
    # Production takes no buying-mode branch a Then can observe; closing this gap
    # needs a When that records the pipeline it dispatched, not a ctx.get default.
    pytest.xfail(
        f"Harness does not expose the dispatched pipeline (expected {expected_pipeline!r}, "
        f"default-routing scenario: {is_default}). A When step must record which "
        "pipeline it dispatched before this can be graded."
    )


def _assert_submitted_arm(ctx: dict, outcome: str) -> None:
    """Assert the wire carries the create_media_buy SUBMITTED arm: status "submitted" + task_id.

    Human approval is modelled at the task layer: "there is no ``pending_approval``
    MediaBuy status", and while an internal reviewer acts the seller MUST "keep the task in
    ``status: "submitted"``" (media-buy/specification.mdx) -- the CreateMediaBuySubmitted arm,
    which carries a task_id and no media_buy_id.
    """
    status = wire_field(ctx, "status")
    assert status == "submitted", f"Expected the submitted arm for '{outcome}', wire status={status!r}"
    assert wire_field(ctx, "task_id"), f"Expected a task_id on the submitted arm for '{outcome}'"


def _assert_workflow_outcome(ctx: dict, outcome: str) -> None:
    """Assert the correct approval workflow path was taken, on the wire.

    'auto-approved path taken' -- the success arm: a media_buy_id came back.
    'manual approval required' -- the submitted arm (:func:`_assert_submitted_arm`).
    """
    assert "error" not in ctx, f"Expected workflow outcome '{outcome}' but got error: {ctx.get('error')}"
    if outcome == "auto-approved path taken":
        assert wire_field(ctx, "media_buy_id"), "Expected a media_buy_id on the success arm for auto-approval"
    elif outcome == "manual approval required":
        _assert_submitted_arm(ctx, outcome)


def _assert_persistence_outcome(ctx: dict, outcome: str) -> None:
    """Assert BR-RULE-020 persistence on the wire, the seller's record and the ad server's receipt.

    The same three readings the BR-RULE-020 invariant scenarios grade, composed from their
    steps (``uc002_invariants``) so a persistence-timing row and an invariant cannot disagree:

    - 'all records persisted after adapter success': the synchronous success for the requested
      packages, the ad server handed exactly this buy, and the seller holding it -- the caller's,
      with the answered packages;
    - 'records persisted in pending state': the submitted task (no media_buy_id by pin), the buy
      stored ``pending_approval`` with one package per requested package, and the ad server never
      reached;
    - 'no records persisted after adapter failure': the ad server's outage on the wire
      (SERVICE_UNAVAILABLE, the code the Given injects) and no media buy or package stored.
    """
    from tests.bdd.steps.domain.uc002_invariants import (
        then_adapter_executed,
        then_manual_approval,
        then_media_buy_created,
        then_media_buy_persisted,
        then_no_packages_persisted,
        then_package_records_persisted,
        then_parked,
    )
    from tests.bdd.steps.generic.then_success import then_no_media_buy_record_persisted

    if outcome == "no records persisted after adapter failure":
        ctx["result"].assert_wire_error("SERVICE_UNAVAILABLE")
        then_no_media_buy_record_persisted(ctx)
        then_no_packages_persisted(ctx)
        return

    assert "error" not in ctx, f"Expected '{outcome}' but got error: {ctx.get('error')}"
    if outcome == "records persisted in pending state":
        then_manual_approval(ctx)
        then_parked(ctx)
        then_package_records_persisted(ctx)
        return
    then_media_buy_created(ctx)
    then_adapter_executed(ctx)
    then_media_buy_persisted(ctx)


@lru_cache(maxsize=1)
def _pinned_error_codes() -> frozenset[str]:
    """Every error code the pinned AdCP enum declares.

    Read from the pin rather than hand-listed so a spec bump cannot leave this
    check describing a vocabulary the suite no longer grades against.
    """
    from tests.helpers.pinned_schema import load

    return frozenset(load("enums/error-code.json").get("enum") or ())


_RECOVERY_VALUES = frozenset({"terminal", "correctable", "transient"})


def _parse_structured_error_outcome(remainder: str) -> tuple[str, str | None, str | None, bool]:
    """Split ``CODE [recovery] [on FIELD] [with suggestion]`` into its four parts.

    The ONE parser of the structured grammar, so an Examples row and the assertion it
    drives cannot read the outcome differently. ``FIELD`` is the JSONPath-lite pointer
    ``core/error.json`` defines for ``errors[0].field`` (``packages[0].budget``), written
    exactly as the wire carries it, because ``assert_wire_error`` compares it by equality
    on both envelope layers. The code may be quoted (``"INVALID_REQUEST"``). Words after
    these parts are ignored: several pre-existing rows trail a description
    (``— rejected``), and the parse never took meaning from them.
    """
    tokens = remainder.split()
    code = tokens[0].strip('"')
    rest = tokens[1:]
    recovery = rest.pop(0) if rest and rest[0] in _RECOVERY_VALUES else None
    field = rest[1] if len(rest) >= 2 and rest[0] == "on" else None
    return code, recovery, field, "with suggestion" in remainder.lower()


def _assert_error_outcome(ctx: dict, outcome: str) -> None:
    """Assert error outcome with exact code, recovery, field, and suggestion.

    Handles three outcome formats:
    1. Structured code: "error CODE [recovery] [on FIELD] [with suggestion]", e.g.
       ``error INVALID_REQUEST on packages[0].format_ids[0] with suggestion``. Parsed
       by :func:`_parse_structured_error_outcome` alone. ``recovery`` defaults to the
       code's CODE_TABLE entry; ``FIELD`` pins ``errors[0].field`` on the wire.
    2. Suggestion-only: "error with suggestion". It names no code, so it accepts ANY
       refusal that carries a suggestion -- a CONFIGURATION_ERROR from an unseeded
       tenant included. Kept only because BR-UC-003 rows still ride this step with it;
       a new row names its code.
    3. Descriptive: "error <desc>" or "error: <desc>" -- message-contains check.

    When the scenario dispatched through a wire transport (``ctx["result"]`` is a
    TransportResult), the structured-code and suggestion-only paths assert on the
    real wire envelope via ``result.assert_wire_error`` — the AdCP two-layer error
    contract the buyer sees — instead of a reconstructed exception.
    """
    from tests.harness.transport import extract_wire_suggestion

    assert "error" in ctx, f"Expected an error for outcome: {outcome}"
    error = ctx["error"]
    remainder = outcome[5:].strip()  # strip "error" prefix

    # Colon-style: "error: <description>"
    if remainder.startswith(":"):
        description = remainder[1:].strip()
        error_msg = str(error).lower()
        assert description.lower() in error_msg, f"Expected error message to contain '{description}', got: {error}"
        return

    result = ctx.get("result")

    # Suggestion-only: "error with suggestion"
    if remainder.startswith("with suggestion"):
        if result is not None and result.wire_error_envelope is not None:
            # No Gherkin code to pin here; assert the buyer-facing suggestion is
            # present on the wire via the canonical harness reader (the same
            # top-level lookup assert_wire_error uses), not a hand-rolled envelope
            # index — and without round-tripping the wire's own code back through
            # assert_wire_error, which would hard-fail on a non-pinned code.
            suggestion = extract_wire_suggestion(result.wire_error_envelope)
            assert suggestion, (
                f"Expected a non-empty top-level suggestion on the wire error, got envelope: "
                f"{result.wire_error_envelope}"
            )
            return
        raise AssertionError(
            "Expected a top-level suggestion on the WIRE error, but no wire error envelope was "
            "captured. The reconstructed fallback that used to answer here is gone "
            "(salesagent-3dawm.18): it read a suggestion the harness had re-derived from the "
            "code, so it could only ever agree with the table."
        )

    # Check if first word is a structured error code.
    # Strip surrounding quotes: the partition/boundary outlines write the code
    # quoted (e.g. error "INVALID_REQUEST" with suggestion).
    #
    # Membership in the PINNED enum, not "UPPER_CASE containing an underscore".
    # That shape heuristic silently misread every single-word code as free-text
    # prose and fell through to the message-contains branch below, so the row
    # compared the buyer's error MESSAGE against the literal outcome string and
    # could never pass however correct production was. Exactly one pinned code
    # has no underscore — CONFLICT — and it is the one the optimistic-concurrency
    # obligation (#1607) rests on, so the heuristic broke precisely the rows that
    # needed it. Asking the pin is an observation; counting underscores was a guess.
    parts = remainder.split()
    first_word = parts[0].strip('"') if parts else ""
    is_structured = bool(first_word) and (first_word in _pinned_error_codes() or "_" in first_word)

    if is_structured:
        expected_code, recovery, field, require_suggestion = _parse_structured_error_outcome(remainder)

        if result is not None and result.wire_error_envelope is not None:
            # Wire-first: assert the AdCP two-layer envelope the buyer receives.
            result.assert_wire_error(
                expected_code, recovery=recovery, field=field, require_suggestion=require_suggestion
            )
            return

        raise AssertionError(
            f"Expected the wire to carry error code {expected_code!r}, but no wire error envelope "
            "was captured. This used to fall through to a reconstructed exception, so a scenario "
            "that produced NO wire bytes still passed (salesagent-3dawm.18)."
        )
    else:
        # Descriptive: "error unknown sort field"
        description = remainder
        error_msg = str(error).lower()
        assert description.lower() in error_msg, f"Expected error message to contain '{description}', got: {error}"


# ═══════════════════════════════════════════════════════════════════════
# Hand-authored: Authorization boundary steps (PR #1170 review)
# ═══════════════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════════════
# Hand-authored: Idempotency steps (adcp 3.12 / PR #1217 review)
# ═══════════════════════════════════════════════════════════════════════


# Canonical owner of "the tenant is configured for auto-approval" — the
# generic given_media_buy.py module keeps only the
# "tenant human_review_required is false" alias to avoid a cross-module shadow.
@given("the tenant is configured for auto-approval")
def given_tenant_auto_approval(ctx: dict) -> None:
    """Configure the tenant for auto-approval and verify the env reflects it.

    Turns OFF ``human_review_required`` on the real tenant row AND in the
    identity's tenant dict, and confirms the adapter mock is not gating on
    manual approval — so the create returns ``status='completed'`` rather than
    pending. The production approval gate (media_buy_create.py) is
    ``tenant.human_review_required OR adapter.manual_approval_required`` AND
    ``'create_media_buy' in adapter.manual_approval_operations``.

    Only the wired idempotency scenarios (MediaBuyCreateEnv, with ctx["tenant"]
    provisioned by conftest's _harness_env) reach this step; every other UC-002
    scenario using this text is blanket-xfailed before any step runs.
    """
    env = ctx["env"]
    tenant = ctx["tenant"]

    tenant.human_review_required = False
    env._commit_factory_data()
    env._tenant_overrides["human_review_required"] = False

    adapter_mock = env.mock["adapter"].return_value
    assert adapter_mock.manual_approval_required is False, (
        "Step claims 'tenant is configured for auto-approval' but the adapter mock "
        f"reports manual_approval_required={adapter_mock.manual_approval_required!r}"
    )
    assert "create_media_buy" not in (adapter_mock.manual_approval_operations or []), (
        "Step claims auto-approval but the adapter mock gates create_media_buy on "
        f"manual approval: {adapter_mock.manual_approval_operations!r}"
    )


# ── v3.1 idempotency replay / missing (T-UC-002-v31-idempotency-{replay,missing}) ──
#
# These steps build ctx["request_kwargs"] referencing the real product +
# pricing option seeded into ctx by conftest's _harness_env (MediaBuyCreateEnv),
# then dispatch a full create_media_buy through the parametrized transport.


def _build_idempotency_request_kwargs(ctx: dict) -> dict:
    """Assemble a valid create_media_buy request dict against the seeded product.

    Stored on ctx["request_kwargs"]; the When step and the "already created"
    Given step dispatch THIS exact dict (copied) so the canonical payload hash
    matches between the original create and the replay.

    The explicit, stable po_number is what keeps the canonical payload — and
    therefore the idempotency hash — byte-identical between the original create
    and the replay across ALL transports. A real buyer replaying an idempotent
    request resends their own po_number.
    """
    return build_create_request_kwargs(ctx, po_number="PO-IDEMPOTENCY-REPLAY-001")


@given(parsers.parse('a valid create_media_buy request with idempotency_key "{key}"'))
@given(parsers.parse('a create_media_buy request with idempotency_key "{key}"'))
def given_valid_request_with_idempotency_key(ctx: dict, key: str) -> None:
    """Build a create_media_buy request carrying a literal idempotency_key.

    Valid in every other field, so a scenario that sends a malformed key grades the key's
    own rejection and nothing else.
    """
    kwargs = _build_idempotency_request_kwargs(ctx)
    kwargs["idempotency_key"] = key
    ctx["idempotency_create"] = True
    ctx["idempotency_key"] = key


@given("a create_media_buy request with the idempotency_key field omitted")
def given_request_idempotency_key_omitted(ctx: dict) -> None:
    """Build a create_media_buy request that carries NO idempotency_key on the wire.

    Uses the harness OMIT sentinel: the request assembler keeps it, and
    MediaBuyCreateEnv._ensure_idempotency_key pops it so the constructed
    CreateMediaBuyRequest is missing the REQUIRED field — production rejects it
    with a VALIDATION_ERROR naming idempotency_key and a buyer-facing
    ``suggestion`` derived by ``suggest_validation_fix`` ("Provide the required
    'idempotency_key' field ..."), surfaced on the wire across all transports
    (#1417/gh8p.10).
    """
    from tests.harness.media_buy_create import OMIT_IDEMPOTENCY_KEY

    kwargs = _build_idempotency_request_kwargs(ctx)
    kwargs["idempotency_key"] = OMIT_IDEMPOTENCY_KEY
    ctx["idempotency_create"] = True


@given("a media buy was already created for the same seller with that idempotency_key")
def given_media_buy_already_created_same_key(ctx: dict) -> None:
    """Perform a REAL first create through the parametrized transport.

    Dispatches the SAME request_kwargs (copied) so the canonical payload hash
    matches the When-step replay. Records the original media_buy_id and the
    adapter create_media_buy call count so the Then steps can assert the replay
    returns the same id and does NOT re-invoke the adapter.
    """
    from tests.bdd.steps.generic._dispatch import dispatch_request

    env = ctx["env"]
    adapter_mock = env.mock["adapter"].return_value

    first_ctx: dict = {"env": env, "transport": ctx.get("transport"), "tenant": ctx.get("tenant")}
    dispatch_request(first_ctx, **dict(ctx["request_kwargs"]))

    assert "error" not in first_ctx, f"First create_media_buy (idempotency seed) failed: {first_ctx.get('error')!r}"
    # first_ctx is a SEPARATE dispatch context (the idempotency seed), so its
    # payload is read from that ctx, not the scenario's.
    first_resp = require_payload(first_ctx)
    media_buy_id = _get_response_field(first_resp, "media_buy_id")
    assert media_buy_id, f"First create produced no media_buy_id; response={first_resp!r}"

    ctx["first_media_buy_id"] = media_buy_id
    ctx["adapter_calls_after_first_create"] = adapter_mock.create_media_buy.call_count


# `a valid create_media_buy request with:` used to have a SECOND definition here, whose
# pattern was `"a valid create_media_buy request with:\n{datatable}"`. A pytest-bdd step name
# never contains a newline — zero of the 49534 sentences rendered from every feature's
# Examples do — so that pattern could not match anything, and the sentence has always been
# served by `given_media_buy.py::given_valid_create_request_with_table`, which builds the real
# request kwargs. This copy only stashed `ctx["request_fields"]` and `ctx["request_brand_domain"]`,
# which nothing reads, plus `ctx["request_account_id"]`, which three live steps write.


@given(parsers.parse("the request includes {count:d} package with a valid product_id"))
@given(parsers.parse("the request includes {count:d} packages with valid product_ids"))
def given_request_includes_packages(ctx: dict, count: int) -> None:
    """The pending create request carries ``count`` packages, each naming a seeded product.

    The COUNT IS NOW BUILT AND ASSERTED. It previously was neither, on the reasoning that
    building the second package "would change what every UC-002 happy path grades" -- a
    real worry, now measured and smaller than it looked: exactly TWO feature lines in the
    corpus declare this sentence (``BR-UC-002-create-media-buy`` and
    ``BR-UC-002-media-buy-status-dual-emit``), and only the second one executes. The base
    request built by ``build_create_request_kwargs`` is untouched, so the ~148 scenarios
    that go through it and never say this sentence keep their single package.

    WHY THE COUNT IS THE OBLIGATION rather than decoration (grounded in salesagent-9p7oe.2
    against the 3.1.1 pin): four of this scenario's other Givens and both of its unique
    Thens are universally quantified over packages -- "each package has a positive budget",
    'all packages use the same currency "USD"', "each package has a valid
    pricing_option_id", "the response should include packages with allocations", "each
    package should include product_id, budget, and pricing details". A universal quantifier
    over a singleton grades nothing: at count=1 a seller that echoes a constant product_id,
    collapses N packages into one, or misallocates budget across them satisfies all of
    them. The pin agrees -- create_media_buy.mdx L226 makes the per-package ``product_id``
    echo a MUST, L266 states a CROSS-package currency rule, and its canonical Quick Start
    (L67) sends two packages with two different product_ids.

    Each package beyond the first gets its OWN Product and PricingOption. Pointing them all
    at one product would leave the per-package obligations just as vacuous as count=1 did.
    """
    env = ctx["env"]
    kwargs = ctx["request_kwargs"]

    extras = [env.setup_product_chain(ctx["tenant"], product_id=f"prod_pkg_{index}") for index in range(1, count)]
    env._commit_factory_data()
    ctx["extra_products"] = extras

    pairs = [(ctx["default_product"].product_id, pricing_option_id(ctx["default_pricing_option"]))]
    pairs += [(product.product_id, pricing_option_id(option)) for product, option in extras]
    kwargs["packages"] = build_request_packages(pairs)

    packages = kwargs["packages"]
    assert len(packages) == count, (
        f"Step claims the request includes {count} package(s), but it carries {len(packages)}."
    )
    missing = [i for i, pkg in enumerate(packages) if not pkg.get("product_id")]
    assert not missing, (
        f"Step claims every package has a valid product_id, but package(s) {missing} carry none: {packages}"
    )


def _wire_packages(ctx: dict) -> list[dict]:
    """The response's ``packages`` array as the BUYER received it, one entry per request package.

    Reads the WIRE, not ``result.payload``. A payload round-trip proves the serializer is
    self-consistent with the model it just built; it cannot show what crossed the transport.

    The length check lives here because both sentences below depend on it and neither is
    meaningful without it: an echo assertion that iterates ``zip(request, response)``
    silently passes when the seller returns FEWER packages than were asked for, which is
    precisely the collapse-N-into-one defect these sentences exist to catch.
    """
    requested = ctx["request_kwargs"].get("packages") or []
    packages = wire_field(ctx, "packages")
    assert isinstance(packages, list), f"Response 'packages' is {type(packages).__name__}, expected a list."
    assert len(packages) == len(requested), (
        f"Request carried {len(requested)} package(s); response returned {len(packages)}. "
        f"A seller MUST represent every requested package (AdCP 3.1.1 create_media_buy.mdx L226)."
    )
    return packages


@then("the response should include packages with allocations")
def then_response_has_packages(ctx: dict) -> None:
    """Every response package is ALLOCATED to the product its request package named.

    The obligation is an ECHO, and the pin states it as a MUST: "Sellers MUST echo it
    [product_id] on every response package object representing the request" (AdCP 3.1.1,
    create_media_buy.mdx L226). So the assertion compares the response's product_id to the
    REQUEST's, per package, in order.

    It previously asserted ``pkg.get("product_id")`` was truthy. That is green for a seller
    that echoes a constant, allocates every package to the same product, or returns them in
    a different order -- three real allocation defects, none detectable. The comparison is
    only falsifiable because the scenario now sends two packages naming DIFFERENT products
    (salesagent-9p7oe.2/.3); at one package, or two naming one product, truthiness and
    equality grade the same thing, which is nothing.
    """
    requested = ctx["request_kwargs"]["packages"]
    for index, (sent, got) in enumerate(zip(requested, _wire_packages(ctx), strict=True)):
        assert got.get("product_id") == sent["product_id"], (
            f"Package {index}: requested product_id {sent['product_id']!r}, response echoed {got.get('product_id')!r}."
        )


@then("each package should include product_id, budget, and pricing details")
def then_packages_have_details(ctx: dict) -> None:
    """Each response package carries the product, budget and pricing the buyer asked for.

    Three VALUES compared against the request, not three presence checks. The previous
    version asserted each field ``is not None`` and, for budget, that a dict had an
    ``amount`` key -- all of which a seller passes by returning any number at all, including
    another package's. Budgets differ per package by construction now, so an equality
    assertion distinguishes correct allocation from a seller that splits the total evenly or
    assigns one package's budget to all of them.

    ``budget`` is compared through its amount because the wire may carry either a bare
    number or the ``{amount, currency}`` object -- the pin allows both shapes, and which one
    a seller sends is not what this sentence grades.
    """
    requested = ctx["request_kwargs"]["packages"]
    for index, (sent, got) in enumerate(zip(requested, _wire_packages(ctx), strict=True)):
        assert got.get("product_id") == sent["product_id"], (
            f"Package {index}: requested product_id {sent['product_id']!r}, got {got.get('product_id')!r}."
        )
        budget = got.get("budget")
        amount = budget.get("amount") if isinstance(budget, dict) else budget
        assert amount == sent["budget"], (
            f"Package {index}: requested budget {sent['budget']!r}, response carried {amount!r}."
        )
        assert got.get("pricing_option_id") == sent["pricing_option_id"], (
            f"Package {index}: requested pricing_option_id {sent['pricing_option_id']!r}, "
            f"response carried {got.get('pricing_option_id')!r}."
        )


# Canonical owner of "the ad server adapter is available" — removed from the
# generic given_media_buy.py module to avoid a cross-module shadow.
@given("the ad server adapter is available")
def given_adapter_available(ctx: dict) -> None:
    """The scenario's env has an ad server adapter for the create to reach.

    Availability is the env's default, so there is nothing to turn on; what the
    step establishes is that the adapter the create will call is actually
    mocked in this env -- the same check ``given_adapter_supports_reporting``
    already makes in UC-019. The ctx flag it used to set was read by no step, so
    an env with no adapter passed this sentence just as happily.
    """
    assert "adapter" in ctx["env"].mock, (
        "Step claims 'the ad server adapter is available' but no adapter mock is "
        f"configured in this env: {sorted(ctx['env'].mock)}"
    )


# "the request does NOT include an idempotency_key" stood here, described as "canonical,
# shared across UC-002/003". It was bound to NO UC-002 feature line — the sentence appears
# on exactly one line in the whole tree, BR-UC-003's @T-UC-003-idempotency-absent — and the
# body it offered that scenario (`ctx["idempotency_key"] = None`) named a key no UC-003 step
# reads, so the row dispatched WITH a key and graded the opposite of its own sentence.
# Ownership moved to the bag it describes:
# tests/bdd/steps/domain/uc003_update_media_buy.py.


@given(parsers.parse("the idempotency_key is set to {value}"))
def given_idempotency_key_set(ctx: dict, value: str) -> None:
    """Set the idempotency_key on the request."""
    value = value.strip()
    if value == "<not provided>":
        ctx["idempotency_key"] = None
    elif value in {"<255 character string>", "<254 char string>"}:
        ctx["idempotency_key"] = "k" * int("".join(c for c in value if c.isdigit()))
    elif value in {"<256 chars>", "<256 char string>"}:
        ctx["idempotency_key"] = "k" * 256
    else:
        ctx["idempotency_key"] = value


# Seven more steps stood here and above, none of them bound: `the error message should
# contain "{count} accounts"`, three cross-agent access Givens (`the account exists but is
# accessible only to a different agent` and its natural-key and sandbox siblings), `the
# package has a positive budget meeting minimum spend`, and the two idempotency Whens
# (`sends the same create_media_buy request with idempotency_key ...`, `sends a second
# create_media_buy request with the same parameters`). Each sentence greps zero times in
# tests/bdd/features and matches none of the 49534 rendered sentences.
#
# Both obligations behind them are still graded, by live scenarios that say it differently,
# which is why deleting these loses no coverage. Cross-principal account scoping:
# @T-UC-002-ym1c-access-scope ("the natural key matches 2 accounts but the agent can access
# 1") and @T-UC-002-fb2l-unauth-no-disclosure, in BR-UC-002-account-access.feature.
# Idempotent replay: @T-UC-002-v31-idempotency-replay ("a media buy was already created for
# the same seller with that idempotency_key"). These seven were a second, unreached path to
# the same ground.


@then("the response should succeed")
def then_response_should_succeed(ctx: dict) -> None:
    """Assert the response indicates success (no error)."""
    assert "error" not in ctx, f"Expected success but got error: {ctx.get('error')}"
    require_payload(ctx)  # raises with a diagnostic if the dispatch produced none


@then("the budget validation should pass")
def then_budget_validation_passes(ctx: dict) -> None:
    """Assert budget validation passed -- no error, response has media_buy_id."""
    assert "error" not in ctx, f"Expected budget validation to pass but got error: {ctx.get('error')}"
    resp = require_payload(ctx)
    media_buy_id = _get_response_field(resp, "media_buy_id")
    assert media_buy_id, "Expected media_buy_id in response -- budget validation passed but no media buy created"


@then(parsers.parse('the response should include a "{field}"'))
def then_response_includes_field(ctx: dict, field: str) -> None:
    """Assert the response includes the specified field."""
    response = require_payload(ctx)
    if hasattr(response, field):
        assert getattr(response, field) is not None, f"Response field '{field}' is None"
    elif isinstance(response, dict):
        assert field in response, f"Response missing field '{field}': {response}"
    else:
        # Try model_dump if it's a Pydantic model
        dumped = response.model_dump() if hasattr(response, "model_dump") else {}
        assert field in dumped, f"Response missing field '{field}'"


@then("the response carries the domain media_buy_status and the protocol status separately")
def then_dual_emit_media_buy_status(ctx: dict) -> None:
    """AdCP 3.1 create/update-media-buy-response status fields, asserted on the REAL
    wire (``ctx['wire_response']``) — not the reconstructed typed payload.

    Grounded to the GA behavior graded by the published 3.1.0 storyboard
    ``pending_creatives_to_start.yaml`` (3.1.1 is byte-identical for this
    storyboard). GA grades the two fields as SEPARATE namespaces:
      - ``media_buy_status`` => ``field_value`` (REQUIRED): the DOMAIN status, a
        ``MediaBuyStatus`` enum value (GA 3.1.0 L146-149).
      - ``status`` => ``field_value`` ``'completed'``: the PROTOCOL ``TaskStatus``
        on the flattened envelope (GA 3.1.0 L150-153, "protocol-envelope task-status").

    This DIVERGES from the pinned SDK's 3.1.0-beta.3 storyboard, which graded
    ``status`` as ``field_value_or_absent`` that MUST equal ``media_buy_status``
    (the deprecated "both identical" model, #4908). We target GA, so the two fields
    are DIFFERENT namespaces and are NOT identical: ``TaskResultEnvelope._serialize``
    sets the top-level ``status`` to the protocol ``TaskStatus`` (e.g. ``completed`` /
    ``submitted``) while the DOMAIN status survives under ``media_buy_status``. The
    earlier "both identical" oracle read the re-mirrored reconstructed payload
    (``_mirror_media_buy_status``) and so could never observe this wire reality.
    See docs/adcp-spec-version.md "`status` vs `media_buy_status` on media-buy responses".
    """
    from adcp.types import GeneratedTaskStatus as ProtocolTaskStatus
    from adcp.types import MediaBuyStatus

    from tests.bdd.steps._outcome_helpers import wire_dict

    wire = wire_dict(ctx)
    domain_values = {e.value for e in MediaBuyStatus}
    protocol_values = {e.value for e in ProtocolTaskStatus}

    # media_buy_status is REQUIRED (storyboard field_value) and carries the DOMAIN status.
    assert "media_buy_status" in wire, f"Expected 'media_buy_status' on the wire, got keys: {sorted(wire)}"
    media_buy_status = wire["media_buy_status"]
    assert media_buy_status in domain_values, (
        f"Expected 'media_buy_status' to be a domain MediaBuyStatus value on the wire "
        f"(one of {sorted(domain_values)}), got {media_buy_status!r}"
    )

    # status is OPTIONAL (storyboard field_value_or_absent). When the flattened envelope
    # carries it, it is the PROTOCOL TaskStatus (a different namespace from the domain
    # status), NOT necessarily equal to media_buy_status.
    if "status" in wire:
        status = wire["status"]
        assert status in protocol_values, (
            f"Expected top-level 'status' to be a protocol TaskStatus value on the wire "
            f"(one of {sorted(protocol_values)}), got {status!r}"
        )


@then(parsers.parse('the response should include the previously created "{field}"'))
def then_response_includes_previously_created(ctx: dict, field: str) -> None:
    """Assert the idempotency replay returned the ORIGINAL create's value.

    Asserts two things on the replay response:
    1. ``response.<field>`` equals the value the FIRST create produced
       (recorded by the "already created" Given step), proving the replay
       served the original rather than minting a new media buy.
    2. The replay marker is set (``CreateMediaBuyResult.replayed is True``) —
       this is what production injects on a verbatim cache hit, surfaced on
       every transport by the harness response reconstruction.
    """
    resp = require_payload(ctx)
    original = ctx.get("first_media_buy_id")
    assert original is not None, (
        "No first_media_buy_id recorded — the 'already created' Given step must run before this assertion"
    )
    actual = _get_response_field(resp, field)
    assert actual == original, (
        f"Replay response {field}={actual!r} does not match the previously created {field}={original!r} — "
        "the replay returned a different media buy instead of the cached original"
    )
    replayed = _get_response_field(resp, "replayed")
    assert replayed is True, (
        f"Expected the replay marker (replayed=True) on the cached-hit response, got replayed={replayed!r}. "
        "Without it the buyer cannot tell the response was served from the idempotency cache."
    )


@then(parsers.parse('the error should reference the missing "{field}" field'))
def then_error_references_missing_field(ctx: dict, field: str) -> None:
    """Assert the validation error names the missing required field.

    The error message (or Pydantic field locations) must mention ``field`` so
    the buyer knows which required field was omitted.
    """
    error = ctx.get("error")
    assert error is not None, f"No error in ctx — expected a validation error naming the missing '{field}' field"

    from pydantic import ValidationError

    if isinstance(error, ValidationError):
        locs = {str(loc) for detail in error.errors() for loc in detail.get("loc", ())}
        assert field in locs, (
            f"Pydantic ValidationError does not reference the missing '{field}' field (error locations: {sorted(locs)})"
        )
        return

    message = _get_error_message_for_step(error, ctx)
    assert field in message, f"Validation error does not reference the missing '{field}' field. Message: {message!r}"


def _get_error_message_for_step(error: object, ctx: dict | None = None) -> str:
    """Buyer-facing text for a step that searches it for a field name.

    Prefers the WIRE error object -- message plus details, since after
    salesagent-3dawm.14 the message is derived from the code and the specifics
    (which field, which id) live in details. Falls back to the in-process
    exception only when there is no wire, which is the genuine no-dispatch path.
    """
    if ctx is not None:
        result = ctx.get("result")
        error_object = result.wire_error_object() if result is not None else None
        if error_object is not None:
            parts = [str(error_object.get("message") or "")]
            if error_object.get("details"):
                parts.append(str(error_object["details"]))
            if error_object.get("field"):
                parts.append(str(error_object["field"]))
            return " ".join(parts)
    message = getattr(error, "message", None)
    if isinstance(message, str) and message:
        details = getattr(error, "details", None)
        return f"{message} {details}" if details else message
    return str(error)


# ── Order naming steps (hand-authored, adcp 3.12 / PR #1217) ──


# ── Order naming steps: DELETED, hand-authored for adcp 3.12 / PR #1217 ──
#
# Nine steps stood here — `I remember the "{field}" as "{alias}"`, its two comparison
# siblings, four `ad server order name` Thens, and the two `order_name_template` Givens.
# No feature binds any of their sentences: the strings do not occur in tests/bdd/features
# at all, by literal grep and by rendering every Examples row through pytest-bdd's own
# FeatureParser (the resolver validated against the control "a creative with no format_id",
# which greps zero times and binds at BR-UC-006-sync-creatives.feature:866).
#
# They could not have graded order naming even if a scenario bound them: four of them read
# `ctx["last_order_name"]`, and NOTHING in tests/ ever writes that key, so each would have
# failed on its own "No order name recorded" guard. The two Givens wrote
# `ctx["tenant_config"]`, which no step reads either.
#
# Order-name templating is therefore UNGRADED, and was before this deletion. Wiring it needs
# a harness that captures the adapter's order name, not these steps back.


@then("the Buyer should be notified via webhook")
def then_webhook_notification(ctx: dict) -> None:
    """Assert buyer webhook notification dispatch prerequisites and payload correctness.

    Production delivery path (src/core/context_manager.py::_send_push_notifications):
      1. Query ObjectWorkflowMapping rows by step_id.
      2. Query PushNotificationConfig (tenant_id, principal_id, is_active=True).
      3. Read ``push_notification_config.url`` from step.request_data.
      4. Build payload (media_buy_id, status, rejection_reason) and POST to the URL.

    Hard assertions (all verified, all pass):
      A. PushNotificationConfig row: url matches, is_active=True, principal_id matches.
      C. ObjectWorkflowMapping exists linking step_id to the media buy.
      D. Media buy + workflow step are in terminal status.
      E. Notification payload content: media buy carries rejection status and
         non-empty rejection_reason (the data the webhook would deliver).

    Targeted xfail (harness gap -- only this check is xfailed):
      B. step.request_data carries push_notification_config URL -- required for
         _send_push_notifications to actually POST. The BDD reject path uses
         repository methods that bypass the admin flow which populates this field.
         FIXME: Wire through the production admin approve/reject
         flow, then remove the xfail.
    """
    from sqlalchemy import select

    from src.core.database.models import ObjectWorkflowMapping, PushNotificationConfig
    from src.core.database.repositories.media_buy import MediaBuyRepository
    from src.core.database.repositories.workflow import WorkflowRepository

    # --- Extract media_buy_id and tenant ---
    resp = payload_or_none(ctx)
    existing_mb = ctx.get("existing_media_buy")
    assert resp is not None or existing_mb is not None, (
        "No response or existing media buy in ctx — nothing to notify the Buyer about"
    )

    media_buy_id = None
    if resp is not None:
        media_buy_id = _get_response_field(resp, "media_buy_id")
    elif existing_mb is not None:
        media_buy_id = getattr(existing_mb, "media_buy_id", None)
    assert media_buy_id, "No media_buy_id — cannot verify notification"

    tenant = ctx.get("tenant")
    assert tenant is not None, "No tenant in ctx — cannot verify notification scoping"
    tenant_id = getattr(tenant, "tenant_id", None) or (tenant.get("tenant_id") if isinstance(tenant, dict) else None)

    # --- Check push_notification_config was registered by Given step ---
    push_config = ctx.get("push_notification_config")
    assert push_config is not None, (
        "No push_notification_config in ctx — scenario must include a Given step "
        "that sets ctx['push_notification_config'] with the expected webhook URL."
    )
    expected_url = push_config.get("url") if isinstance(push_config, dict) else None
    assert expected_url, "push_notification_config has no 'url' — cannot verify webhook destination"

    # --- A. PushNotificationConfig row: exact url match, active, correct principal ---
    principal = ctx.get("principal")
    expected_principal_id = (
        getattr(principal, "principal_id", None)
        if principal is not None
        else (principal.get("principal_id") if isinstance(principal, dict) else None)
    )
    with _db_session(ctx) as session:
        configs = (
            session.scalars(select(PushNotificationConfig).filter_by(tenant_id=tenant_id, url=expected_url)).all() or []
        )
        stored_urls = [c.url for c in configs]
        assert expected_url in stored_urls, (
            f"Expected webhook URL '{expected_url}' not found in PushNotificationConfig "
            f"for tenant {tenant_id}. Stored URLs: {stored_urls}. "
            "Dispatcher will not find the webhook destination."
        )
        assert any(c.is_active for c in configs), (
            f"PushNotificationConfig rows for url={expected_url} exist but none have is_active=True "
            f"(found: {[(c.id, c.is_active) for c in configs]}) — "
            "_send_push_notifications filters by is_active=True and will skip them"
        )
        if expected_principal_id:
            active_principal_ids = [c.principal_id for c in configs if c.is_active]
            assert expected_principal_id in active_principal_ids, (
                f"No active PushNotificationConfig for principal_id={expected_principal_id}; "
                f"active rows belong to principals: {active_principal_ids}. "
                "Dispatcher filters by principal_id — the webhook would be addressed to the wrong buyer."
            )

    # --- D. Media buy in terminal status (status-change trigger has fired) ---
    with _db_session(ctx) as session:
        mb_repo = MediaBuyRepository(session, tenant_id)
        mb = mb_repo.get_by_id(str(media_buy_id))
        assert mb is not None, f"Media buy {media_buy_id} not found — cannot verify status change"
        terminal_statuses = {"rejected", "approved", "active", "completed", "cancelled"}
        assert mb.status in terminal_statuses, (
            f"Media buy {media_buy_id} has status '{mb.status}' — expected a terminal "
            f"status ({terminal_statuses}) proving the status-change event that "
            "triggers webhook delivery has occurred"
        )

    # --- E. Notification payload content ---
    # _send_push_notifications builds the webhook payload from the media buy's
    # current state. Verify the media buy carries the data the buyer expects:
    # for rejection, the payload must include a non-empty rejection_reason.
    with _db_session(ctx) as session:
        mb_repo = MediaBuyRepository(session, tenant_id)
        mb = mb_repo.get_by_id(str(media_buy_id))
        assert mb is not None, f"Media buy {media_buy_id} disappeared between checks"
        if mb.status == "rejected":
            assert mb.rejection_reason is not None and mb.rejection_reason.strip() != "", (
                f"Media buy {media_buy_id} has status 'rejected' but rejection_reason is "
                f"'{mb.rejection_reason}' — webhook payload would lack the rejection reason, "
                "violating the Buyer notification contract (POST-S12)"
            )

    # --- C. Workflow step + mapping ---
    with _db_session(ctx) as session:
        wf_repo = WorkflowRepository(session, tenant_id)
        mapping = wf_repo.get_latest_mapping_for_object("media_buy", str(media_buy_id))
        assert mapping is not None, (
            f"No workflow mapping for media_buy {media_buy_id} — "
            "_send_push_notifications iterates ObjectWorkflowMapping; with none, nothing is dispatched"
        )
        # Mapping must point at the right object (dispatcher uses object_type + object_id in payload).
        assert mapping.object_type == "media_buy", (
            f"Expected mapping.object_type='media_buy', got '{mapping.object_type}' — "
            "dispatcher would build the wrong payload kind"
        )
        assert str(mapping.object_id) == str(media_buy_id), (
            f"Mapping object_id='{mapping.object_id}' != media_buy_id='{media_buy_id}' — "
            "dispatcher would address a different object"
        )

        step = wf_repo.get_step_by_id(mapping.step_id)
        assert step is not None, (
            f"Workflow step {mapping.step_id} not found — context_manager cannot dispatch without a step record"
        )
        terminal_step_statuses = {"rejected", "completed", "approved", "failed"}
        assert step.status in terminal_step_statuses, (
            f"Workflow step {mapping.step_id} has status '{step.status}' — "
            f"expected one of {terminal_step_statuses} so the status-change event fires dispatch"
        )

        # Cross-check the mapping links back to this step (dispatcher reads step.request_data).
        mappings_for_step = session.scalars(select(ObjectWorkflowMapping).filter_by(step_id=step.step_id)).all()
        assert mappings_for_step, (
            f"No mappings discoverable by step_id={step.step_id} — "
            "_send_push_notifications queries ObjectWorkflowMapping by step_id and would find nothing"
        )

        # --- B. step.request_data must carry push_notification_config with the buyer URL ---
        # _send_push_notifications reads step.request_data['push_notification_config']['url']
        # to determine the webhook destination. Without it, dispatch logs
        # 'No push notification URL present' and skips the POST entirely.
        #
        # SPEC-PRODUCTION GAP: the repository-driven reject path does NOT populate
        # step.request_data with push_notification_config because it bypasses the
        # Flask admin flow that writes the original request payload onto the step.
        # FIXME(#2132): wire through the production admin approve/reject
        # flow which populates request_data, then remove this xfail.
        req_data = step.request_data or {}
        step_push_cfg = req_data.get("push_notification_config") if isinstance(req_data, dict) else None
        # A workflow step that does not carry the buyer's push_notification_config cannot
        # notify anyone: _send_push_notifications finds no URL and skips dispatch silently.
        # That is the defect this step exists to catch, and the xfail keyed on it meant the
        # step could not report it. FIXME(#2132) tracks wiring the
        # production admin approve/reject flow that populates request_data.
        assert isinstance(step_push_cfg, dict), (
            f"workflow step carries no push_notification_config, so the buyer is never "
            f"notified; request_data={req_data!r}"
        )
        assert step_push_cfg.get("url") == expected_url, (
            f"workflow step carries push_notification_config for "
            f"{step_push_cfg.get('url')!r}, not the buyer's {expected_url!r}"
        )

        # Happy path (reached when harness wires the full admin flow):
        assert step_push_cfg["url"] == expected_url, (
            f"step.request_data push_notification_config URL mismatch: "
            f"expected '{expected_url}', got '{step_push_cfg.get('url')}'"
        )


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — seller notification (manual-approval wiring, PR #1567 round-2 item 2)
# ═══════════════════════════════════════════════════════════════════════
# Moved from steps/generic/then_media_buy.py (a module NOT in pytest_plugins,
# so the step was unregistered/dead there): registering that whole module
# would shadow three step texts already registered by domain modules.


class _Matches:
    """Equality matcher for assert_called_once_with: accepts values satisfying *predicate*."""

    def __init__(self, predicate, description: str) -> None:
        self._predicate = predicate
        self._description = description

    def __eq__(self, other: object) -> bool:
        return bool(self._predicate(other))

    def __repr__(self) -> str:
        return f"<{self._description}>"


@then("a Slack notification should be sent to the Seller")
def then_slack_notification_sent(ctx: dict) -> None:
    """Assert Slack notifier was called with seller-facing event details.

    In E2E, mocks live in the test process while the server runs in Docker,
    so mock.call_count is always 0. Verify the media buy reached a status that
    triggers seller notification (the notification is a side-effect of status
    transitions in production code).
    """
    from tests.bdd.steps._outcome_helpers import _get_response_field, assert_media_buy_created, is_e2e

    if is_e2e(ctx):
        # E2E: cannot observe Slack mock calls — verify:
        # 1. The media buy was created successfully
        # 2. It reached a status that triggers Slack notification to the Seller
        #
        # A SUBMITTED (pending-approval) response carries no media_buy_id on the
        # wire (spec 3.1.1 CreateMediaBuySubmitted) — locate the persisted row
        # via the workflow mapping's tenant instead of the response body.
        resp = payload_or_none(ctx)
        if resp is not None and _get_response_field(resp, "media_buy_id") is None:
            from src.core.database.models import MediaBuy as DBMediaBuy

            env = ctx["env"]
            tenant = ctx.get("tenant")
            assert tenant is not None, "submitted-path Slack check needs ctx['tenant'] to locate the persisted buy"
            rows = env.query(DBMediaBuy, tenant_id=tenant.tenant_id)
            assert rows, "submitted create must persist a media buy row that triggered the Seller notification"
            mb = rows[-1]
        else:
            mb = assert_media_buy_created(ctx)
        # Seller notifications fire on creation/approval-needed status transitions
        notification_trigger_statuses = (
            "pending_approval",
            "active",
            "completed",
            "submitted",
        )
        assert mb.status in notification_trigger_statuses, (
            f"E2E media buy has status '{mb.status}' which does not trigger "
            f"Seller Slack notification. Expected one of {notification_trigger_statuses}."
        )
        return

    # In-process: full mock verification. One assert_called_once_with with
    # value-constraining matchers (no split call_args inspection — the
    # weak-mock-assertions guard). Production always passes these as kwargs;
    # a positional call is a signature divergence and fails the match.
    env = ctx["env"]
    mock_slack = env.mock["slack"].return_value

    # Buyer-facing events (rejected, approved, status_changed) must never be
    # sent to the Seller's Slack channel.
    seller_event_types = ("approval_required", "created", "config_approval_required")
    resp = payload_or_none(ctx)
    expected_mb_id = _get_response_field(resp, "media_buy_id") if resp is not None else None
    tenant = ctx.get("tenant")
    expected_tenant_name = getattr(tenant, "name", None) if tenant is not None else None

    mock_slack.notify_media_buy_event.assert_called_once_with(
        event_type=_Matches(lambda v: v in seller_event_types, f"seller-facing event_type in {seller_event_types}"),
        # A submitted (pending-approval) response carries no media_buy_id on
        # the wire (spec 3.1.1) — then any non-empty id from production is fine.
        media_buy_id=(
            expected_mb_id
            if expected_mb_id
            else _Matches(lambda v: isinstance(v, str) and v != "", "non-empty media_buy_id")
        ),
        principal_name=ANY,
        details=ANY,
        tenant_name=(
            expected_tenant_name
            if expected_tenant_name
            else _Matches(lambda v: isinstance(v, str) and v != "", "non-empty tenant_name (targets the Seller)")
        ),
        tenant_id=ANY,
        success=True,
    )


# ═══════════════════════════════════════════════════════════════════════
# v3.1 sync-success envelope: revision, confirmed_at, valid_actions
# ═══════════════════════════════════════════════════════════════════════
# Authored to wake @T-UC-002-v31-success-revision-and-actions, which had no step
# definitions and so sat behind the UC-002 harness xfail. It grades the three v3.1
# fields on the branch the buyer meets first — the same three the create response used
# to fabricate from schema defaults rather than read from the persisted row.


@then(parsers.parse('the response should include "{field}" as an ISO 8601 timestamp'))
def then_response_field_is_iso8601(ctx: dict, field: str) -> None:
    """Assert the WIRE field parses as an ISO 8601 instant carrying an offset.

    Both halves matter: that it serialized as a string at all (a raw datetime object
    reaching a JSON document is a real failure mode for a hand-built payload), and
    that parsing yields an AWARE datetime — a timestamp without an offset denotes a
    different instant for every reader.
    """
    from datetime import datetime

    from tests.bdd.steps._outcome_helpers import wire_dict

    value = wire_dict(ctx).get(field)
    assert isinstance(value, str), f"{field} must be an ISO 8601 STRING on the wire, got {value!r}"
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, f"{field} carries no timezone designator: {value!r}"


@then(parsers.parse('the response should include "{field}" with an integer value of at least {minimum:d}'))
def then_response_field_integer_at_least(ctx: dict, field: str, minimum: int) -> None:
    """Assert the WIRE field is an integer at or above *minimum*.

    ``_is_wire_integer`` rather than ``isinstance(int)``: A2A frames its DataPart as a
    protobuf Struct whose only numeric kind is a double, so a legal revision arrives
    as ``1.0`` there and ``1`` on MCP. A value that is not integral at all is itself a
    violation and is reported as one rather than quietly coerced.
    """
    from tests.bdd.steps._outcome_helpers import wire_dict
    from tests.bdd.steps.generic.then_media_buy_readback import _is_wire_integer

    value = wire_dict(ctx).get(field)
    assert value is not None, f"{field} is absent from the wire response"
    assert _is_wire_integer(value), f"{field} must be an integer on the wire, got {value!r}"
    assert int(value) >= minimum, f"{field} must be at least {minimum} per the pinned schema, got {value!r}"


@then(parsers.parse('the response should include a "{field}" array'))
def then_response_field_is_array(ctx: dict, field: str) -> None:
    """Assert the WIRE field is a NON-EMPTY array.

    Emptiness is the failure this guards. An empty ``valid_actions`` is exactly what a
    status the derivation does not recognise produces, and it tells the buyer there is
    nothing it may do next — so "present" is not the obligation, "populated" is.
    """
    from tests.bdd.steps._outcome_helpers import wire_dict

    value = wire_dict(ctx).get(field)
    assert isinstance(value, list), f"{field} must be an array on the wire, got {value!r}"
    assert value, f"{field} is empty; the buyer plans its next call from it"


@then("every value in valid_actions should be a member of the media-buy-valid-action enum")
def then_valid_actions_are_enum_members(ctx: dict) -> None:
    """Assert every emitted action is a member of the PINNED enum.

    Read from the pinned schema rather than a literal list restated here: a list in
    the test would let a pin bump widen the enum without anyone noticing, and would
    let a typo'd action pass by matching the typo.
    """
    from tests.bdd.steps._outcome_helpers import wire_dict
    from tests.helpers import pinned_schema

    enum_members = set(pinned_schema.load_canonicalized("enums/media-buy-valid-action.json")["enum"])
    actions = wire_dict(ctx).get("valid_actions") or []
    unknown = [a for a in actions if a not in enum_members]
    assert not unknown, (
        f"valid_actions carries {unknown!r}, which the pinned media-buy-valid-action enum does not "
        f"define (legal: {sorted(enum_members)})"
    )


@then("the ad server receives that creative with its clickthrough URL")
def then_ad_server_receives_clickthrough(ctx: dict) -> None:
    """Assert what the creative upload CARRIED, read off the adapter boundary.

    The click destination has no response field -- it is not echoed to the buyer -- so the
    asset dict handed to the ad server is the only place it is observable. That is also
    exactly why losing it is silent: the buy succeeds, and nothing anywhere reports an ad
    nobody can click.

    Read through the env's ``uploaded_adapter_assets`` seam rather than by reaching into the
    env's mock registry from here. The escape-hatch guard refuses that reach in a step -- it
    "works in-process, cannot work on e2e_rest, and is declarable nowhere" -- and the seam
    answers on all four transports: in process it reads the adapter mock's call args, and on
    the live stack it reads the receipt the server's own ad server wrote to its audit trail.

    THREE assertions, and the middle one is what fails before the fix: the upload happened
    at all, the asset carries a ``click_url``, and it is the URL the manifest declared rather
    than another the seller might have found. Truthiness alone would pass on a seller that
    echoed the media URL into it. The expected value is imported from the Given's module
    rather than restated, so the two cannot drift onto different URLs.
    """
    from tests.bdd.steps.generic.given_media_buy import CANONICAL_CLICK_URL

    uploaded = ctx["env"].uploaded_adapter_assets()
    assert uploaded, (
        "the create never uploaded the creative, so there is nothing to grade -- the asset "
        "gate or the closed set refused it before the ad-server call"
    )
    asset = uploaded[-1]
    assert asset.get("click_url"), (
        f"the ad server received the creative with no clickthrough: {asset!r}. The manifest "
        f"declared it under the canonical click-destination slot."
    )
    assert asset["click_url"] == CANONICAL_CLICK_URL, (
        f"the ad server was given click_url={asset['click_url']!r}, not the "
        f"{CANONICAL_CLICK_URL!r} the manifest declared"
    )


@then("the ad server receives that creative with its media URL")
def then_ad_server_receives_media_url(ctx: dict) -> None:
    """The audio buy's observable: the upload happened and carried the audio file.

    "The response succeeded" alone would pass on a seller that created the buy and then
    silently declined to push the creative, which is a different bug wearing the same green.
    Read through the same seam as its clickthrough sibling, for the same reason.
    """
    uploaded = ctx["env"].uploaded_adapter_assets()
    assert uploaded, (
        "the create never uploaded the creative -- the asset gate refused it before the "
        "ad-server call, which is the refusal this scenario exists to grade the absence of"
    )
    asset = uploaded[-1]
    representation = (asset.get("creative") or {}).get("representation") or {}
    assert representation.get("type") == "media" and representation.get("url"), (
        f"the ad server received the creative with no media file under its typed creative: {asset!r}"
    )


@then(parsers.parse('the ad server receives the inline creative "{creative_id}"'))
def then_ad_server_receives_inline_creative(ctx: dict, creative_id: str) -> None:
    """The inline creative reached the ad server, named by the id the buyer gave it.

    A package's inline creatives are written to the library, assigned, and then pushed to
    the ad server; a seller that stops after the first two answers the buyer success and
    reads the assignment back, and the creative never serves. The push is observable only at
    the adapter boundary, so this reads the same ``uploaded_adapter_assets`` seam as the
    clickthrough Thens: the adapter mock's calls in process, the ad server's own audit
    receipts on e2e_rest. The asset dict carries ``creative_id``
    (``_build_adapter_asset_from_creative``), so the assertion names THIS creative rather
    than accepting any upload.
    """
    received = [asset.get("creative_id") for asset in ctx["env"].uploaded_adapter_assets()]
    assert creative_id in received, (
        f"the ad server was never handed inline creative {creative_id!r}; it received {received!r}. "
        f"The creative is in the library and assigned, but nothing pushed it to the ad server."
    )


@then("the ad server receives that creative with no clickthrough")
def then_ad_server_receives_no_clickthrough(ctx: dict) -> None:
    """The MUST NOT as an outcome: a url the manifest never identified is not guessed at.

    ``core/assets/url-asset.json``: "When neither ``url_type`` nor a format-side role is
    available, receivers MUST NOT silently pick a mechanism." The creative ships a url asset
    under an ``asset_group_id`` the vocabulary registry does not define, with no ``url_type``
    -- so sending it to the ad server as the click destination would be that pick.

    THE UPLOAD IS STILL ASSERTED, which is what stops this passing for the wrong reason: a
    creative refused upstream also reaches the ad server with no clickthrough, and that would
    make the absence true while grading nothing. Through the same
    ``uploaded_adapter_assets`` seam as its positive sibling.
    """
    uploaded = ctx["env"].uploaded_adapter_assets()
    assert uploaded, (
        "the create never uploaded the creative, so the missing clickthrough is not evidence "
        "of anything -- the asset gate or the closed set refused it first"
    )
    asset = uploaded[-1]
    assert not asset.get("click_url"), (
        f"the ad server was given click_url={asset['click_url']!r} for a url asset the "
        f"manifest never identified as the click destination -- that is the mechanism guess "
        f"core/assets/url-asset.json forbids"
    )


@given(parsers.parse('a selectable two-channel bundle with collection mode "{mode}"'))
def selectable_bundle(ctx: dict, mode: str) -> None:
    _set_collection_bundle(ctx, ["retro", "classic"])
    selection: dict = {"mode": mode}
    if mode == "selected":
        selection["collections"] = [{"publisher_domain": "owner.example", "collection_ids": ["retro"]}]
    _first_package(ctx)["targeting_overlay"] = {"collection_selection": selection}


@then(parsers.parse('the package names the committed channels "{channels}"'))
def committed_channels(ctx: dict, channels: str) -> None:
    package = wire_entry(ctx, "packages", index=0)
    assert package["targeting_overlay"]["collection_selection"] == {
        "mode": "selected",
        "collections": [{"publisher_domain": "owner.example", "collection_ids": channels.split(",")}],
    }


def _set_collection_bundle(ctx: dict, channels: list[str]) -> None:
    product = ctx["default_product"]
    product.collections = [{"publisher_domain": "owner.example", "collection_ids": channels}]
    product.collection_targeting_allowed = True
    ctx["env"].get_session().commit()


@given("a selectable bundle containing retro, classic and live channels")
def three_channel_bundle(ctx: dict) -> None:
    _set_collection_bundle(ctx, ["retro", "classic", "live"])
    _first_package(ctx)["targeting_overlay"] = {"collection_selection": {"mode": "default"}}


@when("the buyer includes retro and classic but excludes classic on the booked package")
def narrow_booked_bundle(ctx: dict) -> None:
    from unittest.mock import patch

    from fastmcp.client.client import CallToolResult

    from tests.bdd.steps.generic._dispatch import dispatch_via_client

    package_id = wire_entry(ctx, "packages", index=0)["package_id"]
    ctx["booked_package_id"] = package_id
    lists = {"include": ["retro", "classic"], "exclude": ["classic"]}

    async def governance_agent(*, arguments, **kwargs):
        key = arguments["list_id"]
        return CallToolResult(
            content=[],
            meta=None,
            structured_content={
                "list": {"list_id": key, "name": key},
                "collections": [
                    {"name": name, "publisher_domain": "owner.example", "collection_id": name} for name in lists[key]
                ],
            },
        )

    ref = {"agent_url": "https://governance.example/mcp", "auth_token": "test-delegated-token"}
    overlay = {
        "collection_list": {**ref, "list_id": "include"},
        "collection_list_exclude": {**ref, "list_id": "exclude"},
    }
    with patch("src.core.collection_list_resolver.call_mcp_tool", side_effect=governance_agent):
        dispatch_via_client(
            ctx,
            "update_media_buy",
            {
                "account": ctx["env"].default_account_reference().model_dump(mode="json"),
                "idempotency_key": uuid.uuid4().hex,
                "media_buy_id": wire_field(ctx, "media_buy_id"),
                "packages": [{"package_id": package_id, "targeting_overlay": overlay}],
            },
        )
    assert not ctx["result"].is_error, ctx["result"]


@then("the seller persists only the retro channel on that package")
def persisted_channel(ctx: dict) -> None:
    from src.core.database.models import MediaPackage

    env = ctx["env"]
    env.get_session().expire_all()
    package = env.get_one(MediaPackage, package_id=ctx["booked_package_id"])
    overlay = package.package_config["targeting_overlay"]
    assert overlay["collection_selection"] == {
        "mode": "selected",
        "collections": [{"publisher_domain": "owner.example", "collection_ids": ["retro"]}],
    }
    assert overlay.get("collection_list") is None
    assert overlay.get("collection_list_exclude") is None
