"""A GAM product's stored ``native_style_id``, read through the model that declares it.

A unit test because the subject is a pure function: a stored configuration in, the creative
template id the line item is booked with (or pydantic's refusal) out. What a buyer sees of
it, the booking and the CONFIGURATION_ERROR, is graded in
``tests/bdd/features/local-gam-seller.feature``.

Read through ``GamBookingSettings``, the model the booking reads a stored configuration
through and ``GAMImplementationConfig`` extends, so there is one field to test.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from src.adapters.gam_implementation_config_schema import GamBookingSettings, GAMImplementationConfig

_READ = [
    pytest.param({}, None, id="absent"),
    pytest.param({"native_style_id": None}, None, id="null"),
    pytest.param({"native_style_id": ""}, None, id="empty-string"),
    pytest.param({"native_style_id": "987654"}, 987654, id="digits"),
    pytest.param({"native_style_id": 987654}, 987654, id="json-number"),
    pytest.param({"native_style_id": 2**63 - 1}, 2**63 - 1, id="largest-xsd-long"),
]

_REFUSED = [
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


@pytest.mark.parametrize(("stored_config", "template_id"), _READ)
def test_a_stored_native_style_id_is_read_as_the_template_id_or_unset(
    stored_config: dict[str, Any], template_id: int | None
):
    """Digits and a JSON number are the same id, held as the integer GAM takes; null and empty are unset."""
    assert GamBookingSettings.model_validate(stored_config).native_style_id == template_id


@pytest.mark.parametrize("stored", _REFUSED)
def test_a_stored_native_style_id_that_is_no_gam_id_is_refused_naming_the_setting(stored: Any):
    """A value that is neither unset nor a positive ``xsd:long`` in ASCII digits never becomes a template id, or unset."""
    with pytest.raises(ValidationError) as exc_info:
        GamBookingSettings.model_validate({"native_style_id": stored})

    assert [error["loc"][0] for error in exc_info.value.errors()] == ["native_style_id"]


def test_the_config_model_declares_the_settings_the_booking_reads():
    """``GAMImplementationConfig`` extends the model the booking reads through, so it declares no second field."""
    assert issubclass(GAMImplementationConfig, GamBookingSettings)
    assert "native_style_id" not in GAMImplementationConfig.__annotations__
    assert "custom_targeting_keys" not in GAMImplementationConfig.__annotations__
