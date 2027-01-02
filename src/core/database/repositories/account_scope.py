"""The account rule every buyer read of account-owned state applies.

Its own module so the repositories of that state (media buys, creatives) apply one rule without
importing the account repository, which the ownership bans keep to the resolver and the account
surfaces (ruff-ownership.toml).
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import InstrumentedAttribute

from src.core.database.models import AgentAccountAccess


def on_reached_account(
    account_column: InstrumentedAttribute[str], tenant_id: str, principal_id: str, account_id: str | None
) -> ColumnElement[bool]:
    """THE account rule, as the clause every read on a buyer's behalf applies to *account_column*.

    docs/building/by-layer/L1/security.mdx (v3.2.7): state "is scoped to the account that owns
    it", and "Isolation requires both checks", the principal's and the account's. A request that
    names an account reaches only the state on it, so the reader answers an object on another
    account as one that does not exist; the boundary has already checked the principal's grant to
    that account. ``None`` is a request that names no account, which reaches the principal's state
    on every account the principal holds a grant for (get-media-buys-request.json and
    get-media-buy-delivery-request.json, ``account``: "When omitted, returns data across all
    accessible accounts"). One rule for every kind of state an account owns: media buys and
    creatives.
    """
    if account_id is not None:
        return account_column == account_id
    return account_column.in_(
        select(AgentAccountAccess.account_id).where(
            AgentAccountAccess.tenant_id == tenant_id,
            AgentAccountAccess.principal_id == principal_id,
        )
    )
