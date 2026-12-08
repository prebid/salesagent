"""Pure document validation; exception checks do not grade buyer wire errors."""

import pytest
from pydantic import ValidationError

from src.core.json_validators import PlatformMappingModel

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("platform", ("google_ad_manager", "kevel", "mock", "broadstreet", "triton"))
def test_declared_platform_mapping_preserves_its_document(platform):
    document = {platform: {"advertiser_id": "opaque-advertiser"}}
    assert PlatformMappingModel.model_validate(document).model_dump(exclude_none=True) == document


@pytest.mark.parametrize(
    "document",
    (
        {},
        {"unknown": {"advertiser_id": "unknown"}},
        {"broadstreet": {}},
        {"triton": None},
        {"broadstreet": ["not-a-map"]},
        {"triton": "not-a-map"},
    ),
)
def test_empty_unknown_or_wrong_mapping_type_is_refused(document):
    with pytest.raises(ValidationError):
        PlatformMappingModel.model_validate(document)


@pytest.mark.parametrize("platform", ("broadstreet", "triton"))
def test_wrong_registered_mapping_type_is_refused_beside_a_valid_mapping(platform):
    document = {"mock": {"advertiser_id": "known"}, platform: "not-a-map"}
    with pytest.raises(ValidationError):
        PlatformMappingModel.model_validate(document)


def test_unknown_platform_stays_excluded_beside_a_declared_mapping():
    known = {"mock": {"advertiser_id": "known"}}
    document = {**known, "unknown": {"advertiser_id": "unknown"}}
    assert PlatformMappingModel.model_validate(document).model_dump(exclude_none=True) == known
