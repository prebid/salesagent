"""Steps for local-request-account-scope: a request reaches only the buys of the account it names.

The buyer creates a buy on its first account, and a Given then puts that buy on another of the
buyer's accounts, or on none. The later request names the first account unless the scenario says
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


@given("the media buy it just created has no stored account")
def given_created_buy_without_account(ctx: dict) -> None:
    ctx["env"].clear_buy_account(_capture_created_on_first_account(ctx))


@given("the media buy it just created is back on the buyer's first account")
def given_created_buy_back_on_first_account(ctx: dict) -> None:
    ctx["env"].set_buy_account(ctx["created_media_buy_id"], ctx["first_account"]["account_id"])


@given("the buyer also holds a media buy with no stored account")
def given_buyer_holds_buy_without_account(ctx: dict) -> None:
    """The created buy stays on the buyer's first account; a second, live buy of the buyer's is on none."""
    _capture_created_on_first_account(ctx)
    ctx["unaccounted_media_buy_id"] = ctx["env"].seed_buy_without_account()


@given("the request names the account of the media buy it just created")
def given_request_names_created_buys_account(ctx: dict) -> None:
    ctx["account_ref"] = ctx["env"].buy_account_reference(ctx["created_media_buy_id"])


_ACCOUNTS = "the buyer's first account|the buy's account|no account it names"


def _every_status() -> list[str]:
    from src.core.schemas import MediaBuyStatus

    return [status.value for status in MediaBuyStatus]


@when(parsers.re(rf"the Buyer Agent requests delivery for the media buy it just created on (?P<account>{_ACCOUNTS})$"))
def when_request_created_buy_delivery_on_account(ctx: dict, account: str) -> None:
    """get_media_buy_delivery for the created buy, with ``account`` naming the stated one or left out."""
    _request_delivery(ctx, media_buy_ids=[ctx["created_media_buy_id"]], **_account_named(ctx, account))


@when(parsers.re(rf"the Buyer Agent requests delivery for every media buy on (?P<account>{_ACCOUNTS})$"))
def when_request_all_delivery_on_account(ctx: dict, account: str) -> None:
    """No ``media_buy_ids``, and every status, so a buy's own status does not leave it out."""
    _request_delivery(ctx, **_account_named(ctx, account), status_filter=_every_status())


@when(
    parsers.re(
        rf"the Buyer Agent requests the media buy it just created from get_media_buys on (?P<account>{_ACCOUNTS})$"
    )
)
def when_request_created_buy_listing_on_account(ctx: dict, account: str) -> None:
    """get_media_buys for the created buy by id, with ``account`` naming the stated one or left out."""
    _request_listing(ctx, media_buy_ids=[ctx["created_media_buy_id"]], **_account_named(ctx, account))


@when(parsers.re(rf"the Buyer Agent lists every media buy from get_media_buys on (?P<account>{_ACCOUNTS})$"))
def when_request_all_listing_on_account(ctx: dict, account: str) -> None:
    """get_media_buys with no ``media_buy_ids``, and every status, so a buy's own status does not leave it out."""
    _request_listing(ctx, **_account_named(ctx, account), status_filter=_every_status())


def _account_named(ctx: dict, account: str) -> dict:
    """The request's ``account`` field for *account*, one of :data:`_ACCOUNTS`; no field for none."""
    return {
        "the buyer's first account": lambda: {"account": ctx["first_account"]},
        "the buy's account": lambda: {"account": ctx["env"].buy_account_reference(ctx["created_media_buy_id"])},
        "no account it names": dict,
    }[account]()


def _request_delivery(ctx: dict, **fields: object) -> None:
    from src.core.schemas import GetMediaBuyDeliveryRequest

    dispatch_request(ctx, req=GetMediaBuyDeliveryRequest.model_validate(fields))


def _request_listing(ctx: dict, **fields: object) -> None:
    from src.core.schemas import GetMediaBuysRequest

    dispatch_request(ctx, req=GetMediaBuysRequest.model_validate(fields))


@then("the delivery report covers no media buy")
def then_delivery_reports_nothing(ctx: dict) -> None:
    reported = [delivery.get("media_buy_id") for delivery in wire_field(ctx, "media_buy_deliveries")]
    assert reported == [], f"delivery reported {reported!r}"


@then("get_media_buys lists no media buy")
def then_listing_lists_nothing(ctx: dict) -> None:
    listed = [buy.get("media_buy_id") for buy in wire_field(ctx, "media_buys")]
    assert listed == [], f"get_media_buys listed {listed!r}"


@then("get_media_buys lists the media buy it just created, and no other")
def then_listing_lists_created_buy(ctx: dict) -> None:
    listed = [buy.get("media_buy_id") for buy in wire_field(ctx, "media_buys")]
    assert listed == [ctx["created_media_buy_id"]], f"get_media_buys listed {listed!r}"


@then("the response carries no errors")
def then_response_carries_no_errors(ctx: dict) -> None:
    """The success response's errors[] is absent or empty, off the wire."""
    errors = wire_advisory_errors(ctx)
    assert errors == [], f"the response's errors are {errors!r}"


@then(
    parsers.re(
        r"the response's errors are exactly (?P<code>\S+) for the media buy "
        r"(?P<which>it just created|with no stored account)$"
    )
)
def then_errors_are_exactly_for_buy(ctx: dict, code: str, which: str) -> None:
    """The success response's errors[] holds one entry, with *code*, naming the stated buy, off the wire."""
    media_buy_id = ctx["created_media_buy_id"] if which == "it just created" else ctx["unaccounted_media_buy_id"]
    errors = [(e.get("code"), (e.get("details") or {}).get("media_buy_id")) for e in wire_advisory_errors(ctx)]
    assert errors == [(code, media_buy_id)], f"the response's errors are {errors!r}"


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
