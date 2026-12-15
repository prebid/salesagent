#!/usr/bin/env python3
"""Unit tests for ``Tenant.adapter_type`` and ``Tenant.is_gam_tenant``.

Both read only the tenant's ``adapter_config`` record, the one source for which ad server a
tenant uses (#2523).
"""

import pytest


@pytest.mark.parametrize(
    ("adapter_type", "is_gam"),
    [
        ("google_ad_manager", True),
        ("gam", True),
        ("mock", False),
        ("kevel", False),
    ],
)
def test_is_gam_tenant_reads_the_record(tenant_row, adapter_type, is_gam):
    tenant = tenant_row(adapter_config__adapter_type=adapter_type)

    assert tenant.adapter_type == adapter_type
    assert tenant.is_gam_tenant is is_gam


def test_a_tenant_with_no_record_has_no_adapter_type(tenant_row):
    tenant = tenant_row(adapter_config=None)

    assert tenant.adapter_type is None
    assert tenant.is_gam_tenant is False
