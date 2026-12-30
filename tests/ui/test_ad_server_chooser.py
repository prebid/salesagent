"""Each ad-server card on the settings page selects the ad server it names (#2523).

The chooser renders one card per registered ad server (``templates/adapters/<id>/chooser_card.html``),
and one click handler selects the clicked card's ``data-ad-server``, which the page renders from
the registry. The page must show each registered ad server's card once, in id order, with only the
seller's own marked current. This clicks every card and reads the id each click posts, so a card
that selects another ad server's id, as one copied for a returning adapter could, fails here. The
ids come from the registry, so a returning adapter's card is checked without editing this test.
"""

import pytest
from playwright.sync_api import Page, Route

from src.adapters import mock
from src.core.adapter_factory import registered_adapter_ids

pytestmark = pytest.mark.ui

ADMIN_EMAIL = "ui-chooser-admin@member.psatest.com"


@pytest.fixture
def seller_on_the_mock(server_seeding, server_tenant):
    """A tenant of its own running the mock ad server, with an admin; the tenant's id."""
    from tests.factories import UserFactory

    with server_seeding():
        tenant = server_tenant("ui_chooser")  # a tenant runs the mock adapter unless told otherwise
        UserFactory(tenant=tenant, email=ADMIN_EMAIL, role="admin")
        return tenant.tenant_id


def test_each_ad_server_card_selects_the_ad_server_it_names(seller_on_the_mock, member_page, base_url):
    page: Page = member_page(ADMIN_EMAIL, seller_on_the_mock)
    posted: list[str] = []

    def answer_without_saving(route: Route) -> None:
        """Record the ad server the click chose, and answer a refusal so nothing is saved or reloaded."""
        posted.append(route.request.post_data_json["adapter"])
        route.fulfill(json={"success": False, "error": "not saved by this test"})

    page.route("**/settings/adapter", answer_without_saving)
    page.on("dialog", lambda dialog: dialog.dismiss())  # the page alerts the refusal
    page.goto(f"{base_url}/tenant/{seller_on_the_mock}/settings")
    page.wait_for_load_state("load")
    page.locator('.settings-nav-item[data-section="adserver"]').click()

    cards = page.locator("#adserver .adapter-cards [data-ad-server]")
    shown = [cards.nth(i).get_attribute("data-ad-server") for i in range(cards.count())]
    assert shown == sorted(registered_adapter_ids()), f"the settings page shows the ad-server cards {shown}"
    marked = page.locator("#adserver .adapter-cards [data-ad-server].current")
    current = [marked.nth(i).get_attribute("data-ad-server") for i in range(marked.count())]
    assert current == [mock.ID], f"the cards marked current are {current}"
    for i in range(len(shown)):
        with page.expect_response("**/settings/adapter"):
            cards.nth(i).click()

    assert posted == shown, f"clicking the cards {shown} selected {posted}"
    assert page.js_errors == [], f"JS errors on the settings page: {page.js_errors}"
