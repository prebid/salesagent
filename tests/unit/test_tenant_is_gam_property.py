"""Legacy tenant selections expose their registered reporting capabilities."""

import pytest

from tests.factories.core import TenantFactory


@pytest.mark.parametrize(
    ("ad_server", "reports"),
    [("google_ad_manager", True), ("gam", True), ("mock", False), ("kevel", False), (None, None), ("", None)],
)
def test_reporting_capability_for_legacy_selection(ad_server, reports):
    tenant = TenantFactory.build(ad_server=ad_server)
    capabilities = tenant.adapter_capabilities
    assert (capabilities.supports_gam_reporting if capabilities else None) is reports
