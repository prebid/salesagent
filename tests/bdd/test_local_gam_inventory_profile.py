"""BDD binding for the locally-added Google Ad Manager inventory-profile feature.

Grades the inventory a GAM seller books for a product: a product whose inventory comes from an
inventory profile is bought on the profile's ad unit or placement, the profile wins over the
product's ProductInventoryMapping rows, and a product with no profile is booked on its mapped
inventory, each on the create that books at once and on the seller's approval of a held buy.
The real GoogleAdManager adapter runs, with only Google's SOAP client stood in
(``GamSellerMixin.sell_through_gam``). Graded on a2a, mcp and rest.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/local-gam-inventory-profile.feature")
