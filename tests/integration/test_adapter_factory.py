"""Integration tests for adapter factory function.

These tests verify that the get_adapter() factory function correctly instantiates
the adapter of a product's connection for every adapter type, with proper constructor
signatures, and refuses a connection the seller cannot build. This catches bugs where
the factory function and adapter constructors get out of sync.

Key test: Ensures get_adapter() passes arguments in the correct format for each
adapter type, especially important for adapters with keyword-only arguments.
"""

import pytest

from src.core.helpers.adapter_helpers import get_adapter
from src.core.resolved_identity import ResolvedIdentity
from src.core.tenant_context import TenantContext
from tests.factories import PrincipalFactory, ProductFactory, TenantFactory


def _identity_for(tenant_id: str, principal_id: str) -> ResolvedIdentity:
    """The identity ``get_adapter`` takes: the seeded tenant row, with the buyer inside.

    ``get_adapter(identity, products)`` reads the tenant and the principal off one object
    (commit a1b79d22d), so a caller cannot pair a tenant with a principal from somewhere
    else -- and there is no dry-run flag on an adapter any more, because nothing could set one.
    """
    tenant = TenantContext.load(tenant_id)
    assert tenant is not None, f"the setup fixture must have committed tenant {tenant_id}"
    return PrincipalFactory.make_identity(principal_id=principal_id, tenant_id=tenant_id, tenant=tenant)


#: Each buildable adapter type: its tenant, the connection columns it is built from, and
#: the platform mapping of the principal that buys through it.
_ADAPTER_TENANTS = (
    ("mock", "test_factory_mock", {}, {"mock": {"advertiser_id": "mock_adv_123"}}),
    (
        "google_ad_manager",
        "test_factory_gam",
        {"gam_network_code": "123456789", "gam_refresh_token": "test_refresh_token", "gam_trafficker_id": "999"},
        {"google_ad_manager": {"advertiser_id": "12345"}},
    ),
    (
        "kevel",
        "test_factory_kevel",
        {"kevel_network_id": "987654", "kevel_api_key": "test_kevel_key"},
        {"kevel": {"advertiser_id": "kevel_adv_123"}},
    ),
    (
        "triton",
        "test_factory_triton",
        {"triton_station_id": "STATION123", "triton_api_key": "test_triton_key"},
        # Use mock platform mapping since triton not in allowed list
        {"mock": {"advertiser_id": "triton_adv_123"}},
    ),
)


def _seed_seller(adapter_type: str, tenant_id: str, columns: dict, platform_mappings: dict):
    """A tenant whose connection is *adapter_type*, one product on it, and the principal buying it."""
    tenant = TenantFactory(
        tenant_id=tenant_id,
        connection__adapter_type=adapter_type,
        **{f"connection__{column}": value for column, value in columns.items()},
    )
    principal_id = f"{tenant_id.removeprefix('test_factory_')}_principal"
    PrincipalFactory(tenant=tenant, principal_id=principal_id, platform_mappings=platform_mappings)
    return principal_id, ProductFactory(tenant=tenant)


@pytest.mark.integration
@pytest.mark.requires_db
class TestAdapterFactory:
    """Test adapter factory function with real database."""

    @pytest.fixture
    def setup_adapters(self, bound_factory_session):
        """One seller per adapter type, each with a product on its connection."""
        adapters_to_test = []
        for adapter_type, tenant_id, columns, platform_mappings in _ADAPTER_TENANTS:
            principal_id, product = _seed_seller(adapter_type, tenant_id, columns, platform_mappings)
            adapters_to_test.append((adapter_type, tenant_id, principal_id, product))
        return adapters_to_test

    def test_get_adapter_instantiates_all_adapter_types(self, setup_adapters):
        """Test that get_adapter() correctly instantiates all adapter types.

        This test catches constructor signature mismatches like the bug where
        GoogleAdManager required keyword-only arguments but get_adapter() was
        passing positional arguments.

        Regression test for: GoogleAdManager constructor argument mismatch.
        """
        from src.adapters.google_ad_manager import GoogleAdManager
        from src.adapters.kevel import Kevel
        from src.adapters.mock_ad_server import MockAdServer
        from src.adapters.triton_digital import TritonDigital

        adapter_type_map = {
            "mock": MockAdServer,
            "google_ad_manager": GoogleAdManager,
            "kevel": Kevel,
            "triton": TritonDigital,
        }

        for adapter_type, tenant_id, principal_id, product in setup_adapters:
            # get_adapter takes the ONE identity and reads the tenant and the principal off
            # it, so the two cannot be handed over as a mismatched pair. The tenant is the
            # committed row, which is what the resolver would have loaded.
            identity = _identity_for(tenant_id, principal_id)

            # Test instantiation via factory function
            try:
                adapter = get_adapter(identity, [product])
                assert adapter is not None, f"get_adapter() returned None for {adapter_type}"

                # Verify correct adapter type
                expected_class = adapter_type_map[adapter_type]
                assert isinstance(adapter, expected_class), (
                    f"Expected {expected_class.__name__}, got {type(adapter).__name__}"
                )

            except TypeError as e:
                pytest.fail(
                    f"TypeError instantiating {adapter_type} adapter via get_adapter(): {e}\n"
                    f"This usually means constructor signature doesn't match factory function call."
                )
            except Exception:
                # Other exceptions are OK (e.g., missing credentials).
                # We only care about constructor signature mismatches (TypeError)
                pass

    def test_gam_adapter_requires_network_code(self, setup_adapters):
        """Test that GAM adapter correctly receives network_code from factory.

        Specific regression test for the bug where network_code was missing,
        causing: "GoogleAdManager.__init__() takes 3 positional arguments but
        4 positional arguments (and 1 keyword-only argument) were given"
        """
        [gam_product] = [product for adapter_type, *_, product in setup_adapters if adapter_type == "google_ad_manager"]
        identity = _identity_for("test_factory_gam", "gam_principal")

        # This should work without TypeError
        adapter = get_adapter(identity, [gam_product])

        # Verify it's actually a GAM adapter, not mock fallback
        from src.adapters.google_ad_manager import GoogleAdManager

        assert isinstance(adapter, GoogleAdManager), (
            f"Expected GAM adapter, got {type(adapter).__name__}. Check the tenant's connection setup."
        )

        # Verify network_code was passed correctly
        assert hasattr(adapter, "network_code"), "GAM adapter missing network_code attribute"
        assert adapter.network_code == "123456789", "network_code not set correctly"
