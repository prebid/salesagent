"""The selected seller connection as observed by the buyer and the campaign receiver."""

from pytest_bdd import given, parsers, then

from tests.bdd.steps._outcome_helpers import wire_field
from tests.bdd.steps.generic.given_media_buy import _select_new_pricing_option


@given(parsers.parse('the seller stores the "{connection}" connection for this booking'))
def given_selected_connection(ctx: dict, connection: str) -> None:
    ctx["env"].select_booking_connection(connection)


@given("the requested package selects the publisher's CPA option")
def given_cpa_option(ctx: dict) -> None:
    _select_new_pricing_option(
        ctx, pricing_model="cpa", currency="USD", is_fixed=True, rate=10, parameters={"event_type": "purchase"}
    )


@then(parsers.parse('the buyer receives the unsupported CPA problem with the supported models "{supported}"'))
def then_connection_pricing(ctx: dict, supported: str) -> None:
    result = ctx["result"]
    result.assert_wire_error("VALIDATION_ERROR", recovery="correctable")
    problems = result.wire_error_details("VALIDATION_ERROR")["problems"]
    pricing = [p for p in problems if p.get("field") == "packages[0].pricing_option_id"]
    assert len(pricing) == 1, problems
    assert pricing[0]["code"] == "UNSUPPORTED_FEATURE" and pricing[0]["rejected_value"].upper() == "CPA"
    assert pricing[0]["accepted_values"] == supported.split(",")


@given("the selected campaign receiver has recorded a control request")
def given_observed_campaign_endpoint(ctx: dict) -> None:
    control = ctx["env"].calibrate_campaign_receiver()
    assert [delivery.json() for delivery in ctx["env"].delivered_requests] == [control]
    ctx["campaign_control"] = control


@then("the selected campaign receiver still contains only its control request")
def then_no_vendor_booking(ctx: dict) -> None:
    assert [delivery.json() for delivery in ctx["env"].delivered_requests] == [ctx["campaign_control"]]


@then("the sandbox account owns the returned buy and package")
def then_simulated_booking(ctx: dict) -> None:
    assert wire_field(ctx, "sandbox") is True
    owner, packages = ctx["env"].persisted_booking(wire_field(ctx, "media_buy_id"))
    assert owner == ctx["selected_account_id"]
    assert packages == [package["package_id"] for package in wire_field(ctx, "packages")]
    assert len(packages) == 1


@then(parsers.parse('the buyer receives the terminal connection error for "{field}"'))
def then_unready_connection(ctx: dict, field: str) -> None:
    ctx["result"].assert_wire_error("CONFIGURATION_ERROR", recovery="terminal", field=field)
