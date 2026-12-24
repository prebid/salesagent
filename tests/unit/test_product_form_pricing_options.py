import pytest

from src.admin.blueprints.products import parse_pricing_options_from_form
from src.core.operator_errors import FormIssue, InvalidFormInput

_OPTIONAL_FIELDS = [
    ("cpm_auction", "p25_0"),
    ("cpm_auction", "p50_0"),
    ("cpm_auction", "p75_0"),
    ("cpm_auction", "p90_0"),
    ("cpm_fixed", "min_spend_0"),
    ("cpp", "min_points_0"),
    ("cpv", "view_threshold_0"),
]


def _form(pricing_model: str, **fields: str) -> dict[str, str]:
    return {"pricing_model_0": pricing_model, "currency_0": "USD", "rate_0": "10.00", "floor_0": "2.00", **fields}


def _refused_issues(form: dict[str, str]) -> tuple[FormIssue, ...]:
    with pytest.raises(InvalidFormInput) as refused:
        parse_pricing_options_from_form(form)
    return refused.value.issues


@pytest.mark.parametrize("raw", ["abc", "1,000", "1,50", "$5", "nan", "inf", "-Infinity", "1e999"])
@pytest.mark.parametrize(("pricing_model", "field"), _OPTIONAL_FIELDS)
def test_an_optional_value_that_is_not_a_number_is_refused_for_its_field(pricing_model, field, raw):
    assert _refused_issues(_form(pricing_model, **{field: raw})) == (FormIssue(field, f"{field} must be a number"),)


@pytest.mark.parametrize("raw", ["", "   "])
@pytest.mark.parametrize(("pricing_model", "field"), _OPTIONAL_FIELDS)
def test_a_blank_optional_value_is_not_set(pricing_model, field, raw):
    [option] = parse_pricing_options_from_form(_form(pricing_model, **{field: raw}))

    assert option.min_spend_per_package is None
    assert option.parameters is None
    assert option.price_guidance == ({"floor": 2.0} if pricing_model == "cpm_auction" else None)


@pytest.mark.parametrize(
    ("raw", "text"),
    [("-0.1", "view_threshold_0 must be at least 0.0"), ("50", "view_threshold_0 must be at most 1.0")],
)
def test_a_view_threshold_outside_zero_to_one_is_refused(raw, text):
    assert _refused_issues(_form("cpv", view_threshold_0=raw)) == (FormIssue("view_threshold_0", text),)


@pytest.mark.parametrize(("raw", "stored"), [("0", 0.0), (" 0.5 ", 0.5), ("1", 1.0)])
def test_a_view_threshold_from_zero_to_one_is_kept(raw, stored):
    [option] = parse_pricing_options_from_form(_form("cpv", view_threshold_0=raw))

    assert option.parameters == {"view_threshold": stored}


def test_zero_min_points_are_kept_beside_the_demographic():
    [option] = parse_pricing_options_from_form(_form("cpp", demographic_0="A18-49", min_points_0="0"))

    assert option.parameters == {"demographic": "A18-49", "min_points": 0.0}


def test_a_demographic_alone_is_kept():
    [option] = parse_pricing_options_from_form(_form("cpp", demographic_0="A18-49"))

    assert option.parameters == {"demographic": "A18-49"}


def test_a_pricing_option_whose_index_is_not_an_integer_is_refused():
    assert _refused_issues(_form("cpm_fixed", pricing_model_x="cpm_fixed")) == (
        FormIssue("pricing_model_x", "pricing_model_x must be a number"),
    )
