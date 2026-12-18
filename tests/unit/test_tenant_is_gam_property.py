#!/usr/bin/env python3
"""Unit tests for ``Tenant.adapter_type``.

It reads only the tenant's ``adapter_config`` record, the one source for which ad server a
tenant uses (#2523).
"""


def test_a_tenant_with_no_record_has_no_adapter_type(tenant_row):
    tenant = tenant_row(adapter_config=None)

    assert tenant.adapter_type is None
