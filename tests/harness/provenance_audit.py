"""Shared sandbox placement, manifest and conformance verifier response for controller tests."""

from typing import Any

from src.compliance_testing.seeding import _CONFORMANCE_VERIFIER
from tests.factories import MediaBuyFactory, MediaPackageFactory, ProductFactory
from tests.factories.account import seed_default_account
from tests.factories.creative_asset import build_assets, manifest_image_spec
from tests.harness._base import IntegrationEnv


def setup_placement(env: IntegrationEnv) -> None:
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


def audit_creative(oversight: str) -> dict[str, Any]:
    return {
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


def verifier_result(oversight: str) -> dict[str, Any]:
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
    return {
        "results": [{"feature_id": "ai_generated", "value": True, "confidence": 0.97}],
        "audit_observations": [observation],
    }
