"""Catalog receiving checks with real seller collaborators on every transport."""

from __future__ import annotations

from typing import Any

from src.core.format_resolver import fetch_format_spec
from src.core.schemas import Format
from tests.harness.creative_formats import CreativeFormatsEnv
from tests.harness.creative_sync import CreativeSyncEnv
from tests.harness.gam import GAM_CLIENT_PATCH


class CatalogCreativeSyncEnv(CreativeSyncEnv):
    """Reuse sync dispatch, with only the external creative agent supplied by the harness.

    Registry, audit, notifications, adapter construction and persistence remain real.
    The peer owns its request receipts, including when the seller is another process.
    """

    EXTERNAL_PATCHES: dict[str, str] = {}

    def _configure_mocks(self) -> None:
        # This is lookup state for the captured declarations, not a seller substitute.
        self._served_formats: dict[str, Format] = {}

    def catalog_agent_url(self, format_id: str) -> str:
        return self.host_reference_format(format_id)

    def answer_creative_agent(self, tool: str, document: dict[str, Any]) -> None:
        self.serve_hosted_tool(tool, document)

    def creative_agent_requests(self, tool: str) -> list[dict[str, Any]]:
        return self.hosted_agent_calls(tool)


class CatalogCreativeFormatsEnv(CreativeFormatsEnv):
    """Existing compatibility-list dispatch with real registry and audit services."""

    EXTERNAL_PATCHES: dict[str, str] = {}

    def _configure_mocks(self) -> None:
        """No seller collaborator is replaced for the catalog receiving contract."""


class CatalogNoUploadCreativeSyncEnv(CatalogCreativeSyncEnv):
    """The no-upload scenario supplies only Google's external SOAP boundary.

    The live realization restores Google's real client and uses the configured
    network. Report transport is not declared because this consumer runs no report.
    """

    EXTERNAL_PATCHES = {"gam_client": GAM_CLIENT_PATCH["gam_client"]}

    def _configure_mocks(self) -> None:
        super()._configure_mocks()
        self._configure_gam_client()

    def serve_reference_formats(self) -> None:
        """Check the actual deployment registry, without replacing its resolver."""
        required = "display_300x250_image"
        served = fetch_format_spec(self.DEFAULT_AGENT_URL, required)
        assert served is not None, f"the deployment's reference catalog does not serve {required}"
        assert served.format_id.id == required
