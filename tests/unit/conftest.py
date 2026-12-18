"""
Unit test specific fixtures.

These fixtures are only available to unit tests.
"""

import sys
from unittest.mock import MagicMock, patch

import pytest
import requests

# Prefixes of a test-owned HTTP origin running in this process. A unit test that
# stands one up (``tests.harness._mixins.LocalOriginMixin``) has to reach it for
# real — a canned 200 from the blanket mock below would answer instead of the
# server, and the test would then grade the mock rather than the delivery.
_LOOPBACK_PREFIXES = ("http://127.0.0.1:", "http://localhost:", "http://[::1]:")


@pytest.fixture(autouse=True)
def mock_all_external_dependencies():
    """Automatically mock all external dependencies for unit tests.

    "External" means *off this machine*. Requests to a loopback origin the test
    itself started are passed through untouched.
    """
    # Mock database connections - create a proper context manager mock
    mock_session = MagicMock()
    mock_session.__enter__ = MagicMock(return_value=mock_session)
    mock_session.__exit__ = MagicMock(return_value=None)
    # Configure mock to return None for tenant-specific attributes that would otherwise
    # return MagicMock objects and cause type validation errors (e.g., Pydantic validation)
    # The .first() result is a MagicMock, but these specific attributes are set to None
    mock_first_result = MagicMock()
    mock_first_result.gemini_api_key = None  # Prevents str type validation errors in naming
    mock_first_result.order_name_template = None
    # Every row this blanket mock answers with is the SAME object, so it is also the
    # ``AdapterConfig`` every ``read_adapter_config`` sees. A record's ``adapter_type`` is
    # ``NOT NULL``, and a MagicMock one names no adapter in ``ADAPTER_REGISTRY``, so the
    # record names the mock adapter, as a factory tenant's does (#2523). It serves the tool
    # unit tests (get_products, list_creative_formats, sync_creatives) that reach
    # ``seller_ad_server`` through this mocked session, until #2902 retires them. The setup
    # checklist's reading of the record is graded in integration
    # (test_setup_checklist_service.py), not here.
    mock_first_result.adapter_type = "mock"
    mock_session.scalars.return_value.first.return_value = mock_first_result

    with patch("src.core.database.database_session.get_db_session") as mock_db:
        mock_db.return_value = mock_session

        # Mock external services. This is an egress GUARD, not a test double: it
        # exists so a unit test cannot dial off this machine. Production egress no
        # longer runs through ``requests`` at all — every outbound call goes through
        # src/core/security/outbound_http.py (httpx) behind the SSRF gate — so what
        # this catches now is a stray ``requests.post`` from a test or a third-party
        # library, and a test asserting on it is asserting on nothing production does.
        #
        # Never grade a test against the canned response below. It answers 200 and
        # captures nothing worth asserting on — no URL, no headers, no bytes — so a
        # test leaning on it cannot tell a signed POST from an unsigned one
        # (#1291). A test that needs to control or observe an outbound POST says so
        # at its own site: capture_outbound_webhooks (tests/helpers/webhook_wire)
        # patches over this stub — and over httpx.Client/AsyncClient, which is where
        # the real delivery goes — for the duration of its block, and records the
        # real wire bytes (salesagent-og9k.6).
        real_post = requests.post

        def _post(url, *args, **kwargs):
            if str(url).startswith(_LOOPBACK_PREFIXES):
                return real_post(url, *args, **kwargs)
            canned = MagicMock()
            canned.status_code = 200
            canned.json.return_value = {}
            return canned

        with patch("requests.post", side_effect=_post) as mock_post:
            yield mock_post


@pytest.fixture
def isolated_imports():
    """Provide isolated imports for testing."""
    # Store original modules
    original_modules = sys.modules.copy()

    yield

    # Restore original modules
    sys.modules = original_modules


