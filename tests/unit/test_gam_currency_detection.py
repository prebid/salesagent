"""Unit tests for GAM network currency detection and usage."""

from unittest.mock import MagicMock, patch

import pytest

from src.adapters import gam
from src.adapters.gam.managers.orders import GAMOrdersManager
from src.adapters.gam.utils.health_check import GAMHealthChecker, HealthStatus


class TestGAMOrderCurrency:
    """Test create_order currency parameter."""

    @pytest.fixture
    def mock_client_manager(self):
        """Create mock GAM client manager."""
        return MagicMock()

    @pytest.fixture
    def mock_orders_service(self, mock_client_manager):
        """The OrderService GAM would hand back, wired into the client manager.

        ``create_order`` acquires it through ``client_manager.get_service`` at call time,
        so one fixture serves every test here and each one reads its own
        ``createOrders.call_args``.
        """
        service = MagicMock()
        service.createOrders = MagicMock(return_value=[{"id": "12345"}])
        mock_client_manager.get_service.return_value = service
        return service

    @pytest.fixture
    def orders_manager(self, mock_client_manager):
        """The GAM orders manager under test.

        ``GAMOrdersManager.__init__`` takes client_manager, advertiser_id and
        trafficker_id — there is no ``dry_run``, here or on any other adapter. This was the
        "dry-run manager" the three tests below each re-built inline once they needed a real
        one; it is the single construction again.
        """
        return GAMOrdersManager(
            client_manager=mock_client_manager,
            advertiser_id="test_advertiser",
            trafficker_id="test_trafficker",
        )

    def test_create_order_uses_default_usd_currency(self, orders_manager, mock_orders_service):
        """create_order with no ``currency`` argument sends USD to GAM.

        Used to assert the order id started with ``dry_run_order_``. Adapters have no
        dry-run mode, so that oracle does not exist — and it never graded the default
        currency this test is named for. It does now: the claim is what
        ``totalBudget.currencyCode`` carries when the caller omits ``currency``.
        """
        order_id = orders_manager.create_order(
            order_name="Test Order",
            total_budget=1000.0,
        )

        assert order_id == "12345"
        order_data = mock_orders_service.createOrders.call_args[0][0][0]
        assert order_data["totalBudget"]["currencyCode"] == "USD"

    def test_create_order_accepts_custom_currency(self, orders_manager, mock_orders_service):
        """Test that create_order uses specified currency."""
        order_id = orders_manager.create_order(
            order_name="Test Order",
            total_budget=1000.0,
            currency="EUR",
        )

        # Verify the order was created
        assert order_id == "12345"

        # Verify the currency was set correctly in the API call
        call_args = mock_orders_service.createOrders.call_args[0][0]
        assert len(call_args) == 1
        order_data = call_args[0]
        assert order_data["totalBudget"]["currencyCode"] == "EUR"
        assert order_data["totalBudget"]["microAmount"] == 1000_000_000  # 1000 * 1_000_000

    def test_create_order_with_different_currencies(self, orders_manager, mock_orders_service):
        """Test create_order with various currency codes."""
        currencies_to_test = ["USD", "EUR", "GBP", "JPY", "CAD"]

        for currency in currencies_to_test:
            mock_orders_service.createOrders.reset_mock()

            orders_manager.create_order(
                order_name=f"Test Order {currency}",
                total_budget=500.0,
                currency=currency,
            )

            call_args = mock_orders_service.createOrders.call_args[0][0]
            order_data = call_args[0]
            assert order_data["totalBudget"]["currencyCode"] == currency


class TestHealthCheckCurrency:
    """Test health check returns currency code."""

    # DELETED: test_check_authentication_returns_currency_code_in_details. Its body graded
    # the dry-run short circuit in ``check_authentication`` (HEALTHY with
    # ``details["dry_run"] is True``), and dry-run is deleted from the adapters —
    # ``GAMHealthChecker.__init__`` takes only GAM's settings. The claim its NAME made,
    # currencyCode reaching ``details``, is graded by
    # ``test_check_authentication_extracts_currency_from_network`` below, so nothing the
    # production code still does went ungraded.

    @patch("src.adapters.gam.utils.health_check.GAMHealthChecker._init_client")
    def test_check_authentication_extracts_currency_from_network(self, mock_init):
        """Test that check_authentication extracts currencyCode from network response."""
        mock_init.return_value = True

        checker = GAMHealthChecker(gam.Settings(network_code="12345"))

        # Create mock client and network service
        mock_client = MagicMock()
        mock_network_service = MagicMock()
        mock_network_service.getCurrentNetwork.return_value = {
            "networkCode": "12345",
            "displayName": "Test Network",
            "currencyCode": "EUR",
            "secondaryCurrencyCodes": ["GBP", "USD"],
        }
        mock_client.GetService.return_value = mock_network_service
        checker.client = mock_client

        result = checker.check_authentication()

        assert result.status == HealthStatus.HEALTHY
        assert result.details.get("network_code") == "12345"
        assert result.details.get("display_name") == "Test Network"
        assert result.details.get("currency_code") == "EUR"
        assert result.details.get("secondary_currency_codes") == ["GBP", "USD"]

    @patch("src.adapters.gam.utils.health_check.GAMHealthChecker._init_client")
    def test_check_authentication_handles_no_secondary_currencies(self, mock_init):
        """Test that check_authentication handles networks without secondary currencies."""
        mock_init.return_value = True

        checker = GAMHealthChecker(gam.Settings(network_code="12345"))

        # Create mock client with no secondary currencies
        mock_client = MagicMock()
        mock_network_service = MagicMock()
        mock_network_service.getCurrentNetwork.return_value = {
            "networkCode": "12345",
            "displayName": "Test Network",
            "currencyCode": "USD",
            # Note: secondaryCurrencyCodes not present
        }
        mock_client.GetService.return_value = mock_network_service
        checker.client = mock_client

        result = checker.check_authentication()

        assert result.status == HealthStatus.HEALTHY
        assert result.details.get("currency_code") == "USD"
        assert result.details.get("secondary_currency_codes") == []


class TestGamSettingsCurrencies:
    """GAM accepts its network's currency and the network's secondary currencies."""

    def test_the_network_and_secondary_currencies_are_supported(self):
        settings = gam.Settings(network_currency="EUR", secondary_currencies=["GBP", "USD"])

        assert settings.supported_currencies() == frozenset({"EUR", "GBP", "USD"})

    def test_any_currency_before_the_network_currency_is_known(self):
        assert gam.Settings(secondary_currencies=["GBP"]).supported_currencies() is None
