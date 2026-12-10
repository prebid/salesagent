"""Unit tests for GAM network currency detection and usage."""

from unittest.mock import MagicMock, patch

from src.adapters.gam.utils.health_check import GAMHealthChecker, HealthStatus


class TestHealthCheckCurrency:
    """Test health check returns currency code."""

    # DELETED: test_check_authentication_returns_currency_code_in_details. Its body graded
    # the dry-run short circuit in ``check_authentication`` (HEALTHY with
    # ``details["dry_run"] is True``), and dry-run is deleted from the adapters —
    # ``GAMHealthChecker.__init__`` takes only ``config``. The claim its NAME made,
    # currencyCode reaching ``details``, is graded by
    # ``test_check_authentication_extracts_currency_from_network`` below, so nothing the
    # production code still does went ungraded.

    @patch("src.adapters.gam.utils.health_check.GAMHealthChecker._init_client")
    def test_check_authentication_extracts_currency_from_network(self, mock_init):
        """Test that check_authentication extracts currencyCode from network response."""
        mock_init.return_value = True

        config = {"service_account_key_file": "/fake/path.json", "network_code": "12345"}
        checker = GAMHealthChecker(config)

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

        config = {"service_account_key_file": "/fake/path.json", "network_code": "12345"}
        checker = GAMHealthChecker(config)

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


class TestAdapterConfigCurrency:
    """Test AdapterConfig gam_network_currency field."""

    def test_adapter_config_has_currency_field(self):
        """Test that AdapterConfig model has gam_network_currency field."""
        from src.core.database.models import AdapterConfig

        # Verify the field exists on the model
        assert hasattr(AdapterConfig, "gam_network_currency")

        # Verify it's a mapped column
        mapper = AdapterConfig.__mapper__
        assert "gam_network_currency" in mapper.columns.keys()

    def test_adapter_config_has_secondary_currencies_field(self):
        """Test that AdapterConfig model has gam_secondary_currencies field."""
        from src.core.database.models import AdapterConfig

        # Verify the field exists on the model
        assert hasattr(AdapterConfig, "gam_secondary_currencies")

        # Verify it's a mapped column
        mapper = AdapterConfig.__mapper__
        assert "gam_secondary_currencies" in mapper.columns.keys()

    def test_currency_field_max_length(self):
        """Test that gam_network_currency field has correct max length."""
        from sqlalchemy import String

        from src.core.database.models import AdapterConfig

        mapper = AdapterConfig.__mapper__
        column = mapper.columns["gam_network_currency"]

        # Currency codes should be 3 characters (ISO 4217)
        assert isinstance(column.type, String)
        assert column.type.length == 3
