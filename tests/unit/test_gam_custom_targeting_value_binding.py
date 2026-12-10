"""Check producer arguments through the real pinned SDK's statement serialization.

Service responses select manager branches; they do not model which names GAM permits
to be stored. Live query and name-validation evidence remains the paired E receipt.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.adapters.gam.managers.targeting import GAMTargetingManager


@pytest.mark.parametrize("found", [True, False], ids=["existing", "create"])
@pytest.mark.parametrize(
    "value_name",
    ["sports", "sports'news", r"sports\news", r"sports\'news"],
    ids=["plain", "apostrophe", "backslash", "backslash-apostrophe"],
)
def test_lookup_binds_integer_key_and_raw_value_name(value_name, found):
    service = Mock(spec=["getCustomTargetingValuesByStatement", "createCustomTargetingValues"])
    service.getCustomTargetingValuesByStatement.return_value = SimpleNamespace(
        results=[SimpleNamespace(id="31")] if found else []
    )
    service.createCustomTargetingValues.return_value = [{"id": "55"}]
    client = Mock(spec=["GetService"])
    client.GetService.return_value = service
    manager = GAMTargetingManager("test", gam_client=client, targeting_config={})

    result = manager._get_or_create_custom_targeting_value("000123", value_name)

    assert result == (31 if found else 55)
    client.GetService.assert_called_once_with("CustomTargetingService")
    service.getCustomTargetingValuesByStatement.assert_called_once_with(
        {
            "query": "WHERE customTargetingKeyId = :keyId AND name = :name LIMIT 500 OFFSET 0",
            "values": [
                {"key": "keyId", "value": {"value": 123, "xsi_type": "NumberValue"}},
                {"key": "name", "value": {"value": value_name, "xsi_type": "TextValue"}},
            ],
        }
    )
    if found:
        service.createCustomTargetingValues.assert_not_called()
    else:
        service.createCustomTargetingValues.assert_called_once_with(
            [{"customTargetingKeyId": 123, "name": value_name, "displayName": value_name, "matchType": "EXACT"}]
        )
