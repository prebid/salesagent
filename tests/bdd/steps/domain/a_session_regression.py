"""Real-state inputs and wire oracles for the session-ownership regressions."""

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import capture_created_media_buy, wire_dict, wire_field
from tests.bdd.steps.generic._dispatch import dispatch_package_update


@given(parsers.parse("the created buy's configured delivery is {impressions:d} impressions and {spend:g} spend"))
def given_created_buy_delivery(ctx: dict, impressions: int, spend: float) -> None:
    [package] = wire_field(ctx, "packages")
    ctx["env"].set_adapter_response(
        media_buy_id=capture_created_media_buy(ctx),
        package_id=package["package_id"],
        impressions=impressions,
        spend=spend,
    )


@then(parsers.parse("the created buy's delivery totals are {impressions:d} impressions and {spend:g} spend"))
def then_created_buy_delivery(ctx: dict, impressions: int, spend: float) -> None:
    [buy] = wire_field(ctx, "media_buy_deliveries")
    assert buy["media_buy_id"] == ctx["created_media_buy_id"]
    assert buy["totals"]["impressions"] == impressions
    assert buy["totals"]["spend"] == spend
    [package] = buy["by_package"]
    assert package["package_id"] == next(iter(ctx["created_package_ids"].values()))
    assert (package["impressions"], package["spend"]) == (impressions, spend)


@given("the existing buy is active and the Mock seller requires review for updates")
def given_mock_review(ctx: dict) -> None:
    ctx["env"].require_mock_update_review(ctx["existing_media_buy"].media_buy_id)


@when(parsers.parse("the buyer requests a {budget:g} budget for the existing package"))
def when_update_existing_package(ctx: dict, budget: float) -> None:
    buy = ctx["existing_media_buy"]
    package = ctx["existing_package"]
    dispatch_package_update(ctx, media_buy_id=buy.media_buy_id, package_id=package.package_id, budget=budget)


@then("the submitted update does not claim applied buy or package results")
def then_submitted_update_has_no_applied_results(ctx: dict) -> None:
    response = wire_dict(ctx)
    assert "media_buy_id" not in response
    assert "affected_packages" not in response
