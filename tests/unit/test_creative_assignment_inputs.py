"""Pure detached normalization; wire effects are graded by original-request BDD."""

import pytest

from src.core.creative_assignment_inputs import package_creative_inputs
from src.core.exceptions import AdCPValidationError
from tests.factories.request import PackageRequestFactory


def _package(**terms):
    return PackageRequestFactory.build(product_id="product", pricing_option_id="pricing", budget=1000, **terms)


def test_equal_legacy_and_canonical_occurrences_coalesce_without_mutating_the_request():
    package = _package(creative_ids=["creative"], creative_assignments=[{"creative_id": "creative"}])
    (inputs,) = package_creative_inputs([package])
    assert len(inputs.library) == 1
    assert inputs.library[0].weight is None
    assert inputs.inline == ()
    assert package.creative_ids == ["creative"]
    assert len(package.creative_assignments) == 1


def test_detached_nested_publisher_route_does_not_share_the_request():
    package = _package(
        creative_assignments=[
            {
                "creative_id": "creative",
                "weight": 0.25,
                "placement_refs": [{"publisher_domain": "publisher.example", "placement_id": "slot"}],
                "placement_ids": ["ignored"],
            }
        ]
    )
    (inputs,) = package_creative_inputs([package])
    package.creative_assignments[0].placement_refs[0].publisher_domain = "other.example"
    assert inputs.library[0].placement_refs[0].publisher_domain == "publisher.example"
    assert inputs.library[0].placement_ids is None
    assert inputs.library[0].weight == 0.25
    assert package.creative_assignments[0].placement_ids == ["ignored"]


def test_conflicting_occurrences_refuse_at_the_original_canonical_source():
    package = _package(creative_ids=["creative"], creative_assignments=[{"creative_id": "creative", "weight": 0.0}])
    with pytest.raises(AdCPValidationError) as error:
        package_creative_inputs([package])
    assert error.value.field == "packages[0].creative_assignments[0].creative_id"
    assert package.creative_ids == ["creative"]
