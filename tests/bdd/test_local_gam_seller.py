"""BDD binding for the locally-added Google Ad Manager seller feature.

Grades the objects a GAM seller sends Google Ad Manager when a buyer's create_media_buy
succeeds (``GamSellerMixin.sell_through_gam``). Graded on a2a, mcp and rest.
"""

from __future__ import annotations

from pytest_bdd import scenarios

# The get_media_buys poll and its Then live in the UC-019 step module, which is registered
# per test module rather than globally (test_uc019_query_media_buys.py says why). None of
# its generic-step overrides is a step this feature uses.
from tests.bdd.steps.domain.uc019_query_media_buys import *  # noqa: F401,F403,E402

scenarios("features/local-gam-seller.feature")
