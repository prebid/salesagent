"""Integration tests for Account and AgentAccountAccess ORM models.

Verifies that the Account data model correctly persists, enforces constraints,
and maintains tenant isolation against real PostgreSQL.

"""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class _AccountEnv(IntegrationEnv):
    """Bare integration env for Account model tests."""

    EXTERNAL_PATCHES: dict[str, str] = {}

    def get_session(self):
        """Expose session for direct model operations."""
        self._commit_factory_data()
        return self._session


class TestAccountModel:
    """Account ORM model CRUD and constraint tests."""

    def test_create_account_with_required_fields(self, integration_db):
        """Account can be created with only required fields (account_id, name, status)."""
        from src.core.database.models import Account
        from tests.factories import AccountFactory, TenantFactory

        with _AccountEnv() as env:
            tenant = TenantFactory(tenant_id="acc_test_t1")
            AccountFactory(
                tenant=tenant,
                account_id="acc_001",
                name="Acme Corp",
                status="active",
            )
            session = env.get_session()

            result = session.scalars(select(Account).filter_by(tenant_id="acc_test_t1", account_id="acc_001")).first()

        assert result is not None
        assert result.account_id == "acc_001"
        assert result.name == "Acme Corp"
        assert result.status == "active"
        assert result.created_at is not None
        assert result.updated_at is not None

    def test_account_with_all_optional_fields(self, integration_db):
        """Account persists all optional fields from AdCP spec."""
        from src.core.database.models import Account
        from tests.factories import AccountFactory, TenantFactory

        with _AccountEnv() as env:
            tenant = TenantFactory(tenant_id="acc_test_t2")
            AccountFactory(
                tenant=tenant,
                account_id="acc_002",
                name="Acme via Pinnacle",
                status="pending_approval",
                advertiser="Acme Corp",
                billing_proxy="Pinnacle Media",
                operator="pinnacle-media.com",
                billing="operator",
                rate_card="acme_vip_2024",
                payment_terms="net_30",
                account_scope="operator_brand",
                brand={"domain": "acme-corp.com"},
                credit_limit={"amount": 50000, "currency": "USD"},
                setup={"message": "Complete credit application"},
                governance_agents=[
                    {
                        "url": "https://gov.example.com",
                    }
                ],
                sandbox=False,
            )
            session = env.get_session()

            result = session.scalars(select(Account).filter_by(tenant_id="acc_test_t2", account_id="acc_002")).first()

        assert result is not None
        assert result.advertiser == "Acme Corp"
        assert result.billing == "operator"
        # brand and credit_limit are now typed Pydantic models, not dicts
        assert result.brand.domain == "acme-corp.com"
        assert result.credit_limit.amount == 50000
        assert result.credit_limit.currency == "USD"
        assert result.sandbox is False

    def test_account_tenant_cascade_delete(self, integration_db):
        """Deleting a tenant cascades to its accounts."""
        from src.core.database.models import Account, Tenant
        from tests.factories import AccountFactory, TenantFactory

        with _AccountEnv() as env:
            tenant = TenantFactory(tenant_id="acc_test_cascade")
            AccountFactory(
                tenant=tenant,
                account_id="acc_cascade",
                name="Will Be Deleted",
            )
            session = env.get_session()

            # Delete tenant
            t = session.scalars(select(Tenant).filter_by(tenant_id="acc_test_cascade")).first()
            session.delete(t)
            session.commit()

            result = session.scalars(select(Account).filter_by(account_id="acc_cascade")).first()

        assert result is None

    def test_account_status_check_constraint(self, integration_db):
        """Account status must be one of the AdCP-defined values."""
        from sqlalchemy.exc import IntegrityError

        from tests.factories import AccountFactory, TenantFactory

        with _AccountEnv() as env:
            tenant = TenantFactory(tenant_id="acc_test_ck")

            with pytest.raises(IntegrityError):
                AccountFactory(
                    tenant=tenant,
                    account_id="acc_bad_status",
                    name="Bad Status",
                    status="invalid_status",
                )
                env.get_session()  # triggers commit


class TestAgentAccountAccess:
    """AgentAccountAccess junction table tests."""

    def test_grant_agent_access_to_account(self, integration_db):
        """AgentAccountAccess links a principal to an account."""
        from src.core.database.models import AgentAccountAccess
        from tests.factories import AccountFactory, AgentAccountAccessFactory, PrincipalFactory, TenantFactory

        with _AccountEnv() as env:
            tenant = TenantFactory(tenant_id="aaa_test_t1")
            principal = PrincipalFactory(tenant=tenant, principal_id="agent_001")
            account = AccountFactory(tenant=tenant, account_id="acc_access_001", name="Accessible Account")
            AgentAccountAccessFactory(
                tenant_id=tenant.tenant_id,
                principal=principal,
                account=account,
            )
            session = env.get_session()

            result = session.scalars(
                select(AgentAccountAccess).filter_by(
                    tenant_id="aaa_test_t1",
                    principal_id="agent_001",
                    account_id="acc_access_001",
                )
            ).first()

        assert result is not None
        assert result.granted_at is not None


