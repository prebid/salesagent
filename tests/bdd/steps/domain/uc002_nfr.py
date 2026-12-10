"""BDD step definitions for UC-002: Create Media Buy — NFR scenarios.

Covers non-functional requirements:
- nfr-001: Security hardening (auth, rate limiting, payload size)
- nfr-003: Audit logging (protocol, approval, adapter)
- nfr-004: Response latency SLA
- nfr-006: Minimum order size enforcement

"""

from __future__ import annotations

import uuid

from pytest_bdd import given, parsers, then

from tests.bdd.steps._outcome_helpers import payload_or_none, require_payload
from tests.bdd.steps.generic._dispatch import dispatch_request
from tests.factories.mint import mint

# ═══════════════════════════════════════════════════════════════════════
# GIVEN steps — NFR preconditions
# ═══════════════════════════════════════════════════════════════════════


@given("the tenant has minimum order size requirements")
def given_tenant_has_min_order(ctx: dict) -> None:
    """Assert the tenant's CurrencyLimit has min_package_budget configured.

    TenantFactory auto-creates CurrencyLimit with min_package_budget=100.00,
    so this step verifies the precondition rather than creating new data.
    """
    env = ctx["env"]
    env._commit_factory_data()

    cl = env.get_currency_limit("USD")
    assert cl is not None, f"No CurrencyLimit(USD) for tenant {env._tenant_id} — TenantFactory should auto-create one"
    assert cl.min_package_budget is not None and cl.min_package_budget > 0, (
        f"CurrencyLimit.min_package_budget is {cl.min_package_budget} — expected a positive minimum order size"
    )
    ctx["min_package_budget"] = cl.min_package_budget


@given("the package budget is below the minimum")
def given_budget_below_minimum(ctx: dict) -> None:
    """Set each package budget to 1 cent below min_package_budget.

    Requires 'the tenant has minimum order size requirements' to run first
    (sets ctx["min_package_budget"]).
    """
    from decimal import Decimal

    min_budget = ctx.get("min_package_budget")
    assert min_budget is not None, (
        "min_package_budget not in ctx — 'the tenant has minimum order size requirements' Given step must run first"
    )
    below_min = float(Decimal(str(min_budget)) - Decimal("0.01"))
    kwargs = ctx.get("request_kwargs", {})
    for pkg in kwargs.get("packages", []):
        pkg["budget"] = below_min


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — NFR enforcement (restructured scenarios)
# ═══════════════════════════════════════════════════════════════════════


# The wire codes that mean "rejected for authentication". AUTH_MISSING and
# AUTH_INVALID are the v3.1.1 split of the deprecated AUTH_REQUIRED
# (#2092); AUTH_REQUIRED itself stays listed because it remains
# emittable per CODE_TABLE and a scenario must not start passing merely because
# production still emits the older alias.
_AUTH_REJECTION_CODES = frozenset({"AUTH_MISSING", "AUTH_INVALID", "AUTH_REQUIRED"})


@then("the operation should fail with authentication error")
def then_fail_with_auth_error(ctx: dict) -> None:
    """Assert the operation was rejected for authentication, before business logic.

    Two genuinely different outcomes satisfy this, and only one of them has a
    wire envelope:

    * the server rejected the request -> the WIRE carries an auth code. Read the
      envelope, not a reconstructed exception (salesagent-3dawm.18).
    * the client could not even send it -> a real in-process ``TypeError``,
      because a null auth token cannot be serialized into an HTTP header (E2E).
      There is no wire at all here, so ``ctx["error"]`` legitimately holds the
      actual exception.
    """
    result = ctx.get("result")
    code = result.wire_error_code() if result is not None else None
    if code is not None:
        assert code in _AUTH_REJECTION_CODES, (
            f"expected an authentication rejection on the wire, got {code!r}. "
            f"Expected one of {sorted(_AUTH_REJECTION_CODES)}"
        )
        result.assert_wire_error(code)
        return

    error = ctx.get("error")
    assert error is not None, (
        "Expected an authentication error but no error was recorded — the request succeeded despite invalid credentials"
    )
    assert isinstance(error, TypeError) and "Header value" in str(error), (
        "no wire error envelope was captured, so the only remaining acceptable outcome is the "
        f"E2E null-token header failure — got {type(error).__name__}: {error}"
    )


