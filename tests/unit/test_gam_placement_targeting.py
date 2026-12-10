"""The seller's GAM placement-targeting schema and legacy placement selector."""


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
