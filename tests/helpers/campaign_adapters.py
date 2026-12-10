"""Campaign adapters pointed at the vendor HTTP test origin."""

from typing import Any

from src.core.schemas import Principal
from tests.helpers.local_http_origin import LocalOrigin


def vendor_principal(adapter: str, mappings: dict[str, Any] | None = None) -> Principal:
    """A real ``Principal`` carrying an advertiser id for *adapter*."""
    return Principal(
        principal_id="test_principal",
        name="Test Buyer",
        platform_mappings=mappings or {adapter: {"advertiser_id": "123"}},
    )


def kevel_at(origin: LocalOrigin):
    from src.adapters.kevel import Kevel

    adapter = Kevel(
        config={"network_id": "456", "api_key": "test-key", "base_url": origin.base_url},
        principal=vendor_principal("kevel"),
        tenant_id="test_tenant",
    )
    adapter.connection_id = "route"
    return adapter


def triton_at(origin: LocalOrigin, **overrides: Any):
    from src.adapters.triton_digital import TritonDigital

    adapter = TritonDigital(
        config={
            "base_url": origin.base_url,
            "auth_token": "test-token",
            "metrics_query_id": "query",
            "organization_id": 5,
            **overrides,
        },
        principal=vendor_principal("triton"),
        tenant_id="test_tenant",
    )
    adapter.connection_id = "route"
    return adapter
