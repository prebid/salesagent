"""Steps for local-ad-server-factory: one factory builds every adapter from the tenant's record (#2523).

``the tenant runs the "<adapter_type>" ad server`` (generic, ``given_config.py``) writes the
tenant's ``adapter_config`` record, the one source the factory reads. The get_products scenarios
leave a product's channels or delivery measurement to its ad server and read which ad server's
default the buyer received off the wire. The buy scenarios create a buy on the mock adapter,
point the record at an ad server the seller cannot build (or remove the record, or delete the
buy's product through the admin console), and read the refusal off the wire. Dispatch, the product-set Thens and the error Thens are the shared ones.
"""

from __future__ import annotations

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import (
    assert_wire_snapshot_complete,
    capture_created_media_buy,
    delivered_advisory_errors,
    wire_advisory,
    wire_advisory_errors,
    wire_dict,
    wire_entry,
    wire_entry_position,
    wire_field,
)
from tests.bdd.steps.generic._dispatch import dispatch_request
from tests.factories.product import priced_product


@given(parsers.parse('the seller offers product "{product_id}" with no delivery measurement'))
def given_product_without_measurement(ctx: dict, product_id: str) -> None:
    """The column refuses NULL, so "none" is the empty document the conversion treats as absent."""
    # Priced: a product with no pricing option is not offered at all.
    priced_product(ctx["tenant"], product_id=product_id, delivery_measurement={})


@given(parsers.parse('the seller offers product "{product_id}" with no channels'))
def given_product_without_channels(ctx: dict, product_id: str) -> None:
    priced_product(ctx["tenant"], product_id=product_id, channels=None)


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


@then(parsers.parse('product "{product_id}" announces delivery measurement provider "{provider}"'))
def then_measurement_provider(ctx: dict, product_id: str, provider: str) -> None:
    measurement = wire_entry(ctx, "products", product_id=product_id)["delivery_measurement"]
    assert measurement["provider"] == provider, f"product {product_id!r} announced {measurement!r}"


@given(parsers.parse('the tenant runs the "{adapter_type}" ad server with no network code'))
def given_ad_server_without_network_code(ctx: dict, adapter_type: str) -> None:
    ctx["env"].run_ad_server(adapter_type, gam_network_code=None)


@given(parsers.parse('the tenant runs the "{adapter_type}" ad server with a credential and no network code'))
def given_ad_server_with_credential_without_network_code(ctx: dict, adapter_type: str) -> None:
    ctx["env"].run_ad_server(adapter_type, gam_network_code=None, gam_credential=True)


@given("the seller deletes the product of the media buy it just created")
def given_seller_deletes_created_buy_product(ctx: dict) -> None:
    """The operator deletes the buy's product through the admin console's own delete route.

    The product id is read off the create response's wire, and the route is the one an
    operator's browser calls, on the same deployment the buyer's requests reach. The route must
    accept: a refusal here means the seller cannot reach this state, and the scenario says so.
    """
    capture_created_media_buy(ctx)
    ctx["env"].delete_product_as_seller(wire_field(ctx, "packages")[0]["product_id"])


@then("the delivery report covers the media buy it just created, with zero impressions and zero spend")
def then_delivery_reports_created_buy_with_zero_metrics(ctx: dict) -> None:
    """``media_buy_deliveries`` reports the created buy, its totals zero impressions and zero spend, off the wire."""
    from tests.bdd.steps.domain.uc004_delivery import _assert_wire_delivery_totals

    then_delivery_reports_created_buy(ctx)
    _assert_wire_delivery_totals(ctx, ctx["created_media_buy_id"], impressions=0, spend=0.0)


@when("the seller's scheduler sends the delivery report of the media buy it just created")
def when_scheduler_sends_created_buy_report(ctx: dict) -> None:
    """The seller's delivery scheduler sends the created buy's report (``AdServerFactoryWebhookEnv``)."""
    ctx["env"].trigger_scheduled_delivery_report(capture_created_media_buy(ctx))


