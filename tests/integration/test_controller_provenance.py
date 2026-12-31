"""Real sync and controller transactions, with the non-billable verifier at the MCP seam."""

import asyncio
from unittest.mock import patch

import pytest
from adcp.types import AccountReferenceById

from src.compliance_testing import ComplyTestControllerRequest, _comply_test_controller_impl
from src.compliance_testing.seeding import _CONFORMANCE_VERIFIER
from tests.factories import MediaBuyFactory, MediaPackageFactory, ProductFactory
from tests.factories.account import seed_default_account
from tests.factories.creative_asset import build_assets, manifest_image_spec
from tests.harness import CreativeSyncEnv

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


def setup(env):
    tenant, principal = env.setup_default_data(approval_mode="auto-approve", account_sandbox=True)
    for key in ("first", "other"):
        seed_default_account(
            env.identity.tenant_id,
            env.identity.principal_id,
            account_id=key,
            natural_key=(f"{key}.example", "agency.example", True),
        )
    buy = MediaBuyFactory(tenant=tenant, principal=principal, account_id="first")
    product = ProductFactory(
        tenant=tenant,
        product_id="audit",
        seed_fixture={},
        seed_principal_id=env.identity.principal_id,
        seed_account_id="first",
        creative_policy={
            "co_branding": "none",
            "landing_page": "any",
            "templates_available": False,
            "provenance_required": True,
            "accepted_verifiers": [
                {"agent_url": _CONFORMANCE_VERIFIER, "feature_id": "ai_generated", "providers": ["Encypher"]}
            ],
        },
        format_options=[{"format_kind": "image", "format_option_id": "mrec", "params": {"width": 300, "height": 250}}],
    )
    MediaPackageFactory(media_buy=buy, package_id="placement", package_config={"product_id": product.product_id})
    env._commit_factory_data()


def upload(env, oversight, *, assign=True, preview=False):
    creative = {
        "creative_id": "probe",
        "name": "Outdoor",
        "format_kind": "image",
        "assets": build_assets(manifest_image_spec()),
        "provenance": {
            "digital_source_type": "composite_with_trained_algorithmic_media",
            "human_oversight": oversight,
            "disclosure": {"required": False},
            "embedded_provenance": [
                {
                    "method": "provenance_markers",
                    "provider": "Encypher",
                    "verify_agent": {"agent_url": _CONFORMANCE_VERIFIER},
                }
            ],
        },
    }
    kwargs = {"assignments": [{"creative_id": "probe", "package_id": "placement"}]} if assign else {}
    return env.call_impl(
        account=AccountReferenceById(account_id="first"), creatives=[creative], dry_run=preview, **kwargs
    )


@pytest.mark.parametrize("oversight", ["directed", "edited"])
def test_read_real_sandbox_observation_scoped_to_revision_and_account(integration_db, oversight, monkeypatch):
    from src.compliance_testing.provenance import observe_assignments

    observation = {
        "code": "OVERSIGHT_DISCLOSURE_CARVEOUT_CLAIMED",
        "severity": "audit-worthy",
        "recovery": "informational",
        "field": "creative_manifest.provenance.disclosure.required",
        "message": "Review disclosure",
        "details": {
            "agent_url": _CONFORMANCE_VERIFIER,
            "feature_id": "ai_generated",
            "claimed_value": {"human_oversight": oversight, "disclosure_required": False},
        },
    }
    with (
        CreativeSyncEnv(ad_server="mock", account_sandbox=True) as env,
        patch("src.compliance_testing.provenance.call_mcp_tool") as dial,
    ):
        monkeypatch.setattr("src.core.tools.registry.sandbox_assignment_observer", observe_assignments)
        setup(env)
        dial.return_value.is_error = False
        dial.return_value.structured_content = {
            "results": [{"feature_id": "ai_generated", "value": True, "confidence": 0.97}],
            "audit_observations": [observation],
        }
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
