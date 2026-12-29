"""Format search API for Admin UI.

Provides endpoints for searching and browsing creative formats across
all registered creative agents (default + tenant-specific).
"""

import asyncio

from flask import Blueprint, Response, jsonify, request
from pydantic import BaseModel

from src.adapters import gam, mock
from src.admin.utils import require_auth, tenant_access_refusal
from src.core.creative_agent_registry import get_creative_agent_registry
from src.core.database.database_session import get_db_session
from src.core.database.repositories.agent import CreativeAgentRepository
from src.core.database.repositories.uow import TenantConfigUoW

bp = Blueprint("format_search", __name__, url_prefix="/api/formats")


def _tenant_refusal(tenant_id: str | None) -> Response | tuple[Response, int] | None:
    """The refusal for a ``tenant_id`` the caller may not use, or that names no tenant; else None.

    These routes take the tenant from a query parameter, so ``require_tenant_access``
    cannot see it and the same check runs here: a caller who is not a user of the tenant
    is refused before anything about the tenant is read or fetched with its credentials.
    The registry reads the named tenant's federation setting with ``one()``, which raises
    for a tenant that does not exist, hence the 404. An absent or empty ``tenant_id`` is the
    registry's own "no tenant" case (the default agent alone), so only a named tenant is
    checked.
    """
    if not tenant_id:
        return None
    if (refusal := tenant_access_refusal(tenant_id)) is not None:
        return refusal
    with TenantConfigUoW(tenant_id) as uow:
        assert uow.tenant_config is not None
        if uow.tenant_config.get_tenant() is not None:
            return None
    return jsonify({"error": "Tenant not found"}), 404


@bp.route("/search", methods=["GET"])
@require_auth()
def search_formats():
    """Search formats across all registered creative agents.

    Query parameters:
        q: Search query (matches format_id, name, description)
        tenant_id: Optional tenant ID for tenant-specific agents
        type: Optional format type filter (display, video, etc.)

    Returns:
        JSON array of matching formats with agent_url and format details
    """
    query = request.args.get("q", "")
    tenant_id = request.args.get("tenant_id")

    if not query or len(query) < 2:
        return jsonify({"error": "Query must be at least 2 characters"}), 400

    if (refusal := _tenant_refusal(tenant_id)) is not None:
        return refusal

    # Get registry and search
    registry = get_creative_agent_registry()

    # Run async search in sync context
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        formats = loop.run_until_complete(registry.search_formats(query=query, tenant_id=tenant_id))
    finally:
        loop.close()

    # Convert to dict format for JSON response
    results = []
    for fmt in formats:
        # Handle FormatId object - extract string value
        format_id_str = fmt.format_id.id

        result = {
            "agent_url": fmt.agent_url,
            "format_id": format_id_str,
            "name": fmt.name,
            "description": fmt.description,
            "is_standard": fmt.is_standard,
        }

        # Add dimensions if available
        if fmt.requirements:
            if "width" in fmt.requirements and "height" in fmt.requirements:
                result["dimensions"] = f"{fmt.requirements['width']}x{fmt.requirements['height']}"
            if "duration" in fmt.requirements:
                result["duration"] = fmt.requirements["duration"]

        results.append(result)

    return jsonify({"formats": results, "count": len(results)})


@bp.route("/list", methods=["GET"])
@require_auth()
def list_all_formats():
    """List all formats from all registered creative agents.

    Query parameters:
        tenant_id: Optional tenant ID for tenant-specific agents
        force_refresh: Force refresh cache (default: false)

    Returns:
        JSON array of all formats grouped by agent
    """
    tenant_id = request.args.get("tenant_id")
    force_refresh = request.args.get("force_refresh", "false").lower() == "true"

    if (refusal := _tenant_refusal(tenant_id)) is not None:
        return refusal

    registry = get_creative_agent_registry()

    # Run async list in sync context
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        formats = loop.run_until_complete(registry.list_all_formats(tenant_id=tenant_id, force_refresh=force_refresh))
    finally:
        loop.close()

    # Group by agent_url
    by_agent = {}
    for fmt in formats:
        agent_url = fmt.agent_url or "unknown"
        if agent_url not in by_agent:
            by_agent[agent_url] = []

        # Keep format_id as nested object (matches library schema)
        # Frontend will access format_id.id when needed
        format_id_obj = fmt.format_id
        if isinstance(format_id_obj, BaseModel):
            # Pydantic object - serialize to dict
            format_id_value = format_id_obj.model_dump(mode="json")
        elif isinstance(format_id_obj, dict):
            format_id_value = format_id_obj
        else:
            # Fallback for string format_ids (legacy)
            format_id_value = {"id": str(format_id_obj), "agent_url": agent_url}

        # Get dimensions for matching
        dimensions_str = None
        dims = fmt.get_primary_dimensions()
        if dims:
            width, height = dims
            dimensions_str = f"{width}x{height}"

        by_agent[agent_url].append(
            {
                "format_id": format_id_value,  # Nested object, not flattened string
                "name": fmt.name,
                "description": fmt.description,
                "is_standard": fmt.is_standard,
                "dimensions": dimensions_str,  # Add dimensions for size matching
            }
        )

    return jsonify({"agents": by_agent, "total_formats": len(formats)})


