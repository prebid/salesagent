"""Steps for local-ad-server-factory: one factory builds every adapter from the tenant's record (#2523).

``the tenant runs the "<adapter_type>" ad server`` (generic, ``given_config.py``) writes the
tenant's ``adapter_config`` record, the one source the factory reads. The get_products scenarios
leave a product's channels or delivery measurement to its ad server and read which ad server's
default the buyer received off the wire. The buy scenarios create a buy on the mock adapter,
point the record at an ad server the seller cannot build (or remove the record, or delete the
buy's product through the admin console), and read the refusal off the wire. The archival scenarios
archive the buy's product through the admin console, then update, pause and read delivery for the
buy, and book the product again. Dispatch, the product-set Thens and the error Thens are the shared ones.
"""

from __future__ import annotations

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import (
    assert_wire_snapshot_complete,
    capture_created_buy,
    capture_created_media_buy,
    delivered_advisory_errors,
    wire_advisory_errors,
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
    package_id = capture_created_buy(ctx)["packages"][0]["package_id"]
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


@given("the seller asks to delete the product of the media buy it just created")
def given_seller_asks_to_delete_created_buy_product(ctx: dict) -> None:
    """The operator asks the admin console's own delete route to delete the buy's product.

    The product id is read off the create response's wire, and the route is the one an
    operator's browser calls, on the same deployment the buyer's requests reach. Its answer is
    kept for the Then (``ctx["product_deletion"]``), with the buy whose product it was.
    """
    ctx["product_deletion_buy_id"] = capture_created_media_buy(ctx)
    ctx["product_deletion"] = ctx["env"].request_product_deletion(wire_field(ctx, "packages")[0]["product_id"])


@given("the seller archives the product of the media buy it just created")
def given_seller_archives_created_buy_product(ctx: dict) -> None:
    """The operator archives the buy's product through the admin console's archive route.

    The product id is read off the create response's wire; it is the buy's only product.
    Kept as ``ctx["archived_product_id"]`` for a later booking of it.
    """
    capture_created_media_buy(ctx)
    ctx["archived_product_id"] = wire_field(ctx, "packages")[0]["product_id"]
    ctx["env"].archive_product(ctx["archived_product_id"])


@given(parsers.parse('the seller archives product "{product_id}"'))
def given_seller_archives_product(ctx: dict, product_id: str) -> None:
    """The operator archives *product_id* through the admin console's archive route."""
    ctx["env"].archive_product(product_id)


@given(
    parsers.re(r"^the media buy it just created is (?P<status>active|completed), as the seller's scheduler leaves it$")
)
def given_created_buy_in_status(ctx: dict, status: str) -> None:
    """The stored buy in *status* (``active`` once serving, ``completed`` once its flight ended)."""
    ctx["env"].put_buy_in_status(capture_created_media_buy(ctx), status)


@when("the Buyer Agent pauses the media buy it just created")
def when_pause_created_buy(ctx: dict) -> None:
    """``update_media_buy`` with ``paused`` true, the buy's id read off the create wire.

    ``apply_required_update_fields`` owns the update's required account and idempotency key.
    """
    from tests.bdd.steps.domain.uc003_update_media_buy import apply_required_update_fields

    update = {"media_buy_id": ctx["created_media_buy_id"], "paused": True}
    dispatch_request(ctx, **apply_required_update_fields(ctx, update))


@when("the Buyer Agent books another media buy on the archived product")
def when_book_archived_product(ctx: dict) -> None:
    """The create request the scenario sent before, under a fresh idempotency key: a new buy on the same product."""
    from tests.factories.mint import mint

    request = {**ctx["request_kwargs"], "idempotency_key": mint("archived-product-booking")}
    dispatch_request(ctx, **request)


@when("the seller's scheduler sends the delivery report of the media buy it just created")
def when_scheduler_sends_created_buy_report(ctx: dict) -> None:
    """The seller's delivery scheduler sends the created buy's report (``AdServerFactoryWebhookEnv``)."""
    ctx["env"].trigger_scheduled_delivery_report(capture_created_media_buy(ctx))


@then("the scheduled report covers the media buy it just created, with no advisory and no partial data")
def then_scheduled_report_covers_created_buy(ctx: dict) -> None:
    """The report the endpoint received covers the buy, with no advisory and ``partial_data`` not set.

    Read off the delivered bytes (``delivered_requests``), the report under the envelope's
    ``result`` (UC-004's reader).
    """
    from tests.bdd.steps.domain.uc004_delivery import _get_last_webhook_result

    media_buy_id = ctx["created_media_buy_id"]
    report = _get_last_webhook_result(ctx)
    deliveries = report.get("media_buy_deliveries") or []
    wire_entry_position(deliveries, "media_buy_deliveries", media_buy_id=media_buy_id)
    assert not report.get("partial_data"), f"the report carries partial_data={report.get('partial_data')!r}"
    advisories = delivered_advisory_errors(ctx)
    assert advisories == [], f"the report carries advisories {advisories!r}"


@then(parsers.parse('the buyer receives product "{offered}" and not product "{archived}"'))
def then_offered_but_not_archived(ctx: dict, offered: str, archived: str) -> None:
    """The wire's products hold *offered*, so the read answered, and not *archived*."""
    received = sorted(product["product_id"] for product in wire_field(ctx, "products"))
    assert offered in received, f"the live product {offered!r} is missing: received {received!r}"
    assert archived not in received, f"the archived product {archived!r} is still offered: received {received!r}"


@then("the refusal names the tenant")
def then_refusal_names_tenant(ctx: dict) -> None:
    """The CONFIGURATION_ERROR's details are exactly the tenant, off the wire: the factory's refusal of its ad server.

    Equality, not a subset: the setup gate's refusal of the same code carries ``missing_tasks``,
    so a scenario reaching the gate instead of the factory fails here.
    """
    details = ctx["result"].wire_error_details("CONFIGURATION_ERROR")
    assert dict(details) == {"tenant_id": ctx["env"].tenant_id}, f"the refusal's details are {details!r}"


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
    X_PREBID_PERSISTED_VALUE_UNRENDERABLE, the advisory for a stored value the seller cannot
    render: its absence says each stored value read.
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
