"""Transaction-scoped serialization for concurrent controller seeds."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session


class SeedLockMixin:
    _session: Session
    _tenant_id: str

    def lock_seed(self, kind: str, key: str) -> None:
        """Lock before the existence check, including when there is no row to lock.

        Product and inline/standalone price writes share a product key. Accounts
        have two independent keys (ID and natural key), so serialize those per
        tenant. A waiting transaction then compares the committed winner's fixture.
        """
        scope = f"comply-seed:{self._tenant_id}:{kind}:{key}"
        self._session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(scope, 0))))
