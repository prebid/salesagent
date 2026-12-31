"""``seed_creative_format``: a format the targeted sandbox account's ``list_creative_formats`` lists.

Spec: AdCP ``comply-test-controller.mdx`` at the pinned version ("The seller MUST expose the
seeded format_id in list_creative_formats responses"); graded by
``pagination-integrity-creative-formats.yaml``. The format is held in
:data:`src.compliance_testing.sandbox_directives.SANDBOX_DIRECTIVES` for the account, never in the tenant's
catalogue, so no other account and no live caller ever lists it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from adcp.server import TestControllerError

from src.compliance_testing.sandbox_directives import SANDBOX_DIRECTIVES
from src.compliance_testing.scenarios._base import ScenarioBase, required
from src.compliance_testing.seeding import refuse_divergence, validate_fixture
from src.core.creative_agent_registry import get_creative_agent_registry
from src.core.resolved_identity import PublicIdentity
from src.core.schemas import Format
from src.core.tools.creative_formats import catalogue_lists_format, declared_formats, make_format_listing

if TYPE_CHECKING:
    from adcp.server.base import ToolContext


def _seeded_format(format_id: str, fixture: Mapping[str, Any]) -> Format:
    """The pinned Format *fixture* describes, under *format_id* on this deployment's creative agent.

    Only the fields the pinned Format declares are read: a fixture may carry more (the
    storyboard's ``type`` predates the pin), and the format is identified by the
    ``format_id`` param, not by anything in the fixture.
    """
    declared = {name: value for name, value in fixture.items() if name in Format.model_fields and name != "format_id"}
    agent_url = get_creative_agent_registry().DEFAULT_AGENT.agent_url
    with validate_fixture("seed_creative_format"):
        return Format.model_validate({**declared, "format_id": {"agent_url": agent_url, "id": format_id}})


def _seeded_formats(identity: PublicIdentity) -> list[Format]:
    return SANDBOX_DIRECTIVES.seeded_creative_formats(identity)


controller_list_formats_impl = make_format_listing(_seeded_formats)


class CreativeFormatScenarios(ScenarioBase):
    async def seed_creative_format(
        self,
        fixture: dict[str, Any] | None = None,
        format_id: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> dict[str, Any]:
        identity = self._writable("seed_creative_format")
        seeded_id = required(format_id, "format_id")
        wanted = dict(fixture or {})

        candidate = _seeded_format(seeded_id, wanted)
        registry = get_creative_agent_registry()
        # A declared identity belongs to the catalogue. The listing gives it
        # precedence, so a controller fixture could never override its definition.
        declared = declared_formats(identity.tenant_id)
        if catalogue_lists_format(registry, declared, candidate):
            raise TestControllerError("INVALID_PARAMS", f"format {seeded_id!r} is reserved by the seller catalogue")
        previous = SANDBOX_DIRECTIVES.seed_creative_format(identity, candidate)
        if previous is None:
            return {"message": f"creative format {seeded_id!r} seeded"}
        refuse_divergence(
            "creative format",
            seeded_id,
            sorted(name for name in Format.model_fields if getattr(previous, name) != getattr(candidate, name)),
        )
        return {"message": f"creative format {seeded_id!r} already seeded"}
