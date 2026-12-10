"""A factory builds a parent row only when the caller names none of its keys.

factory_boy evaluates every parent ``SubFactory``, ``Meta.exclude`` included, so a call that
named its parent by id still committed a second tenant, or moved its row into that tenant when
the parent reached the model's relationship (#2658). Each test compares every row in the
database before and after one factory call.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import inspect

from src.core.database.models import Account, Base, Creative, MediaBuy, Principal, Product, Tenant
from tests.factories import (
    AccountFactory,
    AgentAccountAccessFactory,
    CreativeAssignmentFactory,
    CreativeFactory,
    GAMInventoryFactory,
    MediaBuyFactory,
    MediaPackageFactory,
    PricingOptionFactory,
    PrincipalFactory,
    ProductFactory,
    TenantFactory,
)
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
from tests.factories.core import tenant_connection
from tests.factories.media_buy import FIXTURE_PRODUCT_ID, request_package
from tests.factories.product import DEFAULT_PUBLISHER_DOMAIN
from tests.harness._base import IntegrationEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: A row as the snapshot records it: its model's name and its primary key.
RowKey = tuple[str, tuple[Any, ...]]


@dataclass(frozen=True)
class World:
    """The rows every test starts from: one of each parent in tenant ``t1``, and a buy in ``t2``."""

    env: IntegrationEnv
    tenant: Tenant
    principal: Principal
    account: Account
    creative: Creative
    media_buy: MediaBuy
    product: Product
    other_tenant_principal: Principal
    other_tenant_media_buy: MediaBuy


@pytest.fixture
def world(integration_db) -> Iterator[World]:
    with IntegrationEnv() as env:
        tenant = TenantFactory(tenant_id="t1")
        principal = PrincipalFactory(tenant=tenant, principal_id="p1")
        other_tenant = TenantFactory(tenant_id="t2")
        other_tenant_principal = PrincipalFactory(tenant=other_tenant, principal_id="p_t2")
        yield World(
            env=env,
            tenant=tenant,
            principal=principal,
            account=AccountFactory(tenant=tenant, account_id="a1"),
            creative=CreativeFactory(tenant=tenant, principal=principal, creative_id="c1"),
            media_buy=MediaBuyFactory(tenant=tenant, principal=principal, media_buy_id="mb1"),
            product=ProductFactory(tenant=tenant, product_id="prod1"),
            other_tenant_principal=other_tenant_principal,
            other_tenant_media_buy=MediaBuyFactory(
                tenant=other_tenant, principal=other_tenant_principal, media_buy_id="mb_t2"
            ),
        )


def _key(row: Base) -> RowKey:
    return (type(row).__name__, inspect(row).identity)


def _rows(world: World) -> set[RowKey]:
    """Every row in the database, as ``(model, primary key)``."""
    return {_key(row) for mapper in Base.registry.mappers for row in world.env.query(mapper.class_)}


#: Each shape in which a caller names a factory's parent by its keys instead of passing it.
NAMED_BY_ID = {
    "account": lambda w: AccountFactory(tenant_id="t1", account_id="a2"),
    "grant, all ids": lambda w: AgentAccountAccessFactory(tenant_id="t1", principal_id="p1", account_id="a1"),
    "grant, tenant id beside objects": lambda w: AgentAccountAccessFactory(
        tenant_id="t1", principal=w.principal, account=w.account
    ),
    "principal": lambda w: PrincipalFactory(tenant_id="t1", principal_id="p2"),
    "gam inventory": lambda w: GAMInventoryFactory(tenant_id="t1"),
    "creative assignment": lambda w: CreativeAssignmentFactory(
        tenant_id="t1", creative_id="c1", principal_id="p1", media_buy_id="mb1", package_id="pkg_001"
    ),
    "media package": lambda w: MediaPackageFactory(
        media_buy_id="mb1",
        package_id="pkg_new",
        source_package={"package_id": "pkg_new"},
        package_config={"product_id": "prod1"},
    ),
    "pricing option": lambda w: PricingOptionFactory(tenant_id="t1", product_id="prod1"),
}


@pytest.mark.parametrize("call", NAMED_BY_ID.values(), ids=NAMED_BY_ID.keys())
def test_a_parent_named_by_id_is_not_built(world, call):
    before = _rows(world)
    row = call(world)
    assert _rows(world) - before == {_key(row)}


#: Calls the factory refuses before it writes a row, each with its refusal: a parent named by
#: some of its columns, a parent passed with its own keys, a parent named or passed beside the
#: sibling whose tenant it shares while the factory would build that sibling, a parent the
#: factory would build beside that sibling named by id, and a parent from another tenant.
REFUSED = {
    "creative without creative_id": (
        lambda w: CreativeAssignmentFactory(tenant_id="t1", principal_id="p1", media_buy_id="mb1"),
        "CreativeAssignmentFactory builds no creative here: pass creative_id, or creative",
    ),
    "media buy beside a creative named by id": (
        lambda w: CreativeAssignmentFactory(tenant_id="t1", creative_id="c1", principal_id="p1"),
        "CreativeAssignmentFactory builds no media_buy beside a creative named by id: "
        "pass media_buy_id and package_id, or media_buy",
    ),
    "package of a media buy named by id": (
        lambda w: CreativeAssignmentFactory(tenant_id="t1", creative_id="c1", principal_id="p1", media_buy_id="mb1"),
        "CreativeAssignmentFactory builds no media_buy here: pass package_id, or media_buy",
    ),
    "creative beside a media buy named by id": (
        lambda w: CreativeAssignmentFactory(media_buy_id="mb1"),
        "CreativeAssignmentFactory builds no creative beside a given media_buy: "
        "pass tenant_id and creative_id and principal_id, or creative",
    ),
    "creative beside a media buy and package named by id": (
        lambda w: CreativeAssignmentFactory(media_buy_id="mb1", package_id="pkg_001"),
        "CreativeAssignmentFactory builds no creative beside a given media_buy: "
        "pass tenant_id and creative_id and principal_id, or creative",
    ),
    "media buy from another tenant than the creative's": (
        lambda w: CreativeAssignmentFactory(creative=w.creative, media_buy=w.other_tenant_media_buy),
        "CreativeAssignmentFactory takes a media_buy from tenant t2 into tenant t1: pass a media_buy in tenant t1",
    ),
    "grant's tenant beside a principal and account named by id": (
        lambda w: AgentAccountAccessFactory(principal_id="p1", account_id="a1"),
        "AgentAccountAccessFactory builds no tenant beside a given principal: pass tenant_id, or tenant",
    ),
    "grant's principal beside a tenant named by id": (
        lambda w: AgentAccountAccessFactory(tenant_id="t1"),
        "AgentAccountAccessFactory builds no principal beside a tenant named by id: pass principal_id, or principal",
    ),
    "grant's principal from another tenant": (
        lambda w: AgentAccountAccessFactory(tenant_id="t1", principal=w.other_tenant_principal, account=w.account),
        "AgentAccountAccessFactory takes a principal from tenant t2 into tenant t1: pass a principal in tenant t1",
    ),
    "grant's tenant passed with its id": (
        lambda w: AgentAccountAccessFactory(tenant=w.tenant, tenant_id="t1", principal=w.principal, account=w.account),
        "AgentAccountAccessFactory names its tenant twice: pass tenant_id, or tenant",
    ),
    "account's tenant passed with its id": (
        lambda w: AccountFactory(tenant=w.tenant, tenant_id="t1"),
        "AccountFactory names its tenant twice: pass tenant_id, or tenant",
    ),
    "principal's tenant passed with its id": (
        lambda w: PrincipalFactory(tenant=w.tenant, tenant_id="t1"),
        "PrincipalFactory names its tenant twice: pass tenant_id, or tenant",
    ),
    "product without tenant_id": (
        lambda w: PricingOptionFactory(product_id="prod1"),
        "PricingOptionFactory builds no product here: pass tenant_id, or product",
    ),
    "product passed with its id": (
        lambda w: PricingOptionFactory(product=w.product, product_id="prod1"),
        "PricingOptionFactory names its product twice: pass product_id, or product",
    ),
    "media package of a media buy named by id": (
        lambda w: MediaPackageFactory(media_buy_id="mb1"),
        "MediaPackageFactory builds no media_buy here: pass package_id and source_package, or media_buy",
    ),
}


@pytest.mark.parametrize(("call", "refusal"), REFUSED.values(), ids=REFUSED.keys())
def test_a_refused_call_writes_nothing(world, call, refusal):
    before = _rows(world)
    with pytest.raises(TypeError) as raised:
        call(world)
    assert str(raised.value) == refusal
    assert _rows(world) == before


@pytest.mark.parametrize(
    "factory_class",
    [
        AccountFactory,
        AgentAccountAccessFactory,
        PrincipalFactory,
        GAMInventoryFactory,
        CreativeAssignmentFactory,
        PricingOptionFactory,
    ],
    ids=lambda factory_class: factory_class.__name__,
)
def test_a_parent_nobody_names_is_built(world, factory_class):
    before = _rows(world)
    row = factory_class()
    assert {key for key in _rows(world) - before if key[0] == "Tenant"} == {("Tenant", (row.tenant_id,))}


def test_a_parent_passed_as_an_object_supplies_its_ids(world):
    """The assignment reads its package off the buy: the lowest id among the buy's packages."""
    two_packages = MediaBuyFactory(
        tenant=world.tenant,
        principal=world.principal,
        media_buy_id="mb_two",
        raw_request={
            "packages": [request_package(0, package_id="pkg_b"), request_package(1, package_id="pkg_a")],
            "account": {"account_id": DEFAULT_TEST_ACCOUNT_ID},
        },
    )
    grant = AgentAccountAccessFactory(tenant=world.tenant, principal=world.principal, account=world.account)
    assignment = CreativeAssignmentFactory(creative=world.creative, media_buy=two_packages)
    assert (grant.tenant_id, grant.principal_id, grant.account_id) == ("t1", "p1", "a1")
    assert (
        assignment.tenant_id,
        assignment.creative_id,
        assignment.principal_id,
        assignment.media_buy_id,
        assignment.package_id,
    ) == ("t1", "c1", "p1", "mb_two", "pkg_a")


