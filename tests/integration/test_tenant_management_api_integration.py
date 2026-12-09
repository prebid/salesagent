#!/usr/bin/env python3
"""Integration tests for the Tenant Management API - tests with actual database."""

import pytest
from sqlalchemy import delete

from src.admin.tenant_management_api import tenant_management_api
from src.core.database.models import Tenant
from tests.helpers.admin_session import admin_blueprint_app

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


# temp_db fixture removed - using integration_db from conftest instead


@pytest.fixture
def mock_api_key_auth(integration_db):
    """A known-good tenant-management API key, stored the way production stores one.

    The table keeps sha256(key) plus a display prefix, never the key, so this fixture
    stores the digest of a key it alone knows and hands the plaintext to the test. A
    fixture that wrote the plaintext into config_value would authenticate nothing —
    the decorator hashes what the request presents (salesagent-3cs7o.18).

    In production the key is either minted through sync_api/auth_helpers or supplied
    via the TENANT_MANAGEMENT_API_KEY env var.
    """
    from src.core.credentials import hash_token, token_prefix
    from src.core.database.database_session import get_db_session
    from src.core.database.repositories.tenant_management_config import TenantManagementConfigRepository

    test_api_key = "sk-test-integration-key"

    with get_db_session() as session:
        TenantManagementConfigRepository(session).store_api_key(
            "tenant_management_api_key",
            digest=hash_token(test_api_key),
            prefix=token_prefix(test_api_key),
            description="Test API key for integration tests",
        )
        session.commit()

    return test_api_key


@pytest.fixture
def app(integration_db, mock_api_key_auth):
    """Create test Flask app with auth configured."""
    # integration_db ensures database is properly initialized
    # mock_api_key_auth ensures API key exists in database
    return admin_blueprint_app(tenant_management_api)


@pytest.fixture
def client(app):
    """Create test client."""
    return app.test_client()


@pytest.fixture
def test_tenant(integration_db):
    """Create a test tenant."""
    from src.core.database.database_session import get_db_session
    from tests.utils.database_helpers import create_tenant_with_timestamps

    with get_db_session() as session:
        # Create a test tenant
        tenant = create_tenant_with_timestamps(
            tenant_id="test_tenant",
            name="Test Tenant",
            subdomain="test",
            # A tenant declares the host it is served at; the column refuses NULL.
            virtual_host="test-tenant.adcp.test",
            ad_server="mock",
            enable_axe_signals=True,
            auto_approve_format_ids=[],
            human_review_required=False,
            billing_plan="basic",
            is_active=True,
        )
        session.add(tenant)
        session.commit()

    yield tenant

    # Cleanup
    with get_db_session() as session:
        session.execute(delete(Tenant).where(Tenant.tenant_id == "test_tenant"))
        session.commit()


#: A tenant the policy cases create: the required fields and nothing else.
_POLICY_TENANT = {
    "name": "Policy Publisher",
    "subdomain": "policy-publisher",
    "virtual_host": "policy-publisher.adcp.test",
    "ad_server": "mock",
    "creator_email": "ops@policy-publisher.example",
}

#: A complete AdvertisingPolicy, as the API takes and returns it.
_POLICY = {
    "enabled": True,
    "require_manual_review": True,
    "prohibited_advertisers": ["blocked.example"],
    "prohibited_categories": ["gambling"],
    "prohibited_tactics": ["false urgency"],
    "default_prohibited_categories": ["illegal_content"],
    "default_prohibited_tactics": ["impersonation"],
    "description": "No gambling, no blocked.example",
}


def _assert_names_only(body: dict, field: str, named: str) -> None:
    """*body* is the form refusal, every issue is on *field*, and one issue's text names *named*."""
    from src.core.operator_errors import InvalidFormInput

    assert (body["success"], body["error"]) == (False, InvalidFormInput.MESSAGE), body
    assert {issue["field"] for issue in body["issues"]} == {field}, body
    assert any(named in issue["text"] for issue in body["issues"]), body