@then(
    "the scheduled report covers the media buy it just created with zero impressions and zero spend, "
    "marked partial data, with one advisory naming it"
)
def then_scheduled_report_interim(ctx: dict) -> None:
    """The report the endpoint received: the buy at zero totals, ``partial_data``, and its advisory.

    Read off the delivered bytes (``delivered_requests``), the report under the envelope's
    ``result`` (UC-004's reader). The advisory is the terminal persisted-value one, at the buy's
    row in ``media_buy_deliveries``.
    """
    from tests.bdd.steps.domain.uc004_delivery import _assert_impressions_and_spend

    media_buy_id = ctx["created_media_buy_id"]
    report, delivery = _scheduled_report_of_created_buy(ctx)
    _assert_impressions_and_spend(
        delivery.get("totals") or {}, impressions=0, spend=0.0, subject=f"the scheduled report of {media_buy_id!r}"
    )
    assert report.get("partial_data") is True, f"the report carries partial_data={report.get('partial_data')!r}"
    wire_advisory(
        delivered_advisory_errors(ctx),
        code="X_PREBID_PERSISTED_VALUE_UNRENDERABLE",
        recovery="terminal",
        field="media_buy_deliveries[0]",
        **{"details.media_buy_id": media_buy_id},
    )


def _scheduled_report_of_created_buy(ctx: dict) -> tuple[dict, dict]:
    """The report the endpoint received last (UC-004's reader), and its row for the created buy."""
    from tests.bdd.steps.domain.uc004_delivery import _get_last_webhook_result

    report = _get_last_webhook_result(ctx)
    deliveries = report.get("media_buy_deliveries") or []
    position = wire_entry_position(deliveries, "media_buy_deliveries", media_buy_id=ctx["created_media_buy_id"])
    return report, deliveries[position]


@given(
    parsers.parse(
        "the ad server reports {impressions:d} impressions, {spend:g} spend and {clicks:d} clicks "
        "for the media buy it just created"
    )
)
def given_ad_server_reports_created_buy(ctx: dict, impressions: int, spend: float, clicks: int) -> None:
    """The seller's simulating ad server answers the created buy's delivery read with these figures, in USD.

    The seeded row the tenant's own ``mock.Adapter`` reads, on every transport (``simulate_delivery``).
    """
    ctx["env"].simulate_delivery(capture_created_media_buy(ctx), impressions=impressions, spend=spend, clicks=clicks)


@then(
    parsers.parse(
        'the scheduled report of the media buy it just created is denominated in "{currency}" and reports '
        "{clicks:d} clicks over {impressions:d} impressions, a ctr of {ctr:g}"
    )
)
def then_scheduled_report_row_currency_and_clicks(
    ctx: dict, currency: str, clicks: int, impressions: int, ctr: float
) -> None:
    """The created buy's row in the delivered report: its currency, the ad server's clicks, and ctr derived from them.

    get-media-buy-delivery-response.json (3.2.7), media_buy_deliveries[].currency: "For AdCP-authored
    buys it MUST equal the media-buy currency"; core/delivery-metrics.json: ``ctr`` is "Click-through
    rate (clicks/impressions)", maximum 1.
    """
    from tests.bdd.steps.domain.uc004_delivery import _assert_clicks_and_ctr

    _, delivery = _scheduled_report_of_created_buy(ctx)
    subject = f"the scheduled report of {ctx['created_media_buy_id']!r}"
    assert delivery.get("currency") == currency, f"{subject} is denominated in {delivery.get('currency')!r}"
    _assert_clicks_and_ctr(
        delivery.get("totals") or {}, clicks=clicks, impressions=impressions, ctr=ctr, subject=subject
    )


@then(parsers.parse('the scheduled report is denominated in "{currency}"'))
def then_scheduled_report_currency(ctx: dict, currency: str) -> None:
    """The delivered report's response-wide ``currency``: every row of the report shares it."""
    from tests.bdd.steps.domain.uc004_delivery import _get_last_webhook_result

    actual = _get_last_webhook_result(ctx).get("currency")
    assert actual == currency, f"the scheduled report is denominated in {actual!r}"


@then("the refusal names the media buy it just created")
def then_refusal_names_created_buy(ctx: dict) -> None:
    """The CONFIGURATION_ERROR's details name the created buy, off the wire: the refusal of a buy no ad server reaches."""
    ctx["result"].assert_wire_error("CONFIGURATION_ERROR", details={"media_buy_id": ctx["created_media_buy_id"]})


@then("the refusal names the tenant")
def then_refusal_names_tenant(ctx: dict) -> None:
    """The CONFIGURATION_ERROR's details are exactly the tenant, off the wire: the factory's refusal of its ad server.

    Equality, not a subset: the setup gate's refusal of the same code carries ``missing_tasks``,
    so a scenario reaching the gate instead of the factory fails here.
    """
    details = ctx["result"].wire_error_details("CONFIGURATION_ERROR")
    assert dict(details) == {"tenant_id": ctx["env"].tenant_id}, f"the refusal's details are {details!r}"


