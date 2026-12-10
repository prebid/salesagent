"""Advertiser identifier resolution for registered adapter names."""

from src.adapters import ADAPTER_REGISTRY
from src.adapters.constants import resolve_adapter_id

# ---------------------------------------------------------------------------
# resolve_adapter_id
# ---------------------------------------------------------------------------


class TestResolveAdapterId:
    """Tests for resolve_adapter_id() — maps adapter name + platform_mappings to ID."""

    def test_gam_nested_advertiser_id(self):
        """GAM adapter resolves advertiser_id from nested google_ad_manager dict."""
        mappings = {"google_ad_manager": {"advertiser_id": "12345"}}
        assert resolve_adapter_id(mappings, "gam") == "12345"

    def test_gam_alias_google_ad_manager(self):
        """'google_ad_manager' adapter name also resolves correctly."""
        mappings = {"google_ad_manager": {"advertiser_id": "99"}}
        assert resolve_adapter_id(mappings, "google_ad_manager") == "99"

    def test_kevel_nested_advertiser_id(self):
        """Kevel adapter resolves advertiser_id from nested kevel dict."""
        mappings = {"kevel": {"advertiser_id": "kv-001"}}
        assert resolve_adapter_id(mappings, "kevel") == "kv-001"

    def test_triton_nested_advertiser_id(self):
        """Triton adapter resolves advertiser_id from nested triton dict."""
        mappings = {"triton": {"advertiser_id": "tri-100"}}
        assert resolve_adapter_id(mappings, "triton") == "tri-100"

    def test_broadstreet_nested_advertiser_id(self):
        """Broadstreet adapter resolves advertiser_id from nested broadstreet dict."""
        mappings = {"broadstreet": {"advertiser_id": "bs-42"}}
        assert resolve_adapter_id(mappings, "broadstreet") == "bs-42"

    def test_mock_nested_advertiser_id(self):
        """Mock adapter resolves advertiser_id from nested mock dict."""
        mappings = {"mock": {"advertiser_id": "mock-1"}}
        assert resolve_adapter_id(mappings, "mock") == "mock-1"

    def test_nested_id_field_fallback(self):
        """When advertiser_id is absent, falls back to 'id' field."""
        mappings = {"kevel": {"id": "fallback-id"}}
        assert resolve_adapter_id(mappings, "kevel") == "fallback-id"

    def test_nested_company_id_field_fallback(self):
        """When advertiser_id and id are absent, falls back to 'company_id'."""
        mappings = {"kevel": {"company_id": "comp-77"}}
        assert resolve_adapter_id(mappings, "kevel") == "comp-77"

    def test_nested_field_priority_order(self):
        """advertiser_id takes priority over id and company_id."""
        mappings = {"mock": {"advertiser_id": "first", "id": "second", "company_id": "third"}}
        assert resolve_adapter_id(mappings, "mock") == "first"

    def test_id_takes_priority_over_company_id(self):
        """id takes priority over company_id when advertiser_id is absent."""
        mappings = {"mock": {"id": "second", "company_id": "third"}}
        assert resolve_adapter_id(mappings, "mock") == "second"

    def test_old_field_name_fallback_gam(self):
        """Falls back to legacy gam_advertiser_id field."""
        mappings = {"gam_advertiser_id": "legacy-gam-99"}
        assert resolve_adapter_id(mappings, "gam") == "legacy-gam-99"

    def test_old_field_name_fallback_kevel(self):
        """Falls back to legacy kevel_advertiser_id field."""
        mappings = {"kevel_advertiser_id": "legacy-kevel-1"}
        assert resolve_adapter_id(mappings, "kevel") == "legacy-kevel-1"

    def test_old_field_name_fallback_triton(self):
        """Falls back to legacy triton_advertiser_id field."""
        mappings = {"triton_advertiser_id": "legacy-triton-5"}
        assert resolve_adapter_id(mappings, "triton") == "legacy-triton-5"

    def test_old_field_name_fallback_broadstreet(self):
        """Falls back to legacy broadstreet_advertiser_id field."""
        mappings = {"broadstreet_advertiser_id": "legacy-bs-3"}
        assert resolve_adapter_id(mappings, "broadstreet") == "legacy-bs-3"

    def test_old_field_name_fallback_mock(self):
        """Falls back to legacy mock_advertiser_id field."""
        mappings = {"mock_advertiser_id": "legacy-mock-7"}
        assert resolve_adapter_id(mappings, "mock") == "legacy-mock-7"

    def test_nested_takes_priority_over_old_field(self):
        """Nested format is preferred over legacy flat field."""
        mappings = {"google_ad_manager": {"advertiser_id": "nested-1"}, "gam_advertiser_id": "legacy-2"}
        assert resolve_adapter_id(mappings, "gam") == "nested-1"

    def test_unknown_adapter_returns_none(self):
        """Unknown adapter name returns None immediately."""
        mappings = {"google_ad_manager": {"advertiser_id": "123"}}
        assert resolve_adapter_id(mappings, "unknown_adapter") is None

    def test_empty_platform_mappings(self):
        """Empty platform_mappings dict returns None."""
        assert resolve_adapter_id({}, "gam") is None

    def test_platform_key_present_but_empty_dict(self):
        """Platform key exists but contains an empty dict; returns None."""
        mappings = {"google_ad_manager": {}}
        assert resolve_adapter_id(mappings, "gam") is None

    def test_none_advertiser_id_returns_none(self):
        """If advertiser_id is explicitly None, returns None."""
        mappings = {"kevel": {"advertiser_id": None}}
        assert resolve_adapter_id(mappings, "kevel") is None

    def test_integer_advertiser_id_coerced_to_string(self):
        """Integer values are coerced to string."""
        mappings = {"mock": {"advertiser_id": 42}}
        assert resolve_adapter_id(mappings, "mock") == "42"

    def test_registered_aliases_resolve_historical_flat_ids(self):
        """Every booking provider can recover a stored pre-nested advertiser identifier."""
        for name in ADAPTER_REGISTRY:
            assert resolve_adapter_id({f"{name}_advertiser_id": "42"}, name) == "42"
        assert resolve_adapter_id({"gam_advertiser_id": "17"}, "google_ad_manager") == "17"
        assert resolve_adapter_id({"triton": {"id": 14}}, "triton_digital") == "14"
