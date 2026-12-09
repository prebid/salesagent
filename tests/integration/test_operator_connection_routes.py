"""Operator connection setup and updates through the actual Flask routes and PostgreSQL."""

import pytest

from src.core.database.repositories.adapter_config import read_adapter_config
from tests.factories import AdapterConfigFactory, TenantFactory
from tests.helpers.admin_session import cached_super_admin, member_session_payload, state_flask_session

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.fixture
def operator(test_admin_app):
    client = test_admin_app.test_client()
    email = "operator@example.com"
    state_flask_session(client, {**member_session_payload(email, auth_method=None), **cached_super_admin(email)})
    return client


@pytest.mark.parametrize("adapter", ["gam", "google_ad_manager", "", "mock"])
def test_operator_creation_persists_only_the_selected_connection(operator, adapter):
    response = operator.post(
        "/create_tenant",
        data={
            "name": "Publisher",
            "subdomain": "selected",
            "virtual_host": "selected.adcp.test",
            "ad_server": adapter,
            "gam_network_code": "1234",
            "gam_refresh_token": "saved-token",
        },
    )
    assert response.status_code == 302
    assert response.location.endswith("/tenant/tenant_selected")
    config = read_adapter_config("tenant_selected")
    if not adapter:
        assert config is None
        return
    assert config is not None
    assert config.adapter_type == adapter
    if adapter == "mock":
        assert config.gam_network_code is None and config.gam_refresh_token is None
    else:
        assert config.gam_network_code == "1234" and config.gam_refresh_token == "saved-token"


@pytest.fixture
def saved_connection(bound_factory_session):
    def create(adapter, *, advertised="mock"):
        tenant = TenantFactory(tenant_id="selected", ad_server=advertised)
        AdapterConfigFactory(
            tenant=tenant,
            adapter_type=adapter,
            gam_network_code="old",
            gam_trafficker_id="old-trafficker",
            gam_refresh_token="kept-token",
        )
        bound_factory_session.commit()
        return f"/tenant/{tenant.tenant_id}/settings/adapter"

    return create


@pytest.mark.parametrize("adapter", ["gam", "google_ad_manager"])
def test_operator_json_saves_the_real_connection_and_edit_keeps_oauth(operator, saved_connection, adapter):
    url = saved_connection(adapter)
    # The persisted connection is the selection for an edit that omits an adapter key.
    saved = operator.post(
        url,
        json={
            "gam_network_code": " 421 ",
            "gam_trafficker_id": " 53 ",
            "order_name_template": " order ",
            "line_item_name_template": " line ",
            "gam_manual_approval": True,
            "network_currency": " eur ",
            "secondary_currencies": [" usd ", "gbp", ""],
            "network_timezone": " UTC ",
        },
    )
    assert saved.status_code == 200 and saved.json["success"] is True
    row = read_adapter_config("selected")
    assert row.adapter_type == adapter
    assert (row.gam_network_code, row.gam_trafficker_id, row.gam_refresh_token) == ("421", "53", "kept-token")
    assert (row.gam_order_name_template, row.gam_line_item_name_template) == ("order", "line")
    assert row.gam_manual_approval_required is True
    assert (row.gam_network_currency, row.gam_secondary_currencies, row.gam_network_timezone) == (
        "EUR",
        ["USD", "GBP"],
        "UTC",
    )
    edited = operator.post(url, json={"action": "edit_config"})
    assert edited.status_code == 200 and edited.json["success"] is True
    row = read_adapter_config("selected")
    assert (row.gam_network_code, row.gam_trafficker_id, row.gam_refresh_token) == (None, None, "kept-token")


@pytest.mark.parametrize("adapter", ["gam", "mock"])
def test_operator_form_saves_only_the_explicit_new_adapter(operator, saved_connection, adapter):
    url = saved_connection("mock")
    saved = operator.post(
        url,
        headers={"Accept": "text/html"},
        data={
            "adapter": adapter,
            "gam_network_code": " 999 ",
            "gam_refresh_token": " new-token ",
            "gam_manual_approval": "on",
            "mock_manual_approval": "on",
        },
    )
    assert saved.status_code == 302
    row = read_adapter_config("selected")
    assert row.adapter_type == adapter
    if adapter == "mock":
        assert (row.gam_network_code, row.gam_refresh_token) == ("old", "kept-token")
        assert row.mock_manual_approval_required is True
    else:
        assert (row.gam_network_code, row.gam_refresh_token) == ("999", "new-token")
        assert row.gam_manual_approval_required is True
        assert row.mock_manual_approval_required is False
