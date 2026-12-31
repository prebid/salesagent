"""The controller's account reads and writes, kept in a module of their own.

``seed_account`` creates an account row by id and grants the caller access to it, and the
gate asks which accounts a caller holds: both manage accounts as data, the work
``sync_accounts`` does. They need ``AccountRepository`` and ``AccountUoW``, which
``ruff-ownership.toml`` bans outside the modules that manage accounts as data; this module
is listed there by name, so the product and pricing seeds in
:mod:`src.compliance_testing.seeding` stay under the ban.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from adcp.server import TestControllerError
from adcp.types import AccountReference
from adcp.types.domains.core.account import Account as LibraryAccount
from pydantic import ValidationError

from src.compliance_testing.schemas import ControllerAccount
from src.compliance_testing.seeding import (
    SeedOutcome,
    diverging,
    fixture_changes,
    refuse_divergence,
    validate_fields,
    validate_id,
)
from src.core.database.models import Account
from src.core.database.repositories.account import AccountRepository, NaturalKey
from src.core.database.repositories.uow import AccountUoW
from src.core.exceptions import AdCPSalesAgentError
from src.core.helpers.brand_key import brand_key_parts
from src.core.resolved_identity import AccountIdentity, ResolvedIdentity, with_account


def caller_holds_a_sandbox_account(identity: ResolvedIdentity) -> bool:
    """Whether the caller is granted at least one sandbox account in this tenant.

    The gate for a request whose ``account`` is the bare ``{sandbox: true}`` assertion and
    names no account (see ``controller._sandbox_gate``): such a request may only discover
    (``list_scenarios``) or be told a scenario is unknown, never write.
    """
    with AccountUoW(identity.tenant_id) as uow:
        assert uow.accounts is not None
        return any(account.sandbox for account in uow.accounts.list_for_agent(identity.principal_id))


def sandbox_account(identity: ResolvedIdentity, reference: AccountReference) -> AccountIdentity:
    """*identity* scoped to the account *reference* names, or ``FORBIDDEN`` unless it is a sandbox account it holds.

    The account is resolved through the resolver's own access-checked lookup
    (:func:`src.core.resolved_identity.with_account`), so an account the caller does not hold
    is refused like a live one. comply-test-controller.mdx, Sandbox gating: "Sandbox gating
    is enforced per-request on the account reference".
    """
    try:
        scoped = with_account(identity, reference)
    except AdCPSalesAgentError as exc:
        raise TestControllerError(
            "FORBIDDEN", f"the targeted account is not a sandbox account this caller holds ({exc.error_code})"
        ) from exc
    if not scoped.in_sandbox:
        raise TestControllerError(
            "FORBIDDEN", "comply_test_controller requires a sandbox account; this account is live"
        )
    return scoped


def fixture_account(identity: ResolvedIdentity, value: Any) -> AccountIdentity | None:
    """The sandbox account a seed fixture's own ``account`` names, or None when it names none.

    A fixture that places its entity in an account (``core/media-buy.json`` ``account``) is
    held to the same rule as the request: a sandbox account the caller holds.
    """
    if not isinstance(value, Mapping):
        return None
    try:
        reference = ControllerAccount.model_validate({**value, "sandbox": True}).reference()
    except ValidationError as exc:
        raise TestControllerError("INVALID_PARAMS", f"fixture account: {exc.errors()[0]['msg']}") from exc
    if value.get("sandbox") is False:
        raise TestControllerError("FORBIDDEN", "the fixture places the entity in a live account")
    return sandbox_account(identity, reference) if reference is not None else None


#: Fixture fields a pre-provisioned row may leave unset; an unset stored value does not diverge.
_OPTIONAL_TERMS = ("billing", "payment_terms")


def _account_shape(account: Account) -> dict[str, Any]:
    return {
        "brand_domain": brand_key_parts(account.brand)[0],
        "brand_id": brand_key_parts(account.brand)[1],
        "operator": account.operator,
        "sandbox": bool(account.sandbox),
        "status": account.status,
        "billing": account.billing,
        "payment_terms": account.payment_terms,
    }


def _wanted_account_shape(fixture: Mapping[str, Any]) -> dict[str, Any]:
    domain, brand_id = brand_key_parts(fixture.get("brand"))
    wanted: dict[str, Any] = {
        "brand_domain": domain,
        "brand_id": brand_id,
        "operator": fixture.get("operator"),
        "sandbox": bool(fixture.get("sandbox", False)),
        "status": fixture.get("status", "active"),
    }
    wanted.update({field: fixture[field] for field in _OPTIONAL_TERMS if fixture.get(field) is not None})
    return wanted


def seed_account(identity: AccountIdentity, account_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *account_id* from *fixture* and grant the caller access, or confirm an equivalent one.

    A persisted account that is NOT sandbox is never written to and never granted: a caller
    that does not already hold it gets ``FORBIDDEN`` whether or not the fixture matches, and
    so does a diverging fixture ("Production account referenced from a sandbox connection").
    A live account the fixture creates is new, so the caller that seeds it is its only holder.
    """
    validate_id(account_id, "account_id")
    validate_fields(LibraryAccount, fixture, ("brand", "operator", "sandbox", "status", "billing", "payment_terms"))
    if "sandbox" in fixture and not isinstance(fixture["sandbox"], bool):
        raise TestControllerError("INVALID_PARAMS", "sandbox must be a boolean")
    wanted = _wanted_account_shape(fixture)
    if not wanted["brand_domain"] or not wanted["operator"]:
        raise TestControllerError("INVALID_PARAMS", "seed_account fixture requires brand.domain and operator")
    principal_id = identity.principal.principal_id
    with AccountUoW(identity.tenant_id) as uow:
        assert uow.accounts is not None
        repo = uow.accounts
        repo.lock_seed("account", "")
        existing = repo.get_by_id(account_id) or repo.get_by_natural_key(
            NaturalKey.from_parts(
                wanted["brand_domain"],
                wanted["brand_id"],
                wanted["operator"],
                wanted["sandbox"],
            )
        )
        if existing is not None:
            if not repo.has_access(principal_id, existing.account_id):
                if existing.sandbox:
                    raise TestControllerError("NOT_FOUND", "Account not found")
                raise TestControllerError("FORBIDDEN", "Cannot seed a live account")
            stored = _account_shape(existing)
            fields = [f for f in diverging(stored, wanted) if not (f in _OPTIONAL_TERMS and stored[f] is None)]
            if existing.seed_fixture is not None:
                fields.extend(fixture_changes(existing.seed_fixture, fixture))
            if not existing.sandbox and fields:
                raise TestControllerError("FORBIDDEN", "Cannot change a live account")
            refuse_divergence("account", account_id, sorted(set(fields)))
            alias = "" if existing.account_id == account_id else f" (held by {existing.account_id!r}, same natural key)"
            return SeedOutcome(created=False, message=f"account {account_id!r} already seeded{alias}")

        name = f"{wanted['brand_domain']} via {wanted['operator']} (seeded)"
        if len(name) > 255:
            raise TestControllerError("INVALID_PARAMS", "brand.domain and operator exceed the stored name length")
        created_fields: dict[str, object] = {"sandbox": wanted["sandbox"], "seed_fixture": dict(fixture)}
        created_fields.update({field: wanted[field] for field in _OPTIONAL_TERMS if field in wanted})
        repo.create(
            AccountRepository.build_row(
                tenant_id=identity.tenant_id,
                account_id=account_id,
                name=name,
                status=wanted["status"],
                brand_domain=wanted["brand_domain"],
                brand_id=wanted["brand_id"],
                operator=wanted["operator"],
                principal_id=principal_id,
                created_fields=created_fields,
            )
        )
        repo.grant_access(principal_id, account_id)
    return SeedOutcome(created=True, message=f"account {account_id!r} seeded")
