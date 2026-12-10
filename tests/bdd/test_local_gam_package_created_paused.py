"""BDD binding for the locally-added feature on a package created paused at a GAM seller.

Grades that the line item of a package the buyer creates with ``paused: true`` is paused in
Google Ad Manager once its order is approved, by a line item action and never by a ``status``
sent with the create. The real GoogleAdManager adapter runs, with only Google's SOAP client
stood in (``GamSellerMixin.sell_through_gam``). Graded on a2a, mcp and rest.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-gam-package-created-paused.feature")
