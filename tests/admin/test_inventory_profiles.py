"""Integration tests for the inventory profiles admin blueprint.

Tests profile list, create, edit, and delete via Flask test client.
Requires PostgreSQL (integration_db fixture).
"""

import json

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import delete, select

from src.admin.app import create_app
from src.admin.blueprints import inventory_profiles as inventory_profiles_module
from src.core.database.database_session import get_db_session
from src.core.database.models import InventoryProfile, Tenant
from src.core.operator_errors import InvalidFormInput
from tests.factories import InventoryProfileFactory, TenantFactory
from tests.factories.publisher import authorize_publishers
from tests.harness.admin_client import BROWSER_PAGE_HEADERS
from tests.helpers import concurrent_commit_in_write_window, operator_answer
from tests.utils.database_helpers import add_connection, create_tenant_with_timestamps

app = create_app()

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

_TENANT_ID = "inv_prof_test_tenant"

#: A canonical declaration asserting its v1 projection, as an operator authors one.
IMAGE_DECLARATION = {
    "format_kind": "image",
    "params": {"width": 300, "height": 250},
    "v1_format_ref": [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}],
}


@pytest.fixture
def client():
    """Flask test client with test configuration."""
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["SESSION_COOKIE_PATH"] = "/"
    with app.test_client() as client:
        yield client


@pytest.fixture
def test_tenant(integration_db):
    """Create a test tenant for inventory profile tests."""
    with get_db_session() as session:
        try:
            session.execute(delete(InventoryProfile).where(InventoryProfile.tenant_id == _TENANT_ID))
            session.execute(delete(Tenant).where(Tenant.tenant_id == _TENANT_ID))
            session.commit()
        except Exception:
            session.rollback()

        tenant = create_tenant_with_timestamps(
            tenant_id=_TENANT_ID,
            name="Inventory Profile Test Tenant",
            subdomain="inv-prof-test",
            # The host this tenant is served at; mandatory on every tenant.
            virtual_host="inv-prof-test.real-configured-domain.test",
            is_active=True,
        )
        session.add(tenant)
        add_connection(session, tenant.tenant_id)
        session.commit()

    return _TENANT_ID


_ADD_PATH = f"/tenant/{_TENANT_ID}/inventory-profiles/add"


def _browser_post_from(path: str) -> dict[str, str]:
    """The headers a browser sends posting the form on *path*: it asks for a page, and the refusal goes back there."""
    return {**BROWSER_PAGE_HEADERS, "Referer": f"http://localhost{path}"}


_FROM_THE_ADD_PAGE = _browser_post_from(_ADD_PATH)


def _auth_session(client, tenant_id):
    """Set up authenticated session for test client."""
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["user"] = {"email": "test@example.com", "is_super_admin": True}
        sess["email"] = "test@example.com"
        sess["tenant_id"] = tenant_id
        sess["test_user"] = "test@example.com"
        sess["test_user_role"] = "super_admin"
        sess["test_user_name"] = "Test User"
        sess["test_tenant_id"] = tenant_id