class TestTenantManagementAPIIntegration:
    """Integration tests for Tenant Management API."""

    def test_init_api_key_endpoint_removed(self, client):
        """Verify the unauthenticated init-api-key endpoint no longer exists."""
        response = client.post("/api/v1/tenant-management/init-api-key")
        assert response.status_code == 404  # Route removed entirely

    def test_health_check(self, client, mock_api_key_auth):
        """Test health check endpoint."""
        response = client.get(
            "/api/v1/tenant-management/health", headers={"X-Tenant-Management-API-Key": mock_api_key_auth}
        )

        assert response.status_code == 200
        assert response.json["status"] == "healthy"

    def test_create_minimal_gam_tenant(self, client, mock_api_key_auth):
        """Test creating a minimal GAM tenant with just refresh token."""
        tenant_data = {
            "name": "Test Sports Publisher",
            "subdomain": "test-sports",
            # Required: a tenant declares the host it is served at, and the API refuses a
            # payload that names none (400) before it reaches anything these cases grade.
            "virtual_host": "test-sports.adcp.test",
            "ad_server": "google_ad_manager",
            "gam_refresh_token": "1//test-refresh-token",
            "creator_email": "test@sports.com",  # Required for access control
        }

        response = client.post(
            "/api/v1/tenant-management/tenants",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json=tenant_data,
        )

        assert response.status_code == 201
        data = response.json

        # Verify response
        assert "tenant_id" in data
        assert data["name"] == "Test Sports Publisher"
        assert data["subdomain"] == "test-sports"
        # "admin_token" is no longer returned: 84a86e019 dropped the tenant admin
        # credential, so the create response carries only the principal token below.
        assert "admin_ui_url" in data
        assert "default_principal_token" in data

        assert data["tenant_id"], "tenant_id should be a non-empty string"

    def test_create_full_gam_tenant(self, client, mock_api_key_auth):
        """Test creating a GAM tenant with all fields."""
        tenant_data = {
            "name": "Test News Publisher",
            "subdomain": "test-news",
            "virtual_host": "test-news.adcp.test",
            "ad_server": "google_ad_manager",
            "gam_refresh_token": "1//test-refresh-token-full",
            "gam_network_code": "123456789",
            "gam_trafficker_id": "trafficker_456",
            "authorized_emails": ["admin@testnews.com"],
            "authorized_domains": ["testnews.com"],
            "billing_plan": "premium",
        }
        # NOTE: gam_company_id removed - advertiser_id is per-principal in platform_mappings

        response = client.post(
            "/api/v1/tenant-management/tenants",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json=tenant_data,
        )

        assert response.status_code == 201
        data = response.json

        # Verify response
        assert data["name"] == "Test News Publisher"
        assert data["subdomain"] == "test-news"

    def test_authorized_lists_persist_through_create_and_update(self, client, mock_api_key_auth):
        """Authorized lists survive the round trip as real arrays.

        Both writers used to pass ``json.dumps(list)`` into the JSONB columns;
        JSONType's bind coerced that string to ``{}``, which the GET endpoint
        masked back to ``[]`` — so the values silently vanished (and on a
        migrated schema, the tenants array CHECK constraints made the write a
        500 instead). The GET assertions below fail against either behavior.
        """
        create_response = client.post(
            "/api/v1/tenant-management/tenants",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json={
                "name": "Test AuthList Publisher",
                "subdomain": "test-authlist",
                "virtual_host": "test-authlist.adcp.test",
                "ad_server": "mock",
                "authorized_emails": ["ops@authlist.com"],
                "authorized_domains": ["authlist.com"],
            },
        )
        assert create_response.status_code == 201
        tenant_id = create_response.json["tenant_id"]

        detail = client.get(
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
        ).json
        assert detail["settings"]["authorized_emails"] == ["ops@authlist.com"]
        assert detail["settings"]["authorized_domains"] == ["authlist.com"]

        update_response = client.put(
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json={
                "authorized_emails": ["ops@authlist.com", "eng@authlist.com"],
                "authorized_domains": ["authlist.com", "eng.authlist.com"],
            },
        )
        assert update_response.status_code == 200

        detail = client.get(
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
        ).json
        assert detail["settings"]["authorized_emails"] == ["ops@authlist.com", "eng@authlist.com"]
        assert detail["settings"]["authorized_domains"] == ["authlist.com", "eng.authlist.com"]

    @pytest.mark.parametrize("domains", [["a',alert(1),'.example"], "authlist.com", [42]])
    def test_an_authorized_domains_list_that_is_not_domain_names_is_a_400(self, client, mock_api_key_auth, domains):
        """The column refuses it at assignment with an OperatorRefusal; the API answers 400 with its message."""
        from src.core.operator_errors import InvalidDomainNameError

        headers = {"X-Tenant-Management-API-Key": mock_api_key_auth}
        create = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={
                "name": "Bad Domains",
                "subdomain": "bad-domains",
                "virtual_host": "bad-domains.adcp.test",
                "ad_server": "mock",
                "authorized_emails": ["ops@authlist.com"],
                "authorized_domains": domains,
            },
        )
        assert create.status_code == 400
        assert create.json == {"success": False, "error": InvalidDomainNameError.MESSAGE}

        created = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={
                "name": "Good Domains",
                "subdomain": "good-domains",
                "virtual_host": "good-domains.adcp.test",
                "ad_server": "mock",
                "authorized_domains": ["authlist.com"],
            },
        )
        assert created.status_code == 201
        tenant_id = created.json["tenant_id"]
        update = client.put(
            f"/api/v1/tenant-management/tenants/{tenant_id}", headers=headers, json={"authorized_domains": domains}
        )
        assert update.status_code == 400
        assert update.json == {"success": False, "error": InvalidDomainNameError.MESSAGE}
        detail = client.get(f"/api/v1/tenant-management/tenants/{tenant_id}", headers=headers).json
        assert detail["settings"]["authorized_domains"] == ["authlist.com"]

    def test_a_policy_sent_on_create_is_returned_and_put_replaces_it(self, client, mock_api_key_auth):
        """POST stores the complete policy it is sent, GET returns it, and PUT replaces it whole."""
        headers = {"X-Tenant-Management-API-Key": mock_api_key_auth}
        created = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={**_POLICY_TENANT, "advertising_policy": _POLICY},
        )
        assert created.status_code == 201, created.json
        url = f"/api/v1/tenant-management/tenants/{created.json['tenant_id']}"
        assert client.get(url, headers=headers).json["settings"]["advertising_policy"] == _POLICY

        replacement = {**_POLICY, "enabled": False, "prohibited_advertisers": [], "description": None}
        assert client.put(url, headers=headers, json={"advertising_policy": replacement}).status_code == 200
        assert client.get(url, headers=headers).json["settings"]["advertising_policy"] == replacement

    def test_an_incomplete_policy_is_a_400_naming_the_field(self, client, mock_api_key_auth):
        """A policy missing a key is refused on POST and on PUT, and PUT leaves the stored one."""
        headers = {"X-Tenant-Management-API-Key": mock_api_key_auth}
        incomplete = {key: value for key, value in _POLICY.items() if key != "require_manual_review"}

        refused = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={**_POLICY_TENANT, "advertising_policy": incomplete},
        )
        assert refused.status_code == 400
        _assert_names_only(refused.json, "advertising_policy", "advertising_policy.require_manual_review")

        created = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={**_POLICY_TENANT, "advertising_policy": _POLICY},
        )
        url = f"/api/v1/tenant-management/tenants/{created.json['tenant_id']}"
        update = client.put(url, headers=headers, json={"advertising_policy": incomplete})
        assert update.status_code == 400
        _assert_names_only(update.json, "advertising_policy", "advertising_policy.require_manual_review")
        assert client.get(url, headers=headers).json["settings"]["advertising_policy"] == _POLICY

    def test_policy_settings_is_a_400_naming_advertising_policy(self, client, mock_api_key_auth):
        """The retired key is refused on POST and on PUT, with advertising_policy named as its replacement."""
        headers = {"X-Tenant-Management-API-Key": mock_api_key_auth}
        refused = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={**_POLICY_TENANT, "policy_settings": {"enabled": True}},
        )
        assert refused.status_code == 400
        _assert_names_only(refused.json, "policy_settings", "advertising_policy")

        created = client.post("/api/v1/tenant-management/tenants", headers=headers, json=_POLICY_TENANT)
        url = f"/api/v1/tenant-management/tenants/{created.json['tenant_id']}"
        update = client.put(url, headers=headers, json={"policy_settings": {"enabled": True}})
        assert update.status_code == 400
        _assert_names_only(update.json, "policy_settings", "advertising_policy")
        assert client.get(url, headers=headers).json["settings"]["advertising_policy"] is None

    def test_duplicate_subdomain_returns_409(self, client, mock_api_key_auth):
        """A subdomain that is already taken answers 409, not 500.

        This route had no pre-check at all: its only duplicate branch matched
        ``"UNIQUE constraint failed: tenants.subdomain"``, which is SQLite
        wording. This project is PostgreSQL-exclusive, so that branch was dead
        and EVERY duplicate subdomain returned ``500 {"error": "Failed to create
        tenant"}`` — race or no race. No race harness here: asserting a race
        against a defect that is not a race would grade nothing.
        """
        tenant_data = {
            "name": "First Claimant",
            "subdomain": "contested-subdomain",
            "virtual_host": "first-claimant.adcp.test",
            "ad_server": "mock",
            "creator_email": "first@example.com",
        }
        headers = {"X-Tenant-Management-API-Key": mock_api_key_auth}

        assert client.post("/api/v1/tenant-management/tenants", headers=headers, json=tenant_data).status_code == 201

        # A DIFFERENT virtual_host on the second claim, deliberately: ix_tenants_virtual_host
        # is UNIQUE too, so reusing the first host would collide on THAT index and this case
        # would grade the wrong constraint. The subdomain must be the only thing contested.
        response = client.post(
            "/api/v1/tenant-management/tenants",
            headers=headers,
            json={
                **tenant_data,
                "name": "Second Claimant",
                "virtual_host": "second-claimant.adcp.test",
                "creator_email": "second@example.com",
            },
        )

        assert response.status_code == 409
        assert response.json == {"error": "Subdomain already exists"}

    def test_list_tenants(self, client, mock_api_key_auth, test_tenant):
        """Test listing all tenants."""
        response = client.get(
            "/api/v1/tenant-management/tenants", headers={"X-Tenant-Management-API-Key": mock_api_key_auth}
        )

        assert response.status_code == 200
        data = response.json

        assert "tenants" in data
        assert "count" in data
        assert isinstance(data["tenants"], list)

        # Should have at least the default tenant plus any we created
        assert data["count"] >= 1

    def test_get_tenant_details(self, client, mock_api_key_auth):
        """Test getting specific tenant details."""
        # First create a tenant
        create_response = client.post(
            "/api/v1/tenant-management/tenants",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json={
                "name": "Test Detail Publisher",
                "subdomain": "test-detail",
                "virtual_host": "test-detail.adcp.test",
                "ad_server": "google_ad_manager",
                "gam_refresh_token": "1//test-detail-token",
                "creator_email": "test@detail.com",
            },
        )

        tenant_id = create_response.json["tenant_id"]

        # Now get the details
        response = client.get(
            f"/api/v1/tenant-management/tenants/{tenant_id}", headers={"X-Tenant-Management-API-Key": mock_api_key_auth}
        )

        assert response.status_code == 200
        data = response.json

        # Verify all expected fields
        assert data["tenant_id"] == tenant_id
        assert data["name"] == "Test Detail Publisher"
        assert data["subdomain"] == "test-detail"
        assert data["ad_server"] == "google_ad_manager"
        assert "settings" in data
        assert "adapter_config" in data
        # Creating a tenant saves no advertising policy: the operator saves one on the Policy page.
        assert data["settings"]["advertising_policy"] is None

        # Verify adapter config
        assert data["adapter_config"]["adapter_type"] == "google_ad_manager"
        assert data["adapter_config"]["has_refresh_token"] is True

    def test_update_tenant(self, client, mock_api_key_auth, test_tenant):
        """Test updating a tenant."""
        # First create a tenant
        create_response = client.post(
            "/api/v1/tenant-management/tenants",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json={
                "name": "Test Update Publisher",
                "subdomain": "test-update",
                "virtual_host": "test-update.adcp.test",
                "ad_server": "google_ad_manager",
                "gam_refresh_token": "1//test-update-token",
                "creator_email": "test@update.com",
            },
        )

        tenant_id = create_response.json["tenant_id"]

        # Update the tenant
        update_data = {
            "billing_plan": "enterprise",
            "adapter_config": {"gam_network_code": "987654321", "gam_trafficker_id": "trafficker_999"},
        }
        # NOTE: gam_company_id removed - advertiser_id is per-principal in platform_mappings
        # NOTE: max_daily_budget removed - moved to currency_limits table

        response = client.put(
            f"/api/v1/tenant-management/tenants/{tenant_id}",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json=update_data,
        )

        assert response.status_code == 200

        # Verify the update
        get_response = client.get(
            f"/api/v1/tenant-management/tenants/{tenant_id}", headers={"X-Tenant-Management-API-Key": mock_api_key_auth}
        )

        updated_data = get_response.json
        assert updated_data["billing_plan"] == "enterprise"
        # max_daily_budget moved to currency_limits table, not in tenant settings anymore
        assert updated_data["adapter_config"]["gam_network_code"] == "987654321"
        assert updated_data["adapter_config"]["gam_trafficker_id"] == "trafficker_999"

    def test_soft_delete_tenant(self, client, mock_api_key_auth, test_tenant):
        """Test soft deleting a tenant."""
        # First create a tenant
        create_response = client.post(
            "/api/v1/tenant-management/tenants",
            headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            json={
                "name": "Test Delete Publisher",
                "subdomain": "test-delete",
                "virtual_host": "test-delete.adcp.test",
                "ad_server": "mock",
                "creator_email": "test@delete.com",
            },
        )

        tenant_id = create_response.json["tenant_id"]

        # Soft delete
        response = client.delete(
            f"/api/v1/tenant-management/tenants/{tenant_id}", headers={"X-Tenant-Management-API-Key": mock_api_key_auth}
        )

        assert response.status_code == 200
        assert "deactivated" in response.json["message"]

        # Verify tenant still exists but is inactive
        get_response = client.get(
            f"/api/v1/tenant-management/tenants/{tenant_id}", headers={"X-Tenant-Management-API-Key": mock_api_key_auth}
        )

        assert get_response.status_code == 200
        assert get_response.json["is_active"] is False


