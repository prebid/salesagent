"""Integration tests for MediaBuyRepository write methods.

Tests write operations against real PostgreSQL to verify:
- Roundtrip: write -> read back -> verify fields match
- Tenant isolation: writes scoped to repository's tenant
- Edge cases: duplicate creates, updates to nonexistent records, tenant mismatches

"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from src.core.database.database_session import get_db_session
from src.core.database.models import Principal, Tenant
from src.core.database.repositories import MediaBuyRepository, MediaBuyUoW
from tests.factories.media_buy import FIXTURE_PRODUCT_ID
from tests.factories.principal import plaintext_token_for
from tests.integration.conftest import hold_fixture_product, make_media_buy, make_package
from tests.utils.database_helpers import delete_tenant, seed_buyer_account

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


# ---------------------------------------------------------------------------
# Fixtures — tenant/principal setup with unique IDs for write tests
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant_a(integration_db):
    """Create tenant A for write tests."""
    tenant_id = "write_test_tenant_a"
    with get_db_session() as session:
        tenant = Tenant(
            tenant_id=tenant_id,
            name="Write Tenant A",
            subdomain="write-a",
            virtual_host="write-a.adcp.test",
            is_active=True,
        )
        session.add(tenant)
        session.commit()
        hold_fixture_product(session, tenant_id)
    yield tenant_id
    delete_tenant(tenant_id)


@pytest.fixture
def tenant_b(integration_db):
    """Create tenant B for cross-tenant isolation tests."""
    tenant_id = "write_test_tenant_b"
    with get_db_session() as session:
        tenant = Tenant(
            tenant_id=tenant_id,
            name="Write Tenant B",
            subdomain="write-b",
            virtual_host="write-b.adcp.test",
            is_active=True,
        )
        session.add(tenant)
        session.commit()
        hold_fixture_product(session, tenant_id)
    yield tenant_id
    delete_tenant(tenant_id)


@pytest.fixture
def principal_a(tenant_a):
    """Create a principal in tenant A."""
    principal_id = "write_principal_a"
    with get_db_session() as session:
        principal = Principal.with_token(
            plaintext_token_for(principal_id),
            tenant_id=tenant_a,
            principal_id=principal_id,
            name="Write Advertiser A",
            platform_mappings={"mock": {"advertiser_id": "adv_write_a"}},
        )
        session.add(principal)
        seed_buyer_account(session, tenant_a, principal_id)
        session.commit()
    yield principal_id


@pytest.fixture
def principal_b(tenant_b):
    """Create a principal in tenant B."""
    principal_id = "write_principal_b"
    with get_db_session() as session:
        principal = Principal.with_token(
            plaintext_token_for(principal_id),
            tenant_id=tenant_b,
            principal_id=principal_id,
            name="Write Advertiser B",
            platform_mappings={"mock": {"advertiser_id": "adv_write_b"}},
        )
        session.add(principal)
        seed_buyer_account(session, tenant_b, principal_id)
        session.commit()
    yield principal_id


# ---------------------------------------------------------------------------
# MediaBuy.create — roundtrip and tenant isolation
# ---------------------------------------------------------------------------


class TestCreateMediaBuy:
    """Repository.create() persists a new media buy within the tenant."""

    def test_roundtrip_create_and_read_back(self, tenant_a, principal_a):
        """Create via repository, read back, verify all fields match."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_create_1")
            result = uow.media_buys.create(mb)
            assert result is mb

        # Read back in a fresh session
        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_by_id("mb_create_1")
            assert fetched is not None
            assert fetched.media_buy_id == "mb_create_1"
            assert fetched.tenant_id == tenant_a
            assert fetched.principal_id == principal_a
            assert fetched.order_name == "Order mb_create_1"
            assert fetched.status == "draft"

    def test_tenant_mismatch_raises(self, tenant_a, tenant_b, principal_a):
        """Creating a media buy with wrong tenant_id raises ValueError."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_b, principal_a, "mb_wrong_tenant")
            with pytest.raises(ValueError, match="Tenant mismatch"):
                uow.media_buys.create(mb)

    def test_tenant_isolation_on_create(self, tenant_a, tenant_b, principal_a, principal_b):
        """Media buy created in tenant A is not visible to tenant B."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_isolated")
            uow.media_buys.create(mb)

        with get_db_session() as session:
            repo_b = MediaBuyRepository(session, tenant_b)
            assert repo_b.get_by_id("mb_isolated") is None

    def test_uow_rollback_on_exception(self, tenant_a, principal_a):
        """If exception is raised inside UoW, the create is rolled back."""
        with pytest.raises(RuntimeError, match="intentional"):
            with MediaBuyUoW(tenant_a) as uow:
                mb = make_media_buy(tenant_a, principal_a, "mb_rollback_create")
                uow.media_buys.create(mb)
                raise RuntimeError("intentional")

        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            assert repo.get_by_id("mb_rollback_create") is None


