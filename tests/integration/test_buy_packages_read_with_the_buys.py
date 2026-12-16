"""A read of many buys loads their packages with the buys, in one read whatever the number of buys (#2523).

The delivery read and ``get_media_buys`` read the principal's buys through
``MediaBuyRepository.get_by_principal`` and work through each buy's ``packages``; the adapter
factory reads the products those packages book (``BuyAdapters.of``). The repository loads
``MediaBuy.packages`` with the buys (``selectinload``), so the packages of every buy cost one
read, and a buy the unit already holds gets its packages from that read too. Counted at the
engine, the statements a production unit sends.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import event

from src.core.adapter_factory import BuyAdapters
from src.core.database.database_session import get_engine
from src.core.database.repositories.uow import MediaBuyUoW
from tests.factories import MediaBuyFactory, PrincipalFactory
from tests.harness._base import IntegrationEnv

pytestmark = pytest.mark.requires_db


@contextmanager
def _statements() -> Iterator[list[str]]:
    """Every SQL statement the engine sends inside the block, in order."""
    sent: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        sent.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _package_reads(statements: list[str]) -> list[str]:
    return [statement for statement in statements if "FROM media_packages" in statement]


def _read_the_buys(buy_count: int, *, one_held_first: bool = False) -> tuple[list[str], dict[str, list[str]], int]:
    """Read the principal's *buy_count* buys and group them as delivery does; the statements, packages and groups."""
    with IntegrationEnv() as env:
        tenant, principal = env.setup_default_data()
        buys = [MediaBuyFactory(tenant=tenant, principal=principal) for _ in range(buy_count)]
        env._commit_factory_data()
        identity = PrincipalFactory.make_identity(tenant_id=tenant.tenant_id, principal_id=principal.principal_id)
        with MediaBuyUoW(tenant.tenant_id) as uow:
            assert uow.media_buys is not None
            if one_held_first:
                # The unit already holds this buy, its packages not loaded.
                uow.media_buys.get_by_id(buys[0].media_buy_id)
            with _statements() as sent:
                rows = uow.media_buys.get_by_principal(principal.principal_id)
                stored = BuyAdapters(identity, uow).of(rows)
                packages = {row.media_buy_id: [package.package_id for package in row.packages] for row in rows}
    return sent, packages, len(stored.groups)


def test_the_packages_of_many_buys_are_one_read(integration_db: Any) -> None:
    sent, packages, groups = _read_the_buys(3)

    assert len(_package_reads(sent)) == 1, _package_reads(sent)
    assert len(packages) == 3
    assert all(len(package_ids) == 1 for package_ids in packages.values()), packages
    assert groups == 1


def test_the_read_does_not_grow_with_the_number_of_buys(integration_db: Any) -> None:
    one, _, _ = _read_the_buys(1)
    many, _, _ = _read_the_buys(4)

    assert len(many) == len(one), (one, many)


def test_a_buy_the_unit_already_holds_gets_its_packages_from_the_same_read(integration_db: Any) -> None:
    sent, packages, _ = _read_the_buys(2, one_held_first=True)

    assert len(_package_reads(sent)) == 1, _package_reads(sent)
    assert all(len(package_ids) == 1 for package_ids in packages.values()), packages


def test_a_package_written_in_the_unit_is_in_the_buys_loaded_packages(integration_db: Any) -> None:
    """A package the repository writes is in a ``packages`` the same unit already loaded."""
    with IntegrationEnv() as env:
        tenant, principal = env.setup_default_data()
        buy = MediaBuyFactory(tenant=tenant, principal=principal)
        env._commit_factory_data()
        with MediaBuyUoW(tenant.tenant_id) as uow:
            assert uow.media_buys is not None
            (row,) = uow.media_buys.get_by_ids([buy.media_buy_id])
            before = [package.package_id for package in row.packages]
            uow.media_buys.create_package(buy.media_buy_id, "pkg_added", {"package_id": "pkg_added"})
            after = [package.package_id for package in row.packages]

    assert after == [*before, "pkg_added"], (before, after)
