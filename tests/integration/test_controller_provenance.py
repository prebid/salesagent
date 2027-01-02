"""Real sync and controller transactions, with the non-billable verifier at the MCP seam."""

import asyncio
from unittest.mock import patch

import pytest
from adcp.types import AccountReferenceById

from src.compliance_testing import ComplyTestControllerRequest, _comply_test_controller_impl
from tests.harness import CreativeSyncEnv
from tests.harness.provenance_audit import audit_creative, setup_placement, verifier_result

pytestmark = pytest.mark.requires_db
SCENARIO = "query_provenance_audit_observations"


def read(env, account_id):
    req = ComplyTestControllerRequest.model_validate(
        {
            "scenario": SCENARIO,
            "params": {"creative_id": "probe"},
            "account": {"sandbox": True, "account_id": account_id},
        }
    )
    return asyncio.run(_comply_test_controller_impl(req=req, identity=env.identity))


def upload(env, oversight, *, assign=True, preview=False):
    creative = audit_creative(oversight)
    kwargs = {"assignments": [{"creative_id": "probe", "package_id": "placement"}]} if assign else {}
    return env.call_impl(
        account=AccountReferenceById(account_id="first"), creatives=[creative], dry_run=preview, **kwargs
    )


@pytest.mark.parametrize("oversight", ["directed", "edited"])
def test_read_real_sandbox_observation_scoped_to_revision_and_account(integration_db, oversight, monkeypatch):
    from src.compliance_testing.provenance import observe_assignments

    with (
        CreativeSyncEnv(ad_server="mock", account_sandbox=True) as env,
        patch("src.compliance_testing.provenance.call_mcp_tool") as dial,
    ):
        monkeypatch.setattr("src.core.tools.registry.sandbox_assignment_observer", observe_assignments)
        setup_placement(env)
        dial.return_value.is_error = False
        dial.return_value.structured_content = verifier_result(oversight)
        upload(env, oversight, assign=False)
        upload(env, oversight, preview=True)
        dial.assert_not_called()
        assert read(env, "first").error == "NOT_FOUND"
        result = upload(env, oversight)
        assert result.creatives[0].assigned_to == ["placement"], str(result.creatives[0].errors)
        dial.assert_awaited_once()
        sent = dial.await_args.kwargs["arguments"]["creative_manifest"]
        assert sent["provenance"]["human_oversight"] == oversight
        assert "image_main" in sent["assets"]
        assert read(env, "other").error == "NOT_FOUND"
        response = read(env, "first")
        assert response.success, response
        assert response.audit_observations[0].code == "OVERSIGHT_DISCLOSURE_CARVEOUT_CLAIMED"
        assert response.audit_observations[0].details.claimed_value.human_oversight == oversight
        dial.return_value.is_error = False
        dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
        upload(env, "directed" if oversight == "edited" else "edited")
        assert dial.await_count == 2
        updated = read(env, "first")
        assert updated.success, updated
        assert updated.audit_observations == []


def test_verifier_deadline_cancels_stalled_request(monkeypatch):
    from src.compliance_testing import provenance
    from src.core.exceptions import AdCPServiceUnavailableError

    async def stall(**kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(provenance, "_VERIFIER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(provenance, "request_signer_for_tenant", lambda **kwargs: None)
    monkeypatch.setattr(provenance, "call_mcp_tool", stall)
    with pytest.raises(AdCPServiceUnavailableError) as raised:
        asyncio.run(provenance._observe("sandbox", {}))
    assert isinstance(raised.value.__cause__, TimeoutError)
