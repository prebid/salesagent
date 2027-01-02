"""The format metrics job aggregates every configured tenant whose ad server reports format delivery,
one on a GAM service account too (#2728 review).

The job's tenant query once required a stored OAuth refresh token, so a tenant on a
service account was never listed: the job skipped it and reported nothing. It now asks each
tenant's adapter whether it is configured (``Settings.is_configured``) and whether it reports
format delivery (``capabilities.supports_format_delivery_reporting``).

This runs the cron entry point, ``scripts/ops/aggregate_format_metrics.py``, for a tenant
whose only credential is a service account. The account's token endpoint is a local
origin that records the token request and refuses it (as ``T-ADMIN-REFUSAL-066`` does), so
the job reaches GAM as that account, fails there, and counts the tenant as failed.
"""

from __future__ import annotations

import logging
import runpy
import sys
from pathlib import Path

import pytest

from src.adapters import gam
from src.adapters.gam.settings import ServiceAccount
from src.core.adapter_factory import edited_settings
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.utils.encryption import Secret
from tests.helpers.gam_credentials import (
    encrypted_with_another_key,
    service_account_email,
    service_account_json,
    token_request_issuer,
)
from tests.helpers.local_http_origin import run_local_origin

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "aggregate_format_metrics.py"
PROJECT_ID = "metrics-job-project"


@pytest.fixture
def token_endpoint():
    """A local token endpoint that refuses every token request, as Google refuses an assertion it does not accept."""
    with run_local_origin() as origin:
        origin.respond_with(400, body=b'{"error": "invalid_grant"}')
        yield origin


def _onboard_service_account_tenant(session, tenant_id: str, token_endpoint) -> None:
    """An active GAM tenant whose only stored credential is a service account naming *token_endpoint*."""
    from tests.factories import TenantFactory
    from tests.utils.tenant_setup import onboard_gam

    onboard_gam(TenantFactory(tenant_id=tenant_id, is_active=True), trafficker_id="metrics_trafficker")
    with edited_settings(AdapterConfigRepository(session, tenant_id), gam) as settings:
        settings.auth = ServiceAccount.for_key(
            service_account_json(project_id=PROJECT_ID, token_uri=f"{token_endpoint.base_url}/token")
        )


@pytest.fixture
def service_account_tenant(factory_session, token_endpoint):
    _onboard_service_account_tenant(factory_session, "metrics_sa_tenant", token_endpoint)
    factory_session.commit()


@pytest.fixture
def tenant_with_an_unreadable_key(factory_session, token_endpoint):
    """A service-account tenant whose stored key this deployment cannot decrypt, as after a key rotation."""
    _onboard_service_account_tenant(factory_session, "metrics_unreadable_tenant", token_endpoint)
    with edited_settings(AdapterConfigRepository(factory_session, "metrics_unreadable_tenant"), gam) as settings:
        settings.auth = ServiceAccount(key_json=Secret(encrypted_with_another_key("{}")))
    factory_session.commit()


def _run_the_job(monkeypatch) -> int:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    return exited.value.code


def test_the_job_aggregates_a_tenant_on_a_service_account(service_account_tenant, token_endpoint, monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        exit_code = _run_the_job(monkeypatch)

    # The tenant is counted, and fails because its token endpoint refuses the account.
    assert exit_code == 1, caplog.text
    assert "0 successful, 1 failed out of 1 tenants" in caplog.text, caplog.text
    # It failed asking for a token AS the service account.
    assert token_endpoint.requests, "No token request reached the service account's token endpoint"
    assert token_request_issuer(token_endpoint.requests[0].body) == service_account_email(PROJECT_ID)


def test_a_key_the_job_cannot_decrypt_fails_only_its_own_tenant(
    service_account_tenant, tenant_with_an_unreadable_key, token_endpoint, monkeypatch, caplog
):
    """Listing the tenants reads no key, so an unreadable one is that tenant's failure, not the job's (#2728 review)."""
    with caplog.at_level(logging.INFO):
        exit_code = _run_the_job(monkeypatch)

    assert exit_code == 1, caplog.text
    assert "0 successful, 2 failed out of 2 tenants" in caplog.text, caplog.text
    # The readable tenant was still processed: the job asked for its token as its account
    # (the client retries a refused token request, so it may ask more than once).
    assert token_endpoint.requests, "The readable tenant never reached its token endpoint"
    assert {token_request_issuer(r.body) for r in token_endpoint.requests} == {service_account_email(PROJECT_ID)}


@pytest.fixture
def tenant_with_an_unknown_ad_server(factory_session):
    """An active seller whose record names an ad server the registry doesn't hold."""
    from tests.factories import AdapterConfigFactory, TenantFactory

    tenant = TenantFactory(tenant_id="metrics_unknown_tenant", is_active=True)
    AdapterConfigFactory(tenant=tenant, adapter_type="__no_such_ad_server__")
    factory_session.commit()


def test_a_seller_whose_ad_server_is_unknown_is_refused_and_the_next_is_still_processed(
    service_account_tenant, tenant_with_an_unknown_ad_server, token_endpoint, monkeypatch, caplog
):
    """A seller the factory refuses is recorded with its code; the job goes on (owner ruling 2026-12-20)."""
    with caplog.at_level(logging.INFO):
        exit_code = _run_the_job(monkeypatch)

    assert exit_code == 1, caplog.text
    assert "0 successful, 2 failed out of 2 tenants" in caplog.text, caplog.text
    refused = [r.getMessage() for r in caplog.records if "metrics_unknown_tenant" in r.getMessage()]
    assert any("refused" in line and "AdServerNotAvailable" in line for line in refused), refused
    # The next seller was still processed: the job asked for its token as its account.
    assert {token_request_issuer(r.body) for r in token_endpoint.requests} == {service_account_email(PROJECT_ID)}
