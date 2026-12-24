"""BDD scenario binding for BR-ADMIN-INVENTORY-SYNC (prebid/salesagent#2598).

What the background inventory sync does to the inventory a tenant already holds, driven
through ``AdminAccountEnv`` on both admin transports. Step definitions are in
tests/bdd/steps/domain/admin_inventory_sync.py.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/BR-ADMIN-INVENTORY-SYNC.feature")