@then("no adapter calls should have been made")
def then_no_adapter_calls(ctx: dict) -> None:
    """Assert the adapter was never called — proving auth blocked before business logic."""
    assert ctx["env"].adapter_create_calls() == 0, "unauthenticated request reached the booking executor"


@then("the error should indicate minimum spend requirement")
def then_error_minimum_spend(ctx: dict) -> None:
    """Assert the wire refusal is BUDGET_TOO_LOW, pointed at the refused package budget.

    enums/error-code.json: BUDGET_TOO_LOW is "Budget is below the seller's minimum". The
    code is the assertion; the buyer-facing sentence is a function of it through
    CODE_TABLE, so reading the message for "minimum" graded the table, not the seller.
    """
    ctx["result"].assert_wire_error("BUDGET_TOO_LOW", field="packages[0].budget")


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — NFR-001: Security hardening (legacy — dispatch-in-Then)
# ═══════════════════════════════════════════════════════════════════════


@then("the system should validate authentication before any business logic")
def then_auth_before_business_logic(ctx: dict) -> None:
    """Assert authentication is the first gate before any business logic.

    Sends a SECOND request with invalid credentials (no principal_id) THROUGH
    THE WIRE (the parametrized transport) and verifies: (1) the wire envelope
    carries the AUTH_MISSING error code (absent credential — no principal_id
    resolved at all), and (2) no adapter calls were made — proving auth blocks
    before business logic side effects.

    Per the Error Verification Policy (tests/CLAUDE.md), this asserts on the
    wire envelope, not a reconstructed exception. Split from the deprecated
    AUTH_REQUIRED to AUTH_MISSING/AUTH_INVALID per v3.1.1 error-code.json
    (#2092; a prior reversal flipped AUTH_TOKEN_INVALID ->
    AUTH_REQUIRED, now split again); the "Principal ID not found" message
    still holds.
    """
    from src.core.schemas import CreateMediaBuyRequest

    env = ctx["env"]

    # First, verify the original request (with valid creds) was not rejected for
    # auth. Graded on the wire code, not on the class of a reconstructed
    # exception (salesagent-3dawm.18). The payload itself is read through the
    # transport-generic accessor (#1802) rather than ctx["response"], so the
    # fallback branch below holds identically on every transport.
    resp = payload_or_none(ctx)
    result = ctx.get("result")
    first_code = result.wire_error_code() if result is not None else None
    if first_code is not None:
        assert first_code not in _AUTH_REJECTION_CODES, (
            f"Authentication failed despite valid credentials: wire code {first_code!r}"
        )
    elif ctx.get("error") is None:
        assert resp is not None, "Expected either a response or an error"

    before = env.adapter_create_calls()

    # Build a valid request so we test auth, not Pydantic parsing
    request_kwargs = ctx.get("request_kwargs", {})
    req = CreateMediaBuyRequest(**request_kwargs)

    # Exercise the same transport without credentials.
    auth_ctx: dict = {k: ctx[k] for k in ("env", "transport", "e2e_config") if k in ctx}
    dispatch_request(auth_ctx, req=req, credential=env.credential(token=None))

    result = auth_ctx.get("result")
    assert result is not None, "dispatch_request did not produce a TransportResult for the invalid-identity request"
    # recovery omitted -> defaults to the pinned AUTH_MISSING enum (correctable). Do not
    # pass an explicit recovery= that shadows the pinned enum (#1417: superseded
    # the earlier terminal override; the pinned enum is the single source of truth).
    result.assert_wire_error("AUTH_MISSING")

    assert env.adapter_create_calls() == before, "invalid credentials reached the booking executor"


