"""Factory_boy factories for Account and AgentAccountAccess models.

Also carries the Pydantic ``BusinessEntity`` factory used to build the
``accounts[].billing_entity`` request payload (same split as
``tests/factories/format.py``: ORM factories persist, Pydantic factories
``.build()`` request objects).
"""

from __future__ import annotations

from typing import Any

import factory
from adcp.types import BrandReference
from adcp.types.domains.core.business_entity import (  # TODO: no stable alias in adcp.types
    Address,
    Bank,
    BusinessEntity,
)
from factory import LazyAttribute, Sequence
from sqlalchemy.orm import Session

from src.core.database.models import Account, AgentAccountAccess
from tests.factories.core import ParentRow, ParentRowsFactory, TenantFactory

#: The account every test names by literal. Deterministic on purpose: ``account`` is
#: spec-REQUIRED on create_media_buy, update_media_buy and sync_creatives, and the transport
#: boundary RESOLVES the reference, so an id a test writes and an id the harness seeds have
#: to be the SAME string or the request parses and then answers ACCOUNT_NOT_FOUND.
#:
#: Defined HERE rather than in tests/harness/_base: the harness imports factories, so a
#: factory importing the harness back is a cycle (tests.factories.media_buy ->
#: tests.harness._base -> tests.factories).
DEFAULT_TEST_ACCOUNT_ID = "acct_test"


class AccountFactory(ParentRowsFactory):
    class Meta:
        model = Account
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"

    tenant = ParentRow(("tenant_id",), TenantFactory)
    account_id = Sequence(lambda n: f"acc_{n:04d}")
    name = LazyAttribute(lambda o: f"Test Account {o.account_id}")
    status = "active"


class AgentAccountAccessFactory(ParentRowsFactory):
    class Meta:
        model = AgentAccountAccess
        sqlalchemy_session = None
        sqlalchemy_session_persistence = "commit"
        exclude = ["tenant", "principal", "account"]

    tenant = ParentRow(("tenant_id",), TenantFactory)
    principal = ParentRow(("principal_id",), "tests.factories.principal.PrincipalFactory", within="tenant")
    account = ParentRow(("account_id",), AccountFactory, within="tenant")


def seed_default_account(
    tenant_id: str,
    principal_id: str | None = None,
    *,
    account_id: str = DEFAULT_TEST_ACCOUNT_ID,
    natural_key: tuple[str, str | None, bool | None] | None = None,
) -> str:
    """Get-or-create the tenant's default Account row, and optionally grant one principal access.

    The ONE implementation of "this tenant has the account the request payloads name".
    ``media_buy_helpers._make_create_request`` and its siblings send
    ``account={"account_id": "acct_test"}``, ``media_buys`` carries a composite FK to
    (tenant_id, account_id), and resolution is gated on the ``AgentAccountAccess`` join
    (#1417) — so a test that drives a REAL media-buy implementation needs the row AND the
    grant, and a row without the grant fails indistinguishably from no row at all.

    Idempotent on both halves: the account's key is (tenant_id, account_id) and the
    junction's is (tenant_id, principal_id, account_id), so a second INSERT is a unique
    violation rather than a no-op, and several buys in one test share both.

    Returns the account id. ``MediaBuyFactory`` calls this per buy; a fixture that seeds
    a tenant by hand calls it once. Both used to carry their own copy of the get-or-create,
    and three fixtures were missing it altogether.

    *account_id* is a parameter and not a constant because the payload builders do not all
    name the same account: the in-process helpers send ``acct_test`` while the e2e builder
    sends ``ci-test-account`` (the id ``init_db()`` seeds beside ``ci-test-principal``). A
    per-module e2e tenant therefore needs THIS row under THAT id, and the alternative --
    a second get-or-create next to the e2e seeder -- is the copy this function exists to
    prevent. The default keeps every existing caller unchanged.

    *natural_key* is ``(brand_domain, operator, sandbox)`` for a payload that names an
    account by NATURAL KEY rather than by id. ``account_lookup._by_natural_key`` resolves
    such a reference against existing rows and never provisions one, and the unique index
    it matches is ``(operator, brand->>'domain', brand->>'brand_id',
    COALESCE(sandbox, false))`` -- so a row seeded without these columns is invisible to
    the reference however it is named. ``sandbox`` is part of the key and is filtered
    exactly: a row seeded ``False`` cannot satisfy a reference asking for ``True``.

    Still keyed on ``account_id`` for idempotency, deliberately. The caller supplies an id
    derived from the natural key, so re-running is a no-op and two ids cannot collide on
    one natural key -- which the partial unique index would reject rather than ignore.
    """
    from sqlalchemy import select

    session = AccountFactory._meta.sqlalchemy_session
    if session is None:
        # ``.build()`` persists nothing, so there is no row for the FK to point at and
        # nothing to query. Return the id so the built object carries what a persisted
        # one would.
        return account_id
    if session.scalars(select(Account).filter_by(tenant_id=tenant_id, account_id=account_id)).first() is None:
        extra: dict[str, Any] = {}
        if natural_key is not None:
            brand_domain, operator, sandbox = natural_key
            extra = {"brand": BrandReference(domain=brand_domain), "operator": operator, "sandbox": sandbox}
        AccountFactory(tenant_id=tenant_id, account_id=account_id, **extra)
        session.flush()
    if principal_id:
        already = session.scalars(
            select(AgentAccountAccess).filter_by(tenant_id=tenant_id, principal_id=principal_id, account_id=account_id)
        ).first()
        if already is None:
            AgentAccountAccessFactory(tenant_id=tenant_id, principal_id=principal_id, account_id=account_id)
            session.flush()
    return account_id