def _assert_account_factories_restored(session, observer, tenant_id, principal_id):
    from sqlalchemy.orm import object_session

    from src.core.database.models import Account, AgentAccountAccess
    from tests.factories import AccountFactory, AgentAccountAccessFactory

    account_id = "acct_after_seed"
    account = AccountFactory(tenant_id=tenant_id, account_id=account_id)
    assert object_session(account) is session
    assert observer.get(Account, (tenant_id, account_id)) is not None

    grant = AgentAccountAccessFactory(tenant_id=tenant_id, principal_id=principal_id, account_id=account_id)
    assert object_session(grant) is session
    assert observer.get(AgentAccountAccess, (tenant_id, principal_id, account_id)) is not None


@pytest.mark.parametrize(
    ("account_id", "expected_account_id"),
    [(None, "acct_test"), ("acct_explicit", "acct_explicit")],
    ids=["default-account", "explicit-account"],
)
def test_seed_default_account_for_lets_caller_commit_or_roll_back(integration_db, account_id, expected_account_id):
    from sqlalchemy.orm import Session

    from src.core.database.models import Account, AgentAccountAccess
    from tests.factories import PrincipalFactory, TenantFactory
    from tests.factories.account import seed_default_account_for

    with _AccountEnv() as env:
        tenant = TenantFactory()
        principal = PrincipalFactory(tenant=tenant)
        tenant_id, principal_id = tenant.tenant_id, principal.principal_id
        bound_session = env.get_session()
        account_key = (tenant_id, expected_account_id)
        grant_key = (tenant_id, principal_id, expected_account_id)

        with Session(bind=bound_session.get_bind(), autoflush=False) as caller:
            for _ in range(2):
                assert seed_default_account_for(caller, tenant_id, principal_id, account_id=account_id) == (
                    expected_account_id
                )
            assert caller.get(Account, account_key) is not None
            assert caller.get(AgentAccountAccess, grant_key) is not None
            assert bound_session.get(Account, account_key) is None
            assert bound_session.get(AgentAccountAccess, grant_key) is None

            caller.rollback()
            assert caller.get(Account, account_key) is None
            assert caller.get(AgentAccountAccess, grant_key) is None

            seed_default_account_for(caller, tenant_id, principal_id, account_id=account_id)
            caller.commit()
            assert bound_session.get(Account, account_key) is not None
            assert bound_session.get(AgentAccountAccess, grant_key) is not None
            _assert_account_factories_restored(bound_session, caller, tenant_id, principal_id)


def test_seed_default_account_for_restores_factories_when_grant_fails(integration_db):
    from sqlalchemy.orm import Session

    from src.core.database.models import Account
    from tests.factories import PrincipalFactory, TenantFactory
    from tests.factories.account import seed_default_account_for

    with _AccountEnv() as env:
        tenant = TenantFactory()
        principal = PrincipalFactory(tenant=tenant)
        tenant_id, principal_id = tenant.tenant_id, principal.principal_id
        bound_session = env.get_session()

        with Session(bind=bound_session.get_bind(), autoflush=False) as caller:
            with pytest.raises(IntegrityError) as failure:
                seed_default_account_for(caller, tenant_id, "missing_principal", account_id="acct_failed_grant")
            assert failure.value.orig.pgcode == "23503"
            caller.rollback()
            assert bound_session.get(Account, (tenant_id, "acct_failed_grant")) is None
            _assert_account_factories_restored(bound_session, caller, tenant_id, principal_id)


class TestMediaBuyAccountId:
    """MediaBuy.account_id FK tests."""

    def test_media_buy_requires_account_id(self, integration_db):
        """A persisted buy must identify its account."""
        from tests.factories import MediaBuyFactory, PrincipalFactory, TenantFactory

        with pytest.raises(IntegrityError) as failure, _AccountEnv():
            tenant = TenantFactory(tenant_id="mb_acc_test")
            principal = PrincipalFactory(tenant=tenant, principal_id="agent_mb")
            MediaBuyFactory(tenant=tenant, principal=principal, account_id=None)

        assert failure.value.orig.pgcode == "23502"
        assert failure.value.orig.diag.column_name == "account_id"

    def test_media_buy_with_account_id(self, integration_db):
        """MediaBuy can reference an account via account_id FK."""
        from src.core.database.models import MediaBuy
        from tests.factories import AccountFactory, MediaBuyFactory, PrincipalFactory, TenantFactory

        with _AccountEnv() as env:
            tenant = TenantFactory(tenant_id="mb_acc_ref")
            principal = PrincipalFactory(tenant=tenant, principal_id="agent_ref")
            account = AccountFactory(tenant=tenant, account_id="acc_for_mb", name="MB Account")
            MediaBuyFactory(
                tenant=tenant,
                principal=principal,
                account_id="acc_for_mb",
            )
            session = env.get_session()

            result = session.scalars(select(MediaBuy).filter_by(tenant_id="mb_acc_ref")).first()

        assert result is not None
        assert result.account_id == "acc_for_mb"
