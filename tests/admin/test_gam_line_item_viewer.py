"""Admin: the GAM line item viewer renders a line item the orders sync stored.

The routes once fell back to a live GAM lookup that could never run
(salesagent-fp6gt.11.3). A line item that is not stored is refused with
``LineItemNotFound`` (T-ADMIN-REFUSAL-040, -055); the JSON route's stored answer
is graded by T-ADMIN-REFUSAL-065.
"""

from __future__ import annotations

import pytest

from tests.factories import GAMLineItemFactory, TenantFactory
from tests.helpers.admin_session import admin_auth_session

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

_TENANT_ID = "gam_li_viewer_t1"


@pytest.fixture
def stored_line_item(factory_session):
    tenant = TenantFactory(tenant_id=_TENANT_ID, ad_server="google_ad_manager")
    return GAMLineItemFactory(tenant=tenant, line_item_id="987654", name="Stored Line Item")


def test_viewer_renders_a_stored_line_item(admin_client, stored_line_item):
    admin_auth_session(admin_client, _TENANT_ID)

    resp = admin_client.get(f"/tenant/{_TENANT_ID}/gam/line-item/987654")

    body = resp.get_data(as_text=True)
    assert resp.status_code == 200, f"{resp.status_code}\n{body[:500]}"
    # The viewer's header names the line item; error.html carries no such line.
    assert "Line Item ID: 987654" in body


@pytest.mark.parametrize(
    ("rate_currency", "order_currency", "expected"),
    [("EUR", "USD", "EUR"), (None, "CAD", "CAD"), (None, None, None)],
)
def test_viewer_preserves_the_rate_currency(admin_client, factory_session, rate_currency, order_currency, expected):
    from tests.factories import GAMOrderFactory

    tenant = TenantFactory(tenant_id=_TENANT_ID, ad_server="google_ad_manager")
    order = GAMOrderFactory(tenant=tenant, currency_code=order_currency)
    GAMLineItemFactory(
        tenant=tenant,
        order_id=order.order_id,
        line_item_id="987654",
        cost_type="CPC",
        cost_per_unit=0.5,
        stats_clicks=100,
        line_item_metadata={"costPerUnit": {"currencyCode": rate_currency}},
    )
    admin_auth_session(admin_client, _TENANT_ID)
    response = admin_client.get(f"/tenant/{_TENANT_ID}/gam/api/line-item/987654")
    assert response.status_code == 200
    item = response.get_json()["line_item"]
    assert item["currency_code"] == expected
    assert item["estimated_spend"] == 50
