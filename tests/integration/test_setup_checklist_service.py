"""Tests for setup checklist service."""

import json
import os
from unittest.mock import patch

import pytest
from sqlalchemy import select

from scripts.setup.seed_products import seed_verified_website
from src.adapters import gam
from src.core.adapter_factory import TenantNotConfiguredError, seller_connections
from src.core.database.models import (
    AdapterConfig,
    CurrencyLimit,
    GAMInventory,
    Principal,
    Product,
    Publisher,
    Tenant,
    TenantAuthConfig,
)
from src.core.database.repositories.uow import SigningKeyUoW
from src.core.signing.keys import provision_signing_key
from src.services.setup_checklist_service import (
    AdCPConfigurationError,
    SetupChecklistService,
    get_incomplete_critical_tasks,
    validate_setup_complete,
)
from tests.factories import AdapterConfigFactory, AdvertisingPolicyFactory, TenantFactory
from tests.factories.core import GAMInventoryFactory, stand_in_gam_settings
from tests.factories.principal import plaintext_token_for
from tests.harness._base import BareIntegrationEnv
from tests.helpers.adcp_factories import create_test_db_product
from tests.helpers.environ import isolated_environ
from tests.helpers.settings_injection import ADMIN_UI_AI_CONFIG, KEYLESS_AI_CONFIG, PlatformAICredential
from tests.helpers.setup_checklist import checklist_on_both_paths, checklist_task_on_both_paths
from tests.helpers.signing import deployment_kek
from tests.utils.tenant_setup import seed_ad_server_record

pytestmark = pytest.mark.requires_db


@pytest.fixture
def test_tenant_id():
    """Test tenant ID."""
    return "test_tenant"


@pytest.fixture
def setup_minimal_tenant(integration_db, test_tenant_id):
    """Create minimal tenant for testing (incomplete setup)."""
    from datetime import UTC, datetime

    from src.core.database.database_session import get_db_session

    with get_db_session() as db_session:
        # Check if tenant already exists and delete it
        stmt = select(Tenant).filter_by(tenant_id=test_tenant_id)
        existing = db_session.scalars(stmt).first()
        if existing:
            db_session.delete(existing)
            db_session.commit()

        now = datetime.now(UTC)
        tenant = Tenant(
            tenant_id=test_tenant_id,
            name="Test Tenant",
            subdomain="test",
            # Required (NOT NULL) and UNIQUE; derived from the tenant_id so sibling
            # fixtures in this module stay distinct.
            virtual_host=f"{test_tenant_id}.adcp.test",
            created_at=now,
            updated_at=now,
            is_active=True,
        )
        db_session.add(tenant)
        db_session.flush()
        # Google Ad Manager chosen, with no network code or credential: no ad server configured.
        # A tenant with no record at all is refused, not graded (owner ruling 2026-12-20).
        seed_ad_server_record(db_session, tenant, "google_ad_manager")
        db_session.commit()

    yield tenant

    # Cleanup after test
    with get_db_session() as db_session:
        stmt = select(Tenant).filter_by(tenant_id=test_tenant_id)
        tenant = db_session.scalars(stmt).first()
        if tenant:
            db_session.delete(tenant)
            db_session.commit()


