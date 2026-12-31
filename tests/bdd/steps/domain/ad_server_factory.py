"""Steps on the buy a scenario just created: change its budget, and read it in a delivery report (#2523)."""

from __future__ import annotations

from pytest_bdd import then, when

from tests.bdd.steps._outcome_helpers import (
    capture_created_media_buy,
    wire_dict,
    wire_field,
)
from tests.bdd.steps.generic._dispatch import dispatch_request


@when("the Buyer Agent changes the budget of the media buy it just created")
def when_change_created_buy_budget(ctx: dict) -> None:
    """Change the budget of the buy's first package, ids read off the create response's wire.

    A budget change is an action every non-terminal status offers (``update_budget``), so the
    request reaches the adapter whatever status create left the buy in.
    ``apply_required_update_fields`` owns the update's required account and idempotency key.
    """
    from tests.bdd.steps.domain.uc003_update_media_buy import apply_required_update_fields

    media_buy_id = capture_created_media_buy(ctx)
    # The create's answer, which a read-back of the update compares the stored buy with.
    ctx.setdefault("created_buy", wire_dict(ctx))
    package_id = wire_field(ctx, "packages")[0]["package_id"]
    update = {"media_buy_id": media_buy_id, "packages": [{"package_id": package_id, "budget": 1500}]}
    dispatch_request(ctx, **apply_required_update_fields(ctx, update))


@then("the delivery report covers the media buy it just created")
def then_delivery_reports_created_buy(ctx: dict) -> None:
    """``media_buy_deliveries`` reports the created buy and nothing else, read off the wire."""
    media_buy_id = ctx["created_media_buy_id"]
    reported = [delivery.get("media_buy_id") for delivery in wire_field(ctx, "media_buy_deliveries")]
    assert reported == [media_buy_id], f"delivery reported {reported!r}, not the created buy {media_buy_id!r}"
