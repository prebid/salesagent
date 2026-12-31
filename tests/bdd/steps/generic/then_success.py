"""Check status, fields and sandbox flags on the captured success response."""

from __future__ import annotations

from pytest_bdd import parsers, then

from tests.bdd.steps._outcome_helpers import wire_absent, wire_absent_or_false, wire_dict, wire_field
from tests.bdd.steps.generic.then_media_buy import then_no_media_buy_persisted as _then_no_media_buy_persisted


# ── No-persistence assertion (all-or-nothing failure) ────────────────────
# then_media_buy.py is a helper module that is not registered as a pytest-bdd
# plugin (its other steps duplicate domain-file steps). Re-expose only the
# no-persistence assertion here, in a registered module, delegating to the
# single implementation (DRY) so adapter-failure scenarios (UC-002 ext-j) can
# assert the all-or-nothing rollback on the wire.
@then("no media buy record should be persisted in the database")
@then("no media buy record should be persisted")
def then_no_media_buy_record_persisted(ctx: dict) -> None:
    """Assert no new media buy was persisted (delegates to then_media_buy)."""
    _then_no_media_buy_persisted(ctx)


# ── Response status ──────────────────────────────────────────────────


@then(parsers.parse('the response status should be "{status}"'))
def then_response_status(ctx: dict, status: str) -> None:
    """The protocol envelope requires an explicit status even for synchronous results."""
    actual = wire_field(ctx, "status")
    assert actual == status, f"Expected status '{status}', got '{actual}'"


# ── Response contains field ──────────────────────────────────────────


@then(parsers.parse('the response should contain "{field}" array'))
def then_response_contains_array(ctx: dict, field: str) -> None:
    """Require an array on the wire."""
    value = wire_field(ctx, field)
    assert isinstance(value, list), f"Expected '{field}' to be a list, got {type(value)}"


@then(parsers.parse('the response should have "{field}" absent or false'))
def then_field_absent_or_false(ctx: dict, field: str) -> None:
    """The wire omits ``field`` or carries ``false``; any other value claims what did not happen."""
    wire_absent_or_false(ctx, field)


# ── Sandbox flag assertions ──────────────────────────────────────────


@then("the response should include sandbox equals true")
def then_sandbox_true(ctx: dict) -> None:
    """Assert the response the buyer received carries ``sandbox: true`` on the wire."""
    sandbox = wire_field(ctx, "sandbox")
    assert sandbox is True, f"Expected sandbox: true on the wire, got {sandbox!r}"


@then("the response should not include a sandbox field")
def then_no_sandbox_field(ctx: dict) -> None:
    """An explicit JSON null also violates the absence requirement."""
    wire_absent(ctx, "sandbox")


# ── Natural-key sandbox resolution (UC-002 sandbox-natural-key) ───────


@then("the reference should resolve to the sandbox account for that brand and operator")
def then_natural_key_resolves_to_sandbox(ctx: dict) -> None:
    """Assert the natural-key reference resolved to a sandbox account on success.

    BR-RULE-209 INV-8: a brand+operator+sandbox:true reference resolves to the
    sandbox account WITHOUT prior provisioning. The create must succeed (no
    error) and the response must carry the resolved media buy.
    """
    assert "error" not in ctx, (
        f"Expected the natural-key reference to resolve to a sandbox account, but the create failed: "
        f"{ctx.get('error')!r}"
    )
    resp = wire_dict(ctx)
    media_buy_id = resp.get("media_buy_id")
    assert media_buy_id, f"Expected a media_buy_id from the sandbox-account create, got {media_buy_id!r}"


# then_no_real_orders_created is DELETED, and its two scenario lines in
# BR-UC-002-create-media-buy.feature are collapsed onto "the response should include
# sandbox equals true", which both scenarios already carried on the line above.
#
# It was a character-for-character duplicate of then_sandbox_true: wire_dict(ctx)
# followed by ``assert resp.get("sandbox") is True``, differing only in its
# Gherkin sentence and its error message. The duplicate-step guard
# (tests/unit/test_architecture_bdd_no_duplicate_steps.py) did not catch it because it
# fires at THREE identical bodies, so a pair is invisible to it.
#
# Nothing that was observed stops being observed. Its two binders,
# @T-UC-002-sandbox-happy and @T-UC-002-sandbox-natural-key, are xfailed on every
# transport in the box run, so the collapse changes no grading -- and on the day they
# graduate, the sandbox flag they assert is graded by the step that owns it.
