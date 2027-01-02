"""Tests for adapter configuration API endpoints."""

import pytest

from src.adapters import mock

pytestmark = pytest.mark.unit


class TestAdapterConfigAPI:
    """Tests for /api/adapter-config endpoint."""

    def test_mock_connection_config_validation(self):
        """mock.Settings should validate input."""
        config_class = mock.Settings

        # Valid config
        valid = config_class(manual_approval_required=True)
        assert valid.manual_approval_required is True

        # Defaults
        default = config_class()
        assert default.manual_approval_required is False

    def test_mock_capabilities(self):
        """Mock adapter should declare its capabilities."""
        caps = mock.Adapter.capabilities

        assert caps is not None
        assert caps.supports_geo_targeting is True
        assert caps.supported_pricing_models is not None
        assert "cpm" in caps.supported_pricing_models
        assert "flat_rate" in caps.supported_pricing_models


class TestCapabilitiesEndpoint:
    """Tests for /api/adapters/<type>/capabilities endpoint."""

    def test_capabilities_structure(self):
        """Capabilities should be serializable to dict."""
        from dataclasses import asdict

        caps_dict = asdict(mock.Adapter.capabilities)

        assert isinstance(caps_dict, dict)
        assert "supports_inventory_sync" in caps_dict
        assert "supports_geo_targeting" in caps_dict
        assert "supported_pricing_models" in caps_dict
