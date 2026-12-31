"""Keep the parsed value fixed and change only what the buyer receives (#1778)."""

import pytest

from tests.bdd.steps.domain import uc004_delivery as delivery
from tests.bdd.steps.domain import uc006_sync_creatives as creatives
from tests.bdd.steps.domain import uc011_accounts as accounts
from tests.bdd.steps.generic import then_success


def _delivery(package: dict) -> dict:
    return {"media_buy_deliveries": [{"by_package": [package]}], "reporting_period": {}}


@pytest.mark.parametrize(
    "step,field,valid,invalid",
    [
        (delivery.then_field_true, "by_geo_truncated", True, "true"),
        (delivery.then_field_false, "by_device_type_truncated", False, "false"),
        (delivery.then_packages_exclude_field, "by_audience", None, []),
        (delivery.then_packages_exclude_field, "daily_breakdown", None, []),
        (delivery.then_packages_limited, "by_geo", [{"geo_code": "US"}], "1"),
        (
            delivery.then_packages_include_breakdown,
            "by_geo",
            [{"geo_code": "US", "impressions": 1}],
            [{"geo_code": "US", "impressions": "1"}],
        ),
    ],
)
def test_package_fields(step, field, valid, invalid):
    package = {"package_id": "p"}
    if valid is not None:
        package[field] = valid
    args = (field, 1) if step is delivery.then_packages_limited else (field,)
    ctx = {"wire_response": _delivery(package)}
    step(ctx, *args)
    package[field] = invalid
    with pytest.raises(AssertionError):
        step(ctx, *args)


@pytest.mark.parametrize("step", [delivery.then_placement_sorted, delivery.then_placement_sorted_fallback])
def test_sorted_numeric_strings_are_invalid(step):
    first = {"spend": 2}
    ctx = {"wire_response": _delivery({"package_id": "p", "by_placement": [first, {"spend": 1}]})}
    step(ctx, "spend")
    first["spend"] = "2"
    with pytest.raises(AssertionError, match="spend"):
        step(ctx, "spend")


def test_daily_breakdown_must_be_an_array():
    package = {"daily_breakdown": []}
    ctx = {"wire_response": _delivery(package)}
    delivery._assert_valid_content(ctx, "daily_breakdown")
    package["daily_breakdown"] = "[]"
    with pytest.raises(AssertionError):
        delivery._assert_valid_content(ctx, "daily_breakdown")


def test_geo_system_cannot_be_omitted():
    geo = {"system": "iso"}
    ctx = {"wire_response": _delivery({"by_geo": [geo]})}
    delivery.then_geo_system(ctx, "iso")
    geo.clear()
    with pytest.raises(AssertionError):
        delivery.then_geo_system(ctx, "iso")


def test_pagination_boolean_is_not_a_number():
    page = {"has_more": True, "cursor": "next"}
    ctx = {"wire_response": {"pagination": page}}
    accounts.then_pagination_has_more_with_cursor(ctx, "true")
    page["has_more"] = 1
    with pytest.raises(AssertionError):
        accounts.then_pagination_has_more_with_cursor(ctx, "true")


def test_status_must_be_emitted_even_if_a_model_defaults_it():
    ctx = {"wire_response": {"status": "completed", "formats": []}}
    then_success.then_response_status(ctx, "completed")
    del ctx["wire_response"]["status"]
    with pytest.raises(AssertionError):
        then_success.then_response_status(ctx, "completed")


def test_creative_action_must_come_from_the_response():
    row = {"creative_id": "cr1", "action": "created"}
    ctx = {"wire_response": {"creatives": [row]}}
    creatives.then_creative_action_created(ctx)
    row["action"] = "failed"
    with pytest.raises(AssertionError):
        creatives.then_creative_action_created(ctx)


def test_account_fields_must_survive_serialization():
    terms = {"advertiser": "Acme", "rate_card": "standard", "payment_terms": "net_30"}
    account = {"account_id": "a1", "name": "account", "status": "active", **terms}
    ctx = {
        "wire_response": {"accounts": [account]},
        "expected_account_ids": {"a1"},
        "created_statuses": {"active"},
        "account_terms": {"a1": terms},
    }
    accounts.then_accounts_have_fields(ctx)
    del account["payment_terms"]
    with pytest.raises(AssertionError, match="payment_terms"):
        accounts.then_accounts_have_fields(ctx)


def test_failed_account_message_on_selected_row():
    error = {"code": "BILLING_NOT_SUPPORTED", "message": "Billing model is not supported by this seller"}
    failed = {"account_id": "a2", "errors": [error]}
    ctx = {"wire_response": {"accounts": [{"account_id": "a1"}, failed]}, "last_account": failed}
    accounts.then_failed_has_errors(ctx)
    del error["message"]
    with pytest.raises(AssertionError, match="message"):
        accounts.then_failed_has_errors(ctx)


def test_assignment_must_be_an_array():
    row = {"assigned_to": ["p"]}
    ctx = {"wire_response": {"creatives": [row]}}
    assert creatives._get_creative_assigned_to(ctx) == ["p"]
    row["assigned_to"] = "p"
    with pytest.raises(AssertionError, match="assigned_to"):
        creatives._get_creative_assigned_to(ctx)


def test_snapshot_count_rejects_bool():
    from tests.bdd.steps.domain import uc019_query_media_buys as query

    snapshot = {"impressions": 1}
    ctx = {"wire_response": {"media_buys": [{"packages": [{"snapshot": snapshot}]}]}}
    query.then_snapshot_field_count(ctx, "impressions")
    snapshot["impressions"] = True
    with pytest.raises(AssertionError, match="impressions"):
        query.then_snapshot_field_count(ctx, "impressions")


