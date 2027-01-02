"""The account rules every buyer read of account-owned state applies, and the natural-key match.

Its own module so the repositories of that state (media buys, creatives) apply one rule without
importing the account repository, which the ownership bans keep to the resolver and the account
surfaces (ruff-ownership.toml). The account repository matches a natural key with the same
clause a creative filter does, so the two cannot disagree about which account a key names.
"""

from __future__ import annotations

from collections.abc import Sequence

from adcp.types.domains.core.account_ref import AccountReference1 as LibraryAccountReferenceById
from adcp.types.domains.core.account_ref import AccountReference2 as LibraryAccountReferenceByNaturalKey
from sqlalchemy import ColumnElement, Select, and_, or_, select
from sqlalchemy.orm import InstrumentedAttribute

from src.core.database.models import Account, AgentAccountAccess
from src.core.helpers.brand_key import brand_key_parts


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


def natural_key_clause(
    brand_domain: str, brand_id: str | None, operator: str, sandbox: bool | None
) -> ColumnElement[bool]:
    """The accounts a natural key names: operator and brand domain, brand_id when given, and sandbox.

    An absent ``sandbox`` is a production account, stored as NULL or false
    (``COALESCE(sandbox, false)`` is the unique index's spelling).
    """
    clauses: list[ColumnElement[bool]] = [
        Account.operator == operator,
        Account.brand["domain"].as_string() == brand_domain,
    ]
    if brand_id is not None:
        clauses.append(Account.brand["brand_id"].as_string() == brand_id)
    if sandbox is not None:
        clauses.append(Account.sandbox == sandbox)
    else:
        clauses.append(Account.sandbox.is_(None) | (Account.sandbox == False))  # noqa: E712
    return and_(*clauses)


def accounts_named_by(
    tenant_id: str, refs: Sequence[LibraryAccountReferenceById | LibraryAccountReferenceByNaturalKey]
) -> Select[tuple[str]]:
    """The ids of the tenant's accounts *refs* name (core/account-ref.json: by id, or by natural key).

    A reference naming no account matches nothing. The caller intersects this with the accounts
    the request reaches (:func:`on_reached_account`), so a reference to an account the buyer
    holds no grant for matches nothing either: the filter fails closed and discloses nothing.
    """
    named: list[ColumnElement[bool]] = []
    for ref in refs:
        if isinstance(ref, LibraryAccountReferenceById):
            named.append(Account.account_id == ref.account_id)
        else:
            brand_domain, brand_id = brand_key_parts(ref.brand)
            named.append(natural_key_clause(brand_domain, brand_id, ref.operator, ref.sandbox))
    return select(Account.account_id).where(Account.tenant_id == tenant_id, or_(*named))
