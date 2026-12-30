"""Steps for local-request-account-scope: a request reaches only the buys of the account it names.

The buyer creates a buy on its first account, and a Given then puts that buy on another of the
buyer's accounts. The later request names the first account unless the scenario says
otherwise. Dispatch and the error Thens are the shared ones.
"""

from __future__ import annotations

from pytest_bdd import given, parsers, then, when

from tests.bdd.steps._outcome_helpers import (
    capture_created_media_buy,
    wire_advisory_errors,
    wire_dict,
    wire_field,
)
from tests.bdd.steps.generic._dispatch import dispatch_request, read_back


def _capture_created_on_first_account(ctx: dict) -> str:
    """Keep the create's answer, and name the account it was created on as every later request's."""
    media_buy_id = capture_created_media_buy(ctx)
    ctx["created_buy"] = wire_dict(ctx)
    ctx["account_ref"] = ctx["first_account"] = ctx["env"].buy_account_reference(media_buy_id)
    return media_buy_id


@given(parsers.re(r"the media buy it just created is on another account of the buyer's(?P<sandbox>, a sandbox)?$"))
def given_created_buy_on_another_account(ctx: dict, sandbox: str | None) -> None:
    ctx["env"].put_buy_on_account(_capture_created_on_first_account(ctx), sandbox=True if sandbox else None)


@given("the buyer no longer holds a grant to the account of the media buy it just created")
def given_created_buys_account_grant_revoked(ctx: dict) -> None:
    ctx["env"].revoke_buy_account_access(ctx["created_media_buy_id"])


@given("the request names the account of the media buy it just created")
def given_request_names_created_buys_account(ctx: dict) -> None:
    ctx["account_ref"] = ctx["env"].buy_account_reference(ctx["created_media_buy_id"])


@when(
    parsers.re(
        r"the Buyer Agent requests delivery for the media buy it just created on "
        r"(?P<account>the buyer's first account|the buy's account|no account it names)$"
    )
)
def when_request_created_buy_delivery_on_account(ctx: dict, account: str) -> None:
    """get_media_buy_delivery for the created buy, with ``account`` naming the stated one or left out."""
    named = {
        "the buyer's first account": lambda: {"account": ctx["first_account"]},
        "the buy's account": lambda: {"account": ctx["env"].buy_account_reference(ctx["created_media_buy_id"])},
        "no account it names": dict,
    }[account]()
    _request_delivery(ctx, media_buy_ids=[ctx["created_media_buy_id"]], **named)


@when(
    parsers.re(
        r"the Buyer Agent requests delivery for every media buy on (?P<account>the buyer's first account|the buy's account)$"
    )
)
def when_request_all_delivery_on_account(ctx: dict, account: str) -> None:
    """No ``media_buy_ids``, and every status, so the buy's own status does not leave it out."""
    from src.core.schemas import MediaBuyStatus

    named = (
        ctx["first_account"]
        if account == "the buyer's first account"
        else ctx["env"].buy_account_reference(ctx["created_media_buy_id"])
    )
    _request_delivery(ctx, account=named, status_filter=[status.value for status in MediaBuyStatus])


@when("the Buyer Agent reads the media buy it just created with get_media_buys, naming no account")
def when_read_created_buy_naming_no_account(ctx: dict) -> None:
    from src.core.schemas._base import GetMediaBuysRequest

    dispatch_request(ctx, req=GetMediaBuysRequest(media_buy_ids=[ctx["created_media_buy_id"]]))


@then(parsers.re(r"get_media_buys reports (?P<which>the media buy it just created|no media buy)$"))
def then_get_media_buys_reports(ctx: dict, which: str) -> None:
    """The wire ``media_buys`` names the created buy, or nothing."""
    reported = [buy.get("media_buy_id") for buy in wire_field(ctx, "media_buys")]
    expected = [ctx["created_media_buy_id"]] if which == "the media buy it just created" else []
    assert reported == expected, f"get_media_buys reported {reported!r}"


def _request_delivery(ctx: dict, **fields: object) -> None:
    from src.core.schemas import GetMediaBuyDeliveryRequest

    dispatch_request(ctx, req=GetMediaBuyDeliveryRequest.model_validate(fields))


@then("the delivery report covers no media buy")
def then_delivery_reports_nothing(ctx: dict) -> None:
    reported = [delivery.get("media_buy_id") for delivery in wire_field(ctx, "media_buy_deliveries")]
    assert reported == [], f"delivery reported {reported!r}"


@then(parsers.parse("the response's errors are exactly {code} for the media buy it just created"))
def then_errors_are_exactly_for_created_buy(ctx: dict, code: str) -> None:
    """The success response's errors[] holds one entry, with *code*, naming the created buy, off the wire."""
    errors = [(e.get("code"), (e.get("details") or {}).get("media_buy_id")) for e in wire_advisory_errors(ctx)]
    assert errors == [(code, ctx["created_media_buy_id"])], f"the response's errors are {errors!r}"


@then(parsers.parse("get_media_buys reports the media buy it just created with its first package at budget {budget:g}"))
def then_created_buy_first_package_budget(ctx: dict, budget: float) -> None:
    """The applied update, read back on the wire: the first package's budget."""
    (held,) = read_back(ctx, "get_media_buys", {"media_buy_ids": [ctx["created_media_buy_id"]]})["media_buys"]
    first = ctx["created_buy"]["packages"][0]["package_id"]
    stored = {package["package_id"]: package["budget"] for package in held["packages"]}
    assert stored[first] == budget, f"package {first!r} holds budget {stored[first]!r}, not {budget!r}"


@then("get_media_buys reports the media buy it just created at the budget and revision it was created with")
def then_created_buy_unchanged(ctx: dict) -> None:
    """The refused update stored nothing: each package's budget and the buy's revision, read back on the wire."""
    created = ctx["created_buy"]
    (held,) = read_back(ctx, "get_media_buys", {"media_buy_ids": [ctx["created_media_buy_id"]]})["media_buys"]
    assert _budgets_and_revision(held) == _budgets_and_revision(created)


def _budgets_and_revision(buy: dict) -> tuple[dict[str, float], int]:
    return {package["package_id"]: package["budget"] for package in buy["packages"]}, buy["revision"]
