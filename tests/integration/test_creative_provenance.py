"""AdCP 3.2.7 provenance storyboards with canonical image slots (adcp#9874)."""

from unittest.mock import patch

import pytest

from src.core.database.repositories.uow import CreativeUoW
from src.core.exceptions import (
    AdCPConfigurationError,
    AdCPProvenanceRequiredError,
    AdCPProvenanceVerifierNotAcceptedError,
    AdCPServiceUnavailableError,
    AdCPValidationError,
)
from tests.factories import MediaBuyFactory, MediaPackageFactory, ProductFactory
from tests.factories.creative_asset import build_assets, manifest_image_spec
from tests.factories.product import provenance_policy
from tests.harness import CreativeSyncEnv, Transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

URL = "https://verify.example/mcp"
ASSIGNMENT = {"creative_id": "probe", "package_id": "first"}
POLICY = provenance_policy(accepted_verifiers=[{"agent_url": URL, "feature_id": "ai_generated"}])


def _claim(url: str = URL) -> dict:
    return {"method": "provenance_markers", "provider": "Example", "verify_agent": {"agent_url": url}}


def _image(**fields: object) -> dict:
    return {
        "creative_id": "probe",
        "name": "Outdoor",
        "format_kind": "image",
        "assets": build_assets(manifest_image_spec()),
        "provenance": {"digital_source_type": "digital_capture", "embedded_provenance": [_claim()], **fields},
    }


@pytest.fixture
def dial():
    """Record calls at the verifier transport boundary."""
    with patch("src.core.utils.operator_mcp.call_mcp_tool") as call:
        yield call


@pytest.fixture
def seller(integration_db, request):
    with CreativeSyncEnv() as env:
        tenant, principal = env.setup_default_data(approval_mode="auto-approve")
        options = {}
        if getattr(request, "param", None) == "sandbox":
            options["account_id"] = _sandbox_account(env).account_id
        buy = MediaBuyFactory(tenant=tenant, principal=principal, **options)
        for key in ("first", "second"):
            product = ProductFactory(
                tenant=tenant,
                product_id=key,
                creative_policy=POLICY
                if key == "first"
                else provenance_policy(
                    accepted_verifiers=[{"agent_url": URL}, {"agent_url": "https://VERIFY.example:443/x/../mcp"}]
                ),
                format_options=[
                    {"format_kind": "image", "format_option_id": "mrec", "params": {"width": 300, "height": 250}}
                ],
            )
            MediaPackageFactory(media_buy=buy, package_id=key, package_config={"product_id": product.product_id})
        env._commit_factory_data()
        yield env


@pytest.fixture
def assigned_seller(seller):
    """Use an existing destination so a replacement gets a per-creative decision."""
    previous = _image()
    del previous["provenance"]["embedded_provenance"]
    result = seller.call_impl(creatives=[previous], assignments=[ASSIGNMENT])
    assert result.creatives[0].assigned_to == ["first"]
    return seller


def _stored(seller):
    with CreativeUoW(seller.identity.tenant_id) as uow:
        assert uow.creatives is not None
        row = uow.creatives.get_by_id("probe", seller.identity.principal_id)
        return row.data if row else None


@pytest.mark.parametrize("transport", [Transport.A2A, Transport.REST, Transport.MCP])
def test_off_list_after_trusted_pointer_never_dials(assigned_seller, transport, dial):
    before = _stored(assigned_seller)
    creative = _image(embedded_provenance=[_claim(), _claim("https://unlisted.example/mcp")])
    result = assigned_seller.call_via(transport, creatives=[creative]).payload.creatives[0]
    dial.assert_not_called()
    assert result.action == "failed"
    assert result.errors[0].code == "PROVENANCE_VERIFIER_NOT_ACCEPTED"
    assert result.errors[0].field == "provenance.embedded_provenance[1].verify_agent.agent_url"
    assert _stored(assigned_seller) == before