def _create_sample_profile(tenant_id: str, name: str = "Sample Profile", profile_id: str = "sample_profile") -> int:
    """Create a sample inventory profile in the database. Returns the PK id."""
    from datetime import UTC, datetime

    with get_db_session() as session:
        profile = InventoryProfile(
            tenant_id=tenant_id,
            profile_id=profile_id,
            name=name,
            description="A sample profile for testing",
            inventory_config={"ad_units": [], "placements": [], "include_descendants": False},
            format_ids=[{"agent_url": "https://formats.example.com", "id": "display_300x250_image"}],
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        session.add(profile)
        session.commit()
        return profile.id


class TestInventoryProfileList:
    """Test the inventory profiles list page."""

    def test_list_returns_200(self, client, test_tenant):
        """GET /tenant/<tid>/inventory-profiles/ returns 200."""
        _auth_session(client, test_tenant)
        response = client.get(f"/tenant/{test_tenant}/inventory-profiles/")
        assert response.status_code == 200

    def test_list_shows_profile_names(self, client, test_tenant):
        """JSON API list endpoint includes names of existing profiles.

        The /tenant/<tid>/inventory-profiles/ HTML page is client-side rendered
        via JavaScript that fetches /api/list, so profile names never appear in
        the server-rendered HTML. This test verifies the JSON API contract that
        backs the page, not the rendered markup.
        """
        _auth_session(client, test_tenant)
        _create_sample_profile(test_tenant, name="Visible Profile", profile_id="visible_profile")

        response = client.get(f"/tenant/{test_tenant}/inventory-profiles/api/list")
        assert response.status_code == 200
        payload = response.get_json()
        names = [p["name"] for p in payload["profiles"]]
        assert "Visible Profile" in names


class TestInventoryProfileCreate:
    """Test inventory profile creation."""

    def test_create_form_returns_200(self, client, test_tenant):
        """GET /tenant/<tid>/inventory-profiles/add returns 200."""
        _auth_session(client, test_tenant)
        response = client.get(f"/tenant/{test_tenant}/inventory-profiles/add")
        assert response.status_code == 200

    def test_create_profile_with_tags_saves_to_db(self, client, test_tenant, factory_session):
        """POST with valid tag-based config creates a profile."""
        # The tag names the publishers of the tenant's authorized properties (#1845).
        authorize_publishers(factory_session.get(Tenant, test_tenant), "tagged-publisher.psatest.com")
        _auth_session(client, test_tenant)
        response = client.post(
            f"/tenant/{test_tenant}/inventory-profiles/add",
            data={
                "name": "New Tag Profile",
                "profile_id": "new_tag_profile",
                "description": "Created via test",
                "targeted_ad_unit_ids": "[]",
                "targeted_placement_ids": "[]",
                "format_options": json.dumps([IMAGE_DECLARATION]),
                "property_mode": "tags",
                "property_tags": "all_inventory",
            },
            follow_redirects=False,
        )
        # Redirect indicates success (profile saved)
        assert response.status_code in (302, 303)

        with get_db_session() as session:
            profile = session.scalars(
                select(InventoryProfile).where(
                    InventoryProfile.tenant_id == test_tenant,
                    InventoryProfile.profile_id == "new_tag_profile",
                )
            ).first()
        assert profile is not None
        assert profile.name == "New Tag Profile"
        assert profile.format_options == [IMAGE_DECLARATION]
        assert profile.format_ids is None, f"the form authored a legacy arm: {profile.format_ids!r}"

    def test_create_profile_missing_name_redirects_without_creation(self, client, test_tenant):
        """POST without a name, from the add page, goes back to it with the refusal and creates no profile."""
        _auth_session(client, test_tenant)
        response = client.post(
            f"/tenant/{test_tenant}/inventory-profiles/add",
            headers=_FROM_THE_ADD_PAGE,
            data={
                "format_options": json.dumps([IMAGE_DECLARATION]),
                "property_mode": "tags",
                "property_tags": "all_inventory",
            },
            follow_redirects=False,
        )
        # The refusal's text, not the status alone: an unexpected failure goes back too.
        assert operator_answer(client, response) == (
            302,
            _ADD_PATH,
            [("error", InvalidFormInput.MESSAGE), ("error", "Profile name is required")],
        )

        with get_db_session() as session:
            count = len(
                list(session.scalars(select(InventoryProfile).where(InventoryProfile.tenant_id == test_tenant)).all())
            )
        assert count == 0

    @pytest.mark.parametrize(
        "format_fields",
        [
            {"format_options": ""},
            # The legacy picker's payload alone: a profile is not authored from format_ids.
            {
                "formats": json.dumps(
                    [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]
                )
            },
        ],
        ids=["no-declarations", "legacy-formats-only"],
    )
    def test_create_profile_without_declarations_redirects_without_creation(self, client, test_tenant, format_fields):
        """POST without canonical declarations, from the add page, goes back to it with the refusal."""
        _auth_session(client, test_tenant)
        response = client.post(
            f"/tenant/{test_tenant}/inventory-profiles/add",
            headers=_FROM_THE_ADD_PAGE,
            data={
                "name": "No Formats Profile",
                "property_mode": "tags",
                "property_tags": "all_inventory",
                **format_fields,
            },
            follow_redirects=False,
        )
        assert operator_answer(client, response) == (
            302,
            _ADD_PATH,
            [
                ("error", InvalidFormInput.MESSAGE),
                ("error", "At least one canonical format declaration (format_options) is required"),
            ],
        )

        listing = client.get(f"/tenant/{test_tenant}/inventory-profiles/")
        assert listing.status_code == 200
        assert b"No Formats Profile" not in listing.data, "a profile with no declarations was created"


class TestInventoryProfileEditFormats:
    """Authoring declarations on an existing legacy-only profile."""

    def test_authoring_declarations_on_a_legacy_profile_is_saved(self, client, test_tenant, factory_session):
        """The edit form saves the declarations and reads them back.

        What a linked product is then announced from is graded on the wire by
        @T-UC-GET-PRODUCTS-format-options-profile-canonical.
        """
        # The "all_inventory" tag selection names the publishers of the tenant's authorized
        # properties; with none, the save is refused before anything is stored.
        authorize_publishers(factory_session.get(Tenant, test_tenant), "tagged-publisher.psatest.com")
        profile_pk = _create_sample_profile(test_tenant)
        _auth_session(client, test_tenant)
        response = client.post(
            f"/tenant/{test_tenant}/inventory-profiles/{profile_pk}/edit",
            data={
                "name": "Sample Profile",
                "targeted_ad_unit_ids": "[]",
                "targeted_placement_ids": "[]",
                "format_options": json.dumps([IMAGE_DECLARATION]),
                "property_mode": "tags",
                "property_tags": "all_inventory",
            },
            follow_redirects=False,
        )
        assert response.status_code in (302, 303), response.data[:2000]
        factory_session.expire_all()  # the route saved in its own session
        assert factory_session.get(InventoryProfile, profile_pk).format_options == [IMAGE_DECLARATION]

        # The edit form reads the declarations back into the canonical editor: its content,
        # not its placeholder, which is an image declaration too.
        page = client.get(f"/tenant/{test_tenant}/inventory-profiles/{profile_pk}/edit")
        assert page.status_code == 200
        editor = BeautifulSoup(page.data, "html.parser").find("textarea", attrs={"name": "format_options"})
        assert editor is not None and json.loads(editor.get_text()) == [IMAGE_DECLARATION], (
            "the edit form does not show the stored declaration"
        )


class TestInventoryProfileDelete:
    """Test inventory profile deletion."""

    def test_delete_profile_removes_from_db(self, client, test_tenant):
        """POST delete removes the profile from the database."""
        _auth_session(client, test_tenant)
        profile_pk = _create_sample_profile(test_tenant, name="Delete Me Profile", profile_id="delete_me_profile")

        response = client.post(
            f"/tenant/{test_tenant}/inventory-profiles/{profile_pk}/delete",
            follow_redirects=False,
        )
        assert response.status_code in (302, 303)

        with get_db_session() as session:
            profile = session.get(InventoryProfile, profile_pk)
        assert profile is None

    def test_delete_nonexistent_profile_returns_404(self, client, test_tenant):
        """DELETE for a nonexistent profile returns 404."""
        _auth_session(client, test_tenant)
        response = client.delete(
            f"/tenant/{test_tenant}/inventory-profiles/999999/delete",
            follow_redirects=False,
        )
        assert response.status_code == 404


class TestAddInventoryProfileDuplicateId:
    """POST /tenant/<id>/inventory-profiles/add — duplicate profile_id.

    ``uq_inventory_profile`` is the authority, and the loser of the race must be answered
    like any refusal rather than with raw psycopg2 text in the flash, so the grading
    compares the whole answer — status, redirect target and flash — against the winner's.
    The loser runs first so its pre-check is genuinely clean.
    """

    PROFILE_ID = "contested_profile"

    def _form(self):
        return {
            "name": "Contested Profile",
            "profile_id": self.PROFILE_ID,
            "targeted_ad_unit_ids": "[]",
            "targeted_placement_ids": "[]",
            "format_options": json.dumps([IMAGE_DECLARATION]),
            "property_mode": "tags",
            "property_tags": "all_inventory",
        }

    def test_winner_and_loser_get_the_same_answer(self, client, factory_session):
        # A publisher authorizing a property is required to reach the write window at all: the
        # "tags" selection names the publishers whose properties carry the tag, and the
        # add route refuses a selection naming none BEFORE it ever gets to the
        # uq_inventory_profile write this test grades.
        tenant = TenantFactory(virtual_host="contested-profile.real-configured-domain.test")
        authorize_publishers(tenant, "tagged-publisher.psatest.com")
        _auth_session(client, tenant.tenant_id)

        add_path = f"/tenant/{tenant.tenant_id}/inventory-profiles/add"

        def post_add():
            # From the add page, as a browser posts it: the refusal goes back there.
            return client.post(
                add_path, data=self._form(), headers=_browser_post_from(add_path), follow_redirects=False
            )

        def commit_conflicting_row():
            InventoryProfileFactory(tenant=tenant, profile_id=self.PROFILE_ID)

        with concurrent_commit_in_write_window(inventory_profiles_module, commit_conflicting_row):
            loser = operator_answer(client, post_add())

        winner = operator_answer(client, post_add())

        assert winner == (
            302,
            add_path,
            [
                ("error", InvalidFormInput.MESSAGE),
                ("error", f"Inventory profile with ID '{self.PROFILE_ID}' already exists"),
            ],
        )
        assert loser == winner