@pytest.fixture
def setup_complete_tenant(integration_db, test_tenant_id):
    """Create fully configured tenant for testing."""
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from src.core.database.database_session import get_db_session

    with get_db_session() as db_session:
        # Check if tenant already exists and delete it (and related records)
        stmt = select(Tenant).filter_by(tenant_id=test_tenant_id)
        existing = db_session.scalars(stmt).first()
        if existing:
            # Delete related records first (due to foreign keys)
            db_session.execute(delete(Principal).where(Principal.tenant_id == test_tenant_id))
            db_session.execute(delete(Product).where(Product.tenant_id == test_tenant_id))
            db_session.execute(delete(Publisher).where(Publisher.tenant_id == test_tenant_id))
            db_session.execute(delete(CurrencyLimit).where(CurrencyLimit.tenant_id == test_tenant_id))
            db_session.delete(existing)
            db_session.commit()

        now = datetime.now(UTC)

        # Create tenant with SSO configured (auth_setup_mode=False)
        tenant = Tenant(
            tenant_id=test_tenant_id,
            name="Complete Tenant",
            subdomain="complete",
            virtual_host=f"{test_tenant_id}.adcp.test",
            human_review_required=True,
            auto_approve_format_ids=["display_300x250"],
            slack_webhook_url="https://hooks.slack.com/test",
            enable_axe_signals=True,
            authorized_emails=["test@example.com"],  # Required for access control
            auth_setup_mode=False,  # SSO configured, setup mode disabled
            advertising_policy=AdvertisingPolicyFactory(enabled=False),  # Policy saved (#2698)
            created_at=now,
            updated_at=now,
            is_active=True,
        )
        db_session.add(tenant)
        db_session.flush()  # Ensure tenant is created before adding auth config
        seed_ad_server_record(db_session, tenant, "google_ad_manager", stand_in_gam_settings())

        # Add SSO configuration (required for complete setup)
        auth_config = TenantAuthConfig(
            tenant_id=test_tenant_id,
            oidc_enabled=True,
            oidc_provider="google",
            oidc_discovery_url="https://accounts.google.com/.well-known/openid-configuration",
            oidc_client_id="test_client_id",
            oidc_scopes="openid email profile",
        )
        db_session.add(auth_config)

        # Add currency
        currency = CurrencyLimit(
            tenant_id=test_tenant_id, currency_code="USD", min_package_budget=0.0, max_daily_package_spend=10000.0
        )
        db_session.add(currency)

        # Add authorized property
        db_session.flush()
        seed_verified_website(db_session, test_tenant_id, "test.com")

        # Add product
        product = create_test_db_product(
            tenant_id=test_tenant_id,
            product_id="prod_1",
            name="Test Product",
            description="Test",
            format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display"}],
        )
        db_session.add(product)

        # Add principal
        principal = Principal.with_token(
            "test_token",
            tenant_id=test_tenant_id,
            principal_id="principal_1",
            name="Test Advertiser",
            platform_mappings={"google_ad_manager": {"advertiser_id": "12345"}},
        )
        db_session.add(principal)

        # Add GAM inventory (ad units, placements, targeting)
        # This simulates that inventory has been synced from the ad server
        inventory_items = [
            GAMInventory(
                tenant_id=test_tenant_id,
                inventory_type="ad_unit",
                inventory_id="ad_unit_1",
                name="Test Ad Unit 1",
                path=["root", "test"],
                status="active",
                inventory_metadata={"size": "300x250"},
            ),
            GAMInventory(
                tenant_id=test_tenant_id,
                inventory_type="placement",
                inventory_id="placement_1",
                name="Test Placement 1",
                path=["root"],
                status="active",
                inventory_metadata={},
            ),
            GAMInventory(
                tenant_id=test_tenant_id,
                inventory_type="targeting_key",
                inventory_id="key_1",
                name="Test Key",
                path=[],
                status="active",
                inventory_metadata={"type": "predefined"},
            ),
        ]
        for item in inventory_items:
            db_session.add(item)

        db_session.commit()

    yield tenant

    # Cleanup after test
    with get_db_session() as db_session:
        db_session.execute(delete(Principal).where(Principal.tenant_id == test_tenant_id))
        db_session.execute(delete(Product).where(Product.tenant_id == test_tenant_id))
        db_session.execute(delete(GAMInventory).where(GAMInventory.tenant_id == test_tenant_id))
        db_session.execute(delete(Publisher).where(Publisher.tenant_id == test_tenant_id))
        db_session.execute(delete(CurrencyLimit).where(CurrencyLimit.tenant_id == test_tenant_id))
        db_session.execute(delete(TenantAuthConfig).where(TenantAuthConfig.tenant_id == test_tenant_id))
        stmt = select(Tenant).filter_by(tenant_id=test_tenant_id)
        tenant = db_session.scalars(stmt).first()
        if tenant:
            db_session.delete(tenant)
        db_session.commit()