@then("the system should enforce rate limiting on the endpoint")
def then_rate_limiting_enforced(ctx: dict) -> None:
    """Assert rate limiting is enforced on create_media_buy.

    Sends a rapid follow-up request and asserts it is rejected with
    AdCPRateLimitError. Production should reject when the threshold is
    exceeded, but no rate-limiting middleware exists yet.

    FIXME: Implement rate limiting middleware for create_media_buy.
    """
    from copy import deepcopy

    from src.core.schemas import CreateMediaBuyRequest

    # The original request already succeeded (from the When step).
    resp = require_payload(ctx)

    # Make a rapid follow-up call THROUGH THE WIRE to trigger rate limiting.
    # The follow-up needs a FRESH idempotency_key — reusing the original's
    # would replay the cached success instead of exercising a second real
    # request. Dispatching through the parametrized transport means a
    # rate-limit gate (when implemented) would surface as a RATE_LIMITED wire
    # envelope on a2a/mcp/rest.
    request_kwargs = deepcopy(ctx.get("request_kwargs", {}))
    request_kwargs["idempotency_key"] = mint(f"bdd-key-{uuid.uuid4().hex}")
    req = CreateMediaBuyRequest(**request_kwargs)

    rate_ctx: dict = {k: ctx[k] for k in ("env", "transport", "e2e_config") if k in ctx}
    dispatch_request(rate_ctx, req=req)

    # Gap preserved: production never emits RATE_LIMITED, so the follow-up
    # succeeds (or fails for an unrelated reason) and no RATE_LIMITED wire
    # envelope is produced. assert_wire_error then fails — proving the gap —
    # exactly as the hand-rolled envelope read did. RATE_LIMITED is a canonical
    # pinned code, so the assertion grades the wire rather than hard-failing on
    # an unknown code.
    #
    # SPEC-PRODUCTION GAP: rate limiting is not implemented. The rapid follow-up
    # is not rejected with a RATE_LIMITED envelope — AdCPRateLimitError exists as
    # a class but is never raised — so this assertion fails, which IS the gap.
    # FIXME: implement rate limiting middleware for create_media_buy.
    result = rate_ctx.get("result")
    assert result is not None, "Expected a dispatched follow-up result in rate_ctx"
    result.assert_wire_error("RATE_LIMITED")


@then("the system should validate payload size limits")
def then_payload_size_limits(ctx: dict) -> None:
    """Assert payload size limits are enforced.

    Sends a request with an oversized order_name payload and asserts it is
    rejected with a payload-too-large error. Production has no ASGI middleware
    that checks content-length or rejects oversized request bodies.

    FIXME: Implement payload size validation middleware.

    Note: PAYLOAD_TOO_LARGE is not a canonical AdCP error code in the pinned
    enum, so assert_wire_error() cannot be used here — the assertion inspects
    the raw wire envelope (and any dispatch error) for a payload-size rejection.
    """
    import uuid
    from copy import deepcopy

    from src.core.schemas import CreateMediaBuyRequest

    # Build a request with an oversized field to trigger payload validation.
    # A 1 MB order_name string simulates an oversized body. Dispatching through
    # the parametrized transport means a content-length / payload-size gate
    # (when implemented) would surface as a wire rejection on a2a/mcp/rest.
    request_kwargs = deepcopy(ctx.get("request_kwargs", {}))
    request_kwargs["order_name"] = mint(f"oversize-{uuid.uuid4().hex[:8]}-{'X' * (1024 * 1024)}")
    req = CreateMediaBuyRequest(**request_kwargs)

    payload_ctx: dict = {k: ctx[k] for k in ("env", "transport", "e2e_config") if k in ctx}
    dispatch_request(payload_ctx, req=req)

    # Gap preserved: no ASGI middleware checks content-length, so the oversized
    # body is accepted and no payload-size rejection appears on the wire (nor in
    # any dispatch error). Inspect both the wire envelope and a transport error.
    # Graded on the CODE alone, on both halves. The six message-substring branches this
    # replaces ("payload" / "too large" / "content-length", against errors[0].message and
    # against str(dispatch_error)) were prose pins: the sentence is a function of the code
    # through CODE_TABLE, so they added no signal the code does not already carry — and a
    # rejection that emitted the right sentence under the WRONG code would have passed them.
    # Keeps the wire_error_envelope read, which is a sanctioned ERROR-wire reader.
    payload_rejected = False
    result = payload_ctx.get("result")
    error_object = result.wire_error_object() if result is not None else None
    if error_object is not None and error_object.get("code") == "PAYLOAD_TOO_LARGE":
        payload_rejected = True
    dispatch_error = payload_ctx.get("error")
    if dispatch_error is not None and getattr(dispatch_error, "error_code", "") == "PAYLOAD_TOO_LARGE":
        payload_rejected = True

    assert payload_rejected, (
        "SPEC-PRODUCTION GAP: Payload size validation not implemented. "
        "Sent a request with a 1 MB order_name through the wire — not rejected for payload size. "
        "No ASGI middleware checks content-length for oversized bodies. "
        "FIXME"
    )


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — NFR-003: Audit logging
# ═══════════════════════════════════════════════════════════════════════


