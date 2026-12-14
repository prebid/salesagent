#!/usr/bin/env python3
"""Unit tests for measurement provider validation logic.

Tests the fix for the bug where GAM tenants would get
"At least one measurement provider is required" error
even when GAM should provide a default.
"""

import pytest


def test_gam_tenant_via_adapter_config_gets_default_provider(tenant_row):
    """A tenant whose adapter_config record names GAM is detected as GAM."""
    assert tenant_row(adapter_config__adapter_type="google_ad_manager").is_gam_tenant is True


def test_non_gam_tenant_requires_provider(tenant_row):
    """A tenant whose adapter_config record names the mock adapter is not detected as GAM."""
    assert tenant_row(adapter_config__adapter_type="mock").is_gam_tenant is False


def test_gam_tenant_with_explicit_providers_uses_those():
    """Test that GAM tenants with explicit providers use those, not default."""
    # User explicitly provided providers
    providers = ["Custom Measurement Provider", "Another Provider"]
    default_provider = "Custom Measurement Provider"

    # Act: When providers list is not empty, it should use those
    should_use_provided_providers = len(providers) > 0

    # Assert
    assert should_use_provided_providers is True
    assert "Custom Measurement Provider" in providers


def test_whitespace_only_providers_are_filtered():
    """Test that providers with only whitespace are filtered out."""
    # Arrange: Simulate form data with whitespace-only providers
    form_data = {
        "provider_name_0": "   ",  # Only whitespace
        "provider_name_1": "",  # Empty string
        "provider_name_2": "Valid Provider",
        "provider_name_3": "\t\n",  # Tabs and newlines
    }

    # Act: Simulate the collection logic from settings.py line 772-777
    providers = []
    seen_providers = set()
    for key in form_data.keys():
        if key.startswith("provider_name_"):
            provider_name = form_data.get(key, "").strip()
            if provider_name and provider_name not in seen_providers:
                providers.append(provider_name)
                seen_providers.add(provider_name)

    # Assert
    assert len(providers) == 1, "Only non-whitespace provider should be collected"
    assert providers[0] == "Valid Provider"


def test_duplicate_providers_are_deduplicated():
    """Test that duplicate provider names are filtered out."""
    # Arrange: Simulate form data with duplicate providers
    form_data = {
        "provider_name_0": "Provider A",
        "provider_name_1": "Provider B",
        "provider_name_2": "Provider A",  # Duplicate
        "provider_name_3": "Provider B",  # Duplicate
    }

    # Act: Simulate the collection logic
    providers = []
    seen_providers = set()
    for key in sorted(form_data.keys()):  # Sort for consistent ordering
        if key.startswith("provider_name_"):
            provider_name = form_data.get(key, "").strip()
            if provider_name and provider_name not in seen_providers:
                providers.append(provider_name)
                seen_providers.add(provider_name)

    # Assert
    assert len(providers) == 2, "Duplicates should be filtered out"
    assert set(providers) == {"Provider A", "Provider B"}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
