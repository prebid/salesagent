"""Registered principal mappings survive the real ORM writer and repository reader."""

import pytest

from src.core.database.repositories.uow import PrincipalUoW
from src.core.resolved_identity import identity_of
from tests.factories import PrincipalFactory

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("platform", ("broadstreet", "triton"))
@pytest.mark.parametrize("mixed", (False, True))
def test_registered_principal_mapping_survives_storage_and_resolution(factory_session, platform, mixed):
    mappings = {platform: {"advertiser_id": "principal-C"}}
    if mixed:
        mappings.update(
            {
                "google_ad_manager": {"advertiser_id": "different-gam"},
                "kevel": {"advertiser_id": "different-kevel"},
                "mock": {"advertiser_id": "different-mock"},
            }
        )
    principal = PrincipalFactory(platform_mappings=mappings)
    tenant_id, principal_id = principal.tenant_id, principal.principal_id
    # Force the following reads to obtain persisted data, not the factory object.
    factory_session.expunge(principal)

    with PrincipalUoW(tenant_id) as uow:
        assert uow.principals is not None
        stored = uow.principals.get(principal_id)
        assert stored is not None
        assert stored.platform_mappings == mappings

    identity = identity_of(tenant_id, principal_id)
    assert identity.principal.platform_mappings == mappings
    assert identity.principal.get_adapter_id(platform) == "principal-C"
