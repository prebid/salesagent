"""Registry-owned interpretation of the seller’s stored onboarding settings."""

from src.adapters import ADAPTER_REGISTRY, GAMAdapter, KevelAdapter, MockAdapter, TritonAdapter
from src.core.database.models import AdapterConfig


def is_gam_adapter(adapter_type: str | None) -> bool:
    """Recognize every registered spelling of the GAM adapter."""
    return bool(adapter_type and ADAPTER_REGISTRY.get(adapter_type.lower()) is GAMAdapter)


def connection_readiness(connection: AdapterConfig) -> tuple[bool, list[str]]:
    """Check the stored onboarding facts without decrypting credentials or contacting the vendor."""
    missing = []
    key = connection.adapter_type
    adapter = ADAPTER_REGISTRY.get(key.lower()) if key else None
    if adapter is GAMAdapter:
        authenticated = bool(
            connection._gam_refresh_token
            or (connection._gam_service_account_json and connection.gam_service_account_email)
        )
        if not authenticated:
            missing.append("GAM authentication not configured (OAuth or service account required)")
        if not connection.gam_network_code:
            missing.append("GAM network code not set")
        return authenticated, missing
    if adapter is KevelAdapter:
        if not connection.kevel_api_key:
            missing.append("Kevel API key not set")
        if not connection.kevel_network_id:
            missing.append("Kevel network ID not set")
    if adapter is TritonAdapter and not connection.triton_api_key:
        missing.append("Triton API key not set")
    return bool(key and adapter is not MockAdapter and not missing), missing
