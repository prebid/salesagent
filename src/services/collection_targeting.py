"""Materialize publisher-qualified collection scopes before any adapter write."""

from typing import Any

from adcp.types.domains.core.collection_selection import CollectionSelection1
from adcp.types.domains.core.collection_selector import CollectionSelector

from src.core.collection_list_resolver import resolve_collection_list
from src.core.database.models import Product
from src.core.exceptions import AdCPInvalidRequestError, AdCPNotFoundError
from src.core.helpers.adapter_helpers import get_adapter_class_for_tenant
from src.core.resolved_identity import AccountIdentity
from src.core.schemas._base import TargetingInput
from src.services.targeting_capabilities import _unsupported_package_member

COLLECTION_FIELDS = ("collection_selection", "collection_list", "collection_list_exclude")


def without_collection_tokens(request: Any) -> Any:
    """A workflow can outlive a buyer's transient authorization."""
    packages = []
    changed = False
    for pkg in request.packages or []:
        overlay = pkg.targeting_overlay
        if overlay:
            replacements = {
                field: ref.model_copy(update={"auth_token": None})
                for field in COLLECTION_FIELDS[1:]
                if (ref := getattr(overlay, field)) and ref.auth_token
            }
            if replacements:
                changed = True
                pkg = pkg.model_copy(update={"targeting_overlay": overlay.model_copy(update=replacements)})
        packages.append(pkg)
    return request.model_copy(update={"packages": packages}) if changed else request


def _pairs(selectors: list[CollectionSelector], field: str) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for item in selectors:
        if not item.collection_ids:
            raise AdCPInvalidRequestError(field=field)
        for identifier in item.collection_ids:
            pair = (item.publisher_domain, identifier)
            if not identifier or pair in pairs:
                raise AdCPInvalidRequestError(field=field)
            pairs.add(pair)
    return pairs


async def commit_collections(
    product: Product | None, overlay: TargetingInput | None, identity: AccountIdentity, index: int
) -> TargetingInput | None:
    """The committed set is the only representation a booking or readback needs."""
    bundle = product.effective_collections if product else []
    requested = [name for name in COLLECTION_FIELDS if overlay and getattr(overlay, name) is not None]
    if not requested and not bundle:
        return overlay
    member = requested[0] if requested else "collection_selection"
    field = f"packages[{index}].targeting_overlay.{member}"
    if not bundle or not product or not get_adapter_class_for_tenant(identity.tenant).supports_collection_targeting:
        raise _unsupported_package_member(f"targeting_overlay.{member}", member, index)
    full = _pairs([CollectionSelector.model_validate(item) for item in bundle], field)
    overlay = overlay or TargetingInput()
    selection = overlay.collection_selection
    selected = _pairs(selection.collections, field) if isinstance(selection, CollectionSelection1) else full.copy()
    if not selected <= full:
        raise AdCPNotFoundError(field=field)
    if not product.collection_targeting_allowed and (
        selected != full or overlay.collection_list or overlay.collection_list_exclude
    ):
        raise _unsupported_package_member(f"targeting_overlay.{member}", member, index)
    if overlay.collection_list:
        selected &= await resolve_collection_list(overlay.collection_list, identity.tenant_id, field)
    if overlay.collection_list_exclude:
        selected -= await resolve_collection_list(overlay.collection_list_exclude, identity.tenant_id, field)
    if not selected:
        raise AdCPInvalidRequestError(field=field)

    grouped: dict[str, list[str]] = {}
    for entry in bundle:
        domain = entry["publisher_domain"]
        for identifier in entry["collection_ids"]:
            if (domain, identifier) in selected:
                grouped.setdefault(domain, []).append(identifier)
    concrete = CollectionSelection1(
        collections=[CollectionSelector(publisher_domain=domain, collection_ids=ids) for domain, ids in grouped.items()]
    )
    return overlay.model_copy(
        update={"collection_selection": concrete, "collection_list": None, "collection_list_exclude": None}
    )