# ---------------------------------------------------------------------------
# MediaBuy.update_status — roundtrip and tenant isolation
# ---------------------------------------------------------------------------


class TestUpdateStatus:
    """Repository.update_status() changes status and optional approval fields."""

    def test_roundtrip_update_status(self, tenant_a, principal_a):
        """Update status and verify fields persisted."""
        # Seed a media buy
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_status_1")
            uow.media_buys.create(mb)

        # Update status
        now = datetime.now(UTC)
        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_status(
                "mb_status_1",
                "approved",
                approved_at=now,
                approved_by="admin@test.com",
            )
            assert result is not None
            assert result.status == "approved"

        # Read back
        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_by_id("mb_status_1")
            assert fetched is not None
            assert fetched.status == "approved"
            assert fetched.approved_by == "admin@test.com"
            assert fetched.approved_at is not None

    def test_update_status_nonexistent_returns_none(self, tenant_a, principal_a):
        """Updating status of nonexistent media buy returns None."""
        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_status("nonexistent_mb", "active")
            assert result is None

    def test_update_status_other_tenant_returns_none(self, tenant_a, tenant_b, principal_a, principal_b):
        """Cannot update status of media buy in another tenant."""
        # Create in tenant A
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_cross_status")
            uow.media_buys.create(mb)

        # Try to update from tenant B
        with MediaBuyUoW(tenant_b) as uow:
            result = uow.media_buys.update_status("mb_cross_status", "active")
            assert result is None

        # Verify original status unchanged
        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_by_id("mb_cross_status")
            assert fetched is not None
            assert fetched.status == "draft"

    def test_update_status_only_changes_status(self, tenant_a, principal_a):
        """update_status without approved_at/approved_by only changes status."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_status_only")
            uow.media_buys.create(mb)

        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_status("mb_status_only", "active")
            assert result is not None
            assert result.status == "active"
            assert result.approved_at is None
            assert result.approved_by is None


# ---------------------------------------------------------------------------
# MediaBuy.update_fields — generic field update
# ---------------------------------------------------------------------------


class TestUpdateFields:
    """Repository.update_fields() updates arbitrary attributes."""

    def test_roundtrip_update_fields(self, tenant_a, principal_a):
        """Update multiple fields and verify persistence."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_fields_1")
            uow.media_buys.create(mb)

        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_fields(
                "mb_fields_1",
                order_name="Updated Order Name",
                budget=Decimal("5000.00"),
                kpi_goal="maximize_reach",
            )
            assert result is not None
            assert result.order_name == "Updated Order Name"

        # Read back in fresh session
        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_by_id("mb_fields_1")
            assert fetched is not None
            assert fetched.order_name == "Updated Order Name"
            assert fetched.budget == Decimal("5000.00")
            assert fetched.kpi_goal == "maximize_reach"

    def test_update_fields_nonexistent_returns_none(self, tenant_a, principal_a):
        """Updating fields of nonexistent media buy returns None."""
        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_fields("nonexistent_mb", order_name="x")
            assert result is None

    def test_update_fields_invalid_attribute_raises(self, tenant_a, principal_a):
        """Updating a nonexistent attribute raises ValueError."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_invalid_field")
            uow.media_buys.create(mb)

        with pytest.raises(ValueError, match="has no attribute"):
            with MediaBuyUoW(tenant_a) as uow:
                uow.media_buys.update_fields("mb_invalid_field", nonexistent_field="value")

    def test_update_fields_tenant_isolation(self, tenant_a, tenant_b, principal_a, principal_b):
        """Cannot update fields of media buy in another tenant."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_fields_iso")
            uow.media_buys.create(mb)

        with MediaBuyUoW(tenant_b) as uow:
            result = uow.media_buys.update_fields("mb_fields_iso", order_name="hacked")
            assert result is None

        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_by_id("mb_fields_iso")
            assert fetched is not None
            assert fetched.order_name == "Order mb_fields_iso"


# ---------------------------------------------------------------------------
# MediaPackage.set_package_config_keys
# ---------------------------------------------------------------------------


