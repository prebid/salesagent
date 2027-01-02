"""Steps for local-uc006-creative-account-scope: a creative belongs to the account that synced it (#2924).

The buyer is one principal with two accounts: its first account, which the env seeds, and
another one a Given opens. Each creative the scenario syncs is synced through the scenario's
transport, on the account the sentence names. Reads are list_creatives on the same transport.
The error Thens are the shared ones.
"""

from __future__ import annotations

from typing import Any

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import wire_field
from tests.bdd.steps.domain.uc006_sync_creatives import _format_payload, _setup_assignment_package
from tests.bdd.steps.generic._account_resolution import ensure_tenant_principal
from tests.bdd.steps.generic._dispatch import dispatch_request, dispatch_via_client, read_back
from tests.factories.mint import mint_id
from tests.factories.request import CreativeAssetRequestFactory


def _first_account(ctx: dict) -> dict[str, str]:
    """The account the env seeded for the buyer (``_seed_sync_naming_its_account``)."""
    return {"account_id": ctx["account_ref"].account_id}


def _that_account(ctx: dict) -> dict[str, str]:
    return {"account_id": ctx["other_account_id"]}


def _sync(ctx: dict, account: dict[str, str], creative_id: str, name: str, **fields: Any) -> None:
    """sync_creatives of one creative on *account*, through the scenario's transport, into *ctx*."""
    env = ctx["env"]
    format_id, agent_url, assets = _format_payload(ctx, env)
    creative = CreativeAssetRequestFactory.payload(
        creative_id=creative_id, name=name, format_id={"id": format_id, "agent_url": agent_url}, assets=assets
    )
    if "push_notification_config" in ctx:
        fields["push_notification_config"] = ctx["push_notification_config"]
    dispatch_request(ctx, account=account, creatives=[creative], **fields)


def _named_account(ctx: dict, account: str) -> dict[str, str]:
    """The account a sentence names: the buyer's first account, or the one a Given opened."""
    first = account in ("its first account", "the buyer's first account")
    return _first_account(ctx) if first else _that_account(ctx)


@given(
    parsers.re(
        r'the buyer synced creative "(?P<creative_id>[^"]+)" named "(?P<name>[^"]+)" '
        r"on (?P<account>its first account|that account)(?P<reviewed>, which the seller is reviewing)?$"
    )
)
def given_synced_on_account(ctx: dict, creative_id: str, name: str, account: str, reviewed: str | None) -> None:
    """A real sync on the account named, in a ctx of its own so the scenario's result is left alone.

    With *reviewed*, the review step the sync opened is kept by the account it names.
    """
    ensure_tenant_principal(ctx, ctx["env"])
    syncing = {**ctx}
    _sync(syncing, _named_account(ctx, account), creative_id, name)
    assert syncing.get("error") is None, f"the buyer's sync of {creative_id!r} failed: {syncing.get('error')!r}"
    if reviewed:
        ctx.setdefault("review_steps", {})[account] = ctx["env"].newest_review_step(creative_id)


@given(parsers.parse('the buyer\'s syncs ask to be notified at "{url}"'))
def given_syncs_notify_at(ctx: dict, url: str) -> None:
    """Each sync carries a push_notification_config, where the review's completion is reported."""
    from tests.bdd.steps.generic.given_config import attach_push_notification_config

    attach_push_notification_config(ctx, url)


@given("the seller holds an account the buyer holds no grant to")
def given_ungranted_account(ctx: dict) -> None:
    """An active account of the tenant's that the buyer cannot reach."""
    from tests.factories.account import AccountFactory

    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    account = AccountFactory(tenant=ctx["tenant"], account_id=mint_id("acc"), status="active")
    env._commit_factory_data()
    ctx["ungranted_account_id"] = account.account_id


@given("the seller's AI reviewer runs the reviews a sync submits")
def given_ai_reviewer_runs(ctx: dict) -> None:
    ctx["env"].let_the_ai_reviewer_run()


@given(parsers.re(r"the buyer holds (?P<kind>another account|a sandbox account)$"))
def given_buyer_holds_another_account(ctx: dict, kind: str) -> None:
    """A second active account of the buyer's, granted to it as its first one is."""
    from tests.helpers.account_seeding import seed_account_with_access

    env = ctx["env"]
    ensure_tenant_principal(ctx, env)
    account = seed_account_with_access(
        ctx["tenant"],
        ctx["principal"],
        account_id=mint_id("acc"),
        status="active",
        sandbox=True if kind == "a sandbox account" else None,
    )
    env._commit_factory_data()
    ctx["other_account_id"] = account.account_id


