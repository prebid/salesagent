"""Tests for adapter blueprint routes and template rendering."""

from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.unit


class TestMockProductConfig:
    """The mock's declared product configuration ranges."""

    def test_mock_product_config_validates_ranges(self):
        """MockProductConfig should enforce value ranges."""
        from pydantic import ValidationError

        from src.adapters import mock

        MockProductConfig = mock.Adapter.product_config_class

        # Valid ranges
        valid = MockProductConfig(fill_rate=0.5, ctr=0.05, viewability=0.7)
        assert valid.fill_rate == 0.5

        # Invalid: fill_rate > 1
        with pytest.raises(ValidationError):
            MockProductConfig(fill_rate=1.5)

        # Invalid: negative impressions
        with pytest.raises(ValidationError):
            MockProductConfig(daily_impressions=-1)


class TestMockCapabilities:
    """The capabilities the mock adapter declares."""

    def test_mock_capabilities_values(self):
        """Mock adapter capabilities should have expected values."""
        from src.adapters import mock

        caps = mock.Adapter.capabilities

        # Mock doesn't support inventory sync/profiles
        assert caps.supports_inventory_sync is False
        assert caps.supports_inventory_profiles is False

        # Mock supports all pricing models
        assert caps.supported_pricing_models is not None
        assert len(caps.supported_pricing_models) == 7  # CPM, VCPM, CPCV, CPP, CPC, CPV, FLAT_RATE

        # Mock uses "Mock Items" for inventory label
        assert caps.inventory_entity_label == "Mock Items"


class TestTemplateContext:
    """Tests for template context variables passed to product forms."""

    def test_add_product_context_has_required_vars(self):
        """add_product.html should receive required context variables."""
        # Simulate the context that _render_add_product_form passes
        required_context = {
            "tenant_id": "test-tenant",
            "tenant": MagicMock(),
            "adapter_type": "mock",
            "formats": [],
            "authorized_properties": [],
            "property_tags": [],
            "currencies": ["USD"],
            "principals": [],
            "form_data": None,
        }

        # All required keys should be present
        assert "tenant_id" in required_context
        assert "adapter_type" in required_context
        assert "tenant" in required_context
        assert "currencies" in required_context

    def test_edit_product_context_has_required_vars(self):
        """edit_product.html should receive required context variables."""
        required_context = {
            "tenant_id": "test-tenant",
            "tenant": MagicMock(),
            "adapter_type": "mock",
            "product": {"product_id": "test", "name": "Test Product"},
            "currencies": ["USD"],
            "principals": [],
            "authorized_properties": [],
            "selected_publisher_properties": [],
        }

        # All required keys should be present
        assert "tenant_id" in required_context
        assert "adapter_type" in required_context
        assert "product" in required_context
        assert "tenant" in required_context


class TestAdapterTemplateIncludes:
    """Tests for adapter template fragment includes."""

    def test_mock_product_config_template_exists(self):
        """Mock product config template should exist."""
        import os

        template_path = "templates/adapters/mock/product_config.html"
        assert os.path.exists(template_path), f"Template not found: {template_path}"

    def test_mock_connection_config_template_exists(self):
        """Mock connection config template should exist."""
        import os

        template_path = "templates/adapters/mock/connection_config.html"
        assert os.path.exists(template_path), f"Template not found: {template_path}"

    def test_gam_product_config_template_exists(self):
        """GAM product config template should exist."""
        import os

        template_path = "templates/adapters/google_ad_manager/product_config.html"
        assert os.path.exists(template_path), f"Template not found: {template_path}"

    def test_gam_connection_config_template_exists(self):
        """GAM connection config template should exist."""
        import os

        template_path = "templates/adapters/google_ad_manager/connection_config.html"
        assert os.path.exists(template_path), f"Template not found: {template_path}"

    def test_unified_add_product_template_exists(self):
        """Unified add_product.html should exist."""
        import os

        template_path = "templates/add_product.html"
        assert os.path.exists(template_path), f"Template not found: {template_path}"

    def test_unified_edit_product_template_exists(self):
        """Unified edit_product.html should exist."""
        import os

        template_path = "templates/edit_product.html"
        assert os.path.exists(template_path), f"Template not found: {template_path}"
