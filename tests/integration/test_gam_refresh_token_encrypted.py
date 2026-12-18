"""The GAM OAuth refresh token is encrypted at rest.

It is a credential to the publisher's ad server, the same as a service account key. These
cases write it as GAM's settings, as every production path does, and read the settings
document back with SQL to see what the database holds.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, text

from src.adapters import gam
from src.adapters.gam.connection import has_gam_credentials
from src.adapters.gam.settings import OAuth
from src.core.adapter_factory import settings_of
from src.core.database.models import AdapterConfig
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.utils.encryption import Secret, decrypt_api_key

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

TENANT_ID = "gam_token_encrypted"
TOKEN = "1//refresh-token-that-must-not-be-stored-in-plaintext"


@pytest.fixture
def env(integration_db):
    from tests.harness._base import IntegrationEnv

    with IntegrationEnv() as env:
        yield env


def _stored_column(env) -> str | None:
    """GAM's refresh token as the database holds it, in the record's settings document."""
    return (
        env.get_session()
        .execute(
            text("SELECT config_json -> 'auth' ->> 'refresh_token' FROM adapter_config WHERE tenant_id = :tid"),
            {"tid": TENANT_ID},
        )
        .scalar_one()
    )


def _reloaded(env) -> AdapterConfig:
    session = env.get_session()
    session.expire_all()
    return session.scalars(select(AdapterConfig).filter_by(tenant_id=TENANT_ID)).one()


def _stored_token(env) -> str | None:
    """The refresh token GAM's stored settings hold, decrypted."""
    auth = settings_of(gam, _reloaded(env)).auth
    return auth.refresh_token.reveal() if isinstance(auth, OAuth) else None


def _store_token(env, token: str | None) -> None:
    """Write *token* as GAM's credential, as every production writer does: read, change, store."""
    config = _reloaded(env)
    settings = settings_of(gam, config)
    settings.auth = OAuth(refresh_token=Secret.encrypt(token)) if token else None
    AdapterConfigRepository.store_settings(config, settings)
    env.get_session().commit()


def _gam_config(token: str | None) -> AdapterConfig:
    from tests.factories import AdapterConfigFactory, TenantFactory

    tenant = TenantFactory(tenant_id=TENANT_ID)
    auth = OAuth(refresh_token=Secret.encrypt(token)) if token else None
    return AdapterConfigFactory(
        tenant=tenant, adapter_type="google_ad_manager", settings=gam.Settings(network_code="12345678", auth=auth)
    )


def test_the_stored_token_is_ciphertext_and_reads_back_as_the_token(env):
    _gam_config(TOKEN)

    stored = _stored_column(env)
    assert stored is not None
    assert TOKEN not in stored
    assert decrypt_api_key(stored) == TOKEN
    assert _stored_token(env) == TOKEN


def test_replacing_the_token_stores_the_new_one_encrypted(env):
    _gam_config(TOKEN)
    replacement = "1//a-freshly-authorized-refresh-token"

    _store_token(env, replacement)

    stored = _stored_column(env)
    assert replacement not in stored
    assert decrypt_api_key(stored) == replacement
    assert _stored_token(env) == replacement


def test_clearing_the_token_stores_null(env):
    _gam_config(TOKEN)

    _store_token(env, None)

    assert _stored_column(env) is None
    assert _stored_token(env) is None


@pytest.mark.parametrize(("token", "expected"), [(TOKEN, True), (None, False)])
def test_has_gam_credentials_reads_the_stored_token(env, token, expected):
    _gam_config(token)

    assert has_gam_credentials(_reloaded(env)) is expected