@given("the buyer holds a media buy with a package on that account")
def given_buy_on_that_account(ctx: dict) -> None:
    """An active buy on the other account, with a package whose product accepts the synced format."""
    _setup_assignment_package(ctx, account_id=ctx["other_account_id"])


@given("the buyer no longer holds a grant to its first account")
def given_first_account_grant_revoked(ctx: dict) -> None:
    ctx["env"].revoke_account_access(ctx["principal"].principal_id, _first_account(ctx)["account_id"])


@when(parsers.parse('the Buyer Agent syncs creative "{creative_id}" named "{name}" on that account'))
def when_sync_on_that_account(ctx: dict, creative_id: str, name: str) -> None:
    _sync(ctx, _that_account(ctx), creative_id, name)


@when(
    parsers.parse(
        'the Buyer Agent syncs creative "{creative_id}" on that account, assigning creative "{assigned}" to its package'
    )
)
def when_sync_assigning_on_that_account(ctx: dict, creative_id: str, assigned: str) -> None:
    _sync(
        ctx,
        _that_account(ctx),
        creative_id,
        f"Creative {creative_id}",
        assignments=[{"creative_id": assigned, "package_id": ctx["package"].package_id}],
    )


@when(
    parsers.re(
        r"the Buyer Agent lists its creatives filtered to "
        r"(?P<account>its first account|that account|the account it holds no grant to)$"
    )
)
def when_list_filtered_to_account(ctx: dict, account: str) -> None:
    """list_creatives naming no account, with ``filters.accounts`` naming one (core/creative-filters.json)."""
    named = (
        {"account_id": ctx["ungranted_account_id"]}
        if account == "the account it holds no grant to"
        else _named_account(ctx, account)
    )
    dispatch_via_client(ctx, "list_creatives", {"filters": {"accounts": [named]}})


@when(parsers.parse('the seller approves creative "{creative_id}" on that account'))
def when_seller_approves_on_that_account(ctx: dict, creative_id: str) -> None:
    """The operator's approval in the Admin UI's review queue, naming the creative by its whole key."""
    ctx["review_webhook_steps"] = ctx["env"].approve_creative_recording_review_webhooks(
        creative_id, account_id=ctx["other_account_id"]
    )


@when(
    parsers.re(
        r"the Buyer Agent lists its creatives on (?P<account>its first account|that account|no account it names)$"
    )
)
def when_list_on_account(ctx: dict, account: str) -> None:
    named = {
        "its first account": lambda: {"account": _first_account(ctx)},
        "that account": lambda: {"account": _that_account(ctx)},
        "no account it names": dict,
    }[account]()
    dispatch_via_client(ctx, "list_creatives", named)


@then(parsers.re(r'the sync reports creative "(?P<creative_id>[^"]+)" as (?P<action>created|updated)$'))
def then_sync_reports_action(ctx: dict, creative_id: str, action: str) -> None:
    """sync-creatives-response.json ``creatives[].action`` for the creative, off the wire."""
    reported = [(c.get("creative_id"), c.get("action")) for c in wire_field(ctx, "creatives")]
    assert reported == [(creative_id, action)], f"the sync reported {reported!r}"


@then(parsers.re(r'the listing (?P<outcome>includes|does not include) creative "(?P<creative_id>[^"]+)"$'))
def then_listing_includes(ctx: dict, outcome: str, creative_id: str) -> None:
    listed = [c.get("creative_id") for c in wire_field(ctx, "creatives")]
    assert (creative_id in listed) == (outcome == "includes"), f"list_creatives listed {listed!r}"


def _listed_on(ctx: dict, account: dict[str, str], creative_id: str) -> dict:
    wire = read_back(ctx, "list_creatives", {"account": account, "include_assignments": True})
    matches = [c for c in wire.get("creatives") or [] if c.get("creative_id") == creative_id]
    assert len(matches) == 1, (
        f"expected creative {creative_id!r} once on account {account['account_id']!r}, found {len(matches)} among "
        f"{sorted(c.get('creative_id') or '' for c in wire.get('creatives') or [])!r}"
    )
    return matches[0]


