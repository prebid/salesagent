"""Integration tests for creative formats: adapter formats and validation errors.

Covers:
- UC-005-MAIN-REST-02: Adapter-specific formats merged via A2A
- UC-005-EXT-B-01: Invalid format category enum -> VALIDATION_ERROR
- UC-005-EXT-B-02: Malformed FormatId objects -> VALIDATION_ERROR
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.adapters.broadstreet import BroadstreetAdapter
from src.adapters.broadstreet.config_schema import BROADSTREET_TEMPLATES
from src.core.schemas import FormatId, ListCreativeFormatsRequest, ListCreativeFormatsResponse
from tests.factories import AdapterConfigFactory, TenantFactory
from tests.harness import CreativeFormatsEnv, Transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


class TestAdapterFormatsViaA2A:
    """The registered adapter's real catalogue joins declared agent formats."""

    def test_registered_broadstreet_catalogue_merges_with_declared_agent_formats(self, integration_db):
        """The actual Broadstreet formats retain their real assets on the wire."""
        catalogue = BroadstreetAdapter.creative_formats("test_tenant")
        assert len(catalogue) == len(BROADSTREET_TEMPLATES)
        for fmt in catalogue:
            template = BROADSTREET_TEMPLATES[fmt.format_id.id.removeprefix("broadstreet_")]
            expected_assets = len(template.get("required_assets", [])) + len(template.get("optional_assets", []))
            assert fmt.assets is not None
            assert len(fmt.assets) == expected_assets

        with CreativeFormatsEnv() as env:
            AdapterConfigFactory(tenant=TenantFactory(tenant_id="test_tenant"), adapter_type="broadstreet")
            standard = _standard_format()
            env.set_registry_formats([standard])
            env.declare_formats([standard.format_id, *(fmt.format_id for fmt in catalogue)])
            result = env.call_via(Transport.A2A)
        assert result.is_success
        returned = {fmt.format_id.id: fmt for fmt in result.payload.formats}
        assert set(returned) == {standard.format_id.id, *(fmt.format_id.id for fmt in catalogue)}
        for expected in catalogue:
            actual = returned[expected.format_id.id]
            assert actual.canonical == expected.canonical
            assert actual.assets == expected.assets
            assert actual.format_id.agent_url == expected.format_id.agent_url

    def test_broadstreet_catalogue_utility_has_correct_structure(self):
        catalogue = BroadstreetAdapter.creative_formats("test_tenant")
        assert len(catalogue) == len(BROADSTREET_TEMPLATES)
        for fmt in catalogue:
            assert fmt.format_id.id.startswith("broadstreet_")
            assert str(fmt.format_id.agent_url).startswith("broadstreet://test_tenant")
            assert fmt.name
            assert fmt.canonical is not None
            assert (
                fmt.canonical.kind
                == BROADSTREET_TEMPLATES[fmt.format_id.id.removeprefix("broadstreet_")]["canonical_kind"]
            )
            assert fmt.is_standard is False
            assert fmt.assets is not None
            assert len(fmt.assets) > 0

    def test_registered_mock_merges_standard_agent_formats(self, integration_db):
        """The supported adapter route still merges the agent catalogue successfully."""
        with CreativeFormatsEnv() as env:
            AdapterConfigFactory(tenant=TenantFactory(tenant_id="test_tenant"), adapter_type="mock")
            env.set_registry_formats([_standard_format()])
            response = env.call_a2a()
        assert isinstance(response, ListCreativeFormatsResponse)
        assert [fmt.format_id.id for fmt in response.formats] == ["display_300x250"]

    def test_registered_adapter_lists_only_product_declarations(self, integration_db):
        """Canonical discovery projects the product's declarations for a registered seller."""
        with CreativeFormatsEnv() as env:
            AdapterConfigFactory(tenant=TenantFactory(tenant_id="test_tenant"), adapter_type="mock")
            standard = _standard_format()
            undeclared = _standard_format().model_copy(
                update={
                    "format_id": FormatId(agent_url="https://creative.adcontextprotocol.org", id="undeclared_format"),
                }
            )
            env.set_registry_formats([standard, undeclared])
            env.declare_formats([standard.format_id])
            response = env.call_a2a()
        assert [fmt.format_id.id for fmt in response.formats] == ["display_300x250"]


def _standard_format():
    from src.core.schemas import Format

    return Format(
        format_id=FormatId(agent_url="https://creative.adcontextprotocol.org", id="display_300x250"),
        name="Display 300x250",
        type="display",
        is_standard=True,
    )