class TestTenantManagementEnvVarAuth:
    """Test env var auth codepath for tenant management API."""

    def test_env_var_auth_succeeds(self, integration_db, monkeypatch):
        """TENANT_MANAGEMENT_API_KEY env var → auth succeeds."""
        monkeypatch.setenv("TENANT_MANAGEMENT_API_KEY", "env-test-key")

        app = admin_blueprint_app(tenant_management_api)

        with app.test_client() as client:
            resp = client.get(
                "/api/v1/tenant-management/health",
                headers={"X-Tenant-Management-API-Key": "env-test-key"},
            )
            assert resp.status_code == 200

    def test_env_var_takes_priority_over_db(self, integration_db, mock_api_key_auth, monkeypatch):
        """When both env var and DB have keys, env var wins."""
        monkeypatch.setenv("TENANT_MANAGEMENT_API_KEY", "env-priority-key")

        app = admin_blueprint_app(tenant_management_api)

        with app.test_client() as client:
            # DB key should be rejected when env var is set
            resp = client.get(
                "/api/v1/tenant-management/health",
                headers={"X-Tenant-Management-API-Key": mock_api_key_auth},
            )
            assert resp.status_code == 401

            # Env var key should succeed
            resp = client.get(
                "/api/v1/tenant-management/health",
                headers={"X-Tenant-Management-API-Key": "env-priority-key"},
            )
            assert resp.status_code == 200


