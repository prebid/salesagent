"""A GAM product's stored ``native_style_id``, read through its declared type.

A unit test because the subject is a pure function: a stored value in, the creative template
id the line item is booked with (or pydantic's refusal) out. What a buyer sees of it, the
booking and the CONFIGURATION_ERROR, is graded in
``tests/bdd/features/local-gam-seller.feature``.

Every row is read twice, through the adapter's reader (``native_style_id``) and through the
model field (``GAMImplementationConfig.native_style_id``), so the type the model declares is
the type the booking reads.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from src.adapters.gam_implementation_config_schema import GAMImplementationConfig, native_style_id

#: The one key ``GAMImplementationConfig`` requires.
_REQUIRED = {"creative_placeholders": [{"width": 300, "height": 250}]}

_READ = [
    pytest.param({}, None, id="absent"),
    pytest.param({"native_style_id": None}, None, id="null"),
    pytest.param({"native_style_id": ""}, None, id="empty-string"),
    pytest.param({"native_style_id": "987654"}, 987654, id="digits"),
    pytest.param({"native_style_id": 987654}, 987654, id="json-number"),
]

_REFUSED = [
    pytest.param("abc", id="letters"),
    pytest.param("98 76", id="space"),
    pytest.param("987654x", id="trailing-letter"),
    pytest.param("１２３", id="full-width-digits"),
    pytest.param("0", id="zero-digits"),
    pytest.param(0, id="zero"),
    pytest.param(-987654, id="negative"),
    pytest.param(987654.0, id="float"),
    pytest.param(False, id="false"),
    pytest.param(True, id="true"),
    pytest.param([], id="empty-list"),
    pytest.param({}, id="empty-object"),
]


@pytest.mark.parametrize(("stored_config", "template_id"), _READ)
def test_the_reader_takes_a_stored_native_style_id_as_the_template_id_or_unset(
    stored_config: dict[str, Any], template_id: int | None
):
    """Digits and a JSON number are the same id, held as the integer GAM takes; null and empty are unset."""
    assert native_style_id(stored_config) == template_id


@pytest.mark.parametrize(("stored_config", "template_id"), _READ)
def test_the_model_field_reads_what_the_reader_reads(stored_config: dict[str, Any], template_id: int | None):
    """``GAMImplementationConfig.native_style_id`` is declared with the type the reader reads through."""
    assert GAMImplementationConfig.model_validate({**_REQUIRED, **stored_config}).native_style_id == template_id


@pytest.mark.parametrize("stored", _REFUSED)
def test_the_reader_refuses_a_stored_native_style_id_that_is_no_gam_id(stored: Any):
    """A value that is neither unset nor a positive id in ASCII digits never becomes a template id, or unset."""
    with pytest.raises(ValidationError):
        native_style_id({"native_style_id": stored})


@pytest.mark.parametrize("stored", _REFUSED)
def test_the_model_field_refuses_what_the_reader_refuses(stored: Any):
    """The model refuses the same values, so a config that validates is one the booking can read."""
    with pytest.raises(ValidationError):
        GAMImplementationConfig.model_validate({**_REQUIRED, "native_style_id": stored})
