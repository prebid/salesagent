"""The runner needs a usable adapter and distinct grants for every kit operator."""

import pytest

from scripts.setup import seed_storyboard_tenant as seeder
from tests.harness._base import BareIntegrationEnv
from tests.storyboard import bundle


@pytest.mark.requires_db
def test_storyboard_tenant_reseed_restores_mock_and_preserves_operators(integration_db, monkeypatch):
    from src.core.database.models import Account, AdapterConfig, AgentAccountAccess

    brand = "acmeoutdoor.example"
    references = ((brand, brand, True), (brand, "agency.example", True), (brand, brand, False))
    # Integration CI runs without the compliance bundle. Supply only its resolved inputs.
    monkeypatch.setattr(bundle, "materialize_bundle", lambda: None)
    monkeypatch.setattr(seeder, "kit_property_domains", lambda: ("outdoormagazine.example",))
    monkeypatch.setattr(seeder, "kit_account_references", lambda: references)
    monkeypatch.setattr(seeder, "kit_declares_sandbox", lambda: True)
    monkeypatch.setattr(seeder, "kit_runner_is_passthrough_only", lambda: True)
    monkeypatch.setattr(seeder, "kit_live_mode_principal", lambda: ("storyboard-live-test-token", brand))

    with BareIntegrationEnv() as env:
        tenant_id = seeder.seed_storyboard_tenant()
        adapter = env.get_one(AdapterConfig, tenant_id=tenant_id)
        assert adapter.adapter_type == "mock"
        assert adapter.config_json["test_behavior"]["max_impressions"] is None
        accounts = env.query(Account, tenant_id=tenant_id)
        assert len(accounts) == len(references) + 1
        grants = {(g.principal_id, g.account_id) for g in env.query(AgentAccountAccess, tenant_id=tenant_id)}
        assert len(grants) == len(accounts) + 1  # the live-mode principal holds just the live account
        session = env.get_session()
        session.delete(adapter)
        session.commit()

        assert seeder.seed_storyboard_tenant() == tenant_id
        assert env.get_one(AdapterConfig, tenant_id=tenant_id).adapter_type == "mock"
        assert env.get_one(AdapterConfig, tenant_id=tenant_id).config_json["test_behavior"]["max_impressions"] is None
        assert {(g.principal_id, g.account_id) for g in env.query(AgentAccountAccess, tenant_id=tenant_id)} == grants
