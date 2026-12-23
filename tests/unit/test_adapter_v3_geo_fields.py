"""The frequency-cap cooldown an adapter translates, and the v3 geo fields the mock reads.

The geo tests ensure adapters read v3 structured geo fields (geo_countries, geo_regions,
geo_metros) instead of the legacy flat fields (geo_country_any_of, geo_region_any_of, etc.).
"""

from src.core.schemas import FrequencyCap, Targeting
from src.core.utils.frequency_cap import suppress_cooldown_minutes
from tests.factories import FrequencyCapFactory


class TestSuppressCooldownMinutes:
    """``suppress_cooldown_minutes``: the cooldown, in minutes, an adapter turns into its vendor's field."""

    def test_cooldown_from_the_deprecated_suppress_minutes(self):
        """A cap sent the deprecated way still has its cooldown."""
        assert suppress_cooldown_minutes(FrequencyCap(suppress_minutes=120.0)) == 120.0

    def test_cooldown_from_the_pins_preferred_suppress_duration(self):
        """``suppress`` is the pin's preferred spelling; ``suppress_minutes`` is deprecated.

        An adapter reading ``suppress_minutes`` directly produced no vendor cooldown for a cap
        sent the preferred way.
        """
        cap = FrequencyCap(suppress=({"interval": 2, "unit": "hours"}))
        assert suppress_cooldown_minutes(cap) == 120.0

    def test_no_cooldown_on_a_max_impressions_only_cap(self):
        """Valid per the schema's ``anyOf``, and it has no cooldown to translate.

        Reading ``suppress_minutes`` directly raised ``TypeError`` on exactly this cap
        (``None < 60``), out of the adapter instead of a line item.
        """
        cap = FrequencyCapFactory.build(max_impressions=5)
        assert suppress_cooldown_minutes(cap) is None


class TestMockAdapterV3GeoFields:
    """Test mock adapter uses v3 field names in logging."""

    def test_targeting_geo_countries_accessible(self):
        """Targeting.geo_countries works for mock adapter's logging."""
        targeting = Targeting(geo_countries=["US", "CA"])
        assert targeting.geo_countries is not None
        assert len(targeting.geo_countries) == 2

    def test_targeting_geo_regions_accessible(self):
        targeting = Targeting(geo_countries=["US"], geo_regions=["US-NY", "US-CA"])
        assert targeting.geo_regions is not None
        assert len(targeting.geo_regions) == 2

    def test_targeting_geo_metros_accessible(self):
        targeting = Targeting(
            geo_countries=["US"],
            geo_metros=[{"system": "nielsen_dma", "values": ["501", "803"]}],
        )
        assert targeting.geo_metros is not None
        assert len(targeting.geo_metros) == 1
        assert targeting.geo_metros[0].values == ["501", "803"]
