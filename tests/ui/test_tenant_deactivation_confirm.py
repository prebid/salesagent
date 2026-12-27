import pytest
from playwright.sync_api import Page

from src.core.database.repositories.tenant_lookup import TenantLookupRepository

pytestmark = pytest.mark.ui

ADMIN_EMAIL = "ui-deactivate-admin@member.psatest.com"
TENANT_NAME = """O'Brien "News" & <b>Media</b> \\ Co"""


@pytest.fixture
def tenant_id(server_seeding, server_tenant):
    from tests.factories import AdapterConfigFactory, UserFactory

    with server_seeding():
        tenant = server_tenant("ui_deactivate", name=TENANT_NAME)
        AdapterConfigFactory(tenant=tenant, adapter_type="mock")
        UserFactory(tenant=tenant, email=ADMIN_EMAIL, role="admin")
        return tenant.tenant_id


@pytest.mark.parametrize("accepted", [False, True], ids=["dismissed", "accepted"])
def test_deactivation_follows_the_answer_to_the_dialog(accepted, tenant_id, member_page, base_url, server_seeding):
    page: Page = member_page(ADMIN_EMAIL, tenant_id)
    page.goto(f"{base_url}/tenant/{tenant_id}/settings")
    page.wait_for_load_state("load")
    page.locator('[data-section="danger-zone"]').click()

    deactivate_url = f"{base_url}/tenant/{tenant_id}/deactivate"
    dialogs: list[str] = []
    requests: list[tuple[str, str]] = []

    def answer(dialog):
        dialogs.append(dialog.message)
        if accepted:
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", answer)
    page.on("request", lambda request: requests.append((request.method, request.url)))

    page.locator("#confirm-name").fill(TENANT_NAME)
    submit = page.get_by_role("button", name="Deactivate Sales Agent")
    if accepted:
        with page.expect_response(deactivate_url):
            submit.click()
    else:
        submit.click()
        page.wait_for_load_state("networkidle")

    with server_seeding() as session:
        still_active = TenantLookupRepository(session).find_active_by_id(tenant_id) is not None

    assert still_active is not accepted
    sent = requests.count(("POST", deactivate_url))
    assert sent == (1 if accepted else 0), f"Expected {int(accepted)} deactivate requests, saw {sent}"
    assert len(dialogs) == 1, f"Expected one confirmation dialog, saw {dialogs!r}"
    assert f"Deactivate {TENANT_NAME}?" in dialogs[0]
    assert page.js_errors == [], f"JS errors on the Settings page: {page.js_errors}"
