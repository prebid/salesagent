"""Steps for BR-ADMIN-MEDIA-BUY-PAGE: what the operator's media buy page shows (#2647)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from bs4 import BeautifulSoup
from pytest_bdd import given, parsers, then, when

from tests.bdd.steps.domain.admin_accounts import _require_admin_page
from tests.bdd.steps.generic._table import rows as table_rows
from tests.factories.mint import mint_id

if TYPE_CHECKING:
    from tests.harness.admin_accounts import AdminAccountEnv


def _env(ctx: dict) -> AdminAccountEnv:
    return ctx["env"]


def _buy_id(ctx: dict, label: str) -> str:
    """The minted id of the buy the scenario calls *label*: the e2e stack's database outlives a test."""
    return ctx.setdefault("admin_media_buys", {}).setdefault(label, mint_id("mb"))


@given(
    parsers.parse(
        'the buy "{label}" holds package "{package_id}" with a budget of {budget:d}, created with {created:d}'
    )
)
def given_buy_package_budget(ctx: dict, label: str, package_id: str, budget: int, created: int) -> None:
    """Store the row an updated package holds: the budget column at *budget*, package_config at *created*."""
    _env(ctx).seed_media_buy_package(
        _buy_id(ctx, label), package_id, budget=Decimal(budget), created_budget=float(created)
    )


@given(
    parsers.parse(
        'the buy "{label}" is active, and its ad server reports {impressions:d} impressions and {spend:f} spend'
    )
)
def given_active_buy_reporting(ctx: dict, label: str, impressions: int, spend: float) -> None:
    """An active buy whose ad server answers its delivery read with these figures."""
    _env(ctx).seed_active_buy_reporting(_buy_id(ctx, label), impressions=impressions, spend=spend)


@given(
    parsers.parse(
        'the buy "{label}" is active in {currency}, and its ad server reports {impressions:d} impressions,'
        " {spend:f} spend and {clicks:d} clicks"
    )
)
def given_active_buy_reporting_in_currency(
    ctx: dict, label: str, currency: str, impressions: int, spend: float, clicks: int
) -> None:
    """An active buy bought in *currency*, whose ad server answers its delivery read with these figures."""
    _env(ctx).seed_active_buy_reporting(
        _buy_id(ctx, label), impressions=impressions, spend=spend, currency=currency, clicks=clicks
    )


_START_IN_DAYS = {"tomorrow": 1, "next week": 7}


@given(
    parsers.re(
        r'the buy "(?P<label>[^"]+)" is approved, starts (?P<start>tomorrow|next week), and its ad server reports'
        r" (?P<impressions>\d+) impressions and (?P<spend>[\d.]+) spend"
    )
)
def given_approved_buy_not_started(ctx: dict, label: str, start: str, impressions: str, spend: str) -> None:
    """An approved buy before its flight, whose ad server would answer its delivery read with these figures."""
    _env(ctx).seed_approved_buy_starting(
        _buy_id(ctx, label), in_days=_START_IN_DAYS[start], impressions=int(impressions), spend=float(spend)
    )


@given(parsers.parse('the seller deleted the product of the buy "{label}"'))
def given_seller_deleted_buy_product(ctx: dict, label: str) -> None:
    """The seller deletes the product the buy books, through the Admin UI's delete route."""
    _env(ctx).delete_product_of_buy(_buy_id(ctx, label))


@given(parsers.parse('the account of the buy "{label}" is {status}'))
def given_buy_account_status(ctx: dict, label: str, status: str) -> None:
    """The buy is on an account of its principal's in *status* (enums/account-status.json)."""
    _env(ctx).put_buy_on_account(_buy_id(ctx, label), status=status)


@given("the seller's ad server fails every delivery read")
def given_ad_server_fails_delivery(ctx: dict) -> None:
    _env(ctx).fail_ad_server_delivery()


@when(parsers.parse('the operator opens the page of the buy "{label}"'))
def when_operator_opens_buy_page(ctx: dict, label: str) -> None:
    ctx["admin_page"] = _env(ctx).get_media_buy_page(_buy_id(ctx, label))