@pytest.mark.parametrize("transport", [Transport.A2A, Transport.REST, Transport.MCP])
def test_contradiction_is_per_creative_and_audit_safe(assigned_seller, transport, dial):
    before = _stored(assigned_seller)
    dial.return_value.structured_content = {
        "results": [{"feature_id": "ai_generated", "value": True, "confidence": 0.97}],
        "detail_url": "https://private.example/report",
    }
    result = assigned_seller.call_via(
        transport, creatives=[_image(embedded_provenance=[_claim("https://VERIFY.example:443/x/../mcp")])]
    ).payload.creatives[0]
    dial.assert_awaited_once()
    assert dial.await_args.kwargs["agent_url"] == URL
    assert dial.await_args.kwargs["tool"] == "get_creative_features"
    assert result.action == "failed"
    assert result.errors[0].code == "PROVENANCE_CLAIM_CONTRADICTED"
    assert result.errors[0].details == {
        "agent_url": URL,
        "feature_id": "ai_generated",
        "claimed_value": "digital_capture",
        "observed_value": True,
        "confidence": 0.97,
    }
    assert _stored(assigned_seller) == before


@pytest.mark.parametrize("oversight", ["directed", "edited"])
def test_audit_observation_is_nonblocking_and_replaced_with_content(seller, oversight, dial):
    observation = {
        "code": "OVERSIGHT_DISCLOSURE_CARVEOUT_CLAIMED",
        "severity": "audit-worthy",
        "recovery": "informational",
        "field": "creative_manifest.provenance.disclosure.required",
        "message": "Review disclosure",
        "details": {
            "agent_url": URL,
            "feature_id": "ai_generated",
            "claimed_value": {"human_oversight": oversight, "disclosure_required": False},
        },
    }
    dial.return_value.structured_content = {
        "results": [{"feature_id": "ai_generated", "value": True, "confidence": 0.97}],
        "audit_observations": [observation],
    }
    creative = _image(
        digital_source_type="composite_with_trained_algorithmic_media",
        human_oversight=oversight,
        disclosure={"required": False},
    )
    result = seller.call_impl(creatives=[creative], assignments=[ASSIGNMENT]).creatives[0]
    assert result.action == "created", str(result.errors)
    sent = dial.await_args.kwargs["arguments"]["creative_manifest"]
    assert sent["provenance"]["human_oversight"] == oversight
    assert sent["provenance"]["disclosure"]["required"] is False
    assert "image_main" in sent["assets"]
    assert _stored(seller)["audit_observations"] == [observation]
    dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
    updated = seller.call_impl(creatives=[_image()]).creatives[0]
    assert updated.action == "updated"
    assert "audit_observations" not in _stored(seller)


def test_preview_checks_without_buying_verification(assigned_seller, dial):
    before = _stored(assigned_seller)
    preview = assigned_seller.call_impl(creatives=[_image()], dry_run=True)
    assert preview.creatives[0].action == "updated"
    dial.assert_not_called()
    assert _stored(assigned_seller) == before


def test_format_precedes_missing_provenance(seller):
    creative = _image()
    del creative["provenance"]
    creative["assets"] = build_assets(manifest_image_spec("image"))
    result = seller.call_impl(creatives=[creative]).creatives[0]
    assert result.errors[0].code == "CREATIVE_VALIDATION_FAILED_GENERIC"


