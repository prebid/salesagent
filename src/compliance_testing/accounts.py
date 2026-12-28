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
from pydantic import ValidationError

from src.compliance_testing.schemas import ControllerAccount
from src.compliance_testing.seeding import SeedOutcome, diverging, refuse_divergence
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


def _account_shape(account: Account) -> dict[str, Any]:
    return {
        "brand_domain": brand_key_parts(account.brand)[0],
        "brand_id": brand_key_parts(account.brand)[1],
        "operator": account.operator,
        "sandbox": bool(account.sandbox),
        "status": account.status,
        "billing": account.billing,
    }


def _wanted_account_shape(fixture: Mapping[str, Any]) -> dict[str, Any]:
    brand: Mapping[str, Any] = fixture.get("brand") or {}
    wanted: dict[str, Any] = {
        "brand_domain": brand.get("domain"),
        "brand_id": brand.get("brand_id"),
        "operator": fixture.get("operator"),
        "sandbox": bool(fixture.get("sandbox", False)),
        "status": fixture.get("status", "active"),
    }
    if fixture.get("billing") is not None:
        wanted["billing"] = fixture["billing"]
    return wanted


def seed_account(identity: AccountIdentity, account_id: str, fixture: Mapping[str, Any]) -> SeedOutcome:
    """Create *account_id* from *fixture* and grant the caller access, or confirm an equivalent one.

    A persisted account that is NOT sandbox is never written to and never granted: a caller
    that does not already hold it gets ``FORBIDDEN`` whether or not the fixture matches, and
    so does a diverging fixture ("Production account referenced from a sandbox connection").
    A live account the fixture creates is new, so the caller that seeds it is its only holder.
    """
    wanted = _wanted_account_shape(fixture)
    if not wanted["brand_domain"] or not wanted["operator"]:
        raise TestControllerError("INVALID_PARAMS", "seed_account fixture requires brand.domain and operator")
    principal_id = identity.principal.principal_id
    with AccountUoW(identity.tenant_id) as uow:
        assert uow.accounts is not None
        repo = uow.accounts
        existing = repo.get_by_id(account_id) or repo.get_by_natural_key(
            NaturalKey.from_parts(
                wanted["brand_domain"],
                (fixture.get("brand") or {}).get("brand_id"),
                wanted["operator"],
                wanted["sandbox"],
            )
        )
        if existing is not None:
            stored = _account_shape(existing)
            # A pre-provisioned row with no billing recorded holds no opinion to diverge from.
            fields = [f for f in diverging(stored, wanted) if not (f == "billing" and stored["billing"] is None)]
            held = repo.has_access(principal_id, existing.account_id)
            if not existing.sandbox and (fields or not held):
                raise TestControllerError(
                    "FORBIDDEN",
                    f"account {existing.account_id!r} is not a sandbox account; the controller will not change it",
                )
            refuse_divergence("account", account_id, fields)
            if not held:
                repo.grant_access(principal_id, existing.account_id)
            alias = "" if existing.account_id == account_id else f" (held by {existing.account_id!r}, same natural key)"
            return SeedOutcome(created=False, message=f"account {account_id!r} already seeded{alias}")

        brand = fixture.get("brand") or {}
        created_fields: dict[str, object] = {"sandbox": wanted["sandbox"]}
        if "billing" in wanted:
            created_fields["billing"] = wanted["billing"]
        repo.create(
            AccountRepository.build_row(
                tenant_id=identity.tenant_id,
                account_id=account_id,
                name=f"{wanted['brand_domain']} via {wanted['operator']} (seeded)",
                status=wanted["status"],
                brand_domain=wanted["brand_domain"],
                brand_id=brand.get("brand_id"),
                operator=wanted["operator"],
                principal_id=principal_id,
                created_fields=created_fields,
            )
        )
        repo.grant_access(principal_id, account_id)
    return SeedOutcome(created=True, message=f"account {account_id!r} seeded")
