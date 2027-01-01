"""Steps for BR-UC-GET-PRODUCTS-vendor-metric-filter: which products required_vendor_metrics selects.

Setup stores REAL ``products.reporting_capabilities`` documents through ``ProductFactory``
and dispatch goes through the shared ``dispatch_request``. The outcomes are the existing
wire steps (``the buyer receives exactly the products ...``, ``the buyer receives no
products``, ``the response contains error code ...``), so this module adds no Then.
"""

from __future__ import annotations

import json

from pytest_bdd import given, parsers, when

from tests.bdd.steps.generic._dispatch import dispatch_request
from tests.factories import PricingOptionFactory, ProductFactory

#: product_id -> the (vendor domain, metric_id) rows it declares. Two products share a
#: vendor and three share a metric_id, so a vendor pin, a metric pin, both pins in one entry
#: and two entries each select a DIFFERENT set; "undeclared" stores no document at all.
_CATALOGUE: dict[str, list[tuple[str, str]]] = {
    "attention": [("attention.example", "attention_units")],
    "attention_and_lift": [("attention.example", "attention_units"), ("panel.example", "brand_lift")],
    "other_vendor_same_metric": [("panel.example", "attention_units")],
    "undeclared": [],
}


def _capabilities(vendor_metrics: list[tuple[str, str]]) -> dict | None:
    """A stored ``reporting_capabilities`` document declaring *vendor_metrics*, or None for no document."""
    if not vendor_metrics:
        return None
    return {
        "available_reporting_frequencies": ["daily"],
        "expected_delay_minutes": 1440,
        "timezone": "UTC",
        "supports_webhooks": False,
        "available_metrics": ["impressions"],
        "date_range_support": "date_range",
        "vendor_metrics": [
            {"vendor": {"domain": domain}, "metric_id": metric_id} for domain, metric_id in vendor_metrics
        ],
    }


@given("the seller stores products declaring vendor metrics from two vendors and one declaring none")
def given_vendor_metric_catalogue(ctx: dict) -> None:
    """Store the catalogue, each product priced: an unpriced product cannot be announced at all."""
    for product_id, vendor_metrics in _CATALOGUE.items():
        product = ProductFactory(
            tenant=ctx["tenant"], product_id=product_id, reporting_capabilities=_capabilities(vendor_metrics)
        )
        PricingOptionFactory(product=product)


@when(parsers.parse("the buyer requests products requiring vendor metrics {pins}"))
def when_request_products_requiring_vendor_metrics(ctx: dict, pins: str) -> None:
    """Dispatch get_products with *pins* (JSON, as the scenario spells it) as required_vendor_metrics."""
    dispatch_request(ctx, brief="vendor metric filter test", filters={"required_vendor_metrics": json.loads(pins)})
