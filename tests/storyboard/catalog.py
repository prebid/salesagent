"""Keep the runner's serial storyboards independent without parsing buyer context.

The SDK runs the entire suite in one child. Its patch signals each storyboard
boundary over an inherited socket and waits for the commit before proceeding.
Only the parent knows which tenant and principal to reset. The child cannot
supply IDs or SQL and no reset endpoint is exposed to the agent.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager


def reset_products(tenant_id: str, principal_id: str, *, seeded: bool = False) -> None:
    """Clear only controller-created products. Pricing and selections cascade."""
    from sqlalchemy import delete, select

    from src.core.database.database_session import get_db_session
    from src.core.database.models import Product

    with get_db_session() as session:
        session.execute(
            delete(Product).where(Product.tenant_id == tenant_id, Product.seed_principal_id == principal_id)
        )
        # Keep the generic test catalogue for boards without product fixtures.
        # Temporarily restrict only unrestricted rows, leaving other ACLs alone.
        marker = ["__storyboard_fixture_only__"]
        ordinary = select(Product).where(Product.tenant_id == tenant_id, Product.seed_principal_id.is_(None))
        for product in session.scalars(ordinary):
            if seeded and product.allowed_principal_ids is None:
                product.allowed_principal_ids = marker
            elif not seeded and product.allowed_principal_ids == marker:
                product.allowed_principal_ids = None
        session.commit()


def storyboard_reset(tenant_id: str, auth_token: str) -> Callable[[bool], None]:
    """Bind the reset to the same tenant and principal the test runner uses."""
    from scripts.setup.production_guard import refuse_on_production
    from src.core.credentials import hash_token
    from src.core.database.repositories.uow import PrincipalUoW

    refuse_on_production("reset storyboard products", "it would delete the runner's sandbox inventory")
    with PrincipalUoW(tenant_id) as uow:
        assert uow.principals is not None
        principal = uow.principals.find_by_token_hash(hash_token(auth_token))
        if principal is None:
            raise RuntimeError("Storyboard principal is missing")
        principal_id = principal.principal_id
    return lambda seeded: reset_products(tenant_id, principal_id, seeded=seeded)


@contextmanager
def catalog_boundaries(reset: Callable[[bool], None]) -> Iterator[socket.socket]:
    """Yield the socket the runner inherits. A failed reset must stop the runner."""
    parent, child = socket.socketpair()

    def serve() -> int:
        count = 0
        with parent:
            seeded = False
            try:
                while request := parent.recv(1):
                    if request not in (b"R", b"S"):
                        raise RuntimeError("Unexpected storyboard boundary signal")
                    seeded = request == b"S"
                    reset(seeded)
                    count += 1
                    parent.sendall(b"K")
            finally:
                if seeded:
                    reset(False)
        return count

    with ThreadPoolExecutor(max_workers=1) as pool:
        with child:
            result = pool.submit(serve)
            yield child
        if not result.result():
            raise RuntimeError("No storyboard boundaries received. Check the installed runner patch.")
