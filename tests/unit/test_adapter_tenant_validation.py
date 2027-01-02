"""Regression tests for tenant_id validation at system boundaries.

An adapter takes its tenant from the identity it is built with
(``Adapter(settings, identity)``), which always carries one, so an adapter without a
tenant cannot be built and has no test here.

The admin blueprint's _call_webhook_for_creative_status coerced None to an
empty string (`tenant_id or ""`), so AdminCreativeUoW silently returned empty
results.
"""

from __future__ import annotations

import pytest


class TestBlueprintTenantIdValidation:
    """Admin blueprint functions must reject None/empty tenant_id explicitly.

    NOT reversed by salesagent-7et3j, deliberately. This class targets
    src/admin/blueprints/creatives.py, which is outside that ticket's scope
    (src/adapters/ only). The bare ValueError there is untouched debt, not a
    site this pass converted.
    """

    @pytest.mark.asyncio
    async def test_call_webhook_rejects_none_tenant_id(self):
        """_call_webhook_for_creative_status with tenant_id=None must raise, not use ''."""
        from src.admin.blueprints.creatives import _call_webhook_for_creative_status

        with pytest.raises(ValueError, match="tenant_id"):
            await _call_webhook_for_creative_status(
                creative_id="cr_123", tenant_id=None, principal_id="p1", account_id="acc1"
            )

    @pytest.mark.asyncio
    async def test_call_webhook_rejects_empty_tenant_id(self):
        """_call_webhook_for_creative_status with tenant_id='' must raise, not proceed."""
        from src.admin.blueprints.creatives import _call_webhook_for_creative_status

        with pytest.raises(ValueError, match="tenant_id"):
            await _call_webhook_for_creative_status(
                creative_id="cr_123", tenant_id="", principal_id="p1", account_id="acc1"
            )