@then(parsers.parse('the response\'s advisory names the media buy it just created at "{field}"'))
def then_advisory_names_created_buy(ctx: dict, field: str) -> None:
    """One advisory in the success response's errors[] names the created buy at *field*, its row, off the wire."""
    wire_advisory(wire_advisory_errors(ctx), **{"details.media_buy_id": ctx["created_media_buy_id"], "field": field})


@then("the delivery report covers the media buy it just created")
def then_delivery_reports_created_buy(ctx: dict) -> None:
    """``media_buy_deliveries`` reports the created buy and nothing else, read off the wire."""
    media_buy_id = ctx["created_media_buy_id"]
    reported = [delivery.get("media_buy_id") for delivery in wire_field(ctx, "media_buy_deliveries")]
    assert reported == [media_buy_id], f"delivery reported {reported!r}, not the created buy {media_buy_id!r}"


@then(parsers.parse("the response's errors carry no {code}"))
def then_success_errors_carry_no_code(ctx: dict, code: str) -> None:
    """No entry of the success response's errors[] has code *code*, read off the wire.

    For CONFIGURATION_ERROR, AdCP 3.2.7 enums/error-code.json: "Wire placement. The deployment
    cannot produce a success artifact, so sellers MUST flip transport-level failure markers". For
    X_PREBID_PERSISTED_VALUE_UNRENDERABLE, the advisory for a buy no ad server reaches: its
    absence tells a buy that reached an ad server from one that did not.
    """
    codes = [entry.get("code") for entry in wire_advisory_errors(ctx)]
    assert code not in codes, f"a success response carried errors with codes {codes!r}"


@when("the Buyer Agent requests the media buy it just created with its package snapshots")
def when_request_created_buy_with_snapshots(ctx: dict) -> None:
    """get_media_buys for the buy create_media_buy returned, its id read off the create wire, with snapshots."""
    from src.core.schemas import GetMediaBuysRequest

    media_buy_id = capture_created_media_buy(ctx)
    dispatch_request(ctx, req=GetMediaBuysRequest(media_buy_ids=[media_buy_id], include_snapshot=True))


@then("every package of the media buy it just created carries a snapshot")
def then_every_package_carries_snapshot(ctx: dict) -> None:
    """Each package of the created buy, on the wire, has a snapshot with the fields the pin requires.

    get-media-buys-response.json (v3.2.7): a snapshot requires as_of, staleness_seconds,
    impressions and spend, and a package with one names no snapshot_unavailable_reason.
    """
    media_buy_id = ctx["created_media_buy_id"]
    packages = wire_entry(ctx, "media_buys", media_buy_id=media_buy_id)["packages"]
    assert packages, f"media buy {media_buy_id!r} came back with no packages"
    for package in packages:
        assert_wire_snapshot_complete(package)
        assert "snapshot_unavailable_reason" not in package, f"package {package.get('package_id')!r}: {package!r}"


@given(parsers.parse('the buyer is advertiser "{advertiser_id}" at its "{adapter_type}" ad server'))
def given_buyer_is_advertiser(ctx: dict, advertiser_id: str, adapter_type: str) -> None:
    """The buyer's principal maps to *advertiser_id* under *adapter_type*, the key its adapter reads (its id)."""
    ctx["env"].map_principal_to_advertiser(adapter_type, advertiser_id)


@then("every package of the media buy it just created answers SNAPSHOT_UNSUPPORTED and carries no snapshot")
def then_every_package_snapshot_unsupported(ctx: dict) -> None:
    """Each package of the created buy, on the wire, names SNAPSHOT_UNSUPPORTED and carries no snapshot."""
    media_buy_id = ctx["created_media_buy_id"]
    packages = wire_entry(ctx, "media_buys", media_buy_id=media_buy_id)["packages"]
    assert packages, f"media buy {media_buy_id!r} came back with no packages"
    answers = {p.get("package_id"): (p.get("snapshot_unavailable_reason"), "snapshot" in p) for p in packages}
    assert set(answers.values()) == {("SNAPSHOT_UNSUPPORTED", False)}, f"the packages answered {answers!r}"