class TestSetPackageConfigKeys:
    """Repository.set_package_config_keys() sets keys in the JSON config."""

    def test_roundtrip_update_config(self, tenant_a, principal_a):
        """Update package_config and read back."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_upd_cfg")
            mb.packages = [make_package("mb_upd_cfg", "pkg_cfg", package_config={"version": 1})]
            uow.media_buys.create(mb)

        new_config = {"version": 2, "extra_field": "new"}
        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.set_package_config_keys("mb_upd_cfg", "pkg_cfg", **new_config)
            assert result is not None
            assert result.package_config == {"product_id": FIXTURE_PRODUCT_ID, **new_config}

        # Read back
        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_package("mb_upd_cfg", "pkg_cfg")
            assert fetched is not None
            assert fetched.package_config == {"product_id": FIXTURE_PRODUCT_ID, **new_config}

    def test_update_config_nonexistent_raises(self, tenant_a, principal_a):
        """Setting keys on a nonexistent package raises PACKAGE_NOT_FOUND."""
        from src.core.exceptions import AdCPPackageNotFoundError

        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_no_pkg_cfg")
            uow.media_buys.create(mb)

        with pytest.raises(AdCPPackageNotFoundError):
            with MediaBuyUoW(tenant_a) as uow:
                uow.media_buys.set_package_config_keys("mb_no_pkg_cfg", "nonexistent")

    def test_update_config_other_tenant_raises(self, tenant_a, tenant_b, principal_a, principal_b):
        """Cannot set package config keys via another tenant's repository."""
        from src.core.exceptions import AdCPPackageNotFoundError

        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_cfg_iso")
            mb.packages = [make_package("mb_cfg_iso", "pkg_cfg_iso", package_config={"original": True})]
            uow.media_buys.create(mb)

        with pytest.raises(AdCPPackageNotFoundError):
            with MediaBuyUoW(tenant_b) as uow:
                uow.media_buys.set_package_config_keys("mb_cfg_iso", "pkg_cfg_iso", hacked=True)

        # Verify original unchanged
        with MediaBuyUoW(tenant_a) as uow:
            fetched = uow.media_buys.get_package("mb_cfg_iso", "pkg_cfg_iso")
            assert fetched is not None
            assert fetched.package_config == {"product_id": FIXTURE_PRODUCT_ID, "original": True}


# ---------------------------------------------------------------------------
# MediaPackage.update_package_fields
# ---------------------------------------------------------------------------


class TestUpdatePackageFields:
    """Repository.update_package_fields() updates arbitrary package attributes."""

    def test_roundtrip_update_package_fields(self, tenant_a, principal_a):
        """Update package fields and verify persistence."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_pkg_fields")
            mb.packages = [
                make_package("mb_pkg_fields", "pkg_fld", package_config={"test": True}, budget=Decimal("500.00"))
            ]
            uow.media_buys.create(mb)

        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_package_fields(
                "mb_pkg_fields",
                "pkg_fld",
                budget=Decimal("1500.00"),
                pacing="asap",
            )
            assert result is not None
            assert result.budget == Decimal("1500.00")
            assert result.pacing == "asap"

        # Read back
        with get_db_session() as session:
            repo = MediaBuyRepository(session, tenant_a)
            fetched = repo.get_package("mb_pkg_fields", "pkg_fld")
            assert fetched is not None
            assert fetched.budget == Decimal("1500.00")
            assert fetched.pacing == "asap"

    def test_update_package_fields_nonexistent_returns_none(self, tenant_a, principal_a):
        """Updating fields of nonexistent package returns None."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_no_pkg_fld")
            uow.media_buys.create(mb)

        with MediaBuyUoW(tenant_a) as uow:
            result = uow.media_buys.update_package_fields("mb_no_pkg_fld", "nope", budget=Decimal("1.00"))
            assert result is None

    def test_update_package_fields_invalid_attribute_raises(self, tenant_a, principal_a):
        """Updating a nonexistent package attribute raises ValueError."""
        with MediaBuyUoW(tenant_a) as uow:
            mb = make_media_buy(tenant_a, principal_a, "mb_pkg_bad_attr")
            mb.packages = [make_package("mb_pkg_bad_attr", "pkg_bad", package_config={"test": True})]
            uow.media_buys.create(mb)

        with pytest.raises(ValueError, match="has no attribute"):
            with MediaBuyUoW(tenant_a) as uow:
                uow.media_buys.update_package_fields("mb_pkg_bad_attr", "pkg_bad", fake_field="x")