@bp.route("/templates", methods=["GET"])
@require_auth()
def get_format_templates():
    """Get format templates for the template picker UI.

    Returns format templates with metadata for parameterized format selection.
    Templates represent base formats (display_static, video_hosted, native)
    that can be configured with width/height/duration parameters.

    Query parameters:
        adapter_type: Optional adapter id filter (``AdServerAdapter.id``)

    Returns:
        JSON object with templates and common sizes from GAM_STANDARD_SIZES
    """
    adapter_type = request.args.get("adapter_type", mock.ID)

    # Import GAM standard sizes for common size quick-picks
    try:
        # FIXME(#2523): adapters/12-product-configuration removes this unused route, and this import with it.
        # ast-grep-ignore: no-adapter-submodule-import
        from src.adapters.gam.utils.constants import GAM_STANDARD_SIZES
    except ImportError:
        GAM_STANDARD_SIZES = {}

    # Format templates definition
    templates = {
        "display_static": {
            "id": "display_static",
            "name": "Static Display",
            "description": "Display banner ads (image, JS, or HTML5 - auto-detected at upload)",
            "type": "display",
            "parameter_type": "dimensions",
            "gam_supported": True,
        },
        "video_hosted": {
            "id": "video_hosted",
            "name": "Hosted Video",
            "description": "Video ads hosted on creative agent (MP4, WebM)",
            "type": "video",
            "parameter_type": "both",
            "gam_supported": True,
        },
        "video_vast": {
            "id": "video_vast",
            "name": "VAST Tag",
            "description": "Video ads served via VAST XML redirect",
            "type": "video",
            "parameter_type": "both",
            "gam_supported": True,
        },
        "native": {
            "id": "native",
            "name": "Native Ad",
            "description": "Native content ads that match the look of the site",
            "type": "native",
            "parameter_type": "none",
            "gam_supported": True,
        },
        "audio": {
            "id": "audio",
            "name": "Audio Ad",
            "description": "Audio-only ads for podcasts and streaming",
            "type": "audio",
            "parameter_type": "duration",
            "gam_supported": False,
        },
    }

    # Filter for GAM adapter (no audio support)
    # FIXME(#2523): adapters/12-product-configuration removes this unused route, and this branch with it.
    # ast-grep-ignore: no-ad-server-id-branch
    if adapter_type == gam.ID:
        templates = {k: v for k, v in templates.items() if v.get("gam_supported", True)}

    # Convert GAM_STANDARD_SIZES to list format
    common_sizes = []
    for name, dims in GAM_STANDARD_SIZES.items():
        if isinstance(dims, tuple) and len(dims) == 2:
            common_sizes.append(
                {
                    "name": name.replace("_", " ").title(),
                    "width": dims[0],
                    "height": dims[1],
                }
            )

    # Sort by width then height
    common_sizes.sort(key=lambda s: (s["width"], s["height"]))

    return jsonify(
        {
            "templates": templates,
            "common_sizes": common_sizes,
            "default_agent_url": "https://creative.adcontextprotocol.org",
        }
    )


@bp.route("/agents", methods=["GET"])
@require_auth()
def list_creative_agents():
    """List all registered creative agents for a tenant.

    Query parameters:
        tenant_id: Tenant ID (required)

    Returns:
        JSON array of registered creative agents
    """
    tenant_id = request.args.get("tenant_id")

    if not tenant_id:
        return jsonify({"error": "tenant_id is required"}), 400

    if (refusal := _tenant_refusal(tenant_id)) is not None:
        return refusal

    with get_db_session() as session:
        # Get creative agents from config
        agents = []

        # Default agent (always present)
        agents.append(
            {
                "agent_url": "https://creative.adcontextprotocol.org",
                "name": "AdCP Standard Creative Agent",
                "enabled": True,
                "priority": 1,
                "is_default": True,
            }
        )

        # Tenant-specific agents from database
        db_agents = CreativeAgentRepository(session, tenant_id).get_enabled()

        for db_agent in db_agents:
            agents.append(
                {
                    "agent_url": db_agent.agent_url,
                    "name": db_agent.name,
                    "enabled": db_agent.enabled,
                    "priority": db_agent.priority,
                    "is_default": False,
                }
            )

        # Sort by priority
        agents.sort(key=lambda a: a["priority"])

        return jsonify({"agents": agents})