@pytest.mark.parametrize("restricted_first", [False, True])
def test_mixed_catalog_defers_to_destination(integration_db, restricted_first):
    with CreativeSyncEnv() as env:
        tenant, principal = env.setup_default_data(approval_mode="auto-approve")
        buy = MediaBuyFactory(tenant=tenant, principal=principal)
        for restricted in [restricted_first, not restricted_first]:
            key = "restricted" if restricted else "open"
            product = ProductFactory(
                tenant=tenant,
                product_id=key,
                creative_policy=POLICY if restricted else None,
                format_options=[
                    {"format_kind": "image", "format_option_id": "mrec", "params": {"width": 300, "height": 250}}
                ],
            )
            MediaPackageFactory(media_buy=buy, package_id=key, package_config={"product_id": product.product_id})
        env._commit_factory_data()
        creative = _image()
        with patch("src.core.utils.operator_mcp.call_mcp_tool") as dial:
            dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
            env.call_impl(
                creatives=[creative],
                assignments=[
                    {"creative_id": "probe", "package_id": "restricted"},
                    {"creative_id": "probe", "package_id": "open"},
                ],
            )
            dial.assert_awaited_once()
        creative["creative_id"] = "other"
        del creative["provenance"]
        assert env.call_impl(creatives=[creative]).creatives[0].action == "created"
        with pytest.raises(AdCPProvenanceRequiredError):
            env.call_impl(creatives=[creative], assignments=[{"creative_id": "other", "package_id": "restricted"}])
        result = env.call_impl(creatives=[creative], assignments=[{"creative_id": "other", "package_id": "open"}])
        assert result.creatives[0].assigned_to == ["open"]


def test_malformed_verification_is_not_evidence(assigned_seller, dial):
    before = _stored(assigned_seller)
    dial.return_value.structured_content = {"results": [{}]}
    with pytest.raises(AdCPServiceUnavailableError):
        assigned_seller.call_impl(creatives=[_image()])
    assert _stored(assigned_seller) == before


def test_assigned_creative_cannot_drop_provenance_on_resync(integration_db):
    with CreativeSyncEnv() as env:
        tenant, principal = env.setup_default_data(approval_mode="auto-approve")
        buy = MediaBuyFactory(tenant=tenant, principal=principal)
        open_product = ProductFactory(
            tenant=tenant,
            creative_policy=None,
            format_options=[
                {"format_kind": "image", "format_option_id": "mrec", "params": {"width": 300, "height": 250}}
            ],
        )
        MediaPackageFactory(media_buy=buy, package_id="open", package_config={"product_id": open_product.product_id})
        product = ProductFactory(
            tenant=tenant,
            creative_policy=POLICY,
            format_options=[
                {"format_kind": "image", "format_option_id": "mrec", "params": {"width": 300, "height": 250}}
            ],
        )
        MediaPackageFactory(media_buy=buy, package_id="restricted", package_config={"product_id": product.product_id})
        env._commit_factory_data()
        creative = _image()
        with patch("src.core.utils.operator_mcp.call_mcp_tool") as dial:
            dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
            result = env.call_impl(
                creatives=[creative], assignments=[{"creative_id": "probe", "package_id": "restricted"}]
            )
            assert result.creatives[0].assigned_to == ["restricted"]
            dial.assert_awaited_once()
            assert dial.await_args.kwargs["exact_endpoint"] is True
            result = env.call_impl(creatives=[creative], assignments=[{"creative_id": "probe", "package_id": "open"}])
            assert result.creatives[0].assigned_to == ["open"]
            dial.assert_awaited_once()
        del creative["provenance"]
        result = env.call_impl(creatives=[creative]).creatives[0]
        assert result.errors[0].code == "PROVENANCE_REQUIRED"
        assert _stored(env)["provenance"]["digital_source_type"] == "digital_capture"


def test_asset_pointer_cannot_bypass_manifest_allowlist(assigned_seller, dial):
    creative = _image()
    creative["assets"]["image_main"]["provenance"] = {
        "embedded_provenance": [_claim("https://unknown.example/mcp")],
    }
    result = assigned_seller.call_impl(creatives=[creative]).creatives[0]
    dial.assert_not_called()
    assert result.errors[0].code == "PROVENANCE_VERIFIER_NOT_ACCEPTED"
    assert result.errors[0].field == "assets.image_main.provenance.embedded_provenance[0].verify_agent.agent_url"


