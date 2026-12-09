"""Internal product policy projection; core execution is graded separately."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from src.adapters.base import AdServerAdapter
from src.adapters.broadstreet import BroadstreetAdapter
from src.core.adapter_product import LegacyProductInputs
from src.core.exceptions import AdCPConfigurationError


def test_base_product_policy_requires_no_review():
    source = LegacyProductInputs("product-base", "non_guaranteed", {})

    assert AdServerAdapter.product_requires_human_review(source) is False


def test_broadstreet_missing_mode_retains_manual_review():
    source = LegacyProductInputs("product-broadstreet", "non_guaranteed", {})

    assert BroadstreetAdapter.product_requires_human_review(source) is True


@pytest.mark.parametrize(
    ("mode", "requires_review"),
    [
        ("manual", True),
        ("confirmation_required", True),
        ("automatic", False),
        ("MANUAL", True),
        ("Confirmation_Required", True),
        ("AUTOMATIC", False),
    ],
)
def test_broadstreet_projects_actual_automation_mode(mode, requires_review):
    source = LegacyProductInputs("product-mode", "non_guaranteed", {"automation_mode": mode})

    assert BroadstreetAdapter.product_requires_human_review(source) is requires_review


@pytest.mark.parametrize(
    "config",
    [
        {"automation_mode": "unknown"},
        {"automation_mode": None},
        {"automation_mode": "manual", "frequency_cap": 0},
        {
            "automation_mode": "manual",
            "zone_targeting": [{"zone_id": "007", "sizes": [{"width": "bad", "height": 250}]}],
        },
    ],
)
def test_broadstreet_refuses_invalid_configuration_even_after_review_required(config):
    valid = LegacyProductInputs("product-first", "non_guaranteed", {"automation_mode": "manual"})
    invalid = LegacyProductInputs("product-invalid", "non_guaranteed", config)
    before = deepcopy(config)
    assert BroadstreetAdapter.product_requires_human_review(valid) is True

    with pytest.raises(AdCPConfigurationError) as fault:
        BroadstreetAdapter.product_requires_human_review(invalid)

    assert fault.value.field == "implementation_config"
    assert fault.value.details.product_id == invalid.product_id
    assert isinstance(fault.value.internal_detail, ValidationError)
    assert invalid.implementation_config == before


def test_broadstreet_projection_leaves_nested_source_unchanged_and_reads_each_snapshot():
    source = LegacyProductInputs(
        "product-snapshot",
        "non_guaranteed",
        {
            "automation_mode": "CONFIRMATION_REQUIRED",
            "zone_targeting": [{"zone_id": "007", "sizes": [{"width": 300, "height": 250}]}],
        },
    )
    before = deepcopy(source)

    assert BroadstreetAdapter.product_requires_human_review(source) is True
    assert source == before

    source.implementation_config["automation_mode"] = "automatic"
    assert BroadstreetAdapter.product_requires_human_review(source) is False
    assert before.implementation_config["automation_mode"] == "CONFIRMATION_REQUIRED"