class TestTenantManagementAuthRejection:
    """Test auth rejection cases for tenant management API."""

    def test_missing_header_returns_401(self, app, client):
        """Request without auth header returns 401."""
        resp = client.get("/api/v1/tenant-management/health")
        assert resp.status_code == 401
        assert "Missing API key" in resp.json["error"]

    def test_wrong_key_returns_401(self, app, client, mock_api_key_auth):
        """Request with incorrect key returns 401."""
        resp = client.get(
            "/api/v1/tenant-management/health",
            headers={"X-Tenant-Management-API-Key": "wrong-key"},
        )
        assert resp.status_code == 401
        assert "Invalid API key" in resp.json["error"]

    def test_unconfigured_returns_503(self, integration_db):
        """When no key is configured anywhere, returns 503."""
        app = admin_blueprint_app(tenant_management_api)

        with app.test_client() as client:
            resp = client.get(
                "/api/v1/tenant-management/health",
                headers={"X-Tenant-Management-API-Key": "any-key"},
            )
            assert resp.status_code == 503
            assert "TENANT_MANAGEMENT_API_KEY" in resp.json["error"]


class TestSyncApiAuth:
    """Test auth for sync API using the shared helper."""

    @pytest.fixture
    def sync_app(self, integration_db):
        """Create test Flask app with sync API blueprint."""
        from src.admin.sync_api import sync_api

        return admin_blueprint_app(sync_api)

    def test_env_var_auth_succeeds(self, sync_app, monkeypatch):
        """SYNC_API_KEY env var → auth succeeds (hits real route)."""
        monkeypatch.setenv("SYNC_API_KEY", "sync-test-key")

        with sync_app.test_client() as client:
            resp = client.get(
                "/api/v1/sync/stats",
                headers={"X-API-Key": "sync-test-key"},
            )
            # Auth passed — we get past the decorator. Route may fail on DB
            # but must NOT return 401 (missing/invalid key) or 503 (unconfigured).
            assert resp.status_code not in (401, 403, 503), (
                f"Auth should have succeeded but got {resp.status_code}: {resp.json}"
            )

    def test_missing_header_returns_401(self, sync_app, monkeypatch):
        """Request without X-API-Key header returns 401."""
        monkeypatch.setenv("SYNC_API_KEY", "sync-test-key")

        with sync_app.test_client() as client:
            resp = client.post("/api/v1/sync/trigger/test-tenant")
            assert resp.status_code == 401

    def test_wrong_key_returns_401(self, sync_app, monkeypatch):
        """Request with incorrect key returns 401."""
        monkeypatch.setenv("SYNC_API_KEY", "correct-key")

        with sync_app.test_client() as client:
            resp = client.post(
                "/api/v1/sync/trigger/test-tenant",
                headers={"X-API-Key": "wrong-key"},
            )
            assert resp.status_code == 401

    def test_unconfigured_returns_503(self, sync_app):
        """When no key is configured anywhere, returns 503."""
        with sync_app.test_client() as client:
            resp = client.post(
                "/api/v1/sync/trigger/test-tenant",
                headers={"X-API-Key": "any-key"},
            )
            assert resp.status_code == 503
            assert "SYNC_API_KEY" in resp.json["error"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


@pytest.fixture
def management_tenants(client, mock_api_key_auth):
    """Create configured tenants through the operator's authenticated management endpoint."""
    headers = {"X-Tenant-Management-API-Key": mock_api_key_auth}
    route = "/api/v1/tenant-management/tenants"

    def create(adapter, name, fields):
        response = client.post(
            route,
            headers=headers,
            json={
                "name": name,
                "subdomain": name,
                "virtual_host": f"{name}.adcp.test",
                "ad_server": adapter,
                "creator_email": "ops@example.com",
                **fields,
            },
        )
        assert response.status_code == 201, response.json
        return response.json["tenant_id"]

    return create, headers, route


@pytest.mark.parametrize(
    ("adapter", "platform", "identifier", "config_key", "secret", "presence"),
    [
        (
            "google_ad_manager",
            "google_ad_manager",
            "gam_network_code",
            "network_code",
            "gam_refresh_token",
            "has_refresh_token",
        ),
        ("gam", "google_ad_manager", "gam_network_code", "network_code", "gam_refresh_token", "has_refresh_token"),
        ("kevel", "kevel", "kevel_network_id", "network_id", "kevel_api_key", "has_api_key"),
        ("triton", "triton", "triton_station_id", "station_id", "triton_api_key", "has_api_key"),
        ("triton_digital", "triton", "triton_station_id", "station_id", "triton_api_key", "has_api_key"),
    ],
)
def test_managed_connection_roundtrip(
    management_tenants, client, adapter, platform, identifier, config_key, secret, presence
):
    """Create/update/read use the selected connection and preserve absent fields and tenant isolation."""
    from src.admin.utils.helpers import get_tenant_config_from_db
    from src.core.database.repositories.uow import PrincipalUoW

    create, headers, route = management_tenants
    fields = {identifier: "3100", secret: "first-secret"}
    review = {
        "kevel": "kevel_manual_approval_required",
        "google_ad_manager": "gam_manual_approval_required",
    }.get(platform)
    if review:
        fields[review] = True
    if platform == "google_ad_manager":
        fields["gam_trafficker_id"] = "900"
    first = create(adapter, "field-roundtrip", fields)
    other = create(adapter, "field-neighbor", {identifier: "4200"})

    def read(tenant_id):
        response = client.get(f"{route}/{tenant_id}", headers=headers)
        assert response.status_code == 200
        config = response.json["adapter_config"]
        assert config.pop("created_at")
        return config

    expected = {"adapter_type": adapter, **fields, presence: True}
    del expected[secret]
    assert read(first) == expected
    # The internal settings projection has its historic, unprefixed field names.
    legacy = {"enabled": True, config_key: "3100"}
    if review:
        legacy["manual_approval_required"] = True
    if platform == "google_ad_manager":
        legacy["trafficker_id"] = "900"
    else:
        legacy["api_key"] = "first-secret"
    assert get_tenant_config_from_db(first)["adapters"] == {adapter: legacy}
    with PrincipalUoW(first) as uow:
        (principal,) = uow.principals.list_all()
        assert principal.platform_mappings[platform] == {"advertiser_id": "placeholder"}

    neighbor = read(other)
    assert neighbor[identifier] == "4200" and neighbor[presence] is False
    if review:
        assert neighbor[review] is False
    changed = client.put(f"{route}/{first}", headers=headers, json={"adapter_config": {identifier: "3101"}})
    assert changed.status_code == 200
    assert read(first) == {**expected, identifier: "3101"}
    cleared = client.put(f"{route}/{first}", headers=headers, json={"adapter_config": {secret: None}})
    assert cleared.status_code == 200
    assert read(first) == {**expected, identifier: "3101", presence: False}
    assert read(other) == neighbor


@pytest.mark.parametrize("adapter", ["mock", "broadstreet"])
def test_managed_connection_without_operator_fields(management_tenants, client, adapter):
    from src.admin.utils.helpers import get_tenant_config_from_db
    from src.core.database.repositories.uow import PrincipalUoW

    create, headers, route = management_tenants
    tenant_id = create(adapter, "fieldless", {"kevel_api_key": "unrelated"})
    resource = f"{route}/{tenant_id}"
    updated = client.put(resource, headers=headers, json={"adapter_config": {"gam_network_code": "other"}})
    assert updated.status_code == 200
    configuration = client.get(resource, headers=headers).json["adapter_config"]
    assert configuration.pop("created_at")
    assert configuration == {"adapter_type": adapter}
    assert get_tenant_config_from_db(tenant_id)["adapters"] == {adapter: {"enabled": True}}
    with PrincipalUoW(tenant_id) as uow:
        (principal,) = uow.principals.list_all()
        assert principal.platform_mappings["mock"] == {"advertiser_id": "default"}
