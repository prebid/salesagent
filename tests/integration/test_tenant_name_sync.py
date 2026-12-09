"""The admin header reads the tenant's current name even when the login session is stale."""

from bs4 import BeautifulSoup
from flask import render_template, session

from src.admin.app import create_app
from src.core.database.repositories.uow import TenantConfigUoW
from tests.factories import TenantFactory


def test_template_header_reads_the_current_tenant_name(bound_factory_session):
    app = create_app()
    tenant = TenantFactory(name="Original Publisher")
    tenant_id = tenant.tenant_id

    with app.test_request_context():
        session.update(tenant_id=tenant_id, tenant_name="Old Login Name")
        assert _rendered_heading() == "Original Publisher Sales Agent Dashboard"
        with TenantConfigUoW(tenant_id) as uow:
            assert uow.tenant_config is not None
            assert uow.tenant_config.update_tenant(name="Renamed Publisher")
        assert _rendered_heading() == "Renamed Publisher Sales Agent Dashboard"


def test_template_header_without_a_tenant(bound_factory_session):
    app = create_app()
    with app.test_request_context():
        assert _rendered_heading() == "Sales Agent Admin"


def _rendered_heading() -> str:
    html = render_template("base.html")
    return BeautifulSoup(html, "html.parser").select_one("h1").get_text(strip=True)