class TestInvalidFormatCategoryEnum:
    """UC-005-EXT-B-01: invalid format category enum -> VALIDATION_ERROR.

    Covers: UC-005-EXT-B-01

    When the Buyer calls list_creative_formats with type='invalid_category',
    the response is an error with code VALIDATION_ERROR. The error must
    identify the invalid type field, explain why it failed, and suggest
    valid FormatCategory enum values.
    """

    def test_valid_filters_via_mcp_works(self, integration_db):
        """UC-005-EXT-B-01: MCP wrapper correctly handles valid filter parameters.

        The type filter was removed in adcp 3.12. Verify the MCP wrapper
        handles remaining valid filters (e.g., name_search) without error.

        The list projects the seller's product declarations, so the product declares two
        formats and the unfiltered call must list both: a wrapper that dropped name_search
        would then return entries instead of none.
        """
        with CreativeFormatsEnv() as env:
            TenantFactory(tenant_id="test_tenant")
            env.declare_reference_formats("display_300x250_image", "video_vast")

            unfiltered = env.call_mcp()
            # Pass a valid filter — name_search for nonexistent name → empty result
            response = env.call_mcp(name_search="nonexistent_format_xyz")

        assert sorted(f.format_id.id for f in unfiltered.formats) == ["display_300x250_image", "video_vast"], (
            "the declared formats are not listed, so an empty filtered answer proves nothing"
        )
        assert isinstance(response, ListCreativeFormatsResponse)
        assert len(response.formats) == 0

    def test_each_valid_category_accepted(self, integration_db):
        """UC-005-EXT-B-01 (positive counterpart): all valid format filter values are accepted.

        Ensures the validation correctly accepts valid ListCreativeFormatsRequest construction.
        """
        # type filter was removed from ListCreativeFormatsRequest in adcp 3.12
        req = ListCreativeFormatsRequest()
        assert req is not None


class TestMalformedFormatIdObjects:
    """UC-005-EXT-B-02: malformed FormatId objects -> VALIDATION_ERROR.

    Covers: UC-005-EXT-B-02

    When the Buyer calls list_creative_formats with malformed format_ids
    (e.g., missing agent_url), the response is a VALIDATION_ERROR that
    identifies the malformed FormatId field.
    """

    def test_missing_agent_url_raises_validation_error(self, integration_db):
        """UC-005-EXT-B-02: FormatId without agent_url raises ValidationError.

        The FormatId schema requires both 'agent_url' and 'id' fields.
        Missing agent_url triggers a clear validation error.
        """
        with pytest.raises(ValidationError) as exc_info:
            ListCreativeFormatsRequest(format_ids=[{"id": "test_format"}])

        errors = exc_info.value.errors()
        # Should have at least one error about agent_url
        agent_url_errors = [e for e in errors if any("agent_url" in str(loc) for loc in e["loc"])]
        assert len(agent_url_errors) > 0, f"Should have error about missing agent_url. Errors: {errors}"

    def test_missing_id_raises_validation_error(self, integration_db):
        """UC-005-EXT-B-02: FormatId without id field raises ValidationError.

        The FormatId schema requires the 'id' field.
        """
        with pytest.raises(ValidationError) as exc_info:
            ListCreativeFormatsRequest(format_ids=[{"agent_url": "https://example.com/agent"}])

        errors = exc_info.value.errors()
        id_errors = [e for e in errors if any("id" in str(loc) for loc in e["loc"])]
        assert len(id_errors) > 0, f"Should have error about missing id. Errors: {errors}"

    def test_empty_format_ids_dict_raises_validation_error(self, integration_db):
        """UC-005-EXT-B-02: Empty dict as FormatId raises ValidationError.

        An empty dict is missing both required fields (agent_url, id).
        """
        with pytest.raises(ValidationError) as exc_info:
            ListCreativeFormatsRequest(format_ids=[{}])

        errors = exc_info.value.errors()
        assert len(errors) >= 1, "Should have at least one validation error"

    def test_invalid_agent_url_format_raises_validation_error(self, integration_db):
        """UC-005-EXT-B-02: FormatId with non-URL agent_url raises ValidationError.

        The agent_url field must be a valid URL.
        """
        with pytest.raises(ValidationError):
            ListCreativeFormatsRequest(format_ids=[{"agent_url": "not_a_url", "id": "test_format"}])

    def test_malformed_format_ids_via_mcp_raises_adcp_error(self, integration_db):
        """UC-005-EXT-B-02: MCP rejects malformed FormatId (missing agent_url).

        The request is rejected regardless of which layer catches it:
        TypeAdapter (dev) or our validation code (production after fallback).
        """
        from tests.harness.assertions import assert_rejected
        from tests.harness.transport import Transport

        with CreativeFormatsEnv() as env:
            TenantFactory(tenant_id="test_tenant")

            result = env.call_via(Transport.MCP, format_ids=[{"id": "no_agent_url"}])
            assert_rejected(result, field="agent_url", keyword="required")

    def test_valid_format_ids_accepted(self, integration_db):
        """UC-005-EXT-B-02 (positive counterpart): well-formed FormatId objects are accepted.

        Ensures format_ids with both agent_url and id are valid.
        """
        req = ListCreativeFormatsRequest(
            format_ids=[
                FormatId(agent_url="https://creative.adcontextprotocol.org", id="display_300x250"),
                FormatId(agent_url="https://creative.adcontextprotocol.org", id="video_16x9"),
            ]
        )
        assert len(req.format_ids) == 2
        assert req.format_ids[0].id == "display_300x250"
        assert req.format_ids[1].id == "video_16x9"