@then(
    parsers.re(
        r"list_creatives on (?P<account>the buyer's first account|that account) reports creative "
        r'"(?P<creative_id>[^"]+)" named "(?P<name>[^"]+)"$'
    )
)
def then_listed_on_account_named(ctx: dict, account: str, creative_id: str, name: str) -> None:
    listed = _listed_on(ctx, _named_account(ctx, account), creative_id)
    assert listed.get("name") == name, f"creative {creative_id!r} is named {listed.get('name')!r}"


@then(
    parsers.re(
        r"list_creatives on (?P<account>the buyer's first account|that account) reports creative "
        r'"(?P<creative_id>[^"]+)" in status "(?P<status>[a-z_]+)"$'
    )
)
def then_listed_on_account_status(ctx: dict, account: str, creative_id: str, status: str) -> None:
    listed = _listed_on(ctx, _named_account(ctx, account), creative_id)
    assert listed.get("status") == status, f"creative {creative_id!r} is in status {listed.get('status')!r}"


@then("the listing reports every creative with the account it was synced on")
def then_listing_reports_accounts(ctx: dict) -> None:
    """list-creatives-response.json ``creatives[].account``: "Account that owns this creative"."""
    expected = {"cr-first": _first_account(ctx)["account_id"], "cr-second": _that_account(ctx)["account_id"]}
    reported = {c.get("creative_id"): (c.get("account") or {}).get("account_id") for c in wire_field(ctx, "creatives")}
    assert reported == expected, f"list_creatives reported accounts {reported!r}"


@then(
    parsers.re(
        r"the seller's AI reviewer reviewed creative \"(?P<creative_id>[^\"]+)\" on that account, "
        r"and left the one on the buyer's first account unreviewed$"
    )
)
def then_ai_review_on_that_account_only(ctx: dict, creative_id: str) -> None:
    """The reviewer's outcome sits on that account's creative, and none on the first account's.

    The verdict is seller state the wire does not carry (creatives[].status changes with it,
    but a verdict may leave the status as it was), so it is read as the reviewer committed it.
    """
    env = ctx["env"]
    reviewed = env.await_ai_review_of(creative_id, account_id=_that_account(ctx)["account_id"])
    assert reviewed.verdict is not None or reviewed.error is not None, (
        f"the reviewer committed no outcome for {creative_id!r} on that account: {reviewed!r}"
    )
    untouched = env.committed_ai_review(creative_id, account_id=_first_account(ctx)["account_id"])
    assert (untouched.verdict, untouched.error) == (None, None), (
        f"the reviewer wrote the first account's {creative_id!r}: {untouched!r}"
    )


@then(
    parsers.re(
        r"list_creatives on (?P<account>the buyer's first account|that account) reports creative "
        r'"(?P<creative_id>[^"]+)" assigned to (?P<where>no package|its package)$'
    )
)
def then_listed_on_account_assigned(ctx: dict, account: str, creative_id: str, where: str) -> None:
    listed = _listed_on(ctx, _named_account(ctx, account), creative_id)
    assigned = [entry.get("package_id") for entry in (listed.get("assignments") or {}).get("assigned_packages") or []]
    expected = [] if where == "no package" else [ctx["package"].package_id]
    assert assigned == expected, f"creative {creative_id!r} is assigned to {assigned!r}"


@then(parsers.parse('list_creatives on that account lists no creative "{creative_id}"'))
def then_not_listed_on_that_account(ctx: dict, creative_id: str) -> None:
    wire = read_back(ctx, "list_creatives", {"account": _that_account(ctx)})
    listed = [c.get("creative_id") for c in wire.get("creatives") or []]
    assert creative_id not in listed, f"list_creatives on that account lists {creative_id!r} among {listed}"


@then(parsers.parse('the review webhook reports the review step of creative "{creative_id}" on that account'))
def then_review_webhook_reports_that_accounts_step(ctx: dict, creative_id: str) -> None:
    """The one completion webhook names, as its task, the step the sync on that account opened."""
    reported = ctx["review_webhook_steps"]
    assert reported == [ctx["review_steps"]["that account"]], (
        f"the review webhooks of {creative_id!r} reported steps {reported!r}, "
        f"not that account's {ctx['review_steps']['that account']!r} (the first account's is "
        f"{ctx['review_steps'].get('its first account')!r})"
    )