class TestSetupChecklistService:
    """Tests for SetupChecklistService."""

    def test_minimal_tenant_incomplete_setup(self, integration_db, setup_minimal_tenant, test_tenant_id):
        """Test that minimal tenant shows critical tasks incomplete."""
        service = SetupChecklistService(test_tenant_id)
        status = service.get_setup_status()

        # Should have low progress
        assert status["progress_percent"] < 50
        assert not status["ready_for_orders"]

        # Check critical tasks are incomplete
        # Note: Currency limits, inventory sync, products, and principals only appear
        # after ad server is configured. A minimal tenant (no adapter_config record) won't have these tasks.
        # In single-tenant mode (default), SSO is critical.
        critical = {task["key"]: task for task in status["critical"]}
        assert not critical["ad_server_connected"]["is_complete"]
        assert not critical["sso_configuration"]["is_complete"]  # SSO is critical in single-tenant mode
        assert not critical["authorized_properties"]["is_complete"]

    def test_complete_tenant_ready_for_orders(self, integration_db, setup_complete_tenant, test_tenant_id):
        """Test that fully configured tenant shows all critical tasks complete."""
        service = SetupChecklistService(test_tenant_id)
        status = service.get_setup_status()

        # Should have 100% critical complete
        assert status["ready_for_orders"]
        critical_complete = all(task["is_complete"] for task in status["critical"])
        assert critical_complete

        # Check specific critical tasks
        # In single-tenant mode (default), SSO is critical and should be complete (fixture sets it up)
        critical = {task["key"]: task for task in status["critical"]}
        assert critical["ad_server_connected"]["is_complete"]
        assert critical["sso_configuration"]["is_complete"]  # SSO is critical in single-tenant mode
        assert critical["currency_limits"]["is_complete"]
        assert critical["authorized_properties"]["is_complete"]
        assert critical["inventory_synced"]["is_complete"]
        assert critical["products_created"]["is_complete"]
        assert critical["principals_created"]["is_complete"]

    def test_recommended_tasks_tracked(self, integration_db, setup_complete_tenant, test_tenant_id):
        """Test that recommended tasks are properly tracked."""
        service = SetupChecklistService(test_tenant_id)
        status = service.get_setup_status()

        # Check recommended tasks exist
        assert len(status["recommended"]) > 0
        recommended = {task["key"]: task for task in status["recommended"]}

        # This tenant has everything configured
        assert recommended["creative_approval_guidelines"]["is_complete"]
        assert recommended["naming_conventions"]["is_complete"]
        assert recommended["budget_controls"]["is_complete"]
        assert recommended["slack_integration"]["is_complete"]

    def test_optional_tasks_tracked(self, integration_db, setup_complete_tenant, test_tenant_id):
        """Test that optional tasks are properly tracked."""
        service = SetupChecklistService(test_tenant_id)
        status = service.get_setup_status()

        # Check optional tasks exist
        assert len(status["optional"]) > 0
        optional = {task["key"]: task for task in status["optional"]}

        # Complete tenant has AXE signals enabled
        assert optional["signals_agent"]["is_complete"]

    def test_progress_calculation(self, integration_db, test_tenant_id):
        """Test progress percentage calculation."""
        from datetime import UTC, datetime

        from src.core.database.database_session import get_db_session

        now = datetime.now(UTC)

        with get_db_session() as db_session:
            # Create tenant with partial setup (50% of critical tasks)
            tenant = Tenant(
                tenant_id=test_tenant_id,
                name="Partial Tenant",
                subdomain="partial",
                virtual_host=f"{test_tenant_id}.adcp.test",
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db_session.add(tenant)
            db_session.flush()
            seed_ad_server_record(db_session, tenant)

            # Add 2 out of 4 critical items (currency + property)
            currency = CurrencyLimit(
                tenant_id=test_tenant_id, currency_code="USD", min_package_budget=0.0, max_daily_package_spend=10000.0
            )
            db_session.add(currency)

            db_session.flush()
            seed_verified_website(db_session, test_tenant_id, "test.com")
            db_session.commit()

        service = SetupChecklistService(test_tenant_id)
        status = service.get_setup_status()

        # Should show partial progress
        assert 0 < status["progress_percent"] < 100
        assert status["completed_count"] < status["total_count"]

    def test_action_urls_provided(self, integration_db, setup_minimal_tenant, test_tenant_id):
        """Test that action URLs are provided for incomplete tasks."""
        with isolated_environ():
            service = SetupChecklistService(test_tenant_id)
            status = service.get_setup_status()

            # Check that incomplete tasks have action URLs
            for task in status["critical"]:
                if not task["is_complete"]:
                    assert task["action_url"] is not None
                    assert f"/tenant/{test_tenant_id}" in task["action_url"]

    def test_get_next_steps(self, integration_db, setup_minimal_tenant, test_tenant_id):
        """Test get_next_steps returns prioritized actions."""
        with isolated_environ():
            service = SetupChecklistService(test_tenant_id)
            next_steps = service.get_next_steps()

            # Should return max 3 steps
            assert len(next_steps) <= 3

            # All should be critical priority (since critical tasks incomplete)
            assert all(step["priority"] == "critical" for step in next_steps)

            # Each step should have required fields
            for step in next_steps:
                assert "title" in step
                assert "description" in step
                assert "action_url" in step
                assert "priority" in step

    def test_bulk_setup_status_for_multiple_tenants(self, integration_db, monkeypatch):
        """Test bulk setup status calculation for multiple tenants efficiently."""
        from datetime import UTC, datetime

        from src.core.database.database_session import get_db_session

        # Create 3 test tenants with varying setup levels
        tenant_ids = ["bulk_tenant_1", "bulk_tenant_2", "bulk_tenant_3"]

        with get_db_session() as db_session:
            now = datetime.now(UTC)

            # Tenant 1: Minimal setup (an ad server chosen but not configured, no products)
            tenant1 = Tenant(
                tenant_id=tenant_ids[0],
                name="Bulk Test Tenant 1",
                subdomain="bulk1",
                virtual_host=f"{tenant_ids[0]}.adcp.test",
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db_session.add(tenant1)
            db_session.flush()
            seed_ad_server_record(db_session, tenant1, "google_ad_manager")

            # Tenant 2: Partial setup (ad server configured, has products)
            tenant2 = Tenant(
                tenant_id=tenant_ids[1],
                name="Bulk Test Tenant 2",
                subdomain="bulk2",
                virtual_host=f"{tenant_ids[1]}.adcp.test",
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db_session.add(tenant2)
            db_session.flush()
            seed_ad_server_record(db_session, tenant2)

            # Add currency and product for tenant 2
            from tests.fixtures.factories import PrincipalFactory

            currency2 = CurrencyLimit(
                tenant_id=tenant_ids[1], currency_code="USD", min_package_budget=0.0, max_daily_package_spend=10000.0
            )
            db_session.add(currency2)

            # Use create_test_db_product factory
            product2 = create_test_db_product(
                tenant_id=tenant_ids[1],
                product_id="bulk_product_2",
                name="Test Product",
                format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            )
            db_session.add(product2)

            # Tenant 3: Complete setup (mock adapter accepted in test mode - ADCP_TESTING=true)
            tenant3 = Tenant(
                tenant_id=tenant_ids[2],
                name="Bulk Test Tenant 3",
                subdomain="bulk3",
                virtual_host=f"{tenant_ids[2]}.adcp.test",
                created_at=now,
                updated_at=now,
                is_active=True,
                authorized_domains=["example.com"],
                advertising_policy=AdvertisingPolicyFactory(enabled=False),  # Policy saved (#2698)
            )
            db_session.add(tenant3)

            # Add complete setup for tenant 3
            currency3 = CurrencyLimit(
                tenant_id=tenant_ids[2], currency_code="USD", min_package_budget=0.0, max_daily_package_spend=10000.0
            )
            db_session.add(currency3)

            # The mock adapter (AXE keys are GAM's settings, so the AXE task stays open)
            adapter_config3 = AdapterConfig(tenant_id=tenant_ids[2], adapter_type="mock")
            db_session.add(adapter_config3)

            # Add SSO config for tenant 3 (makes it fully configured)
            # Set auth_setup_mode to False to simulate production-ready auth
            tenant3.auth_setup_mode = False
            auth_config3 = TenantAuthConfig(
                tenant_id=tenant_ids[2],
                oidc_enabled=True,
                oidc_provider="google",
                oidc_discovery_url="https://accounts.google.com/.well-known/openid-configuration",
                oidc_client_id="test_client_id",
            )
            db_session.add(auth_config3)

            db_session.flush()
            seed_verified_website(db_session, tenant_ids[2], "psatest.com")

            # Use create_test_db_product factory
            product3 = create_test_db_product(
                tenant_id=tenant_ids[2],
                product_id="bulk_product_3",
                name="Test Product",
                format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
            )
            db_session.add(product3)

            # Use PrincipalFactory to create principal with valid platform_mappings
            principal3_data = PrincipalFactory.create(
                tenant_id=tenant_ids[2],
                principal_id="bulk_principal_3",
                name="Test Principal",
            )
            principal3 = Principal.with_token(
                plaintext_token_for(principal3_data["principal_id"]),
                tenant_id=principal3_data["tenant_id"],
                principal_id=principal3_data["principal_id"],
                name=principal3_data["name"],
                platform_mappings=(
                    json.loads(principal3_data["platform_mappings"])
                    if isinstance(principal3_data["platform_mappings"], str)
                    else principal3_data["platform_mappings"]
                ),
            )
            db_session.add(principal3)

            db_session.commit()

        # A signing key, because the checklist now enumerates one (salesagent-7x8t)
        # and tenant 3 is this test's "fully configured" tenant. Minted through
        # production's ONE provisioning function, over the same unit of work the
        # admin route and the ops script use, rather than assembled as ORM kwargs.
        # This used to mint env: BECAUSE env: needed no deployment KEK; since
        # salesagent-9misv the only mintable scheme is db:, so the KEK is now part
        # of the setup. It comes from the shared helper every provisioning suite
        # uses -- a second mechanism here is how one of them ends up naming a
        # passphrase variable nothing sets.
        with deployment_kek(monkeypatch), SigningKeyUoW(tenant_ids[2]) as uow:
            provision_signing_key(uow.signing_keys, tenant_id=tenant_ids[2], alg="ed25519")

        # Call bulk setup status method
        statuses = SetupChecklistService.get_bulk_setup_status(
            {tenant_id: seller_connections(tenant_id) for tenant_id in tenant_ids}
        )

        # Verify all tenants returned
        assert len(statuses) == 3
        assert set(statuses.keys()) == set(tenant_ids)

        # Verify tenant 1 has low progress (minimal setup)
        status1 = statuses[tenant_ids[0]]
        assert status1["progress_percent"] < 30
        assert not status1["ready_for_orders"]

        # Verify tenant 2 has some progress (mock adapter is not considered fully configured,
        # so currency/products won't contribute to critical tasks being complete)
        status2 = statuses[tenant_ids[1]]
        assert 0 <= status2["progress_percent"] < 80

        # Verify tenant 3 has high progress (near complete)
        status3 = statuses[tenant_ids[2]]
        assert status3["progress_percent"] >= 70

        # Verify structure matches single-tenant query
        for status in statuses.values():
            assert "progress_percent" in status
            assert "completed_count" in status
            assert "total_count" in status
            assert "ready_for_orders" in status
            assert "critical" in status
            assert "recommended" in status
            assert "optional" in status

        # Cleanup - Delete child objects first to avoid foreign key violations
        with get_db_session() as db_session:
            for tenant_id in tenant_ids:
                # Delete child objects (CASCADE will handle some, but explicit is clearer)
                # Delete principals
                stmt = select(Principal).filter_by(tenant_id=tenant_id)
                principals = db_session.scalars(stmt).all()
                for principal in principals:
                    db_session.delete(principal)

                # Delete products
                stmt = select(Product).filter_by(tenant_id=tenant_id)
                products = db_session.scalars(stmt).all()
                for product in products:
                    db_session.delete(product)

                # Delete publishers (their derived properties go with them)
                stmt = select(Publisher).filter_by(tenant_id=tenant_id)
                for publisher in db_session.scalars(stmt).all():
                    db_session.delete(publisher)

                # Delete currency limits
                stmt = select(CurrencyLimit).filter_by(tenant_id=tenant_id)
                currencies = db_session.scalars(stmt).all()
                for currency in currencies:
                    db_session.delete(currency)

                # Finally delete tenant
                stmt = select(Tenant).filter_by(tenant_id=tenant_id)
                tenant = db_session.scalars(stmt).first()
                if tenant:
                    db_session.delete(tenant)

            db_session.commit()

    def test_bulk_setup_status_with_empty_list(self, integration_db):
        """Test bulk setup status handles empty tenant list."""
        statuses = SetupChecklistService.get_bulk_setup_status({})
        assert statuses == {}

    def test_bulk_setup_status_matches_single_query(self, integration_db, setup_complete_tenant, test_tenant_id):
        """Test that bulk query produces same results as single-tenant query."""
        single_status, bulk_status = checklist_on_both_paths(test_tenant_id)

        # Compare key metrics
        assert single_status["progress_percent"] == bulk_status["progress_percent"]
        assert single_status["completed_count"] == bulk_status["completed_count"]
        assert single_status["total_count"] == bulk_status["total_count"]
        assert single_status["ready_for_orders"] == bulk_status["ready_for_orders"]

        # Compare task counts
        assert len(single_status["critical"]) == len(bulk_status["critical"])
        assert len(single_status["recommended"]) == len(bulk_status["recommended"])
        assert len(single_status["optional"]) == len(bulk_status["optional"])


class TestSetupValidation:
    """Tests for setup validation functions."""

    def test_get_incomplete_critical_tasks(self, integration_db, setup_minimal_tenant, test_tenant_id):
        """Test getting list of incomplete critical tasks."""
        with isolated_environ():
            incomplete = get_incomplete_critical_tasks(test_tenant_id)

            # Should have multiple incomplete tasks
            assert len(incomplete) > 0

            # Each task should have required fields
            for task in incomplete:
                assert "key" in task
                assert "name" in task
                assert "description" in task
                assert task["is_complete"] is False

    def test_validate_setup_complete_fails_for_incomplete(self, integration_db, setup_minimal_tenant, test_tenant_id):
        """An incomplete tenant is refused with CONFIGURATION_ERROR.

        ``test_setup_incomplete_error_details`` used to sit beside this and grade the same
        raise, by reading raw checklist ROWS off an ``error.missing_tasks`` attribute (gone
        with the SetupIncompleteError subclass) and checking for "key" / "name" /
        "description" keys in them -- the dict shape of an internal service return, asserted
        on a buyer-facing error. It also asserted inside an ``except`` block, so it passed
        unchanged when nothing was raised at all.
        """
        with isolated_environ():
            with pytest.raises(AdCPConfigurationError):
                validate_setup_complete(test_tenant_id)

    def test_validate_setup_complete_passes_for_complete(self, integration_db, setup_complete_tenant, test_tenant_id):
        """Test that validation passes for complete setup."""
        # Should not raise exception
        validate_setup_complete(test_tenant_id)


class TestTaskDetails:
    """Tests for individual task checking logic."""

    @pytest.mark.parametrize(
        ("tenant_fields", "platform_key", "is_complete"),
        [
            ({}, None, False),
            ({}, "platform-key", False),
            ({"ai_config": ADMIN_UI_AI_CONFIG}, None, True),
            ({"ai_config": KEYLESS_AI_CONFIG}, None, False),
            ({"ai_config": KEYLESS_AI_CONFIG}, "platform-key", False),
            ({"gemini_api_key": "test_tenant_key"}, None, True),
        ],
        ids=[
            "nothing-configured",
            "nothing-configured-the-platform-key-is-not-the-sellers",
            "configured-through-the-admin-ui",
            "keyless-row",
            "keyless-row-the-platform-key-is-not-the-sellers",
            "legacy-gemini-column",
        ],
    )
    def test_ai_provider_key_detection(self, integration_db, tenant_fields, platform_key, is_complete):
        """The optional AI task is done exactly when the seller's own AI configuration can run.

        It follows ``tenant_ai_enabled(tenant, platform_fallback=False)``, not the legacy
        column alone. The Admin UI's AI Services form writes ``tenant.ai_config``, and
        nothing writes ``tenant.gemini_api_key`` any more, so reading only the legacy
        column kept the task incomplete for every seller who configured AI the way the UI
        asks (#2224). The keyless row the form saves when the key field is left blank is
        not a configuration ("AI features will be disabled", the form says as it saves
        it), and a platform key is not the seller's. Both enumeration paths, per tenant and
        the dashboard's bulk one, must grade the task the same way.
        """
        with PlatformAICredential(platform_key), BareIntegrationEnv() as env:
            TenantFactory(tenant_id="chk-ai", **tenant_fields)
            env._commit_factory_data()
            task = checklist_task_on_both_paths("chk-ai", "optional", "ai_provider_key")

        assert task["is_complete"] is is_complete, task["details"]
        assert task["name"] == "AI Features"
        assert task["details"] == (
            "AI features enabled" if is_complete else "Optional: Configure an AI provider API key for AI features"
        )

    def test_an_ad_server_the_factory_refuses_has_no_checklist(self, integration_db):
        """A seller whose record names an ad server the registry doesn't hold is refused, not graded.

        The checklist reads the seller's ad server (``seller_connections``); with no adapter there
        is no readiness to report, so nothing answers "not configured" in its place (owner
        ruling 2026-12-20). The admin pages show the refusal (BR-ADMIN-AD-SERVER-SETTINGS).
        """
        with BareIntegrationEnv() as env:
            AdapterConfigFactory(tenant=TenantFactory(tenant_id="chk-adsrv"), adapter_type="__no_such_ad_server__")
            env._commit_factory_data()
            with pytest.raises(TenantNotConfiguredError):
                SetupChecklistService("chk-adsrv").get_setup_status()

    def test_the_tasks_that_need_the_ad_server_wait_until_it_is_configured(self, integration_db):
        """An ad server chosen but not configured is the incomplete critical task, and the tasks
        that need it (currencies, inventory, products, advertisers) are not listed yet."""
        with BareIntegrationEnv() as env:
            AdapterConfigFactory(
                tenant=TenantFactory(tenant_id="chk-unconfigured", ad_server=None), adapter_type=gam.ID
            )
            env._commit_factory_data()
            single, bulk = checklist_on_both_paths("chk-unconfigured")

        for status in (single, bulk):
            critical = {task["key"]: task for task in status["critical"]}
            assert critical["ad_server_connected"]["is_complete"] is False
            assert not critical.keys() & {
                "currency_limits",
                "inventory_synced",
                "products_created",
                "principals_created",
            }

    @pytest.mark.parametrize(
        ("inventory", "is_complete", "details"),
        [(0, False, "No inventory synced from ad server"), (2, True, "2 inventory items synced")],
        ids=["none-synced", "synced"],
    )
    def test_the_inventory_task_counts_the_synced_inventory_not_the_products(
        self, integration_db, inventory, is_complete, details
    ):
        """A configured GAM seller's inventory task is done once its inventory is synced.

        The seller has no products, so a task that counted products would stay incomplete with
        inventory synced, and the products task stays incomplete beside it.
        """
        with BareIntegrationEnv() as env:
            tenant = TenantFactory(tenant_id="chk-inventory", ad_server=None)
            AdapterConfigFactory(tenant=tenant, adapter_type=gam.ID, settings=stand_in_gam_settings())
            GAMInventoryFactory.create_batch(inventory, tenant=tenant)
            env._commit_factory_data()
            task = checklist_task_on_both_paths("chk-inventory", "critical", "inventory_synced")
            products = checklist_task_on_both_paths("chk-inventory", "critical", "products_created")

        assert (task["is_complete"], task["details"]) == (is_complete, details)
        assert products["is_complete"] is False

    @pytest.mark.parametrize(
        ("policy", "tenant_fields", "is_complete"),
        [
            (None, {}, False),
            ({"enabled": False}, {}, True),
            ({"enabled": True}, {"ai_config": ADMIN_UI_AI_CONFIG}, True),
            ({"enabled": True}, {}, False),
            ({"enabled": True}, {"ai_config": KEYLESS_AI_CONFIG}, False),
        ],
        ids=[
            "no-policy-saved",
            "checks-off",
            "checks-on-with-the-sellers-ai",
            "checks-on-with-no-ai-the-platform-key-is-not-the-sellers",
            "checks-on-with-a-keyless-row",
        ],
    )
    def test_advertising_policy_task(self, integration_db, policy, tenant_fields, is_complete):
        """The critical policy task is done when a saved policy can be enforced (#2698).

        No saved policy is incomplete. Checks on are complete only with the seller's own AI
        configuration, the ``ai_provider_key`` task's answer; the platform key is declared to
        show it does not count. Both enumeration paths must grade the task the same way.
        """
        saved = None if policy is None else AdvertisingPolicyFactory(**policy)
        with PlatformAICredential("platform-key"), BareIntegrationEnv() as env:
            TenantFactory(tenant_id="chk-policy", advertising_policy=saved, **tenant_fields)
            env._commit_factory_data()
            task = checklist_task_on_both_paths("chk-policy", "critical", "advertising_policy")

        assert task["is_complete"] is is_complete, task["details"]

    def test_currency_count_in_details(self, integration_db, test_tenant_id):
        """Test that currency count is shown in task details."""
        from datetime import UTC, datetime

        from src.core.database.database_session import get_db_session

        now = datetime.now(UTC)

        with get_db_session() as db_session:
            # Use google_ad_manager (not mock) so currency_limits task appears in critical tasks
            tenant = Tenant(
                tenant_id=test_tenant_id,
                name="Test",
                subdomain="test",
                virtual_host=f"{test_tenant_id}.adcp.test",
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db_session.add(tenant)
            db_session.flush()
            seed_ad_server_record(
                db_session, tenant, "google_ad_manager", stand_in_gam_settings()
            )  # Real ad server so currency task appears

            # Add 2 currencies
            for currency_code in ["USD", "EUR"]:
                currency = CurrencyLimit(
                    tenant_id=test_tenant_id,
                    currency_code=currency_code,
                    min_package_budget=0.0,
                    max_daily_package_spend=10000.0,
                )
                db_session.add(currency)
            db_session.commit()

        service = SetupChecklistService(test_tenant_id)
        status = service.get_setup_status()

        currency_task = next(t for t in status["critical"] if t["key"] == "currency_limits")
        assert "2 currencies" in currency_task["details"]

    def test_tenant_not_found_error(self, integration_db):
        """A tenant that does not exist has no ad server, so its checklist is refused."""
        service = SetupChecklistService("nonexistent_tenant")

        with pytest.raises(TenantNotConfiguredError):
            service.get_setup_status()

    def test_sso_is_optional_not_critical_in_multi_tenant_mode(self, integration_db, test_tenant_id):
        """Test that SSO is optional in multi-tenant mode."""
        from datetime import UTC, datetime

        from src.core.database.database_session import get_db_session

        now = datetime.now(UTC)

        with get_db_session() as db_session:
            tenant = Tenant(
                tenant_id=test_tenant_id,
                name="Test",
                subdomain="test_sso_opt",
                virtual_host=f"{test_tenant_id}.adcp.test",
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db_session.add(tenant)
            db_session.flush()
            seed_ad_server_record(db_session, tenant)
            db_session.commit()

        # In multi-tenant mode, SSO is optional
        with patch.dict(os.environ, {"ADCP_MULTI_TENANT": "true"}):
            service = SetupChecklistService(test_tenant_id)
            status = service.get_setup_status()

            # SSO should NOT be in critical tasks
            critical_keys = [t["key"] for t in status["critical"]]
            assert "sso_configuration" not in critical_keys, "SSO should not be critical in multi-tenant mode"

            # SSO should be in optional tasks
            optional_keys = [t["key"] for t in status["optional"]]
            assert "sso_configuration" in optional_keys, "SSO should be optional in multi-tenant mode"

    def test_ready_for_orders_without_sso_in_multi_tenant_mode(self, integration_db, test_tenant_id):
        """Test that tenant can be ready for orders without SSO in multi-tenant mode."""
        from datetime import UTC, datetime

        from src.core.database.database_session import get_db_session

        now = datetime.now(UTC)

        with get_db_session() as db_session:
            tenant = Tenant(
                tenant_id=test_tenant_id,
                name="Multi-tenant Publisher",
                subdomain="test_mtp",
                virtual_host=f"{test_tenant_id}.adcp.test",
                advertising_policy=AdvertisingPolicyFactory(enabled=False),  # Policy saved (#2698)
                created_at=now,
                updated_at=now,
                is_active=True,
            )
            db_session.add(tenant)
            db_session.flush()
            seed_ad_server_record(db_session, tenant)

            # Add required items to complete critical tasks (SSO is NOT required in multi-tenant mode)
            currency = CurrencyLimit(
                tenant_id=test_tenant_id,
                currency_code="USD",
                min_package_budget=0.0,
                max_daily_package_spend=10000.0,
            )
            db_session.add(currency)

            db_session.flush()
            seed_verified_website(db_session, test_tenant_id, "test.com")

            product = create_test_db_product(
                tenant_id=test_tenant_id,
                product_id="prod_1",
                name="Test Product",
                description="Test",
                format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display"}],
            )
            db_session.add(product)

            principal = Principal.with_token(
                "test_token",
                tenant_id=test_tenant_id,
                principal_id="principal_1",
                name="Test Advertiser",
                platform_mappings={"mock": {"advertiser_id": "12345"}},
            )
            db_session.add(principal)

            db_session.commit()

        # In multi-tenant mode with ADCP_TESTING, mock adapter is accepted and SSO is optional
        with patch.dict(os.environ, {"ADCP_TESTING": "true", "ADCP_MULTI_TENANT": "true"}):
            service = SetupChecklistService(test_tenant_id)
            status = service.get_setup_status()

            # Should be ready for orders without SSO in multi-tenant mode
            assert status["ready_for_orders"], f"Not ready for orders. Critical tasks: {status['critical']}"

            # All critical tasks should be complete
            incomplete_critical = [t for t in status["critical"] if not t["is_complete"]]
            assert len(incomplete_critical) == 0, f"Incomplete critical tasks: {incomplete_critical}"
