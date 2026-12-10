"""Native update payload/state contracts formerly hidden behind own-manager mocks.

These grade the internal executor's targets, IDs and goal units on an independent
SOAP server state. Public refusal envelopes remain the existing GAM-update BDD
and integration wire scenarios, not reconstructed direct exceptions.
"""

from copy import deepcopy
from decimal import Decimal

import pytest

from src.adapters.gam.update_execution import execute_update, plan_update
from src.core.adapter_types import Budget, Pause
from src.core.exceptions import AdCPGamUpdateError
from tests.harness.gam_native_update import NativeUpdateEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


def test_native_cpc_budget_updates_exact_goal_on_owned_eur_line(integration_db):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=False, fault="none")
        env.held["12"].update(costType="CPC", costPerUnit={"currencyCode": "EUR", "microAmount": 5000000})
        env.held["12"]["primaryGoal"]["unitType"] = "CLICKS"
        untouched = deepcopy(env.held["11"])
        plan = plan_update(env.plan.placed, [Budget(package_id="two", budget=Decimal("30000"), volume=6000)], "UTC")
        assert execute_update(plan, env.manager) == plan.placed
        assert env.held["12"]["primaryGoal"] == {"goalType": "LIFETIME", "unitType": "CLICKS", "units": 6000}
        assert env.held["12"]["costPerUnit"] == {"currencyCode": "EUR", "microAmount": 5000000}
        assert env.held["11"] == untouched


@pytest.mark.parametrize("package_id", ["one", None], ids=["package", "whole-buy"])
def test_native_pause_and_resume_use_actual_line_item_actions(integration_db, package_id):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=False, fault="none")
        placed = env.plan.placed
        assert (
            execute_update(plan_update(placed, [Pause(package_id=package_id, paused=True)], "UTC"), env.manager)
            == placed
        )
        assert {key: row["status"] for key, row in env.held.items()} == {
            "11": "PAUSED",
            "12": "PAUSED" if package_id is None else "READY",
        }
        assert (
            execute_update(plan_update(placed, [Pause(package_id=package_id, paused=False)], "UTC"), env.manager)
            == placed
        )
        assert {key: row["status"] for key, row in env.held.items()} == {"11": "READY", "12": "READY"}


def test_native_later_bulk_pause_refusal_restores_earlier_line(integration_db):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=False)
        plan = plan_update(env.plan.placed, [Pause(paused=True)], "UTC")
        with pytest.raises(AdCPGamUpdateError):
            execute_update(plan, env.manager)
        assert env.mutations == 3
        assert env.held == env.before
