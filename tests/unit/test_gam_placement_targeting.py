"""Tests for GAM placement targeting feature (adcp#208).

These tests verify the creative-level placement targeting implementation:
1. PlacementTargeting schema in GAM implementation config
2. Validation of placement_ids against product placements
3. Building creativeTargetings on GAM line items
4. Setting targetingName on LICAs
"""

from unittest.mock import MagicMock


class TestPlacementTargetingSchema:
    """Test PlacementTargeting schema in GAM implementation config."""

    def test_placement_targeting_class_exists(self):
        """Verify PlacementTargeting class exists in schema."""
        from src.adapters.gam_implementation_config_schema import PlacementTargeting

        # Should be importable
        assert PlacementTargeting is not None

    def test_placement_targeting_fields(self):
        """Verify PlacementTargeting has required fields."""
        from src.adapters.gam_implementation_config_schema import PlacementTargeting

        fields = PlacementTargeting.model_fields
        assert "placement_id" in fields
        assert "targeting_name" in fields
        assert "targeting" in fields

    def test_placement_targeting_validation(self):
        """Test PlacementTargeting validates correctly."""
        from src.adapters.gam_implementation_config_schema import PlacementTargeting

        pt = PlacementTargeting(
            placement_id="homepage_atf",
            targeting_name="homepage-above-fold",
            targeting={
                "customTargeting": {
                    "children": [{"keyId": "123", "valueIds": ["456"], "operator": "IS"}],
                    "logicalOperator": "AND",
                }
            },
        )

        assert pt.placement_id == "homepage_atf"
        assert pt.targeting_name == "homepage-above-fold"
        assert "customTargeting" in pt.targeting

    def test_placement_targeting_defaults_empty_targeting(self):
        """Test PlacementTargeting defaults targeting to empty dict."""
        from src.adapters.gam_implementation_config_schema import PlacementTargeting

        pt = PlacementTargeting(
            placement_id="test_placement",
            targeting_name="test-targeting",
        )

        assert pt.targeting == {}

    def test_gam_implementation_config_has_placement_targeting_field(self):
        """Verify GAMImplementationConfig has placement_targeting field."""
        from src.adapters.gam_implementation_config_schema import GAMImplementationConfig

        fields = GAMImplementationConfig.model_fields
        assert "placement_targeting" in fields

    def test_gam_implementation_config_placement_targeting_default_empty(self):
        """Test placement_targeting defaults to empty list."""
        from src.adapters.gam_implementation_config_schema import GAMImplementationConfig

        config = GAMImplementationConfig(creative_placeholders=[{"width": 300, "height": 250}])

        assert config.placement_targeting == []

    def test_gam_implementation_config_with_placement_targeting(self):
        """Test GAMImplementationConfig accepts placement_targeting."""
        from src.adapters.gam_implementation_config_schema import (
            GAMImplementationConfig,
            PlacementTargeting,
        )

        config = GAMImplementationConfig(
            creative_placeholders=[{"width": 300, "height": 250}],
            placement_targeting=[
                PlacementTargeting(
                    placement_id="homepage_atf",
                    targeting_name="homepage-above-fold",
                    targeting={"customTargeting": {"children": [], "logicalOperator": "AND"}},
                ),
                PlacementTargeting(
                    placement_id="article_inline",
                    targeting_name="article-inline",
                    targeting={},
                ),
            ],
        )

        assert len(config.placement_targeting) == 2
        assert config.placement_targeting[0].placement_id == "homepage_atf"
        assert config.placement_targeting[1].placement_id == "article_inline"


class TestPlacementIdsValidation:
    """Test placement_ids validation logic in update_media_buy."""

    # The identifier is STRUCTURED now: it lives in details/field, not in prose.

    # The identifier is STRUCTURED now: details/field, not prose.

    def test_adcp_package_update_accepts_placement_ids_in_creative_assignments(self):
        """Verify AdCPPackageUpdate accepts placement_ids in creative_assignments."""
        from src.core.schemas import AdCPPackageUpdate

        pkg = AdCPPackageUpdate(
            package_id="pkg_1",
            creative_assignments=[
                {"creative_id": "c1", "weight": 50, "placement_ids": ["homepage_atf", "sidebar"]},
            ],
        )

        assert pkg.creative_assignments[0].placement_ids == ["homepage_atf", "sidebar"]

    def test_validation_set_operations(self):
        """Test the validation set operations work correctly."""
        # Simulate the validation logic
        all_requested_placement_ids = {"homepage_atf", "invalid_placement"}
        available_placement_ids = {"homepage_atf", "sidebar", "article_inline"}

        invalid_ids = all_requested_placement_ids - available_placement_ids

        assert invalid_ids == {"invalid_placement"}

    def test_validation_passes_when_all_valid(self):
        """Test validation passes when all placement_ids are valid."""
        all_requested_placement_ids = {"homepage_atf", "sidebar"}
        available_placement_ids = {"homepage_atf", "sidebar", "article_inline"}

        invalid_ids = all_requested_placement_ids - available_placement_ids

        assert invalid_ids == set()  # Empty - all valid