@then("the system should log the protocol audit entry")
def then_protocol_audit_logged(ctx: dict) -> None:
    """Read the protocol audit entry persisted by the seller."""
    from tests.bdd.steps._outcome_helpers import assert_audit_logged

    assert_audit_logged(ctx, operation_substring="create_media_buy")


@then("the approval decision should be logged")
def then_approval_logged(ctx: dict) -> None:
    """Read the persisted approval decision for this booking."""
    from tests.bdd.steps._outcome_helpers import assert_audit_approval_logged

    assert_audit_approval_logged(ctx)


@then("the adapter execution should be logged")
def then_adapter_execution_logged(ctx: dict) -> None:
    """Read the booking execution receipts for this decision."""
    from tests.bdd.steps._outcome_helpers import assert_audit_adapter_logged

    assert_audit_adapter_logged(ctx)


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — NFR-004: Response latency
# ═══════════════════════════════════════════════════════════════════════


@then(parsers.parse("the response should be returned within {seconds:d} seconds (p95)"))
def then_response_within_sla(ctx: dict, seconds: int) -> None:
    """NFR-004: the create answered as a completed synchronous success, inside the bound.

    The answer must be the created buy, not a fast refusal: the synchronous success with
    ``media_buy_id`` and the requested ``packages``, whose wire status is ``completed``, the
    pinned task status for "Done immediately" (create_media_buy.mdx, "Asynchronous
    Operations"). ``success`` is not a member of enums/task-status.json.

    One dispatch is one sample, so this grades that sample against the bound rather than a
    percentile: a create that takes longer than the p95 bound on its own fails here. The
    time is the When's wall time from dispatch to the recorded result, on the scenario's
    transport.

    The step used to assert instead that the adapter was not called on the request thread.
    That is a design the pin does not require, measured no time at all, and failed a seller
    that answers in milliseconds.
    """
    from tests.bdd.steps.domain.uc002_invariants import then_media_buy_created

    then_media_buy_created(ctx)
    elapsed = ctx["create_response_seconds"]
    assert elapsed <= seconds, f"the create took {elapsed:.2f}s, over the {seconds}s NFR-004 bound"


# ═══════════════════════════════════════════════════════════════════════
# THEN steps — NFR-006: Minimum order size
# ═══════════════════════════════════════════════════════════════════════