def _sandbox_account(env):
    from adcp.types import AccountReferenceById

    from tests.factories.account import seed_default_account

    return AccountReferenceById(
        account_id=seed_default_account(
            env.identity.tenant_id,
            env.identity.principal_id,
            account_id="test_only",
            natural_key=("brand.example", "agency.example", True),
        )
    )


@pytest.mark.parametrize("seller", ["sandbox"], indirect=True)
def test_sandbox_checks_the_allowlist_without_buying_verification(seller, dial):
    from adcp.types import AccountReferenceById

    account = AccountReferenceById(account_id="test_only")
    accepted = seller.call_impl(account=account, creatives=[_image()], assignments=[ASSIGNMENT])
    refused = seller.call_impl(
        account=account,
        creatives=[_image(embedded_provenance=[_claim("https://other.example/mcp")])],
    )
    dial.assert_not_called()
    assert accepted.sandbox and accepted.creatives[0].action == "created"
    assert refused.creatives[0].errors[0].code == "PROVENANCE_VERIFIER_NOT_ACCEPTED"


def test_sandbox_cannot_assign_to_production(seller, dial):
    with pytest.raises(AdCPValidationError):
        seller.call_impl(account=_sandbox_account(seller), creatives=[_image()], assignments=[ASSIGNMENT])
    dial.assert_not_called()
    assert _stored(seller) is None


def test_sandbox_cannot_replace_production_creative(assigned_seller, dial):
    before = _stored(assigned_seller)
    result = assigned_seller.call_impl(account=_sandbox_account(assigned_seller), creatives=[_image()])
    assert result.creatives[0].action == "failed"
    dial.assert_not_called()
    assert _stored(assigned_seller) == before


def test_slot_override_replaces_the_parent_verification_target(assigned_seller, dial):
    creative = _image()
    creative["assets"]["image_main"]["provenance"] = {"digital_source_type": "trained_algorithmic_media"}
    result = assigned_seller.call_impl(creatives=[creative])
    dial.assert_not_called()
    assert result.creatives[0].action == "updated"


def test_parent_evaluation_includes_only_inheriting_array_members():
    from src.core.creative_provenance import _claims

    inherited = {"url": "https://brand.example/original"}
    override = {"provenance": {"digital_source_type": "trained_algorithmic_media"}}
    manifest = {**_image(), "assets": {"images": [override, inherited], "other": override}}
    targets = {path: target["assets"] for path, _, target in _claims(manifest)}
    assert targets["provenance"] == {"images": [inherited]}
    assert targets["assets.images[0].provenance"] == {"images": [override]}


@pytest.mark.parametrize("transport", [Transport.A2A, Transport.REST, Transport.MCP])
def test_uniform_catalog_does_not_authorize_library_verification(seller, transport, dial):
    creative = _image()
    dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
    result = seller.call_via(transport, creatives=[creative]).payload.creatives[0]
    assert result.action == "created"
    dial.assert_not_called()
    assert _stored(seller)["provenance"]["embedded_provenance"] == [_claim()]

    # Assign the stored creative without resubmitting its claim.
    anchor = {**_image(), "creative_id": "anchor"}
    del anchor["provenance"]
    result = seller.call_via(transport, creatives=[anchor], assignments=[ASSIGNMENT])
    dial.assert_awaited_once()
    assert dial.await_args.kwargs["agent_url"] == URL
    assert next(row for row in result.payload.creatives if row.creative_id == "probe").assigned_to == ["first"]


def test_uniform_catalog_allows_missing_provenance_until_assignment(seller):
    creative = _image()
    del creative["provenance"]
    assert seller.call_impl(creatives=[creative]).creatives[0].action == "created"
    with pytest.raises(AdCPProvenanceRequiredError):
        seller.call_impl(creatives=[creative], assignments=[ASSIGNMENT])