def test_a_media_buy_in_a_new_tenant_adds_only_its_own_rows(world):
    """#2658's probe as the issue ran it: the buy's tenant and default account are new as well.

    So are the tenant's connection and the product the buy books, with the publisher it sells:
    a buy reaches its ad server through its products' connection.
    """
    before = _rows(world)
    buy = MediaBuyFactory()
    tenant_id, principal_id = buy.tenant_id, buy.principal_id
    added = _rows(world) - before
    # Keyed by a generated integer, so counted rather than named.
    surrogate = ("PublisherProperty", "ProductPublisherSelection")
    assert {key for key in added if key[0] not in surrogate} == {
        ("Tenant", (tenant_id,)),
        ("AdServerConnection", (tenant_connection(tenant_id).connection_id,)),
        ("CurrencyLimit", (tenant_id, "USD")),
        ("Principal", (tenant_id, principal_id)),
        ("Account", (tenant_id, DEFAULT_TEST_ACCOUNT_ID)),
        ("AgentAccountAccess", (tenant_id, principal_id, DEFAULT_TEST_ACCOUNT_ID)),
        ("MediaBuy", (buy.media_buy_id,)),
        ("MediaPackage", (buy.media_buy_id, "pkg_001")),
        ("Product", (tenant_id, FIXTURE_PRODUCT_ID)),
        ("Publisher", (tenant_id, DEFAULT_PUBLISHER_DOMAIN)),
    }
    assert sorted(key[0] for key in added if key[0] in surrogate) == sorted(surrogate)


def test_a_second_media_buy_adds_only_its_own_rows(world):
    """#2658's probe in a tenant that has its default account: the buy, its principal, the grant, the package."""
    before = _rows(world)
    MediaBuyFactory(tenant=world.tenant, media_buy_id="mb2", principal__principal_id="p_probe")
    assert _rows(world) - before == {
        ("MediaBuy", ("mb2",)),
        ("Principal", ("t1", "p_probe")),
        ("AgentAccountAccess", ("t1", "p_probe", DEFAULT_TEST_ACCOUNT_ID)),
        ("MediaPackage", ("mb2", "pkg_001")),
    }
