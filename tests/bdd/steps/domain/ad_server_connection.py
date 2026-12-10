"""Steps for local-ad-server-connection: the products' connection chooses the adapter (#2890).

The connection Given writes the adapter type to the seller's ad-server connection, the only
store of it. The get_products scenarios leave one adapter default to the seller and read which
adapter's default the buyer received off the wire. The buy scenarios create a buy on the Mock
connection, point the connection at an adapter the seller cannot build, and read the refusal
off the wire. Dispatch, the product-set Thens and the error Then are the shared ones.
"""

from __future__ import annotations

from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import capture_created_media_buy, wire_entry, wire_field
from tests.bdd.steps.generic._dispatch import dispatch_request
from tests.factories import PricingOptionFactory, ProductFactory
from tests.factories.core import set_adapter_type


def _priced_product(tenant: Any, product_id: str, **fields: Any) -> Any:
    """Persist one priced product: a product with no pricing option is not offered at all."""
    product = ProductFactory(tenant=tenant, product_id=product_id, **fields)
    PricingOptionFactory(product=product)
    return product


@given(parsers.parse('the seller\'s ad-server connection is the "{adapter_type}" adapter'))
def given_connection_adapter_type(ctx: dict, adapter_type: str) -> None:
    """Write *adapter_type* to the seller's connection, which every adapter choice reads."""
    set_adapter_type(ctx["env"], ctx["tenant"].tenant_id, adapter_type)


@given(parsers.parse('the seller offers product "{product_id}" with no delivery measurement'))
def given_product_without_measurement(ctx: dict, product_id: str) -> None:
    """The column refuses NULL, so "none" is the empty document the conversion treats as absent."""
    _priced_product(ctx["tenant"], product_id, delivery_measurement={})


@given(parsers.parse('the seller offers product "{product_id}" with no channels'))
def given_product_without_channels(ctx: dict, product_id: str) -> None:
    _priced_product(ctx["tenant"], product_id, channels=None)


@when(parsers.parse('the buyer requests products filtering channels by "{channel}"'))
def when_request_products_by_channel(ctx: dict, channel: str) -> None:
    dispatch_request(ctx, brief="ad-server connection defaults", filters={"channels": [channel]})


@when("the Buyer Agent changes the budget of the media buy it just created")
def when_change_created_buy_budget(ctx: dict) -> None:
    """Change the budget of the buy's first package, ids read off the create response's wire.

    A budget change is an action every non-terminal status offers (``update_budget``), so the
    request reaches the adapter whatever status create left the buy in.
    ``apply_required_update_fields`` owns the update's required account and idempotency key.
    """
    from tests.bdd.steps.domain.uc003_update_media_buy import apply_required_update_fields

    media_buy_id = capture_created_media_buy(ctx)
    package_id = wire_field(ctx, "packages")[0]["package_id"]
    update = {"media_buy_id": media_buy_id, "packages": [{"package_id": package_id, "budget": 1500}]}
    dispatch_request(ctx, **apply_required_update_fields(ctx, update))


@then(parsers.parse('product "{product_id}" announces delivery measurement provider "{provider}"'))
def then_measurement_provider(ctx: dict, product_id: str, provider: str) -> None:
    measurement = wire_entry(ctx, "products", product_id=product_id)["delivery_measurement"]
    assert measurement["provider"] == provider, f"product {product_id!r} announced {measurement!r}"
