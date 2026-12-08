"""The two login pages store ``next`` only when it is a path on this site (#2293).

A login page keeps the page the caller was sent from in ``session["login_next_url"]`` and
the sign-in callback redirects there. A ``next`` that names another site, stored, would
send a freshly signed-in user to it. ``local_path`` decides what is a path on this site
and has its own table of cases (``tests/unit/test_operator_errors.py``); these tests
grade that both routes ask it before they store anything.
"""

from __future__ import annotations

import pytest

from tests.factories import TenantFactory

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

LOGIN_PATHS = ["/login", "/tenant/{tenant_id}/login"]
EXTERNAL_NEXT_URLS = ["https://evil.example/landing", "//evil.example/landing", "/\\evil.example/landing"]


@pytest.mark.parametrize("next_url", EXTERNAL_NEXT_URLS, ids=["absolute-url", "double-slash", "slash-backslash"])
@pytest.mark.parametrize("login_path", LOGIN_PATHS, ids=["login", "tenant-login"])
def test_external_next_url_not_stored_at_login(admin_client, factory_session, login_path, next_url):
    tenant = TenantFactory()

    admin_client.get(login_path.format(tenant_id=tenant.tenant_id), query_string={"next": next_url})

    with admin_client.session_transaction() as session:
        assert "login_next_url" not in session


@pytest.mark.parametrize("login_path", LOGIN_PATHS, ids=["login", "tenant-login"])
def test_local_next_url_is_stored_at_login(admin_client, factory_session, login_path):
    """The control: the same request with a path on this site does store it."""
    tenant = TenantFactory()
    local = f"/tenant/{tenant.tenant_id}/products?page=2"

    admin_client.get(login_path.format(tenant_id=tenant.tenant_id), query_string={"next": local})

    with admin_client.session_transaction() as session:
        assert session["login_next_url"] == local
