"""The GAM stand-in preserves the user value's Zeep access contract."""

import pytest

from tests.helpers.gam_client import stub_gam_client


def test_current_user_supports_item_and_attribute_access_but_no_dict_get():
    user = stub_gam_client(current_user_id="2000002").GetService("UserService").getCurrentUser()

    assert user["id"] == user.id == 2000002
    assert user["name"] == user.name == "Stand-in trafficker"
    with pytest.raises(AttributeError, match="get"):
        user.get("name", "Unknown")
