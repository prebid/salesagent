"""This seller's :class:`adcp.server.TestControllerStore`, composed from one mixin per scenario area.

The SDK dispatcher (:mod:`src.compliance_testing.sdk`) validates the request against the
pinned schema, answers ``list_scenarios`` from the methods this class's bases override,
refuses any other scenario with ``UNKNOWN_SCENARIO``, and turns a ``TestControllerError``
into the ControllerError branch. Each mixin under :mod:`src.compliance_testing.scenarios`
writes through the repositories, units of work and services production uses.

Adding a scenario area is one module under ``scenarios/`` and one base below. The
capability block, ``list_scenarios`` and the gate-first integration test all read the
overrides, so none of them needs an edit.

A store is built per request, after the controller's sandbox gate has resolved the account
the request targets, so every method acts on that account and nothing else.
"""

from __future__ import annotations

from src.compliance_testing.scenarios.accounts_products import AccountsProductsScenarios
from src.compliance_testing.scenarios.creatives import CreativeScenarios
from src.compliance_testing.scenarios.delivery import DeliveryScenarios
from src.compliance_testing.scenarios.media_buys import MediaBuyScenarios


class SalesAgentControllerStore(
    AccountsProductsScenarios,
    CreativeScenarios,
    DeliveryScenarios,
    MediaBuyScenarios,
):
    """Every scenario this seller implements, for one gated request."""
