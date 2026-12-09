"""Buyer-visible product policy aggregation, using real committed effects."""

from pytest_bdd import given, parsers, then

from tests.bdd.steps._outcome_helpers import WIRE_MISSING, wire_field, wire_lookup


@given(
    parsers.parse(
        'the selected products have review modes "{modes}" with tenant review {tenant_review} '
        "and connection review {connection_review}"
    )
)
def given_selected_product_review(ctx: dict, modes: str, tenant_review: str, connection_review: str) -> None:
    request, product_ids = ctx["env"].product_review_request(
        modes.split(","), tenant_required=tenant_review == "true", connection_required=connection_review == "true"
    )
    request["idempotency_key"] = ctx["request_kwargs"]["idempotency_key"]
    ctx["request_kwargs"] = request
    ctx["review_product_ids"] = product_ids
    assert ctx["env"].product_review_effects() == {"buys": [], "placements": [], "bookings": []}


@then(parsers.parse('product policy returns "{status}" with the corresponding real booking effects'))
def then_product_review_effects(ctx: dict, status: str) -> None:
    assert wire_field(ctx, "status") == status
    effects = ctx["env"].product_review_effects()
    assert len(effects["buys"]) == 1
    if status == "submitted":
        task_id = wire_field(ctx, "task_id")
        assert isinstance(task_id, str) and task_id
        assert wire_lookup(ctx, "media_buy_id") is WIRE_MISSING
        task = ctx["env"].product_review_task(task_id)
        assert task["status"] == "requires_approval"
        assert task["owner"] == "system"
        assert task["tool"] == "create_media_buy"
        assert task["buy_id"] == effects["buys"][0][0]
        assert effects["buys"][0][1] == "pending_approval"
        assert effects["placements"] == []
        assert effects["bookings"] == []
    else:
        assert status == "completed"
        assert wire_field(ctx, "media_buy_id") == effects["buys"][0][0]
        assert len(effects["bookings"]) == 1


@then(parsers.parse("the invalid selected product at position {position:d} is refused before booking"))
def then_invalid_product_review(ctx: dict, position: int) -> None:
    ctx["result"].assert_wire_error("CONFIGURATION_ERROR", recovery="terminal", field="implementation_config")
    details = ctx["result"].wire_error_details("CONFIGURATION_ERROR")
    assert details["product_id"] == ctx["review_product_ids"][position]
    assert ctx["env"].product_review_effects() == {"buys": [], "placements": [], "bookings": []}


@then(parsers.parse("the product-review creative library contains {count:d} creatives"))
def then_product_review_creative_library(ctx: dict, count: int) -> None:
    stored = ctx["env"].product_review_creative_ids()
    assert len(stored) == count
    if count:
        requested = ctx["request_kwargs"]["packages"][0]["creatives"]
        assert stored == sorted(creative["creative_id"] for creative in requested)


@given("the selected product has no target zones")
def given_no_target_zones(ctx: dict) -> None:
    ctx["env"].remove_target_zones(ctx["review_product_ids"][0])


@then("the seller has no media buy, placement or booking receipt")
def then_no_booking(ctx: dict) -> None:
    assert ctx["env"].product_review_effects() == {"buys": [], "placements": [], "bookings": []}
