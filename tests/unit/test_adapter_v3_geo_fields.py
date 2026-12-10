"""Tests for non-GAM adapter v3 geo field consumption.

Regression tests for : ensures all non-GAM adapters read
v3 structured geo fields (geo_countries, geo_regions, geo_metros) instead
of the legacy flat fields (geo_country_any_of, geo_region_any_of, etc.).
"""

from unittest.mock import MagicMock

from src.core.schemas import FrequencyCap, Targeting
from src.core.utils.frequency_cap import suppress_cooldown_minutes
from tests.factories import FrequencyCapFactory


class TestKevelV3GeoFields:
    def test_build_targeting_v3_geo_countries(self):
        from src.adapters.kevel import Kevel

        rows = Kevel._geo(Targeting(geo_countries=["US", "CA"]))
        assert rows == [{"CountryCode": "US", "IsExclude": False}, {"CountryCode": "CA", "IsExclude": False}]

    def test_build_targeting_v3_geo_regions(self):
        from src.adapters.kevel import Kevel

        rows = Kevel._geo(Targeting(geo_countries=["US"], geo_regions=["US-NY", "US-CA"]))
        assert [(row["CountryCode"], row["Region"]) for row in rows] == [("US", "NY"), ("US", "CA")]

    def test_build_targeting_v3_geo_metros_cast_to_int(self):
        from src.adapters.kevel import Kevel

        rows = Kevel._geo(
            Targeting(geo_countries=["US"], geo_metros=[{"system": "nielsen_dma", "values": ["501", "803"]}])
        )
        assert [row["MetroCode"] for row in rows] == [501, 803]

    def test_build_targeting_no_city_field(self):
        from src.adapters.kevel import Kevel

        assert "City" not in Kevel._geo(Targeting(geo_countries=["US"]))[0]

    def test_freq_cap_duration_is_int(self):
        """The cooldown is a float; Kevel's FreqCapDuration must be int."""
        cooldown = suppress_cooldown_minutes(FrequencyCap(suppress_minutes=120.0))
        result = int(max(1, cooldown // 60))
        assert isinstance(result, int)
        assert result == 2

    def test_freq_cap_duration_fractional_hours(self):
        """Partial hours should floor to nearest int."""
        cooldown = suppress_cooldown_minutes(FrequencyCap(suppress_minutes=90.0))
        result = int(max(1, cooldown // 60))
        assert isinstance(result, int)
        assert result == 1

    def test_freq_cap_duration_minimum_one(self):
        """FreqCapDuration must be at least 1 hour."""
        cooldown = suppress_cooldown_minutes(FrequencyCap(suppress_minutes=30.0))
        result = int(max(1, cooldown // 60))
        assert isinstance(result, int)
        assert result == 1

    def test_cooldown_from_the_pins_preferred_suppress_duration(self):
        """``suppress`` is the pin's preferred spelling; ``suppress_minutes`` is deprecated.

        Both adapters read ``suppress_minutes`` directly before the shared helper existed, so
        a cap sent the preferred way produced no vendor cooldown at all.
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


class TestTritonV3GeoFields:
    def test_build_targeting_v3_geo_countries(self):
        from src.adapters.triton_digital import TritonDigital

        rules = TritonDigital._listener_targeting(Targeting(geo_countries=["US", "CA"]))
        assert rules["fields"] == [{"type": "in", "dimension": "country", "values": ["US", "CA"]}]

    def test_build_targeting_v3_geo_regions(self):
        from src.adapters.triton_digital import TritonDigital

        rules = TritonDigital._listener_targeting(Targeting(geo_countries=["US"], geo_regions=["US-NY", "US-CA"]))
        assert rules["type"] == "and"
        assert rules["fields"][1] == {"type": "in", "dimension": "region-iso", "values": ["US-NY", "US-CA"]}

    def test_build_targeting_v3_geo_metros(self):
        from src.adapters.triton_digital import TritonDigital

        rules = TritonDigital._listener_targeting(
            Targeting(geo_countries=["US"], geo_metros=[{"system": "nielsen_dma", "values": ["501"]}])
        )
        assert rules["fields"][1] == {"type": "in", "dimension": "dma", "values": ["501"]}


class TestXandrV3GeoFields:
    """Test Xandr adapter reads v3 field names from targeting dict."""

    def test_targeting_dict_has_v3_country_field(self):
        """model_dump() produces geo_countries, not nested geo.countries."""
        targeting = Targeting(geo_countries=["US", "CA"])
        targeting_dict = targeting.model_dump(exclude_none=True)
        assert "geo_countries" in targeting_dict
        assert targeting_dict["geo_countries"] == ["US", "CA"]

    def test_targeting_dict_has_v3_region_field(self):
        targeting = Targeting(geo_countries=["US"], geo_regions=["US-NY"])
        targeting_dict = targeting.model_dump(exclude_none=True)
        assert "geo_regions" in targeting_dict

    def test_create_targeting_profile_reads_v3_fields(self):
        """_create_targeting_profile should read geo_countries/geo_regions from Targeting model."""
        from src.adapters.xandr import XandrAdapter

        targeting = Targeting(geo_countries=["US", "CA"], geo_regions=["US-NY"])

        # Call _create_targeting_profile via unbound method with mock self + mock _make_request
        mock_self = MagicMock(spec=XandrAdapter)
        mock_self._make_request.return_value = {"response": {"profile": {"id": 999}}}

        profile_id = XandrAdapter._create_targeting_profile(mock_self, targeting)
        assert profile_id == 999

        # Verify the POST call included country/region targets
        call_args = mock_self._make_request.call_args
        profile_data = call_args[0][2]  # positional: method, endpoint, data
        assert profile_data["profile"]["country_targets"] == ["US", "CA"]
        assert profile_data["profile"]["region_targets"] == ["US-NY"]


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
