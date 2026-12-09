"""Integration tests for update_media_buy with database persistence.

Tests the fix for the issue where update_media_buy failed with "Media buy not found"
when the media buy existed in the database but not in the in-memory media_buys dictionary.

This verifies that _verify_principal() queries the database instead of checking
the in-memory dictionary.
"""

import pytest

from src.core.exceptions import AdCPMediaBuyNotFoundError
from src.core.resolved_identity import identity_of
from src.core.schemas import UpdateMediaBuyRequest, UpdateMediaBuyResponse, UpdateMediaBuyResult
from src.core.tools.media_buy_update import _update_media_buy_impl
from tests.factories import MediaBuyFactory
from tests.harness._base import BareIntegrationEnv


@pytest.fixture
def test_tenant_setup(integration_db):
    """The existing persistence checks use the real row's canonical account and grant."""
    with BareIntegrationEnv(tenant_id="test_update_persist", principal_id="test_adv_persist") as env:
        tenant, principal = env.setup_default_data(human_review_required=False)
        account = env.setup_default_account()
        yield env, tenant, principal, account


@pytest.mark.requires_db
def test_update_media_buy_with_database_persisted_buy(test_tenant_setup):
    """Test update_media_buy works with database-persisted media buy.

    This is the main integration test that verifies the fix for the original issue.
    """
    env, tenant, principal, account = test_tenant_setup
    media_buy_id = "buy_integration_test_001"
    MediaBuyFactory(
        tenant=tenant,
        principal=principal,
        account_id=account.account_id,
        media_buy_id=media_buy_id,
        status="active",
    )
    env.get_session().commit()
    identity = identity_of(tenant.tenant_id, principal.principal_id, account.account_id)

    # Test: Call update_media_buy (should not raise "Media buy not found")
    req = UpdateMediaBuyRequest(
        account={"account_id": "acct_test"},
        idempotency_key="test-idem-key-0001",
        media_buy_id=media_buy_id,
    )
    result = _update_media_buy_impl(req=req, identity=identity)

    # Verify response
    assert isinstance(result, UpdateMediaBuyResult)
    response = result  # _impl returns UpdateMediaBuyResult; domain response is on .response
    assert isinstance(response, UpdateMediaBuyResponse)
    assert response.media_buy_id == media_buy_id


# (Retired) test_update_media_buy_requires_context called the implementation with no
# identity at all and expected it to mint AdCPAuthenticationError. Nothing can call it that
# way now: the parameter is required and typed ``AccountIdentity``, so an anonymous caller
# is refused by the resolver before the tool runs -- the refusal has ONE minting site and is
# graded on the wire (BR-UC-003 auth scenarios), not by a tool re-checking it.


@pytest.mark.requires_db
def test_update_media_buy_requires_media_buy_id(test_tenant_setup):
    """Test update_media_buy raises error when media_buy_id is missing."""
    _, tenant, principal, account = test_tenant_setup
    identity = identity_of(tenant.tenant_id, principal.principal_id, account.account_id)

    # media_buy_id that doesn't exist should raise AdCPMediaBuyNotFoundError
    with pytest.raises(AdCPMediaBuyNotFoundError):
        req = UpdateMediaBuyRequest(
            account={"account_id": "acct_test"}, idempotency_key="test-idem-key-0001", media_buy_id="nonexistent_ref"
        )
        _update_media_buy_impl(req=req, identity=identity)