def test_shadowed_parent_nomination_still_checked(assigned_seller, dial):
    creative = _image(embedded_provenance=[_claim("https://unlisted.example/mcp")])
    creative["assets"]["image_main"]["provenance"] = {"digital_source_type": "trained_algorithmic_media"}
    before = _stored(assigned_seller)
    result = assigned_seller.call_impl(creatives=[creative]).creatives[0]
    dial.assert_not_called()
    assert result.errors[0].code == "PROVENANCE_VERIFIER_NOT_ACCEPTED"
    assert _stored(assigned_seller) == before


def test_repeat_verification_is_single_attempt_with_stable_key(assigned_seller, dial):
    dial.return_value.structured_content = {
        "results": [{"feature_id": "ai_generated", "value": True, "confidence": 0.97}]
    }
    for _ in range(2):
        result = assigned_seller.call_impl(creatives=[_image()]).creatives[0]
        assert result.errors[0].code == "PROVENANCE_CLAIM_CONTRADICTED"
    first, second = dial.await_args_list
    assert first.kwargs["arguments"]["idempotency_key"] == second.kwargs["arguments"]["idempotency_key"]
    assert first.kwargs["max_attempts"] == second.kwargs["max_attempts"] == 1


def test_unchanged_content_is_not_evaluated_twice(assigned_seller, dial):
    dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
    assert assigned_seller.call_impl(creatives=[_image()]).creatives[0].action == "updated"
    assert assigned_seller.call_impl(creatives=[_image()]).creatives[0].action == "unchanged"
    dial.assert_awaited_once()


def test_preflight_rejects_second_assignment_before_verifying_first(seller, dial):
    other = {**_image(embedded_provenance=[_claim("https://unknown.example/mcp")]), "creative_id": "other"}
    with pytest.raises(AdCPProvenanceVerifierNotAcceptedError) as exc:
        seller.call_impl(
            creatives=[_image(), other], assignments=[ASSIGNMENT, {"creative_id": "other", "package_id": "second"}]
        )
    assert exc.value.details.product_id == "second"
    dial.assert_not_called()
    assert _stored(seller) is None


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "submitted", "task_id": "pending"},
        {"results": []},
        {"results": [{"feature_id": "unrelated", "value": True}]},
        {"errors": [{"code": "UNSUPPORTED_FEATURE", "recovery": "terminal"}]},
    ],
)
def test_unusable_verifier_is_seller_configuration(assigned_seller, dial, answer):
    dial.return_value.structured_content = answer
    with pytest.raises(AdCPConfigurationError):
        assigned_seller.call_impl(creatives=[_image()])
    dial.assert_awaited_once()


def test_verifier_cannot_read_creative(assigned_seller, dial):
    dial.return_value.structured_content = {"errors": [{"code": "CREATIVE_INACCESSIBLE", "recovery": "correctable"}]}
    result = assigned_seller.call_impl(creatives=[_image()]).creatives[0]
    assert result.action == "failed"
    assert result.errors[0].code == "CREATIVE_REJECTED"


@pytest.mark.parametrize("confidence", [None, 0.89, 0.9])
def test_confidence_threshold_despite_unreadable_observation(assigned_seller, dial, confidence):
    result = {"feature_id": "ai_generated", "value": True}
    if confidence is not None:
        result["confidence"] = confidence
    dial.return_value.structured_content = {"results": [result], "audit_observations": [{"unknown": 3}]}
    row = assigned_seller.call_impl(creatives=[_image()]).creatives[0]
    if confidence == 0.9:
        assert row.errors[0].code == "PROVENANCE_CLAIM_CONTRADICTED"
    else:
        assert row.action == "updated"
    assert "audit_observations" not in _stored(assigned_seller)


def test_two_packages_and_duplicate_list_entries_share_one_evaluation(seller, dial):
    dial.return_value.structured_content = {"results": [{"feature_id": "ai_generated", "value": False}]}
    result = seller.call_impl(creatives=[_image()], assignments=[ASSIGNMENT, {**ASSIGNMENT, "package_id": "second"}])
    assert set(result.creatives[0].assigned_to) == {"first", "second"}
    dial.assert_awaited_once()
