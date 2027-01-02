"""A product a media buy books is not deleted, whatever the buy's status (#2964).

A buy reaches its ad server through the products its packages book, so a deleted product left
the buy unable to update, report or hold a creative. Each package's product is a foreign key into
``products`` with ON DELETE RESTRICT (``fk_media_packages_product``), and ``products.delete_product``
refuses first, as ``ProductBooked``, naming a buy that books it. A finished buy keeps reporting
its delivery, so it books its product as a live one does. Such a product is retired by archiving
it (``products.archive_product``): buyers stop seeing and booking it, and the buy keeps working.
"""

from __future__ import annotations

import pytest

from src.admin.app import create_app
from src.admin.blueprints.products import ARCHIVE_INSTEAD, ProductBooked
from src.core.database.models import Product
from tests.helpers.admin_session import admin_auth_session
from tests.helpers.media_buy_approval import seed_pending_buy

app = create_app()

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.mark.parametrize(
    ("status", "starts_in_days"),
    [
        ("scheduled", 7),  # pre-window: agreed to run, has not started
        ("active", -1),  # in-window: currently delivering
        ("paused", -1),  # in-window, halted, resumable
        ("completed", -60),  # finished: still reports its delivery
        ("canceled", -60),  # finished early: still reports what it delivered
    ],
)
def test_a_product_a_buy_books_is_not_deleted(client, factory_session, status, starts_in_days):
    """Every status refuses the delete, names the buy, and leaves the product in the catalog."""
    seeded = seed_pending_buy(starts_in_days=starts_in_days, status=status)
    product_id = seeded.media_buy.raw_request["packages"][0]["product_id"]
    admin_auth_session(client, seeded.tenant_id)

    response = client.delete(f"/tenant/{seeded.tenant_id}/products/{product_id}/delete")

    assert response.status_code == ProductBooked.STATUS, f"a {status!r} buy books it; got {response.status_code}"
    body = response.get_json()
    assert body["error"] == ProductBooked.MESSAGE
    assert body["details"] == [f"Media buy {seeded.media_buy_id} books this product", ARCHIVE_INSTEAD]
    factory_session.expire_all()  # the route read and refused in its own session
    assert factory_session.get(Product, (seeded.tenant_id, product_id)) is not None


def test_a_booked_product_is_archived_instead(client, factory_session):
    """The archive route retires the product a buy books: it stays in the catalog, archived (#2483)."""
    seeded = seed_pending_buy(starts_in_days=-1, status="active")
    product_id = seeded.media_buy.raw_request["packages"][0]["product_id"]
    admin_auth_session(client, seeded.tenant_id)

    response = client.post(
        f"/tenant/{seeded.tenant_id}/products/{product_id}/archive", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 200, response.data
    factory_session.expire_all()  # the route archived in its own session
    product = factory_session.get(Product, (seeded.tenant_id, product_id))
    assert product is not None and product.archived_at is not None, "the product must stay, archived"