def test_budget_must_be_numeric():
    from types import SimpleNamespace

    from tests.bdd.steps.domain import uc003_update_media_buy as update

    pkg = {"package_id": "p", "budget": 100}
    ctx = {"wire_response": {"affected_packages": [pkg]}, "existing_package": SimpleNamespace(package_id="p")}
    update.then_affected_package_budget(ctx, 100)
    pkg["budget"] = "100"
    with pytest.raises(AssertionError, match="budget"):
        update.then_affected_package_budget(ctx, 100)


@pytest.mark.parametrize("invalid", [True, "1", 1.5, None])
def test_integer_fields_accept_integral_a2a_numbers_and_reject_nonintegers(invalid):
    from types import SimpleNamespace

    from tests.bdd.steps.domain import uc019_query_media_buys as query
    from tests.bdd.steps.generic import then_payload

    page = {"has_more": False, "total_count": 1.0}
    totals = {"media_buy_count": 1.0}
    snapshot = {"staleness_seconds": 1.0}
    ctx = {
        "wire_response": {
            "formats": [{"name": "banner"}],
            "pagination": page,
            "aggregated_totals": totals,
            "media_buys": [{"packages": [{"snapshot": snapshot}]}],
        },
        "env": SimpleNamespace(served_registry_formats=lambda: [{"name": "banner"}]),
    }
    then_payload.then_all_formats(ctx)
    delivery.then_aggregated_media_buy_count(ctx, 1)
    query.then_snapshot_field_integer(ctx, "staleness_seconds")

    page["total_count"] = totals["media_buy_count"] = snapshot["staleness_seconds"] = invalid
    with pytest.raises(AssertionError, match="total_count"):
        then_payload.then_all_formats(ctx)
    with pytest.raises(AssertionError, match="media_buy_count"):
        delivery.then_aggregated_media_buy_count(ctx, 1)
    with pytest.raises(AssertionError, match="staleness_seconds"):
        query.then_snapshot_field_integer(ctx, "staleness_seconds")


def test_disclosure_filter_compares_wire_names_with_seeded_format_models():
    from tests.bdd.steps.generic import then_payload
    from tests.factories.format import FormatFactory, make_disclosure_capabilities

    split = FormatFactory.build(
        name="split",
        disclosure_capabilities=make_disclosure_capabilities(("prominent", ["continuous"]), ("footer", ["initial"])),
    )
    ctx = {
        "registry_formats": [split, FormatFactory.build(name="no-capabilities")],
        "requested_disclosure_persistence": ["continuous", "initial"],
        "wire_response": {"formats": [{"name": "split"}]},
    }
    then_payload._assert_filter_content(ctx, "disclosure_persistence", "Filter")
    ctx["wire_response"]["formats"] = [{"name": "no-capabilities"}]
    with pytest.raises(AssertionError, match="disclosure_persistence"):
        then_payload._assert_filter_content(ctx, "disclosure_persistence", "Filter")


def test_parsed_success_cannot_supply_missing_or_coerced_sandbox():
    from pydantic import BaseModel

    from tests.harness.transport import TransportResult

    class Parsed(BaseModel):
        sandbox: bool

    body = {"sandbox": "true"}
    result = TransportResult(payload=Parsed.model_validate(body), wire_response=body, has_wire=True)
    assert result.payload.sandbox is True
    with pytest.raises(AssertionError, match="sandbox"):
        then_success.then_sandbox_true({"result": result})
    result = TransportResult(payload=result.payload, has_wire=True)
    with pytest.raises(AssertionError, match="wire"):
        then_success.then_sandbox_true({"result": result})


@pytest.mark.parametrize("value", ["2026-01-01", "2026-01-01T00:00:00", "2026-01-01garbage"])
def test_reporting_period_requires_a_timezone_aware_timestamp(value):
    period = {"start": "2026-01-01T00:00:00Z"}
    ctx = {"wire_response": {"reporting_period": period}}
    delivery.then_period_start(ctx, "2026-01-01")
    period["start"] = value
    with pytest.raises(AssertionError, match="start"):
        delivery.then_period_start(ctx, "2026-01-01")


def test_response_reason_cannot_come_from_given():
    from tests.bdd.steps.generic import then_media_buy

    with pytest.raises(AssertionError):
        then_media_buy.then_rejection_reason_contains({"existing_media_buy": {"rejection_reason": "past"}}, "past")


def test_package_impressions_roll_up_to_wire_totals():
    body = _delivery({"package_id": "p", "impressions": 7})
    totals = {"impressions": 7}
    body["media_buy_deliveries"][0]["totals"] = totals
    ctx = {"wire_response": body}
    delivery.then_has_packages(ctx)
    totals["impressions"] = 8
    with pytest.raises(AssertionError, match="media-buy total"):
        delivery.then_has_packages(ctx)


@pytest.mark.parametrize("field", ["impressions", "spend"])
def test_aggregated_totals_match_wire_deliveries(field):
    aggregate = {"impressions": 12, "spend": 3.5}
    body = {
        "aggregated_totals": aggregate,
        "media_buy_deliveries": [
            {"totals": {"impressions": 7, "spend": 2.5}},
            {"totals": {"impressions": 5, "spend": 1}},
        ],
    }
    ctx = {"wire_response": body}
    delivery.then_has_aggregated_totals(ctx)
    aggregate[field] += 1
    with pytest.raises(AssertionError, match=field):
        delivery.then_has_aggregated_totals(ctx)
