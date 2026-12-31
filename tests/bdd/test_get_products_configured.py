"""Exercise the buyer-facing discovery contract on every transport."""

from datetime import UTC, datetime

from pytest_bdd import scenarios, then, when

from tests.bdd.steps._outcome_helpers import wire_absent, wire_entry, wire_field
from tests.bdd.steps.generic._dispatch import dispatch_request

scenarios("features/BR-UC-GET-PRODUCTS-configured.feature")


@when("the buyer requires US delivery for ages 18 through 44 in the brief")
def hard_brief(ctx):
    dispatch_request(ctx, brief="Deliver only in the US and only to people ages 18 through 44.")


@when("the buyer targets the US and requires country selection")
def exact_countries(ctx):
    dispatch_request(
        ctx,
        brief="Video",
        targeting_overlay={"geo_countries": ["US"]},
        required_overlay_support={"geo_countries": True},
    )


@when("the buyer requires travel time targeting")
def unsupported_travel(ctx):
    dispatch_request(ctx, brief="Video", required_overlay_support={"geo_proximity": {"travel_time": True}})


@then("the buyer receives an expiring configured product")
def configured(ctx):
    product = wire_entry(ctx, "products", index=0)
    assert product["is_custom"] is True
    assert datetime.fromisoformat(product["expires_at"]) > datetime.now(UTC)
    assert product["overlay_support"]["geo_countries"] is True
    assert product["forecast"]["points"][0]["metrics"]["impressions"]["mid"] > 0


@then("the buyer sees the confirmed country and age range")
def confirmed(ctx):
    targets = wire_field(ctx, "targeting_resolution")["brief_targeting"]
    assert targets["geo_countries"] == ["US"]
    assert targets["demographics"]["age"] == {"min": 18, "max": 44, "include_unknown": False}


@then("the response omits the targeting confirmation")
def no_echo(ctx):
    wire_absent(ctx, "targeting_resolution")


@then("no product satisfies the required targeting support")
def no_match(ctx):
    assert wire_field(ctx, "products") == []


@when("the buyer targets ages 101 and above without an upper bound")
def open_age_range(ctx):
    dispatch_request(
        ctx,
        brief="Video",
        targeting_overlay={"demographics": {"age": {"min": 101, "include_unknown": False}}},
    )


@then("the configured offer forecasts zero impressions")
def empty_inventory(ctx):
    product = wire_entry(ctx, "products", index=0)
    assert product["is_custom"] is True
    assert product["forecast"]["points"][0]["metrics"]["impressions"]["mid"] == 0
