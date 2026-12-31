"""Map the persisted creative to the verifier input and the result to audit-safe records."""

from typing import Any

from adcp.types.domains.creative.get_creative_features_request import GetCreativeFeaturesRequest
from adcp.types.domains.creative.get_creative_features_terminal_success import GetCreativeFeaturesSuccess
from pydantic import ValidationError

from src.core.database.models import Creative
from src.core.schemas import CreativeFormatIdentity


def verification_input(row: Creative) -> dict[str, Any] | None:
    """Reconstruct the accepted manifest, never a buyer-supplied observation or live receipt."""
    data = row.data or {}
    if not data.get("provenance"):
        return None
    identity = CreativeFormatIdentity.from_row(row)
    manifest = {"assets": data.get("assets", {}), "provenance": data["provenance"]}
    if identity.assertion is not None:
        manifest["format_id"] = identity.assertion
    else:
        manifest["format_kind"] = identity.kind
    if identity.option is not None:
        manifest["format_option_ref"] = identity.option.document
    try:
        request = GetCreativeFeaturesRequest.model_validate(
            {"creative_manifest": manifest, "feature_ids": ["ai_generated"]}
        )
    except ValidationError:
        return None
    return request.model_dump(mode="json", by_alias=True, exclude_none=True)


def observation_records(response: GetCreativeFeaturesSuccess) -> list[dict]:
    return [
        item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in response.audit_observations or []
    ]
