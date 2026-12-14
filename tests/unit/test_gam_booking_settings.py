"""A GAM product's stored booking settings, read through the models that declare them.

A unit test because the subject is a pure function: a stored configuration in, the typed
setting the line item is booked with (or pydantic's refusal) out. What a buyer sees of it,
the booking and the CONFIGURATION_ERROR, is graded in
``tests/bdd/features/local-gam-seller.feature``. The three stored formats of
``custom_targeting_keys`` are graded in ``tests/unit/test_enhanced_custom_targeting.py``.

Every row runs on ``GamBookingSettings``, the model the booking reads a stored configuration
through, and on ``GAMImplementationConfig``, which extends it. A second declaration of a
setting that reads a value differently fails on that value.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from src.adapters.gam_implementation_config_schema import CustomTargeting, GamBookingSettings, GAMImplementationConfig

#: The two models a stored setting is read through.
both_models = pytest.mark.parametrize("model", [GamBookingSettings, GAMImplementationConfig])

#: What ``GAMImplementationConfig`` requires of a stored configuration besides the setting under test.
_STORED_PRODUCT: dict[str, Any] = {"creative_placeholders": [{"width": 300, "height": 250}]}

_TEMPLATE_READ = [
    pytest.param({}, None, id="absent"),
    pytest.param({"native_style_id": None}, None, id="null"),
    pytest.param({"native_style_id": ""}, None, id="empty-string"),
    pytest.param({"native_style_id": "987654"}, 987654, id="digits"),
    pytest.param({"native_style_id": 987654}, 987654, id="json-number"),
    pytest.param({"native_style_id": 2**63 - 1}, 2**63 - 1, id="largest-xsd-long"),
]

_TEMPLATE_REFUSED = [
    pytest.param("abc", id="letters"),
    pytest.param("98 76", id="space"),
    pytest.param("987654x", id="trailing-letter"),
    pytest.param("１２３", id="full-width-digits"),
    pytest.param("0", id="zero-digits"),
    pytest.param(0, id="zero"),
    pytest.param(-987654, id="negative"),
    pytest.param(2**63, id="above-xsd-long"),
    pytest.param(str(2**63), id="digits-above-xsd-long"),
    pytest.param(987654.0, id="float"),
    pytest.param(False, id="false"),
    pytest.param(True, id="true"),
    pytest.param([], id="empty-list"),
    pytest.param({}, id="empty-object"),
]

_NO_CUSTOM_TARGETING = [
    pytest.param({}, id="absent"),
    pytest.param({"custom_targeting_keys": None}, id="null"),
    pytest.param({"custom_targeting_keys": 0}, id="zero"),
    pytest.param({"custom_targeting_keys": False}, id="false"),
    pytest.param({"custom_targeting_keys": ""}, id="empty-string"),
    pytest.param({"custom_targeting_keys": []}, id="empty-list"),
    pytest.param({"custom_targeting_keys": {}}, id="empty-object"),
]

_CUSTOM_TARGETING_REFUSED = [
    pytest.param(5, id="number"),
    pytest.param(True, id="true"),
    pytest.param(["11001"], id="list"),
    pytest.param("11001=sports", id="text"),
    pytest.param({"groups": "not-a-list"}, id="groups-not-a-list"),
]


def _refused_settings(model: type[GamBookingSettings], stored_config: dict[str, Any]) -> list[Any]:
    """The setting each of pydantic's errors names, when *model* refuses *stored_config*."""
    with pytest.raises(ValidationError) as exc_info:
        model.model_validate(_STORED_PRODUCT | stored_config)
    return [error["loc"][0] for error in exc_info.value.errors()]


@both_models
@pytest.mark.parametrize(("stored_config", "template_id"), _TEMPLATE_READ)
def test_a_stored_native_style_id_is_read_as_the_template_id_or_unset(
    model: type[GamBookingSettings], stored_config: dict[str, Any], template_id: int | None
):
    """Digits and a JSON number are the same id, held as the integer GAM takes; null and empty are unset."""
    assert model.model_validate(_STORED_PRODUCT | stored_config).native_style_id == template_id


@both_models
@pytest.mark.parametrize("stored", _TEMPLATE_REFUSED)
def test_a_stored_native_style_id_that_is_no_gam_id_is_refused_naming_the_setting(
    model: type[GamBookingSettings], stored: Any
):
    """A value that is neither unset nor a positive ``xsd:long`` in ASCII digits never becomes a template id, or unset."""
    assert _refused_settings(model, {"native_style_id": stored}) == ["native_style_id"]


@both_models
@pytest.mark.parametrize("stored_config", _NO_CUSTOM_TARGETING)
def test_a_stored_custom_targeting_that_is_absent_or_falsy_is_no_custom_targeting(
    model: type[GamBookingSettings], stored_config: dict[str, Any]
):
    """A falsy stored value is no custom targeting, as the booking read it before this model did (``... or {}``).

    The product edit page reads the stored value the same way, so a product it shows with
    no custom targeting is one the booking takes.
    """
    assert model.model_validate(_STORED_PRODUCT | stored_config).custom_targeting_keys == CustomTargeting()


@both_models
@pytest.mark.parametrize("stored", _CUSTOM_TARGETING_REFUSED)
def test_a_stored_custom_targeting_that_is_none_of_its_formats_is_refused_naming_the_setting(
    model: type[GamBookingSettings], stored: Any
):
    """A value that is neither falsy nor one of the three stored formats is refused, never read as no targeting."""
    assert _refused_settings(model, {"custom_targeting_keys": stored}) == ["custom_targeting_keys"]
