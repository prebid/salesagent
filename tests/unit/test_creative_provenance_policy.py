"""Local policy checks must finish before a seller authorizes an evaluation."""

import pytest
from adcp.types.domains.core.provenance import Provenance

from src.core.creative_provenance import _claims, _require_fields, _settings, _verifiers
from src.core.errors.details import EntityRefDetails
from src.core.exceptions import (
    AdCPConfigurationError,
    AdCPProvenanceEmbeddedMissingError,
    AdCPProvenanceSyntheticDepictionMissingError,
    AdCPProvenanceVerifierNotAcceptedError,
)
from tests.factories.product import provenance_policy

URL = "https://verify.example/mcp"
REF = EntityRefDetails(creative_id="creative", product_id="product")


@pytest.mark.parametrize(
    "entry",
    [
        {"agent_url": "not a URI"},
        {"agent_url": "http://verify.example/mcp"},
        {"agent_url": URL, "unknown": "value"},
    ],
)
def test_bad_seller_entry_is_configuration_error(entry):
    with pytest.raises(AdCPConfigurationError):
        _settings(provenance_policy(accepted_verifiers=[entry]))


@pytest.mark.parametrize(
    ("requirement", "error"),
    [
        ("synthetic_depiction", AdCPProvenanceSyntheticDepictionMissingError),
        ("embedded_provenance", AdCPProvenanceEmbeddedMissingError),
    ],
)
def test_asset_override_must_meet_refinements(requirement, error):
    rules, _ = _settings(provenance_policy(provenance_requirements={f"require_{requirement}": True}))
    [(path, claim, _)] = _claims({"assets": {"image_main": {"provenance": {"digital_source_type": "digital_capture"}}}})
    with pytest.raises(error) as caught:
        _require_fields(path, claim, rules, REF)
    assert caught.value.field == f"assets.image_main.provenance.{requirement}"


@pytest.mark.parametrize(
    ("provider", "feature", "expected"),
    [
        ("eXample", "ai_generated", [URL]),
        ("third party", "ai_generated", []),
        ("Example", "other", []),
    ],
)
def test_watermark_routing_depends_on_seller_feature_and_provider(provider, feature, expected):
    _, entries = _settings(
        provenance_policy(accepted_verifiers=[{"agent_url": URL, "providers": ["Example"], "feature_id": feature}])
    )
    watermark = {"media_type": "image", "provider": provider, "verify_agent": {"agent_url": URL}}
    claim = Provenance.model_validate({"watermarks": [watermark]})
    assert list(_verifiers("provenance", claim, entries, REF)) == expected
    watermark["verify_agent"] = {"agent_url": "https://unlisted.example"}
    with pytest.raises(AdCPProvenanceVerifierNotAcceptedError) as caught:
        list(_verifiers("provenance", Provenance.model_validate({"watermarks": [watermark]}), entries, REF))
    assert caught.value.field == "provenance.watermarks[0].verify_agent.agent_url"
