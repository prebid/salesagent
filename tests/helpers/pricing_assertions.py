"""Contract checks for anonymous pricing in the legacy integration suite.

The cross-transport BDD scenarios grade delivery. These checks also keep the
integration fixtures' serialized responses schema-valid without exposing prices.
"""

from adcp.types.legacy import LegacyGetProductsResponse as LibraryGetProductsResponse

from src.core.schemas import GetProductsResponse
from src.core.tools._wire import to_wire


def assert_anonymous_pricing(response: GetProductsResponse) -> None:
    """A nonempty catalog has valid options containing only public metadata."""
    body = to_wire(response)
    LibraryGetProductsResponse.model_validate(body)
    assert body["products"], "Pricing suppression must be checked on actual products"
    required = {"pricing_option_id", "pricing_model", "currency"}
    allowed = required | {"parameters", "max_bid"}
    for product in body["products"]:
        assert product["pricing_options"], product["product_id"]
        for option in product["pricing_options"]:
            assert required <= option.keys() <= allowed, option
            assert option.get("max_bid", False) is False, option
