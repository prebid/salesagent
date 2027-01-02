"""Test harness package — shared test environments for obligation tests.

Two variants available:
- **Integration (default)**: Real database, only mocks external services.
  Requires ``integration_db`` fixture.
- **Unit**: Full mocking for fast unit tests (backward compat).

Multi-transport testing supported via ``Transport`` enum and ``call_via()``.

Usage (integration — preferred)::

    from tests.harness._base import IntegrationEnv

    class MyDomainEnv(AdServerStandInMixin, IntegrationEnv):
        EXTERNAL_PATCHES = {"slack": "src.core.tools.my_tool.get_slack_notifier"}

        def _configure_mocks(self):
            self._stand_in_for_the_ad_server().return_value = MagicMock()

        def call_impl(self, **kwargs):
            req = MyRequest(**kwargs)
            return _my_impl(req, self.identity)

    @pytest.mark.requires_db
    def test_something(self, integration_db):
        with MyDomainEnv() as env:
            tenant = TenantFactory(tenant_id="t1")
            response = env.call_impl(...)

Usage (unit — backward compat)::

    from tests.harness._base import BaseTestEnv

    class MyDomainEnvUnit(BaseTestEnv):
        EXTERNAL_PATCHES = {"db": "src.core.database.database_session.get_db_session", ...}
        ...

    def test_something(self):
        with MyDomainEnvUnit() as env:
            ...
"""

from tests.harness._identity import make_identity
from tests.harness._mock_uow import make_mock_uow
from tests.harness.assertions import (
    assert_envelope,
    assert_error_result,
    assert_payload_field,
)

# Creative envs (multi-transport)
from tests.harness.creative_formats import CreativeFormatsEnv
from tests.harness.creative_list import CreativeListEnv
from tests.harness.creative_sync import CreativeSyncEnv

# Delivery envs (domain-specific)
from tests.harness.delivery_circuit_breaker import CircuitBreakerEnv
from tests.harness.delivery_poll import DeliveryPollEnv
from tests.harness.delivery_webhook import WebhookEnv

# Media buy envs
from tests.harness.media_buy_create import MediaBuyCreateEnv
from tests.harness.media_buy_update import MediaBuyUpdateEnv

# Order approval env
from tests.harness.order_approval_webhook import OrderApprovalWebhookEnv

# Product env
from tests.harness.product import ProductEnv

# Protocol webhook env
from tests.harness.protocol_webhook import ProtocolWebhookEnv

# Transport helpers
from tests.harness.transport import Transport, TransportResult

# Webhook registration -> delivery envs
from tests.harness.webhook_registration import (
    MediaBuyPushRegistrationEnv,
)

__all__ = [
    # Helpers
    "make_identity",
    "make_mock_uow",
    "assert_envelope",
    "assert_error_result",
    "assert_payload_field",
    # Creative envs
    "CreativeFormatsEnv",
    "CreativeListEnv",
    "CreativeSyncEnv",
    # Delivery envs
    "CircuitBreakerEnv",
    "DeliveryPollEnv",
    "WebhookEnv",
    # Media buy envs
    "MediaBuyCreateEnv",
    "MediaBuyUpdateEnv",
    # Order approval env
    "OrderApprovalWebhookEnv",
    # Product env
    "ProductEnv",
    # Protocol webhook env
    "ProtocolWebhookEnv",
    # Webhook registration -> delivery envs
    "MediaBuyPushRegistrationEnv",
    # Transport
    "Transport",
    "TransportResult",
]