@then("the system should validate budget against minimum order requirements")
def then_budget_validated_against_min_order(ctx: dict) -> None:
    """Assert budget enforcement works by testing the rejection path.

    The happy path (budget >= minimum, original request succeeded) is
    tautological — it only proves the budget was already adequate.
    True enforcement verification requires a budget BELOW the minimum
    triggering a specific rejection.

    This step:
    1. Verifies the original request succeeded (budget was adequate).
    2. Makes a SECOND call with budget below min_package_budget THROUGH THE WIRE.
    3. Asserts the wire rejection contains "minimum spend" (or code
       BUDGET_EXCEEDED) — proving the enforcement mechanism actually fires.

    Dispatches the low-budget request through the parametrized transport
    (a2a/mcp/rest), so budget enforcement is verified on the wire — not on a
    reconstructed exception (tests/CLAUDE.md Error Verification Policy).
    """
    from copy import deepcopy
    from decimal import Decimal

    from src.core.schemas import CreateMediaBuyRequest

    min_budget = ctx.get("min_package_budget")
    assert min_budget is not None, (
        "min_package_budget not in ctx — 'the tenant has minimum order size requirements' Given step must run first"
    )

    # Step 1: Original request should have succeeded (budget >= min)
    resp = payload_or_none(ctx)
    error = ctx.get("error")
    assert resp is not None and error is None, (
        f"Expected the original request to succeed (budget >= min_package_budget), but got error: {error}"
    )

    # Step 2: Build a second request with budget below minimum to test enforcement
    request_kwargs = deepcopy(ctx.get("request_kwargs", {}))
    below_min = float(Decimal(str(min_budget)) - Decimal("0.01"))
    if "packages" in request_kwargs:
        for pkg in request_kwargs["packages"]:
            pkg["budget"] = below_min

    low_budget_req = CreateMediaBuyRequest(**request_kwargs)

    # Dispatch the second request through the wire (transport-independent).
    low_budget_ctx: dict = {k: ctx[k] for k in ("env", "transport", "e2e_config") if k in ctx}
    dispatch_request(low_budget_ctx, req=low_budget_req)

    # Step 3: Assert the specific minimum spend rejection on the wire envelope.
    # Production routes a minimum-spend shortfall through AdCPBudgetTooLowError
    # (financial_validation.raise_if_validation_failed selects the subclass by
    # failure kind), so the canonical pinned wire code is BUDGET_TOO_LOW with a
    # message "...does not meet the minimum spend requirement...". BUDGET_EXCEEDED
    # is a distinct failure kind (daily-spend ceiling), not this path — asserting
    # code + message together is stricter than the old disjunctive OR-check.
    result = low_budget_ctx.get("result")
    assert result is not None, "dispatch_request did not produce a TransportResult for the low-budget request"
    result.assert_wire_error("BUDGET_TOO_LOW")


# ═══════════════════════════════════════════════════════════════════════
# nfr-highvalue: >$10k high-value Seller alert (#1417)
# ═══════════════════════════════════════════════════════════════════════


@given("the Seller observes high-value audit alerts")
def given_observe_high_value_alerts(ctx: dict) -> None:
    """Register a receiver for the seller's high-value alerts."""
    ctx["seller_audit_alerts"] = ctx["env"].observe_seller_audit_alerts()


@then("a high-value alert should be sent to the Seller")
def then_high_value_alert_sent(ctx: dict) -> None:
    """Observe the committed pending decision and its matching seller alert."""
    from decimal import Decimal

    from src.core.database.models import WebhookDeliveryRecord

    env = ctx["env"]
    [decision] = env.get_audit_logs("create_media_buy_pending_approval")
    assert decision.success and Decimal(str(decision.details["budget"])) > 10_000
    [pending] = env.media_buys_awaiting_approval()
    assert decision.details["media_buy_id"] == pending.media_buy_id

    operation = "*Operation:*\ncreate_media_buy_pending_approval"
    matching = [
        payload
        for payload in ctx["seller_audit_alerts"]()
        if any(
            field.get("text") == operation
            for attachment in payload.get("attachments", [])
            for block in attachment.get("blocks", [])
            for field in block.get("fields", [])
        )
    ]
    assert len(matching) == 1, f"expected one seller alert for the pending booking, received {matching!r}"
    [delivery] = [
        row
        for row in env.query(WebhookDeliveryRecord, tenant_id=env.tenant_id, event_type="slack.audit_log")
        if row.payload == matching[0]
    ]
    assert delivery.status == "delivered" and delivery.delivered_at is not None