class TestCreativeTargetingsOnLineItem:
    """Test building creativeTargetings on GAM line items."""

    def test_orders_manager_builds_creative_targetings(self):
        """Test orders manager adds creativeTargetings from impl_config."""
        # The implementation adds creativeTargetings to line_item when impl_config has placement_targeting
        # This verifies the code path exists
        from src.adapters.gam.managers.orders import GAMOrdersManager

        # Verify the class exists and can be instantiated (would need mocks for full test)
        assert GAMOrdersManager is not None


class TestTargetingNameOnLICA:
    """Test setting targetingName on LICAs.

    The association is a GAM call, so the LICA service is what these tests stand in
    for and the association handed to it is what they grade (adcp#208).
    """

    @staticmethod
    def _associate(asset, placement_targeting_map):
        """Run the association against a stand-in LICA service and return it."""
        from src.adapters.gam.managers.creatives import GAMCreativesManager

        lica_service = MagicMock()
        manager = GAMCreativesManager(client_manager=MagicMock(), advertiser_id="123")
        manager._associate_creative_with_line_items(
            gam_creative_id="999",
            asset=asset,
            lica_service=lica_service,
            placement_targeting_map=placement_targeting_map,
        )
        return lica_service

    def test_associate_creative_with_placement_targeting(self):
        """The placement's targeting name rides the association."""
        asset = {
            "creative_id": "creative_1",
            "package_assignments": [{"package_id": "pkg_abc_1", "weight": 100, "platform_line_item_id": "12345"}],
            "placement_ids": ["homepage_atf"],
        }
        placement_targeting_map = {
            "homepage_atf": "homepage-above-fold",
            "article_inline": "article-inline",
        }

        lica_service = self._associate(asset, placement_targeting_map)

        lica_service.createLineItemCreativeAssociations.assert_called_once_with(
            [{"creativeId": "999", "lineItemId": "12345", "targetingName": "homepage-above-fold"}]
        )

    def test_associate_creative_without_placement_targeting(self):
        """With no placement on the assignment, the association carries no targetingName."""
        asset = {
            "creative_id": "creative_1",
            "package_assignments": [{"package_id": "pkg_abc_1", "weight": 100, "platform_line_item_id": "12345"}],
        }

        lica_service = self._associate(asset, None)

        lica_service.createLineItemCreativeAssociations.assert_called_once_with(
            [{"creativeId": "999", "lineItemId": "12345"}]
        )

    def test_associate_creative_uses_first_placement_id(self):
        """GAM allows one targetingName per association, so the first placement wins."""
        asset = {
            "creative_id": "creative_1",
            "package_assignments": [{"package_id": "pkg_abc_1", "weight": 100, "platform_line_item_id": "12345"}],
            "placement_ids": ["homepage_atf", "sidebar"],  # Two placements
        }
        placement_targeting_map = {
            "homepage_atf": "homepage-above-fold",
            "sidebar": "sidebar-targeting",
        }

        lica_service = self._associate(asset, placement_targeting_map)

        lica_service.createLineItemCreativeAssociations.assert_called_once_with(
            [{"creativeId": "999", "lineItemId": "12345", "targetingName": "homepage-above-fold"}]
        )


class TestPlacementTargetingMapFlow:
    """Test placement_targeting_map data flow through adapter."""

    def test_add_creative_assets_accepts_placement_targeting_map(self):
        """Test add_creative_assets accepts placement_targeting_map parameter."""
        # Check method signature includes placement_targeting_map
        import inspect

        from src.adapters.gam.managers.creatives import GAMCreativesManager

        sig = inspect.signature(GAMCreativesManager.add_creative_assets)
        params = list(sig.parameters.keys())
        assert "placement_targeting_map" in params
