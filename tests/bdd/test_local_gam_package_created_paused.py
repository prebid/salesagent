"""BDD binding for the locally-added feature on a package created paused at a GAM seller.

Grades that the line item of a package the buyer creates with ``paused: true`` is paused in
Google Ad Manager once its order is approved, on each path that approves it (the create, the
seller's approval, the background approval job), and that a pause GAM refuses archives the
order and fails the buy. The real GoogleAdManager adapter runs, with only Google's SOAP client
stood in (``GamSellerMixin.sell_through_gam``). Graded on a2a, mcp and rest, and on e2e_rest
against the configured GAM network except for the rows whose Given injects a GAM fault.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-gam-package-created-paused.feature")
