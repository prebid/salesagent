"""BDD binding for the locally-added Google Ad Manager seller feature.

Grades the objects a GAM seller sends Google Ad Manager when a buyer's create_media_buy
succeeds (``GamSellerMixin.sell_through_gam``). Graded on a2a, mcp and rest.
"""

from __future__ import annotations

import pytest
from pytest_bdd import scenario, scenarios

from tests.helpers.bdd_transport import transport_of


def _assert_gam_replayed(request: pytest.FixtureRequest, *operations: tuple[str, str]) -> None:
    if transport_of(request.node.nodeid) == "e2e_rest":
        (receipt,) = [value for name, value in request.node.user_properties if name == "gam_parity"]
        assert receipt["matched"] is True
        assert set(operations) <= set(receipt["operations"])


@scenario(
    "features/local-gam-seller.feature",
    "A seller with no configured trafficker approves the order booked in the name of its current GAM user",
)
def test_current_trafficker_books_an_approved_order(request: pytest.FixtureRequest) -> None:
    """An ordinary new scenario must get a real parity receipt without enrollment by name."""
    _assert_gam_replayed(request, ("OrderService", "createOrders"), ("OrderService", "performOrderAction"))


@scenario(
    "features/local-gam-seller.feature", "A buy restricted to a supported region cannot book an unknown excluded DMA"
)
def test_unknown_excluded_dma_preserves_the_requested_region(request: pytest.FixtureRequest) -> None:
    _assert_gam_replayed(request, ("UserService", "getCurrentUser"))


scenarios("features/local-gam-seller.feature")
