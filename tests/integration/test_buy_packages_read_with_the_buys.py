"""``MediaBuyRepository.load_packages`` loads many buys' packages in one read, whatever their number (#2523).

What is graded is the repository's contract, which the delivery read and ``get_media_buys`` rely
on: buys read through ``get_by_principal`` and handed to ``load_packages`` get their
``MediaBuy.packages`` from one ``selectinload`` read, a buy the unit already holds included, and the
adapter factory's grouping (``BuyAdapters.of``) reads no package again. Whether each caller calls
``load_packages`` is not graded here. Counted at the engine, the statements a production unit sends.
"""

from __future__ import annotations

import re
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
    # The composite key (media_buy_id, tenant_id) is not the buy's primary key, so selectinload
    # reads the packages JOINed to media_buys rather than FROM media_packages alone.
    return [statement for statement in statements if re.search(r"\b(FROM|JOIN) media_packages\b", statement)]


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
                rows = uow.media_buys.get_by_principal(principal.principal_id, account_id=None)
                uow.media_buys.load_packages(rows)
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
