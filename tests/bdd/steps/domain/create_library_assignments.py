"""Canonical library assignment outcomes, read from real wire and durable effects."""

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import wire_field
from tests.bdd.steps.generic._dispatch import dispatch_request


@given("a real seller with an approved library creative and an image product")
def given_real_library_request(ctx: dict) -> None:
    ctx["env"].prepare_library_request()


@when(parsers.parse('the buyer creates the buy using "{source}" library assignments'))
def when_create_library_assignment(ctx: dict, source: str) -> None:
    dispatch_request(ctx, **ctx["env"].request_for(source))


@then("the created package reports its library creative assignment")
def then_library_assignment_on_wire(ctx: dict) -> None:
    packages = wire_field(ctx, "packages")
    assignments = packages[0].get("creative_assignments") or []
    assert sorted(term["creative_id"] for term in assignments) == sorted(ctx["env"].library_ids)


@then("the library creative is durably assigned and trafficked once")
def then_library_assignment_effects(ctx: dict) -> None:
    ctx["env"].assert_assigned_and_trafficked(wire_field(ctx, "media_buy_id"))


@then("the missing library creative is refused without commercial effects")
def then_missing_library_refused(ctx: dict) -> None:
    ctx["result"].assert_wire_error("CREATIVE_NOT_FOUND", recovery="correctable")
    assert ctx["env"].commercial_state() == ctx["env"].before


@then("the package retains the requested canonical assignment terms")
def then_canonical_terms(ctx: dict) -> None:
    assignments = wire_field(ctx, "packages")[0]["creative_assignments"]
    assert len(assignments) == len(ctx["env"].expected_terms)
    for assignment in assignments:
        ctx["env"].assert_wire_terms(assignment)
    assert wire_field(ctx, "media_buy_status") != "pending_creatives"
    ctx["env"].assert_canonical_terms(wire_field(ctx, "media_buy_id"))


@then(parsers.parse('the canonical assignment is refused with "{code}" and no commercial effects'))
def then_canonical_refused(ctx: dict, code: str) -> None:
    ctx["result"].assert_wire_error(code)
    assert ctx["env"].commercial_state() == ctx["env"].before


@when("the seller approves the held canonical buy")
def when_approve_canonical(ctx: dict) -> None:
    env = ctx["env"]
    (buy,) = env.media_buys_awaiting_approval()
    ctx["media_buy_id"] = buy.media_buy_id
    assert env.commercial_state()["bookings"] == 0
    assert env.commercial_state()["uploads"] == ()
    approval = env.approve_pending_media_buy()
    assert approval.ok, approval


@when("the buyer reads the persisted canonical buy")
def when_poll_canonical(ctx: dict) -> None:
    from src.core.schemas import GetMediaBuysRequest

    media_buy_id = ctx.get("media_buy_id") or wire_field(ctx, "media_buy_id")
    dispatch_request(ctx, req=GetMediaBuysRequest(media_buy_ids=[media_buy_id], account=ctx["env"]._request["account"]))


@then("the readback retains and traffics the canonical assignment")
def then_canonical_readback(ctx: dict) -> None:
    buy = wire_field(ctx, "media_buys")[0]
    approvals = buy["packages"][0]["creative_approvals"]
    assert sorted(approval["creative_id"] for approval in approvals) == sorted(ctx["env"].library_ids)
    assert all(approval["approval_status"] == "approved" for approval in approvals)
    assert buy["status"] != "pending_creatives"
    ctx["env"].assert_assigned_and_trafficked(buy["media_buy_id"])
    ctx["env"].assert_canonical_terms(buy["media_buy_id"])


@then("GAM received no booking or creative assignment write")
def then_no_gam_assignment_write(ctx: dict) -> None:
    ctx["env"].assert_no_gam_write()


@then("the held buy already contains its materialized inline assignment")
def then_inline_materialized_before_review(ctx: dict) -> None:
    assert wire_field(ctx, "status") == "submitted"
    ctx["env"].assert_pending_inline_assignments()