def seed_default_account_for(
    session: Session, tenant_id: str, principal_id: str, *, account_id: str | None = None
) -> str:
    """Seed the account and grant on the caller's session. The caller commits."""
    from tests.utils.database_helpers import bind_factories_to_session

    # Some fixture sessions have autoflush disabled and have pending parent rows.
    session.flush()
    resolved_account_id = DEFAULT_TEST_ACCOUNT_ID if account_id is None else account_id
    factories = (AccountFactory, AgentAccountAccessFactory)
    persistence = tuple(factory._meta.sqlalchemy_session_persistence for factory in factories)
    with bind_factories_to_session(session):
        try:
            for factory in factories:
                factory._meta.sqlalchemy_session_persistence = "flush"
            return seed_default_account(tenant_id, principal_id, account_id=resolved_account_id)
        finally:
            for factory, previous in zip(factories, persistence, strict=True):
                factory._meta.sqlalchemy_session_persistence = previous


class AddressFactory(factory.Factory):
    """core/business-entity.json #/properties/address — all four fields required."""

    class Meta:
        model = Address

    street = "Maximilianstrasse 13"
    city = "Munich"
    postal_code = "80539"
    country = "DE"


class BankFactory(factory.Factory):
    """core/business-entity.json #/properties/bank — WRITE-ONLY.

    A response that echoes any of this back is a leak: the sync-accounts-response
    account item documents ``billing_entity`` as "echoed from the request. ... Bank
    details are omitted (write-only)".
    """

    class Meta:
        model = Bank

    account_holder = "Acme GmbH"
    iban = "DE89370400440532013000"
    bic = "COBADEFFXXX"


class BusinessEntityFactory(factory.Factory):
    """Pydantic ``BusinessEntity`` for ``sync_accounts`` ``accounts[].billing_entity``.

    Defaults mirror the spec's own DACH B2B provisioning example (legal entity +
    address + VAT/tax ids + bank), so a scenario only overrides what it grades.
    Build the request payload with ``.build()``; it is a request model, not a row.
    """

    class Meta:
        model = BusinessEntity

    legal_name = "Acme GmbH"
    vat_id = "DE123456789"
    tax_id = "DE123456789"
    address = factory.SubFactory(AddressFactory)
    bank = factory.SubFactory(BankFactory)

    @classmethod
    def build_payload(cls, **kwargs: Any) -> dict[str, Any]:
        """Return the JSON-mode dict a request entry carries (no ``None`` padding)."""
        return cls.build(**kwargs).model_dump(mode="json", exclude_none=True)
