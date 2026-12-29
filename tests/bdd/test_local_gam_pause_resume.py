"""BDD binding for the locally-added Google Ad Manager pause and resume feature.

Grades what a GAM seller does in GAM when a buyer pauses and resumes a package with
update_media_buy: the line item is paused and then resumed with a line item action, and its
status is read back from the network. The real GoogleAdManager adapter runs, with only
Google's SOAP client stood in (``GamSellerMixin.sell_through_gam``). Graded on a2a, mcp and rest.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-gam-pause-resume.feature")