@then(parsers.parse('the page shows the package "{package_id}" with the budget "{budget}"'))
def then_page_shows_package_budget(ctx: dict, package_id: str, budget: str) -> None:
    """The ``Budget:`` row of the package's card on the rendered page reads *budget*."""
    page = _require_admin_page(ctx)
    assert page.status_code == 200, f"the buy page answered {page.status_code}"
    soup = BeautifulSoup(page.data, "html.parser")
    headers = [s for s in soup.find_all("strong") if s.get_text(strip=True) == f"📦 {package_id}"]
    assert len(headers) == 1, f"the page shows {len(headers)} cards for package {package_id!r}"
    rows = _figure_rows(headers[0].parent.parent)
    assert rows.get("Budget:") == budget, f"package {package_id!r} shows {rows}"


def _delivery_card(ctx: dict) -> Any:
    """The rendered page's Delivery Metrics card."""
    page = _require_admin_page(ctx)
    assert page.status_code == 200, f"the buy page answered {page.status_code}"
    soup = BeautifulSoup(page.data, "html.parser")
    (title,) = [h for h in soup.find_all("h2") if "Delivery Metrics" in h.get_text()]
    return title.find_parent(class_="custom-card")


def _figure_rows(card: Any) -> dict[str, str]:
    """The card's figure rows, label to value, as the page renders them."""
    return {
        row.find(class_="label").get_text(strip=True): row.find(class_="value").get_text(strip=True)
        for row in card.find_all(class_="detail-row")
    }


@then(parsers.parse('the page shows delivery of "{impressions}" impressions and "{spend}" spend'))
def then_page_shows_delivery(ctx: dict, impressions: str, spend: str) -> None:
    """The Delivery Metrics card's ``Impressions:`` and ``Spend:`` rows read the ad server's figures."""
    rows = _figure_rows(_delivery_card(ctx))
    assert (rows.get("Impressions:"), rows.get("Spend:")) == (impressions, spend), f"the card shows {rows}"


@then("the page shows exactly these delivery figures:")
def then_page_shows_delivery_figures(ctx: dict, datatable: list[list[str]]) -> None:
    """The Delivery Metrics card's rows are exactly the table's ``figure`` / ``shown`` pairs, no more."""
    rows = _figure_rows(_delivery_card(ctx))
    expected = {row["figure"]: row["shown"] for row in table_rows(datatable)}
    assert rows == expected, f"the card shows {rows}"


def _codes(card: Any, class_: str) -> list[str]:
    """The error codes the card names under *class_* (``delivery-advisory``, ``delivery-refusal``)."""
    return [p.get("data-error-code") for p in card.find_all(class_=class_)]


def _figures(card: Any) -> list[str]:
    return [row.get_text(strip=True) for row in card.find_all(class_="detail-row")]


@then(parsers.parse("the delivery figures carry the advisory {code}"))
def then_delivery_carries_advisory(ctx: dict, code: str) -> None:
    """The Delivery Metrics card names the delivery read's advisories (``errors[]``): exactly *code*."""
    advisories = _codes(_delivery_card(ctx), "delivery-advisory")
    assert advisories == [code], f"the card names advisories {advisories}"


@then(parsers.parse("the page shows no delivery figures, and names the advisory {code}"))
def then_page_shows_delivery_advisory_only(ctx: dict, code: str) -> None:
    """The Delivery Metrics card carries no figures, and the delivery read's advisory (``errors[]``): exactly *code*."""
    card = _delivery_card(ctx)
    advisories, figures = _codes(card, "delivery-advisory"), _figures(card)
    assert (advisories, figures) == ([code], []), f"the card shows advisories {advisories} and figures {figures}"


@then(parsers.parse("the page shows no delivery figures, and names the refusal {code}"))
def then_page_shows_delivery_refusal(ctx: dict, code: str) -> None:
    """The Delivery Metrics card carries no figures, and the code the seller's factory refused the read with."""
    card = _delivery_card(ctx)
    refusals, figures = _codes(card, "delivery-refusal"), _figures(card)
    assert (refusals, figures) == ([code], []), f"the card shows refusals {refusals} and figures {figures}"


@then("the page shows no delivery figures, and says no delivery is reported yet")
def then_page_shows_no_delivery_yet(ctx: dict) -> None:
    """The Delivery Metrics card carries no figures, advisory or refusal, and one line saying nothing is reported."""
    card = _delivery_card(ctx)
    shown = (
        _figures(card),
        _codes(card, "delivery-advisory"),
        _codes(card, "delivery-refusal"),
        len(card.find_all(class_="delivery-none")),
    )
    assert shown == ([], [], [], 1), f"the card shows figures, advisories, refusals and no-delivery lines {shown}"
