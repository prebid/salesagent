"""DeliveryPollEnv — unit test environment for _get_media_buy_delivery_impl.

Patches: MediaBuyUoW, DeliveryUoW, the adapter factory's builders, the reporting circuit breaker

Usage::

    with DeliveryPollEnv() as env:
        env.add_buy(media_buy_id="mb_001", start_date=date(2025, 1, 1))
        env.set_adapter_response("mb_001", impressions=5000, spend=250.0)
        response = env.call_impl(media_buy_ids=["mb_001"])
        assert response.aggregated_totals.impressions == 5000.0

Available mocks via env.mock:
    "uow"       -- MediaBuyUoW class mock
    "adapter"    -- the ad-server builder stand-in; return_value is the adapter
"""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import MagicMock

from src.core.schemas import AdapterGetMediaBuyDeliveryResponse, GetMediaBuyDeliveryResponse
from tests.factories.media_buy import default_request_packages
from tests.harness._base import BaseTestEnv
from tests.harness._mixins import DeliveryPollMixin, buys_on_one_adapter
from tests.harness._mock_uow import make_mock_uow
from tests.harness.delivery_poll import DeliveryDispatchMixin
from tests.helpers.flight import days_from_today


class DeliveryPollEnv(DeliveryDispatchMixin, DeliveryPollMixin, BaseTestEnv):
    """Unit test environment for _get_media_buy_delivery_impl.

    Fluent API (from DeliveryPollMixin):
        set_adapter_response(...)  -- configure adapter return for a media_buy_id
        set_adapter_error(exc)     -- make the adapter raise an exception
        call_impl(...)             -- call _get_media_buy_delivery_impl (DeliveryDispatchMixin)

    Unit-only API:
        add_buy(...)               -- add a mock MediaBuy to the UoW repo
    """

    MODULE = "src.core.tools.media_buy_delivery"
    EXTERNAL_PATCHES = {
        "uow": f"{MODULE}.MediaBuyUoW",
        "circuit_open": f"{MODULE}._is_circuit_breaker_open",
        "delivery_uow": f"{MODULE}.DeliveryUoW",
    }

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._buys: list[MagicMock] = []
        self._adapter_responses: dict[str, AdapterGetMediaBuyDeliveryResponse] = {}
        self._adapter_error: Exception | None = None
        self._uow_instance: MagicMock | None = None

    def _configure_mocks(self) -> None:
        # UoW: replace mock class with make_mock_uow
        uow_cls, self._uow_instance = make_mock_uow()
        self.mock["uow"].return_value = self._uow_instance
        # Wire context manager protocol through the class mock
        self.mock["uow"].return_value.__enter__ = self._uow_instance.__enter__
        self.mock["uow"].return_value.__exit__ = self._uow_instance.__exit__

        # Adapter: default happy path (from mixin)
        self._configure_adapter_mock()
        # Every stored buy reaches that adapter: the mocked repositories hold no products to
        # group the buys by (buys_on_one_adapter).
        grouping = buys_on_one_adapter(lambda: self.mock["adapter"].return_value)
        grouping.start()
        self._guard("patch:buy_grouping", grouping.stop)

        # Circuit breaker: CLOSED. A bare MagicMock return value is TRUTHY, so leaving it
        # unset runs every test in this env with the breaker OPEN — which rewrites an
        # active buy's status to "reporting_delayed" before any assertion sees it.
        self.mock["circuit_open"].return_value = False

        # The poll sequence counter answers with an INT, which is the only thing
        # ``get_max_sequence_number() -> int`` can return and the only thing the
        # response's ``sequence_number: int | None`` can carry. Unset, ``max_seq + 1`` is
        # another MagicMock: adcp 6.6.0's lax ``int | None`` coerced it through
        # ``__int__`` and adcp 9's ``Strict(strict=True)`` refuses it, correctly —
        # get-media-buy-delivery-response.json types the field ``integer``. Same failure
        # shape as the breaker above: the mock answered something production cannot.
        # The poll-sequence stamp runs on its own unit (DeliveryUoW), so it needs the same
        # context-manager wiring as the read's unit above.
        _, delivery_uow = make_mock_uow(repos={"deliveries": MagicMock()})
        delivery_uow.deliveries.get_max_sequence_number.return_value = 0
        self.mock["delivery_uow"].return_value = delivery_uow

    def add_buy(
        self,
        media_buy_id: str = "mb_001",
        start_date: date = date(2025, 1, 1),
        end_date: date | None = None,
        budget: float = 10000.0,
        currency: str = "USD",
        raw_request: dict[str, Any] | None = None,
        is_paused: bool = False,
        status: str = "active",
    ) -> MagicMock:
        """Add a mock MediaBuy to the repository.

        ``status`` is the persisted lifecycle status. It defaults to the
        generic "active" serving state, which ``_get_target_media_buys``
        refines against the flight window so date-only callers still resolve
        to ready/active/completed.

        Returns the mock buy for further customization if needed.
        """
        buy = MagicMock()
        buy.media_buy_id = media_buy_id
        buy.start_date = start_date
        buy.end_date = end_date if end_date is not None else days_from_today(365)
        buy.start_time = None
        buy.end_time = None
        buy.budget = budget
        buy.currency = currency
        buy.is_paused = is_paused
        buy.status = status
        # Packages name a pricing option, because ``package-request.json`` REQUIRES one on
        # every package — a buy without it is a shape ``create_media_buy`` cannot store.
        buy.raw_request = raw_request or {"packages": default_request_packages()}
        self._buys.append(buy)

        # Update repo mock
        if self._uow_instance is not None:
            self._uow_instance.media_buys.get_by_principal.return_value = list(self._buys)

        return buy

    def call_impl(self, **kwargs: Any) -> GetMediaBuyDeliveryResponse:
        return self._call_delivery_impl(**kwargs)

    def set_circuit_open(self, is_open: bool) -> None:
        """Open or close the tenant's reporting circuit breaker for this env.

        The default is CLOSED (``_configure_mocks``). A test about degraded reporting
        states the state it is about here, rather than depending on what an unconfigured
        mock happens to return.
        """
        self.mock["circuit_open"].return_value = is_open