@pytest.fixture
def mock_time():
    """Mock time for deterministic tests."""
    with patch("time.time") as mock_time:
        mock_time.return_value = 1640995200  # 2022-01-01 00:00:00
        with patch("datetime.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value.isoformat.return_value = "2022-01-01T00:00:00"
            mock_datetime.now.return_value.isoformat.return_value = "2022-01-01T00:00:00"
            yield mock_time


@pytest.fixture
def mock_uuid():
    """Mock UUID generation for deterministic tests."""
    with patch("uuid.uuid4") as mock_uuid:
        mock_uuid.return_value.hex = "1234567890abcdef1234567890abcdef"
        yield mock_uuid


@pytest.fixture
def mock_secrets():
    """Mock secrets generation for deterministic tests."""
    with patch("secrets.token_urlsafe") as mock_token:
        mock_token.return_value = "test_token_123456"
        with patch("secrets.token_hex") as mock_hex:
            mock_hex.return_value = "abcdef123456"
            yield mock_token


@pytest.fixture
def fast_password_hashing():
    """Speed up password hashing for tests."""
    with patch("werkzeug.security.generate_password_hash") as mock_hash:
        mock_hash.side_effect = lambda x: f"hashed_{x}"
        with patch("werkzeug.security.check_password_hash") as mock_check:
            mock_check.side_effect = lambda h, p: h == f"hashed_{p}"
            yield


@pytest.fixture
def make_users_test_client():
    """Factory fixture: context manager yielding (client, mock_session) for users blueprint.

    Establishes a super-admin session so @require_tenant_access() passes without a DB call.
    tenant_id used in routes is "default".

    Usage::

        with make_users_test_client(auth_setup_mode=True) as (client, mock_session):
            response = client.get("/tenant/default/users")
    """
    import os
    from contextlib import contextmanager

    from src.admin.app import create_app

    @contextmanager
    def _factory(
        auth_setup_mode: bool = True,
        oidc_enabled: bool = False,
        auth_config_exists: bool = True,
    ):
        app = create_app({"TESTING": True, "SECRET_KEY": "test-secret", "WTF_CSRF_ENABLED": False})
        client = app.test_client()

        mock_tenant = MagicMock()
        mock_tenant.auth_setup_mode = auth_setup_mode
        mock_tenant.name = "Test Tenant"
        mock_tenant.authorized_domains = []

        mock_auth_config = MagicMock() if auth_config_exists else None
        if auth_config_exists:
            mock_auth_config.oidc_enabled = oidc_enabled

        mock_session = MagicMock()
        # list_users calls scalars().first() twice (tenant, then auth_config) and .all() once
        # enable_setup_mode calls scalars().first() once (tenant)
        mock_session.scalars.return_value.first.side_effect = [mock_tenant, mock_auth_config]
        mock_session.scalars.return_value.all.return_value = []

        with patch("src.admin.blueprints.users.get_db_session") as mock_db:
            mock_db.return_value.__enter__ = MagicMock(return_value=mock_session)
            mock_db.return_value.__exit__ = MagicMock(return_value=False)
            # The session an authenticated super admin carries, from the one definition of
            # it — not hand-written session keys, which authenticate only while whatever
            # minted them is composed into the app.
            from tests.helpers.admin_session import admin_auth_session

            admin_auth_session(client, "default")
            with patch.dict(os.environ, {}):
                yield client, mock_session

    return _factory


@pytest.fixture
def tenant_row(monkeypatch):
    """An unsaved ORM ``Tenant`` row, built the way production reads one.

    ``Tenant.gemini_api_key`` encrypts on write and decrypts on read, so a row carrying the
    legacy column needs an ``ENCRYPTION_KEY``; a per-test Fernet key round-trips through the
    real property rather than stubbing it.
    """
    from cryptography.fernet import Fernet

    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())

    def make(**fields):
        from tests.factories import TenantFactory

        return TenantFactory.build(**{"tenant_id": "t1", **fields})

    return make


@pytest.fixture
def scalars_by_entity():
    """A ``session.scalars`` side effect that answers each query with the row of its entity.

    A unit test that mocks the session used to set ``scalars.return_value.first.return_value``
    to its tenant, which then answered every ``scalars(...)`` query the code made, whatever
    the selected model: a signing-key lookup got the tenant back. This answers a
    ``select(Model)`` with the row of that model passed in, and with nothing for a model it
    was not given (``first()`` is ``None``, ``all()`` is empty), as an empty table would.
    """
    from unittest.mock import MagicMock

    def make(*rows):
        by_entity = {type(row): row for row in rows}

        def scalars(stmt):
            row = by_entity.get(stmt.column_descriptions[0].get("entity"))
            result = MagicMock()
            result.first.return_value = row
            result.all.return_value = [] if row is None else [row]
            return result

        return scalars

    return make
